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
MIN_FALLBACK_DAYS = 30
SEQ_MIN_INVOICES = 3
SEQ_SHARE = 0.8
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


def near_variant(a: str, b: str) -> str | None:
    """'transposed' when two references are identical except two ADJACENT digits swapped
    (TX-36184 / TX-36148), 'digit' when exactly one digit differs and the number it belongs to changes
    by at least 10 (so consecutive or nearby numbering - INV-1063 / INV-1064 - never matches),
    otherwise None. Letters and punctuation must be identical. On its own this is not enough: the
    finder also requires the same supplier, the same amount and close dates (`close_days`)."""
    a, b = (a or "").upper(), (b or "").upper()
    if len(a) != len(b) or a == b:
        return None
    diffs = [i for i in range(len(a)) if a[i] != b[i]]
    if not all(a[i].isdigit() and b[i].isdigit() for i in diffs):
        return None
    if len(diffs) == 2 and diffs[1] == diffs[0] + 1 and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]:
        return "transposed"
    if len(diffs) == 1:
        i = diffs[0]
        start, end = i, i + 1
        while start > 0 and a[start - 1].isdigit():
            start -= 1
        while end < len(a) and a[end].isdigit():
            end += 1
        if abs(int(a[start:end]) - int(b[start:end])) >= 10:
            return "digit"
    return None


def _related(p: dict, q: dict) -> bool:
    """Same invoice by number, or a near variant (transposed / changed digit) posted close in time."""
    if same_invoice(p["ref"], q["ref"]):
        return True
    return _near_and_close(p, q) and not p.get("sequential", False)


def _near_and_close(p: dict, q: dict) -> bool:
    if near_variant(p["ref"], q["ref"]) is None:
        return False
    return abs(_day(p["posting_date"]) - _day(q["posting_date"])) <= p.get("close_days", 0)


def _day(iso: str) -> int:
    from datetime import date
    return date.fromisoformat(iso[:10]).toordinal()


def rekey_kind(cluster: list[dict]) -> str:
    """exact | suffix (letters or numeric suffix added) | digit | transposed, the strongest found."""
    refs = list(dict.fromkeys(p["ref"] for p in cluster))
    kinds = {"exact"} if len(refs) == 1 else set()
    for i, a in enumerate(refs):
        for b in refs[i + 1:]:
            kinds.add(near_variant(a, b) or "suffix")
    for kind in ("transposed", "digit", "suffix", "exact"):
        if kind in kinds:
            return kind
    return "exact"


def _compatible(p: dict, q: dict) -> bool:
    if p["invoice_entry"] and q["invoice_entry"] and p["invoice_entry"] != q["invoice_entry"]:
        return False
    return _related(p, q)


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


def close_days(db, roles, supplier_ids: set[str]) -> tuple[dict[str, float], set[str], float]:
    """How close in time two near-variant references must be to count as one invoice, per supplier.

    0.75 x the supplier's median interval between invoices of an identical amount (a recurring fee:
    monthly rent copies are a month apart, a re-posted copy is not), when the supplier has an amount
    invoiced at least three times; otherwise max(the company's median invoice-to-payment gap,
    MIN_FALLBACK_DAYS) (a copy is posted while the original is still in the payment cycle; a company
    that pays within days must not shrink the window to nothing). Returns (window per supplier,
    suppliers on the fallback, fallback days). The supplier's overall invoice spacing is not used: it
    measures volume, not the repeat cycle.
    """
    if not supplier_ids:
        return {}, set(), float(MIN_FALLBACK_DAYS)
    ids = sql_list(sorted(supplier_ids))
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources, db)},
rec AS (
    SELECT supplier_id, arraySort(groupArray(toInt64(toUInt32(posting_date)))) AS ds
    FROM cp_entries WHERE source IN {sql_list(roles.invoice_sources)} AND supplier_id IN {ids}
    GROUP BY supplier_id, amount HAVING length(ds) >= 3
),
gaps AS (SELECT supplier_id, arrayJoin(arrayPopFront(arrayDifference(ds))) AS g FROM rec)
SELECT supplier_id, toFloat64(medianExact(g)) AS recurrence,
       (SELECT toFloat64(medianExact(dateDiff('day', l.invoice_date, c.posting_date)))
        FROM cp_links AS l INNER JOIN cp_entries AS c ON c.entry_number = l.entry_number) AS company_gap
FROM gaps GROUP BY supplier_id
UNION ALL
SELECT '' AS supplier_id, 0 AS recurrence,
       (SELECT toFloat64(medianExact(dateDiff('day', l.invoice_date, c.posting_date)))
        FROM cp_links AS l INNER JOIN cp_entries AS c ON c.entry_number = l.entry_number) AS company_gap""")
    company = next((float(r["company_gap"] or 0) for r in rows if r["supplier_id"] == ""), 0.0)
    fallback = max(company, float(MIN_FALLBACK_DAYS))
    recurring = {r["supplier_id"]: 0.75 * float(r["recurrence"]) for r in rows if r["supplier_id"]}
    return ({sid: recurring.get(sid, fallback) for sid in supplier_ids},
            {sid for sid in supplier_ids if sid not in recurring}, fallback)


def _company_gap_below_floor(db, roles) -> bool:
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources, db)}
SELECT toFloat64(medianExact(dateDiff('day', l.invoice_date, c.posting_date))) AS gap
FROM cp_links AS l INNER JOIN cp_entries AS c ON c.entry_number = l.entry_number""")
    return bool(rows) and float(rows[0]["gap"] or 0) < MIN_FALLBACK_DAYS


def sequential_suppliers(db, roles) -> tuple[set[str], str]:
    """Suppliers whose invoice numbers rise with the invoice date (their own sequence), where a
    transposed or one-digit variant is more likely the next real invoice than a copy.

    Tested on suppliers with at least SEQ_MIN_INVOICES invoices: sequential when at least SEQ_SHARE of
    consecutive invoices (by date) carry a higher main number. Suppliers with fewer invoices follow
    the majority of tested suppliers (company practice). Returns (sequential ids, explanation)."""
    rows = query_rows(db, f"""
WITH {counterparty_cte(db)}
SELECT supplier_id, arrayMap(x -> tupleElement(x, 2),
                             arraySort(x -> tupleElement(x, 1), groupArray((posting_date, document_number)))) AS numbers
FROM cp_entries WHERE source IN {sql_list(roles.invoice_sources)} AND document_number != ''
GROUP BY supplier_id""")
    tested, sequential, short = 0, set(), []
    for r in rows:
        mains = [int(max(_digit_runs(n), key=len)) for n in r["numbers"] if _digit_runs(n)]
        if len(mains) < SEQ_MIN_INVOICES:
            short.append(r["supplier_id"])
            continue
        tested += 1
        rises = sum(b > a for a, b in zip(mains, mains[1:]))
        if rises >= SEQ_SHARE * (len(mains) - 1):
            sequential.add(r["supplier_id"])
    majority = tested and len(sequential) >= 0.5 * tested
    seq_tested = len(sequential)
    if majority:
        sequential |= set(short)
    why = (f"{seq_tested} of {tested} suppliers with at least {SEQ_MIN_INVOICES} invoices number them "
           f"sequentially" + ("; suppliers with fewer invoices are assumed to do the same" if majority else ""))
    return sequential, why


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
    """Connected components of payments with a reference under `_related` (transitive)."""
    families: list[list[dict]] = []
    for p in payments:
        if not p["ref"]:
            continue
        joined = [f for f in families if any(_related(p, q) for q in f)]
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
                and (not r["ref"] or any(same_invoice(r["ref"], p["ref"]) or near_variant(r["ref"], p["ref"])
                                         for p in cluster))]
        used = used[:len(cluster) - 1]
        reversals = [r for r in reversals if r not in used]
        net = len(cluster) - 1 - len(used)
        if net > 0:
            found.append({"payments": cluster, "duplicates": net, "reversed": len(used),
                          "amount": float(cluster[0]["amount"])})
    return found


EXTREMITY = {"exact": 0.8, "suffix": 1.0, "digit": 1.0, "transposed": 1.0}
PAYEE_NOTE = ("the ledger cannot show whether the second payment went to the supplier's own account; "
              "the payee account on the payment documents decides")


def _lead(clusters: list[dict], typical: float, people: PeopleGraph, spread: dict) -> Lead:
    """strength(extremity, total of unreversed duplicates, median payment, unreversed duplicates), where
    extremity is 0.8 for an exact repeat of the number and 1.0 for any re-keyed number (added letters
    or suffix, a changed digit, transposed digits). The re-key types are not ranked against each other:
    the ledger cannot tell an honest keying slip from a scheme; the payment documents can."""
    first = clusters[0]["payments"][0]
    total = sum(c["duplicates"] * c["amount"] for c in clusters)
    count = sum(c["duplicates"] for c in clusters)
    for c in clusters:
        c["kind"] = rekey_kind(c["payments"])
    order = ["transposed", "digit", "suffix", "exact"]
    kinds = sorted({c["kind"] for c in clusters}, key=order.index)
    rekeyed = any(k != "exact" for k in kinds)
    pays = [p for c in clusters for p in c["payments"]]
    ids, hint = candidate_hints(people, first["supplier_id"], first["supplier_name"], {
        "prepared the payments": [p["preparer_id"] for p in pays],
        "approved the payments": [p["approver_id"] for p in pays],
        "prepared the invoices": [p["invoice_preparer"] for p in pays],
        "approved the invoices": [p["invoice_approver"] for p in pays],
    })
    listed = "; ".join(
        f"{money(c['amount'])} paid {len(c['payments'])}x ({c['kind']}) as "
        + ", ".join(f"{p['entry_number']} ({p['posting_date']}, inv {p['ref']})" for p in c["payments"])
        + (f", {c['reversed']} reversed" if c["reversed"] else "")
        for c in clusters
    )
    reposted = sum(1 for c in clusters if len({p["invoice_entry"] for p in c["payments"] if p["invoice_entry"]}) > 1)
    pairs = spread["pairs"].get(first["supplier_id"], 0)
    summary = (
        f"{first['supplier_name']} ({first['supplier_id']}): {count} unreversed duplicate payment(s) "
        f"across {len(clusters)} invoice(s), total {money(total)}; re-key kinds: {', '.join(kinds)}"
        f"{f'; in {reposted} case(s) the invoice itself was also posted twice' if reposted else ''}. "
        f"{listed}. Across the ledger {spread['total']} duplicate pair(s) sit at {spread['suppliers']} "
        f"supplier(s); this supplier has {pairs} ({pairs / max(1, spread['total']):.0%}), and the top three "
        f"suppliers hold {spread['top3']:.0%}."
        + (f" {spread['suppressed'][first['supplier_id']]} near-variant pair(s) at this supplier were not "
           f"flagged because it numbers invoices sequentially." if spread.get("suppressed", {}).get(
               first["supplier_id"]) else "")
        + f" Honest re-keyed duplicates and diverted ones look the same "
        f"here: {PAYEE_NOTE}. {hint}"
    )
    focus = max(clusters, key=lambda c: c["duplicates"] * c["amount"])
    invoice_entries = list(dict.fromkeys(p["invoice_entry"] for p in focus["payments"] if p["invoice_entry"]))
    if len(invoice_entries) > 1:
        request = invoice_entries[-1]  # the re-posted / re-keyed invoice entry
    else:
        request = invoice_entries[0] if invoice_entries else focus["payments"][1]["entry_number"]
    entry_ids = []
    for c in clusters:
        entry_ids += [p["invoice_entry"] for p in c["payments"]] + [p["entry_number"] for p in c["payments"]]
    return make_lead(
        PATTERN, entry_ids, request_entry_id=request,
        counterparties=[counterparty_label(first["supplier_id"], first["supplier_name"])],
        candidate_person_ids=ids, proving_document_kinds=PROVING,
        strength=strength(max(EXTREMITY[k] for k in kinds), total, typical, count),
        innocent_checks=INNOCENT, summary=summary, tags=[f"rekey: {k}" for k in kinds],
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
    close, on_fallback, fallback_days = close_days(db, roles, {r["supplier_id"] for r in rows})
    sequential, seq_why = sequential_suppliers(db, roles)
    for row in rows:
        row["ref"] = _resolve_ref(row, numbers.get(row["supplier_id"], []))
        row["close_days"] = close.get(row["supplier_id"], 0.0)
        row["sequential"] = row["supplier_id"] in sequential
        groups.setdefault((row["supplier_id"], row["amount"]), []).append(row)
    suppressed: dict[str, int] = {}
    for (supplier_id, _), group in groups.items():
        pays = [r for r in group if r["is_payment"] and r["ref"]]
        if supplier_id in sequential:
            n = sum(1 for i, p in enumerate(pays) for q in pays[i + 1:]
                    if _near_and_close(p, q) and not same_invoice(p["ref"], q["ref"]))
            if n:
                suppressed[supplier_id] = suppressed.get(supplier_id, 0) + n
    notes = []
    if suppressed:
        notes.append(f"{PATTERN}: note — {sum(suppressed.values())} transposed or one-digit near-variant pair(s) "
                     f"at {len(suppressed)} supplier(s) not flagged because those suppliers number invoices "
                     f"sequentially ({seq_why})")
    if on_fallback and fallback_days <= MIN_FALLBACK_DAYS and _company_gap_below_floor(db, roles):
        notes.append(f"{PATTERN}: note — {len(on_fallback)} supplier(s) have no recurring amount, so near-variant "
                     f"numbers count as one invoice only within {fallback_days:.0f} days (the larger of the "
                     f"company's median invoice-to-payment gap and {MIN_FALLBACK_DAYS} days)")
    by_supplier: dict[str, list[dict]] = {}
    typical = 0.0
    for (supplier_id, _), rows in groups.items():
        typical = float(rows[0]["typical_amount"])
        by_supplier.setdefault(supplier_id, []).extend(_duplicates(rows))
    by_supplier = {k: v for k, v in by_supplier.items() if v}
    pairs = {k: sum(c["duplicates"] for c in v) for k, v in by_supplier.items()}
    total = sum(pairs.values())
    spread = {"pairs": pairs, "total": total, "suppliers": len(pairs),
              "top3": sum(sorted(pairs.values(), reverse=True)[:3]) / total if total else 0.0}
    spread["suppressed"] = suppressed
    return [_lead(clusters, typical, people, spread) for clusters in by_supplier.values()], notes
