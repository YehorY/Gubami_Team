"""Build the golden mock files for the frontend (contract v0.3).

    uv run python tests/golden/build_golden.py          # rewrites tests/golden/

Writes `snapshot.json`, `run.jsonl`, four sample documents (`documents/*.html`, `*.csv`,
two small generated `*.pdf`) and the company records the `row` / `passage` refs point to
(`records/index.csv` plus CSV registers with a preamble block, and one HTML policy page). Everything is invented: people `p-999xx`, company "Mockridge
Fabrication, Inc.", suppliers "Mockvale Supply Co" etc. Nothing comes from data/practice/.
Output is deterministic (fixed timestamps), and every file is validated by `auditclue.contract`
before it is written.

The mock case (contract 0.3, profile `practice`, snapshot after step 11, ranks 1..7 by TOPSIS score):
- H-021 phantom_supplier, Mockvale Supply Co: READY_FOR_REVIEW, finding F-004 passed, review
  pending. Dana Q. Mockford approved; Robin X. Sampleton (AP clerk) keyed every entry but has
  no interest and stays grey ("the clerk next to the culprit").
- H-022 split_purchases, same supplier: SUSPICION; finding F-005 failed verification.
- H-009 ghost_payroll, payee Morgan E. Phantomly: ACCUSED, practice_result filled.
- H-070 expense_claims, Jesse K. Mockwell: APPROVED_FOR_SUBMISSION (approved, not yet sent).
- H-060 duplicate_payments, Stubbard Properties Ltd: found by the control sample (R-008, then a
  cache-hit request R-010); finding F-006 passed but the auditor rejected it; back to SUSPICION.
- H-040 period_end_sales, Fauxton Retail Group: EVIDENCE_REQUESTED, its request was rate-limited.
- H-031 fast_payment, Brightmock Cleaning LLC: CLEARED_FOR_HYPOTHESIS by a declared interest.
"""

from __future__ import annotations

import csv
import hashlib
import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from auditclue.adapter import SCHEME_DESCRIPTIONS, band_for, header_line  # noqa: E402
from auditclue.contract import (  # noqa: E402
    RunLog,
    Snapshot,
    check_references,
    read_records_csv,
    records_view_url,
    write_snapshot,
)

RUN_ID = "2026-11-28T09-00-00Z"
DOC_HTML_ID = "doc-99990000000000000a01"
DOC_CSV_ID = "doc-99990000000000000c01"
DOC_RECEIPT_ID = "doc-99990000000000000b01"
DOC_RENT_ID = "doc-99990000000000000b02"
DOC_HTML = f"{DOC_HTML_ID}__payee_setup-ACCT-999900004471.html"
DOC_CSV = f"{DOC_CSV_ID}__payroll_register-2025-07.csv"
DOC_RECEIPT = f"{DOC_RECEIPT_ID}__expense_receipt-99601.pdf"
DOC_RENT = f"{DOC_RENT_ID}__rent_invoice-99505.pdf"

MOCKVALE = "S:Mockvale Supply Co"
PHANTOM = "S:Morgan E. Phantomly"
BRIGHT = "S:Brightmock Cleaning LLC"
FAUXTON = "S:Fauxton Retail Group"
STUBBARD = "S:Stubbard Properties Ltd"
CLAIMANT = "S:Jesse K. Mockwell"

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

Employee no,Name,Department,Pay date,Gross pay,Net pay,Pay account,Home address
900001,Dana Q. Mockford,Purchasing,2025-07-31,7400.00,5480.00,ACCT-999900004471,3 Quillmock Close
900002,Robin X. Sampleton,Finance,2025-07-31,4300.00,3310.00,ACCT-999900002208,27 Samplemouth Road
900003,Casey L. Placeholder,Payroll,2025-07-31,5100.00,3890.00,ACCT-999900007719,14 Testbury Lane
900004,Avery N. Testwell,Facilities,2025-07-31,6200.00,4650.00,ACCT-999900003315,8 Ironmock Gardens
900005,Riley B. Examplestein,Finance,2025-07-31,9800.00,7010.00,ACCT-999900005562,51 Plainmock Avenue
900006,Sasha Y. Dummyworth,Sales,2025-07-31,6900.00,5120.00,ACCT-999900006640,2 Dummyfield Mews
900007,Jesse K. Mockwell,Sales,2025-07-31,4800.00,3700.00,ACCT-999900008826,19 Fauxbridge Street
900008,Emery U. Samplewood,Operations,2025-07-31,3900.00,3050.00,ACCT-999900007719,14 Testbury Lane
900017,Morgan E. Phantomly,Operations,2025-07-31,5450.00,4200.00,ACCT-999900007719,14 Testbury Lane
""".replace("\n", "\r\n")  # CRLF, like the real document and records CSVs


# --- company records (invented, in the layout of the records zip) -----------------------------

SOURCE = "Mockridge Fabrication, Inc."


def _register(preamble: list[tuple[str, str]], header: list[str], rows: list[list[str]]) -> str:
    """A records CSV: `Key,Value` preamble lines, a blank line, then the header and data rows."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")  # CRLF, like the real records zip
    for row in preamble:
        w.writerow(row)
    buf.write("\r\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def _company(title: str) -> list[tuple[str, str]]:
    return [("Record", title), ("Source", SOURCE), ("Number", title)]


def _paged(title: str, number: str) -> list[tuple[str, str]]:
    return [("Record", title), ("Source", SOURCE), ("Number", number), ("Filter", "all"), ("Page", "1"),
            ("Further pages", "no")]


SITE = "Mockridge Works"
PAY_TERMS = "Supplier invoices are paid on 30-day terms unless the supplier list states otherwise."
WEEKLY_TERMS = "Cleaning and facilities suppliers on weekly service contracts are paid within 7 days of invoice."
POLICY_HTML = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>POL-PAY Payments and bank details policy</title>
<style>
body{{font-family:Georgia,serif;font-size:11pt;color:#1c1e21;margin:36pt;max-width:44em}}
h1{{font-size:16pt;margin:0 0 4pt}} h2{{font-size:12pt;margin:16pt 0 4pt}}
.meta{{font-size:8pt;color:#676c74}}
</style>
</head>
<body>
<div class="meta">{SOURCE} &middot; Company policy POL-PAY &middot; version 3, effective 2024-01-01</div>
<h1>Payments and bank details policy</h1>
<h2>1. Payment terms</h2>
<p>{PAY_TERMS}</p>
<p>{WEEKLY_TERMS}</p>
<h2>2. Bank details</h2>
<p>Changes to supplier bank details require a call-back to a number on file before the first payment.</p>
<p>A payee may not be set up by the person who requests the purchase.</p>
<p class="meta">Mock record for frontend development. All names and numbers are invented.</p>
</body>
</html>
"""

RECORD_FILES = {
    "company/authority-matrix.csv": _register(_company("Authority matrix"), ["Role", "Title", "Approval limit", "Scope"], [
        ["ceo", "Chief executive officer", "Unlimited", "all"],
        ["cfo", "Chief financial officer", "Unlimited", "all"],
        ["controller", "Financial controller", "250000.00", "own function"],
        ["key_account_mgr", "Key account manager", "25000.00", "own function"],
        ["facilities_mgr", "Facilities manager", "15000.00", "own function"],
        ["purchasing_mgr", "Purchasing manager", "10000.00", "own function"],
        ["ap_spec", "Accounts payable specialist", "0.00", "own function"],
        ["payroll_admin", "Payroll administrator", "0.00", "own function"],
    ]),
    "company/staff-directory.csv": _register(
        _company("Staff directory"), ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"], [
            ["p-99901", "900001", "Dana Q. Mockford", "Purchasing manager", "Purchasing", SITE, "p-99905"],
            ["p-99902", "900002", "Robin X. Sampleton", "Accounts payable specialist", "Finance", SITE, "p-99905"],
            ["p-99903", "900003", "Casey L. Placeholder", "Payroll administrator", "Finance", SITE, "p-99905"],
            ["p-99904", "900004", "Avery N. Testwell", "Facilities manager", "Facilities", SITE, "p-99905"],
            ["p-99905", "900005", "Riley B. Examplestein", "Controller", "Finance", SITE, ""],
            ["p-99906", "900006", "Sasha Y. Dummyworth", "Key account manager", "Sales", SITE, "p-99905"],
            ["p-99907", "900007", "Jesse K. Mockwell", "Field sales representative", "Sales", SITE, "p-99906"],
            ["p-99908", "900008", "Emery U. Samplewood", "Warehouse operative", "Operations", SITE, "p-99904"],
        ]),
    "company/supplier-list.csv": _register(_company("Supplier list"), ["Supplier ID", "Name", "Category", "City"], [
        ["supplier-99911", "Plainmock Fasteners LLC", "goods", "Samplemouth"],
        ["supplier-99914", "Quillmock Papers Ltd", "goods", "Testbury Cross"],
        ["supplier-99922", "Ironmock Tooling Co", "goods", "Samplemouth"],
        ["supplier-99931", "Brightmock Cleaning LLC", "services", "Testbury Cross"],
        ["supplier-99937", "Fauxbridge Couriers Ltd", "services", "Samplemouth"],
        ["supplier-99940", "Dummyfield Packaging Co", "goods", "Testbury Cross"],
    ]),
    "delegations/all.csv": _register(
        _paged("Register of delegated approval authority", "Delegations register"),
        ["From", "To", "Valid from", "Valid to", "Scope"], [
            ["Dana Q. Mockford (p-99901)", "Avery N. Testwell (p-99904)", "2025-08-04", "2025-08-15",
             "purchase approvals up to 5000.00 during leave"],
            ["Riley B. Examplestein (p-99905)", "Sasha Y. Dummyworth (p-99906)", "2025-02-03", "2025-11-28",
             "expense claims up to 2000.00"],
        ]),
    "disclosures/all.csv": _register(
        _paged("Register of disclosed outside interests", "Disclosures register"),
        ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"], [
            ["2023-11-02", "Dana Q. Mockford (p-99901)", "Ironmock Tooling Co", "supplier-99922",
             "Former employer, no current interest"],
            ["2024-04-15", "Avery N. Testwell (p-99904)", "Brightmock Cleaning LLC", "supplier-99931",
             "Close relative is the owner"],
            ["2025-01-09", "Sasha Y. Dummyworth (p-99906)", "Fauxbridge Couriers Ltd", "supplier-99937",
             "Shareholding under 1%"],
        ]),
    "policy/POL-PAY.html": POLICY_HTML,
}
RECORDS_INDEX = _register([], ["path", "kind", "subject ids", "title"], [
    ["company/authority-matrix.csv", "company", "", "Authority matrix"],
    ["company/staff-directory.csv", "company", "", "Staff directory"],
    ["company/supplier-list.csv", "company", "", "Supplier list"],
    ["delegations/all.csv", "delegations", "all", "Delegations register"],
    ["disclosures/all.csv", "disclosures", "all", "Disclosures register"],
    ["policy/POL-PAY.html", "policy", "POL-PAY", "Company policy"],
]).removeprefix("\r\n")


def _table(text: str) -> list[list[str]]:
    """Data rows of a CSV with a preamble block (as in the records zip and the payroll register)."""
    return read_records_csv(text)[2]


def _row_no(text: str, column: int, value: str) -> int:
    return next(i for i, r in enumerate(_table(text), 1) if r[column] == value)


def _row_ref(path: str, key: str) -> dict:
    """`row` ref to the data row whose first cell is `key` (1-based, after the header)."""
    assert sum(r[0] == key for r in _table(RECORD_FILES[path])) == 1, (path, key)
    return {"type": "row", "file": path, "row": _row_no(RECORD_FILES[path], 0, key),
            "view_url": records_view_url(path), "row_key": key, "header_line": _header_line(path)}


def _header_line(path: str) -> int:
    """Additions 2026-11-28: the 0-based line of the header row (the adapter's rule, on the file as written)."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "r.csv"
        file.write_text(RECORD_FILES[path], encoding="utf-8", newline="")
        return header_line(file)


def _no_match_ref(path: str) -> dict:
    return {"type": "row", "file": path, "row": None, "note": "no match", "view_url": records_view_url(path)}


def _passage_ref(path: str, passage: str) -> dict:
    assert passage in RECORD_FILES[path]
    return {"type": "passage", "file": path, "page": None, "passage": passage, "view_url": records_view_url(path),
            "quote": passage}


def _payroll_note(name: str, other: str) -> str:
    return (f"row {_row_no(CSV_TEXT, 1, name)} ({name}) vs row {_row_no(CSV_TEXT, 1, other)} ({other})")


RECEIPT_LINES = [
    "Harbourmock Hotel - Receipt H-77120",
    "Guest: Jesse K. Mockwell",
    "Stay: 2025-10-09 to 2025-10-10",
    "Room, 1 night            389.00",
    "Breakfast                 23.00",
    "Total                    412.00 USD",
    "Paid by card ending 0042",
    "Attached to claim EC-99071",
]
RENT_LINES = [
    "Stubbard Properties Ltd - Rent invoice",
    "Invoice no: SP-0325",
    "To: Mockridge Fabrication, Inc.",
    "Premises: Unit 9, Mockvale Trading Estate",
    "Period: March 2025",
    "Rent                   12,000.00 USD",
    "Due date: 2025-03-05",
]


def _pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with a text layer (no dependency, deterministic bytes)."""

    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    body = lines + ["", "Mock document for frontend development. All names and numbers are invented."]
    ops = " ".join(f"({esc(line)}) Tj T*" for line in body)
    content = f"BT /F1 11 Tf 40 380 Td 16 TL {ops} ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 420] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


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
    rent, travel, claims = "RENT 001 Rent expense", "TRAVEL 001 Travel and entertainment", "AP 002 Employee claims payable"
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
        _entry("GJ-2025-0099505", "2025-03-03", "Accounts Payable", STUBBARD, "SP-0325", 12000.0, "p-99902", "p-99905", ["duplicate_payments"], "R-008", 50, rent, ap),
        _entry("GJ-2025-0099506", "2025-03-17", "Accounts Payable", STUBBARD, "SP-325", 12000.0, "p-99902", "p-99905", ["duplicate_payments"], None, 52, rent, ap),
        _entry("GJ-2025-0099601", "2025-10-14", "Expense Claims", CLAIMANT, "EC-99071", 1412.0, "p-99907", "p-99906", ["expense_claims"], "R-009", 60, travel, claims),
        _entry("GJ-2025-0099602", "2025-10-28", "Expense Claims", CLAIMANT, "EC-99083", 1388.0, "p-99907", "p-99906", ["expense_claims"], None, 62, travel, claims),
    ]


MEMOS = {
    "GJ-2025-0099101": "Mockvale Supply Co inv MV-0417 office supplies",
    "GJ-2025-0099102": "Mockvale Supply Co inv MV-0422 office supplies",
    "GJ-2025-0099103": "Mockvale Supply Co inv MV-0430 office supplies",
    "GJ-2025-0099104": "Mockvale Supply Co inv MV-0446 office supplies",
    "GJ-2025-0099201": "Payroll 2025-07 emp 900017",
    "GJ-2025-0099202": "Payroll 2025-08 emp 900017",
    "GJ-2025-0099203": "Payroll 2025-09 emp 900017",
    "GJ-2025-0099301": "Fauxton Retail Group INV-S-7781 year-end order",
    "GJ-2025-0099302": "Fauxton Retail Group INV-S-7782 year-end order",
    "GJ-2025-0099401": "Brightmock Cleaning LLC BC-1102 weekly cleaning Feb",
    "GJ-2025-0099402": "Brightmock Cleaning LLC BC-1131 weekly cleaning Mar",
    "GJ-2025-0099505": "Stubbard Properties Ltd rent March 2025 SP-0325",
    "GJ-2025-0099506": "Stubbard Properties rent SP-325",
    "GJ-2025-0099601": "Expense claim EC-99071 hotel, client visit",
    "GJ-2025-0099602": "Expense claim EC-99083 travel",
}


def _entries_with_memo() -> list[dict]:
    return [{**e, "memo": MEMOS[e["entry_id"]]} for e in _entries()]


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
        "hidden_links": list(hidden),
    }


def _ev(evidence_id, kind, source, level, summary, ref) -> dict:
    return {"evidence_id": evidence_id, "kind": kind, "source": source, "level": level,
            "summary": summary, "ref": ref}


def _entries_ref(*ids: str) -> dict:
    return {"type": "entries", "entry_ids": list(ids)}


MV_ENTRIES = ["GJ-2025-0099101", "GJ-2025-0099102", "GJ-2025-0099103", "GJ-2025-0099104"]
PAY_ENTRIES = ["GJ-2025-0099201", "GJ-2025-0099202", "GJ-2025-0099203"]
RENT_ENTRIES = ["GJ-2025-0099505", "GJ-2025-0099506"]
CLAIM_ENTRIES = ["GJ-2025-0099601", "GJ-2025-0099602"]
SALES_ENTRIES = ["GJ-2025-0099301", "GJ-2025-0099302"]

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
F005_REASONING = (
    "Dana Q. Mockford (p-99901), purchasing manager, approved four Mockvale Supply Co invoices of "
    "9,650.00 to 9,900.00 USD within six weeks, each just under her 10,000.00 USD approval limit."
)
F006_REASONING = (
    "Riley B. Examplestein (p-99905), controller, approved two payments of 12,000.00 USD to "
    f"Stubbard Properties Ltd for the same March 2025 rent invoice SP-0325 (rent invoice {DOC_RENT_ID}); "
    "the second was keyed as SP-325."
)
F007_REASONING = (
    "Jesse K. Mockwell (p-99907), field sales representative, claimed 1,412.00 USD for a hotel stay "
    f"on claim EC-99071; the attached receipt {DOC_RECEIPT_ID} totals 412.00 USD. A second claim of "
    "1,388.00 USD followed two weeks later."
)


CLERK = ("Keyed the entries as accounts payable specialist; no document shows a request, receipt, "
         "instruction or interest.")


def _cand(pid: str, roles: list[str], reason: str | None = None, evidence: list[str] | None = None) -> dict:
    p = {"person_id": pid, "roles": roles}
    if reason:
        p["not_responsible_reason"] = reason
    if evidence:
        p["not_responsible_evidence_ids"] = evidence
    return p


def _hypotheses() -> list[dict]:
    no_supplier = _no_match_ref("company/supplier-list.csv")
    return [
        {
            "hypothesis_id": "H-021", "subject_id": MOCKVALE, "scheme": "phantom_supplier",
            "entry_ids": MV_ENTRIES, "state": "READY_FOR_REVIEW", "topsis_score": 0.81, "rank": 1,
            "evidence_points": 39,
            "severity": {"suspected_exposure": 39150.0, "verified_loss": 39150.0, "duration_days": 40,
                         "flagged_entry_count": 4},
            "persons": [_cand("p-99901", ["approver", "interested_party"]),
                        _cand("p-99902", ["preparer"], CLERK)],
            "supporting_evidence": [
                _ev("EV-002", "supporting", "registry", 3,
                    "Supplier paid 4 times in 2025 but absent from the supplier list", no_supplier),
                _ev("EV-005", "supporting", "history", 2, "Paid 3 days after invoice against 30-day terms",
                    _entries_ref("GJ-2025-0099101", "GJ-2025-0099103")),
                _ev("EV-014", "supporting", "document", 4,
                    "Supplier bank account equals the payroll account of p-99901",
                    {"type": "field", "document_id": DOC_HTML_ID, "page": 1, "field": "bank_account",
                     "document_value": "…4471", "registry_value": "…4471", "quote": "ACCT-999900004471"}),
            ],
            "counter_evidence": [],
            "gaps": ["GJ-2025-0099102: invoice unavailable",
                     "GJ-2025-0099103: document request rejected (no_evidence)"],
            "policy_refs": ["payment_terms_days"], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-022", "subject_id": MOCKVALE, "scheme": "split_purchases",
            "entry_ids": MV_ENTRIES, "state": "SUSPICION", "topsis_score": 0.62, "rank": 4,
            "evidence_points": 18,
            "severity": {"suspected_exposure": 39150.0, "verified_loss": None, "duration_days": 40,
                         "flagged_entry_count": 4},
            "persons": [_cand("p-99901", ["approver"]), _cand("p-99902", ["preparer"], CLERK)],
            "supporting_evidence": [
                _ev("EV-006", "supporting", "history", 2,
                    "Four invoices of 9,650 to 9,900 in six weeks, each just under the 10,000 approval limit",
                    _entries_ref(*MV_ENTRIES)),
                _ev("EV-007", "supporting", "registry", 3, "Purchasing manager approval limit is 10,000 USD",
                    _row_ref("company/authority-matrix.csv", "purchasing_mgr")),
            ],
            "counter_evidence": [],
            "gaps": ["No document shows the four invoices belong to one purchase"],
            "policy_refs": ["approval_limit:purchasing_manager"], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-009", "subject_id": PHANTOM, "scheme": "ghost_payroll",
            "entry_ids": PAY_ENTRIES, "state": "ACCUSED", "topsis_score": 0.74, "rank": 2,
            "evidence_points": 41,
            "severity": {"suspected_exposure": 12600.0, "verified_loss": 12600.0, "duration_days": 61,
                         "flagged_entry_count": 3},
            "persons": [
                _cand("p-99903", ["preparer", "interested_party"]),
                _cand("p-99905", ["approver"], "Approved the monthly payroll run as a whole; the payee line was "
                      "keyed by p-99903 and no document shows an interest."),
                _cand("p-99908", ["beneficiary"], "Holds the account, but no document shows this person arranged "
                      "the payment; household contact of the payee.", ["EV-032"]),
            ],
            "supporting_evidence": [
                _ev("EV-030", "supporting", "registry", 3,
                    "Payee employee no 900017 is not in the personnel register",
                    _no_match_ref("company/staff-directory.csv")),
                _ev("EV-031", "supporting", "document", 4,
                    "Payroll register pays Morgan E. Phantomly into the account on which p-99903 is paid",
                    {"type": "field", "document_id": DOC_CSV_ID, "page": None, "field": "Pay account",
                     "document_value": "…7719", "registry_value": "…7719",
                     "note": _payroll_note("Morgan E. Phantomly", "Casey L. Placeholder")}),
                _ev("EV-032", "supporting", "document", 3,
                    "Payroll register: p-99908 is paid into account …7719 like p-99903, and has the payee's "
                    "home address (14 Testbury Lane)",
                    {"type": "field", "document_id": DOC_CSV_ID, "page": None, "field": "Home address",
                     "document_value": "14 Testbury Lane", "registry_value": None,
                     "note": _payroll_note("Emery U. Samplewood", "Morgan E. Phantomly")}),
            ],
            "counter_evidence": [],
            "gaps": [],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-070", "subject_id": CLAIMANT, "scheme": "expense_claims",
            "entry_ids": CLAIM_ENTRIES, "state": "APPROVED_FOR_SUBMISSION", "topsis_score": 0.69, "rank": 3,
            "evidence_points": 33,
            "severity": {"suspected_exposure": 2800.0, "verified_loss": 1000.0, "duration_days": 14,
                         "flagged_entry_count": 2},
            "persons": [_cand("p-99907", ["preparer", "beneficiary"]),
                        _cand("p-99906", ["approver"], "Approved under a delegation on record from 2025-02-03 to "
                              "2025-11-28.", ["EV-072"])],
            "supporting_evidence": [
                _ev("EV-070", "supporting", "document", 4, "Hotel receipt totals 412.00; the claim paid 1,412.00",
                    {"type": "field", "document_id": DOC_RECEIPT_ID, "page": 1, "field": "total",
                     "document_value": "412.00", "registry_value": "1412.00"}),
                _ev("EV-071", "supporting", "history", 2,
                    "Two claims in two weeks, each over three times the claimant's 2025 monthly average",
                    _entries_ref(*CLAIM_ENTRIES)),
            ],
            "counter_evidence": [
                _ev("EV-072", "counter", "registry", 3,
                    "p-99906 approved the claims under the controller's delegation for expense claims up to "
                    "2,000.00 (2025-02-03 to 2025-11-28); this clears the approver, not the claimant",
                    _row_ref("delegations/all.csv", "Riley B. Examplestein (p-99905)")),
            ],
            "gaps": ["GJ-2025-0099602: receipt not requested"],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": ["EV-072"],
        },
        {
            "hypothesis_id": "H-060", "subject_id": STUBBARD, "scheme": "duplicate_payments",
            "entry_ids": RENT_ENTRIES, "state": "SUSPICION", "topsis_score": 0.58, "rank": 5,
            "evidence_points": 22,
            "severity": {"suspected_exposure": 12000.0, "verified_loss": 12000.0, "duration_days": 14,
                         "flagged_entry_count": 2},
            "persons": [_cand("p-99905", ["approver"]), _cand("p-99902", ["preparer"], CLERK)],
            "supporting_evidence": [
                _ev("EV-060", "supporting", "document", 3,
                    "Rent invoice SP-0325 was paid on 3 and 17 March 2025; the second payment was keyed as SP-325",
                    {"type": "field", "document_id": DOC_RENT_ID, "page": 1, "field": "invoice_no",
                     "document_value": "SP-0325", "registry_value": "SP-325"}),
                _ev("EV-061", "supporting", "history", 2,
                    "Same landlord, same amount, 14 days apart; every other month has one rent payment",
                    _entries_ref(*RENT_ENTRIES)),
            ],
            "counter_evidence": [],
            "gaps": [],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-040", "subject_id": FAUXTON, "scheme": "period_end_sales",
            "entry_ids": SALES_ENTRIES, "state": "EVIDENCE_REQUESTED",
            "topsis_score": 0.52, "rank": 6, "evidence_points": 9,
            "severity": {"suspected_exposure": 58200.0, "verified_loss": None, "duration_days": 1,
                         "flagged_entry_count": 2},
            "persons": [_cand("p-99906", ["preparer"]),
                        _cand("p-99905", ["approver"])],  # nothing read yet: no one is cleared
            "supporting_evidence": [
                _ev("EV-050", "supporting", "history", 1,
                    "Two sales on 30 and 31 December make up 41% of the year's revenue from Fauxton Retail Group",
                    _entries_ref(*SALES_ENTRIES)),
            ],
            "counter_evidence": [],
            "gaps": ["GJ-2025-0099301, GJ-2025-0099302: request rate-limited, retry pending"],
            "policy_refs": [], "disclosure_refs": [], "delegation_refs": [],
        },
        {
            "hypothesis_id": "H-031", "subject_id": BRIGHT, "scheme": "fast_payment",
            "entry_ids": ["GJ-2025-0099401", "GJ-2025-0099402"], "state": "CLEARED_FOR_HYPOTHESIS",
            "topsis_score": 0.44, "rank": 7, "evidence_points": 4,
            "severity": {"suspected_exposure": 7300.0, "verified_loss": None, "duration_days": 27,
                         "flagged_entry_count": 2},
            "persons": [_cand("p-99904", ["approver", "interested_party"],
                              "Declared the interest on 2024-04-15, before the first payment.", ["EV-041"]),
                        _cand("p-99902", ["preparer"], CLERK)],
            "supporting_evidence": [
                _ev("EV-040", "supporting", "history", 2,
                    "Paid 2 and 3 days after invoice against 30-day terms; approver is related to the owner",
                    _entries_ref("GJ-2025-0099401", "GJ-2025-0099402")),
            ],
            "counter_evidence": [
                _ev("EV-041", "counter", "registry", 3,
                    "Avery N. Testwell declared on 2024-04-15 that a close relative owns Brightmock Cleaning LLC",
                    _row_ref("disclosures/all.csv", "2024-04-15")),
                _ev("EV-042", "counter", "registry", 3,
                    "Payments policy sets 7-day terms for weekly cleaning contracts, so the payments were on time",
                    _passage_ref("policy/POL-PAY.html", WEEKLY_TERMS)),
            ],
            "gaps": [],
            "policy_refs": ["payment_terms_days"], "disclosure_refs": ["EV-041"], "delegation_refs": [],
        },
    ]


def _severity(entries: list[str], median: float, limit: float | None, gain: float | None, basis: str | None) -> dict:
    """Additions 2026-11-28: a finding's severity, from the mock ledger, as the adapter states it."""
    rows = {e["entry_id"]: e for e in _entries() if e["entry_id"] in entries}
    amount = round(sum(r["amount"] for r in rows.values()), 2)
    dates = sorted(r["date"] for r in rows.values())
    band, band_basis = band_for(amount, median, limit)
    source = next(iter(rows.values()))["source"]
    first, last = dates[0], dates[-1]
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    span = f"{months[int(first[5:7]) - 1]}–{months[int(last[5:7]) - 1]} {last[:4]}"
    sentence = f"Documented {amount:,.2f} over {len(rows)} entries ({span})"
    if gain is not None:
        sentence += f"; the documents show {gain:,.2f} gained by the person"
    out = {"documented_amount": amount, "documented_entries": sorted(rows), "extent_amount": 0.0,
           "extent_entries": [], "gain_to_person": gain, "gain_basis": basis, "exposure": amount,
           "exposure_entry_count": len(rows), "period_first": first, "period_last": last, "entry_count": len(rows),
           "band": band, "band_basis": band_basis, "scale_source": source, "median_entry": median,
           "approval_limit": limit, "sentence": sentence + "."}
    return {k: v for k, v in out.items() if v is not None}


SEVERITY = {
    "F-002": _severity(PAY_ENTRIES, 3900.0, None, 12600.0,
                       "payments into an account the documents tie to the person or their household"),
    "F-004": _severity(MV_ENTRIES, 4200.0, 10000.0, 39150.0,
                       "payments into an account the documents tie to the person or their household"),
}


def _finding(fid, hid, pid, name, basis, status, failed, exposure, verified, policies, entries, docs,
             reasoning, review, external, accusation_id) -> dict:
    extra = {"severity": SEVERITY[fid]} if fid in SEVERITY else {}
    return {
        "finding_id": fid, "hypothesis_id": hid, "person_id": pid, "responsibility_basis": basis,
        "verification_status": status, "failed_checks": failed,
        "suspected_exposure": exposure, "verified_loss": verified, "policy_refs": policies,
        "accusation": {"name": name, "employee_id": pid, "transaction_ids": entries, "document_ids": docs,
                       "reasoning": reasoning},
        "review": review, "external_status": external, "accusation_id": accusation_id, **extra,
    }


NO_REVIEW = {"decision": None, "reason": None, "at": None}
F006_REJECTION = ("The landlord refunded the second payment on 2 April 2025 (bank statement); "
                  "a recovered duplicate is an error, not fraud.")
PRACTICE_RESULT = {"correct": True, "found": 1, "culprits": 6, "wrong": 0, "entries_matched": 3,
                   "entries_cited": 3, "message": "Correct: 1 of 6 culprits found, 3 of 3 cited entries match."}
ACTIVE_RULES = ["phantom_supplier", "fast_payment", "split_purchases", "duplicate_payments",
                "ghost_payroll", "expense_claims", "period_end_sales"]
DISABLED_RULES = [{"rule_id": "price_drift", "missing": ["unit_price"]},
                  {"rule_id": "costs_as_assets", "missing": ["asset_register"]}]
PARSE_RATES = {"Accounts Payable": 0.998, "Cash Disbursements": 1.0, "Payroll": 1.0,
               "Expense Claims": 1.0, "Sales": 0.995}
SELECT = {
    "R-005": "Top hypothesis H-009 (TOPSIS 0.66); one payroll entry is enough to see the pay account",
    "R-007": "Top open hypothesis H-021 (TOPSIS 0.64; H-009 is already citable); entries serve 2 open hypotheses on the same supplier",
    "R-008": "Control sample: random unflagged entry (1 of 30 reserved units)",
    "R-009": "H-070 (TOPSIS 0.55): highest open hypothesis with no document yet; H-021, H-009 and H-022 are covered",
    "R-010": "H-060 (TOPSIS 0.58): rent invoice already cached from control pick R-008, no unit charged",
}


def _request(rid, api, step, entries, hyps, units, charged=True, cache_hit=False, control=False) -> dict:
    return {"request_id": rid, "api_request_id": api, "step": step, "entry_ids": entries,
            "hypothesis_ids": hyps, "selection_reason": SELECT[rid], "units": units, "charged": charged,
            "cache_hit": cache_hit, "is_control": control}


REQUESTS = [
    _request("R-005", "pbc_9999A005", 5, ["GJ-2025-0099201"], ["H-009"], 1),
    _request("R-007", "pbc_9999A007", 7, ["GJ-2025-0099101", "GJ-2025-0099102"], ["H-021", "H-022"], 2),
    _request("R-008", "pbc_9999A008", 8, ["GJ-2025-0099505"], [], 1, control=True),
    _request("R-009", "pbc_9999A009", 9, ["GJ-2025-0099601"], ["H-070"], 1),
    _request("R-010", None, 10, ["GJ-2025-0099505"], ["H-060"], 0, charged=False, cache_hit=True),
]


def _served(doc_id, request_id, entry_id, filename, content_type, parsed_by, sha) -> dict:
    return {"document_id": doc_id, "request_id": request_id, "entry_id": entry_id, "filename": filename,
            "content_type": content_type, "status": "served", "parsed_by": parsed_by, "sha256": sha,
            "view_url": f"/documents/{doc_id}"}


# Additions 2026-11-28: conclusions first (accused, approved, ready), then open by score, cleared last.
DISPLAY_ORDER = ["H-009", "H-070", "H-021", "H-022", "H-060", "H-040", "H-031"]


# Additions (task 40): the findings that cover each hypothesis (here each finding covers only its own case).
FINDING_IDS = {"H-009": ["F-002"], "H-021": ["F-004"], "H-022": ["F-005"], "H-060": ["F-006"], "H-070": ["F-007"]}


def _with_order(hyps: list[dict]) -> list[dict]:
    assert sorted(DISPLAY_ORDER) == sorted(h["hypothesis_id"] for h in hyps)
    return [{**h, "scheme_description": SCHEME_DESCRIPTIONS[h["scheme"]],
             "display_order": DISPLAY_ORDER.index(h["hypothesis_id"]) + 1,
             **({"finding_ids": FINDING_IDS[h["hypothesis_id"]]} if h["hypothesis_id"] in FINDING_IDS else {})}
            for h in hyps]


def build_snapshot(sha: dict[str, str]) -> dict:
    entries = _entries_with_memo()
    return {
        "contract_version": "0.3",
        "run_id": RUN_ID,
        "generated_at": "2026-11-28T09:24:10Z",
        "profile": "practice",
        "dataset": "practice",
        "step": 11,
        "labels": {"company": "Mockridge Fabrication, Inc.", "person_label": "Employee",
                   "subject_label": "Counterparty", "currency": "USD", "person_level": True},
        "budget": {"unit": "entries", "cap": 300, "spent": 5, "floor": 6, "control_reserved": 30,
                   "control_spent": 1, "metered_units": 5},
        "stage0": {"ledger_lines": 107930, "entries": 45165, "parse_rate_by_source": PARSE_RATES,
                   "active_rules": ACTIVE_RULES, "disabled_rules": DISABLED_RULES,
                   "engine": "chDB, embedded ClickHouse", "timings_seconds": {"leads": 20.6}},
        "policies": [
            {"policy_id": "approval_limit:controller", "value": 250000.0, "source": "registry",
             "ref": _row_ref("company/authority-matrix.csv", "controller")},
            {"policy_id": "approval_limit:purchasing_manager", "value": 10000.0, "source": "registry",
             "ref": _row_ref("company/authority-matrix.csv", "purchasing_mgr")},
            {"policy_id": "payment_terms_days", "value": 30, "source": "config",
             "ref": _passage_ref("policy/POL-PAY.html", PAY_TERMS)},
            {"policy_id": "expense_receipt_threshold", "value": None, "source": "unknown", "ref": None},
        ],
        "nodes": [
            _person("p-99901", "Dana Q. Mockford", "900001", "Purchasing manager", 39, "READY_FOR_REVIEW"),
            _person("p-99902", "Robin X. Sampleton", "900002", "Accounts payable specialist", 0, "UNFLAGGED"),
            _person("p-99903", "Casey L. Placeholder", "900003", "Payroll administrator", 41, "ACCUSED"),
            _person("p-99904", "Avery N. Testwell", "900004", "Facilities manager", 4, "CLEARED_FOR_HYPOTHESIS"),
            _person("p-99905", "Riley B. Examplestein", "900005", "Controller", 22, "SUSPICION"),
            _person("p-99906", "Sasha Y. Dummyworth", "900006", "Key account manager", 9, "EVIDENCE_REQUESTED"),
            _person("p-99907", "Jesse K. Mockwell", "900007", "Field sales representative", 33, "APPROVED_FOR_SUBMISSION"),
            _person("p-99908", "Emery U. Samplewood", "900008", "Warehouse operative", 0, "UNFLAGGED"),
            _subject(MOCKVALE, "supplier", False, 39, "READY_FOR_REVIEW"),
            _subject(PHANTOM, "employee", False, 41, "ACCUSED"),
            _subject(BRIGHT, "supplier", True, 4, "CLEARED_FOR_HYPOTHESIS"),
            _subject(FAUXTON, "customer", True, 9, "EVIDENCE_REQUESTED"),
            _subject(STUBBARD, "landlord", True, 22, "SUSPICION"),
            _subject(CLAIMANT, "employee", True, 33, "APPROVED_FOR_SUBMISSION"),
        ],
        "edges": [
            _edge("p-99901", MOCKVALE, entries, "READY_FOR_REVIEW", approver=4, interested=True,
                  hidden=[{"type": "supplier_bank_matches_employee", "evidence_id": "EV-014", "declared": False}]),
            _edge("p-99902", MOCKVALE, entries, "UNFLAGGED", preparer=4),
            _edge("p-99903", PHANTOM, entries, "ACCUSED", preparer=3, interested=True,
                  hidden=[{"type": "payee_bank_matches_employee", "evidence_id": "EV-031", "declared": False}]),
            _edge("p-99905", PHANTOM, entries, "UNFLAGGED", approver=3),
            _edge("p-99908", PHANTOM, entries, "UNFLAGGED", beneficiary=3, count=3, total=12600.0,
                  hidden=[{"type": "shares_pay_account", "evidence_id": "EV-032", "declared": False}]),
            _edge("p-99904", BRIGHT, entries, "CLEARED_FOR_HYPOTHESIS", approver=2, interested=True,
                  hidden=[{"type": "declared_interest", "evidence_id": "EV-041", "declared": True,
                           "declared_on": "2024-04-15", "declared_late": False}]),
            _edge("p-99902", BRIGHT, entries, "UNFLAGGED", preparer=2),
            _edge("p-99906", FAUXTON, entries, "EVIDENCE_REQUESTED", preparer=2),
            _edge("p-99905", FAUXTON, entries, "UNFLAGGED", approver=2),
            _edge("p-99902", STUBBARD, entries, "UNFLAGGED", preparer=13, count=13, total=156000.0),
            _edge("p-99905", STUBBARD, entries, "SUSPICION", approver=13, count=13, total=156000.0),
            _edge("p-99907", CLAIMANT, entries, "APPROVED_FOR_SUBMISSION", preparer=2, beneficiary=2,
                  interested=True),
            _edge("p-99906", CLAIMANT, entries, "UNFLAGGED", approver=2),
        ],
        "entries": entries,
        "hypotheses": _with_order(_hypotheses()),
        "documents": [
            _served(DOC_CSV_ID, "R-005", "GJ-2025-0099201", DOC_CSV, "text/csv", "csv", sha[DOC_CSV]),
            {**_served(DOC_HTML_ID, "R-007", "GJ-2025-0099101", DOC_HTML, "text/html", "html", sha[DOC_HTML]),
             "fields": [{"field": "Payee", "value": "Mockvale Supply Co", "page": None},
                        {"field": "Bank account", "value": "ACCT-999900004471", "page": None}]},
            {"document_id": None, "request_id": "R-007", "entry_id": "GJ-2025-0099102", "filename": None,
             "content_type": None, "status": "unavailable", "parsed_by": "none",
             "reason": "Invoice not on file"},
            _served(DOC_RENT_ID, "R-008", "GJ-2025-0099505", DOC_RENT, "application/pdf", "pdf_text", sha[DOC_RENT]),
            _served(DOC_RECEIPT_ID, "R-009", "GJ-2025-0099601", DOC_RECEIPT, "application/pdf", "pdf_text",
                    sha[DOC_RECEIPT]),
        ],
        "findings": [
            _finding("F-002", "H-009", "p-99903", "Casey L. Placeholder", ["interested_party", "preparer"],
                     "passed", [], 12600.0, 12600.0, [], PAY_ENTRIES, [DOC_CSV_ID], F002_REASONING,
                     {"decision": "approved", "reason": None, "at": "2026-11-28T09:18:40Z"},
                     "accused", "acc_9999a002"),
            _finding("F-004", "H-021", "p-99901", "Dana Q. Mockford", ["interested_party", "approver"],
                     "passed", [], 39150.0, 39150.0, ["payment_terms_days"], MV_ENTRIES, [DOC_HTML_ID],
                     F004_REASONING, NO_REVIEW, "not_accused", None),
            _finding("F-005", "H-022", "p-99901", "Dana Q. Mockford", ["approver"],
                     "failed", ["no_cited_document_supports_scheme", "verified_loss_missing"],
                     39150.0, None, ["approval_limit:purchasing_manager"], MV_ENTRIES, [DOC_HTML_ID],
                     F005_REASONING, NO_REVIEW, "not_accused", None),
            _finding("F-006", "H-060", "p-99905", "Riley B. Examplestein", ["approver"],
                     "passed", [], 12000.0, 12000.0, [], RENT_ENTRIES, [DOC_RENT_ID], F006_REASONING,
                     {"decision": "rejected", "reason": F006_REJECTION, "at": "2026-11-28T09:20:05Z"},
                     "not_accused", None),
            _finding("F-007", "H-070", "p-99907", "Jesse K. Mockwell", ["beneficiary", "preparer"],
                     "passed", [], 2800.0, 1000.0, [], CLAIM_ENTRIES, [DOC_RECEIPT_ID], F007_REASONING,
                     {"decision": "approved", "reason": None, "at": "2026-11-28T09:21:12Z"},
                     "not_accused", None),
        ],
        "requests": REQUESTS,
        "accusations": [
            {"accusation_id": "acc_9999a002", "finding_id": "F-002", "status": "sent",
             "sent_at": "2026-11-28T09:18:44Z", "twofa_mode": "vonage", "practice_result": PRACTICE_RESULT,
             "sent_payload_current": True},
            {"accusation_id": None, "finding_id": "F-004", "status": "not_sent", "sent_at": None,
             "twofa_mode": "vonage", "practice_result": None},
            {"accusation_id": None, "finding_id": "F-007", "status": "not_sent", "sent_at": None,
             "twofa_mode": "vonage", "practice_result": None},
        ],
    }


def _top(*items: tuple[str, float]) -> list[dict]:
    return [{"hypothesis_id": h, "topsis_score": s, "rank": i} for i, (h, s) in enumerate(items, 1)]


RANK_5 = _top(("H-009", 0.66), ("H-021", 0.64), ("H-022", 0.62), ("H-070", 0.55), ("H-040", 0.52))
RANK_6 = _top(("H-009", 0.74), ("H-021", 0.64), ("H-022", 0.62), ("H-070", 0.55), ("H-040", 0.52))
RANK_8 = _top(("H-021", 0.81), ("H-009", 0.74), ("H-022", 0.62), ("H-070", 0.55), ("H-040", 0.52))
RANK_9 = _top(("H-021", 0.81), ("H-009", 0.74), ("H-022", 0.62), ("H-060", 0.58), ("H-070", 0.55))
RANK_10 = _top(("H-021", 0.81), ("H-009", 0.74), ("H-070", 0.69), ("H-022", 0.62), ("H-060", 0.58))


def _sc(hid: str, frm: str, to: str, step: int | None = None, before: int | None = None,
        after: int | None = None) -> dict:
    ev = {"type": "state_change", "hypothesis_id": hid, "from": frm, "to": to}
    if step is not None:
        ev["step"] = step
    if before is not None:
        ev["evidence_points_before"], ev["evidence_points_after"] = before, after
    return ev


def _req_event(req: dict, budget_spent: int) -> dict:
    ev = {"type": "request", **{k: v for k, v in req.items() if k != "api_request_id"}}
    ev["budget_spent"] = budget_spent
    return ev


def build_events() -> list[tuple[str, dict]]:
    """(ts, event without seq/ts/run_id) in run order."""
    r = {req["request_id"]: req for req in REQUESTS}

    def served(doc_id, entry_id, ctype, parsed_by):
        return {"document_id": doc_id, "entry_id": entry_id, "content_type": ctype, "parsed_by": parsed_by}

    def field(name, doc_value, reg_value, match, meaning):
        return {"field": name, "document_value": doc_value, "registry_value": reg_value, "match": match,
                "meaning": meaning}

    return [
        ("2026-11-28T09:00:00Z", {"type": "run_start", "profile": "practice", "dataset": "practice",
                                  "config_hash": "9999c0ffee01", "unit_cap": 300, "dry_run": False}),
        ("2026-11-28T09:00:04Z", {"type": "stage0", "entries": 45165, "parse_rate_by_source": PARSE_RATES,
                                  "active_rules": ACTIVE_RULES, "disabled_rules": DISABLED_RULES,
                                  "person_level": True}),
        ("2026-11-28T09:00:06Z", {"type": "rule_result", "rule_id": "phantom_supplier", "flags": 4, "hypotheses": 1}),
        ("2026-11-28T09:00:06Z", {"type": "rule_result", "rule_id": "split_purchases", "flags": 4, "hypotheses": 1}),
        ("2026-11-28T09:00:07Z", {"type": "rule_result", "rule_id": "ghost_payroll", "flags": 3, "hypotheses": 1}),
        ("2026-11-28T09:00:07Z", {"type": "rule_result", "rule_id": "fast_payment", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:00:08Z", {"type": "rule_result", "rule_id": "duplicate_payments", "flags": 0, "hypotheses": 0}),
        ("2026-11-28T09:00:08Z", {"type": "rule_result", "rule_id": "expense_claims", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:00:09Z", {"type": "rule_result", "rule_id": "period_end_sales", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:01:10Z", _sc("H-031", "SUSPICION", "CLEARED_FOR_HYPOTHESIS", 4, 12, 4)),
        # step 5: before/after card for R-005
        ("2026-11-28T09:02:00Z", {"type": "ranking", "step": 5, "top": RANK_5, "dropped_criteria": ["cosine_similarity"]}),
        ("2026-11-28T09:02:01Z", _req_event(r["R-005"], 1)),
        ("2026-11-28T09:02:01Z", _sc("H-009", "SUSPICION", "EVIDENCE_REQUESTED", 5)),
        ("2026-11-28T09:02:05Z", {"type": "documents", "step": 5, "request_id": "R-005",
                                  "served": [served(DOC_CSV_ID, "GJ-2025-0099201", "text/csv", "csv")],
                                  "unavailable": []}),
        ("2026-11-28T09:02:06Z", {"type": "comparison", "step": 5, "entry_id": "GJ-2025-0099201",
                                  "document_id": DOC_CSV_ID,
                                  "fields": [field("Pay account", "…7719", "…7719", True,
                                                   "ghost employee paid into the payroll administrator's account")],
                                  "evidence_ids": ["EV-031", "EV-032"],
                                  "roles_added": [{"person_id": "p-99903", "role": "interested_party"},
                                                  {"person_id": "p-99908", "role": "beneficiary"}]}),
        ("2026-11-28T09:02:06Z", _sc("H-009", "EVIDENCE_REQUESTED", "SUSPICION", 5, 14, 41)),
        # step 6: a rejected request changes no score
        ("2026-11-28T09:02:07Z", {"type": "ranking", "step": 6, "top": RANK_6, "dropped_criteria": []}),
        ("2026-11-28T09:03:12Z", {"type": "pbc_rejected", "step": 6, "entry_ids": ["GJ-2025-0099103"],
                                  "http_status": 422, "code": "CLARIFICATION_REQUIRED", "reason": "no_evidence",
                                  "units": 0}),
        # step 7: before/after card for R-007
        ("2026-11-28T09:03:13Z", {"type": "ranking", "step": 7, "top": RANK_6, "dropped_criteria": []}),
        ("2026-11-28T09:03:14Z", _req_event(r["R-007"], 3)),
        ("2026-11-28T09:03:14Z", _sc("H-021", "SUSPICION", "EVIDENCE_REQUESTED", 7)),
        ("2026-11-28T09:03:14Z", _sc("H-022", "SUSPICION", "EVIDENCE_REQUESTED", 7)),
        ("2026-11-28T09:03:19Z", {"type": "documents", "step": 7, "request_id": "R-007",
                                  "served": [served(DOC_HTML_ID, "GJ-2025-0099101", "text/html", "html")],
                                  "unavailable": [{"entry_id": "GJ-2025-0099102", "status": "unavailable",
                                                   "reason": "Invoice not on file"}]}),
        ("2026-11-28T09:03:21Z", {"type": "comparison", "step": 7, "entry_id": "GJ-2025-0099101",
                                  "document_id": DOC_HTML_ID,
                                  "fields": [field("bank_account", "…4471", "…4471", True,
                                                   "supplier bank = employee payroll bank")],
                                  "evidence_ids": ["EV-014"],
                                  "roles_added": [{"person_id": "p-99901", "role": "interested_party"}]}),
        ("2026-11-28T09:03:21Z", _sc("H-021", "EVIDENCE_REQUESTED", "SUSPICION", 7, 12, 39)),
        ("2026-11-28T09:03:21Z", _sc("H-022", "EVIDENCE_REQUESTED", "SUSPICION", 7, 18, 18)),
        # step 8: control sample R-008 finds a duplicate the rule missed
        ("2026-11-28T09:03:22Z", {"type": "ranking", "step": 8, "top": RANK_8, "dropped_criteria": []}),
        ("2026-11-28T09:03:40Z", _req_event(r["R-008"], 4)),
        ("2026-11-28T09:03:45Z", {"type": "documents", "step": 8, "request_id": "R-008",
                                  "served": [served(DOC_RENT_ID, "GJ-2025-0099505", "application/pdf", "pdf_text")],
                                  "unavailable": []}),
        ("2026-11-28T09:03:47Z", {"type": "comparison", "step": 8, "entry_id": "GJ-2025-0099505",
                                  "document_id": DOC_RENT_ID,
                                  "fields": [field("invoice_no", "SP-0325", "SP-325", True,
                                                   "same rent invoice paid again on GJ-2025-0099506")],
                                  "evidence_ids": ["EV-060"], "roles_added": []}),
        ("2026-11-28T09:03:47Z", {"type": "rule_result", "rule_id": "duplicate_payments", "flags": 2, "hypotheses": 1}),
        ("2026-11-28T09:03:47Z", _sc("H-060", "UNFLAGGED", "SUSPICION", 8, 0, 22)),
        # step 9: before/after card for R-009
        ("2026-11-28T09:03:48Z", {"type": "ranking", "step": 9, "top": RANK_9, "dropped_criteria": []}),
        ("2026-11-28T09:04:02Z", _req_event(r["R-009"], 5)),
        ("2026-11-28T09:04:02Z", _sc("H-070", "SUSPICION", "EVIDENCE_REQUESTED", 9)),
        ("2026-11-28T09:04:07Z", {"type": "documents", "step": 9, "request_id": "R-009",
                                  "served": [served(DOC_RECEIPT_ID, "GJ-2025-0099601", "application/pdf", "pdf_text")],
                                  "unavailable": []}),
        ("2026-11-28T09:04:09Z", {"type": "comparison", "step": 9, "entry_id": "GJ-2025-0099601",
                                  "document_id": DOC_RECEIPT_ID,
                                  "fields": [field("total", "412.00", "1412.00", False,
                                                   "receipt total is 1,000.00 lower than the amount claimed")],
                                  "evidence_ids": ["EV-070"],
                                  "roles_added": [{"person_id": "p-99907", "role": "beneficiary"}]}),
        ("2026-11-28T09:04:09Z", _sc("H-070", "EVIDENCE_REQUESTED", "SUSPICION", 9, 12, 33)),
        # step 10: cache hit, no unit charged
        ("2026-11-28T09:04:10Z", {"type": "ranking", "step": 10, "top": RANK_10, "dropped_criteria": []}),
        ("2026-11-28T09:04:10Z", _req_event(r["R-010"], 5)),
        ("2026-11-28T09:04:10Z", _sc("H-060", "SUSPICION", "EVIDENCE_REQUESTED", 10)),
        ("2026-11-28T09:04:11Z", {"type": "documents", "step": 10, "request_id": "R-010",
                                  "served": [served(DOC_RENT_ID, "GJ-2025-0099505", "application/pdf", "pdf_text")],
                                  "unavailable": []}),
        ("2026-11-28T09:04:11Z", _sc("H-060", "EVIDENCE_REQUESTED", "SUSPICION", 10, 22, 22)),
        ("2026-11-28T09:04:12Z", {"type": "ranking", "step": 11, "top": RANK_10, "dropped_criteria": []}),
        # verification
        ("2026-11-28T09:05:00Z", {"type": "verify", "hypothesis_id": "H-009", "finding_ids": ["F-002"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:05:00Z", _sc("H-009", "SUSPICION", "READY_FOR_REVIEW")),
        ("2026-11-28T09:05:01Z", {"type": "verify", "hypothesis_id": "H-021", "finding_ids": ["F-004"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:05:01Z", _sc("H-021", "SUSPICION", "READY_FOR_REVIEW")),
        ("2026-11-28T09:05:02Z", {"type": "verify", "hypothesis_id": "H-022", "finding_ids": ["F-005"],
                                  "verification_status": "failed",
                                  "failed_checks": ["no_cited_document_supports_scheme", "verified_loss_missing"]}),
        ("2026-11-28T09:05:03Z", {"type": "verify", "hypothesis_id": "H-060", "finding_ids": ["F-006"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:05:03Z", _sc("H-060", "SUSPICION", "READY_FOR_REVIEW")),
        ("2026-11-28T09:05:04Z", {"type": "verify", "hypothesis_id": "H-070", "finding_ids": ["F-007"],
                                  "verification_status": "passed", "failed_checks": []}),
        ("2026-11-28T09:05:04Z", _sc("H-070", "SUSPICION", "READY_FOR_REVIEW")),
        # auditor review
        ("2026-11-28T09:18:40Z", {"type": "review_decision", "finding_id": "F-002", "decision": "approved",
                                  "reason": None}),
        ("2026-11-28T09:18:40Z", _sc("H-009", "READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION")),
        ("2026-11-28T09:18:44Z", {"type": "accusation", "finding_id": "F-002", "accusation_id": "acc_9999a002",
                                  "twofa_mode": "vonage", "twofa_verified": True, "http_status": 200,
                                  "practice_result": PRACTICE_RESULT}),
        ("2026-11-28T09:18:44Z", _sc("H-009", "APPROVED_FOR_SUBMISSION", "ACCUSED")),
        ("2026-11-28T09:20:05Z", {"type": "review_decision", "finding_id": "F-006", "decision": "rejected",
                                  "reason": F006_REJECTION}),
        ("2026-11-28T09:20:05Z", _sc("H-060", "READY_FOR_REVIEW", "SUSPICION")),
        ("2026-11-28T09:21:12Z", {"type": "review_decision", "finding_id": "F-007", "decision": "approved",
                                  "reason": None}),
        ("2026-11-28T09:21:12Z", _sc("H-070", "READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION")),
        # step 11: next request is rate-limited, run stops
        ("2026-11-28T09:22:30Z", _sc("H-040", "SUSPICION", "EVIDENCE_REQUESTED", 11)),
        ("2026-11-28T09:22:31Z", {"type": "rate_limited", "step": 11, "entry_ids": SALES_ENTRIES,
                                  "http_status": 429, "retry_after_s": 30.0, "units": 0}),
        ("2026-11-28T09:24:10Z", {"type": "run_end", "budget_spent": 5, "stop_reason": "rate_limited_retry_pending"}),
    ]


def build(out_dir: Path = HERE) -> None:
    out_dir = Path(out_dir)
    docs = out_dir / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    files = {
        DOC_HTML: HTML_TEXT.encode("utf-8"),
        DOC_CSV: CSV_TEXT.encode("utf-8"),
        DOC_RECEIPT: _pdf(RECEIPT_LINES),
        DOC_RENT: _pdf(RENT_LINES),
    }
    for name, data in files.items():
        (docs / name).write_bytes(data)
    records = out_dir / "records"
    for rel, text in {"index.csv": RECORDS_INDEX, **RECORD_FILES}.items():
        (records / rel).parent.mkdir(parents=True, exist_ok=True)
        (records / rel).write_bytes(text.encode("utf-8"))

    snapshot = Snapshot.model_validate(build_snapshot({name: _sha(data) for name, data in files.items()}))
    problems = check_references(snapshot, records_root=records)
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
