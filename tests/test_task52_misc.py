"""Task 52: outside review round 2, smaller findings: the research firewall reads record tables after their preamble,
preflight and load_settings agree that the process environment wins, a failed records unzip leaves records/ empty."""

import shutil
import zipfile
from pathlib import Path

import pytest

from auditclue import ingest as ingest_mod
from auditclue import research
from auditclue.research import load_case_terms_from

FIXTURES = Path(__file__).parent / "fixtures"


def test_a_preamble_company_name_row_is_never_the_supplier_tables_header(tmp_path):
    p = tmp_path / "supplier-list.csv"
    p.write_text("Record,Suppliers\nCompany name,Anron Inc\n\nVendor ID,Vendor name,City\ns-1,Brackwell,Oxlow\n")
    header, rows, sources = research._record_rows(p, "suppliers")
    assert "city" in header and rows == [{"supplier_id": "s-1", "name": "Brackwell", "city": "Oxlow"}]


def test_case_terms_keep_every_supplier_and_place_behind_a_company_name_preamble(tmp_path):
    c = tmp_path / "records" / "company"
    c.mkdir(parents=True)
    (c / "staff-directory.csv").write_text("Source,Acme\n\nPerson ID,Employee no,Name,City\np-1,101,Ivo R. Enn,Leeds\n")
    (c / "customer-list.csv").write_text("Source,Acme\n\nCustomer ID,Name,City\nc-1,Beta plc,Leeds\n")
    (c / "supplier-list.csv").write_text("Company name,Acme\nSource,Acme\n\nSupplier ID,Supplier name,City\n"
                                         "s-1,Vance LLC,York\ns-2,Short Row Ltd,Leeds\n")
    terms = load_case_terms_from(tmp_path / "records", None, label="final")
    assert "Vance LLC" in terms.companies and "Short Row Ltd" in terms.companies and "York" in terms.places


def test_preflight_and_load_settings_both_let_the_process_environment_win(tmp_path, monkeypatch):
    from test_preflight import preflight

    from auditclue.config import load_settings

    monkeypatch.setattr(preflight, "REPO", tmp_path)
    (tmp_path / ".env").write_text("AUDIT_CLUE_TOKEN=from-file\n")
    monkeypatch.setenv("AUDIT_CLUE_TOKEN", "from-shell")
    values, _ = preflight._env_values()
    assert values["AUDIT_CLUE_TOKEN"] == "from-shell" == load_settings(tmp_path / ".env").token


def test_a_failed_records_unzip_leaves_records_empty_so_the_next_ingest_unzips_again(tmp_path, monkeypatch):
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    (case / "records").mkdir()
    with zipfile.ZipFile(case / "raw" / "records.zip", "w") as zf:
        zf.writestr("company/a.csv", b"x" * 20)
        zf.writestr("company/deep/b.csv", b"y" * 20)
    monkeypatch.setattr(ingest_mod, "RECORDS_ZIP_MAX_BYTES", 30)
    real = ingest_mod._zip_members

    def members(zf, archive):  # the stated sizes pass; the inflated bytes are caught while extracting
        monkeypatch.setattr(ingest_mod, "RECORDS_ZIP_MAX_BYTES", 10 ** 9)
        try:
            return real(zf, archive)
        finally:
            monkeypatch.setattr(ingest_mod, "RECORDS_ZIP_MAX_BYTES", 30)

    monkeypatch.setattr(ingest_mod, "_zip_members", members)
    with pytest.raises(ValueError, match="bytes uncompressed"):
        ingest_mod._unzip_records_if_missing(case)
    assert list((case / "records").iterdir()) == []
    shutil.rmtree(case / "records")


def test_not_to_blame_never_clears_a_namesake_and_reads_ids_of_any_shape():
    from types import SimpleNamespace

    from auditclue import adapter

    staff = [SimpleNamespace(name="Ira V. Solis", person_id="p-002"), SimpleNamespace(name="Ira V. Solis",
                                                                                      person_id="p-009"),
             SimpleNamespace(name="Uma K. Reed", person_id="E-1044")]
    people = SimpleNamespace(persons=lambda: staff)
    ctx = SimpleNamespace(persons={"p-002", "p-009", "E-1044"})
    rows = adapter.not_to_blame("Facts.\nNot to blame: Ira V. Solis (p-002) keyed the entries as their job. "
                                "Uma K. Reed (E-1044) only holds the account.", "p-001", people, ctx)
    assert [r["person_ids"] for r in rows] == [["p-002"], ["E-1044"]]
    rows = adapter.not_to_blame("Not to blame: Ira V. Solis keyed the entries.", "p-001", people, ctx)
    assert rows == []  # two staff share the name: the text names neither


def test_the_boards_scores_come_from_the_ranking_the_loop_buys_by(monkeypatch):
    from types import SimpleNamespace

    from auditclue import adapter, selector

    seen = {}

    def ranking(leads, cases, held, **kw):
        seen.update(kw)
        return [{"hypothesis_id": "H-1", "score": 0.5}]

    monkeypatch.setattr(selector, "ranking", ranking)
    marker = object()
    inv = SimpleNamespace(leads=[], cases=[], _held=lambda: None, held_kinds=lambda: {}, person_entries={},
                          parked={}, signals=lambda: marker)
    assert adapter._scores(inv) == {"H-1": 0.5} and seen["signals"] is marker and "top" not in seen


def test_cli_replace_needs_the_employee_number_typed_and_points_to_withdraw_then_approve_when_refused(
        tmp_path, monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from auditclue import accuse
    from auditclue import run as cli

    approvals = tmp_path / "approvals.jsonl"
    approvals.write_text("")
    (tmp_path / "snapshot.json").write_text(json.dumps({"run_id": "r-1"}))
    payload = {"name": "Ann B. Example", "employee_id": "1001", "transaction_ids": ["E1"], "reasoning": "She did."}
    inv = SimpleNamespace(prepare=lambda: None, close=lambda: None, dataset="final", settings=None)
    monkeypatch.setattr(cli, "_investigation", lambda args: inv)
    monkeypatch.setattr(cli, "ready_payloads", lambda *a, **k: [([SimpleNamespace(person_id="p-1")], payload)])
    calls = []

    def replace(*a, **k):
        calls.append(a)
        raise accuse.AccuseRefused("no approval of the new text")

    monkeypatch.setattr(accuse, "replace", replace)
    argv = ["accuse", "final", "--replace", "p-1", "--allow-final", "--confirm", "--approvals", str(approvals)]
    monkeypatch.setattr("builtins.input", lambda prompt: "9999")
    cli.main(argv)
    assert calls == [] and "was not confirmed" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt: "1001")
    cli.main(argv)
    out = capsys.readouterr().out
    assert len(calls) == 1 and "withdraw" in out and "approve again in the UI" in out
