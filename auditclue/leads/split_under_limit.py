"""split_under_limit: several entries to one counterparty just under an approval limit.

Limits are the distinct finite positive approval limits in `authority_matrix`. Each
non-payment entry matched to a supplier is assigned the smallest limit L with
BAND_LOW * L <= amount <= L. Entries for one supplier and limit whose posting dates fall within
WINDOW_DAYS of the first form a cluster; a cluster of two or more whose sum exceeds L is a lead
(the pattern of splitting one purchase to stay under someone's approval authority). Payments are
left out because they mirror the invoices they settle.

Scoring discounts suppliers that simply have many entries near a limit: if a supplier has m
banded entries over the ledger's span of D days, the other entries expected in a window by
chance are (m - 1) * (WINDOW_DAYS + 1) / D; the Poisson chance of at least n - 1 of them lowers
the extremity. (Whether the approver's own limit equals L is reported but not scored: approval
is routed by amount, so it nearly always does.)
"""

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, PAYMENT_SOURCES, candidate_hints, chance, counterparty_cte, counterparty_label, finder,
    make_lead, money, query_rows, sql_list, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "split_under_limit"
BAND_LOW = 0.85
WINDOW_DAYS = 7

PROVING = ["purchase_order", "supplier_invoice", "goods_receipt", "ap_voucher", "supplier_contract_file",
           "entry_correspondence", "entry_change_history"]
INNOCENT = [
    "Separate purchase orders for genuinely separate deliveries or services (check goods receipts and dates).",
    "Framework contract with fixed instalments that happen to sit just under the limit.",
    "Each entry was approved by someone whose own limit covers the combined total.",
]


def _sql(db, limits: list[float]) -> str:
    limit_array = "[" + ", ".join(repr(float(v)) for v in limits) + "]"
    return f"""
WITH {counterparty_cte(db)},
banded AS (
    SELECT entry_number, posting_date, toFloat64(amount) AS amount, supplier_id, supplier_name,
           preparer_id, approver_id,
           arrayFirst(l -> amount >= {BAND_LOW} * l AND amount <= l, {limit_array}) AS lim
    FROM cp_entries
    WHERE source NOT IN {sql_list(PAYMENT_SOURCES)}
),
windows AS (
    SELECT supplier_id, supplier_name, lim, posting_date, entry_number,
           groupArray((entry_number, posting_date, amount, preparer_id, approver_id)) OVER w AS members,
           count() OVER w AS n, sum(amount) OVER w AS total,
           count() OVER (PARTITION BY supplier_id, lim) AS banded_count
    FROM banded
    WHERE lim > 0
    WINDOW w AS (PARTITION BY supplier_id, lim ORDER BY toUInt32(posting_date)
                 RANGE BETWEEN CURRENT ROW AND {WINDOW_DAYS} FOLLOWING)
)
SELECT supplier_id, supplier_name, lim, members, n, total, banded_count,
       (SELECT medianExact(toFloat64(amount)) FROM cp_entries
        WHERE source NOT IN {sql_list(PAYMENT_SOURCES)}) AS typical_amount,
       (SELECT dateDiff('day', min(posting_date), max(posting_date)) + 1 FROM entries) AS span_days
FROM windows
WHERE n >= 2 AND total > lim
ORDER BY supplier_id, lim, posting_date, entry_number
"""


def _lead(row: dict, people: PeopleGraph) -> Lead:
    """extremity = 0.5 * mean closeness to the limit ((amount/L - BAND_LOW) / (1 - BAND_LOW))
                 + 0.5 * (1 - chance(n - 1, (m - 1) * (WINDOW_DAYS + 1) / D));
    money = cluster total; count = entries in the cluster."""
    lim, members = float(row["lim"]), row["members"]
    closeness = sum((float(m[2]) / lim - BAND_LOW) / (1 - BAND_LOW) for m in members) / len(members)
    approvers = sorted({m[4] for m in members if m[4]})
    approver_limits = {people.approval_limit(p.title) if (p := people.by_id(a)) else None for a in approvers}
    at_own_limit = bool(approvers) and all(v is not None and v.is_finite() and float(v) == lim
                                           for v in approver_limits)
    expected = (int(row["banded_count"]) - 1) * (WINDOW_DAYS + 1) / max(1, int(row["span_days"]))
    by_chance = chance(len(members) - 1, expected)
    extremity = 0.5 * closeness + 0.5 * (1 - by_chance)
    total = float(row["total"])
    ids, hint = candidate_hints(people, row["supplier_id"], row["supplier_name"], {
        "approved the entries": approvers, "prepared the entries": [m[3] for m in members],
    })
    listed = "; ".join(f"{m[0]} {m[1]} {money(float(m[2]))}" for m in members)
    first, last = members[0][1], members[-1][1]
    summary = (
        f"{row['supplier_name']} ({row['supplier_id']}): {len(members)} entries between {first} and {last}, "
        f"each {BAND_LOW:.0%}-100% of the {money(lim)} approval limit, together {money(total)}"
        f"{' (approved by someone whose own limit is exactly this)' if at_own_limit else ''}; "
        f"{row['banded_count']} entries for this supplier sit in this band over {row['span_days']} days, so a "
        f"cluster like this has a {by_chance:.0%} chance of happening anyway. "
        f"Entries: {listed}. {hint}"
    )
    return make_lead(
        PATTERN, [m[0] for m in members],
        counterparties=[counterparty_label(row["supplier_id"], row["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        strength=strength(extremity, total, float(row["typical_amount"]), len(members)),
        innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + [
    "entries.approver_id", "authority_matrix.title", "authority_matrix.approval_limit",
])
def find(db, people: PeopleGraph) -> list[Lead]:
    """Several entries to one counterparty within a week, each just under an approval limit, sum above it."""
    limits = [float(v) for v in people.limits()]
    if not limits:
        return []
    leads, used = [], set()
    for row in query_rows(db, _sql(db, limits)):
        ids = {m[0] for m in row["members"]}
        if ids & used:  # a later window inside an already reported cluster
            continue
        used |= ids
        leads.append(_lead(row, people))
    return leads
