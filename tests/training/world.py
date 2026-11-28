"""Task 43: a small synthetic company (ledger + free records + the organiser's documents per entry) for the training suite.

A `World` holds invented people, suppliers, customers and ledger entries. Each entry knows which documents the
organiser's document system would return for it (`documents(entry_number)`), built from the entry's own references
in the layouts of `render.py` and the field names of docs/cortea/document_kinds.md. Background activity (purchases
and payments, sales with delivery and receipt, payroll, expense claims, accruals, bank charges, rent) is generated
from a fixed seed; the case modules add the scheme, the honest twins and the look-alikes, and the ground truth.

Formats vary per case on purpose (`Fmt`): ledger date order and separators, decimal comma, renamed ledger headers,
the account column with or without the "Source account" prefix, renamed record registers, document date styles.
Everything is deterministic: fixed seeds, entries renumbered in date order, documents sorted.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from tests.training import render as R

PRACTICE_HEADERS = ["Entry number", "Line", "Line ID", "Parent line ID", "Posting date", "Source", "Document number",
                    "Memo", "Account", "Debit", "Credit", "Preparer", "Approver", "Status", "Company", "Company code",
                    "Preparer ID", "Approver ID"]
RENAMED_HEADERS = {"Entry number": "Journal no", "Line": "Line no", "Line ID": "Line key",
                   "Parent line ID": "Original line id", "Posting date": "Booking date", "Source": "Journal source",
                   "Document number": "Document no", "Memo": "Text", "Account": "GL account", "Debit": "Dr",
                   "Credit": "Cr", "Preparer": "Entered by", "Approver": "Approved by", "Status": "Status",
                   "Company": "Company", "Company code": "Company code", "Preparer ID": "Entered by ID",
                   "Approver ID": "Approved by ID"}


class Rnd:
    """A deterministic LCG (no global random state)."""

    def __init__(self, seed: int):
        self.state = seed * 7919 + 17

    def r(self) -> float:
        self.state = (self.state * 1103515245 + 12345) % (2 ** 31)
        return self.state / 2 ** 31

    def between(self, lo: float, hi: float) -> float:
        return round(lo + self.r() * (hi - lo), 2)

    def pick(self, items):
        return items[int(self.r() * len(items)) % len(items)]

    def digits(self, n: int) -> str:
        return "".join(str(int(self.r() * 10) % 10) for _ in range(n))


@dataclass
class Fmt:
    ledger_dates: str = "mdy"          # mdy 01/31/2025 | iso 2025-01-31 | dmy 31.01.2025
    decimal: str = "."                 # "," writes 1234,56 with ";" as delimiter
    headers: str = "practice"          # practice | renamed
    account_prefix: bool = True        # "Source account CASH 001 Cash" or "CASH 001 Cash"
    supplier_register: str = "company/supplier-list.csv"
    supplier_header: tuple = ("Supplier ID", "Name", "Category", "City")
    staff_register: str = "company/staff-directory.csv"
    staff_header: tuple = ("Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager")
    doc_dates: str = "iso"             # iso 2025-01-31 | long 31 January 2025
    entry_prefix: str = "GJ"

    def note(self) -> str:
        parts = [f"ledger dates {self.ledger_dates}", f"decimal '{self.decimal}'", f"headers {self.headers}",
                 "account prefix" if self.account_prefix else "no account prefix",
                 f"suppliers in {self.supplier_register} {list(self.supplier_header)}",
                 f"staff in {self.staff_register}", f"document dates {self.doc_dates}", f"entries {self.entry_prefix}-"]
        return "; ".join(parts)


@dataclass
class Co:
    name: str
    code: str
    street: str
    city: str
    reg: str
    bank: str
    cash_acct: str
    payroll_acct: str
    registrar: str


@dataclass
class Person:
    pid: str
    empno: str
    name: str
    title: str
    dept: str
    site: str
    manager: str = ""
    role: str = "staff"
    limit: str = "0.00"
    home: str = ""
    payroll_acct: str = ""
    expense_acct: str = ""
    household: list = field(default_factory=list)   # (name, relationship, address)
    hire: str = "2019-03-01"
    leave: str = ""
    gross: float = 4000.0
    hr_actions: list = field(default_factory=list)  # (action, effective, amount, approved_by pid, ref)
    bank_changes: list = field(default_factory=list)  # (changed on, old, new, request)
    timesheet: dict = field(default_factory=dict)  # period -> hours (default 160 for paid months)
    no_timesheet: set = field(default_factory=set)
    incentive: dict | None = None  # {period, prior, target, booked, payout, paid_in, credited, clawback, rows}
    on_payroll: bool = True


@dataclass
class Party:
    sid: str
    name: str
    category: str
    city: str
    reg: str
    address: str
    account: str
    bank: str = "Harlan Commercial Bank"
    terms: int = 30
    onboarded_on: str = "2018-04-01"
    onboarded_by: str = ""
    owners: list = field(default_factory=list)      # (name, holding, since)
    officers: list = field(default_factory=list)    # (name, role, since)
    holder: tuple | None = None                     # (holder name, holder address) of `account`; default the party
    rep: str = ""                                   # customers: account rep pid
    contracts: list = field(default_factory=list)   # (ref, type, signed, start, end, value)
    bank_notices: list = field(default_factory=list)  # (effective, new account, reason)
    payee_from: str = "supplier master"
    listed: bool = True
    expense_account: str = "prof"                   # services suppliers: the expense account their invoices hit


@dataclass
class Entry:
    key: int
    day: date
    source: str
    doc: str
    memo: str
    lines: list                       # (account, debit, credit) floats
    preparer: str = ""
    approver: str = ""
    kind: str = "jv"
    ref: dict = field(default_factory=dict)
    number: str = ""

    @property
    def amount(self) -> float:
        return round(sum(d for _, d, _ in self.lines), 2)

    @property
    def short(self) -> str:
        return str(int(self.number.rsplit("-", 1)[1]))


@dataclass
class Truth:
    """One culprit of a training case."""
    pid: str
    scheme: str
    entries: list                     # Entry objects of the scheme
    deciding: list                    # Entry objects whose documents settle it
    fields: list                      # (doc kind, label) the decision rests on
    expect: str                       # ready | strong_candidate | accomplice
    cash: bool = True
    note: str = ""


@dataclass
class Innocent:
    pid: str
    why: str
    entries: list = field(default_factory=list)


ACC = {
    "cash": "CASH 001 Cash", "payroll_bank": "CASH 002 Payroll bank account", "ar": "AR 001 Accounts receivable",
    "ap": "AP 001 Accounts payable", "inv": "INVENTORY 001 Inventory", "fa": "FIXED ASSET 001 Property and equipment",
    "rev": "SALES 001 Product sales", "cogs": "COGS 001 Cost of goods sold", "wages": "WAGES 001 Wages and salaries",
    "ptax": "PAYROLL TAX 001 Employer payroll taxes", "wh": "WH PAYABLE 001 Payroll withholdings payable",
    "prof": "PROF FEES 001 Professional fees", "repairs": "REPAIRS 001 Repairs and maintenance",
    "office": "OFFICE 001 Office and supplies", "travel": "TRAVEL 001 Travel", "meals": "MEALS 001 Meals and entertainment",
    "rent": "RENT 001 Rent and occupancy", "utilities": "UTILITIES 001 Utilities", "accrued": "ACCRUED 001 Accrued expenses",
    "bankfees": "BANK FEES 001 Bank charges", "equity": "CAPITAL 001 Retained earnings", "loss": "STOCK LOSS 001 Inventory write-offs",
    "freight": "FREIGHT 001 Freight and logistics",
}


def chart_rows(extra: dict | None = None) -> list[tuple[str, str]]:
    rows = {}
    for full in list(ACC.values()) + list((extra or {}).values()):
        parts = full.split(" ")
        code = " ".join(parts[:2]) if parts[1].isdigit() else " ".join(parts[:3])
        rows[code] = full[len(code) + 1:]
    return sorted(rows.items())


class World:
    def __init__(self, *, case_id: str, seed: int, co: Co, fmt: Fmt, start: date = date(2025, 1, 1), months: int = 12,
                 extra_accounts: dict | None = None):
        self.case_id, self.seed, self.co, self.fmt = case_id, seed, co, fmt
        self.rnd = Rnd(seed)
        self.start, self.months = start, months
        self.people: dict[str, Person] = {}
        self.parties: dict[str, Party] = {}
        self.entries: list[Entry] = []
        self.truth: list[Truth] = []
        self.innocents: list[Innocent] = []
        self.disclosures: list[tuple] = []
        self.delegations: list[tuple] = []
        self.authority: list[tuple] = [
            ("ceo", "Chief executive officer", "Unlimited", "all"), ("cfo", "Chief financial officer", "Unlimited", "all"),
            ("controller", "Financial controller", "250000.00", "own function"),
            ("dept_mgr", "Department manager", "25000.00", "own function"),
            ("ap_sup", "Accounts payable supervisor", "10000.00", "own function"),
            ("ap", "Accounts payable specialist", "0.00", "own function"), ("staff", "Staff", "0.00", "own function")]
        self.extra_accounts = dict(extra_accounts or {})
        self.extra_records: dict[str, str] = {}   # relative path -> text
        self.messages: dict[int, list] = {}       # entry key -> (from pid, to pid, when, subject, body)
        self.changes: dict[int, list] = {}        # entry key -> (when, by pid, record, type, field, old, new)
        self.stock_moves: list[tuple] = []        # (date, movement, site, item, qty, document, entry key)
        self._n = 0
        self.notes: list[str] = []
        self.budget = 30

    # ---------------------------------------------------------------- helpers

    def d(self, day: date) -> str:
        return day.isoformat() if self.fmt.doc_dates == "iso" else f"{day.day} {day.strftime('%B')} {day.year}"

    def ref(self, pid: str) -> str:
        p = self.people[pid]
        return f"{p.name} ({pid})"

    def acct(self) -> str:
        return "ACCT-" + self.rnd.digits(12)

    def regno(self) -> str:
        return "REG-" + self.rnd.digits(8)

    def entry(self, day: date, source: str, doc: str, memo: str, lines, preparer="", approver="", kind="jv",
              **ref) -> Entry:
        self._n += 1
        e = Entry(self._n, day, source, doc, memo, [(a, round(dr, 2), round(cr, 2)) for a, dr, cr in lines],
                  preparer, approver, kind, dict(ref))
        self.entries.append(e)
        return e

    def person(self, pid, name, title, dept, site="Head office", manager="", role="staff", limit="0.00",
               gross=4000.0, **kw) -> Person:
        empno = kw.pop("empno", None) or self.rnd.digits(6)
        home = kw.pop("home", None) or f"{int(self.rnd.r() * 9000) + 100} {self.rnd.pick(STREETS)}; {self.co.city}"
        p = Person(pid, empno, name, title, dept, site, manager, role, limit, home=home,
                   payroll_acct=kw.pop("payroll_acct", None) or self.acct(), gross=gross, **kw)
        self.people[pid] = p
        return p

    def party(self, sid, name, category, *, city=None, owners=None, officers=None, **kw) -> Party:
        city = city or self.rnd.pick(CITIES)
        address = kw.pop("address", None) or f"{int(self.rnd.r() * 9000) + 100} {self.rnd.pick(STREETS)}; {city}"
        owner = owners if owners is not None else [(self.rnd.pick(OUTSIDE_NAMES), "100 percent", "2014-06-02")]
        p = Party(sid, name, category, city, kw.pop("reg", None) or self.regno(), address,
                  kw.pop("account", None) or self.acct(), owners=owner,
                  officers=officers if officers is not None else [(owner[0][0], "director", "2014-06-02")], **kw)
        self.parties[sid] = p
        return p

    def month_day(self, m: int, day: int) -> date:
        y, mm = self.start.year + (self.start.month - 1 + m) // 12, (self.start.month - 1 + m) % 12 + 1
        return date(y, mm, min(day, 28))

    def end(self) -> date:
        return self.month_day(self.months, 1) - timedelta(days=1)

    # ---------------------------------------------------------------- background activity

    def ap_invoice(self, sup: Party, day: date, amount: float, *, account="inv", requester="", acceptor="",
                   logger="", approver="", preparer="", pay_after: int | None = None, payer="", pay_approver="",
                   inv_no=None, items=None, **ref) -> Entry:
        inv_no = inv_no or f"INV-{self.rnd.digits(6)}"
        po = ref.pop("po", None) or f"PO-{60000 + self._n}"
        items = items or [(f"{sup.sid[-3:]}-01", "Supplies and parts" if sup.category == "goods" else "Professional services",
                           1, amount)]
        e = self.entry(day, "Accounts Payable", inv_no, f"{sup.name} inv {inv_no}",
                       [(ACC.get(account, account), amount, 0), (ACC["ap"], 0, amount)], preparer=preparer,
                       approver=approver, kind="ap_invoice", supplier=sup.sid, inv=inv_no, po=po, items=items,
                       requester=requester, acceptor=acceptor, logger=logger, **ref)
        if pay_after is not None:
            e.ref["payment"] = self.ap_payment(sup, day + timedelta(days=pay_after), e, payer=payer,
                                               approver=pay_approver)
        return e

    def ap_payment(self, sup: Party, day: date, inv: Entry, *, payer="", approver="", account=None, keyed_by="",
                   memo_inv=None, **ref) -> Entry:
        payref = f"PAYREF-{300 + day.timetuple().tm_yday:04d}-{self._n % 100000:05d}"
        e = self.entry(day, "Cash Disbursements", payref, f"AP pymt - {sup.name} inv {memo_inv or inv.ref['inv']}",
                       [(ACC["ap"], inv.amount, 0), (ACC["cash"], 0, inv.amount)], preparer=payer, approver=approver,
                       kind="ap_payment", supplier=sup.sid, invoice=inv, payref=payref,
                       account=account or sup.account, keyed_by=keyed_by, **ref)
        return e

    def sale(self, cust: Party, day: date, amount: float, *, rep: str, ship_after=2, receipt_after: int | None = 30,
             releaser="", override_by="", ship_on: date | None = None, **ref) -> Entry:
        inv_no = ref.pop("inv_no", None) or f"INV-{30000 + self._n}"
        rep_no = self.people[rep].empno
        e = self.entry(day, "Sales", inv_no, f"{cust.name} inv {inv_no} SR {rep_no}",
                       [(ACC["ar"], amount, 0), (ACC["rev"], 0, amount)], kind="sale", customer=cust.sid, inv=inv_no,
                       so=f"SO-{600000 + self._n}", rep=rep, override_by=override_by, **ref)
        ship = ship_on or day + timedelta(days=ship_after)
        dn = f"DN-{11000 + self._n}"
        cost = round(amount * 0.55, 2)
        e.ref["cogs"] = self.entry(ship, "Inventory", dn, f"Cost of goods sold relief on shipment {dn} for {inv_no}",
                                   [(ACC["cogs"], cost, 0), (ACC["inv"], 0, cost)], kind="cogs", sale=e, dn=dn,
                                   customer=cust.sid, releaser=releaser)
        e.ref["dn"], e.ref["ship"] = dn, ship
        if receipt_after is not None:
            rc = f"RCPT-{22000 + self._n}"
            e.ref["receipt"] = self.entry(day + timedelta(days=receipt_after), "Cash Receipts", rc,
                                          f"Deposit - {cust.name}", [(ACC["cash"], amount, 0), (ACC["ar"], 0, amount)],
                                          kind="receipt", sale=e, rcpt=rc, customer=cust.sid,
                                          payer_account=ref.get("payer_account") or cust.account)
        return e

    def credit(self, sale: Entry, day: date, *, preparer="", approver="", reason="goods returned", amount=None) -> Entry:
        cust = self.parties[sale.ref["customer"]]
        cn = f"CN-{39000 + self._n}"
        amount = amount or sale.amount
        e = self.entry(day, "Sales", cn, f"{cust.name} credit note {cn}", [(ACC["rev"], amount, 0), (ACC["ar"], 0, amount)],
                       preparer=preparer, approver=approver, kind="credit", sale=sale, cn=cn, customer=cust.sid,
                       reason=reason)
        sale.ref.setdefault("credits", []).append(e)
        return e

    def payslip(self, pid: str, m: int, *, net=None, pay_type="regular", account=None) -> Entry:
        p = self.people[pid]
        gross = round((net / 0.72) if net else p.gross * (0.98 + 0.04 * self.rnd.r()), 2)
        wh = round(gross * 0.22, 2)
        tax = round(gross * 0.08, 2)
        netv = round(gross - wh, 2)
        day = self.month_day(m, 25)
        period = f"{day.year}-{day.month:02d}"
        e = self.entry(day, "Payroll", f"PAYSLIP-{period}-{p.empno}", f"Payroll {period} employee {p.empno}",
                       [(ACC["wages"], gross, 0), (ACC["wh"], 0, wh), (ACC["payroll_bank"], 0, netv)], kind="payslip", person=pid, period=period, gross=gross,
                       net=netv, pay_type=pay_type, account=account or p.payroll_acct)
        return e

    def claim(self, pid: str, day: date, lines: list[tuple[str, str, float, float]], *, approver: str,
              account=None, **ref) -> Entry:
        """lines: (category, merchant, claimed, receipt total)."""
        p = self.people[pid]
        no = f"EC-{5000 + self._n}"
        total = round(sum(c for _, _, c, _ in lines), 2)
        acc = {"Travel": "travel", "Meals": "meals", "Office": "office"}
        e = self.entry(day, "Expense Claims", no, f"Expense claim {no} employee {p.empno}",
                       [(ACC[acc.get(cat, "office")], c, 0) for cat, _, c, _ in lines] + [(ACC["cash"], 0, total)],
                       preparer=pid, approver=approver, kind="claim", person=pid, claim=no, claim_lines=lines,
                       account=account or p.expense_acct or p.payroll_acct, **ref)
        return e

    def wire(self, payee: Party, day: date, amount: float, *, account="repairs", purpose="settlement of account",
             preparer="", approver="", source="General", recorded_by="", **ref) -> Entry:
        wref = ref.pop("wref", None) or f"WIRE-{3500 + self._n}"
        e = self.entry(day, source, wref, f"Wire payment - {payee.name} {purpose}",
                       [(ACC.get(account, account), amount, 0), (ACC["cash"], 0, amount)], preparer=preparer,
                       approver=approver, kind="wire", payee=payee.sid, wref=wref, purpose=purpose,
                       recorded_by=recorded_by, **ref)
        return e

    def jv(self, day: date, memo: str, lines, *, preparer="", approver="", jtype="accrual", purpose=None, reason="",
           recorded_by="", reverses=None, source="General", doc="Not applicable - internal journal", **ref) -> Entry:
        return self.entry(day, source, doc, memo, lines, preparer=preparer, approver=approver, kind="jv", jtype=jtype,
                          purpose=purpose or memo, reason=reason, recorded_by=recorded_by, reverses=reverses, **ref)

    def background(self, *, suppliers: list[Party], customers: list[Party], reps: list[str], payroll: list[str],
                   claimants: list[tuple[str, str]], ap_clerks: list[str], ap_approver: str, buyers: list[str],
                   stores: list[str], gl: str, gl_approver: str, invoices_per_month=1, sales_per_month=1,
                   accruals=True, credit_rate=0.06):
        """Ordinary activity: each supplier invoices monthly and is paid on terms; each customer buys monthly,
        goods ship two days later and are paid within terms; payroll monthly; claims; accruals and reversals."""
        rnd = self.rnd
        for m in range(self.months):
            for sup in suppliers:
                for k in range(invoices_per_month):
                    day = self.month_day(m, 3 + int(rnd.r() * 20))
                    amt = rnd.between(600, 9000) if sup.category == "services" else rnd.between(1500, 24000)
                    goods = sup.category == "goods"
                    req = rnd.pick(buyers)
                    self.ap_invoice(sup, day, amt, account="inv" if goods else sup.expense_account,
                                    requester=req, acceptor=rnd.pick(stores) if goods else req,
                                    logger=rnd.pick(stores) if goods else "", preparer=rnd.pick(ap_clerks),
                                    approver=ap_approver if amt > 5000 else "", pay_after=sup.terms - int(rnd.r() * 3),
                                    payer=rnd.pick(ap_clerks), pay_approver=ap_approver)
            for cust, rep in zip(customers, [reps[i % len(reps)] for i in range(len(customers))]):
                for k in range(sales_per_month):
                    day = self.month_day(m, 2 + int(rnd.r() * 22))
                    s = self.sale(cust, day, rnd.between(2500, 30000), rep=rep, releaser=rnd.pick(stores),
                                  receipt_after=cust.terms - int(rnd.r() * 4))
                    if rnd.r() < credit_rate:
                        self.credit(s, day + timedelta(days=6 + int(rnd.r() * 10)), preparer=gl, approver=gl_approver)
            for pid in payroll:
                p = self.people[pid]
                if p.on_payroll and (not p.leave or self.month_day(m, 25).isoformat() <= p.leave):
                    self.payslip(pid, m)
            for pid, approver in claimants:
                if rnd.r() < 0.6:
                    n = 1 + int(rnd.r() * 2)
                    lines = []
                    for _ in range(n):
                        cat = rnd.pick(["Travel", "Meals", "Office"])
                        v = rnd.between(18, 420)
                        lines.append((cat, rnd.pick(MERCHANTS), v, v))
                    self.claim(pid, self.month_day(m, 5 + int(rnd.r() * 20)), lines, approver=approver)
            if accruals:
                cat, acc = rnd.pick([("utilities", "utilities"), ("professional fees", "prof"), ("repairs and maintenance", "repairs")])
                amt = rnd.between(2000, 9000)
                period = f"{self.month_day(m, 1).year}-{self.month_day(m, 1).month:02d}"
                last = self.month_day(m + 1, 1) - timedelta(days=1)
                a = self.jv(last, f"Accrual - {cat} {period}", [(ACC[acc], amt, 0), (ACC["accrued"], 0, amt)],
                            preparer=gl, approver=gl_approver)
                self.jv(last + timedelta(days=1), f"Reversal of {period} accrual - {cat}",
                        [(ACC["accrued"], amt, 0), (ACC[acc], 0, amt)], preparer=gl, approver=gl_approver,
                        jtype="accrual_reversal", reverses=a)
            self.entry(self.month_day(m, 2), "Bank", f"BANK-{self.month_day(m, 2).year}-{self.month_day(m, 2).month:02d}",
                       "Bank service charge", [(ACC["bankfees"], rnd.between(10, 90), 0), (ACC["cash"], 0, 0)],
                       kind="bank")
        for e in self.entries:  # fix the bank charge credit side
            if e.kind == "bank":
                e.lines[1] = (ACC["cash"], 0, e.lines[0][1])

    # ---------------------------------------------------------------- finalise

    def finalise(self) -> None:
        """Renumber entries in date order (deterministic: ties by creation order)."""
        y = self.start.year
        for i, e in enumerate(sorted(self.entries, key=lambda x: (x.day, x.key)), start=1):
            e.number = f"{self.fmt.entry_prefix}-{y}-{i:07d}"
        self.entries.sort(key=lambda x: x.number)
        self.by_number = {e.number: e for e in self.entries}

    # ---------------------------------------------------------------- writing the case

    def _num(self, x: float) -> str:
        if not x:
            return ""
        text = f"{x:.2f}"
        return text.replace(".", ",") if self.fmt.decimal == "," else text

    def _ldate(self, day: date) -> str:
        return {"mdy": day.strftime("%m/%d/%Y"), "iso": day.isoformat(), "dmy": day.strftime("%d.%m.%Y")}[self.fmt.ledger_dates]

    def ledger_rows(self) -> list[list[str]]:
        rows, line_id = [], 0
        for e in self.entries:
            for n, (acct, dr, cr) in enumerate(e.lines, start=1):
                line_id += 1
                prep = self.people[e.preparer].name if e.preparer in self.people else ("SYSTEM" if not e.preparer else "")
                appr = self.people[e.approver].name if e.approver in self.people else ""
                rows.append([e.number, str(n), f"JEL-{line_id:08d}", f"JEL-{line_id:08d}", self._ldate(e.day), e.source,
                             e.doc, e.memo, ("Source account " if self.fmt.account_prefix else "") + acct, self._num(dr),
                             self._num(cr), prep, appr, "posted", self.co.name, self.co.code,
                             e.preparer if e.preparer in self.people else "",
                             e.approver if e.approver in self.people else ""])
        return rows

    def ledger_text(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";" if self.fmt.decimal == "," else ",", lineterminator="\n")
        w.writerow([RENAMED_HEADERS[h] for h in PRACTICE_HEADERS] if self.fmt.headers == "renamed" else PRACTICE_HEADERS)
        w.writerows(self.ledger_rows())
        return buf.getvalue()

    def _register(self, title: str, header, rows) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerows([["Record", title], ["Source", self.co.name], ["Number", title], []])
        w.writerow(list(header))
        w.writerows(rows)
        return buf.getvalue()

    def records(self) -> dict[str, str]:
        staff = sorted(self.people.values(), key=lambda p: p.pid)
        out = {
            self.fmt.staff_register: self._register("Staff directory", self.fmt.staff_header,
                                                    [[p.pid, p.empno, p.name, p.title, p.dept, p.site, p.manager]
                                                     for p in staff if p.on_payroll or p.hire]),
            self.fmt.supplier_register: self._register("Supplier list", self.fmt.supplier_header,
                                                       [[s.sid, s.name, s.category, s.city] for s in self._parties("supplier")
                                                        if s.listed]),
            "company/customer-list.csv": self._register("Customer list", ("Customer ID", "Name", "City"),
                                                        [[c.sid, c.name, c.city] for c in self._parties("customer")]),
            "authority_matrix/all.csv": self._register("Authority matrix", ("Role", "Title", "Approval limit", "Scope"),
                                                       self.authority),
            "disclosures/all.csv": self._register("Register of disclosed outside interests",
                                                  ("Filed on", "Employee", "Supplier", "Supplier ID", "Nature"),
                                                  self.disclosures or [["None recorded", "-", "-", "-", "-"]]),
            "delegations/all.csv": self._register("Register of delegated approval authority",
                                                  ("From", "To", "Valid from", "Valid to", "Scope"),
                                                  self.delegations or [["None recorded", "-", "-", "-", "-"]]),
            "chart_of_accounts/all.csv": self._register("Chart of accounts", ("Account", "Name"),
                                                        chart_rows(self.extra_accounts)),
        }
        out.update(self.extra_records)
        return out

    def _parties(self, kind: str) -> list[Party]:
        prefix = {"supplier": "sup-", "customer": "cus-"}[kind]
        return sorted((p for p in self.parties.values() if p.sid.startswith(prefix)), key=lambda p: p.sid)

    def write(self, case_root: Path) -> None:
        """Write <case_root>/raw/ledger.csv.gz and <case_root>/records/ (case_root = <data dir>/practice)."""
        (case_root / "raw").mkdir(parents=True, exist_ok=True)
        with gzip.open(case_root / "raw" / "ledger.csv.gz", "wt", encoding="utf-8", newline="") as fh:
            fh.write(self.ledger_text())
        for rel, text in sorted(self.records().items()):
            path = case_root / "records" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def lines(self) -> int:
        return sum(len(e.lines) for e in self.entries)

    # ---------------------------------------------------------------- documents

    def documents(self, number: str) -> list[tuple[str, str, str, str]]:
        """(document id, filename, content type, text) the document system returns for an entry, sorted."""
        e = self.by_number[number]
        docs: dict[str, tuple[str, str, str]] = {}
        from tests.training import kinds

        for key, filename, text in kinds.for_entry(self, e):
            docs[key] = (filename, "text/csv" if filename.endswith(".csv") else "text/html", text)
        out = []
        for key, (filename, ctype, text) in sorted(docs.items()):
            doc_id = "doc-" + hashlib.sha1(f"{self.case_id}/{key}".encode(), usedforsecurity=False).hexdigest()[:20]
            out.append((doc_id, filename, ctype, text))
        return out

    def truth_json(self) -> dict:
        return {"culprits": [{"pid": t.pid, "name": self.people[t.pid].name, "scheme": t.scheme,
                              "entries": [e.number for e in t.entries], "deciding": [e.number for e in t.deciding],
                              "fields": [list(f) for f in t.fields], "expect": t.expect, "cash": t.cash, "note": t.note}
                             for t in self.truth],
                "innocents": [{"pid": i.pid, "name": self.people[i.pid].name, "why": i.why,
                               "entries": [e.number for e in i.entries]} for i in self.innocents],
                "lines": self.lines(), "entries": len(self.entries), "format": self.fmt.note(), "budget": self.budget,
                "notes": self.notes}


STREETS = ["Mill Lane", "Quarry Road", "Harbor Street", "Station Avenue", "Orchard Way", "Cooper Lane", "Granary Road",
           "Weaver Street", "Bridge Road", "Meadow Avenue", "Foundry Lane", "Kiln Street"]
CITIES = ["Ostrava Vale", "Penhallow", "Calder Reach", "Tamsford", "Brindlemoor", "Quillon Bay"]
OUTSIDE_NAMES = ["Corin T. Vasquell", "Mira J. Holtane", "Bram K. Ellisworth", "Tove R. Lindgarde", "Osric P. Nell",
                 "Hana W. Petrovane", "Lars E. Quimby", "Ines D. Faraway", "Pavel N. Ostrand", "Rhea S. Calloway"]
MERCHANTS = ["Tamsford Rail", "Quillon Taxi Co", "Brindle Bistro", "Calder Office Mart", "Penhallow Hotel",
             "Northgate Parking"]


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
