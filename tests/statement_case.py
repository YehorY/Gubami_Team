"""Synthetic companies for the statement-scheme finders (books made to look better).

Every name, number and account here is invented. A scenario is a list of SQL statements applied to a
scratch copy of the mini case (see minicase.session): the mini case's ledger and parties are wiped
and replaced by the scenario's own.
"""

from __future__ import annotations

from datetime import date, timedelta

import minicase
from minicase import _lcg, _q

# Account names (code + name). The opening-entry method must not depend on these words.
ACC = {
    "cash": "C100 Operating bank",
    "ar": "C200 Trade debtors",
    "stock": "C300 Stock on hand",
    "equip": "C400 Plant and machinery",
    "ap": "L100 Trade creditors",
    "equity": "Q100 Retained earnings",
    "rev": "R100 Product sales",
    "cogs": "X100 Cost of sales",
    "upkeep": "X200 Upkeep and cleaning",
    "loss": "X300 Stock shrinkage",
    "baddebt": "X400 Debts written off",
    "interest": "X500 Interest charges",
    "loan": "L200 Bank facility",
    "accr": "L300 Accrued costs",
}
CHART_TYPES = {"cash": "Asset", "ar": "Asset", "stock": "Asset", "equip": "Asset", "ap": "Liability",
               "equity": "Equity", "rev": "Revenue", "cogs": "Expense", "upkeep": "Expense", "loss": "Expense",
               "baddebt": "Expense", "interest": "Expense", "loan": "Liability",
               "accr": "Liability"}

STAFF = [
    ("p-201", "9101", "Ira B. Quell", "Account executive", "Sales"),
    ("p-202", "9102", "Jon C. Quell", "Account executive", "Sales"),
    ("p-203", "9103", "Kai D. Quell", "Account executive", "Sales"),
    ("p-204", "9104", "Lea E. Quell", "Account executive", "Sales"),
    ("p-205", "9105", "Mo F. Quell", "Account executive", "Sales"),
    ("p-210", "9110", "Ned G. Ledger", "Accountant", "Finance"),
    ("p-211", "9111", "Ola H. Ledger", "Accountant", "Finance"),
    ("p-212", "9112", "Pia I. Count", "Stores clerk", "Operations"),
    ("p-213", "9113", "Rex J. Count", "Stores clerk", "Operations"),
    ("p-220", "9120", "Sam K. Chief", "Finance director", "Finance"),
]
CUSTOMERS = [
    ("cust-01", "Tamber Rigs Co"), ("cust-02", "Ulvane Drilling Ltd"), ("cust-03", "Varrow Mining Inc"),
    ("cust-04", "Wexmoor Quarry LLC"), ("cust-05", "Yelland Ores Co"), ("cust-06", "Zorrel Metals Ltd"),
]
SUPPLIERS = [
    ("sup-01", "Brightmop Cleaning Co", "services"), ("sup-02", "Corvane Machine Works", "goods"),
    ("sup-03", "Dellow Parts Ltd", "goods"), ("sup-04", "Elsby Facilities LLC", "services"),
    ("sup-05", "Farrow Holdings Inc", "services"),
]


class Book:
    """A ledger written with real dates; `d0` is the first day of the fiscal year."""

    def __init__(self, d0: date, days: int = 395):
        self.d0, self.days = d0, days
        self.led = minicase.Ledger()
        self.led.line_no = 50000
        self.n = 0
        self.rnd = _lcg(5)

    def r(self) -> float:
        return next(self.rnd)

    def day(self, d: date) -> int:
        return (d - minicase.D0).days

    def no(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}-{self.n:05d}"

    def multi(self, d: date, source: str, doc: str, memo: str, lines, preparer="", approver="", number=None):
        number = number or self.no("JE")
        self.led.multi(number, self.day(d), source, doc, memo,
                       [(ACC.get(a, a), f"{dr:.2f}", f"{cr:.2f}") for a, dr, cr in lines],
                       preparer=preparer, approver=approver)
        return number

    def opening(self):
        return self.multi(self.d0, "General", "OB", "Balances brought forward", [
            ("cash", 500000, 0), ("ar", 200000, 0), ("stock", 300000, 0), ("equip", 400000, 0),
            ("ap", 0, 150000), ("loan", 0, 250000), ("equity", 0, 1000000)], preparer="p-210", number="JE-OPEN")

    def sale(self, d: date, customer: str, rep: str, amount: float, number=None):
        inv = self.no("INV")
        return self.multi(d, "Sales", inv, f"{customer} inv {inv} SR {rep}",
                          [("ar", amount, 0), ("rev", 0, amount)], number=number)

    def credit(self, d: date, customer: str, amount: float, ref: str = "", preparer="p-210"):
        cn = self.no("CN")
        memo = f"{customer} credit note {cn}" + (f" for {ref}" if ref else "")
        return self.multi(d, "Sales", cn, memo, [("rev", amount, 0), ("ar", 0, amount)], preparer=preparer,
                          approver="p-220")

    def invoice(self, d: date, supplier: str, amount: float, account: str = "upkeep"):
        inv = self.no("SI")
        return self.multi(d, "Purchases", inv, f"{supplier} inv {inv}", [(account, amount, 0), ("ap", 0, amount)],
                          preparer="p-211")

    def background_sales(self, customers, reps, per_week=2, returns=0.0, lo=2000.0, hi=20000.0, until=None):
        """Weekly sales for each (customer, rep); a share `returns` credited 5-25 days later at random."""
        until = until or self.d0 + timedelta(days=self.days)
        out = []
        for c, rep in zip(customers, reps):
            d = self.d0 + timedelta(days=1)
            while d < until:
                for _ in range(per_week):
                    when = d + timedelta(days=int(self.r() * 7))
                    if when >= until:
                        continue
                    amount = round(lo + self.r() * (hi - lo), 2)
                    s = self.sale(when, c, rep, amount)
                    out.append(s)
                    if returns and self.r() < returns:
                        self.credit(when + timedelta(days=5 + int(self.r() * 21)), c, amount)
                d += timedelta(days=7)
        return out

    def background_costs(self, until=None):
        """Monthly upkeep from two cleaners, stock purchases, equipment from a machine supplier."""
        until = until or self.d0 + timedelta(days=self.days)
        d = self.d0 + timedelta(days=3)
        while d < until:
            for sup in ("Brightmop Cleaning Co", "Elsby Facilities LLC"):
                self.invoice(d + timedelta(days=int(self.r() * 10)), sup, round(800 + self.r() * 700, 2), "upkeep")
            self.invoice(d + timedelta(days=int(self.r() * 20)), "Dellow Parts Ltd", round(5000 + self.r() * 5000, 2),
                         "stock")
            d += timedelta(days=30)
        for k in range(4):
            self.invoice(self.d0 + timedelta(days=40 + 90 * k), "Corvane Machine Works",
                         round(20000 + self.r() * 20000, 2), "equip")

    def sql(self) -> list[str]:
        led = self.led
        return minicase.insert_entries(lambda target: target.rows.extend(led.rows))


def setup_sql(chart: str = "types", customers=CUSTOMERS, suppliers=SUPPLIERS, staff=STAFF) -> list[str]:
    """Wipe the mini case's ledger and parties; load this module's parties and chart.

    chart: "types" (chart with a type column), "plain" (chart without types) or "none" (no chart table).
    """
    sql = ["TRUNCATE TABLE ledger_lines", "TRUNCATE TABLE entries", "TRUNCATE TABLE suppliers",
           "TRUNCATE TABLE staff", "TRUNCATE TABLE disclosures", "TRUNCATE TABLE delegations",
           "DROP TABLE IF EXISTS customers", "DROP TABLE IF EXISTS chart_of_accounts"]
    sql.append("INSERT INTO staff (person_id, employee_no, name, title, department) VALUES "
               + ", ".join("(" + ", ".join(_q(v) for v in row) + ")" for row in staff))
    if suppliers:
        sql.append("INSERT INTO suppliers (supplier_id, name, category) VALUES "
                   + ", ".join("(" + ", ".join(_q(v) for v in row) + ")" for row in suppliers))
    if customers is not None:
        sql.append("CREATE TABLE customers (customer_id String, name String, city String) "
                   "ENGINE = MergeTree ORDER BY tuple()")
        if customers:
            sql.append("INSERT INTO customers VALUES "
                       + ", ".join(f"({_q(i)}, {_q(n)}, 'Town')" for i, n in customers))
    if chart != "none":
        cols = "account String, name String" + (", type String" if chart == "types" else "")
        sql.append(f"CREATE TABLE chart_of_accounts ({cols}) ENGINE = MergeTree ORDER BY tuple()")
        rows = []
        for key, full in ACC.items():
            code, _, name = full.partition(" ")
            rows.append(f"({_q(code)}, {_q(name)}" + (f", {_q(CHART_TYPES[key])})" if chart == "types" else ")"))
        sql.append("INSERT INTO chart_of_accounts VALUES " + ", ".join(rows))
    return sql
