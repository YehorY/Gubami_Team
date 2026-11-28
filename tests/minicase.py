"""A synthetic mini case (ledger + records) for people-graph and lead-finder tests.

Every planted case and innocent look-alike is listed in PLANTED / the comments below,
so tests can assert on exact entry numbers.
"""

import csv
import gzip
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import pytest

from auditclue.ingest import LEDGER_COLUMNS, ingest, open_db

D0 = date(2025, 1, 1)

STAFF = [
    # Person ID, Employee no, Name, Title, Department, Site, Manager
    ("p-001", "1001", "Ann Q. Clerk", "Accounts payable specialist", "Finance", "HQ", "p-003"),
    ("p-002", "1002", "Ben R. Clerk", "Accounts payable specialist", "Finance", "HQ", "p-003"),
    ("p-003", "1003", "Cara S. Super", "Accounts payable supervisor", "Finance", "HQ", "p-004"),
    ("p-004", "1004", "Dev T. Money", "Treasury manager", "Finance", "HQ", ""),
    ("p-005", "1005", "Yuki Y. Blackford", "Buyer", "Procurement", "HQ", "p-004"),
    ("p-006", "1006", "Eve U. Boss", "Chief financial officer", "Finance", "HQ", ""),
    # payroll and expense population
    *[(f"p-1{i:02d}", f"21{i:02d}", f"Op {i} Machinist", "Machine operator", "Production", "Plant", "p-003")
      for i in range(1, 9)],
    *[(f"p-1{i:02d}", f"21{i:02d}", f"Tech {i} Builder", "Production technician", "Production", "Plant", "p-003")
      for i in range(11, 16)],
    ("p-120", "2120", "Gus T. Ghostly", "Machine operator", "Production", "Plant", "p-003"),       # ghost
    ("p-121", "2121", "Hal U. Ghostly", "Production technician", "Production", "Plant", "p-003"),  # ghost
]

SUPPLIERS = [
    ("supplier-001", "Alder Freight Co", "services", "Town"),       # planted fast payment
    ("supplier-002", "Birch Seals LLC", "goods", "Town"),           # always paid fast: look-alike
    ("supplier-003", "Cedar Tools Ltd", "goods", "Town"),           # planted duplicate payment
    ("supplier-004", "Dun Optics Inc", "goods", "Town"),            # duplicate that is refunded
    ("supplier-005", "Elm Consulting Co", "services", "Town"),      # planted split under limit
    ("supplier-006", "Fir Legal LLC", "services", "Town"),          # two under-limit a month apart
    ("supplier-007", "Oak Partners Ltd", "services", "Town"),       # name-matching tests
    ("supplier-008", "Oak Partners Ltd Holdings", "services", "Town"),
    ("supplier-009", "Gale Retainers LLC", "services", "Town"),     # monthly retainers: not duplicates
    ("supplier-010", "Hazel Pumps Inc", "goods", "Town"),           # void and reissue in payment source
    ("supplier-011", "Ivy Valves Co", "goods", "Town"),             # void and reissue via a journal
    ("supplier-012", "Juniper Labs Co", "services", "Town"),        # invoice and its own reversal
    ("supplier-013", "Kestrel Linen LLC", "services", "Town"),      # even weekly series under the limit
    ("supplier-014", "Larch Media Inc", "services", "Town"),        # cluster under a limit approver lacks
]

AUTHORITY = [
    ("ap_sup", "Accounts payable supervisor", "10000.00", "own function"),
    ("treasury", "Treasury manager", "250000.00", "own function"),
    ("cfo", "Chief financial officer", "Unlimited", "all"),
    ("ap", "Accounts payable specialist", "0.00", "own function"),
]

DISCLOSURES = [
    ("2023-01-04", "Yuki Y. Blackford (p-005)", "Cedar Tools Ltd", "supplier-003", "small shareholding in a supplier"),
    ("2022-05-14", "Ann Q. Clerk (p-001)", "-", "-", "outside directorship"),
    ("2024-06-01", "Ghost Person (p-999)", "Cedar Tools Ltd", "supplier-003", "family interest"),
]

DELEGATIONS = [
    ("Eve U. Boss (p-006)", "Cara S. Super (p-003)", "2025-01-10", "2025-01-20", "period-end close"),
    ("Eve U. Boss (p-006)", "Dev T. Money (p-004)", "2025-03-01", "2025-03-31", "standing journal approval"),
]

# Payroll: (employee no, net pay, first month index 0..7, flat?) - see build_payroll.
PAYROLL_PLANTED = ["2120", "2121"]          # ghosts: far above title median, flat, both start in month 4
PAYROLL_REHIRE = "2107"                      # final pay in month 2, paid again from month 4 (decoy)
PAYROLL_SEVERANCE = "2108"                   # single severance payslip in month 3, then nothing (decoy)
EXPENSE_PLANTED = "2113"                     # non-round claims hugging the 500 line
EXPENSE_ALLOWANCE = "2114"                   # round allowances just under 500 (decoy)
EXPENSE_HEAVY = "2115"                       # many ordinary claims, none structured (look-alike)

PLANTED = {
    "fast_payment": ["AP-0105", "CD-0105"],
    "duplicate_payment": ["AP-0301", "CD-0301", "CD-0302"],
    "split_under_limit": ["AP-0501", "AP-0502", "AP-0503"],
}
# The entry an investigator should request first for each planted lead.
REQUEST_FIRST = {"fast_payment": "AP-0105", "duplicate_payment": "AP-0301", "split_under_limit": "AP-0503"}
# (pattern, supplier) pairs that must never produce a lead.
LOOK_ALIKES = [
    ("fast_payment", "supplier-002"),
    ("duplicate_payment", "supplier-004"),
    ("duplicate_payment", "supplier-009"),
    ("duplicate_payment", "supplier-010"),
    ("duplicate_payment", "supplier-011"),
    ("split_under_limit", "supplier-006"),
    ("split_under_limit", "supplier-012"),
    ("split_under_limit", "supplier-013"),
    ("split_under_limit", "supplier-014"),
]


def _lcg(seed: int):
    """Deterministic pseudo-random numbers in [0, 1)."""
    state = seed
    while True:
        state = (state * 1103515245 + 12345) % (2 ** 31)
        yield state / 2 ** 31


class Ledger:
    def __init__(self):
        self.rows: list[dict[str, str]] = []
        self.line_no = 0

    def entry(self, number, day, source, doc, memo, amount, debit_account, credit_account,
              preparer="p-001", approver=""):
        for line, (account, debit, credit) in enumerate(
            [(debit_account, amount, "0"), (credit_account, "0", amount)], start=1
        ):
            self.line_no += 1
            self.rows.append({
                "Entry number": number, "Line": str(line), "Line ID": f"L-{self.line_no:05d}",
                "Parent line ID": f"L-{self.line_no:05d}", "Posting date": (D0 + timedelta(days=day)).isoformat(),
                "Source": source, "Document number": doc, "Memo": memo, "Account": account,
                "Debit": debit, "Credit": credit, "Preparer": "", "Approver": "", "Status": "posted",
                "Company": "Mini Co", "Company code": "MC1", "Preparer ID": preparer, "Approver ID": approver,
            })

    def multi(self, number, day, source, doc, memo, lines, preparer="", approver=""):
        """An entry with several (account, debit, credit) lines."""
        for line, (account, debit, credit) in enumerate(lines, start=1):
            self.line_no += 1
            self.rows.append({
                "Entry number": number, "Line": str(line), "Line ID": f"L-{self.line_no:05d}",
                "Parent line ID": f"L-{self.line_no:05d}", "Posting date": (D0 + timedelta(days=day)).isoformat(),
                "Source": source, "Document number": doc, "Memo": memo, "Account": account,
                "Debit": debit, "Credit": credit, "Preparer": "", "Approver": "", "Status": "posted",
                "Company": "Mini Co", "Company code": "MC1", "Preparer ID": preparer, "Approver ID": approver,
            })

    def payslip(self, number, month, employee_no, net, note=""):
        gross, withheld = round(net * 1.3, 2), round(net * 0.3, 2)
        memo = f"Payroll 2025-{month + 1:02d} employee {employee_no}" + (f" {note}" if note else "")
        self.multi(number, 25 + 30 * month, "Payroll", f"PAYSLIP-2025-{month + 1:02d}-{employee_no}", memo, [
            ("WAGES 001 Wages", f"{gross:.2f}", "0"), ("WH PAYABLE 001 Withholdings", "0", f"{withheld:.2f}"),
            ("CASH 002 Payroll bank", "0", f"{gross - withheld:.2f}")])

    def claim(self, number, day, employee_no, person_id, amount):
        self.entry(number, day, "Expense Claims", f"EC-{number}", f"Expense claim EC-{number} employee {employee_no}",
                   f"{amount:.2f}", "TRAVEL 001 Travel", "CASH 001 Cash", preparer=person_id, approver="p-004")

    def invoice(self, number, day, supplier, inv, amount, approver="", account="EXP 001 Expenses"):
        self.entry(number, day, "Accounts Payable", inv, f"{supplier} inv {inv}", amount,
                   account, "AP 001 Accounts payable", approver=approver)

    def payment(self, number, day, supplier, inv, amount):
        self.entry(number, day, "Cash Disbursements", f"PAYREF-{number}", f"AP pymt - {supplier} inv {inv}",
                   amount, "AP 001 Accounts payable", "CASH 001 Cash", preparer="p-002", approver="p-004")


def build_ledger() -> Ledger:
    led = Ledger()
    # Alder Freight Co: four invoices paid after 30 days, the fifth paid the next day (planted).
    for i, day in enumerate([0, 20, 40, 60]):
        led.invoice(f"AP-010{i + 1}", day, "Alder Freight Co", f"INV-11{i}", "1200.00")
        led.payment(f"CD-010{i + 1}", day + 30, "Alder Freight Co", f"INV-11{i}", "1200.00")
    led.invoice("AP-0105", 100, "Alder Freight Co", "INV-115", "4800.00")
    led.payment("CD-0105", 101, "Alder Freight Co", "INV-115", "4800.00")
    # Birch Seals LLC: always paid within one or two days (innocent look-alike).
    for i, (day, gap) in enumerate([(5, 1), (25, 2), (45, 1), (65, 2), (85, 1)]):
        led.invoice(f"AP-020{i + 1}", day, "Birch Seals LLC", f"B-{i}", "700.00")
        led.payment(f"CD-020{i + 1}", day + gap, "Birch Seals LLC", f"B-{i}", "700.00")
    # Cedar Tools Ltd: one invoice paid twice, the second time under an altered number (planted).
    led.invoice("AP-0301", 10, "Cedar Tools Ltd", "INV-1001", "5000.00")
    led.payment("CD-0301", 40, "Cedar Tools Ltd", "INV-1001", "5000.00")
    led.payment("CD-0302", 47, "Cedar Tools Ltd", "INV-1001-1", "5000.00")
    led.invoice("AP-0302", 50, "Cedar Tools Ltd", "INV-1002", "900.00")
    led.payment("CD-0303", 80, "Cedar Tools Ltd", "INV-1002", "900.00")
    # Dun Optics Inc: paid twice, then the duplicate is refunded (innocent look-alike).
    led.invoice("AP-0401", 12, "Dun Optics Inc", "INV-2001", "4000.00")
    led.payment("CD-0401", 42, "Dun Optics Inc", "INV-2001", "4000.00")
    led.payment("CD-0402", 49, "Dun Optics Inc", "INV-2001", "4000.00")
    led.entry("CR-0401", 60, "Cash Receipts", "RCPT-1", "Refund - Dun Optics Inc duplicate pymt inv INV-2001",
              "4000.00", "CASH 001 Cash", "EXP 001 Expenses", preparer="p-002")
    # Elm Consulting Co: three invoices within six days, each just under the 10,000 limit (planted).
    led.invoice("AP-0501", 120, "Elm Consulting Co", "E-1", "9200.00", approver="p-003")
    led.invoice("AP-0502", 122, "Elm Consulting Co", "E-2", "9500.00", approver="p-003")
    led.invoice("AP-0503", 126, "Elm Consulting Co", "E-3", "9800.00", approver="p-003")
    # Fir Legal LLC: two invoices just under the limit, a month apart (innocent look-alike).
    led.invoice("AP-0601", 130, "Fir Legal LLC", "F-1", "9300.00", approver="p-003")
    led.invoice("AP-0602", 166, "Fir Legal LLC", "F-2", "9400.00", approver="p-003")
    # Name matching: longest supplier name wins, unknown names and partial words do not match.
    led.entry("GJ-0701", 140, "General", "GJ-0701", "Wire payment - Oak Partners Ltd Holdings retainer",
              "100.00", "EXP 001 Expenses", "CASH 001 Cash", approver="p-003")
    led.entry("GJ-0702", 141, "General", "GJ-0702", "Wire payment - Oak Partners Ltd retainer",
              "100.00", "EXP 001 Expenses", "CASH 001 Cash", approver="p-003")
    led.entry("GJ-0703", 142, "General", "GJ-0703", "Wire payment - Ghost Supplies Inc retainer",
              "100.00", "EXP 001 Expenses", "CASH 001 Cash", approver="p-003")
    led.entry("GJ-0704", 143, "General", "GJ-0704", "Wire payment - Oak Partners Ltdx retainer",
              "100.00", "EXP 001 Expenses", "CASH 001 Cash", approver="p-003")
    # Gale Retainers LLC: four monthly retainers, same amount, distinct numbers, each paid once.
    for i, day in enumerate([10, 40, 70, 100]):
        led.invoice(f"AP-090{i + 1}", day, "Gale Retainers LLC", f"2025-000{i + 1}", "3000.00")
        led.payment(f"CD-090{i + 1}", day + 30, "Gale Retainers LLC", f"2025-000{i + 1}", "3000.00")
    # Hazel Pumps Inc: paid, the payment voided in the payment source, then reissued.
    led.invoice("AP-1001", 15, "Hazel Pumps Inc", "INV-3001", "6000.00")
    led.payment("CD-1001", 45, "Hazel Pumps Inc", "INV-3001", "6000.00")
    led.entry("CD-1002", 47, "Cash Disbursements", "PAYREF-CD-1002", "AP pymt void - Hazel Pumps Inc inv INV-3001",
              "6000.00", "CASH 001 Cash", "AP 001 Accounts payable", preparer="p-002", approver="p-004")
    led.payment("CD-1003", 50, "Hazel Pumps Inc", "INV-3001", "6000.00")
    # Ivy Valves Co: paid, the payment reversed by a journal, then reissued.
    led.invoice("AP-1101", 16, "Ivy Valves Co", "INV-4001", "7000.00")
    led.payment("CD-1101", 46, "Ivy Valves Co", "INV-4001", "7000.00")
    led.entry("GJ-1101", 48, "General", "GJ-1101", "Reversal of payment - Ivy Valves Co inv INV-4001",
              "7000.00", "CASH 001 Cash", "AP 001 Accounts payable", approver="p-003")
    led.payment("CD-1102", 52, "Ivy Valves Co", "INV-4001", "7000.00")
    # Juniper Labs Co: an under-limit invoice and its own reversal two days later.
    led.invoice("AP-1201", 150, "Juniper Labs Co", "J-1", "9400.00", approver="p-003")
    led.entry("AP-1202", 152, "Accounts Payable", "J-1", "Void duplicate entry - Juniper Labs Co inv J-1",
              "9400.00", "AP 001 Accounts payable", "EXP 001 Expenses", approver="p-003")
    # Kestrel Linen LLC: an even weekly series of deliveries just under the limit.
    for i in range(6):
        led.invoice(f"AP-130{i + 1}", 200 + 7 * i, "Kestrel Linen LLC", f"K-{i}", "9000.00", approver="p-003")
    # Larch Media Inc: two invoices just under 10,000 within days, approved by the unlimited CFO.
    led.invoice("AP-1401", 170, "Larch Media Inc", "L-1", "9300.00", approver="p-006")
    led.invoice("AP-1402", 172, "Larch Media Inc", "L-2", "9600.00", approver="p-006")
    # Payroll line naming an employee number (coverage report).
    build_payroll(led)
    build_expenses(led)
    led.entry("PR-0001", 31, "Payroll", "PAYSLIP-1001", "Payroll 2025-01 employee 1001", "2500.00",
              "WAGES 001 Wages", "CASH 001 Cash")
    return led


def build_payroll(led: Ledger) -> None:
    rnd = _lcg(7)
    for i in list(range(1, 9)) + list(range(11, 16)):
        no, base = f"21{i:02d}", (3000.0 if i < 11 else 3500.0)
        for month in range(8):
            if no == PAYROLL_SEVERANCE and month > 3:
                break
            if no == PAYROLL_REHIRE and month == 3:
                continue
            note = ("final pay" if no == PAYROLL_REHIRE and month == 2 else
                    "severance" if no == PAYROLL_SEVERANCE and month == 3 else "")
            led.payslip(f"PR-{no}-{month}", month, no, round(base * (0.95 + 0.1 * next(rnd)), 2), note)
    for no, net in (("2120", 7500.0), ("2121", 6000.0)):
        for month in range(4, 8):
            led.payslip(f"PR-{no}-{month}", month, no, net)


def build_expenses(led: Ledger) -> None:
    rnd = _lcg(11)
    number = 70000
    claimants = [(f"21{i:02d}", f"p-1{i:02d}") for i in list(range(1, 9)) + [11, 12]]
    for no, pid in claimants:  # ordinary claims spread over 15..1200
        for _ in range(25):
            number += 1
            led.claim(str(number), int(next(rnd) * 230), no, pid, round(15 + next(rnd) * 1185, 2))
    for _ in range(14):  # planted: non-round claims hugging the line
        number += 1
        led.claim(str(number), int(next(rnd) * 230), EXPENSE_PLANTED, "p-113", round(470 + next(rnd) * 29.5, 2))
    for _ in range(10):
        number += 1
        led.claim(str(number), int(next(rnd) * 230), EXPENSE_PLANTED, "p-113", round(20 + next(rnd) * 300, 2))
    for k in range(20):  # decoy: round receipt-free allowances just under the line
        number += 1
        led.claim(str(number), int(next(rnd) * 230), EXPENSE_ALLOWANCE, "p-114", float((480, 490, 495)[k % 3]))
    for _ in range(40):  # heavy but ordinary claimant
        number += 1
        led.claim(str(number), int(next(rnd) * 230), EXPENSE_HEAVY, "p-115", round(15 + next(rnd) * 400, 2))
    led.entry("EC-R1", 120, "Expense Claims", "EC-R1", "Repayment of overclaimed amount EC-R1 employee 2112",
              "60.00", "CASH 001 Cash", "TRAVEL 001 Travel", preparer="p-112", approver="p-004")


def _write_csv(path: Path, header: list[str], rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def write_case(root: Path) -> None:
    """Write data/<practice>/raw/ledger.csv.gz and records/ under root."""
    case = root / "practice"
    (case / "raw").mkdir(parents=True, exist_ok=True)
    headers = [header for header, *_ in LEDGER_COLUMNS]
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        writer.writerows(build_ledger().rows)
    records = case / "records"
    _write_csv(records / "company" / "staff-directory.csv",
               ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"], STAFF)
    _write_csv(records / "company" / "supplier-list.csv", ["Supplier ID", "Name", "Category", "City"], SUPPLIERS)
    _write_csv(records / "authority_matrix" / "all.csv", ["Role", "Title", "Approval limit", "Scope"], AUTHORITY)
    _write_csv(records / "disclosures" / "all.csv",
               ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature"], DISCLOSURES)
    _write_csv(records / "delegations" / "all.csv", ["From", "To", "Valid from", "Valid to", "Scope"], DELEGATIONS)


def build(root: Path, monkeypatch) -> None:
    """Write and ingest the mini case under root (for ad-hoc probes; tests use `session`)."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(root))
    write_case(root)
    ingest("practice")


_ROOT: Path | None = None


@contextmanager
def session(tmp_path_factory, *mutations: str):
    """Open the mini case (built once per test run, always at the same path) and yield a chDB session.

    chDB runs one embedded server per process, bound to one path, so every test uses this one
    path and closes its session at once. With `mutations`, the tables are copied into a scratch
    database, the SQL statements are applied there, and the scratch database is dropped afterwards.
    """
    global _ROOT
    with pytest.MonkeyPatch.context() as mp:
        if _ROOT is None:
            root = tmp_path_factory.mktemp("minicase")
            mp.setenv("AUDIT_CLUE_DATA_DIR", str(root))
            write_case(root)
            ingest("practice")
            _ROOT = root
        mp.setenv("AUDIT_CLUE_DATA_DIR", str(_ROOT))
        db = open_db("practice")
        try:
            if mutations:
                tables = db.query("SELECT name FROM system.tables WHERE database = 'default'", "CSV").data()
                db.query("DROP DATABASE IF EXISTS scratch")
                db.query("CREATE DATABASE scratch")
                for name in tables.split():
                    name = name.strip('"')
                    db.query(f"CREATE TABLE scratch.`{name}` ENGINE = MergeTree ORDER BY tuple() "
                             f"AS SELECT * FROM default.`{name}`")
                db.query("USE scratch")
                for sql in mutations:
                    db.query(sql)
            yield db
        finally:
            if mutations:
                db.query("USE default")
                db.query("DROP DATABASE IF EXISTS scratch")
            db.close()


def _q(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def insert_entries(build) -> list[str]:
    """SQL inserting the entries a `build(ledger)` function posts into ledger_lines and entries
    (entries derived the way ingest derives them), for scenario tests on a scratch database."""
    led = Ledger()
    led.line_no = 90000
    build(led)
    lines, entries = [], {}
    for r in led.rows:
        lines.append("(" + ", ".join(_q(v) for v in (
            r["Entry number"], r["Line"], r["Line ID"], r["Parent line ID"], r["Posting date"], r["Source"],
            r["Document number"], r["Memo"], r["Account"], r["Debit"], r["Credit"], "posted",
            r["Preparer ID"], r["Approver ID"])) + ")")
        e = entries.setdefault(r["Entry number"], {**r, "amount": 0.0, "accounts": []})
        e["amount"] += float(r["Debit"])
        e["accounts"].append(r["Account"])
    rows = ["(" + ", ".join([_q(e["Entry number"]), _q(e["Posting date"]), _q(e["Source"]),
                             _q(e["Document number"]), _q(e["Memo"]), _q(f"{e['amount']:.2f}"),
                             _q(e["Preparer ID"]), _q(e["Approver ID"]),
                             "[" + ", ".join(_q(a) for a in e["accounts"]) + "]"]) + ")"
            for e in entries.values()]
    return [
        "INSERT INTO ledger_lines (entry_number, line, line_id, parent_line_id, posting_date, source, "
        "document_number, memo, account, debit, credit, status, preparer_id, approver_id) VALUES " + ", ".join(lines),
        "INSERT INTO entries (entry_number, posting_date, source, document_number, memo, amount, preparer_id, "
        "approver_id, accounts) VALUES " + ", ".join(rows),
    ]


def insert_suppliers(*rows: tuple[str, str]) -> str:
    return "INSERT INTO suppliers (supplier_id, name) VALUES " + ", ".join(f"({_q(i)}, {_q(n)})" for i, n in rows)


def update(table: str, assignment: str, where: str = "1") -> str:
    """An ALTER TABLE ... UPDATE that completes before returning."""
    return f"ALTER TABLE {table} UPDATE {assignment} WHERE {where} SETTINGS mutations_sync = 1"
