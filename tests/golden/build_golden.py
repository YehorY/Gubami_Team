"""Build the golden mock files for the frontend (contract v0.2).

    uv run python tests/golden/build_golden.py          # rewrites tests/golden/

Writes `snapshot.json`, `run.jsonl` and two sample documents (`documents/*.html`, `*.csv`).
Everything is invented: people `p-999xx`, company "Mockridge Fabrication, Inc.", suppliers
"Mockvale Supply Co" etc. Nothing comes from data/practice/. Output is deterministic (fixed
timestamps), and every file is validated by `auditclue.contract` before it is written.

The mock case:
- H-021 phantom_supplier, Mockvale Supply Co: READY_FOR_REVIEW, finding F-004 passed, review
  pending. Dana Q. Mockford approved; Robin X. Sampleton (AP clerk) keyed every entry but has
  no interest and stays grey ("the clerk next to the culprit").
- H-022 split_purchases, same supplier: SUSPICION.
- H-009 ghost_payroll, payee Morgan E. Phantomly: ACCUSED on practice, practice_result filled.
- H-031 fast_payment, Brightmock Cleaning LLC: CLEARED_FOR_HYPOTHESIS by a declared interest.
- H-040 period_end_sales, Fauxton Retail Group: SUSPICION, its document request was rejected.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from auditclue.contract import RunLog, Snapshot, check_references, write_snapshot  # noqa: E402

RUN_ID = "2026-11-28T09-00-00Z"
DOC_HTML_ID = "doc-99990000000000000a01"
DOC_CSV_ID = "doc-99990000000000000c01"
DOC_HTML = f"{DOC_HTML_ID}__payee_setup-ACCT-999900004471.html"
DOC_CSV = f"{DOC_CSV_ID}__payroll_register-2025-07.csv"

MOCKVALE = "S:Mockvale Supply Co"
PHANTOM = "S:Morgan E. Phantomly"
BRIGHT = "S:Brightmock Cleaning LLC"
FAUXTON = "S:Fauxton Retail Group"
STUBBARD = "S:Stubbard Properties Ltd"

HTML_TEXT = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Payee setup record ACCT-999900004471</title>
<style>
body{font-family:Helvetica,Arial,sans-serif;font-size:10pt;color:#1c1e21;margin:32pt}
h1{font-size:15pt;margin:0 0 4pt}
.lb{font-size:7pt;text-transform:uppercase;letter-spacing:.07em;color:#676c74}
table{border-collapse:collapse;width:100%;margin-top:12pt}
td,th{border-bottom:.5pt solid #d3d6db;padding:4pt 6pt;text-align:left;vertical-align:top}
th{width:34%;font-weight:600}
.foot{margin-top:18pt;font-size:7pt;color:#777b82}
</style>
</head>
<body>
<div class="lb">Mockridge Fabrication, Inc. &middot; Treasury</div>
<h1>Payee setup record</h1>
<div class="lb">Record ACCT-999900004471 &middot; page 1 of 1</div>
<table>
<tr><th>Payee</th><td>Mockvale Supply Co</td></tr>
<tr><th>Payee type</th><td>Supplier</td></tr>
<tr><th>Supplier ID</th><td>&ndash; (not on supplier list)</td></tr>
<tr><th>Registry no</th><td>&ndash;</td></tr>
<tr><th>Remittance address</th><td>PO Box 9921; Mockvale</td></tr>
<tr><th>Bank account</th><td data-field="bank_account">ACCT-999900004471</td></tr>
<tr><th>Account holder</th><td>Mockvale Supply Co</td></tr>
<tr><th>Requested by</th><td>Dana Q. Mockford (p-99901), Purchasing manager</td></tr>
<tr><th>Keyed by</th><td>Robin X. Sampleton (p-99902), Accounts payable specialist</td></tr>
<tr><th>Set up on</th><td>2025-05-30</td></tr>
<tr><th>Call-back verification</th><td>Not recorded</td></tr>
</table>
<p class="foot">Mock document for frontend development. All names and numbers are invented.</p>
</body>
</html>
"""

CSV_TEXT = """Record,Payroll register
Source,"Mockridge Fabrication, Inc."
Number,2025-07

Employee no,Name,Department,Pay date,Gross pay,Net pay,Pay account
900001,Dana Q. Mockford,Purchasing,2025-07-31,7400.00,5480.00,ACCT-999900004471
900002,Robin X. Sampleton,Finance,2025-07-31,4300.00,3310.00,ACCT-999900002208
900003,Casey L. Placeholder,Payroll,2025-07-31,5100.00,3890.00,ACCT-999900007719
900004,Avery N. Testwell,Facilities,2025-07-31,6200.00,4650.00,ACCT-999900003315
900005,Riley B. Examplestein,Finance,2025-07-31,9800.00,7010.00,ACCT-999900005562
900006,Quinn D. Dummyworth,Sales,2025-07-31,6900.00,5120.00,ACCT-999900006640
900017,Morgan E. Phantomly,Operations,2025-07-31,5450.00,4200.00,ACCT-999900007719
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lines(n: int, debit_account: str, credit_account: str, amount: float) -> list[dict]:
    return [
        {"line_id": f"JEL-0099{n:04d}", "account": debit_account, "debit": amount, "credit": None},
        {"line_id": f"JEL-0099{n + 1:04d}", "account": credit_account, "debit": None, "credit": amount},
    ]


def _entry(entry_id, date, source, subject, invoice, amount, preparer, approver, rules,
           request_id, line_no, debit_acc, credit_acc) -> dict:
    return {
        "entry_id": entry_id, "date": date, "source": source, "subject_id": subject,
        "invoice_no": invoice, "amount": amount, "preparer_id": preparer, "approver_id": approver,
        "rule_ids": rules, "requested": request_id is not None, "request_id": request_id,
        "lines": _lines(line_no, debit_acc, credit_acc, amount),
    }


def _entries() -> list[dict]:
    office, ap, cash = "OFFICE 001 Office and supplies", "AP 001 Accounts payable", "CASH 001 Operating bank"
    wages, fac = "PAYROLL 001 Salaries and wages", "FAC 001 Cleaning and facilities"
    ar, rev = "AR 001 Accounts receivable", "REV 001 Product sales"
    mv = ["phantom_supplier", "split_purchases"]
    return [
        _entry("GJ-2025-0099101", "2025-06-12", "Accounts Payable", MOCKVALE, "MV-0417", 9850.0, "p-99902", "p-99901", mv, "R-007", 10, office, ap),
        _entry("GJ-2025-0099102", "2025-06-19", "Accounts Payable", MOCKVALE, "MV-0422", 9900.0, "p-99902", "p-99901", mv, "R-007", 12, office, ap),
        _entry("GJ-2025-0099103", "2025-06-26", "Accounts Payable", MOCKVALE, "MV-0430", 9650.0, "p-99902", "p-99901", mv, None, 14, office, ap),
        _entry("GJ-2025-0099104", "2025-07-22", "Accounts Payable", MOCKVALE, "MV-0446", 9750.0, "p-99902", "p-99901", mv, None, 16, office, ap),
        _entry("GJ-2025-0099201", "2025-07-31", "Payroll", PHANTOM, None, 4200.0, "p-99903", "p-99905", ["ghost_payroll"], "R-005", 20, wages, cash),
        _entry("GJ-2025-0099202", "2025-08-29", "Payroll", PHANTOM, None, 4200.0, "p-99903", "p-99905", ["ghost_payroll"], None, 22, wages, cash),
        _entry("GJ-2025-0099203", "2025-09-30", "Payroll", PHANTOM, None, 4200.0, "p-99903", "p-99905", ["ghost_payroll"], None, 24, wages, cash),
        _entry("GJ-2025-0099301", "2025-12-30", "Sales", FAUXTON, "INV-S-7781", 31400.0, "p-99906", "p-99905", ["period_end_sales"], None, 30, ar, rev),
        _entry("GJ-2025-0099302", "2025-12-31", "Sales", FAUXTON, "INV-S-7782", 26800.0, "p-99906", "p-99905", ["period_end_sales"], None, 32, ar, rev),
        _entry("GJ-2025-0099401", "2025-03-04", "Accounts Payable", BRIGHT, "BC-1102", 3650.0, "p-99902", "p-99904", ["fast_payment"], None, 40, fac, ap),
        _entry("GJ-2025-0099402", "2025-03-31", "Accounts Payable", BRIGHT, "BC-1131", 3650.0, "p-99902", "p-99904", ["fast_payment"], None, 42, fac, ap),
    ]


def _person(pid, name, no, title, risk, state) -> dict:
    return {"node_id": pid, "kind": "person", "label": name, "person_id": pid, "employee_no": no,
            "title": title, "risk_points": risk, "state": state}


def _subject(sid, kind, in_registry, risk, state) -> dict:
    return {"node_id": sid, "kind": "subject", "subject_kind": kind, "label": sid[2:], "subject_id": sid,
            "in_registry": in_registry, "risk_points": risk, "state": state}


def _edge(pid, sid, entries, state, preparer=0, approver=0, beneficiary=0, interested=False,
          hidden=(), count=None, total=None) -> dict:
    mine = [e for e in entries if e["subject_id"] == sid and pid in (e["preparer_id"], e["approver_id"])]
    return {
        "edge_id": f"{pid}|{sid}", "person_id": pid, "subject_id": sid,
        "roles": {"preparer": preparer, "approver": approver, "beneficiary": beneficiary,
                  "interested_party": interested},
        "entry_count": count if count is not None else len(mine),
        "total_amount": total if total is not None else round(sum(e["amount"] for e in mine), 2),
        "state": state,
        "hidden_links": [{"type": t, "evidence_id": ev} for t, ev in hidden],
    }


def _ev(evidence_id, kind, source, level, summary, ref) -> dict:
    return {"evidence_id": evidence_id, "kind": kind, "source": source, "level": level,
            "summary": summary, "ref": ref}


MV_ENTRIES = ["GJ-2025-0099101", "GJ-2025-0099102", "GJ-2025-0099103", "GJ-2025-0099104"]
PAY_ENTRIES = ["GJ-2025-0099201", "GJ-2025-0099202", "GJ-2025-0099203"]
F002_REASONING = (
    "Casey L. Placeholder (p-99903), payroll administrator, keyed three monthly payroll payments "
    "(July to September 2025, 12,600.00 USD) to Morgan E. Phantomly, employee no 900017, who is "
    f"not in the personnel register. Payroll register {DOC_CSV_ID} shows those payments going to "
    "account ACCT-999900007719, the same account on which Casey L. Placeholder is paid."
)
F004_REASONING = (
    "Dana Q. Mockford (p-99901), purchasing manager, approved 4 payments in June and July 2025 "
    "(39,150.00 USD) to Mockvale Supply Co, a supplier not on the company's supplier list. Payee "
    f"setup record {DOC_HTML_ID} shows the supplier's bank account ACCT-999900004471, the account "
    "on which Dana Q. Mockford is paid. She requested the payee setup herself."
)


def _hypotheses() -> list[dict]:
    no_supplier = {"type": "row", "file": "company/supplier-list.csv", "row": None, "note": "no match"}
    return [
        {
            "hypothesis_id": "H-021", "subject_id": MOCKVALE, "scheme": "phantom_supplier",
            "entry_ids": MV_ENTRIES, "state": "READY_FOR_REVIEW", "topsis_score": 0.81, "rank": None,
            "evidence_points": 39,
            "severity": {"suspected_exposure": 39150.0, "verified_loss": 39150.0, "duration_days": 40,
                         "flagged_entry_count": 4},
            "persons": [{"person_id": "p-99901", "roles": ["approver", "interested_party"]},
                        {"person_id": "p-99902", "roles": ["preparer"]}],
            "supporting_evidence": [
                _ev("EV-002", "supporting", "registry", 3,
                    "Supplier paid 4 times in 2025 but absent from the supplier list", no_supplier),
                _ev("EV-005", "supporting", "history", 2, "Paid 3 days after invoice against 30-day terms",
                    {"type": "entries", "entry_ids": ["GJ-2025-0099101", "GJ-2025-0099103"]}),
                _ev("EV-014", "supporting", "document", 4,
                    "Supplier bank account equals the payroll account of p-99901",
                    {"type": "field", "document_id": DOC_HTML_ID, "page": 1, "field": "bank_account",
                     "document_value": "…4471", "registry_value": "…4471"}),
            ],
            "counter_evidence": [],
            "gaps": ["GJ-2025-0099102: invoice unavailable"],
            "policy_refs": ["payment_terms_days"], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-022", "subject_id": MOCKVALE, "scheme": "split_purchases",
            "entry_ids": MV_ENTRIES, "state": "SUSPICION", "topsis_score": 0.77, "rank": 1,
            "evidence_points": 18,
            "severity": {"suspected_exposure": 39150.0, "verified_loss": None, "duration_days": 40,
                         "flagged_entry_count": 4},
            "persons": [{"person_id": "p-99901", "roles": ["approver"]},
                        {"person_id": "p-99902", "roles": ["preparer"]}],
            "supporting_evidence": [
                _ev("EV-006", "supporting", "history", 2,
                    "Four invoices of 9,650 to 9,900 in six weeks, each just under the 10,000 approval limit",
                    {"type": "entries", "entry_ids": MV_ENTRIES}),
                _ev("EV-007", "supporting", "registry", 3, "Purchasing manager approval limit is 10,000 USD",
                    {"type": "row", "file": "company/authority-matrix.csv", "row": 6}),
            ],
            "counter_evidence": [],
            "gaps": [],
            "policy_refs": ["approval_limit:purchasing_manager"], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-009", "subject_id": PHANTOM, "scheme": "ghost_payroll",
            "entry_ids": PAY_ENTRIES, "state": "ACCUSED", "topsis_score": 0.74, "rank": None,
            "evidence_points": 41,
            "severity": {"suspected_exposure": 12600.0, "verified_loss": 12600.0, "duration_days": 61,
                         "flagged_entry_count": 3},
            "persons": [{"person_id": "p-99903", "roles": ["preparer", "interested_party"]},
                        {"person_id": "p-99905", "roles": ["approver"]}],
            "supporting_evidence": [
                _ev("EV-030", "supporting", "registry", 3,
                    "Payee employee no 900017 is not in the personnel register",
                    {"type": "row", "file": "company/staff-directory.csv", "row": None, "note": "no match"}),
                _ev("EV-031", "supporting", "document", 4,
                    "Payroll register pays Morgan E. Phantomly into the account on which p-99903 is paid",
                    {"type": "field", "document_id": DOC_CSV_ID, "page": None, "field": "Pay account",
                     "document_value": "…7719", "registry_value": "…7719",
                     "note": "row 7 (Morgan E. Phantomly) vs row 3 (Casey L. Placeholder)"}),
            ],
            "counter_evidence": [],
            "gaps": [],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-031", "subject_id": BRIGHT, "scheme": "fast_payment",
            "entry_ids": ["GJ-2025-0099401", "GJ-2025-0099402"], "state": "CLEARED_FOR_HYPOTHESIS",
            "topsis_score": 0.44, "rank": None, "evidence_points": 4,
            "severity": {"suspected_exposure": 7300.0, "verified_loss": None, "duration_days": 27,
                         "flagged_entry_count": 2},
            "persons": [{"person_id": "p-99904", "roles": ["approver", "interested_party"]},
                        {"person_id": "p-99902", "roles": ["preparer"]}],
            "supporting_evidence": [
                _ev("EV-040", "supporting", "history", 2,
                    "Paid 2 and 3 days after invoice against 30-day terms; approver is related to the owner",
                    {"type": "entries", "entry_ids": ["GJ-2025-0099401", "GJ-2025-0099402"]}),
            ],
            "counter_evidence": [
                _ev("EV-041", "counter", "registry", 3,
                    "Avery N. Testwell declared in 2024 that a relative owns Brightmock Cleaning LLC; "
                    "the controller approved the declaration",
                    {"type": "row", "file": "disclosures/declarations-of-interest.csv", "row": 7}),
                _ev("EV-042", "counter", "registry", 3,
                    "Supplier list sets 7-day terms for Brightmock Cleaning LLC, so the payments were on time",
                    {"type": "row", "file": "company/supplier-list.csv", "row": 41}),
            ],
            "gaps": [],
            "policy_refs": ["payment_terms_days"], "disclosure_refs": ["EV-041"], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-040", "subject_id": FAUXTON, "scheme": "period_end_sales",
            "entry_ids": ["GJ-2025-0099301", "GJ-2025-0099302"], "state": "SUSPICION",
            "topsis_score": 0.49, "rank": 2, "evidence_points": 9,
            "severity": {"suspected_exposure": 58200.0, "verified_loss": None, "duration_days": 1,
                         "flagged_entry_count": 2},
            "persons": [{"person_id": "p-99906", "roles": ["preparer"]},
                        {"person_id": "p-99905", "roles": ["approver"]}],
            "supporting_evidence": [
                _ev("EV-050", "supporting", "history", 1,
                    "Two sales on 30 and 31 December make up 41% of the year's revenue from Fauxton Retail Group",
                    {"type": "entries", "entry_ids": ["GJ-2025-0099301", "GJ-2025-0099302"]}),
            ],
            "counter_evidence": [],
            "gaps": ["GJ-2025-0099301: document request rejected (no_evidence)"],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": [],
        },
    ]


def build_snapshot(html_sha: str, csv_sha: str) -> dict:
    entries = _entries()
    return {
        "contract_version": "0.2",
        "run_id": RUN_ID,
        "generated_at": "2026-11-28T09:21:30Z",
        "profile": "practice",
        "dataset": "practice",
        "step": 8,
        "labels": {"company": "Mockridge Fabrication, Inc.", "person_label": "Employee",
                   "subject_label": "Counterparty", "currency": "USD", "person_level": True},
        "budget": {"unit": "entries", "cap": 300, "spent": 3, "floor": 6, "control_reserved": 30,
                   "control_spent": 0},
        "stage0": {
            "ledger_lines": 107930, "entries": 45165,
            "parse_rate_by_source": {"Accounts Payable": 0.998, "Cash Disbursements": 1.0, "Payroll": 1.0,
                                     "Expense Claims": 1.0, "Sales": 0.995},
            "active_rules": ["phantom_supplier", "fast_payment", "split_purchases", "duplicate_payments",
                             "ghost_payroll", "period_end_sales"],
            "disabled_rules": [{"rule_id": "price_drift", "missing": ["unit_price"]},
                               {"rule_id": "costs_as_assets", "missing": ["asset_register"]}],
        },
        "policies": [
            {"policy_id": "approval_limit:controller", "value": 250000.0, "source": "registry",
             "ref": {"type": "row", "file": "company/authority-matrix.csv", "row": 4}},
            {"policy_id": "approval_limit:purchasing_manager", "value": 10000.0, "source": "registry",
             "ref": {"type": "row", "file": "company/authority-matrix.csv", "row": 6}},
            {"policy_id": "payment_terms_days", "value": 30, "source": "config",
             "ref": {"type": "passage", "file": "company/policy-pay.pdf", "page": 2,
                     "passage": "Supplier invoices are paid on 30-day terms unless the supplier list states otherwise."}},
            {"policy_id": "expense_receipt_threshold", "value": None, "source": "unknown", "ref": None},
        ],
        "nodes": [
            _person("p-99901", "Dana Q. Mockford", "900001", "Purchasing manager", 39, "READY_FOR_REVIEW"),
            _person("p-99902", "Robin X. Sampleton", "900002", "Accounts payable specialist", 0, "UNFLAGGED"),
            _person("p-99903", "Casey L. Placeholder", "900003", "Payroll administrator", 41, "ACCUSED"),
            _person("p-99904", "Avery N. Testwell", "900004", "Facilities manager", 4, "CLEARED_FOR_HYPOTHESIS"),
            _person("p-99905", "Riley B. Examplestein", "900005", "Controller", 0, "UNFLAGGED"),
            _person("p-99906", "Quinn D. Dummyworth", "900006", "Key account manager", 9, "SUSPICION"),
            _subject(MOCKVALE, "supplier", False, 39, "READY_FOR_REVIEW"),
            _subject(PHANTOM, "employee", False, 41, "ACCUSED"),
            _subject(BRIGHT, "supplier", True, 4, "CLEARED_FOR_HYPOTHESIS"),
            _subject(FAUXTON, "customer", True, 9, "SUSPICION"),
            _subject(STUBBARD, "landlord", True, 0, "UNFLAGGED"),
        ],
        "edges": [
            _edge("p-99901", MOCKVALE, entries, "READY_FOR_REVIEW", approver=4, interested=True,
                  hidden=[("supplier_bank_matches_employee", "EV-014")]),
            _edge("p-99902", MOCKVALE, entries, "UNFLAGGED", preparer=4),
            _edge("p-99903", PHANTOM, entries, "ACCUSED", preparer=3, interested=True,
                  hidden=[("payee_bank_matches_employee", "EV-031")]),
            _edge("p-99905", PHANTOM, entries, "UNFLAGGED", approver=3),
            _edge("p-99904", BRIGHT, entries, "CLEARED_FOR_HYPOTHESIS", approver=2, interested=True,
                  hidden=[("declared_interest", "EV-041")]),
            _edge("p-99902", BRIGHT, entries, "UNFLAGGED", preparer=2),
            _edge("p-99906", FAUXTON, entries, "SUSPICION", preparer=2),
            _edge("p-99905", FAUXTON, entries, "UNFLAGGED", approver=2),
            _edge("p-99902", STUBBARD, entries, "UNFLAGGED", preparer=12, count=12, total=144000.0),
            _edge("p-99905", STUBBARD, entries, "UNFLAGGED", approver=12, count=12, total=144000.0),
        ],
        "entries": entries,
        "hypotheses": _hypotheses(),
        "documents": [
            {"document_id": DOC_CSV_ID, "request_id": "R-005", "entry_id": "GJ-2025-0099201",
             "filename": DOC_CSV, "content_type": "text/csv", "status": "served", "parsed_by": "csv",
             "sha256": csv_sha, "view_url": f"/documents/{DOC_CSV_ID}"},
            {"document_id": DOC_HTML_ID, "request_id": "R-007", "entry_id": "GJ-2025-0099101",
             "filename": DOC_HTML, "content_type": "text/html", "status": "served", "parsed_by": "html",
             "sha256": html_sha, "view_url": f"/documents/{DOC_HTML_ID}"},
            {"document_id": None, "request_id": "R-007", "entry_id": "GJ-2025-0099102", "filename": None,
             "content_type": None, "status": "unavailable", "parsed_by": "none",
             "reason": "Invoice not on file"},
        ],
        "findings": [
            {
                "finding_id": "F-002", "hypothesis_id": "H-009", "person_id": "p-99903",
                "responsibility_basis": ["interested_party", "preparer"],
                "verification_status": "passed", "failed_checks": [],
                "suspected_exposure": 12600.0, "verified_loss": 12600.0, "policy_refs": [],
                "accusation": {"name": "Casey L. Placeholder", "employee_id": "p-99903",
                               "transaction_ids": PAY_ENTRIES, "document_ids": [DOC_CSV_ID],
                               "reasoning": F002_REASONING},
                "review": {"decision": "approved", "reason": None, "at": "2026-11-28T09:18:40Z"},
                "external_status": "accused", "accusation_id": "acc_9999a002",
            },
            {
                "finding_id": "F-004", "hypothesis_id": "H-021", "person_id": "p-99901",
                "responsibility_basis": ["interested_party", "approver"],
                "verification_status": "passed", "failed_checks": [],
                "suspected_exposure": 39150.0, "verified_loss": 39150.0, "policy_refs": ["payment_terms_days"],
                "accusation": {"name": "Dana Q. Mockford", "employee_id": "p-99901",
                               "transaction_ids": MV_ENTRIES, "document_ids": [DOC_HTML_ID],
                               "reasoning": F004_REASONING},
                "review": {"decision": None, "reason": None, "at": None},
                "external_status": "not_accused", "accusation_id": None,
            },
        ],
        "requests": [
            {"request_id": "R-005", "api_request_id": "pbc_9999A005", "step": 5,
             "entry_ids": ["GJ-2025-0099201"], "hypothesis_ids": ["H-009"],
             "selection_reason": "Top hypothesis H-009 (TOPSIS 0.74); one payroll entry is enough to see the pay account",
             "units": 1, "charged": True, "cache_hit": False, "is_control": False},
            {"request_id": "R-007", "api_request_id": "pbc_9999A007", "step": 7,
             "entry_ids": ["GJ-2025-0099101", "GJ-2025-0099102"], "hypothesis_ids": ["H-021", "H-022"],
             "selection_reason": "Top hypothesis H-021 (TOPSIS 0.81); entries serve 2 open hypotheses on the same supplier",
             "units": 2, "charged": True, "cache_hit": False, "is_control": False},
        ],
        "accusations": [
            {"accusation_id": "acc_9999a002", "finding_id": "F-002", "status": "sent",
             "sent_at": "2026-11-28T09:18:44Z", "twofa_mode": "vonage",
             "practice_result": {"correct": True, "found": 1, "culprits": 6, "wrong": 0,
                                 "entries_matched": 3, "entries_cited": 3,
                                 "message": "Correct: 1 of 6 culprits found, 3 of 3 cited entries match."}},
            {"accusation_id": None, "finding_id": "F-004", "status": "not_sent", "sent_at": None,
             "twofa_mode": "vonage", "practice_result": None},
        ],
    }


def build_events() -> list[tuple[str, dict]]:
    """(ts, event without seq/ts/run_id) in run order."""
    mv_top = [{"hypothesis_id": "H-021", "topsis_score": 0.81, "rank": 1},
              {"hypothesis_id": "H-022", "topsis_score": 0.77, "rank": 2},
              {"hypothesis_id": "H-040", "topsis_score": 0.49, "rank": 3}]
    return [
        ("2026-11-28T09:00:00Z", {"type": "run_start", "profile": "practice", "dataset": "practice",
                                  "config_hash": "9999c0ffee01", "unit_cap": 300, "dry_run": False}),
        ("2026-11-28T09:00:04Z", {"type": "stage0", "entries": 45165,
                                  "parse_rate_by_source": {"Accounts Payable": 0.998, "Cash Disbursements": 1.0,
                                                           "Payroll": 1.0, "Expense Claims": 1.0, "Sales": 0.995},
                                  "active_rules": ["phantom_supplier", "fast_payment", "split_purchases",
                                                   "duplicate_payments", "ghost_payroll", "period_end_sales"],
                                  "disabled_rules": [{"rule_id": "price_drift", "missing": ["unit_price"]},
                                                     {"rule_id": "costs_as_assets", "missing": ["asset_register"]}],
                                  "person_level": True}),
        ("2026-11-28T09:00:06Z", {"type": "rule_result", "rule_id": "phantom_supplier", "flags": 4, "hypotheses": 1}),
        ("2026-11-28T09:00:06Z", {"type": "rule_result", "rule_id": "split_purchases", "flags": 4, "hypotheses": 1}),
        ("2026-11-28T09:00:07Z", {"type": "rule_result", "rule_id": "ghost_payroll", "flags": 3, "hypotheses": 1}),
        ("2026-11-28T09:00:07Z", {"type": "rule_result", "rule_id": "fast_payment", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:00:08Z", {"type": "rule_result", "rule_id": "duplicate_payments", "flags": 0, "hypotheses": 0}),
        ("2026-11-28T09:00:08Z", {"type": "rule_result", "rule_id": "period_end_sales", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:01:10Z", {"type": "state_change", "step": 4, "hypothesis_id": "H-031", "from": "SUSPICION",
                                  "to": "CLEARED_FOR_HYPOTHESIS", "evidence_points_before": 12,
                                  "evidence_points_after": 4}),
        # step 5: before/after card for R-005
        ("2026-11-28T09:02:00Z", {"type": "ranking", "step": 5,
                                  "top": [{"hypothesis_id": "H-009", "topsis_score": 0.74, "rank": 1},
                                          {"hypothesis_id": "H-021", "topsis_score": 0.71, "rank": 2},
                                          {"hypothesis_id": "H-022", "topsis_score": 0.66, "rank": 3},
                                          {"hypothesis_id": "H-040", "topsis_score": 0.52, "rank": 4}],
                                  "dropped_criteria": ["cosine_similarity"]}),
        ("2026-11-28T09:02:01Z", {"type": "request", "step": 5, "request_id": "R-005",
                                  "entry_ids": ["GJ-2025-0099201"], "hypothesis_ids": ["H-009"],
                                  "selection_reason": "Top hypothesis H-009 (TOPSIS 0.74); one payroll entry is enough to see the pay account",
                                  "units": 1, "charged": True, "cache_hit": False, "is_control": False,
                                  "budget_spent": 1}),
        ("2026-11-28T09:02:05Z", {"type": "documents", "step": 5, "request_id": "R-005",
                                  "served": [{"document_id": DOC_CSV_ID, "entry_id": "GJ-2025-0099201",
                                              "content_type": "text/csv", "parsed_by": "csv"}],
                                  "unavailable": []}),
        ("2026-11-28T09:02:06Z", {"type": "comparison", "step": 5, "entry_id": "GJ-2025-0099201",
                                  "document_id": DOC_CSV_ID,
                                  "fields": [{"field": "Pay account", "document_value": "…7719",
                                              "registry_value": "…7719", "match": True,
                                              "meaning": "ghost employee paid into the payroll administrator's account"}],
                                  "evidence_ids": ["EV-031"],
                                  "roles_added": [{"person_id": "p-99903", "role": "interested_party"}]}),
        ("2026-11-28T09:02:06Z", {"type": "state_change", "step": 5, "hypothesis_id": "H-009",
                                  "from": "EVIDENCE_REQUESTED", "to": "SUSPICION",
                                  "evidence_points_before": 14, "evidence_points_after": 41}),
        # step 6: after R-005 = before the rejected request
        ("2026-11-28T09:02:07Z", {"type": "ranking", "step": 6,
                                  "top": [{"hypothesis_id": "H-021", "topsis_score": 0.71, "rank": 1},
                                          {"hypothesis_id": "H-022", "topsis_score": 0.66, "rank": 2},
                                          {"hypothesis_id": "H-040", "topsis_score": 0.52, "rank": 3}],
                                  "dropped_criteria": []}),
        ("2026-11-28T09:03:12Z", {"type": "pbc_rejected", "step": 6, "entry_ids": ["GJ-2025-0099301"],
                                  "http_status": 422, "code": "CLARIFICATION_REQUIRED", "reason": "no_evidence",
                                  "units": 0}),
        # step 7: before/after card for R-007
        ("2026-11-28T09:03:13Z", {"type": "ranking", "step": 7, "top": mv_top, "dropped_criteria": []}),
        ("2026-11-28T09:03:14Z", {"type": "request", "step": 7, "request_id": "R-007",
                                  "entry_ids": ["GJ-2025-0099101", "GJ-2025-0099102"],
                                  "hypothesis_ids": ["H-021", "H-022"],
                                  "selection_reason": "Top hypothesis H-021 (TOPSIS 0.81); entries serve 2 open hypotheses on the same supplier",
                                  "units": 2, "charged": True, "cache_hit": False, "is_control": False,
                                  "budget_spent": 3}),
        ("2026-11-28T09:03:19Z", {"type": "documents", "step": 7, "request_id": "R-007",
                                  "served": [{"document_id": DOC_HTML_ID, "entry_id": "GJ-2025-0099101",
                                              "content_type": "text/html", "parsed_by": "html"}],
                                  "unavailable": [{"entry_id": "GJ-2025-0099102", "status": "unavailable",
                                                   "reason": "Invoice not on file"}]}),
        ("2026-11-28T09:03:21Z", {"type": "comparison", "step": 7, "entry_id": "GJ-2025-0099101",
                                  "document_id": DOC_HTML_ID,
                                  "fields": [{"field": "bank_account", "document_value": "…4471",
                                              "registry_value": "…4471", "match": True,
                                              "meaning": "supplier bank = employee payroll bank"}],
                                  "evidence_ids": ["EV-014"],
                                  "roles_added": [{"person_id": "p-99901", "role": "interested_party"}]}),
        ("2026-11-28T09:03:21Z", {"type": "state_change", "step": 7, "hypothesis_id": "H-021",
                                  "from": "EVIDENCE_REQUESTED", "to": "SUSPICION",
                                  "evidence_points_before": 12, "evidence_points_after": 39}),
        ("2026-11-28T09:03:22Z", {"type": "ranking", "step": 8,
                                  "top": [{"hypothesis_id": "H-022", "topsis_score": 0.77, "rank": 1},
                                          {"hypothesis_id": "H-040", "topsis_score": 0.49, "rank": 2}],
                                  "dropped_criteria": []}),
        ("2026-11-28T09:04:00Z", {"type": "verify", "hypothesis_id": "H-009", "finding_ids": ["F-002"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:04:00Z", {"type": "state_change", "hypothesis_id": "H-009", "from": "SUSPICION",
                                  "to": "READY_FOR_REVIEW"}),
        ("2026-11-28T09:04:01Z", {"type": "verify", "hypothesis_id": "H-021", "finding_ids": ["F-004"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:04:01Z", {"type": "state_change", "hypothesis_id": "H-021", "from": "SUSPICION",
                                  "to": "READY_FOR_REVIEW"}),
        # auditor review of the first verified finding (approved means sent on practice)
        ("2026-11-28T09:18:40Z", {"type": "review_decision", "finding_id": "F-002", "decision": "approved",
                                  "reason": None}),
        ("2026-11-28T09:18:40Z", {"type": "state_change", "hypothesis_id": "H-009", "from": "READY_FOR_REVIEW",
                                  "to": "APPROVED_FOR_SUBMISSION"}),
        ("2026-11-28T09:18:44Z", {"type": "accusation", "finding_id": "F-002", "accusation_id": "acc_9999a002",
                                  "twofa_mode": "vonage", "twofa_verified": True, "http_status": 200,
                                  "practice_result": {"correct": True, "found": 1, "culprits": 6, "wrong": 0,
                                                      "entries_matched": 3, "entries_cited": 3,
                                                      "message": "Correct: 1 of 6 culprits found, 3 of 3 cited entries match."}}),
        ("2026-11-28T09:18:44Z", {"type": "state_change", "hypothesis_id": "H-009",
                                  "from": "APPROVED_FOR_SUBMISSION", "to": "ACCUSED"}),
        ("2026-11-28T09:21:30Z", {"type": "run_end", "budget_spent": 3,
                                  "stop_reason": "all_candidates_citable_no_open_level2"}),
    ]


def build(out_dir: Path = HERE) -> None:
    out_dir = Path(out_dir)
    docs = out_dir / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    html_bytes, csv_bytes = HTML_TEXT.encode("utf-8"), CSV_TEXT.encode("utf-8")
    (docs / DOC_HTML).write_bytes(html_bytes)
    (docs / DOC_CSV).write_bytes(csv_bytes)

    snapshot = Snapshot.model_validate(build_snapshot(_sha(html_bytes), _sha(csv_bytes)))
    problems = check_references(snapshot)
    if problems:
        raise SystemExit("golden snapshot has dangling references:\n" + "\n".join(problems))
    write_snapshot(snapshot, out_dir)

    (out_dir / "run.jsonl").unlink(missing_ok=True)
    log = RunLog(out_dir, run_id=RUN_ID)
    for ts, event in build_events():
        log.append(event, ts=ts)


if __name__ == "__main__":
    build()
    print(f"golden files written to {HERE}")
