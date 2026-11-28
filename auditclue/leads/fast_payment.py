"""fast_payment: supplier invoices paid much faster than usual.

A payment (an entry in an inferred payment source) is linked to the invoice entry of the same
supplier whose document number its memo references (see `links_cte`). Its gap (payment date -
invoice date) is flagged when it is below FAST_RATIO times both the supplier's median gap and the
company's median gap. A supplier that is always paid quickly therefore never trips the finder; one
payment rushed through for a normally slow-paid supplier does. One lead per supplier.

Scoring: strength = strength(1 - fastest gap / threshold, total, typical, k) * (1 - by_chance),
where by_chance = chance(k, r * n) is the Poisson chance that a supplier with n payments has at
least k fast ones at the company-wide fast rate r - so a pattern likely to occur anyway cannot
score high. A single fast payment is weak evidence on its own: unless there is an independent free
signal (a disclosure naming the supplier, or a supplier first seen after the first sixth of the
ledger period) its strength is capped at SINGLE_CAP.
"""

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, candidate_hints, chance, counterparty_cte, counterparty_label, finder, links_cte,
    make_lead, money, payments_health, query_rows, source_roles, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "fast_payment"
FAST_RATIO = 0.25
SINGLE_CAP = 0.3

PROVING = ["supplier_invoice", "purchase_order", "goods_receipt", "ap_voucher", "payment_instruction",
           "supplier_contract_file", "vendor_master", "entry_change_history"]
INNOCENT = [
    "Contract or invoice grants an early-payment discount or shorter terms for this purchase.",
    "Invoice was received and approved before it was posted (posting date later than invoice date).",
    "Payment was a scheduled prepayment, deposit or urgent supply agreed in writing.",
    "Goods receipt confirms delivery before the payment date.",
]


def _sql(db, roles) -> str:
    return f"""
WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources, db)},
pay AS (
    SELECT p.entry_number AS entry_number, p.posting_date AS posting_date, toFloat64(p.amount) AS amount,
           p.supplier_id AS supplier_id, p.supplier_name AS supplier_name,
           p.preparer_id AS preparer_id, p.approver_id AS approver_id,
           l.invoice_entry AS invoice_entry, l.invoice_preparer AS invoice_preparer,
           l.invoice_approver AS invoice_approver,
           dateDiff('day', l.invoice_date, p.posting_date) AS gap
    FROM cp_entries AS p
    INNER JOIN cp_links AS l ON l.entry_number = p.entry_number
),
supplier_stats AS (
    SELECT supplier_id, medianExact(gap) AS supplier_median, count() AS supplier_payments
    FROM pay GROUP BY supplier_id
),
company AS (
    SELECT medianExact(gap) AS company_median, medianExact(amount) AS typical_amount,
           count() AS company_payments
    FROM pay
),
first_seen AS (SELECT supplier_id, min(posting_date) AS first_date FROM cp_entries GROUP BY supplier_id),
period AS (
    SELECT min(posting_date) AS start, dateDiff('day', min(posting_date), max(posting_date)) + 1 AS span
    FROM entries
)
SELECT p.supplier_id AS supplier_id, min(p.supplier_name) AS supplier_name,
       any(s.supplier_median) AS supplier_median, any(s.supplier_payments) AS supplier_payments,
       any(c.company_median) AS company_median, any(c.typical_amount) AS typical_amount,
       any(c.company_payments) AS company_payments,
       {FAST_RATIO} * least(any(s.supplier_median), any(c.company_median)) AS threshold,
       dateDiff('day', any(pd.start), any(f.first_date)) * 6 > any(pd.span) AS new_supplier,
       arraySort(x -> (tupleElement(x, 3), -tupleElement(x, 4), tupleElement(x, 2), tupleElement(x, 1)),
                 groupArray((p.invoice_entry, p.entry_number, p.gap, p.amount, p.posting_date))) AS hits,
       arraySort(groupUniqArray(p.preparer_id)) AS payment_preparers,
       arraySort(groupUniqArray(p.approver_id)) AS payment_approvers,
       arraySort(groupUniqArray(p.invoice_preparer)) AS invoice_preparers,
       arraySort(groupUniqArray(p.invoice_approver)) AS invoice_approvers
FROM pay AS p
INNER JOIN supplier_stats AS s ON s.supplier_id = p.supplier_id
INNER JOIN first_seen AS f ON f.supplier_id = p.supplier_id
CROSS JOIN company AS c
CROSS JOIN period AS pd
WHERE p.gap >= 0 AND p.gap < {FAST_RATIO} * least(s.supplier_median, c.company_median)
GROUP BY p.supplier_id
"""


def _lead(row: dict, people: PeopleGraph, fast_rate: float) -> Lead:
    """strength(1 - fastest gap / threshold, total fast-paid, typical, fast count) * (1 - by_chance),
    capped at SINGLE_CAP for a single fast payment without a disclosure or a newly seen supplier."""
    hits = row["hits"]
    threshold = float(row["threshold"])
    total = sum(float(h[3]) for h in hits)
    by_chance = chance(len(hits), fast_rate * int(row["supplier_payments"]))
    extremity = 1 - min(float(h[2]) for h in hits) / threshold
    ids, hint = candidate_hints(people, row["supplier_id"], row["supplier_name"], {
        "prepared the invoice": row["invoice_preparers"], "approved the invoice": row["invoice_approvers"],
        "prepared the payment": row["payment_preparers"], "approved the payment": row["payment_approvers"],
    })
    disclosed = bool(people.disclosures_on_supplier(row["supplier_id"], row["supplier_name"]))
    corroborated = len(hits) >= 2 or disclosed or bool(row["new_supplier"])
    score = strength(extremity, total, float(row["typical_amount"]), len(hits)) * (1 - by_chance)
    if not corroborated:
        score = min(score, SINGLE_CAP)
    signals = [s for s, on in (("an employee disclosed an interest in this supplier", disclosed),
                               ("the supplier first appears late in the period", bool(row["new_supplier"])))
               if on]
    listed = "; ".join(f"{h[0]} -> {h[1]} paid {h[4]} after {h[2]} day(s), {money(float(h[3]))}" for h in hits)
    summary = (
        f"{row['supplier_name']} ({row['supplier_id']}): {len(hits)} of {row['supplier_payments']} invoice "
        f"payments made much faster than usual (median gap {float(row['supplier_median']):g} days for this "
        f"supplier, {float(row['company_median']):g} days company-wide; flagged below {threshold:g} days), "
        f"total {money(total)} (chance of this many at the company-wide fast rate: {by_chance:.0%})"
        f"{'; other signals: ' + ', '.join(signals) if signals else ''}"
        f"{'; a single fast payment with no other signal, so weak' if not corroborated else ''}. "
        f"Invoice -> payment entries: {listed}. {hint}"
    )
    entry_ids = [e for h in hits for e in (h[0], h[1])]
    return make_lead(
        PATTERN, entry_ids,
        counterparties=[counterparty_label(row["supplier_id"], row["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        request_entry_id=hits[0][0], strength=round(score, 4),
        innocent_checks=INNOCENT, summary=summary, flagged_entry_ids=flags(row),
    )


def flags(row: dict) -> dict[str, str]:
    """Invoice entry -> why it carries the signal: the invoice whose payment was fast (its payment entry is named in
    the reason, not flagged itself)."""
    supplier = float(row["supplier_median"])
    return {h[0]: f"paid by {h[1]} {h[2]} day(s) after the invoice (median {supplier:g} days for this supplier)"
            for h in row["hits"]}


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES, health=payments_health)
def find(db, people: PeopleGraph) -> list[Lead]:
    """Supplier invoices paid much faster than that supplier's and the company's median."""
    roles = source_roles(db)
    if not roles.payment_sources:
        return []
    rows = query_rows(db, _sql(db, roles))
    if not rows:
        return []
    fast_rate = sum(len(row["hits"]) for row in rows) / int(rows[0]["company_payments"])
    return [_lead(row, people, fast_rate) for row in rows]
