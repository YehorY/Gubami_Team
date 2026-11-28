"""Tests for the frontend contract v0.2 models, run log writer and golden mock files."""

import copy
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditclue.contract import (
    EVENT_ADAPTER,
    RunLog,
    Snapshot,
    check_references,
    dump_snapshot,
    write_snapshot,
)

GOLDEN = Path(__file__).parent / "golden"

# Copied verbatim from docs/frontend_contract_v0.md §2 (contract v0.2).
CONTRACT_SNAPSHOT_JSON = r"""
{
  "contract_version": "0.2",
  "run_id": "2026-11-29T10-02-11Z",
  "generated_at": "2026-11-29T10:14:52Z",
  "profile": "practice",
  "dataset": "practice",
  "step": 12,

  "labels": { "company": "Anron Manufacturing, Inc.", "person_label": "Employee", "subject_label": "Counterparty", "currency": "USD", "person_level": true },

  "budget": { "unit": "entries", "cap": 300, "spent": 12, "floor": 6, "control_reserved": 30, "control_spent": 1 },

  "stage0": {
    "ledger_lines": 107930,
    "entries": 45165,
    "parse_rate_by_source": { "Accounts Payable": 0.998, "Cash Disbursements": 1.0, "Payroll": 1.0, "Expense Claims": 1.0 },
    "active_rules": ["phantom_supplier", "fast_payment", "split_purchases", "duplicate_payments", "ghost_payroll"],
    "disabled_rules": [ { "rule_id": "price_drift", "missing": ["unit_price"] } ]
  },

  "policies": [
    {
      "policy_id": "approval_limit:controller",
      "value": 250000.0,
      "source": "registry",
      "ref": { "type": "row", "file": "company/authority-matrix.csv", "row": 4 }
    },
    {
      "policy_id": "payment_terms_days",
      "value": 30,
      "source": "config",
      "ref": { "type": "passage", "file": "company/policy-pay.pdf", "page": 2, "passage": "Supplier invoices are paid on 30-day terms…" }
    },
    { "policy_id": "expense_receipt_threshold", "value": null, "source": "unknown", "ref": null }
  ],

  "nodes": [
    { "node_id": "p-99901", "kind": "person", "label": "Dana Q. Mockford", "person_id": "p-99901", "employee_no": "900001", "title": "Purchasing manager", "risk_points": 39, "state": "READY_FOR_REVIEW" },
    { "node_id": "p-99902", "kind": "person", "label": "Robin X. Sampleton", "person_id": "p-99902", "employee_no": "900002", "title": "Accounts payable specialist", "risk_points": 0, "state": "UNFLAGGED" },
    { "node_id": "S:Mockvale Supply Co", "kind": "subject", "subject_kind": "supplier", "label": "Mockvale Supply Co", "subject_id": "S:Mockvale Supply Co", "in_registry": false, "risk_points": 39, "state": "READY_FOR_REVIEW" }
  ],

  "edges": [
    {
      "edge_id": "p-99901|S:Mockvale Supply Co",
      "person_id": "p-99901",
      "subject_id": "S:Mockvale Supply Co",
      "roles": { "preparer": 0, "approver": 11, "beneficiary": 0, "interested_party": true },
      "entry_count": 11,
      "total_amount": 86420.0,
      "state": "READY_FOR_REVIEW",
      "hidden_links": [ { "type": "supplier_bank_matches_employee", "evidence_id": "EV-014" } ]
    },
    {
      "edge_id": "p-99902|S:Mockvale Supply Co",
      "person_id": "p-99902",
      "subject_id": "S:Mockvale Supply Co",
      "roles": { "preparer": 11, "approver": 0, "beneficiary": 0, "interested_party": false },
      "entry_count": 11,
      "total_amount": 86420.0,
      "state": "UNFLAGGED",
      "hidden_links": []
    }
  ],

  "entries": [
    {
      "entry_id": "GJ-2025-0021877",
      "date": "2025-06-12",
      "source": "Accounts Payable",
      "subject_id": "S:Mockvale Supply Co",
      "invoice_no": "HS-0417",
      "amount": 9850.0,
      "preparer_id": "p-99902",
      "approver_id": "p-99901",
      "rule_ids": ["phantom_supplier", "split_purchases"],
      "requested": true,
      "request_id": "R-007",
      "lines": [
        { "line_id": "JEL-00051230", "account": "OFFICE 001 Office and supplies", "debit": 9850.0, "credit": null },
        { "line_id": "JEL-00051231", "account": "AP 001 Accounts payable", "debit": null, "credit": 9850.0 }
      ]
    }
  ],

  "hypotheses": [
    {
      "hypothesis_id": "H-021",
      "subject_id": "S:Mockvale Supply Co",
      "scheme": "phantom_supplier",
      "entry_ids": ["GJ-2025-0021877", "GJ-2025-0021902", "GJ-2025-0022015"],
      "state": "READY_FOR_REVIEW",
      "topsis_score": 0.81,
      "rank": 1,
      "evidence_points": 39,
      "severity": {
        "suspected_exposure": 29400.0,
        "verified_loss": 29400.0,
        "duration_days": 41,
        "flagged_entry_count": 3
      },
      "persons": [
        { "person_id": "p-99901", "roles": ["approver", "interested_party"] },
        { "person_id": "p-99902", "roles": ["preparer"] }
      ],
      "supporting_evidence": [
        {
          "evidence_id": "EV-002",
          "kind": "supporting",
          "source": "registry",
          "level": 3,
          "summary": "Supplier paid 11 times in 2025 but absent from the supplier list",
          "ref": { "type": "row", "file": "company/supplier-list.csv", "row": null, "note": "no match" }
        },
        {
          "evidence_id": "EV-005",
          "kind": "supporting",
          "source": "history",
          "level": 2,
          "summary": "Paid 3 days after invoice against 30-day terms",
          "ref": { "type": "entries", "entry_ids": ["GJ-2025-0021877", "GJ-2025-0021880"] }
        },
        {
          "evidence_id": "EV-014",
          "kind": "supporting",
          "source": "document",
          "level": 4,
          "summary": "Supplier bank account equals the payroll account of p-99901",
          "ref": { "type": "field", "document_id": "doc_8f2a41", "page": 1, "field": "bank_account",
                   "document_value": "…4471", "registry_value": "…4471" }
        }
      ],
      "counter_evidence": [],
      "gaps": ["GJ-2025-0021902: invoice unavailable"],
      "policy_refs": ["payment_terms_days"],
      "disclosure_refs": [],
      "delegation_refs": []
    }
  ],

  "documents": [
    {
      "document_id": "doc_8f2a41",
      "request_id": "R-007",
      "entry_id": "GJ-2025-0021877",
      "filename": "supplier-record-MOCKVALE.pdf",
      "content_type": "application/pdf",
      "status": "served",
      "parsed_by": "pdf_text",
      "sha256": "3b1f…",
      "view_url": "/documents/doc_8f2a41"
    },
    {
      "document_id": null,
      "request_id": "R-007",
      "entry_id": "GJ-2025-0021902",
      "filename": null,
      "content_type": null,
      "status": "unavailable",
      "parsed_by": "none",
      "reason": "Invoice not on file"
    }
  ],

  "findings": [
    {
      "finding_id": "F-004",
      "hypothesis_id": "H-021",
      "person_id": "p-99901",
      "responsibility_basis": ["interested_party", "approver"],
      "verification_status": "passed",
      "failed_checks": [],
      "suspected_exposure": 29400.0,
      "verified_loss": 29400.0,
      "policy_refs": ["payment_terms_days"],
      "accusation": {
        "name": "Dana Q. Mockford",
        "employee_id": "p-99901",
        "transaction_ids": ["GJ-2025-0021877", "GJ-2025-0021902", "GJ-2025-0022015"],
        "document_ids": ["doc_8f2a41"],
        "reasoning": "Dana Q. Mockford (p-99901), purchasing manager, approved 11 payments in 2025 to Mockvale Supply Co, a supplier not in the company's supplier list. Supplier record doc_8f2a41 shows a bank account matching her payroll account…"
      },
      "review": { "decision": null, "reason": null, "at": null },
      "external_status": "not_accused",
      "accusation_id": null
    }
  ],

  "requests": [
    {
      "request_id": "R-007",
      "api_request_id": "pbc_01J…",
      "step": 7,
      "entry_ids": ["GJ-2025-0021877", "GJ-2025-0021902"],
      "hypothesis_ids": ["H-021", "H-022"],
      "selection_reason": "Top hypothesis H-021 (TOPSIS 0.81); entry serves 2 open hypotheses on the same supplier",
      "units": 2,
      "charged": true,
      "cache_hit": false,
      "is_control": false
    }
  ],

  "accusations": [
    {
      "accusation_id": null,
      "finding_id": "F-004",
      "status": "not_sent",
      "sent_at": null,
      "twofa_mode": "vonage",
      "practice_result": null
    }
  ]
}
"""

# Copied verbatim from docs/frontend_contract_v0.md §3 (contract v0.2).
CONTRACT_RUNLOG_JSONL = r"""
{"seq":1,"ts":"2026-11-29T10:02:11Z","run_id":"2026-11-29T10-02-11Z","type":"run_start","profile":"practice","dataset":"practice","config_hash":"9f1c…","unit_cap":300,"dry_run":false}
{"seq":2,"ts":"2026-11-29T10:02:13Z","run_id":"2026-11-29T10-02-11Z","type":"stage0","entries":45165,"parse_rate_by_source":{"Accounts Payable":0.998,"Payroll":1.0},"active_rules":["phantom_supplier","fast_payment","split_purchases","duplicate_payments","ghost_payroll"],"disabled_rules":[{"rule_id":"price_drift","missing":["unit_price"]}],"person_level":true}
{"seq":3,"ts":"2026-11-29T10:02:15Z","run_id":"2026-11-29T10-02-11Z","type":"rule_result","rule_id":"phantom_supplier","flags":11,"hypotheses":2}
{"seq":40,"ts":"2026-11-29T10:09:30Z","run_id":"2026-11-29T10-02-11Z","type":"ranking","step":7,"top":[{"hypothesis_id":"H-021","topsis_score":0.81,"rank":1},{"hypothesis_id":"H-009","topsis_score":0.64,"rank":2}],"dropped_criteria":["cosine_similarity"]}
{"seq":41,"ts":"2026-11-29T10:09:31Z","run_id":"2026-11-29T10-02-11Z","type":"request","step":7,"request_id":"R-007","entry_ids":["GJ-2025-0021877","GJ-2025-0021902"],"hypothesis_ids":["H-021","H-022"],"selection_reason":"Top hypothesis H-021 (TOPSIS 0.81); entry serves 2 open hypotheses on the same supplier","units":2,"charged":true,"cache_hit":false,"is_control":false,"budget_spent":8}
{"seq":42,"ts":"2026-11-29T10:09:36Z","run_id":"2026-11-29T10-02-11Z","type":"documents","step":7,"request_id":"R-007","served":[{"document_id":"doc_8f2a41","entry_id":"GJ-2025-0021877","content_type":"application/pdf","parsed_by":"pdf_text"}],"unavailable":[{"entry_id":"GJ-2025-0021902","status":"unavailable","reason":"Invoice not on file"}]}
{"seq":43,"ts":"2026-11-29T10:09:38Z","run_id":"2026-11-29T10-02-11Z","type":"comparison","step":7,"entry_id":"GJ-2025-0021877","document_id":"doc_8f2a41","fields":[{"field":"bank_account","document_value":"…4471","registry_value":"…4471","match":true,"meaning":"supplier bank = employee payroll bank"}],"evidence_ids":["EV-014"],"roles_added":[{"person_id":"p-99901","role":"interested_party"}]}
{"seq":44,"ts":"2026-11-29T10:09:38Z","run_id":"2026-11-29T10-02-11Z","type":"state_change","step":7,"hypothesis_id":"H-021","from":"EVIDENCE_REQUESTED","to":"SUSPICION","evidence_points_before":12,"evidence_points_after":39}
{"seq":45,"ts":"2026-11-29T10:09:38Z","run_id":"2026-11-29T10-02-11Z","type":"ranking","step":8,"top":[{"hypothesis_id":"H-022","topsis_score":0.77,"rank":1},{"hypothesis_id":"H-009","topsis_score":0.62,"rank":2}],"dropped_criteria":[]}
{"seq":52,"ts":"2026-11-29T10:10:40Z","run_id":"2026-11-29T10-02-11Z","type":"pbc_rejected","step":9,"entry_ids":["GJ-2025-0030001"],"http_status":422,"code":"CLARIFICATION_REQUIRED","reason":"no_evidence","units":0}
{"seq":71,"ts":"2026-11-29T10:13:02Z","run_id":"2026-11-29T10-02-11Z","type":"verify","hypothesis_id":"H-021","finding_ids":["F-004"],"verification_status":"passed","failed_checks":[]}
{"seq":72,"ts":"2026-11-29T10:13:02Z","run_id":"2026-11-29T10-02-11Z","type":"state_change","hypothesis_id":"H-021","from":"SUSPICION","to":"READY_FOR_REVIEW"}
{"seq":90,"ts":"2026-11-29T10:20:40Z","run_id":"2026-11-29T10-02-11Z","type":"review_decision","finding_id":"F-004","decision":"approved","reason":null}
{"seq":91,"ts":"2026-11-29T10:20:44Z","run_id":"2026-11-29T10-02-11Z","type":"accusation","finding_id":"F-004","accusation_id":"acc_3c90…","twofa_mode":"vonage","twofa_verified":true,"http_status":200,"practice_result":{"correct":true,"found":1,"culprits":6,"wrong":0,"entries_matched":3,"entries_cited":3}}
{"seq":96,"ts":"2026-11-29T10:22:05Z","run_id":"2026-11-29T10-02-11Z","type":"run_end","budget_spent":24,"stop_reason":"all_candidates_citable_no_open_level2"}
"""

ALL_EVENT_TYPES = {
    "run_start", "stage0", "rule_result", "ranking", "request", "documents", "pbc_rejected",
    "rate_limited", "extraction_failed", "comparison", "state_change", "verify",
    "review_decision", "accusation", "withdrawal", "run_end",
}

# Shapes proposed by the backend (no example in the contract).
PROPOSED_EVENTS = [
    {"seq": 5, "ts": "2026-11-29T10:05:00Z", "run_id": "r", "type": "rate_limited", "step": 7,
     "entry_ids": ["GJ-2025-0021877"], "http_status": 429, "retry_after_s": 2.0, "units": 0},
    {"seq": 6, "ts": "2026-11-29T10:05:01Z", "run_id": "r", "type": "extraction_failed", "step": 7,
     "request_id": "R-007", "document_id": "doc_8f2a41", "entry_id": "GJ-2025-0021877",
     "parsed_by": "pdf_text", "reason": "no text layer"},
    {"seq": 7, "ts": "2026-11-29T10:05:02Z", "run_id": "r", "type": "withdrawal",
     "finding_id": "F-004", "accusation_id": "acc_3c90", "http_status": 200, "reason": "new counter-evidence"},
]


@pytest.fixture
def contract_snapshot() -> dict:
    return json.loads(CONTRACT_SNAPSHOT_JSON)


@pytest.fixture
def contract_events() -> list[dict]:
    return [json.loads(line) for line in CONTRACT_RUNLOG_JSONL.strip().splitlines()]


@pytest.fixture
def golden_snapshot() -> dict:
    return json.loads((GOLDEN / "snapshot.json").read_text(encoding="utf-8"))


@pytest.fixture
def golden_events() -> list[dict]:
    lines = (GOLDEN / "run.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# --- the contract's own examples -------------------------------------------------------------


def test_contract_example_snapshot_validates_and_round_trips(contract_snapshot):
    snap = Snapshot.model_validate(contract_snapshot)
    assert dump_snapshot(snap) == contract_snapshot


def test_contract_example_events_validate_and_round_trip(contract_events):
    assert len(contract_events) == 15
    for line in contract_events:
        event = EVENT_ADAPTER.validate_python(line)
        assert event.type == line["type"]
        assert EVENT_ADAPTER.dump_python(event, mode="json", by_alias=True, exclude_unset=True) == line


def test_contract_example_has_dangling_references(contract_snapshot):
    """The §2 example is an excerpt: it cites hypotheses/entries it does not include."""
    problems = check_references(Snapshot.model_validate(contract_snapshot))
    joined = "\n".join(problems)
    assert "H-022" in joined
    assert "GJ-2025-0021902" in joined


def test_every_event_type_is_modelled():
    from auditclue.contract import EVENT_TYPES

    assert set(EVENT_TYPES) == ALL_EVENT_TYPES


@pytest.mark.parametrize("line", PROPOSED_EVENTS, ids=lambda e: e["type"])
def test_proposed_event_shapes_validate(line):
    event = EVENT_ADAPTER.validate_python(line)
    assert EVENT_ADAPTER.dump_python(event, mode="json", by_alias=True, exclude_unset=True) == line


def test_unknown_event_type_rejected():
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({"seq": 1, "ts": "x", "run_id": "r", "type": "teleport"})


def test_unknown_event_field_rejected(contract_events):
    line = dict(contract_events[0], surprise=1)
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python(line)


# --- strictness -------------------------------------------------------------------------------


def test_unknown_top_level_field_rejected(contract_snapshot):
    contract_snapshot["surprise"] = 1
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_unknown_nested_field_rejected(contract_snapshot):
    contract_snapshot["nodes"][0]["colour"] = "red"
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_misspelled_field_rejected(contract_snapshot):
    contract_snapshot["hypotheses"][0]["topsis"] = contract_snapshot["hypotheses"][0].pop("topsis_score")
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_unknown_state_rejected(contract_snapshot):
    contract_snapshot["hypotheses"][0]["state"] = "MAYBE"
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_unknown_scheme_accepted(contract_snapshot):
    contract_snapshot["hypotheses"][0]["scheme"] = "round_tripping_loans"
    snap = Snapshot.model_validate(contract_snapshot)
    assert snap.hypotheses[0].scheme == "round_tripping_loans"


def test_unknown_ref_type_rejected(contract_snapshot):
    contract_snapshot["hypotheses"][0]["supporting_evidence"][0]["ref"]["type"] = "url"
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_unavailable_document_must_have_null_id(contract_snapshot):
    contract_snapshot["documents"][1]["document_id"] = "doc_x"
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_served_document_needs_id(contract_snapshot):
    contract_snapshot["documents"][0]["document_id"] = None
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_request_entry_ids_are_one_to_three(contract_snapshot):
    contract_snapshot["requests"][0]["entry_ids"] = ["a", "b", "c", "d"]
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


# --- golden files -----------------------------------------------------------------------------


def test_golden_snapshot_validates_and_round_trips(golden_snapshot):
    snap = Snapshot.model_validate(golden_snapshot)
    assert dump_snapshot(snap) == golden_snapshot


def test_golden_snapshot_references_resolve(golden_snapshot):
    assert check_references(Snapshot.model_validate(golden_snapshot)) == []


def test_check_references_reports_dangling_ids(golden_snapshot):
    broken = copy.deepcopy(golden_snapshot)
    broken["findings"][0]["accusation"]["document_ids"].append("doc-missing")
    broken["hypotheses"][0]["persons"].append({"person_id": "p-00000", "roles": ["approver"]})
    broken["edges"][0]["hidden_links"].append({"type": "x", "evidence_id": "EV-404"})
    problems = check_references(Snapshot.model_validate(broken))
    joined = "\n".join(problems)
    assert "doc-missing" in joined
    assert "p-00000" in joined
    assert "EV-404" in joined


def test_golden_run_log_validates(golden_events, golden_snapshot):
    seqs = [e["seq"] for e in golden_events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    for line in golden_events:
        event = EVENT_ADAPTER.validate_python(line)
        assert EVENT_ADAPTER.dump_python(event, mode="json", by_alias=True, exclude_unset=True) == line
        assert line["run_id"] == golden_snapshot["run_id"]
    assert golden_events[0]["type"] == "run_start"
    assert golden_events[-1]["type"] == "run_end"


def test_golden_run_log_ids_exist_in_snapshot(golden_events, golden_snapshot):
    hyp = {h["hypothesis_id"] for h in golden_snapshot["hypotheses"]}
    req = {r["request_id"] for r in golden_snapshot["requests"]}
    fnd = {f["finding_id"] for f in golden_snapshot["findings"]}
    doc = {d["document_id"] for d in golden_snapshot["documents"] if d["document_id"]}
    ent = {e["entry_id"] for e in golden_snapshot["entries"]}
    for e in golden_events:
        for h in [e.get("hypothesis_id")] + e.get("hypothesis_ids", []) + [t["hypothesis_id"] for t in e.get("top", [])]:
            assert h is None or h in hyp, (e["seq"], h)
        assert e.get("request_id") is None or e["request_id"] in req, e
        assert e.get("finding_id") is None or e["finding_id"] in fnd, e
        for f in e.get("finding_ids", []):
            assert f in fnd, e
        assert e.get("document_id") is None or e["document_id"] in doc, e
        for s in e.get("served", []):
            assert s["document_id"] in doc, e
        for x in e.get("entry_ids", []) + [e.get("entry_id")]:
            assert x is None or x in ent, (e["seq"], x)


def test_golden_content_covers_every_widget(golden_snapshot, golden_events):
    snap = Snapshot.model_validate(golden_snapshot)
    states = {h.state for h in snap.hypotheses}
    assert {"READY_FOR_REVIEW", "SUSPICION", "CLEARED_FOR_HYPOTHESIS"} <= states

    ready = [h for h in snap.hypotheses if h.state == "READY_FOR_REVIEW"]
    assert any(f.hypothesis_id == h.hypothesis_id and f.verification_status == "passed"
               for h in ready for f in snap.findings)
    cleared = [h for h in snap.hypotheses if h.state == "CLEARED_FOR_HYPOTHESIS"]
    assert any(h.counter_evidence and h.disclosure_refs for h in cleared)

    persons = [n for n in snap.nodes if n.kind == "person"]
    subjects = [n for n in snap.nodes if n.kind == "subject"]
    assert len(persons) >= 5
    assert len({s.subject_kind for s in subjects}) >= 3
    assert all(re.fullmatch(r"p-999\d\d", p.person_id) for p in persons)

    # the clerk next to the culprit: same subject, one edge with interest, one grey preparer edge
    by_subject: dict[str, list] = {}
    for e in snap.edges:
        by_subject.setdefault(e.subject_id, []).append(e)
    assert any(
        any(e.roles.interested_party and e.state != "UNFLAGGED" for e in es)
        and any(e.roles.preparer > 0 and not e.roles.interested_party and e.state == "UNFLAGGED" for e in es)
        for es in by_subject.values()
    )

    assert len(snap.entries) >= 10 and all(len(e.lines) >= 2 for e in snap.entries)
    assert len(snap.requests) >= 2
    assert any(d.status == "unavailable" and d.document_id is None for d in snap.documents)
    assert any(a.practice_result is not None for a in snap.accusations)

    types = [e["type"] for e in golden_events]
    assert "pbc_rejected" in types
    for r in snap.requests:  # before/after ranking around each paid request
        i = next(i for i, e in enumerate(golden_events)
                 if e["type"] == "request" and e["request_id"] == r.request_id)
        assert any(e["type"] == "ranking" and e["step"] == r.step for e in golden_events[:i])
        assert any(e["type"] == "ranking" and e["step"] > r.step for e in golden_events[i:])


def test_golden_documents_exist_and_match(golden_snapshot):
    served = [d for d in golden_snapshot["documents"] if d["document_id"]]
    exts = set()
    for d in served:
        path = GOLDEN / "documents" / d["filename"]
        assert path.is_file(), path
        assert d["filename"].startswith(d["document_id"] + "__")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == d["sha256"]
        assert d["view_url"] == f"/documents/{d['document_id']}"
        exts.add(path.suffix)
    assert exts == {".html", ".csv"}


def test_build_golden_is_reproducible(tmp_path):
    spec = importlib.util.spec_from_file_location("build_golden", GOLDEN / "build_golden.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(tmp_path)
    for rel in ["snapshot.json", "run.jsonl"] + [
        f"documents/{p.name}" for p in (GOLDEN / "documents").iterdir()
    ]:
        assert (tmp_path / rel).read_bytes() == (GOLDEN / rel).read_bytes(), rel


# --- writers ----------------------------------------------------------------------------------


def test_write_snapshot_is_atomic_and_valid(tmp_path, contract_snapshot):
    snap = Snapshot.model_validate(contract_snapshot)
    path = write_snapshot(snap, tmp_path / "out")
    assert path == tmp_path / "out" / "snapshot.json"
    assert json.loads(path.read_text(encoding="utf-8")) == contract_snapshot
    assert [p.name for p in path.parent.iterdir()] == ["snapshot.json"]
    write_snapshot(snap, tmp_path / "out")  # overwrite works
    assert [p.name for p in path.parent.iterdir()] == ["snapshot.json"]


def test_runlog_assigns_seq_and_filters(tmp_path):
    log = RunLog(tmp_path)
    a = log.append({"run_id": "r", "type": "rule_result", "rule_id": "x", "flags": 1, "hypotheses": 0})
    b = log.append({"run_id": "r", "type": "run_end", "budget_spent": 0, "stop_reason": "done"})
    c = log.append({"run_id": "r", "type": "run_end", "budget_spent": 1, "stop_reason": "again"})
    assert (a, b, c) == (1, 2, 3)
    lines = (tmp_path / "run.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    first = json.loads(lines[0])
    assert first["seq"] == 1 and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first["ts"])
    assert [e["seq"] for e in log.read()] == [1, 2, 3]
    assert [e["seq"] for e in log.read(after_seq=1)] == [2, 3]
    assert log.read(after_seq=3) == []
    # a new writer on the same file continues the sequence
    assert RunLog(tmp_path).append({"run_id": "r", "type": "run_end", "budget_spent": 2, "stop_reason": "x"}) == 4


def test_runlog_accepts_model_and_default_run_id(tmp_path):
    from auditclue.contract import RuleResultEvent

    log = RunLog(tmp_path, run_id="run-1")
    seq = log.append({"type": "rule_result", "rule_id": "x", "flags": 1, "hypotheses": 0})
    ev = RuleResultEvent(seq=0, ts="t", run_id="run-1", rule_id="y", flags=2, hypotheses=1)
    seq2 = log.append(ev)
    out = log.read()
    assert (seq, seq2) == (1, 2)
    assert out[0]["run_id"] == "run-1"
    assert out[1]["rule_id"] == "y" and out[1]["seq"] == 2 and out[1]["ts"] != "t"


def test_runlog_rejects_invalid_event_without_writing(tmp_path):
    log = RunLog(tmp_path)
    with pytest.raises(ValidationError):
        log.append({"run_id": "r", "type": "run_end", "budget_spent": 0})
    assert log.read() == []
    assert log.append({"run_id": "r", "type": "run_end", "budget_spent": 0, "stop_reason": "x"}) == 1


def test_state_change_from_field_serialises_as_from(tmp_path):
    log = RunLog(tmp_path)
    log.append({"run_id": "r", "type": "state_change", "hypothesis_id": "H-1",
                "from": "SUSPICION", "to": "READY_FOR_REVIEW"})
    line = json.loads((tmp_path / "run.jsonl").read_text(encoding="utf-8"))
    assert line["from"] == "SUSPICION" and "from_" not in line
