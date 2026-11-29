"""Tests for the frontend contract (v0.3, still accepting v0.2) models, run log writer and golden mocks."""

import copy
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditclue.contract import (
    EVENT_ADAPTER,
    RunLog,
    Snapshot,
    check_references,
    dump_event,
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
    "review_decision", "accusation", "withdrawal", "run_end", "operator_note", "alert",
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
    {"seq": 8, "ts": "2026-11-29T10:05:03Z", "run_id": "r", "type": "operator_note", "note_id": "n1", "by": "agent",
     "text": "cap 60 as the team lead said at 09:20"},  # task 64
    {"seq": 9, "ts": "2026-11-29T10:05:04Z", "run_id": "r", "type": "alert", "alert_id": "A-0123456789",
     "state": "raised", "level": "action", "who": "human", "message": "Ann is ready: review it",
     "resolve": "board: Approve..."},  # task 64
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
        assert dump_event(event) == line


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
    assert dump_event(event) == line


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
    assert check_references(Snapshot.model_validate(golden_snapshot), records_root=GOLDEN / "records") == []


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
        assert dump_event(event) == line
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
    assert exts == {".html", ".csv", ".pdf"}
    assert any(d["content_type"] == "application/pdf" and d["parsed_by"] == "pdf_text" for d in served)


def test_build_golden_is_reproducible(tmp_path):
    spec = importlib.util.spec_from_file_location("build_golden", GOLDEN / "build_golden.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(tmp_path)
    files = sorted(str(p.relative_to(GOLDEN)) for p in GOLDEN.rglob("*")
                   if p.is_file() and p.name != "build_golden.py" and "__pycache__" not in p.parts)
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()) == files
    for rel in files:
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
    ev = RuleResultEvent(seq=0, ts="2000-01-01T00:00:00Z", run_id="run-1", rule_id="y", flags=2, hypotheses=1)
    seq2 = log.append(ev)
    out = log.read()
    assert (seq, seq2) == (1, 2)
    assert out[0]["run_id"] == "run-1"
    assert out[1]["rule_id"] == "y" and out[1]["seq"] == 2 and out[1]["ts"] != "2000-01-01T00:00:00Z"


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


# --- fix round 1: golden coverage and story consistency --------------------------------------


def test_golden_ranks_are_integers_over_all_hypotheses(golden_snapshot, golden_events):
    hyps = golden_snapshot["hypotheses"]
    assert all(isinstance(h["rank"], int) and isinstance(h["topsis_score"], float) for h in hyps)
    by_score = sorted(hyps, key=lambda h: -h["topsis_score"])
    assert [h["rank"] for h in by_score] == list(range(1, len(hyps) + 1))
    # the last ranking event is a top-N cut of the snapshot's ranking
    last = [e for e in golden_events if e["type"] == "ranking"][-1]
    snap = {h["hypothesis_id"]: (h["topsis_score"], h["rank"]) for h in hyps}
    for t in last["top"]:
        assert snap[t["hypothesis_id"]] == (t["topsis_score"], t["rank"])
    assert [t["rank"] for t in last["top"]] == list(range(1, len(last["top"]) + 1))


def test_golden_covers_review_and_state_variety(golden_snapshot):
    snap = Snapshot.model_validate(golden_snapshot)
    assert any(f.verification_status == "failed" and f.failed_checks for f in snap.findings)
    assert any(f.review.decision == "rejected" and f.review.reason for f in snap.findings)
    for state in ("APPROVED_FOR_SUBMISSION", "EVIDENCE_REQUESTED"):
        assert any(h.state == state for h in snap.hypotheses), state
        assert any(n.state == state for n in snap.nodes), state
        assert any(e.state == state for e in snap.edges), state
    control = [r for r in snap.requests if r.is_control]
    assert control and snap.budget.control_spent == sum(r.units for r in control) == 1
    assert any(r.cache_hit and not r.charged and r.units == 0 for r in snap.requests)
    assert snap.budget.spent == sum(r.units for r in snap.requests)


def test_golden_state_changes_chain_to_snapshot_state(golden_snapshot, golden_events):
    current: dict[str, str] = {}
    for e in golden_events:
        if e["type"] != "state_change":
            continue
        h = e["hypothesis_id"]
        if h in current:
            assert e["from"] == current[h], (e["seq"], h, e["from"], current[h])
        else:
            assert e["from"] in ("SUSPICION", "UNFLAGGED"), e
        current[h] = e["to"]
    for hyp in golden_snapshot["hypotheses"]:
        assert current.get(hyp["hypothesis_id"], "SUSPICION") == hyp["state"], hyp["hypothesis_id"]
    # nothing leaves EVIDENCE_REQUESTED without having entered it (checked by the chain above)
    assert any(e["type"] == "state_change" and e["to"] == "EVIDENCE_REQUESTED" for e in golden_events)


def test_golden_scores_do_not_move_across_a_rejected_request(golden_events):
    rankings_and_events = [e for e in golden_events if e["type"] in ("ranking", "request", "pbc_rejected",
                                                                      "comparison", "state_change")]
    for i, e in enumerate(rankings_and_events):
        if e["type"] != "pbc_rejected":
            continue
        before = next(x for x in reversed(rankings_and_events[:i]) if x["type"] == "ranking")
        after = next(x for x in rankings_and_events[i:] if x["type"] == "ranking")
        between = rankings_and_events[rankings_and_events.index(before) + 1:rankings_and_events.index(after)]
        if all(x["type"] == "pbc_rejected" for x in between):
            assert before["top"] == after["top"]


def test_golden_budget_matches_run_log(golden_snapshot, golden_events):
    spent = [e["budget_spent"] for e in golden_events if e["type"] == "request"]
    assert spent[-1] == golden_snapshot["budget"]["spent"]
    assert golden_events[-1]["budget_spent"] == golden_snapshot["budget"]["spent"]


def test_golden_row_refs_use_records_layout(golden_snapshot):
    files = set()
    for h in golden_snapshot["hypotheses"]:
        for ev in h["supporting_evidence"] + h["counter_evidence"]:
            if ev["ref"]["type"] in ("row", "passage"):
                files.add(ev["ref"]["file"])
    assert "disclosures/all.csv" in files  # paths as in the records index; see the records test below


def test_golden_pdf_documents_are_readable(golden_snapshot):
    from pypdf import PdfReader

    for d in golden_snapshot["documents"]:
        if d["content_type"] == "application/pdf":
            text = PdfReader(GOLDEN / "documents" / d["filename"]).pages[0].extract_text()
            assert "Mock document" in text


# --- fix round 1: strictness ------------------------------------------------------------------


@pytest.mark.parametrize("path,value", [
    (("nodes", 0, "risk_points"), "39"),
    (("labels", "person_level"), 1),
    (("budget", "cap"), 300.0),
    (("nodes", 2, "in_registry"), "false"),
    (("entries", 0, "date"), "12/06/2025"),
    (("entries", 0, "date"), "2025-13-40"),
    (("generated_at",), "yesterday"),
    (("findings", 0, "review", "at"), "2026-11-29"),
])
def test_strict_types_reject_coercion(contract_snapshot, path, value):
    target = contract_snapshot
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_strict_event_timestamp(contract_events):
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python(dict(contract_events[0], ts="10:02"))
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python(dict(contract_events[0], seq="1"))


def test_state_change_accepts_only_from(contract_events):
    line = dict(contract_events[7])
    line["from_"] = line.pop("from")
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python(line)


def test_unavailable_event_item_cannot_be_served(contract_events):
    line = copy.deepcopy(contract_events[5])
    line["unavailable"][0]["status"] = "served"
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python(line)


@pytest.mark.parametrize("key", ["sha256", "content_type"])
def test_served_document_needs_sha256_and_content_type(contract_snapshot, key):
    contract_snapshot["documents"][0][key] = None
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_optional_keys_with_none_are_omitted():
    from auditclue.contract import Document, PracticeResult, RowRef, StateChangeEvent

    doc = Document(document_id="d", request_id="R", entry_id="E", filename="f.csv", content_type="text/csv",
                   status="served", parsed_by="csv", sha256="ab", view_url="/documents/d", reason=None)
    assert "reason" not in doc.model_dump(mode="json")
    ref = RowRef(type="row", file="company/supplier-list.csv", row=None, note=None)
    assert ref.model_dump(mode="json") == {"type": "row", "file": "company/supplier-list.csv", "row": None}
    pr = PracticeResult(correct=True, found=1, culprits=6, wrong=0, entries_matched=3, entries_cited=3, message=None)
    assert "message" not in pr.model_dump(mode="json")
    ev = StateChangeEvent.model_validate({"seq": 1, "ts": "2026-11-29T10:00:00Z", "run_id": "r",
                                          "type": "state_change", "step": None, "hypothesis_id": "H",
                                          "from": "SUSPICION", "to": "READY_FOR_REVIEW",
                                          "evidence_points_before": None})
    out = dump_event(ev)
    assert out == {"seq": 1, "ts": "2026-11-29T10:00:00Z", "run_id": "r", "type": "state_change",
                   "hypothesis_id": "H", "from": "SUSPICION", "to": "READY_FOR_REVIEW"}


def test_required_nullable_keys_are_kept(contract_snapshot):
    out = dump_snapshot(Snapshot.model_validate(contract_snapshot))
    assert out["documents"][1]["document_id"] is None
    assert out["accusations"][0]["practice_result"] is None
    assert out["policies"][2]["ref"] is None


# --- fix round 1: writers ---------------------------------------------------------------------


def test_snapshot_file_is_world_readable(tmp_path, contract_snapshot):
    path = write_snapshot(Snapshot.model_validate(contract_snapshot), tmp_path)
    assert path.stat().st_mode & 0o777 == 0o644


def _end(n: int) -> dict:
    return {"run_id": "r", "type": "run_end", "budget_spent": n, "stop_reason": "x"}


def test_runlog_survives_torn_last_line(tmp_path):
    good = '{"seq":1,"ts":"2026-11-29T10:00:00Z","run_id":"r","type":"run_end","budget_spent":0,"stop_reason":"x"}\n'
    (tmp_path / "run.jsonl").write_text(good + '{"seq":2,"ts":"2026-11-', encoding="utf-8")
    log = RunLog(tmp_path)
    assert [e["seq"] for e in log.read()] == [1]
    assert log.append(_end(1)) == 2
    assert [e["seq"] for e in log.read()] == [1, 2]
    raw = (tmp_path / "run.jsonl").read_text(encoding="utf-8")
    assert raw.endswith("\n") and raw.splitlines()[-1].startswith('{"seq":2,')


def test_runlog_two_writers_rereads_last_seq(tmp_path):
    a, b = RunLog(tmp_path), RunLog(tmp_path)
    assert a.append(_end(0)) == 1
    assert b.append(_end(0)) == 2
    assert a.append(_end(0)) == 3


def test_runlog_sees_any_outside_write_between_its_own_appends(tmp_path):
    """Task 45: an append skips the re-read only while the file is exactly as its own last append left it."""
    log = RunLog(tmp_path)
    assert log.append(_end(0)) == 1 and log.append(_end(0)) == 2
    path = tmp_path / "run.jsonl"
    with path.open("a", encoding="utf-8") as f:  # an outside writer: a line with a higher seq and a torn tail
        f.write('{"seq":7,"ts":"2026-11-29T10:00:00Z","run_id":"r","type":"run_end","budget_spent":0,'
                '"stop_reason":"x"}\n{"seq":8,"ts')
    assert log.append(_end(0)) == 8
    assert [e["seq"] for e in log.read()] == [1, 2, 7, 8]
    replaced = tmp_path / "other.jsonl"  # the file replaced by another one (new inode)
    replaced.write_text('{"seq":40,"ts":"2026-11-29T10:00:00Z","run_id":"r","type":"run_end","budget_spent":0,'
                        '"stop_reason":"x"}\n', encoding="utf-8")
    os.replace(replaced, path)
    assert log.append(_end(0)) == 41


def test_runlog_two_processes_never_share_a_seq(tmp_path):
    import subprocess
    import sys

    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from auditclue.contract import RunLog\n"
        "log = RunLog(Path(sys.argv[1]))\n"
        "for i in range(60):\n"
        "    log.append({'run_id': 'r', 'type': 'run_end', 'budget_spent': i, 'stop_reason': sys.argv[2]})\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", script, str(tmp_path), name]) for name in ("a", "b")]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    seqs = [e["seq"] for e in RunLog(tmp_path).read()]
    assert seqs == list(range(1, 121))


# --- contract 0.3 additions -------------------------------------------------------------------

RECORDS = GOLDEN / "records"


def _records_rows(rel: str) -> list[list[str]]:
    """Data rows of a records CSV: after the preamble block, the blank line and the header."""
    from auditclue.contract import read_records_csv

    return read_records_csv((RECORDS / rel).read_bytes().decode("utf-8"))[2]


def _all_refs(snapshot: dict) -> list[dict]:
    refs = [p["ref"] for p in snapshot["policies"] if p["ref"]]
    for h in snapshot["hypotheses"]:
        refs += [ev["ref"] for ev in h["supporting_evidence"] + h["counter_evidence"]]
    return refs


def _v03_example(contract_snapshot: dict) -> dict:
    s = copy.deepcopy(contract_snapshot)
    s["contract_version"] = "0.3"
    s["entries"][0]["memo"] = "Office supplies, June"
    s["policies"][0]["ref"].update(view_url="/records/company/authority-matrix.csv", row_key="controller")
    s["policies"][1]["ref"]["view_url"] = "/records/company/policy-pay.pdf"
    s["edges"][0]["hidden_links"].append({"type": "declared_interest", "evidence_id": "EV-002",
                                          "declared": True, "declared_on": "2024-04-15"})
    s["hypotheses"][0]["persons"][1].update(
        not_responsible_reason="Keyed the entries as accounts payable specialist.",
        not_responsible_evidence_ids=["EV-005"])
    return s


def test_contract_version_02_and_03_accepted(contract_snapshot):
    contract_snapshot["contract_version"] = "0.3"
    Snapshot.model_validate(contract_snapshot)
    contract_snapshot["contract_version"] = "0.4"
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


def test_v03_optional_fields_validate_and_round_trip(contract_snapshot):
    s = _v03_example(contract_snapshot)
    assert dump_snapshot(Snapshot.model_validate(s)) == s


def test_declared_on_needs_declared_true(contract_snapshot):
    s = _v03_example(contract_snapshot)
    s["edges"][0]["hidden_links"][1]["declared"] = False
    with pytest.raises(ValidationError):
        Snapshot.model_validate(s)
    s["edges"][0]["hidden_links"][1].update(declared=True, declared_on="15/04/2024")
    with pytest.raises(ValidationError):
        Snapshot.model_validate(s)


def _hyp(snapshot: dict, hid: str) -> dict:
    return next(h for h in snapshot["hypotheses"] if h["hypothesis_id"] == hid)


def _person(h: dict, pid: str) -> dict:
    return next(p for p in h["persons"] if p["person_id"] == pid)


def _evidence(snapshot: dict, eid: str) -> dict:
    return next(ev for h in snapshot["hypotheses"] for ev in h["supporting_evidence"] + h["counter_evidence"]
                if ev["evidence_id"] == eid)


def _link(snapshot: dict, eid: str) -> dict:
    return next(link for e in snapshot["edges"] for link in e["hidden_links"] if link["evidence_id"] == eid)


def _set_reason(s, hid, pid, reason="x", ids=None):
    p = _person(_hyp(s, hid), pid)
    p["not_responsible_reason"] = reason
    if ids is not None:
        p["not_responsible_evidence_ids"] = ids


REF_MUTATIONS = {
    # name: (mutation, expected substring in a problem); each checked with records_root
    "finding_person_reason": (lambda s: _set_reason(s, "H-021", "p-99901", "Not me."), "p-99901"),
    "finding_person_empty_ids": (lambda s: _person(_hyp(s, "H-021"), "p-99901").update(
        not_responsible_reason="Cleared.", not_responsible_evidence_ids=["EV-002"]), "p-99901"),
    "foreign_evidence_id": (lambda s: _person(_hyp(s, "H-021"), "p-99902").update(
        not_responsible_evidence_ids=["EV-041"]), "EV-041"),
    "reason_on_unread_hypothesis": (lambda s: _set_reason(s, "H-040", "p-99905", "Approved in the close."),
                                    "H-040"),
    "wrong_view_url": (lambda s: _evidence(s, "EV-041")["ref"].update(view_url="/records/elsewhere.csv"),
                       "/records/elsewhere.csv"),
    "row_key_on_null_row": (lambda s: _evidence(s, "EV-002")["ref"].update(row_key="x"), "row_key"),
    "missing_record_file": (lambda s: _evidence(s, "EV-041")["ref"].update(
        file="disclosures/nope.csv", view_url="/records/disclosures/nope.csv"), "disclosures/nope.csv"),
    "row_out_of_range": (lambda s: _evidence(s, "EV-041")["ref"].update(row=999), "999"),
    "row_key_mismatch": (lambda s: (_evidence(s, "EV-041")["ref"].update(row_key="1999-01-01"),
                                    _link(s, "EV-041").update(declared_on="1999-01-01")), "1999-01-01"),
    "passage_not_in_file": (lambda s: _evidence(s, "EV-042")["ref"].update(
        passage="Nothing like this is in the policy."), "Nothing like this"),
    "passage_file_missing": (lambda s: _evidence(s, "EV-042")["ref"].update(
        file="policy/NOPE.html", view_url="/records/policy/NOPE.html"), "policy/NOPE.html"),
    "declared_link_not_on_register": (lambda s: _link(s, "EV-014").update(
        declared=True, declared_on="2024-04-15"), "EV-014"),
    "declared_on_differs_from_row": (lambda s: _link(s, "EV-041").update(declared_on="2025-12-31"),
                                     "2025-12-31"),
    "declared_late_wrong": (lambda s: _link(s, "EV-041").update(declared_late=True), "declared_late"),
}


@pytest.mark.parametrize("name", sorted(REF_MUTATIONS))
def test_check_references_reports_each_rule(golden_snapshot, name):
    mutate, expected = REF_MUTATIONS[name]
    assert check_references(Snapshot.model_validate(golden_snapshot), records_root=RECORDS) == []
    broken = copy.deepcopy(golden_snapshot)
    mutate(broken)
    problems = check_references(Snapshot.model_validate(broken), records_root=RECORDS)
    assert any(expected in p for p in problems), problems


def test_check_references_without_root_skips_file_checks(golden_snapshot):
    broken = copy.deepcopy(golden_snapshot)
    _evidence(broken, "EV-041")["ref"]["row"] = 999
    assert check_references(Snapshot.model_validate(broken)) == []


@pytest.mark.parametrize("path", [
    "", "../../etc/passwd", "/etc/passwd", "..\\..\\secret.csv", "C:\\Windows\\win.ini", "C:/x.csv",
    "./a.csv", "a//b.csv", "a/./b.csv", "a/../b.csv", "a/\x00b", "a/b\nc.csv", "dir/",
])
def test_unsafe_record_paths_rejected(contract_snapshot, path):
    from auditclue.contract import records_view_url

    contract_snapshot["policies"][0]["ref"]["file"] = path
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)
    contract_snapshot["policies"][0]["ref"]["file"] = "company/authority-matrix.csv"
    contract_snapshot["policies"][1]["ref"]["file"] = path
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)
    with pytest.raises(ValueError):
        records_view_url(path)


@pytest.mark.parametrize("row", [0, -3])
def test_record_row_below_one_rejected(contract_snapshot, row):
    contract_snapshot["policies"][0]["ref"]["row"] = row
    with pytest.raises(ValidationError):
        Snapshot.model_validate(contract_snapshot)


@pytest.mark.parametrize("path,url", [
    ("disclosures/all.csv", "/records/disclosures/all.csv"),
    ("dir with space/Zürich ñ.csv", "/records/dir%20with%20space/Z%C3%BCrich%20%C3%B1.csv"),
    ("a%2Fb?#.csv", "/records/a%252Fb%3F%23.csv"),
])
def test_records_view_url_encodes_and_round_trips(path, url):
    from urllib.parse import unquote

    from auditclue.contract import records_view_url

    assert records_view_url(path) == url
    assert unquote(url.removeprefix("/records/")) == path


def test_records_csv_parser_accepts_crlf_and_lf():
    from auditclue.contract import read_records_csv

    text = "Record,Supplier list\r\nSource,X\r\n\r\nSupplier ID,Name\r\ns-1,A\r\ns-2,B\r\n"
    for t in (text, text.replace("\r\n", "\n")):
        preamble, header, rows = read_records_csv(t)
        assert preamble == [["Record", "Supplier list"], ["Source", "X"]]
        assert header == ["Supplier ID", "Name"] and rows == [["s-1", "A"], ["s-2", "B"]]
    preamble, header, rows = read_records_csv("path,kind\r\na.csv,company\r\n")  # index: no preamble
    assert preamble == [] and header == ["path", "kind"] and rows == [["a.csv", "company"]]


def test_golden_csv_files_use_crlf_like_the_real_records():
    csvs = list(RECORDS.rglob("*.csv")) + list((GOLDEN / "documents").glob("*.csv"))
    assert csvs
    for path in csvs:
        raw = path.read_bytes()
        assert b"\r\n" in raw and raw.replace(b"\r\n", b"").count(b"\n") == 0, path


@pytest.mark.parametrize("person", [
    {"person_id": "p", "roles": ["approver"], "not_responsible_reason": ""},
    {"person_id": "p", "roles": ["approver"], "not_responsible_reason": "   "},
    {"person_id": "p", "roles": ["approver"], "not_responsible_evidence_ids": ["EV-1"]},
    {"person_id": "p", "roles": ["approver"], "not_responsible_reason": "x", "not_responsible_evidence_ids": []},
])
def test_not_responsible_shape_rules(person):
    from auditclue.contract import HypothesisPerson

    with pytest.raises(ValidationError):
        HypothesisPerson.model_validate(person)


@pytest.mark.parametrize("link", [
    {"type": "t", "evidence_id": "E", "declared": True},
    {"type": "t", "evidence_id": "E", "declared": False, "declared_late": False},
    {"type": "t", "evidence_id": "E", "declared_late": True},
])
def test_hidden_link_declared_shape_rules(link):
    from auditclue.contract import HiddenLink

    with pytest.raises(ValidationError):
        HiddenLink.model_validate(link)


def test_golden_is_contract_03(golden_snapshot):
    assert golden_snapshot["contract_version"] == "0.3"
    assert all(e.get("memo") for e in golden_snapshot["entries"])


def test_golden_record_refs_resolve_to_record_files(golden_snapshot):
    from urllib.parse import quote

    from auditclue.contract import read_records_csv

    listed = {r[0] for r in read_records_csv((RECORDS / "index.csv").read_bytes().decode("utf-8"))[2]}
    refs = [r for r in _all_refs(golden_snapshot) if r["type"] in ("row", "passage")]
    kinds = set()
    for ref in refs:
        assert ref["file"] in listed, ref
        assert (RECORDS / ref["file"]).is_file(), ref
        assert ref["view_url"] == "/records/" + quote(ref["file"], safe="/")
        kinds.add(Path(ref["file"]).suffix)
        if ref["type"] == "row" and ref["row"] is not None:
            rows = _records_rows(ref["file"])
            assert 1 <= ref["row"] <= len(rows), ref
            assert rows[ref["row"] - 1][0] == ref["row_key"], ref
        if ref["type"] == "row" and ref["row"] is None:
            assert "row_key" not in ref
        if ref["type"] == "passage":
            from auditclue.contract import record_text

            assert ref["passage"] in record_text(RECORDS / ref["file"])
    assert {".csv", ".html"} <= kinds
    for rel in listed:
        assert (RECORDS / rel).is_file(), rel
        if rel.endswith(".csv"):
            preamble = read_records_csv((RECORDS / rel).read_bytes().decode("utf-8"))[0]
            assert preamble and preamble[0][0] == "Record"


def test_golden_csv_notes_name_the_right_rows(golden_snapshot):
    docs = {d["document_id"]: d for d in golden_snapshot["documents"] if d["document_id"]}
    checked = 0
    for h in golden_snapshot["hypotheses"]:
        for ev in h["supporting_evidence"] + h["counter_evidence"]:
            ref = ev["ref"]
            if ref["type"] != "field" or not docs[ref["document_id"]]["filename"].endswith(".csv"):
                continue
            from auditclue.contract import read_records_csv

            raw = (GOLDEN / "documents" / docs[ref["document_id"]]["filename"]).read_bytes()
            table = read_records_csv(raw.decode("utf-8"))[2]
            for n, name in re.findall(r"row (\d+) \(([^)]+)\)", ref.get("note", "")):
                assert table[int(n) - 1][1] == name, (ev["evidence_id"], n, name)
                checked += 1
    assert checked >= 2


def test_golden_hidden_links_declared_and_undeclared(golden_snapshot):
    links = [link for e in golden_snapshot["edges"] for link in e["hidden_links"]]
    assert any(link.get("declared") is True and link.get("declared_on") and "declared_late" in link
               for link in links)
    assert any(link.get("declared") is False for link in links)
    assert all("declared" in link for link in links)  # 0.3 golden always says whether the register was checked


def test_golden_not_responsible_reasons(golden_snapshot):
    finding_people = {(f["hypothesis_id"], f["person_id"]) for f in golden_snapshot["findings"]}
    with_findings = {f["hypothesis_id"] for f in golden_snapshot["findings"]}
    reasons = []
    for h in golden_snapshot["hypotheses"]:
        for p in h["persons"]:
            key = (h["hypothesis_id"], p["person_id"])
            if key in finding_people:
                assert "not_responsible_reason" not in p, key
            elif h["hypothesis_id"] in with_findings or h["state"] == "CLEARED_FOR_HYPOTHESIS":
                assert p.get("not_responsible_reason"), key
            if p.get("not_responsible_reason"):
                reasons.append(p["not_responsible_reason"])
    h040 = _hyp(golden_snapshot, "H-040")
    assert not any("not_responsible_reason" in p or "not_responsible_evidence_ids" in p for p in h040["persons"])
    text = "\n".join(reasons)
    for kind in ("Keyed the entries", "Declared the interest", "delegation on record", "household contact"):
        assert kind in text, kind


def test_golden_accusation_rows_follow_findings(golden_snapshot):
    expected = {f["finding_id"] for f in golden_snapshot["findings"]
                if f["verification_status"] == "passed" and f["review"]["decision"] != "rejected"}
    assert {a["finding_id"] for a in golden_snapshot["accusations"]} == expected


def test_golden_score_changes_are_explained(golden_events):
    rankings = [i for i, e in enumerate(golden_events) if e["type"] == "ranking"]
    for a, b in zip(rankings, rankings[1:]):
        before = {t["hypothesis_id"]: t["topsis_score"] for t in golden_events[a]["top"]}
        after = {t["hypothesis_id"]: t["topsis_score"] for t in golden_events[b]["top"]}
        moved_by_evidence = {
            e["hypothesis_id"] for e in golden_events[a:b]
            if e["type"] == "state_change" and e.get("evidence_points_before") != e.get("evidence_points_after")
        }
        for h in before.keys() & after.keys():
            if before[h] != after[h]:
                assert h in moved_by_evidence, (golden_events[b]["seq"], h)


def test_golden_rule_results_cover_every_scheme(golden_snapshot, golden_events):
    last: dict[str, int] = {}
    for e in golden_events:
        if e["type"] == "rule_result":
            last[e["rule_id"]] = e["hypotheses"]
    for scheme in {h["scheme"] for h in golden_snapshot["hypotheses"]}:
        n = sum(h["scheme"] == scheme for h in golden_snapshot["hypotheses"])
        assert last.get(scheme, 0) >= n, scheme


def test_golden_names_do_not_leak_into_practice_data(golden_snapshot):
    import csv
    import io

    company = Path(__file__).parent.parent / "data" / "practice" / "records" / "company"
    if not (company / "staff-directory.csv").is_file():
        pytest.skip("practice records not present")

    def rows(name: str) -> list[dict]:
        text = (company / name).read_text(encoding="utf-8").split("\n\n", 1)[1]
        return list(csv.DictReader(io.StringIO(text)))

    staff = rows("staff-directory.csv")
    real_full = {r["Name"] for r in staff}
    real_surnames = {r["Name"].split()[-1] for r in staff}
    real_first_init = {tuple(r["Name"].split()[:2]) for r in staff}
    real_ids = {r["Person ID"] for r in staff} | {r["Employee no"] for r in staff}
    real_company_words = {r["Name"].split()[0] for f in ("supplier-list.csv", "customer-list.csv")
                          for r in rows(f)}
    for n in golden_snapshot["nodes"]:
        if n["kind"] == "person":
            parts = n["label"].split()
            assert n["label"] not in real_full
            assert parts[-1] not in real_surnames, n["label"]
            assert tuple(parts[:2]) not in real_first_init, n["label"]
            assert n["person_id"] not in real_ids and n["employee_no"] not in real_ids
        elif n["subject_kind"] == "employee":
            parts = n["label"].split()
            assert parts[-1] not in real_surnames and tuple(parts[:2]) not in real_first_init, n["label"]
        else:
            assert n["label"].split()[0] not in real_company_words, n["label"]
    for rel in ("company/supplier-list.csv", "customer-list.csv"):
        if (RECORDS / rel).is_file():
            for row in _records_rows(rel):
                assert row[1].split()[0] not in real_company_words, row


def test_contract_module_does_not_import_fcntl_at_import_time():
    import auditclue.contract as contract

    assert "fcntl" not in vars(contract)


def test_runlog_without_fcntl_warns_and_appends(tmp_path, monkeypatch):
    import sys

    import auditclue.contract as contract

    monkeypatch.setitem(sys.modules, "fcntl", None)  # import fcntl -> ImportError
    monkeypatch.setattr(contract, "_FCNTL_WARNED", False)
    log = RunLog(tmp_path)
    with pytest.warns(RuntimeWarning, match="fcntl"):
        assert log.append(_end(0)) == 1
    assert log.append(_end(1)) == 2
    assert [e["seq"] for e in log.read()] == [1, 2]


# --- contract 0.3 fix round 2 -----------------------------------------------------------------


def _move_h031_entries(s: dict, date: str) -> None:
    for e in s["entries"]:
        if e["entry_id"] in _hyp(s, "H-031")["entry_ids"]:
            e["date"] = date


def test_declared_late_required_when_entries_are_dated(golden_snapshot):
    broken = copy.deepcopy(golden_snapshot)
    _move_h031_entries(broken, "2024-01-10")  # before the filing date 2024-04-15: late
    del _link(broken, "EV-041")["declared_late"]
    problems = check_references(Snapshot.model_validate(broken))
    assert any("declared_late" in p and "EV-041" in p for p in problems), problems


def test_declared_late_must_be_absent_without_dated_entries(golden_snapshot):
    broken = copy.deepcopy(golden_snapshot)
    h031 = _hyp(broken, "H-031")
    gone = set(h031["entry_ids"])
    h031["entry_ids"] = []
    for h in broken["hypotheses"]:
        for ev in h["supporting_evidence"] + h["counter_evidence"]:
            if ev["ref"]["type"] == "entries":
                ev["ref"]["entry_ids"] = [x for x in ev["ref"]["entry_ids"] if x not in gone] or ["GJ-2025-0099101"]
    problems = check_references(Snapshot.model_validate(broken))
    assert any("declared_late" in p and "no dated entries" in p for p in problems), problems
    del _link(broken, "EV-041")["declared_late"]
    assert not any("declared_late" in p for p in check_references(Snapshot.model_validate(broken)))


@pytest.mark.parametrize("passage", [
    "Limit: 500.00 per claim (see POL-EXP).",   # the document rule: tags removed
    "Limit: 500 .00 per claim ( see POL-EXP).",  # the spaced variant
    "Limit:500.00 per claim(see POL-EXP).",
    "A B", "AB",                                 # glued table cells
    "per claim (see…",                           # a cut passage
])
def test_passage_locator_is_whitespace_insensitive(tmp_path, passage):
    from auditclue.contract import passage_found, record_text

    page = tmp_path / "p.html"
    page.write_text("<p>Limit: <b>500</b>.00 per claim (<em>see</em> POL-EXP).</p>"
                    "<table><tr><td>A</td><td>B</td></tr></table>", encoding="utf-8")
    assert passage_found(passage, record_text(page))


def test_passage_locator_still_rejects_other_text(tmp_path):
    from auditclue.contract import passage_found, record_text

    page = tmp_path / "p.html"
    page.write_text("<p>Limit: <b>500</b>.00 per claim</p>", encoding="utf-8")
    assert not passage_found("Limit: 600.00 per claim", record_text(page))
    assert not passage_found("…", record_text(page))


def _root_with(tmp_path: Path, rel: str, data: bytes) -> Path:
    import shutil

    root = tmp_path / "records"
    shutil.copytree(RECORDS, root)
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data)
    with open(root / "index.csv", "ab") as f:
        f.write(f"{rel},policy,X,Test\r\n".encode())
    return root


def _with_passage_ref(snapshot: dict, rel: str) -> dict:
    s = copy.deepcopy(snapshot)
    ref = _evidence(s, "EV-042")["ref"]
    ref.update(file=rel, view_url="/records/" + rel)
    return s


@pytest.mark.parametrize("rel,data,expected", [
    ("policy/EMPTY.pdf", b"%PDF-1.4\n%%EOF\n", "policy/EMPTY.pdf"),            # broken PDF
    ("policy/LATIN.html", "<p>Café</p>".encode("latin-1"), "policy/LATIN.html"),  # not UTF-8
])
def test_unreadable_record_files_are_reported_not_raised(tmp_path, golden_snapshot, rel, data, expected):
    root = _root_with(tmp_path, rel, data)
    problems = check_references(Snapshot.model_validate(_with_passage_ref(golden_snapshot, rel)), records_root=root)
    assert any(expected in p for p in problems), problems


def test_record_without_text_is_reported(tmp_path, golden_snapshot):
    rel = "policy/BLANK.html"
    root = _root_with(tmp_path, rel, b"<html><body><img src='scan.png'></body></html>")
    problems = check_references(Snapshot.model_validate(_with_passage_ref(golden_snapshot, rel)), records_root=root)
    assert any("no text" in p and rel in p for p in problems), problems


def test_row_without_row_key_is_reported_with_root(golden_snapshot):
    broken = copy.deepcopy(golden_snapshot)
    ref = _evidence(broken, "EV-007")["ref"]
    ref["row"] = 1
    del ref["row_key"]
    assert check_references(Snapshot.model_validate(broken)) == []
    problems = check_references(Snapshot.model_validate(broken), records_root=RECORDS)
    assert any("row_key" in p and "EV-007" in p for p in problems), problems


def test_records_csv_with_bom_parses(tmp_path):
    from auditclue.contract import read_records_csv

    preamble, header, rows = read_records_csv("﻿Record,X\r\n\r\nA,B\r\n1,2\r\n")
    assert preamble == [["Record", "X"]] and header == ["A", "B"] and rows == [["1", "2"]]
