"""duplicate_payment: one invoice paid more than once, with no reversing entry.

Payments are grouped by (supplier, invoice-number core, amount). The core is the longest digit
run of the memo's invoice number, so a re-keyed number such as INV-1001-1, INV-1001/2 or
R-INV-1001 counts as the same invoice as INV-1001 (an altered number is how a duplicate gets
past an exact-match duplicate check). A group with n payments has n - 1 duplicates, less any
reversing entry: a later entry for the same supplier, core and amount that debits an account
the payments credited (a refund or a payment reversal). One lead per supplier.
"""

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, INVOICE_SOURCES, PAYMENT_SOURCES, candidate_hints, counterparty_cte,
    counterparty_label, finder, make_lead, money, query_rows, sql_list, strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "duplicate_payment"

PROVING = ["supplier_invoice", "ap_voucher", "payment_instruction", "payment_confirmation", "bank_statement",
           "vendor_master", "payee_setup", "account_holder", "entry_change_history"]
INNOCENT = [
    "Supplier refunded or credited the second payment outside the ledger window (check bank statement, credit note).",
    "The re-keyed invoice number is a genuine separate invoice for an identical amount (instalments, recurring fee).",
    "Second payment settled a different invoice and the memo was mis-keyed.",
    "Both payments went to the supplier's genuine bank account (compare payee on payment instructions).",
]


def _sql(db) -> str:
    return f"""
WITH {counterparty_cte(db)},
sides AS (
    SELECT entry_number,
           groupUniqArrayIf(toString(account), credit > 0) AS credited,
           groupUniqArrayIf(toString(account), debit > 0) AS debited
    FROM ledger_lines
    WHERE entry_number IN (SELECT entry_number FROM cp_entries WHERE inv != '')
    GROUP BY entry_number
),
pay AS (
    SELECT p.*, s.credited AS credited
    FROM cp_entries AS p INNER JOIN sides AS s ON s.entry_number = p.entry_number
    WHERE p.source IN {sql_list(PAYMENT_SOURCES)} AND p.inv != ''
),
groups AS (
    SELECT supplier_id, inv_core, amount, any(supplier_name) AS supplier_name, count() AS n,
           arraySort(x -> tupleElement(x, 2), groupArray((entry_number, posting_date, inv))) AS payments,
           tupleElement(payments[2], 2) AS second_date,
           arrayDistinct(flatten(groupArray(credited))) AS credited,
           groupUniqArray(preparer_id) AS preparers, groupUniqArray(approver_id) AS approvers
    FROM pay GROUP BY supplier_id, inv_core, amount HAVING n >= 2
),
reversals AS (
    SELECT g.supplier_id AS supplier_id, g.inv_core AS inv_core, g.amount AS amount,
           groupUniqArray(c.entry_number) AS reversal_entries
    FROM groups AS g
    INNER JOIN cp_entries AS c ON c.supplier_id = g.supplier_id AND c.inv_core = g.inv_core AND c.amount = g.amount
    INNER JOIN sides AS s ON s.entry_number = c.entry_number
    WHERE c.posting_date >= g.second_date
      AND NOT has(arrayMap(x -> tupleElement(x, 1), g.payments), c.entry_number)
      AND hasAny(s.debited, g.credited)
    GROUP BY g.supplier_id, g.inv_core, g.amount
),
invoices AS (
    SELECT supplier_id, inv_core, groupArray(entry_number) AS invoice_entries,
           groupUniqArray(preparer_id) AS invoice_preparers, groupUniqArray(approver_id) AS invoice_approvers
    FROM cp_entries
    WHERE source IN {sql_list(INVOICE_SOURCES)} AND inv != ''
      AND (supplier_id, inv_core) IN (SELECT supplier_id, inv_core FROM groups)
    GROUP BY supplier_id, inv_core
)
SELECT g.supplier_id AS supplier_id, g.supplier_name AS supplier_name, g.inv_core AS inv_core,
       toFloat64(g.amount) AS amount, g.n AS n, length(r.reversal_entries) AS reversed,
       g.payments AS payments, i.invoice_entries AS invoice_entries,
       g.preparers AS preparers, g.approvers AS approvers,
       i.invoice_preparers AS invoice_preparers, i.invoice_approvers AS invoice_approvers,
       (SELECT medianExact(toFloat64(amount)) FROM pay) AS typical_amount
FROM groups AS g
LEFT JOIN reversals AS r ON r.supplier_id = g.supplier_id AND r.inv_core = g.inv_core AND r.amount = g.amount
LEFT JOIN invoices AS i ON i.supplier_id = g.supplier_id AND i.inv_core = g.inv_core
WHERE g.n - 1 - length(r.reversal_entries) > 0
ORDER BY supplier_id, inv_core, amount
"""


def _lead(rows: list[dict], people: PeopleGraph) -> Lead:
    """extremity = 1.0 if any duplicate used a re-keyed invoice number, else 0.8;
    money = total of unreversed duplicate payments; count = unreversed duplicate payments."""
    first = rows[0]
    duplicates = [int(r["n"]) - 1 - int(r["reversed"]) for r in rows]
    total = sum(d * float(r["amount"]) for d, r in zip(duplicates, rows))
    rekeyed = any(len({p[2] for p in r["payments"]}) > 1 for r in rows)
    ids, hint = candidate_hints(people, first["supplier_id"], first["supplier_name"], {
        "prepared the payments": [p for r in rows for p in r["preparers"]],
        "approved the payments": [p for r in rows for p in r["approvers"]],
        "prepared the invoices": [p for r in rows for p in r["invoice_preparers"]],
        "approved the invoices": [p for r in rows for p in r["invoice_approvers"]],
    })
    listed = "; ".join(
        f"{money(float(r['amount']))} paid {r['n']}x as "
        + ", ".join(f"{p[0]} ({p[1]}, inv {p[2]})" for p in r["payments"])
        + (f", {r['reversed']} reversed" if int(r["reversed"]) else "")
        for r in rows
    )
    summary = (
        f"{first['supplier_name']} ({first['supplier_id']}): {sum(duplicates)} unreversed duplicate payment(s) "
        f"across {len(rows)} invoice(s), total {money(total)}"
        f"{' (invoice numbers re-keyed between payments)' if rekeyed else ''}. {listed}. {hint}"
    )
    entry_ids = []
    for r in rows:
        entry_ids += list(r["invoice_entries"] or []) + [p[0] for p in r["payments"]]
    return make_lead(
        PATTERN, entry_ids,
        counterparties=[counterparty_label(first["supplier_id"], first["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        strength=strength(1.0 if rekeyed else 0.8, total, float(first["typical_amount"]), sum(duplicates)),
        innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + [
    "ledger_lines.entry_number", "ledger_lines.account", "ledger_lines.debit", "ledger_lines.credit",
])
def find(db, people: PeopleGraph) -> list[Lead]:
    """Same counterparty and amount paid more than once for one invoice number, not reversed."""
    by_supplier: dict[str, list[dict]] = {}
    for row in query_rows(db, _sql(db)):
        by_supplier.setdefault(row["supplier_id"], []).append(row)
    return [_lead(rows, people) for rows in by_supplier.values()]
