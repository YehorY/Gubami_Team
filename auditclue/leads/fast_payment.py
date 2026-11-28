"""fast_payment: supplier invoices paid much faster than usual.

A payment ("... inv <number>" in the memo, payment source) is matched to the invoice entry of
the same supplier whose document number is <number>. Its gap (payment date - invoice date) is
flagged when it is below FAST_RATIO times both the supplier's median gap and the company's
median gap. A supplier that is always paid quickly therefore never trips the finder; one
payment rushed through for a normally slow-paid supplier does. One lead per supplier.

Scoring discounts suppliers with many payments: with the company-wide fast rate r, a supplier
with n payments is expected to have r * n fast ones by chance; the Poisson chance of seeing at
least the observed number lowers the extremity.
"""

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, INVOICE_SOURCES, PAYMENT_SOURCES, candidate_hints, chance, counterparty_cte,
    counterparty_label, finder, make_lead, money, query_rows, sql_list, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "fast_payment"
FAST_RATIO = 0.25

PROVING = ["supplier_invoice", "purchase_order", "goods_receipt", "ap_voucher", "payment_instruction",
           "supplier_contract_file", "vendor_master", "entry_change_history"]
INNOCENT = [
    "Contract or invoice grants an early-payment discount or shorter terms for this purchase.",
    "Invoice was received and approved before it was posted (posting date later than invoice date).",
    "Payment was a scheduled prepayment, deposit or urgent supply agreed in writing.",
    "Goods receipt confirms delivery before the payment date.",
]


def _sql(db) -> str:
    return f"""
WITH {counterparty_cte(db)},
inv AS (
    SELECT supplier_id, document_number AS invoice_no, min(posting_date) AS invoice_date,
           argMin(entry_number, posting_date) AS invoice_entry,
           argMin(preparer_id, posting_date) AS invoice_preparer,
           argMin(approver_id, posting_date) AS invoice_approver
    FROM cp_entries
    WHERE source IN {sql_list(INVOICE_SOURCES)} AND document_number != ''
    GROUP BY supplier_id, document_number
),
pay AS (
    SELECT p.entry_number AS entry_number, p.posting_date AS posting_date, toFloat64(p.amount) AS amount,
           p.supplier_id AS supplier_id, p.supplier_name AS supplier_name,
           p.preparer_id AS preparer_id, p.approver_id AS approver_id,
           i.invoice_entry AS invoice_entry, i.invoice_preparer AS invoice_preparer,
           i.invoice_approver AS invoice_approver,
           dateDiff('day', i.invoice_date, p.posting_date) AS gap
    FROM cp_entries AS p
    INNER JOIN inv AS i ON i.supplier_id = p.supplier_id AND i.invoice_no = p.inv
    WHERE p.source IN {sql_list(PAYMENT_SOURCES)} AND p.inv != '' AND gap >= 0
),
supplier_stats AS (
    SELECT supplier_id, medianExact(gap) AS supplier_median, count() AS supplier_payments
    FROM pay GROUP BY supplier_id
),
company AS (
    SELECT medianExact(gap) AS company_median, medianExact(amount) AS typical_amount,
           count() AS company_payments
    FROM pay
)
SELECT p.supplier_id AS supplier_id, any(p.supplier_name) AS supplier_name,
       any(s.supplier_median) AS supplier_median, any(s.supplier_payments) AS supplier_payments,
       any(c.company_median) AS company_median, any(c.typical_amount) AS typical_amount,
       any(c.company_payments) AS company_payments,
       {FAST_RATIO} * least(any(s.supplier_median), any(c.company_median)) AS threshold,
       arraySort(x -> tupleElement(x, 3),
                 groupArray((p.invoice_entry, p.entry_number, p.gap, p.amount, p.posting_date))) AS hits,
       groupUniqArray(p.preparer_id) AS payment_preparers, groupUniqArray(p.approver_id) AS payment_approvers,
       groupUniqArray(p.invoice_preparer) AS invoice_preparers,
       groupUniqArray(p.invoice_approver) AS invoice_approvers
FROM pay AS p
INNER JOIN supplier_stats AS s ON s.supplier_id = p.supplier_id
CROSS JOIN company AS c
WHERE p.gap < {FAST_RATIO} * least(s.supplier_median, c.company_median)
GROUP BY p.supplier_id
"""


def _lead(row: dict, people: PeopleGraph, fast_rate: float) -> Lead:
    """extremity = 0.5 * (1 - fastest gap / threshold)
                 + 0.5 * (1 - chance(fast count, fast_rate * supplier payments));
    money = total fast-paid; count = fast payments."""
    hits = row["hits"]
    threshold = float(row["threshold"])
    total = sum(float(h[3]) for h in hits)
    by_chance = chance(len(hits), fast_rate * int(row["supplier_payments"]))
    extremity = 0.5 * (1 - min(float(h[2]) for h in hits) / threshold) + 0.5 * (1 - by_chance)
    ids, hint = candidate_hints(people, row["supplier_id"], row["supplier_name"], {
        "prepared the invoice": row["invoice_preparers"], "approved the invoice": row["invoice_approvers"],
        "prepared the payment": row["payment_preparers"], "approved the payment": row["payment_approvers"],
    })
    listed = "; ".join(f"{h[0]} -> {h[1]} paid {h[4]} after {h[2]} day(s), {money(float(h[3]))}" for h in hits)
    summary = (
        f"{row['supplier_name']} ({row['supplier_id']}): {len(hits)} of {row['supplier_payments']} invoice "
        f"payments made much faster than usual (median gap {float(row['supplier_median']):g} days for this "
        f"supplier, {float(row['company_median']):g} days company-wide; flagged below {threshold:g} days), "
        f"total {money(total)} (chance of this many at the company-wide fast rate: {by_chance:.0%}). Invoice -> payment entries: {listed}. {hint}"
    )
    entry_ids = [e for h in hits for e in (h[0], h[1])]
    return make_lead(
        PATTERN, entry_ids,
        counterparties=[counterparty_label(row["supplier_id"], row["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        strength=strength(extremity, total, float(row["typical_amount"]), len(hits)),
        innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES)
def find(db, people: PeopleGraph) -> list[Lead]:
    """Supplier invoices paid much faster than that supplier's and the company's median."""
    rows = query_rows(db, _sql(db))
    if not rows:
        return []
    fast_rate = sum(len(row["hits"]) for row in rows) / int(rows[0]["company_payments"])
    return [_lead(row, people, fast_rate) for row in rows]
