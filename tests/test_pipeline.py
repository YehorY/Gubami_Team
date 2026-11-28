import gzip
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auditclue.api import app
from auditclue.case_config import load_case_config
from auditclue.checks import InvariantError
from auditclue.ingest import open_db
from auditclue.pipeline import run_pipeline
from auditclue.runs import list_runs
from auditclue.sql import rows

S1 = Path(__file__).parent / "fixtures" / "s1"
S01 = ("S0", "S1")


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    with open(S1 / "ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(S1 / "records", case / "records")
    return case


@pytest.fixture
def cfg():
    return load_case_config("practice", S1 / "case.toml")


def query(sql):
    db = open_db("practice")
    try:
        return rows(db, sql)
    finally:
        db.close()


def check(summary, name):
    return next(c for c in summary["checks"] if c["name"] == name)


def test_pipeline_writes_run_folder_with_summaries_and_tables(case, cfg):
    run = run_pipeline("practice", S01, cfg=cfg)

    assert run.manifest["status"] == "ok"
    assert run.manifest["stages_done"] == ["S0", "S1"]
    assert run.manifest["case_config_hash"] == cfg.config_hash
    names = sorted(p.name for p in run.path.iterdir())
    assert names == [
        "S0.summary.json",
        "S1.entry_parties.parquet",
        "S1.person_roles.parquet",
        "S1.persons.parquet",
        "S1.subjects.parquet",
        "S1.summary.json",
        "manifest.json",
    ]
    assert [m["run_id"] for m in list_runs("practice")] == [run.run_id]


def test_s0_counts_and_ledger_checks(case, cfg):
    run = run_pipeline("practice", S01, cfg=cfg)
    s0 = json.loads((run.path / "S0.summary.json").read_text())

    assert s0["status"] == "ok"
    assert s0["metrics"]["ledger_lines"] == 16
    assert s0["metrics"]["entries"] == 8
    assert check(s0, "raw_rows_loaded")["ok"]
    assert check(s0, "entries_balanced")["ok"]


def test_s1_parses_memos_and_keeps_unparsed_entries(case, cfg):
    run_pipeline("practice", S01, cfg=cfg)

    parties = query("SELECT entry_number, pattern_id, subject_kind, subject_key, invoice, employee_no, rep_no FROM entry_parties ORDER BY entry_number")
    assert [(p["entry_number"], p["pattern_id"], p["subject_kind"]) for p in parties] == [
        ("E-1", "ap_invoice", "supplier"),
        ("E-2", "ap_payment", "supplier"),
        ("E-3", "ap_invoice", "supplier"),
        ("E-4", "payroll", "employee"),
        ("E-5", "payroll", "employee"),
        ("E-6", "sales_invoice", "customer"),
        ("E-7", "", "unparsed"),
        ("E-8", "general_wire", "payee"),
    ]
    by_entry = {p["entry_number"]: p for p in parties}
    assert by_entry["E-3"]["subject_key"] == "shadow works llc"  # double space collapsed
    assert by_entry["E-1"]["invoice"] == "1001"
    assert by_entry["E-4"]["employee_no"] == "1003"
    assert by_entry["E-6"]["rep_no"] == "1003"


def test_s1_subjects_marks_counterparties_missing_from_registry(case, cfg):
    run_pipeline("practice", S01, cfg=cfg)

    subjects = query("SELECT subject_key, subject_kind, entry_count, toFloat64(amount_total) AS amount, registry_id, in_registry FROM subjects ORDER BY subject_key")
    assert subjects == [
        {"subject_key": "big customer inc", "subject_kind": "customer", "entry_count": 1, "amount": 1000.0, "registry_id": "customer-001", "in_registry": 1},
        {"subject_key": "cara seller", "subject_kind": "payee", "entry_count": 1, "amount": 40.0, "registry_id": "p-003", "in_registry": 1},
        {"subject_key": "known supplier co", "subject_kind": "supplier", "entry_count": 2, "amount": 200.0, "registry_id": "supplier-001", "in_registry": 1},
        {"subject_key": "shadow works llc", "subject_kind": "supplier", "entry_count": 1, "amount": 500.0, "registry_id": "", "in_registry": 0},
    ]


def test_s1_persons_and_roles(case, cfg):
    run_pipeline("practice", S01, cfg=cfg)

    persons = query("SELECT person_id, authority_role, approval_limit FROM persons ORDER BY person_id")
    assert persons == [
        {"person_id": "p-001", "authority_role": "", "approval_limit": ""},
        {"person_id": "p-002", "authority_role": "controller", "approval_limit": "250000.00"},
        {"person_id": "p-003", "authority_role": "", "approval_limit": ""},
    ]
    roles = query("SELECT person_id, entry_number, role FROM person_roles ORDER BY role, person_id, entry_number")
    assert [(r["role"], r["person_id"], r["entry_number"]) for r in roles] == [
        ("approver", "p-002", "E-1"), ("approver", "p-002", "E-2"), ("approver", "p-002", "E-3"),
        ("approver", "p-009", "E-7"),
        ("beneficiary", "p-003", "E-4"),
        ("preparer", "p-001", "E-1"), ("preparer", "p-001", "E-2"), ("preparer", "p-001", "E-3"),
        ("preparer", "p-001", "E-7"),
        ("sales_rep", "p-003", "E-6"),
    ]


def test_s1_data_oddities_are_warnings_not_failures(case, cfg):
    run = run_pipeline("practice", S01, cfg=cfg)
    s1 = json.loads((run.path / "S1.summary.json").read_text())

    assert s1["status"] == "ok"
    assert check(s1, "one_party_row_per_entry")["ok"]
    unknown = check(s1, "people_in_staff_directory")
    assert unknown["severity"] == "warn" and not unknown["ok"]
    assert unknown["samples"] == [{"person_id": "p-009", "role": "approver", "entries": 1}]
    ghost = check(s1, "employee_numbers_in_staff_directory")
    assert [s["employee_no"] for s in ghost["samples"]] == ["9999"]
    missing = check(s1, "counterparties_in_registry")
    assert [s["subject_name"] for s in missing["samples"]] == ["Shadow  Works LLC"]
    paid_staff = check(s1, "staff_paid_outside_payroll")
    assert [(s["person_id"], s["subject_name"]) for s in paid_staff["samples"]] == [("p-003", "Cara Seller")]
    assert s1["metrics"]["parse_rate_by_source"]["General"] == 0.5


def test_s1_low_parse_rate_stops_the_run_and_records_why(case, cfg):
    strict = cfg.model_copy(update={"min_parse_rate": 0.95})

    with pytest.raises(InvariantError, match="parse_rate"):
        run_pipeline("practice", S01, cfg=strict)

    [manifest] = list_runs("practice")
    assert manifest["status"] == "failed"
    assert manifest["stages_done"] == ["S0"]
    run_path = case / "runs" / manifest["run_id"]
    s1 = json.loads((run_path / "S1.summary.json").read_text())
    failed = check(s1, "parse_rate")
    assert not failed["ok"] and "General" in failed["detail"]
    assert failed["samples"] == [{"source": "General", "memos": ["Something odd happened"]}]


def test_s1_requires_registry_tables(case, cfg):
    shutil.rmtree(case / "records" / "company")
    (case / "records" / "company").mkdir()

    with pytest.raises(InvariantError, match="input_staff"):
        run_pipeline("practice", S01, cfg=cfg)


def test_api_serves_runs_summaries_and_table_previews(case, cfg):
    run = run_pipeline("practice", S01, cfg=cfg)
    client = TestClient(app)

    assert client.get("/health").json() == {"status": "ok"}
    assert [m["run_id"] for m in client.get("/datasets/practice/runs").json()] == [run.run_id]
    assert client.get(f"/datasets/practice/runs/{run.run_id}/stages/S1").json()["status"] == "ok"
    preview = client.get(f"/datasets/practice/runs/{run.run_id}/stages/S1/tables/subjects", params={"limit": 2}).json()
    assert len(preview["rows"]) == 2
    assert client.get(f"/datasets/practice/runs/{run.run_id}/stages/S1/tables/ledger_lines").status_code == 404
    assert client.get("/datasets/practice/runs/..%2F..%2Fetc/stages/S1").status_code in (400, 404)
    assert client.get("/datasets/nope/runs").status_code == 404
