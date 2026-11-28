"""duplicate_payment: one invoice paid more than once, with no reversing entry.

Money flows are read from the ledger lines. The "cash" accounts are those that entries in the
inferred payment sources credit at least CASH_RATIO times as often as they debit them. For each
supplier-matched entry:
- a reversal is any entry that debits a cash account (a payment void, a refund received) - it is
  never counted as a payment, whatever source it is posted in;
- a payment is a payment-source entry that credits a cash account and is not a reversal.
SQL keeps only (supplier, amount) groups with two or more payments. In Python the payments of a
group are clustered into "same invoice" sets by `same_invoice` (exact number, or the same number
re-keyed with an added letter, prefix, `/n` or `-n`; different digit sequences are different
invoices, and a payment without an invoice reference is never called a duplicate). A cluster with
k payments has k - 1 duplicates, less the reversals for that supplier and amount posted after its
first payment (any date). One lead per supplier.
"""

import re

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, LEDGER_SIDES_REQUIRES, candidate_hints, counterparty_cte, counterparty_label,
    finder, links_cte, make_lead, money, payments_health, query_rows, sides_cte, source_roles, sql_list,
    strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "duplicate_payment"
CASH_RATIO = 5
REKEY_DIGITS = 2  # an added digit run of at most this length ("/2", "-1") is a re-key, not a new number

PROVING = ["supplier_invoice", "ap_voucher", "payment_instruction", "payment_confirmation", "bank_statement",
           "vendor_master", "payee_setup", "account_holder", "entry_change_history"]
INNOCENT = [
    "Supplier refunded or credited the second payment outside the ledger window (check bank statement, credit note).",
    "The re-keyed invoice number is a genuine separate invoice for an identical amount (instalments, recurring fee).",
    "Second payment settled a different invoice and the memo was mis-keyed.",
    "Both payments went to the supplier's genuine bank account (compare payee on payment instructions).",
]


def _runs(number: str) -> list[str]:
    return re.findall(r"[A-Z]+|[0-9]+", number.upper())


def same_invoice(a: str, b: str) -> bool:
    """True when two invoice references name the same invoice.

    Equal after dropping punctuation, or the shorter's letter/digit runs appear contiguously in the
    longer's, sharing its longest digit run, with only letter runs or short digit runs
    (<= REKEY_DIGITS digits) added around them: INV-1001 ~ INV-1001-1 ~ INV-1001/2 ~ R-INV-1001 ~
    INV-1001R, but 2025-0001 !~ 2025-0002 and INV-1001 !~ INV-10012.
    """
    ra, rb = _runs(a), _runs(b)
    if not ra or not rb:
        return False
    if ra == rb:
        return True
    short, long_ = (ra, rb) if len(ra) < len(rb) else (rb, ra)
    if len(short) == len(long_) or not any(r.isdigit() for r in short):
        return False
    for start in range(len(long_) - len(short) + 1):
        if long_[start:start + len(short)] == short:
            extra = long_[:start] + long_[start + len(short):]
            if all(r.isalpha() or len(r) <= REKEY_DIGITS for r in extra):
                return True
    return False


def _sql(db, roles) -> str:
    pay = sql_list(roles.payment_sources)
    return f"""
WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources, db)},
{sides_cte("SELECT entry_number FROM cp_entries", db)},
cash AS (
    SELECT groupArray(account) AS accounts
    FROM (
        SELECT toString(account) AS account, countIf(credit > 0) AS c, countIf(debit > 0) AS d
        FROM ledger_lines
        WHERE entry_number IN (SELECT entry_number FROM cp_entries WHERE source IN {pay})
        GROUP BY account
        HAVING c > 0 AND c >= {CASH_RATIO} * d
    )
),
flows AS (
    SELECT c.entry_number AS entry_number, c.posting_date AS posting_date, c.amount AS amount,
           c.supplier_id AS supplier_id, c.supplier_name AS supplier_name,
           c.preparer_id AS preparer_id, c.approver_id AS approver_id,
           if(l.invoice_no != '', l.invoice_no, c.inv) AS ref, l.invoice_entry AS invoice_entry,
           l.invoice_preparer AS invoice_preparer, l.invoice_approver AS invoice_approver,
           hasAny(s.debited, (SELECT accounts FROM cash)) AS is_reversal,
           c.source IN {pay} AND hasAny(s.credited, (SELECT accounts FROM cash)) AND NOT is_reversal AS is_payment
    FROM cp_entries AS c
    INNER JOIN sides AS s ON s.entry_number = c.entry_number
    LEFT JOIN cp_links AS l ON l.entry_number = c.entry_number
),
groups AS (
    SELECT supplier_id, amount FROM flows WHERE is_payment GROUP BY supplier_id, amount HAVING count() >= 2
)
SELECT entry_number, toString(posting_date) AS posting_date, toFloat64(amount) AS amount,
       supplier_id, supplier_name, preparer_id, approver_id, ref, invoice_entry,
       invoice_preparer, invoice_approver, is_reversal, is_payment,
       (SELECT medianExact(toFloat64(amount)) FROM flows WHERE is_payment) AS typical_amount
FROM flows
WHERE (is_payment OR is_reversal) AND (supplier_id, amount) IN (SELECT supplier_id, amount FROM groups)
ORDER BY supplier_id, amount, posting_date, entry_number
"""


def _clusters(payments: list[dict]) -> list[list[dict]]:
    """Group payments with a reference into same-invoice clusters (transitively)."""
    clusters: list[list[dict]] = []
    for p in payments:
        if not p["ref"]:
            continue
        joined = [c for c in clusters if any(same_invoice(p["ref"], q["ref"]) for q in c)]
        merged = [p] + [q for c in joined for q in c]
        clusters = [c for c in clusters if c not in joined] + [sorted(merged, key=lambda q: q["posting_date"])]
    return clusters


def _duplicates(rows: list[dict]) -> list[dict]:
    """Unreversed duplicate clusters for one (supplier, amount) group."""
    payments = [r for r in rows if r["is_payment"]]
    reversals = sorted((r for r in rows if r["is_reversal"]), key=lambda r: r["posting_date"])
    found = []
    for cluster in _clusters(payments):
        if len(cluster) < 2:
            continue
        first = cluster[0]["posting_date"]
        used = [r for r in reversals if r["posting_date"] >= first
                and (not r["ref"] or any(same_invoice(r["ref"], p["ref"]) for p in cluster))]
        used = used[:len(cluster) - 1]
        reversals = [r for r in reversals if r not in used]
        net = len(cluster) - 1 - len(used)
        if net > 0:
            found.append({"payments": cluster, "duplicates": net, "reversed": len(used),
                          "amount": float(cluster[0]["amount"])})
    return found


def _lead(clusters: list[dict], typical: float, people: PeopleGraph) -> Lead:
    """extremity = 1.0 if any duplicate used a re-keyed invoice number, else 0.8;
    money = total of unreversed duplicate payments; count = unreversed duplicate payments."""
    first = clusters[0]["payments"][0]
    total = sum(c["duplicates"] * c["amount"] for c in clusters)
    count = sum(c["duplicates"] for c in clusters)
    rekeyed = any(len({p["ref"] for p in c["payments"]}) > 1 for c in clusters)
    pays = [p for c in clusters for p in c["payments"]]
    ids, hint = candidate_hints(people, first["supplier_id"], first["supplier_name"], {
        "prepared the payments": [p["preparer_id"] for p in pays],
        "approved the payments": [p["approver_id"] for p in pays],
        "prepared the invoices": [p["invoice_preparer"] for p in pays],
        "approved the invoices": [p["invoice_approver"] for p in pays],
    })
    listed = "; ".join(
        f"{money(c['amount'])} paid {len(c['payments'])}x as "
        + ", ".join(f"{p['entry_number']} ({p['posting_date']}, inv {p['ref']})" for p in c["payments"])
        + (f", {c['reversed']} reversed" if c["reversed"] else "")
        for c in clusters
    )
    summary = (
        f"{first['supplier_name']} ({first['supplier_id']}): {count} unreversed duplicate payment(s) "
        f"across {len(clusters)} invoice(s), total {money(total)}"
        f"{' (invoice numbers re-keyed between payments)' if rekeyed else ''}. {listed}. {hint}"
    )
    biggest = max(clusters, key=lambda c: c["duplicates"] * c["amount"])
    invoice_entry = next((p["invoice_entry"] for p in biggest["payments"] if p["invoice_entry"]), None)
    request = invoice_entry or biggest["payments"][1]["entry_number"]
    entry_ids = []
    for c in clusters:
        entry_ids += [p["invoice_entry"] for p in c["payments"]] + [p["entry_number"] for p in c["payments"]]
    return make_lead(
        PATTERN, entry_ids, request_entry_id=request,
        counterparties=[counterparty_label(first["supplier_id"], first["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        strength=strength(1.0 if rekeyed else 0.8, total, typical, count),
        innocent_checks=INNOCENT, summary=summary,
    )


@finder(PATTERN, requires=COUNTERPARTY_REQUIRES + LEDGER_SIDES_REQUIRES, health=payments_health)
def find(db, people: PeopleGraph) -> list[Lead]:
    """Same counterparty and amount paid more than once for one invoice, not reversed."""
    roles = source_roles(db)
    if not roles.payment_sources:
        return []
    groups: dict[tuple[str, float], list[dict]] = {}
    for row in query_rows(db, _sql(db, roles)):
        groups.setdefault((row["supplier_id"], row["amount"]), []).append(row)
    by_supplier: dict[str, list[dict]] = {}
    typical = 0.0
    for (supplier_id, _), rows in groups.items():
        typical = float(rows[0]["typical_amount"])
        by_supplier.setdefault(supplier_id, []).extend(_duplicates(rows))
    return [_lead(clusters, typical, people) for clusters in by_supplier.values() if clusters]
