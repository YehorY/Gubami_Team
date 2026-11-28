"""payroll_outliers: payroll payees whose pay or record looks unlike their peers.

The payroll source and payees come from `employees` (a memo token equal to a staff employee
number); payroll entries in that source whose memo carries a number of the staff number length
(the last such number in the memo) that is not in the staff directory are payees "not in the
staff directory". Net pay per payslip is
its largest credit line (the amount paid out). Payslips whose memo says final pay, severance,
termination or leaver are "final" payslips and are left out of the pay statistics.

Signals per payee (thresholds from the data):
- pay ratio = median net pay / median of the median net pay of payees with the same title (titles
  with at least MIN_PEERS payees). An outlier when ratio - 1 >= OUTLIER_MADS * 1.4826 * MAD, where
  MAD is the median absolute deviation of everybody's ratio from 1 (company-wide dispersion);
- flat pay: the same net amount every month (>= 3 months) in a title where most payees vary;
- new-starter cohort: first payslip after the first payroll month, together with at least one
  other new payee starting the same month;
- not in the staff directory;
- pay continuing after a final payslip (weak: re-hires and withdrawn resignations do this).

A lead needs an outlier ratio, or flat pay of a new starter in a cohort, or a payee not in the
staff directory, or pay after a final payslip.
Strength = strength(extremity, excess pay, title median, signals) where
extremity = 0.6 * min(1, ratio - 1) + 0.2 * flat + 0.2 * cohort (0.8 at least when not in the
staff directory), excess pay = (median net - title median) * months (all pay when not in the staff
directory) and signals = the number of signals above, excluding pay after final. A lead whose only
signal is pay after a final payslip is capped at AFTER_FINAL_CAP.

The payee is not the suspect: candidate persons are empty, and the summary says that who created
or changed the record is shown by the entry change history. The request entry is the first
payslip (it returns the payee set-up and the account paid).
"""

from statistics import median

from auditclue.leads import LEDGER_SIDES_REQUIRES, finder, make_lead, money, query_rows, sql_list, strength
from auditclue.leads.employees import EMPLOYEE_REQUIRES, employee_cte, employee_roles
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "payroll_outliers"
MIN_PEERS = 3
OUTLIER_MADS = 5.0
AFTER_FINAL_CAP = 0.3
FINAL_PATTERN = r"(?i)\bfinal pay\b|severance|terminat|leaver"

PROVING = ["payslip", "payee_setup", "account_holder", "personnel_file", "timesheet", "bank_change_history",
           "entry_change_history"]
INNOCENT = [
    "Approved HR action explains pay after a final payslip: re-hire, resignation withdrawn, severance agreement.",
    "A senior or specialist grade paid above the title median by contract (check the personnel file grade).",
    "Salaried staff are paid the same amount every month by design.",
    "Several genuine hires started in the same month (a hiring round).",
]


def _sql(db, sources: list[str]) -> str:
    src = sql_list(sources)
    return f"""
WITH {employee_cte(db)},
staff_len AS (SELECT topK(1)(length(trimBoth(employee_no)))[1] AS len FROM staff WHERE trimBoth(employee_no) != ''),
unknown AS (
    SELECT e.entry_number AS entry_number, toString(e.source) AS source, e.posting_date AS posting_date,
           e.memo AS memo,
           arrayLast(t -> match(t, '^[0-9]+$') AND length(t) = (SELECT len FROM staff_len),
                      splitByRegexp('[^A-Za-z0-9]+', e.memo)) AS employee_no
    FROM entries AS e
    WHERE toString(e.source) IN {src} AND e.entry_number NOT IN (SELECT entry_number FROM emp_entries)
),
pay_all AS (
    SELECT entry_number, posting_date, memo, employee_no, person_id, name, title, 1 AS in_staff
    FROM emp_entries WHERE source IN {src}
    UNION ALL
    SELECT entry_number, posting_date, memo, employee_no, '' AS person_id, '' AS name, '' AS title, 0 AS in_staff
    FROM unknown WHERE employee_no != ''
),
net AS (
    SELECT entry_number, toFloat64(max(credit)) AS net FROM ledger_lines
    WHERE entry_number IN (SELECT entry_number FROM pay_all) GROUP BY entry_number
),
slips AS (
    SELECT p.*, n.net AS net, toStartOfMonth(p.posting_date) AS month, match(p.memo, {FINAL_PATTERN!r}) AS is_final
    FROM pay_all AS p INNER JOIN net AS n ON n.entry_number = p.entry_number
),
finals AS (SELECT employee_no AS final_no, minIf(posting_date, is_final) AS final_date FROM slips
           GROUP BY employee_no HAVING countIf(is_final) > 0)
SELECT s.employee_no AS employee_no, any(s.person_id) AS payee_id, any(s.name) AS payee_name,
       any(s.title) AS payee_title, max(s.in_staff) AS in_staff,
       countIf(NOT s.is_final) AS months, medianExactIf(s.net, NOT s.is_final) AS med_net,
       uniqExactIf(s.net, NOT s.is_final) AS distinct_net, sumIf(s.net, NOT s.is_final) AS total_net,
       toString(min(s.month)) AS start_month, argMin(s.entry_number, s.posting_date) AS first_entry,
       countIf(s.is_final) AS finals,
       countIf(f.final_no != '' AND s.posting_date > f.final_date AND NOT s.is_final) AS after_final
FROM slips AS s LEFT JOIN finals AS f ON f.final_no = s.employee_no
GROUP BY s.employee_no
"""


def _score(rows: list[dict]) -> list[dict]:
    """Add title statistics, ratios and signals to each payee row."""
    paid = [r for r in rows if int(r["months"]) > 0]
    by_title: dict[str, list[float]] = {}
    for r in paid:
        if r["payee_title"]:
            by_title.setdefault(r["payee_title"], []).append(float(r["med_net"]))
    title_median = {t: median(v) for t, v in by_title.items() if len(v) >= MIN_PEERS}
    flat_share = {}
    for t in title_median:
        members = [r for r in paid if r["payee_title"] == t and int(r["months"]) >= 3]
        flat_share[t] = sum(int(r["distinct_net"]) == 1 for r in members) / len(members) if members else 0.0
    ratios = [float(r["med_net"]) / title_median[r["payee_title"]] for r in paid
              if r["payee_title"] in title_median and title_median[r["payee_title"]] > 0]
    mad = median(abs(x - 1) for x in ratios) if ratios else 0.0
    outlier_at = 1 + max(OUTLIER_MADS * 1.4826 * mad, 0.1)
    first_month = min((r["start_month"] for r in paid), default="")
    cohorts: dict[str, int] = {}
    for r in paid:
        if r["start_month"] > first_month:
            cohorts[r["start_month"]] = cohorts.get(r["start_month"], 0) + 1
    overall = median(float(r["med_net"]) for r in paid) if paid else 0.0
    for r in rows:
        t_med = title_median.get(r["payee_title"])
        r["title_median"] = t_med
        r["ratio"] = float(r["med_net"]) / t_med if t_med and int(r["months"]) else None
        r["outlier"] = r["ratio"] is not None and r["ratio"] >= outlier_at
        r["flat"] = (int(r["months"]) >= 3 and int(r["distinct_net"]) == 1
                     and flat_share.get(r["payee_title"], 1.0) < 0.5)
        r["new"] = bool(first_month) and r["start_month"] > first_month
        r["cohort"] = cohorts.get(r["start_month"], 0) if r["new"] else 0
        r["outlier_at"] = outlier_at
        r["overall_median"] = overall
    return rows


def _lead(r: dict) -> Lead | None:
    """See module docstring for the formula."""
    not_in_staff = not int(r["in_staff"])
    in_cohort = r["new"] and r["cohort"] >= 2
    flat_new = r["flat"] and in_cohort
    after_final = int(r["after_final"]) > 0
    if not (r["outlier"] or flat_new or not_in_staff or after_final):
        return None
    ratio = r["ratio"] or 1.0
    extremity = 0.6 * min(1.0, max(0.0, ratio - 1)) + 0.2 * r["flat"] + 0.2 * in_cohort
    if not_in_staff:
        extremity = max(extremity, 0.8)
    signals = sum([bool(r["outlier"]), bool(r["flat"]), bool(in_cohort), not_in_staff])
    months = int(r["months"])
    typical = r["title_median"] or r["overall_median"] or 1.0
    excess = float(r["total_net"]) if not_in_staff else max(0.0, (float(r["med_net"]) - typical) * months)
    score = strength(extremity, excess, typical, signals)
    weak = after_final and signals == 0
    if weak:
        score = min(score, AFTER_FINAL_CAP)
    parts = []
    if r["ratio"] is not None:
        parts.append(f"median net pay {money(float(r['med_net']))} is {ratio:.2f}x the {money(r['title_median'])} "
                     f"median for '{r['payee_title']}' (outlier from {r['outlier_at']:.2f}x)")
    if r["flat"]:
        parts.append(f"the same net pay in all {months} months, unlike most payees with that title")
    if r["new"]:
        parts.append(f"first paid in {r['start_month'][:7]}, one of {r['cohort']} new payees that month")
    if not_in_staff:
        parts.append("the employee number is not in the staff directory")
    if after_final:
        parts.append(f"paid {r['after_final']} more time(s) after a final-pay or severance payslip "
                     f"(re-hires and withdrawn resignations do this; weak on its own)")
    who = f"{r['payee_name']} ({r['payee_id']})" if r["payee_id"] else "an unknown payee"
    summary = (
        f"Payroll payee employee {r['employee_no']}, {who}: " + "; ".join(parts)
        + f"; {months} regular payslips, {money(float(r['total_net']))} net in total. The payee is not the "
        f"suspect: who created or changed this record is shown by the entry change history, and the account "
        f"paid by the payslip's payee set-up."
    )
    return make_lead(
        PATTERN, [r["first_entry"]], request_entry_id=r["first_entry"], counterparties=[],
        candidate_person_ids=[], proving_document_kinds=PROVING, strength=round(score, 4),
        innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=EMPLOYEE_REQUIRES + LEDGER_SIDES_REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph):
    """Payroll payees paid far above their title, flat new starters, unknown payees, pay after final."""
    roles = employee_roles(db)
    if not roles.payroll_sources:
        return [], [f"{PATTERN}: degraded — no payroll source found (no source with one entry per employee "
                    f"and month)"]
    notes = [f"{PATTERN}: degraded — {reason}"] if (reason := roles.thin(roles.payroll_sources)) else []
    rows = _score(query_rows(db, _sql(db, roles.payroll_sources)))
    return [lead for lead in map(_lead, rows) if lead is not None], notes
