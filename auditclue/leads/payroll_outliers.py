"""payroll_outliers: payroll payees whose pay or record looks unlike their peers.

The payroll source and payees come from `employees` (a memo token equal to a staff employee
number); payroll entries in that source whose memo carries a number of the staff number length
(the last such number in the memo) that is not in the staff directory are payees "not in the
staff directory". Net pay per payslip is
its largest credit line (the amount paid out). Payslips whose memo says final pay, severance,
termination or leaver are "final" payslips and are left out of the pay statistics.

Signals per payee (thresholds from the data):
- pay against peers: peers are the payees with the same title when there are at least MIN_PEERS,
  otherwise all payees (a note says how many payees were compared company-wide, and why). On log
  net pay, z = (log pay - peer median) / max(1.4826 * peer MAD, MIN_SCALE). An outlier needs
  z >= Z_LEAD and must be isolated: fewer than GRADE_MIN other peers within GRADE_BAND of its pay
  (a cluster of payees at a higher level is a grade, not a ghost - unless all of them, the payee
  included, started after the first payroll month: a grade has tenure, while several new payees
  sharing an above-peer pay are not excused as one). A note says when pay spreads so
  widely that only payees far above their peers can be flagged;
- flat pay: the same net amount on every regular payslip (>= 3) in a group where most payees vary;
- new-starter cohort: first payslip after the first payroll month, with at least one other new
  payee starting the same month;
- not in the staff directory (weak when paid from the first payroll month and stopping before the
  last: a leaver missing from a current directory);
- pay continuing after a final payslip (weak: re-hires and withdrawn resignations do this).

Strength = strength(extremity, excess pay, peer median, signals): extremity = 1 - exp(-(ratio - 1) /
RATIO_SCALE) for an outlier (continuous in the pay ratio; 0 otherwise) + 0.1 flat + 0.1 cohort, at
least 0.6 (new starter) or 0.3 for a payee not in the staff directory; excess pay = (median net -
peer median) * payslips (all pay when not in the directory); signals = outlier, flat, cohort, not in
directory. Leads whose only signal is pay after a final payslip, a leaver-like payee missing from
the directory, or an established payee (paid since the first payroll month) whose title has too few
peers and who was therefore compared with all payees (senior or unique roles), are capped at
WEAK_CAP.

The payee is not the suspect: candidate persons are empty, and the summary says that who created
or changed the record is shown by the entry change history. The request entry is the first
payslip (it returns the payee set-up and the account paid).
"""

import math
from statistics import median

from auditclue.leads import LEDGER_SIDES_REQUIRES, finder, make_lead, money, query_rows, sql_list, strength
from auditclue.leads.employees import EMPLOYEE_REQUIRES, employee_cte, employee_roles
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "payroll_outliers"
MIN_PEERS = 3
Z_LEAD = 3.0
MIN_SCALE = 0.02
GRADE_BAND = 0.1
GRADE_MIN = 2
RATIO_SCALE = 0.5
WEAK_CAP = 0.3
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
staff_len AS (SELECT argMax(l, (c, l)) AS len FROM (SELECT length(trimBoth(employee_no)) AS l, count() AS c FROM staff
                                                 WHERE trimBoth(employee_no) != '' GROUP BY l)),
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
SELECT s.employee_no AS employee_no, argMax(s.person_id, (s.in_staff, s.person_id)) AS payee_id,
       argMax(s.name, (s.in_staff, s.name)) AS payee_name,
       argMax(s.title, (s.in_staff, s.title)) AS payee_title, max(s.in_staff) AS in_staff,
       countIf(NOT s.is_final) AS months, medianExactIf(s.net, NOT s.is_final) AS med_net,
       uniqExactIf(s.net, NOT s.is_final) AS distinct_net, sumIf(s.net, NOT s.is_final) AS total_net,
       toString(min(s.month)) AS start_month, toString(max(s.month)) AS last_month, argMin(s.entry_number, (s.posting_date, s.entry_number)) AS first_entry,
       countIf(s.is_final) AS finals,
       countIf(f.final_no != '' AND s.posting_date > f.final_date AND NOT s.is_final) AS after_final
FROM slips AS s LEFT JOIN finals AS f ON f.final_no = s.employee_no
GROUP BY s.employee_no
"""


def _score(rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Add peer statistics and signals to each payee row; return the rows and run notes."""
    notes = []
    paid = [r for r in rows if int(r["months"]) > 0 and float(r["med_net"]) > 0]
    by_title: dict[str, list[dict]] = {}
    for r in paid:
        by_title.setdefault(r["payee_title"] or "", []).append(r)
    groups = {t: v for t, v in by_title.items() if t and len(v) >= MIN_PEERS}
    company = [r for r in paid]
    fallback = [r for r in paid if (r["payee_title"] or "") not in groups]
    if fallback and len(fallback) >= 0.2 * len(paid):
        why = ("the staff directory gives no titles" if not groups else
               f"their title is missing or has fewer than {MIN_PEERS} payees")
        notes.append(f"{len(fallback)} payee(s) compared with all payees because {why}")
    stats = {}
    for key, members in list(groups.items()) + [("", company)]:
        logs = [math.log(float(m["med_net"])) for m in members]
        center = median(logs)
        scale = max(1.4826 * median(abs(x - center) for x in logs), MIN_SCALE)
        flats = [m for m in members if int(m["months"]) >= 3]
        flat_share = sum(int(m["distinct_net"]) == 1 for m in flats) / len(flats) if flats else 1.0
        stats[key] = {"center": center, "scale": scale, "flat_share": flat_share, "logs": logs, "members": members,
                      "label": f"'{key}'" if key else "all payees"}
    scales = [v["scale"] for k, v in stats.items() if k]
    typical_scale = median(scales) if scales else stats[""]["scale"]
    detectable = math.exp(Z_LEAD * typical_scale)
    if detectable >= 1.3:
        notes.append(f"pay varies widely among peers; only payees above about {detectable:.2f}x their peers' "
                     f"median can be told apart from ordinary spread")
    first_month = min((r["start_month"] for r in paid), default="")
    last_month = max((r["last_month"] for r in paid), default="")
    cohorts: dict[str, int] = {}
    for r in paid:
        if r["start_month"] > first_month:
            cohorts[r["start_month"]] = cohorts.get(r["start_month"], 0) + 1
    for r in rows:
        key = (r["payee_title"] or "") if (r["payee_title"] or "") in groups else ""
        st = stats[key]
        months = int(r["months"])
        lm = math.log(float(r["med_net"])) if months and float(r["med_net"]) > 0 else st["center"]
        r["peer_label"] = st["label"]
        r["fallback"] = key == ""
        r["peer_median"] = math.exp(st["center"])
        r["ratio"] = math.exp(lm - st["center"])
        r["z"] = (lm - st["center"]) / st["scale"]
        near = [m for m, x in zip(st["members"], st["logs"])
                if m is not r and abs(x - lm) <= math.log(1 + GRADE_BAND)]
        all_new = r["start_month"] > first_month and all(m["start_month"] > first_month for m in near)
        r["isolated"] = len(near) < GRADE_MIN or all_new
        r["outlier"] = months > 0 and r["z"] >= Z_LEAD and r["isolated"]
        r["flat"] = months >= 3 and int(r["distinct_net"]) == 1 and st["flat_share"] < 0.5
        r["new"] = bool(first_month) and r["start_month"] > first_month
        r["cohort"] = cohorts.get(r["start_month"], 0) if r["new"] else 0
        r["stopped"] = bool(last_month) and r["last_month"] < last_month
    return rows, notes


def _lead(r: dict) -> Lead | None:
    """See module docstring for the formula."""
    not_in_staff = not int(r["in_staff"])
    in_cohort = r["new"] and r["cohort"] >= 2
    after_final = int(r["after_final"]) > 0
    if not (r["outlier"] or (r["flat"] and in_cohort) or not_in_staff or after_final):
        return None
    ratio = r["ratio"]
    e_ratio = 1 - math.exp(-(ratio - 1) / RATIO_SCALE) if r["outlier"] else 0.0
    extremity = min(1.0, e_ratio + 0.1 * r["flat"] + 0.1 * in_cohort)
    leaver_like = not_in_staff and not r["new"] and r["stopped"]
    if not_in_staff:
        extremity = max(extremity, 0.6 if r["new"] else 0.3)
    signals = sum([bool(r["outlier"]), bool(r["flat"]), bool(in_cohort), not_in_staff])
    months = int(r["months"])
    typical = r["peer_median"] or 1.0
    excess = float(r["total_net"]) if not_in_staff else max(0.0, (float(r["med_net"]) - typical) * months)
    score = strength(extremity, excess, typical, signals)
    established_unique = r["fallback"] and r["outlier"] and not r["new"] and not not_in_staff
    if (after_final and signals == 0) or leaver_like or established_unique:
        score = min(score, WEAK_CAP)
    parts = [f"median net pay {money(float(r['med_net']))} is {ratio:.2f}x the {money(typical)} median of "
             f"{r['peer_label']} (z {r['z']:.1f}{', ' + ('an isolated outlier' if r['outlier'] else 'within the ordinary spread or a grade cluster')})"]
    if r["flat"]:
        parts.append(f"the same net pay on all {months} regular payslips, unlike most of its peers")
    if r["new"]:
        parts.append(f"first paid in {r['start_month'][:7]}, one of {r['cohort']} new payees that month")
    if not_in_staff:
        parts.append("the employee number is not in the staff directory"
                     + (" (paid from the start and stopping early: possibly a leaver missing from a current "
                        "directory)" if leaver_like else ""))
    if established_unique:
        parts.append("compared with all payees because the title has too few peers, and paid since the first "
                     "payroll month: senior or unique roles are paid above everyone by design, so this is weak")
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
        innocent_checks=INNOCENT, summary=summary, subject=f"employee {r['employee_no']}",
    )


@finder(PATTERN, requires=EMPLOYEE_REQUIRES + LEDGER_SIDES_REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph):
    """Payroll payees paid far above their title, flat new starters, unknown payees, pay after final."""
    roles = employee_roles(db)
    if not roles.payroll_sources:
        return [], [f"{PATTERN}: degraded — no payroll source found (no employee source whose amounts per "
                    f"employee are regular and nearly the same period over period)"]
    notes = [f"{PATTERN}: degraded — {reason}"] if (reason := roles.thin(roles.payroll_sources)) else []
    rows, info = _score(query_rows(db, _sql(db, roles.payroll_sources)))
    notes += [f"{PATTERN}: degraded — {n}" for n in info]
    return [lead for lead in map(_lead, rows) if lead is not None], notes
