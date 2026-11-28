"""Shared helpers for finders about employees: employee numbers in memos, payroll and expense sources.

An entry belongs to an employee when a memo token equals exactly one staff `employee_no`. Source
roles are inferred from the data:
- an employee source is one where at least EMP_MIN_SHARE of the entries name an employee and fewer
  than PARTY_MAX_SHARE name a supplier or a customer (sales entries name a sales rep's number too);
- the payroll source is the employee source with the most distinct employees among those with at
  most PAYROLL_MAX_PER_MONTH entries per employee and month (one payslip a month);
- the other employee sources are expense-claim sources.
The practice names ("Payroll", "Expense Claims") are only a fallback when nothing can be inferred.
"""

from dataclasses import dataclass

from chdb import session as chs

from auditclue.people import table_columns

FALLBACK_PAYROLL = ("Payroll",)
FALLBACK_EXPENSE = ("Expense Claims",)
EMP_MIN_SHARE = 0.5
PARTY_MAX_SHARE = 0.2
PAYROLL_MAX_PER_MONTH = 1.2
THIN_BELOW = 0.05

EMPLOYEE_REQUIRES = [
    "entries.entry_number", "entries.posting_date", "entries.source", "entries.memo", "entries.amount",
    "staff.person_id", "staff.employee_no", "staff.title",
]
TOKEN_SPLIT = "splitByRegexp('[^A-Za-z0-9]+', memo)"


def employee_cte(db: chs.Session) -> str:
    """CTE text ending in `emp_entries`: entry_number, source, posting_date, amount (Decimal),
    preparer_id, approver_id ('' when missing), memo, employee_no, person_id, name, title."""
    present = table_columns(db).get("entries", set())
    preparer = "e.preparer_id" if "preparer_id" in present else "''"
    approver = "e.approver_id" if "approver_id" in present else "''"
    return f"""
emp_staff AS (
    SELECT trimBoth(employee_no) AS employee_no, any(person_id) AS person_id, any(name) AS name,
           any(title) AS title
    FROM staff WHERE trimBoth(employee_no) != '' GROUP BY employee_no HAVING count() = 1
),
emp_tokens AS (
    SELECT entry_number, tok, pos FROM entries
    ARRAY JOIN {TOKEN_SPLIT} AS tok, arrayEnumerate({TOKEN_SPLIT}) AS pos
    WHERE tok != ''
),
emp_match AS (
    SELECT t.entry_number AS entry_number, argMin(s.employee_no, t.pos) AS employee_no,
           argMin(s.person_id, t.pos) AS person_id, argMin(s.name, t.pos) AS name,
           argMin(s.title, t.pos) AS title
    FROM emp_tokens AS t INNER JOIN emp_staff AS s ON s.employee_no = t.tok
    GROUP BY t.entry_number
),
emp_entries AS (
    SELECT e.entry_number AS entry_number, toString(e.source) AS source, e.posting_date AS posting_date,
           e.amount AS amount, {preparer} AS preparer_id, {approver} AS approver_id, e.memo AS memo,
           m.employee_no AS employee_no, m.person_id AS person_id, m.name AS name, m.title AS title
    FROM entries AS e INNER JOIN emp_match AS m ON m.entry_number = e.entry_number
)"""


@dataclass
class EmployeeRoles:
    payroll_sources: list[str]
    expense_sources: list[str]
    method: str  # "inferred", "fallback" or "none"
    employee_share: dict[str, float] | None = None  # per source: share of entries naming an employee

    def thin(self, sources: list[str]) -> str | None:
        """A reason when the given sources rarely name an employee (fallback names on unparsable memos)."""
        shares = self.employee_share or {}
        share = min((shares.get(s, 0.0) for s in sources), default=0.0)
        if share < THIN_BELOW:
            return f"only {share:.0%} of entries in {sources} name a staff employee number"
        return None


def employee_roles(db: chs.Session) -> EmployeeRoles:
    """Infer the payroll and expense-claim sources (see module docstring); cached per run."""
    from auditclue.leads import (COUNTERPARTY_REQUIRES, _RUN, counterparty_cte, missing_requirements,
                                 party_cte, query_rows)
    if _RUN is not None and _RUN.get("db") is db and "employee_roles" in _RUN:
        return _RUN["employee_roles"]
    columns = table_columns(db)
    ctes = [employee_cte(db)]
    joins, selects = [], []
    if not missing_requirements(COUNTERPARTY_REQUIRES, columns):
        ctes.append(counterparty_cte(db))
        joins.append("LEFT JOIN cp_entries AS cp ON cp.entry_number = e.entry_number")
        selects.append("uniqExactIf(e.entry_number, cp.entry_number != '') AS supplier_n")
    if {"customer_id", "name"} <= columns.get("customers", set()):
        ctes.append(party_cte("cu", "customers", "customer_id", columns.get("entries", set())))
        joins.append("LEFT JOIN cu_entries AS cu ON cu.entry_number = e.entry_number")
        selects.append("uniqExactIf(e.entry_number, cu.entry_number != '') AS customer_n")
    rows = query_rows(db, f"""
WITH {", ".join(ctes)}
SELECT toString(e.source) AS source, uniqExact(e.entry_number) AS n,
       uniqExactIf(e.entry_number, m.entry_number != '') AS emp_n,
       uniqExactIf(m.employee_no, m.entry_number != '') AS emps,
       uniqExactIf((m.employee_no, toStartOfMonth(m.posting_date)), m.entry_number != '') AS emp_months
       {"".join(", " + s for s in selects)}
FROM entries AS e
LEFT JOIN emp_entries AS m ON m.entry_number = e.entry_number
{chr(10).join(joins)}
GROUP BY source""")
    emp_sources = [
        r for r in rows
        if int(r["emp_n"]) >= EMP_MIN_SHARE * int(r["n"])
        and int(r.get("supplier_n", 0)) < PARTY_MAX_SHARE * int(r["n"])
        and int(r.get("customer_n", 0)) < PARTY_MAX_SHARE * int(r["n"])
    ]
    monthly = [r for r in emp_sources if int(r["emp_months"])
               and int(r["emp_n"]) / int(r["emp_months"]) <= PAYROLL_MAX_PER_MONTH]
    payroll = [max(monthly, key=lambda r: int(r["emps"]))["source"]] if monthly else []
    expense = sorted(r["source"] for r in emp_sources if r["source"] not in payroll)
    shares = {r["source"]: int(r["emp_n"]) / max(1, int(r["n"])) for r in rows}
    if payroll or expense:
        roles = EmployeeRoles(payroll, expense, "inferred", shares)
    else:
        present = {r["source"] for r in rows}
        payroll = [s for s in FALLBACK_PAYROLL if s in present]
        expense = [s for s in FALLBACK_EXPENSE if s in present]
        roles = EmployeeRoles(payroll, expense, "fallback" if payroll or expense else "none", shares)
    if _RUN is not None and _RUN.get("db") is db:
        _RUN["employee_roles"] = roles
    return roles
