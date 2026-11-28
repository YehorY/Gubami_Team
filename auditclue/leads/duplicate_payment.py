"""duplicate_payment: one invoice paid more than once, with no reversing entry.

Money flows are read from the ledger lines. The "cash" accounts are those that entries in the
inferred payment sources credit at least CASH_RATIO times as often as they debit them. For each
supplier-matched entry:
- a reversal is any entry that debits a cash account (a payment void, a refund received) - it is
  never counted as a payment, whatever source it is posted in;
- a payment is a payment-source entry that credits a cash account and is not a reversal.
SQL keeps only (supplier, amount) groups with two or more payments. A payment's invoice reference
is its linked invoice number, else its explicit invoice number, else a memo token that
`same_invoice` matches to one of the supplier's invoice numbers. In Python the payments of a group
are clustered into "same invoice" sets (see `_clusters`): payments whose references are related by
`same_invoice` form a family; a family linked to three or more distinct invoice entries is an
instalment series (C-7001, C-7001-2, C-7001-3 ...) and each invoice entry stays its own invoice,
while a family with one or two invoice entries is one invoice - the second invoice entry being the
invoice itself re-posted under a re-keyed number, which is how the duplicate is usually made. A
payment without any reference is never called a duplicate. A cluster with
k payments has k - 1 duplicates, less the reversals for that supplier and amount posted after its
first payment (any date). One lead per supplier. When no cash account can be identified the
finder adds a degraded note.
"""

import re

from auditclue.leads import (
    COUNTERPARTY_REQUIRES, LEDGER_SIDES_REQUIRES, candidate_hints, counterparty_cte, counterparty_label,
    finder, ids_literal, links_cte, make_lead, money, payments_health, query_rows, sides_cte, source_roles,
    sql_list,
    strength,
)
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PATTERN = "duplicate_payment"
CASH_RATIO = 5
SUFFIX_DIGITS = 2  # a re-key counter (-1, /2) may be this long even after a short number

PROVING = ["supplier_invoice", "ap_voucher", "payment_instruction", "payment_confirmation", "bank_statement",
           "vendor_master", "payee_setup", "account_holder", "entry_change_history"]
INNOCENT = [
    "Supplier refunded or credited the second payment outside the ledger window (check bank statement, credit note).",
    "The re-keyed invoice number is a genuine separate invoice for an identical amount (instalments, recurring fee).",
    "Second payment settled a different invoice and the memo was mis-keyed.",
    "Both payments went to the supplier's genuine bank account (compare payee on payment instructions).",
]


def _digit_runs(number: str) -> list[str]:
    return re.findall(r"[0-9]+", number)


def _letters(number: str) -> str:
    return re.sub(r"[^A-Z]", "", number)


def _is_subsequence(short: str, long_: str) -> bool:
    it = iter(long_)
    return all(ch in it for ch in short)


def same_invoice(a: str, b: str) -> bool:
    """True when two invoice references name the same invoice.

    Letters may be added, fused or separated, before or after the number, but not substituted: one
    reference's letters must appear in order inside the other's (INV-5001 ~ RINV-5001,
    IN915557 ~ IN915557R, A697258 ~ CR-A697258; RENT-JAN-2025 !~ RENT-FEB-2025, DN-1001A !~ DN-1001B).
    The digit runs must be equal, or the shorter list must be a prefix of the longer one with every
    added run either shorter than the main (longest) shared run or at most SUFFIX_DIGITS long - a
    numeric suffix after a separator (INV-1001-1, INV-1001/2, INV-4001-001, INV-5-1). Different digit
    sequences are different invoices: 2025-0001 !~ 2025-0002, RET-1001/1 !~ RET-1001/2,
    INV-1 !~ INV-10, INV-1001 !~ INV-10012, 2025-0001 !~ 2025. References without digits must be
    equal after dropping punctuation and case (RENT-JAN ~ rent jan).
    """
    a, b = (a or "").upper(), (b or "").upper()
    da, db = _digit_runs(a), _digit_runs(b)
    if not da or not db:
        alnum_a, alnum_b = re.sub(r"[^A-Z0-9]", "", a), re.sub(r"[^A-Z0-9]", "", b)
        return bool(alnum_a) and not da and not db and alnum_a == alnum_b
    la, lb = _letters(a), _letters(b)
    if not (_is_subsequence(la, lb) or _is_subsequence(lb, la)):
        return False
    if da == db:
        return True
    short, long_ = (da, db) if len(da) < len(db) else (db, da)
    if len(short) == len(long_) or long_[:len(short)] != short:
        return False
    main = max(len(run) for run in short)
    return all(len(run) < main or len(run) <= SUFFIX_DIGITS for run in long_[len(short):])


def _compatible(p: dict, q: dict) -> bool:
    if p["invoice_entry"] and q["invoice_entry"] and p["invoice_entry"] != q["invoice_entry"]:
        return False
    return same_invoice(p["ref"], q["ref"])


def _cash_accounts(db, roles) -> list[str]:
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}
SELECT toString(account) AS account, countIf(credit > 0) AS c, countIf(debit > 0) AS d
FROM ledger_lines
WHERE entry_number IN (SELECT entry_number FROM cp_entries WHERE source IN {sql_list(roles.payment_sources)})
GROUP BY account
HAVING c > 0 AND c >= {CASH_RATIO} * d""")
    return [row["account"] for row in rows]


def _sql(db, roles, cash: list[str]) -> str:
    pay = sql_list(roles.payment_sources)
    cash_literal = ids_literal(cash)
    return f"""
WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources, db)},
{sides_cte("SELECT entry_number FROM cp_entries", db)},
flows AS (
    SELECT c.entry_number AS entry_number, c.posting_date AS posting_date, c.amount AS amount,
           c.supplier_id AS supplier_id, c.supplier_name AS supplier_name,
           c.preparer_id AS preparer_id, c.approver_id AS approver_id, c.tokens AS tokens,
           if(l.invoice_no != '', l.invoice_no, c.inv) AS ref, l.invoice_entry AS invoice_entry,
           l.invoice_preparer AS invoice_preparer, l.invoice_approver AS invoice_approver,
           hasAny(s.debited, {cash_literal}) AS is_reversal,
           c.source IN {pay} AND hasAny(s.credited, {cash_literal}) AND NOT is_reversal AS is_payment
    FROM cp_entries AS c
    INNER JOIN sides AS s ON s.entry_number = c.entry_number
    LEFT JOIN cp_links AS l ON l.entry_number = c.entry_number
),
groups AS (
    SELECT supplier_id, amount FROM flows WHERE is_payment GROUP BY supplier_id, amount HAVING count() >= 2
),
picked AS (
    SELECT * FROM flows
    WHERE (is_payment OR is_reversal) AND (supplier_id, amount) IN (SELECT supplier_id, amount FROM groups)
)
SELECT entry_number, toString(posting_date) AS posting_date, toFloat64(amount) AS amount,
       supplier_id, supplier_name, preparer_id, approver_id, ref, tokens, invoice_entry,
       invoice_preparer, invoice_approver, is_reversal, is_payment,
       (SELECT medianExact(toFloat64(amount)) FROM cp_entries WHERE source IN {pay}) AS typical_amount
FROM picked
ORDER BY supplier_id, amount, posting_date, entry_number
"""


def _invoice_numbers(db, roles, supplier_ids: set[str]) -> dict[str, list[str]]:
    """Invoice document numbers of the given suppliers (only those whose payments lack a reference)."""
    if not supplier_ids:
        return {}
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}
SELECT supplier_id, groupUniqArray(document_number) AS numbers
FROM cp_entries
WHERE source IN {sql_list(roles.invoice_sources)} AND document_number != ''
  AND supplier_id IN {sql_list(sorted(supplier_ids))}
GROUP BY supplier_id""")
    return {row["supplier_id"]: row["numbers"] for row in rows}


def _resolve_ref(row: dict, numbers: list[str]) -> str:
    """The payment's reference, falling back to a memo token resembling one of the supplier's invoices."""
    if row["ref"]:
        return row["ref"]
    for token in row["tokens"]:
        if any(same_invoice(token, number) for number in numbers):
            return token
    return ""


def _families(payments: list[dict]) -> list[list[dict]]:
    """Connected components of payments with a reference under `same_invoice` (transitive)."""
    families: list[list[dict]] = []
    for p in payments:
        if not p["ref"]:
            continue
        joined = [f for f in families if any(same_invoice(p["ref"], q["ref"]) for q in f)]
        families = [f for f in families if not any(f is j for j in joined)] + [[p] + [q for f in joined for q in f]]
    return families


def _is_series(family: list[dict]) -> bool:
    """Three or more invoice entries whose numbers extend one base number by distinct numeric
    suffixes (C-7001, C-7001-2, C-7001-3). A letter-only variant (A720787R) in the family means
    re-keying, not an instalment plan."""
    linked = {p["invoice_entry"]: p["ref"] for p in family if p["invoice_entry"]}
    if len(linked) < 3:
        return False
    refs = list(linked.values())
    base = min(refs, key=lambda r: len(_digit_runs(r.upper())))
    base_digits = _digit_runs(base.upper())
    suffixes = [tuple(_digit_runs(r.upper())) for r in refs if r != base]
    if any(len(d) <= len(base_digits) for d in suffixes):  # same digits as the base: a letter re-key
        return False
    return len(set(suffixes)) == len(suffixes)


def _clusters(payments: list[dict]) -> list[list[dict]]:
    """Same-invoice clusters of one (supplier, amount) group.

    A family of related numbers linked to three or more distinct invoice entries whose numbers
    extend one base by distinct numeric suffixes is a series (contract instalments C-7001,
    C-7001-2, C-7001-3 ...; see `_is_series`): each invoice entry is its own invoice,
    and a payment without an invoice entry joins the first cluster it is compatible with. A family
    with at most two invoice entries is one invoice - possibly itself posted twice under a re-keyed
    number, which is the duplicate scheme, not an instalment plan.
    """
    clusters: list[list[dict]] = []
    for family in _families(sorted(payments, key=lambda q: q["posting_date"])):
        family.sort(key=lambda q: q["posting_date"])
        if not _is_series(family):
            clusters.append(family)
            continue
        parts: list[list[dict]] = []
        for p in family:
            home = next((c for c in parts if all(_compatible(p, q) for q in c)), None)
            if home is None:
                parts.append([p])
            else:
                home.append(p)
        clusters.extend(parts)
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
    reposted = sum(1 for c in clusters if len({p["invoice_entry"] for p in c["payments"] if p["invoice_entry"]}) > 1)
    summary = (
        f"{first['supplier_name']} ({first['supplier_id']}): {count} unreversed duplicate payment(s) "
        f"across {len(clusters)} invoice(s), total {money(total)}"
        f"{' (invoice numbers re-keyed between payments)' if rekeyed else ''}"
        f"{f'; in {reposted} case(s) the invoice itself was also posted twice' if reposted else ''}. "
        f"{listed}. {hint}"
    )
    biggest = max(clusters, key=lambda c: c["duplicates"] * c["amount"])
    invoice_entries = list(dict.fromkeys(p["invoice_entry"] for p in biggest["payments"] if p["invoice_entry"]))
    invoice_entry = invoice_entries[-1] if invoice_entries else None  # the re-posted invoice if any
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
    cash = _cash_accounts(db, roles)
    if not cash:
        return [], [f"{PATTERN}: degraded — no cash account found (none is credited by payment entries "
                    f"at least {CASH_RATIO}x as often as debited), so payments and reversals cannot be told apart"]
    groups: dict[tuple[str, float], list[dict]] = {}
    rows = query_rows(db, _sql(db, roles, cash))
    numbers = _invoice_numbers(db, roles, {r["supplier_id"] for r in rows if not r["ref"]})
    for row in rows:
        row["ref"] = _resolve_ref(row, numbers.get(row["supplier_id"], []))
        groups.setdefault((row["supplier_id"], row["amount"]), []).append(row)
    by_supplier: dict[str, list[dict]] = {}
    typical = 0.0
    for (supplier_id, _), rows in groups.items():
        typical = float(rows[0]["typical_amount"])
        by_supplier.setdefault(supplier_id, []).extend(_duplicates(rows))
    return [_lead(clusters, typical, people) for clusters in by_supplier.values() if clusters]
