"""split_under_limit: several entries to one supplier, by one approver, just under that approver's limit.

The limit for an entry is the approval limit of the person who approved it (staff title ->
authority_matrix); entries without an approver, or whose approver has no finite positive limit,
produce no split lead. Candidates are non-payment entries matched to a supplier with
BAND_LOW * L <= amount < L, net of reversals (an entry and a later or earlier entry of the same
supplier and amount with the debit and credit sides swapped both drop out). Entries for one
supplier and approver whose posting dates fall within WINDOW_DAYS of the first form a cluster; a
cluster of two or more is a lead (two entries of at least 85% of L always exceed L together).

An even series - SERIES_MIN or more banded entries for the supplier and approver whose gaps vary by
less than SERIES_CV (coefficient of variation), whose mean gap is at least the window and which
span at least SERIES_SPAN_WINDOWS windows, such as weekly deliveries - is a schedule, not a split,
and is left out. Evenly spaced entries inside one window (four invoices on four days) are a cluster
and stay candidates. With no identifiable payment source the finder reports degraded and returns
nothing, since payments could not be told apart from invoices. Payments are left out because they mirror the invoices they settle.
"""

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, DEGRADED_BELOW, LEDGER_SIDES_REQUIRES, approver_limits, candidate_hints, chance,
    counterparty_cte, counterparty_label, finder, ids_literal, make_lead, money, query_rows, sides_cte,
    source_roles, sql_list, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "split_under_limit"
BAND_LOW = 0.85
WINDOW_DAYS = 7
SERIES_MIN = 4
SERIES_CV = 0.25
SERIES_SPAN_WINDOWS = 3

PROVING = ["purchase_order", "supplier_invoice", "goods_receipt", "ap_voucher", "supplier_contract_file",
           "entry_correspondence", "entry_change_history"]
INNOCENT = [
    "Separate purchase orders for genuinely separate deliveries or services (check goods receipts and dates).",
    "Framework contract with fixed instalments that happen to sit just under the limit.",
    "The approver's limit was raised, or a delegation covered the combined total, at the time.",
]


def _sql(db, roles, ids: list[str], limits: list[float]) -> str:
    pay = sql_list(roles.payment_sources)
    limit_array = "[" + ", ".join(repr(float(v)) for v in limits) + "]"
    return f"""
WITH {counterparty_cte(db)},
{sides_cte(f"SELECT entry_number FROM cp_entries WHERE source NOT IN {pay}", db)},
cand AS (
    SELECT c.entry_number AS entry_number, c.posting_date AS posting_date, c.amount AS amount_dec,
           toFloat64(c.amount) AS amount, c.supplier_id AS supplier_id, c.supplier_name AS supplier_name,
           c.preparer_id AS preparer_id, c.approver_id AS approver_id, s.credited AS credited, s.debited AS debited,
           transform(c.approver_id, {ids_literal(ids)}, CAST({limit_array} AS Array(Float64)), toFloat64(0)) AS lim
    FROM cp_entries AS c
    INNER JOIN sides AS s ON s.entry_number = c.entry_number
    WHERE c.source NOT IN {pay}
      AND toFloat64(c.amount) >= {BAND_LOW} * {min(limits)} AND toFloat64(c.amount) < {max(limits)}
),
reversed AS (
    SELECT a.entry_number AS entry_number
    FROM cand AS a
    INNER JOIN cand AS b ON a.supplier_id = b.supplier_id AND a.amount_dec = b.amount_dec
    WHERE a.entry_number != b.entry_number AND hasAny(a.debited, b.credited) AND hasAny(a.credited, b.debited)
),
banded AS (
    SELECT * FROM cand
    WHERE lim > 0 AND amount >= {BAND_LOW} * lim AND amount < lim
      AND entry_number NOT IN (SELECT entry_number FROM reversed)
),
series AS (
    SELECT supplier_id, approver_id, count() AS banded_count,
           arrayPopFront(arrayDifference(arraySort(groupArray(toInt64(toUInt32(posting_date)))))) AS gaps,
           length(gaps) >= {SERIES_MIN - 1} AND arrayAvg(gaps) >= {WINDOW_DAYS}
             AND arraySum(gaps) >= {SERIES_SPAN_WINDOWS * WINDOW_DAYS}
             AND sqrt(arrayAvg(arrayMap(g -> pow(g - arrayAvg(gaps), 2), gaps))) < {SERIES_CV} * arrayAvg(gaps)
             AS is_series
    FROM banded GROUP BY supplier_id, approver_id
),
windows AS (
    SELECT supplier_id, supplier_name, approver_id, lim, posting_date, entry_number,
           arraySort(x -> (x.2, x.1), groupArray((entry_number, toString(posting_date), amount, preparer_id, approver_id)) OVER w)
             AS members,
           count() OVER w AS n, sum(amount) OVER w AS total
    FROM banded
    WINDOW w AS (PARTITION BY supplier_id, approver_id ORDER BY toUInt32(posting_date)
                 RANGE BETWEEN CURRENT ROW AND {WINDOW_DAYS} FOLLOWING)
)
SELECT w.supplier_id AS supplier_id, w.supplier_name AS supplier_name, w.approver_id AS approver_id,
       w.lim AS lim, w.members AS members, w.n AS n, w.total AS total, s.banded_count AS banded_count,
       (SELECT medianExact(toFloat64(amount)) FROM cp_entries WHERE source NOT IN {pay}) AS typical_amount,
       (SELECT dateDiff('day', min(posting_date), max(posting_date)) + 1 FROM entries) AS span_days
FROM windows AS w
INNER JOIN series AS s ON s.supplier_id = w.supplier_id AND s.approver_id = w.approver_id
WHERE w.n >= 2 AND w.total > w.lim AND NOT s.is_series
ORDER BY w.supplier_id, w.approver_id, w.posting_date, w.entry_number
"""


def _lead(row: dict, people: PeopleGraph) -> Lead:
    """strength = strength(extremity, total, typical, n) * (1 - by_chance), where
    extremity = mean closeness to the limit ((amount/L - BAND_LOW) / (1 - BAND_LOW)) and
    by_chance = chance(n - 1, (m - 1) * (WINDOW_DAYS + 1) / D): the Poisson chance that n - 1 other
    banded entries fall in the window anyway, given the supplier's m banded entries for this approver
    over the ledger's D days. A cluster likely to occur by chance cannot score high."""
    lim, members = float(row["lim"]), row["members"]
    closeness = sum((float(m[2]) / lim - BAND_LOW) / (1 - BAND_LOW) for m in members) / len(members)
    expected = (int(row["banded_count"]) - 1) * (WINDOW_DAYS + 1) / max(1, int(row["span_days"]))
    by_chance = chance(len(members) - 1, expected)
    total = float(row["total"])
    score = strength(closeness, total, float(row["typical_amount"]), len(members)) * (1 - by_chance)
    approver = row["approver_id"]
    ids, hint = candidate_hints(people, row["supplier_id"], row["supplier_name"], {
        "approved the entries (their own limit)": [approver], "prepared the entries": [m[3] for m in members],
    })
    listed = "; ".join(f"{m[0]} {m[1]} {money(float(m[2]))}" for m in members)
    summary = (
        f"{row['supplier_name']} ({row['supplier_id']}): {len(members)} entries between {members[0][1]} and "
        f"{members[-1][1]}, all approved by {people.describe(approver)}, each {BAND_LOW:.0%}-100% of that "
        f"approver's {money(lim)} approval limit, together {money(total)}; {row['banded_count']} entries for "
        f"this supplier and approver sit in this band over {row['span_days']} days, so a cluster like this "
        f"has a {by_chance:.0%} chance of happening anyway. Entries: {listed}. {hint}"
    )
    largest = min(members, key=lambda m: (-float(m[2]), m[1], m[0]))[0]  # the largest; ties: the earliest
    return make_lead(
        PATTERN, [m[0] for m in members], request_entry_id=largest,
        counterparties=[counterparty_label(row["supplier_id"], row["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING, strength=round(score, 4),
        innocent_checks=INNOCENT, summary=summary,
    )


def _health(report: dict) -> str | None:
    if report["roles"]["method"] == "none":
        return "no payment source identified, so payments cannot be told apart from invoices"
    share = report.get("approver_with_limit")
    if share is not None and share < DEGRADED_BELOW:
        return f"only {share:.0%} of supplier entries have an approver with a known approval limit"
    return None


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + LEDGER_SIDES_REQUIRES + [
    "entries.approver_id", "staff.person_id", "staff.title",
    "authority_matrix.title", "authority_matrix.approval_limit",
], health=_health)
def find(db, people: PeopleGraph) -> list[Lead]:
    """Several entries to one supplier within a week, by one approver, each just under their limit."""
    ids, limits = approver_limits(people)
    if not ids:
        return []
    roles = source_roles(db)
    if roles.method == "none":
        return []
    leads, used = [], set()
    for row in query_rows(db, _sql(db, roles, ids, limits)):
        members = {m[0] for m in row["members"]}
        if members & used:  # a later window inside an already reported cluster
            continue
        used |= members
        leads.append(_lead(row, people))
    return leads
