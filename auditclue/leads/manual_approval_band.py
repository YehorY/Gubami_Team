"""manual_approval_band: invoices approved by a person where the system normally approves.

Cells are (ledger source, category, amount band): the category is the set of accounts an entry
debits (goods vs a kind of service), the bands run between the approval limits of the authority
matrix (one band for all amounts when there is no matrix, said in a note). An entry is approved by a
person when its approver id is a staff person (when the staff list is available; otherwise any
non-empty approver id), and by the system otherwise (empty approver, or a non-person approver such as
an automatic workflow).

A cell is SYSTEM-dominated when it holds at least CELL_MIN entries and at least SYSTEM_SHARE of them
are system-approved; its person-approved entries are the exception population. A category whose
invoices are always approved by a person (services with no goods receipt, a category approved
manually by policy) is not SYSTEM-dominated and gives no lead. When no cell is SYSTEM-dominated the
finder returns nothing, with a note.

Per supplier: k exceptions in dominated cells; expected = the sum over its entries in those cells of
the cell's exception rate. A lead needs k >= MIN_EXCEPTIONS and chance(k, expected) x (number of
suppliers tested) < SIGNIFICANT (Bonferroni), so one-off exceptions spread over many suppliers give
no lead.

Strength = strength(extremity, exception total, median amount in dominated cells, k) * (1 - chance)
+ APPROVER_BONUS when one approver holds the supplier's exceptions much more than that approver's
share of all exceptions (then also `subject` = that approver), where extremity = min(1,
log10(k / expected)). One lead per supplier, at most MAX_LEADS (the rest are counted in a note).
The request entry is the largest exception (most recent on ties): a goods invoice returns its
order, goods receipt and correspondence.
"""

import math

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, LEDGER_SIDES_REQUIRES, candidate_hints, chance, counterparty_cte, counterparty_label,
    finder, make_lead, money, query_rows, sides_cte, source_roles, sql_list, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "manual_approval_band"
CELL_MIN = 20
SYSTEM_SHARE = 0.9
MIN_EXCEPTIONS = 2
SIGNIFICANT = 0.05
APPROVER_BONUS = 0.05
APPROVER_EXCESS = 0.5
MAX_LEADS = 40

PROVING = ["purchase_order", "goods_receipt", "supplier_invoice", "ap_voucher", "entry_correspondence",
           "entry_change_history"]
INNOCENT = [
    "The invoice was routed to a person because it failed a match (price or quantity) and was then corrected.",
    "The approval workflow was down and invoices were approved by hand for a period.",
    "The goods receipt exists and was signed by stores staff independent of the requester.",
]


def _sql(db, roles, limits: list[float]) -> str:
    pay = sql_list(roles.payment_sources)
    has_staff = "person_id" in table_columns(db).get("staff", set())
    person = ("approver_id != '' AND approver_id IN (SELECT person_id FROM staff)" if has_staff
              else "approver_id != ''")
    limit_array = "CAST([" + ", ".join(repr(float(v)) for v in limits) + "] AS Array(Float64))"
    return f"""
WITH {counterparty_cte(db)},
{sides_cte(f"SELECT entry_number FROM cp_entries WHERE source NOT IN {pay}", db)},
base AS (
    SELECT c.entry_number AS entry_number, toString(c.posting_date) AS posting_date, c.source AS source,
           toFloat64(c.amount) AS a, c.supplier_id AS supplier_id, c.supplier_name AS supplier_name,
           c.preparer_id AS preparer_id, c.approver_id AS approver_id,
           arrayStringConcat(arraySort(s.debited), ' + ') AS category,
           arrayFirst(l -> a < l, {limit_array}) AS band_top,
           {person} AS by_person
    FROM cp_entries AS c INNER JOIN sides AS s ON s.entry_number = c.entry_number
    WHERE c.source NOT IN {pay}
),
cells AS (
    SELECT source, category, band_top, count() AS n, countIf(by_person) AS persons
    FROM base GROUP BY source, category, band_top
    HAVING n >= {CELL_MIN} AND persons <= {1 - SYSTEM_SHARE} * n
),
dominated AS (
    SELECT b.*, toFloat64(c.persons) / c.n AS rate
    FROM base AS b INNER JOIN cells AS c
      ON c.source = b.source AND c.category = b.category AND c.band_top = b.band_top
)
SELECT supplier_id, min(supplier_name) AS supplier_name, count() AS n, sum(rate) AS expected,
       countIf(by_person) AS k, sumIf(a, by_person) AS total,
       groupArrayIf((entry_number, posting_date, a, approver_id, preparer_id, category, band_top), by_person)
         AS exceptions,
       (SELECT count() FROM cells) AS cells, (SELECT medianExact(a) FROM dominated) AS typical,
       (SELECT countIf(by_person) FROM dominated) AS all_exceptions
FROM dominated GROUP BY supplier_id ORDER BY supplier_id
"""


def _approver_shares(rows: list[dict]) -> dict[str, float]:
    counts: dict[str, int] = {}
    for r in rows:
        for e in r["exceptions"]:
            counts[e[3]] = counts.get(e[3], 0) + 1
    total = sum(counts.values())
    return {a: c / total for a, c in counts.items()} if total else {}


def _lead(r: dict, tested: int, shares: dict[str, float], people: PeopleGraph) -> Lead | None:
    """See module docstring for the formula."""
    k, expected = int(r["k"]), max(float(r["expected"]), 1e-9)
    if k < MIN_EXCEPTIONS:
        return None
    p = min(1.0, chance(k, expected) * tested)
    if p >= SIGNIFICANT:
        return None
    exceptions = sorted(r["exceptions"], key=lambda e: (float(e[2]), e[1], e[0]), reverse=True)
    approvers: dict[str, int] = {}
    for e in exceptions:
        approvers[e[3]] = approvers.get(e[3], 0) + 1
    top, top_n = max(approvers.items(), key=lambda kv: (kv[1], kv[0]))
    tied = top_n / k - shares.get(top, 0.0) >= APPROVER_EXCESS
    extremity = min(1.0, math.log10(max(k / expected, 1.0)))
    score = strength(extremity, float(r["total"]), float(r["typical"] or 1.0), k) * (1 - p)
    if tied:
        score = min(1.0, score + APPROVER_BONUS)
    ids, hint = candidate_hints(people, r["supplier_id"], r["supplier_name"], {
        "approved the exceptions": [e[3] for e in exceptions], "prepared the exceptions": [e[4] for e in exceptions],
    })
    listed = "; ".join(f"{e[0]} {e[1]} {money(float(e[2]))} approved by {e[3]}" for e in exceptions[:10])
    summary = (
        f"{r['supplier_name']} ({r['supplier_id']}): {k} of its {r['n']} invoices in bands the system normally "
        f"approves were approved by a person, against {expected:.1f} expected from those bands' exception rates "
        f"(chance {p:.2g} after testing {tested} suppliers)"
        + (f"; {top_n} of them by {people.describe(top)}, who approves {shares.get(top, 0):.0%} of all such "
           f"exceptions" if tied else "")
        + f". Exceptions: {listed}. Person-approved goods invoices in such bands are often the ones without a "
        f"stores receipt; the order, goods receipt and correspondence of the requested invoice confirm or "
        f"clear that. {hint}"
    )
    return make_lead(
        PATTERN, [e[0] for e in exceptions], request_entry_id=exceptions[0][0],
        counterparties=[counterparty_label(r["supplier_id"], r["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING, strength=round(score, 4),
        innocent_checks=INNOCENT, summary=summary, subject=f"approver {top}" if tied else None,
        flagged_entry_ids=flags(r),
    )


def flags(r: dict) -> dict[str, str]:
    """Exception entry -> why it carries the signal (person-approved in a cell the system normally approves)."""
    exceptions = sorted(r["exceptions"], key=lambda e: (float(e[2]), e[1], e[0]), reverse=True)
    return {e[0]: f"approved by {e[3]} in a band the system normally approves ({e[5] or 'uncategorised'}, "
                  f"{money(float(e[2]))})" for e in exceptions}


def entry_flags(db, people: PeopleGraph) -> list[dict]:
    """Every exception entry of every supplier, also below the lead's significance test (task 21: a single exception
    is weak on its own, but an entry another finder flags too is worth a request). Each: entry_id, finder, target (the
    supplier label), reason. Ordered by supplier, then as `flags` orders them."""
    rows = query_rows(db, _sql(db, source_roles(db), [float(v) for v in people.limits()]))
    out = []
    for r in sorted(rows, key=lambda x: str(x["supplier_id"])):
        target = counterparty_label(r["supplier_id"], r["supplier_name"])
        out += [{"entry_id": e, "finder": PATTERN, "target": target, "reason": why} for e, why in flags(r).items()]
    return out


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + LEDGER_SIDES_REQUIRES + ["entries.approver_id"])
def find(db, people: PeopleGraph):
    """Person-approved invoices in bands the system normally approves, concentrated at a supplier."""
    roles = source_roles(db)
    notes = []
    limits = [float(v) for v in people.limits()]
    if not limits:
        notes.append(f"{PATTERN}: note — no approval limits in the authority matrix, so all amounts form one band")
    rows = query_rows(db, _sql(db, roles, limits))
    if not rows or not int(rows[0]["cells"]):
        return [], notes + [f"{PATTERN}: note — no source, category and amount band is overwhelmingly approved "
                            f"by the system (at least {SYSTEM_SHARE:.0%} of {CELL_MIN} or more entries), so there "
                            f"is no exception population"]
    shares = _approver_shares(rows)
    tested = sum(1 for r in rows if int(r["k"]) >= 1) or 1
    leads = sorted((lead for r in rows if (lead := _lead(r, tested, shares, people)) is not None),
                   key=lambda lead: (-lead.strength, lead.lead_id))
    if len(leads) > MAX_LEADS:
        notes.append(f"{PATTERN}: note — {len(leads) - MAX_LEADS} weaker lead(s) dropped (cap {MAX_LEADS})")
        leads = leads[:MAX_LEADS]
    return leads, notes
