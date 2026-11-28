"""writeoffs: stock, assets or receivables written off, scrapped or "lost" out of line with their peers.

Write-off flows are found from the accounts, not from words: an entry that credits an asset account
(stock, equipment, receivables; cash excluded) and debits an expense account. For each asset account the
expense account that takes at least ROUTINE_SHARE of its credits (cost of sales relief) is its routine
flow and is left out; every other (asset, expense) pair is a write-off flow, and entries going the
other way on the same pair (count gains) are kept with a negative loss.

Signal 1 - written off, then sold or paid (tag `writeoff_then_paid`): a write-off naming a customer
(customer list) or an item/location code, followed within FOLLOW_DAYS by an entry that credits revenue
or debits cash for the same customer or code. extremity 1; strength = common strength(1, amount,
typical write-off, 1).

Signal 2 - concentration against peers (tag `writeoff_concentration`), per dimension: item/location
code in the memo (a word followed by a number, e.g. "BAY-4", present in 2+ write-offs and at most half
of them), customer, the preparer, the person whose employee number the memo names. For a value with
n of the dimension's N loss entries among m values: by_chance = min(1, m * P(Poisson(N / m) >= n));
extremity = (share of the net loss - 1/m) / (1 - 1/m); strength = strength(extremity, net loss,
typical, n) * (1 - by_chance), a single entry capped at SINGLE_CAP. Fewer than MIN_PEERS values: no
peer comparison (note). A lead whose entries are mostly (OVERLAP) inside a stronger lead is dropped.
Routine count adjustments spread evenly over sites and quarters stay near 1/m and are not leads.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import timedelta

from auditclue.leads import chance, finder, make_lead, money, strength
from auditclue.leads import books
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "writeoffs"
ROUTINE_SHARE = 0.5
FOLLOW_DAYS = 180
SINGLE_CAP = 0.3
MIN_PEERS = 3
OVERLAP = 0.6
REQUIRES = ["ledger_lines.entry_number", "ledger_lines.posting_date", "ledger_lines.account",
            "ledger_lines.debit", "ledger_lines.credit"]
CODE = re.compile(r"\b([A-Za-z]{2,})[-\s]?(\d{1,4})\b")
YEARISH = re.compile(r"^(19|20)\d\d$")
PROVING = ["journal_voucher", "stock_count_sheet", "stock_movements", "entry_change_history",
           "entry_correspondence"]
PROVING_AR = ["journal_voucher", "receipt_advice", "bank_statement", "customer_master", "entry_change_history",
              "entry_correspondence"]
INNOCENT = [
    "Routine count adjustments or disposals with a signed count sheet / scrap approval.",
    "Genuinely damaged, obsolete or returned items, documented at the time.",
    "A receivable written off and later recovered in part, recorded as a recovery.",
]


def _codes(memo: str) -> set[str]:
    out = set()
    for word, num in CODE.findall(memo):
        if YEARISH.match(num) or word.lower() in ("q", "fy"):
            continue
        out.add(f"{word.upper()}-{num}")
    return out


@finder(PATTERN, requires=REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    columns = table_columns(db)
    missing = [r for r in REQUIRES if r.partition(".")[2] not in columns.get(r.partition(".")[0], set())]
    if missing:
        return [], [f"{PATTERN}: skipped — missing {', '.join(missing)}"]
    types = books.account_types(db)
    assets = types.of("asset") - types.cash
    expenses = types.of("expense")
    revenue = types.of("revenue")
    if not assets or not expenses:
        return [], []
    rows = [r for r in books.entry_rows(db) if r["entry_number"] != types.opening_entry]
    credits = Counter()
    pair_count = Counter()
    for r in rows:
        for a in r["credited"] & assets:
            credits[a] += 1
            for e in r["debited"] & expenses:
                pair_count[(a, e)] += 1
    routine = {p for p, n in pair_count.items() if n >= ROUTINE_SHARE * credits[p[0]]}
    flows = set(pair_count) - routine
    if not flows:
        return [], []
    notes = [f"{PATTERN}: {n}" for n in types.notes]
    parties = books.party_matches(db, "customers", "customer_id") if "customers" in columns else {}
    if "customers" not in columns:
        notes.append(f"{PATTERN}: no customer list; write-offs are not tied to customers")
    items = []
    for r in rows:
        loss = 0.0
        hit = [(a, e) for a in r["credited"] & assets for e in r["debited"] & expenses if (a, e) in flows]
        back = [(a, e) for a in r["debited"] & assets for e in r["credited"] & expenses if (a, e) in flows]
        if not hit and not back:
            continue
        accounts = {x for p in hit + back for x in p}
        for a, d, c in r["legs"]:
            if a in accounts and a in expenses:
                loss += d - c
        cust = parties.get(r["entry_number"])
        items.append({"row": r, "loss": round(loss, 2), "codes": _codes(r["memo"]),
                      "customer": cust, "flows": hit or back})
    if not items:
        return [], notes
    losses = [i for i in items if i["loss"] > 0]
    typical = books.median([i["loss"] for i in losses]) or 1.0
    leads: list[Lead] = []
    # signal 1: written off, then sold or paid
    code_freq = Counter(c for i in items for c in i["codes"])
    later_index = defaultdict(list)
    for r in rows:
        if r["revenue_net"] > 0 or (r["debited"] & types.cash):
            if r["entry_number"] in parties:
                later_index[("customer", parties[r["entry_number"]][0])].append(r)
            for c in _codes(r["memo"]):
                later_index[("code", c)].append(r)
    for i in losses:
        keys = ([("customer", i["customer"][0])] if i["customer"] else []) + [
            ("code", c) for c in sorted(i["codes"]) if code_freq[c] <= max(1, len(items) // 2)]
        for key in keys:
            after = [r for r in later_index.get(key, []) if 0 < (r["date"] - i["row"]["date"]).days <= FOLLOW_DAYS]
            if not after:
                continue
            # a total order among the later entries: the one closest to the amount written off (the debt paid or
            # sold again), cash received before a sale, then the earliest, then the entry number
            r0 = min(after, key=lambda r: (abs(r["amount"] - i["loss"]), not (r["debited"] & types.cash), r["date"],
                                           r["entry_number"]))
            label = f"{i['customer'][1]} ({i['customer'][0]})" if key[0] == "customer" else key[1]
            score = strength(1.0, i["loss"], typical, 1)
            summary = (f"{i['row']['entry_number']} on {i['row']['date']} writes off {money(i['loss'])} "
                       f"({', '.join(sorted({a for p in i['flows'] for a in p}))}) for {label}; "
                       f"{r0['entry_number']} on {r0['date']} then {'books a sale' if r0['revenue_net'] > 0 else 'receives cash'} "
                       f"for the same {key[0]} ({money(r0['amount'])}), {(r0['date'] - i['row']['date']).days} days later. "
                       f"Memo: '{i['row']['memo']}'. The ledger ties no person to these entries beyond the preparer "
                       f"field, so no candidate.")
            leads.append(make_lead(PATTERN, [i["row"]["entry_number"], r0["entry_number"]],
                                   request_entry_id=i["row"]["entry_number"],
                                   counterparties=[label] if key[0] == "customer" else [],
                                   candidate_person_ids=[], strength=round(score, 4),
                                   proving_document_kinds=PROVING_AR if key[0] == "customer" else PROVING,
                                   innocent_checks=INNOCENT, summary=summary, tags=["writeoff_then_paid"]))
            break
    # signal 2: concentration against peers
    dims = {
        "item or location": lambda i: {c for c in i["codes"] if 2 <= code_freq[c] <= len(items) / 2},
        "customer": lambda i: {f"{i['customer'][1]} ({i['customer'][0]})"} if i["customer"] else set(),
        "preparer": lambda i: {i["row"]["preparer_id"]} if i["row"]["preparer_id"] else set(),
        "person named in the memo": lambda i: {i["row"]["memo_person"]} if i["row"]["memo_person"] else set(),
    }
    for dim, keyfn in dims.items():
        groups = defaultdict(list)
        for i in items:
            for v in sorted(keyfn(i)):
                groups[v].append(i)
        if not groups:
            continue
        if len(groups) < MIN_PEERS:
            if len(groups) > 1:
                notes.append(f"{PATTERN}: only {len(groups)} values of {dim} among write-offs; no peer comparison")
            continue
        m = len(groups)
        n_total = sum(1 for lst in groups.values() for i in lst if i["loss"] > 0)
        total_loss = sum(max(0.0, sum(i["loss"] for i in lst)) for lst in groups.values()) or 1.0
        for v, lst in groups.items():
            n = sum(1 for i in lst if i["loss"] > 0)
            net = sum(i["loss"] for i in lst)
            if n == 0 or net <= 0:
                continue
            by_chance = min(1.0, m * chance(n, n_total / m))
            share = net / total_loss
            extremity = max(0.0, (share - 1 / m) / (1 - 1 / m))
            score = strength(extremity, net, typical, n) * (1 - by_chance)
            if n == 1:
                score = min(score, SINGLE_CAP)
            if score < 0.05:
                continue
            persons = [v] if dim == "person named in the memo" and people.by_id(v) else []
            label = people.describe(v) if dim in ("preparer", "person named in the memo") and people.by_id(v) else v
            ids = [i["row"]["entry_number"] for i in sorted(lst, key=lambda i: (-i["loss"], i["row"]["entry_number"]))]
            who = ("Tied by the employee number in the memo." if persons else
                   "The preparer field alone does not make a candidate." if dim == "preparer" else
                   "The ledger ties no person to these entries beyond the preparer field, so no candidate.")
            summary = (f"Write-offs by {dim} {label}: {n} of {n_total} loss entries across {m} {dim} values "
                       f"(expected {n_total / m:.1f} if spread evenly; chance {by_chance:.0%}), net loss {money(net)} = "
                       f"{share:.0%} of all write-off losses. Entries: {', '.join(ids[:8])}"
                       f"{' ...' if len(ids) > 8 else ''}. {who}")
            leads.append(make_lead(PATTERN, ids, request_entry_id=ids[0],
                                   counterparties=[label] if dim == "customer" else [],
                                   candidate_person_ids=persons, strength=round(score, 4),
                                   proving_document_kinds=PROVING_AR if dim == "customer" else PROVING,
                                   innocent_checks=INNOCENT, summary=summary,
                                   tags=["writeoff_concentration", f"dimension: {dim}"]))
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id, lead.summary))
    kept: list[Lead] = []
    for lead in leads:
        ids = set(lead.entry_ids)
        if any(len(ids & set(k.entry_ids)) >= OVERLAP * len(ids) for k in kept):
            continue
        kept.append(lead)
    kept = books.cap_leads(kept, notes, PATTERN)
    return kept, notes
