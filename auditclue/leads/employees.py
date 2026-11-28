"""Shared helpers for finders about employees: employee numbers in memos, payroll and expense sources.

An entry belongs to an employee when a memo token equals a staff `employee_no`, except tokens that
are a date component in that memo (2025 in "2025-01", "06/2025") and tokens that occur in most
entries of the source while the source names many employees (a year printed on every payslip).
The first remaining token wins. A number shared by two staff records still counts as "in staff".

Source roles are inferred from the data:
- an employee source is one where at least EMP_MIN_SHARE of the entries name an employee and fewer
  than PARTY_MAX_SHARE name a supplier or a customer (sales entries name a sales rep's number too);
- the payroll source is the employee source whose per-employee amounts are regular and nearly the
  same period over period, whatever the cadence (median coefficient of variation of an employee's
  amounts <= PAY_MAX_CV and of the gaps between them <= GAP_MAX_CV), with the most employees;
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
PAY_MAX_CV = 0.25
GAP_MAX_CV = 0.5
THIN_BELOW = 0.05
COMMON_TOKEN_SHARE = 0.5
COMMON_TOKEN_MIN_EMPLOYEES = 10

EMPLOYEE_REQUIRES = [
    "entries.entry_number", "entries.posting_date", "entries.source", "entries.memo", "entries.amount",
    "staff.person_id", "staff.employee_no",
]
TOKEN_SPLIT = "splitByRegexp('[^A-Za-z0-9]+', memo)"  # nosec B105 # SQL for memo tokens, not a password


def _employee_cte_text(db: chs.Session) -> str:
    columns = table_columns(db)
    present = columns.get("entries", set())
    preparer = "e.preparer_id" if "preparer_id" in present else "''"
    approver = "e.approver_id" if "approver_id" in present else "''"
    staff_cols = columns.get("staff", set())
    title = "trimBoth(title)" if "title" in staff_cols else "''"
    name = "name" if "name" in staff_cols else "''"
    return rf"""
emp_staff AS (
    SELECT trimBoth(employee_no) AS employee_no, if(count() = 1, any(person_id), '') AS person_id,
           if(count() = 1, any({name}), '') AS name, if(count() = 1, any({title}), '') AS title
    FROM staff WHERE trimBoth(employee_no) != '' GROUP BY employee_no
),
emp_tokens AS (
    SELECT entry_number, toString(source) AS source, memo, tok, pos FROM entries
    ARRAY JOIN {TOKEN_SPLIT} AS tok, arrayEnumerate({TOKEN_SPLIT}) AS pos
    WHERE tok != '' AND tok IN (SELECT employee_no FROM emp_staff)
),
emp_source_size AS (
    SELECT toString(source) AS source, count() AS n FROM entries GROUP BY source
),
emp_common AS (
    SELECT t.source AS source, t.tok AS tok
    FROM emp_tokens AS t INNER JOIN emp_source_size AS z ON z.source = t.source
    GROUP BY t.source, t.tok
    HAVING uniqExact(t.entry_number) > {COMMON_TOKEN_SHARE} * any(z.n)
),
emp_match AS (
    SELECT t.entry_number AS entry_number, argMin(s.employee_no, t.pos) AS employee_no,
           argMin(s.person_id, t.pos) AS person_id, argMin(s.name, t.pos) AS name,
           argMin(s.title, t.pos) AS title
    FROM emp_tokens AS t INNER JOIN emp_staff AS s ON s.employee_no = t.tok
    WHERE NOT match(t.memo, concat('(?:^|[^0-9])(?:', t.tok, '[-/.][0-9]{{1,2}}|[0-9]{{1,2}}[-/.]', t.tok,
                                   ')(?:[^0-9]|$)'))
      AND (t.source, t.tok) NOT IN (SELECT source, tok FROM emp_common
                                    WHERE source IN (SELECT source FROM emp_tokens GROUP BY source
                                                     HAVING uniqExact(tok) >= {COMMON_TOKEN_MIN_EMPLOYEES}))
    GROUP BY t.entry_number
),
emp_entries AS (
    SELECT e.entry_number AS entry_number, toString(e.source) AS source, e.posting_date AS posting_date,
           e.amount AS amount, {preparer} AS preparer_id, {approver} AS approver_id, e.memo AS memo,
           m.employee_no AS employee_no, m.person_id AS person_id, m.name AS name, m.title AS title
    FROM entries AS e INNER JOIN emp_match AS m ON m.entry_number = e.entry_number
)"""


def employee_cte(db: chs.Session) -> str:
    """CTE text ending in `emp_entries`: entry_number, source, posting_date, amount (Decimal),
    preparer_id, approver_id ('' when missing), memo, employee_no, person_id, name, title ('' when the
    staff title is missing). Reads the run's temporary table when one was prepared."""
    from auditclue.leads import _RUN
    if _RUN is not None and _RUN.get("db") is db and _RUN.get("emp"):
        return f"emp_entries AS (SELECT * FROM {_RUN['emp']})"
    return _employee_cte_text(db)


def prepare_employee_table(db: chs.Session, name: str) -> None:
    db.query(f"CREATE TEMPORARY TABLE {name} ENGINE = Memory AS WITH {_employee_cte_text(db)} "
             f"SELECT * FROM emp_entries")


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
    ctes = [employee_cte(db), """
emp_regular AS (
    SELECT source, medianExact(cv) AS cv, medianExact(gap_cv) AS gap_cv
    FROM (
        SELECT source, employee_no, stddevPop(toFloat64(amount)) / avg(toFloat64(amount)) AS cv,
               arrayPopFront(arrayDifference(arraySort(groupArray(toInt64(toUInt32(posting_date)))))) AS gaps,
               if(length(gaps) > 0 AND arrayAvg(gaps) > 0,
                  sqrt(arrayAvg(arrayMap(g -> pow(g - arrayAvg(gaps), 2), gaps))) / arrayAvg(gaps), 9) AS gap_cv
        FROM emp_entries GROUP BY source, employee_no HAVING count() >= 3 AND avg(toFloat64(amount)) > 0
    )
    GROUP BY source
)"""]
    joins = ["LEFT JOIN emp_regular AS rg ON rg.source = toString(e.source)"]
    selects = ["any(rg.cv) AS cv", "any(rg.gap_cv) AS gap_cv"]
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
       uniqExactIf(m.employee_no, m.entry_number != '') AS emps
       {"".join(", " + s for s in selects)}
FROM entries AS e
LEFT JOIN emp_entries AS m ON m.entry_number = e.entry_number
{chr(10).join(joins)}
GROUP BY source ORDER BY source""")
    emp_sources = [
        r for r in rows
        if int(r["emp_n"]) >= EMP_MIN_SHARE * int(r["n"])
        and int(r.get("supplier_n", 0)) < PARTY_MAX_SHARE * int(r["n"])
        and int(r.get("customer_n", 0)) < PARTY_MAX_SHARE * int(r["n"])
    ]
    regular = [r for r in emp_sources if r["cv"] is not None and r["gap_cv"] is not None
               and float(r["cv"]) <= PAY_MAX_CV and float(r["gap_cv"]) <= GAP_MAX_CV]
    payroll = [max(regular, key=lambda r: (int(r["emps"]), r["source"]))["source"]] if regular else []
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
