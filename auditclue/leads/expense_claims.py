"""expense_claims: claimants whose claims pile up just under an approval threshold.

Expense-claim sources and claimants come from `employees` (a memo token equal to a staff employee
number). The payout account is the account the expense entries credit most often; a claim credits
it, a repayment (an overclaim paid back) debits it.

Thresholds: a level L is a threshold when claims pile up just under it - at least CLIFF_RATIO times
as many claims fall in [BAND_LOW * L, L) as in the mirror band [L, L / BAND_LOW) above, with at
least CLIFF_MIN_CLAIMS claims under it. Candidate levels are "nice" numbers (1, 2, 2.5, 5 x 10^k)
within the claim amounts plus the authority-matrix limits; of two candidates within 30% of each
other the sharper cliff wins. The thresholds are found from the amount distribution, not read from
a policy text, and the summary says so.

Per claimant, claims in a band are split into non-round amounts (cents, as on a receipt) and round
amounts (receipt-free allowances, the decoy profile: allowances under the approval line are allowed
and no receipt can contradict them). The expected number of band claims is the larger of the
company rate (claims in the mirror bands / all claims) times the claimant's claims, and the
claimant's own neighbouring density (mean of their claims in the band below and the mirror band).

Strength (non-round profile, k >= 2 band claims, chance < SIGNIFICANT):
    strength(closeness, band total, median claim, k) * (1 - chance(k, expected)) + bonuses
where closeness is the mean position of the band claims inside the band ((a/L - BAND_LOW) /
(1 - BAND_LOW)): structuring hugs the threshold. Bonuses (each documented, at most 0.1 together):
+0.05 if the claimant has a repayment entry (an overclaim happened before), +0.03 if the claimant's
total is at least 1.5x the median total of claimants with the same title, +0.02 if the claimant
prepares their own claims markedly more often than claimants in general. A round-amount profile is
capped at ROUND_CAP. One lead per claimant; the request entry is the largest non-round band claim
(most recent on ties) - its claim form and receipts confirm or clear the lead.
"""

import math

from auditclue.leads import (
    LEDGER_SIDES_REQUIRES, chance, finder, make_lead, money, query_rows, sql_list, strength,
)
from auditclue.leads.employees import EMPLOYEE_REQUIRES, employee_cte, employee_roles
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "expense_claims"
BAND_LOW = 0.85
CLIFF_RATIO = 2.0
CLIFF_MIN_CLAIMS = 8
SIGNIFICANT = 0.05
ROUND_CAP = 0.3

PROVING = ["claim_form", "expense_receipt", "entry_correspondence", "personnel_file"]
INNOCENT = [
    "Round amounts just under the line are receipt-free daily allowances, which the expense policy allows; "
    "without a receipt there is nothing to contradict them.",
    "Receipts on the claim form equal each claim line (no overclaim).",
    "The claimant repaid the overclaimed amount when told.",
    "The claimant's role involves frequent travel at prices that happen to sit near the line.",
]


def _base_ctes(db, sources: list[str]) -> str:
    return f"""
WITH {employee_cte(db)},
claims_all AS (SELECT * FROM emp_entries WHERE source IN {sql_list(sources)}),
claim_sides AS (
    SELECT entry_number, groupUniqArrayIf(toString(account), credit > 0) AS credited,
           groupUniqArrayIf(toString(account), debit > 0) AS debited
    FROM ledger_lines WHERE entry_number IN (SELECT entry_number FROM claims_all) GROUP BY entry_number
),
payout AS (
    SELECT argMax(account, c) AS account
    FROM (SELECT arrayJoin(credited) AS account, count() AS c FROM claim_sides GROUP BY account)
),
flows AS (
    SELECT c.*, toFloat64(c.amount) AS a,
           has(s.credited, (SELECT account FROM payout)) AND NOT has(s.debited, (SELECT account FROM payout))
             AS is_claim,
           has(s.debited, (SELECT account FROM payout)) AS is_repayment
    FROM claims_all AS c INNER JOIN claim_sides AS s ON s.entry_number = c.entry_number
)"""


def nice_levels(low: float, high: float) -> list[float]:
    """1, 2, 2.5, 5 x 10^k between low and high."""
    levels = []
    if low <= 0 or high <= low:
        return levels
    for k in range(int(math.floor(math.log10(low))) - 1, int(math.ceil(math.log10(high))) + 1):
        for m in (1, 2, 2.5, 5):
            value = m * 10 ** k
            if low <= value <= high:
                levels.append(float(value))
    return levels


def find_thresholds(db, sources: list[str], extra: list[float]) -> list[dict]:
    """Levels where claims pile up just under (see module docstring), sharpest first."""
    bounds = query_rows(db, f"{_base_ctes(db, sources)} SELECT quantileExact(0.01)(a) AS lo, "
                            f"quantileExact(0.995)(a) AS hi, count() AS n FROM flows WHERE is_claim")[0]
    if not int(bounds["n"]):
        return []
    lo, hi = float(bounds["lo"]), float(bounds["hi"])
    levels = sorted(set(nice_levels(lo, hi) + [v for v in extra if lo <= v <= hi]))
    if not levels:
        return []
    rows = query_rows(db, f"""{_base_ctes(db, sources)}
SELECT L, countIf(a >= {BAND_LOW} * L AND a < L) AS below, countIf(a >= L AND a < L / {BAND_LOW}) AS above
FROM flows ARRAY JOIN {levels!r} AS L WHERE is_claim GROUP BY L""")
    found = []
    for r in rows:
        below, above = int(r["below"]), int(r["above"])
        if below >= CLIFF_MIN_CLAIMS and below >= CLIFF_RATIO * max(above, 1):
            found.append({"level": float(r["L"]), "below": below, "above": above,
                          "ratio": below / max(above, 1)})
    chosen: list[dict] = []
    for cand in sorted(found, key=lambda c: -c["ratio"]):
        if all(abs(cand["level"] / c["level"] - 1) >= 0.3 for c in chosen):
            chosen.append(cand)
    return chosen


def _sql(db, sources: list[str], levels: list[float]) -> str:
    lv = repr(sorted(levels))
    return f"""{_base_ctes(db, sources)},
banded AS (
    SELECT *, arrayFirst(L -> a >= {BAND_LOW} * L AND a < L, {lv}) AS lim,
           arrayFirst(L -> a >= L AND a < L / {BAND_LOW}, {lv}) AS mirror,
           arrayFirst(L -> a >= {BAND_LOW} * {BAND_LOW} * L AND a < {BAND_LOW} * L, {lv}) AS below,
           a = round(a) AS is_round
    FROM flows WHERE is_claim
),
company AS (
    SELECT count() AS claims, countIf(mirror > 0) AS mirror_claims, medianExact(a) AS typical,
           countIf(preparer_id = person_id) / count() AS self_rate
    FROM banded
),
repaid AS (SELECT employee_no AS repaid_no, count() AS repayments FROM flows WHERE is_repayment GROUP BY employee_no),
per AS (
    SELECT employee_no, any(person_id) AS claimant_id, any(name) AS claimant_name, any(title) AS claimant_title,
           count() AS n, sum(a) AS total,
           countIf(lim > 0 AND NOT is_round) AS k_nr, countIf(lim > 0 AND is_round) AS k_r,
           countIf(mirror > 0) AS k_mirror, countIf(below > 0) AS k_below,
           sumIf(a, lim > 0 AND NOT is_round) AS band_total_nr, sumIf(a, lim > 0 AND is_round) AS band_total_r,
           avgIf((a / lim - {BAND_LOW}) / (1 - {BAND_LOW}), lim > 0 AND NOT is_round) AS closeness_nr,
           avgIf((a / lim - {BAND_LOW}) / (1 - {BAND_LOW}), lim > 0 AND is_round) AS closeness_r,
           argMaxIf(entry_number, (a, posting_date), lim > 0 AND NOT is_round) AS request_nr,
           argMaxIf(entry_number, (a, posting_date), lim > 0) AS request_any,
           groupArrayIf(10)(entry_number, lim > 0) AS band_entries,
           anyIf(lim, lim > 0) AS lim_seen,
           count() - uniqExact(a) AS repeats,
           countIf(preparer_id = person_id) / count() AS self_share
    FROM banded GROUP BY employee_no
),
peers AS (
    SELECT claimant_title, medianExact(total) AS title_median, count() AS title_n FROM per GROUP BY claimant_title
)
SELECT p.*, coalesce(r.repayments, 0) AS repayments, pe.title_median AS title_median, pe.title_n AS title_n,
       c.claims AS claims, c.mirror_claims AS mirror_claims, c.typical AS typical, c.self_rate AS self_rate
FROM per AS p
LEFT JOIN repaid AS r ON r.repaid_no = p.employee_no
LEFT JOIN peers AS pe ON pe.claimant_title = p.claimant_title
CROSS JOIN company AS c
WHERE p.k_nr + p.k_r >= 2
"""


def _lead(row: dict, thresholds: list[dict], people: PeopleGraph) -> Lead | None:
    """See module docstring for the formula."""
    n, k_nr, k_r = int(row["n"]), int(row["k_nr"]), int(row["k_r"])
    company_rate = int(row["mirror_claims"]) / max(1, int(row["claims"]))
    own = (int(row["k_mirror"]) + int(row["k_below"])) / 2
    expected = max(company_rate * n, own)
    chance_nr, chance_r = chance(k_nr, expected), chance(k_r, expected)
    typical = float(row["typical"])
    if k_nr >= 2 and chance_nr < SIGNIFICANT:
        profile, k, by_chance = "non-round", k_nr, chance_nr
        base = strength(float(row["closeness_nr"]), float(row["band_total_nr"]), typical, k_nr) * (1 - chance_nr)
        bonuses = []
        if int(row["repayments"]):
            bonuses.append((0.05, f"{row['repayments']} repayment(s) of an overclaimed amount"))
        if int(row["title_n"]) >= 3 and float(row["total"]) >= 1.5 * float(row["title_median"]):
            bonuses.append((0.03, f"total claims {money(float(row['total']))} vs a median of "
                                  f"{money(float(row['title_median']))} for the same title"))
        if float(row["self_share"]) - float(row["self_rate"]) >= 0.5:
            bonuses.append((0.02, "prepares own claims, unlike most claimants"))
        score = min(1.0, base + sum(b for b, _ in bonuses))
        request = row["request_nr"]
    elif k_r >= 2 and chance_r < SIGNIFICANT:
        profile, k, by_chance, bonuses = "round-amount (allowance-like)", k_r, chance_r, []
        score = min(ROUND_CAP, strength(float(row["closeness_r"]), float(row["band_total_r"]), typical, k_r)
                    * (1 - chance_r))
        request = row["request_any"]
    else:
        return None
    levels = ", ".join(f"{money(t['level'])} ({t['below']} claims just under vs {t['above']} just above)"
                       for t in thresholds)
    person_id = row["claimant_id"]
    who = people.describe(person_id) if people.by_id(person_id) else f"employee {row['employee_no']}"
    summary = (
        f"Claimant {who}, employee {row['employee_no']}: {k} of {n} expense claims sit just under an approval "
        f"threshold ({profile}; {k_nr} non-round, {k_r} round), against {expected:.1f} expected "
        f"(chance {by_chance:.1%}); {row['repeats']} repeated identical amounts; total claimed "
        f"{money(float(row['total']))}. Thresholds found from the claim-amount distribution, not a policy "
        f"text: {levels}."
        + (" Other signals: " + "; ".join(t for _, t in bonuses) + "." if bonuses else "")
        + (" Round amounts under the line look like receipt-free allowances, which cannot be contradicted "
           "without a receipt, so this profile is weak." if profile.startswith("round") else
           " The claim form and its receipts for the requested claim confirm or clear an overclaim.")
        + f" Candidate (hint, not an accusation): the claimant {who}."
    )
    entry_ids = [request] + [e for e in row["band_entries"] if e != request]
    return make_lead(
        PATTERN, entry_ids, request_entry_id=request, counterparties=[],
        candidate_person_ids=[person_id] if people.by_id(person_id) else [],
        proving_document_kinds=PROVING, strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=EMPLOYEE_REQUIRES + LEDGER_SIDES_REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph):
    """Claimants whose (non-round) claims pile up just under an approval threshold."""
    roles = employee_roles(db)
    if not roles.expense_sources:
        return [], [f"{PATTERN}: degraded — no expense-claim source found (no source whose entries name "
                    f"employees, other than the payroll source)"]
    notes = [f"{PATTERN}: degraded — {reason}"] if (reason := roles.thin(roles.expense_sources)) else []
    extra = [float(v) for v in people.limits()]
    thresholds = find_thresholds(db, roles.expense_sources, extra)
    if not thresholds:
        return [], notes + [f"{PATTERN}: degraded — no approval threshold visible in the claim amounts "
                    f"(no level with at least {CLIFF_RATIO:g}x as many claims just under as just above)"]
    leads = []
    for row in query_rows(db, _sql(db, roles.expense_sources, [t["level"] for t in thresholds])):
        lead = _lead(row, thresholds, people)
        if lead is not None:
            leads.append(lead)
    return leads, notes

