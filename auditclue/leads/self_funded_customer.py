"""self_funded_customer: a customer's payments funded by the company itself (circular money).

Receipts are entries that debit a cash account and credit a receivable (account roles from
`books.account_types`), tied to a customer from the customer list. Outgoing payments are entries that
credit a cash account, tied to a supplier or a customer named in the memo.

A payee is linked to a customer when it is the customer itself, has the same name, or shares a
value in an identifying column present in both party lists (bank account, address, registry number,
owner, phone, e-mail, tax number; a value held by more than two parties is ignored as generic). Without
such a link only the behaviour can link them: at least MIN_UNLINKED cycles to the cent between the same
payee and customer, with by_chance multiplied by the number of (payee, customer) pairs tested and at
most UNLINKED_MAX_CHANCE (a note says when the lists have no identifying columns to compare).

A cycle is a payment of amount a followed within WINDOW_DAYS by a receipt from the linked customer
within AMOUNT_TOL of a. For each (payee, customer) the number of cycles k is compared with the number
expected if the receipts fell at random in time: E = (pairs with matching amounts, whatever their
dates) * WINDOW_DAYS / ledger span. by_chance = P(Poisson(E) >= k); strength = common strength(
1 - by_chance, cycled amount, typical receipt, k) * (1 - by_chance), a single cycle capped at
SINGLE_CAP. Task 48: a round trip may also come back less a share the intermediary keeps; `_margin_leads` finds
the same share returned on repeated cycles (see there). One lead per customer (its strongest circle; other payees named in the summary), at most
books.MAX_LEADS leads (a note counts the dropped ones).
"""

from __future__ import annotations

import bisect
import re
import statistics
from collections import defaultdict

from auditclue.leads import chance, finder, make_lead, money, query_rows, strength
from auditclue.leads import books
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "self_funded_customer"
WINDOW_DAYS = 30
AMOUNT_TOL = 0.001  # round trips come back to the cent or nearly; a looser match pairs ordinary amounts by chance
MIN_UNLINKED = 2
UNLINKED_MAX_CHANCE = 0.05
SINGLE_CAP = 0.3
MARGIN_MAX = 0.10  # task 48: a round trip may come back less up to a tenth (the intermediary's share) ...
RATIO_TOL = 0.001  # ... the same share each time, to a tenth of a percent
MARGIN_QUANTILE = 0.9  # only payments in the top decile are scanned for such trips
MARGIN_POPULATION = 50  # ... when there are enough payments to speak of a decile
MARGIN_SCAN = 500  # receipts in one payment's band beyond which amounts are too dense to tell
ID_COLUMNS = re.compile(r"bank|account|iban|address|regist|owner|director|phone|email|e_mail|tax|vat|holder", re.I)
REQUIRES = ["ledger_lines.entry_number", "ledger_lines.posting_date", "ledger_lines.account",
            "ledger_lines.debit", "ledger_lines.credit", "entries.memo"]
PROVING = ["receipt_advice", "bank_statement", "payment_instruction", "payment_confirmation", "customer_master",
           "vendor_master", "registry_extract", "account_holder"]
INNOCENT = [
    "The customer is also a genuine supplier (sale and purchase contracts, goods delivered both ways).",
    "A disclosed swap, sale-and-return or netting agreement.",
    "Matching amounts by coincidence: different payer and beneficiary accounts on the bank documents.",
]


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", (text or "").lower())


def _name_key(name: str) -> str:
    words = re.sub(r"[^0-9a-z ]+", " ", (name or "").lower()).split()
    while words and words[-1] in ("inc", "ltd", "llc", "co", "corp", "plc", "gmbh", "sa", "limited", "company"):
        words.pop()
    return " ".join(words)


def _links(db, columns) -> tuple[dict[tuple[str, str], str], list[str]]:
    """(payee party key, customer id) -> reason, for parties sharing identifying values."""
    notes = []
    cust_cols = columns.get("customers", set())
    sup_cols = columns.get("suppliers", set())
    shared = sorted(c for c in (cust_cols & sup_cols) if ID_COLUMNS.search(c) and c not in ("customer_id",
                                                                                          "supplier_id"))
    for c in shared:
        if not re.match(r'^[a-zA-Z0-9_]+$', c):
            raise ValueError("Invalid input")
    parties = []  # (key, customer_id or None, name, {col: value})
    if {"customer_id", "name"} <= cust_cols:
        for r in query_rows(db, f"SELECT customer_id, name{''.join(', `' + c + '`' for c in shared)} FROM customers"):
            parties.append((("customer", r["customer_id"]), r["customer_id"], r["name"],
                            {c: _norm(r[c]) for c in shared}))
    if {"supplier_id", "name"} <= sup_cols:
        for r in query_rows(db, f"SELECT supplier_id, name{''.join(', `' + c + '`' for c in shared)} FROM suppliers"):
            parties.append((("supplier", r["supplier_id"]), None, r["name"], {c: _norm(r[c]) for c in shared}))
    if not shared:
        notes.append(f"{PATTERN}: no shared identifying columns (bank account, address, registry, owner) in the "
                     f"customer and supplier lists; payees are linked to customers only by identity, name or "
                     f"repeated cycles")
    holders = defaultdict(set)
    for key, _, _, vals in parties:
        for c, v in vals.items():
            if len(v) >= 5:
                holders[(c, v)].add(key)
    links = {}
    for (c, v), keys in sorted(holders.items(), key=lambda kv: kv[0]):
        if len(keys) != 2:
            continue
        a, b = sorted(keys)
        for x, y in ((a, b), (b, a)):
            if y[0] == "customer":
                links[(x, y[1])] = f"shares {c} with the customer"
    names = defaultdict(set)
    for key, _, name, _ in parties:
        if _name_key(name):
            names[_name_key(name)].add(key)
    for keys in names.values():
        for x in keys:
            for y in keys:
                if x != y and y[0] == "customer":
                    links.setdefault((x, y[1]), "has the customer's name")
    return links, notes


def _margin_leads(payments, all_receipts, amounts, links, names, stats, span, typical) -> list[Lead]:
    """Task 48: round trips that come back less a share the intermediary keeps (the company pays a vendor, the vendor's
    owner buys from the company with that money). For a (payee, customer) pair without a to-the-cent cycle: receipts
    within WINDOW_DAYS after a payment returning between 1 - MARGIN_MAX and 1 - AMOUNT_TOL of it, whose returned shares
    agree within RATIO_TOL (one share kept on every trip). Chance: of the n such in-window pairs of the pair, the
    largest group of equal shares has k members; if shares fell at random over the band, a group of width 2*RATIO_TOL
    holds n * 2*RATIO_TOL / band on average (Poisson), times the band's positions and, without an identifying link, the
    pairs tested. Only payments at or above the MARGIN_QUANTILE of all payments (of MARGIN_POPULATION or more) are scanned (round trips are large,
    and dense small amounts would pair by chance), each against at most MARGIN_SCAN receipts in its band."""
    big = sorted(p["amount"] for plist in payments.values() for p in plist)
    if not big:
        return []
    floor = big[int(MARGIN_QUANTILE * len(big))] if len(big) >= MARGIN_POPULATION else 0.0
    counts: dict = defaultdict(int)  # (payee, customer) -> in-window pairs in the band
    bins: dict = defaultdict(list)  # (payee, customer, share bin) -> [(payment, receipt, gap, share)]
    width = 2 * RATIO_TOL
    for payee, plist in payments.items():
        for p in sorted(plist, key=lambda x: (x["date"], x["entry_number"])):
            if p["amount"] < floor or p["amount"] <= 0:
                continue
            lo = bisect.bisect_left(amounts, p["amount"] * (1 - MARGIN_MAX))
            hi = bisect.bisect_left(amounts, p["amount"] * (1 - AMOUNT_TOL))
            if hi - lo > MARGIN_SCAN:
                continue
            day = p["date"]
            for _, cid, r in all_receipts[lo:hi]:
                gap = (r["date"] - day).days
                if 0 <= gap <= WINDOW_DAYS and payee != ("customer", cid):
                    share = r["amount"] / p["amount"]
                    counts[(payee, cid)] += 1
                    bins[(payee, cid, int(share / width))].append((p, r, gap, share))
    candidates = defaultdict(list)  # (payee, customer) -> shares of two neighbouring bins holding two or more
    for (payee, cid, b), hits in bins.items():
        if (stats.get((payee, cid)) or {}).get("hits"):
            continue  # a to-the-cent cycle of the pair is reported by the main finder
        merged = hits + bins.get((payee, cid, b + 1), [])
        if len(merged) >= 2 or links.get((payee, cid)):
            candidates[(payee, cid)].append(merged)
    tested = len(counts)
    positions = MARGIN_MAX / (2 * RATIO_TOL)
    leads = []
    for (payee, cid), groups in sorted(candidates.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        best: list = []
        for found in groups:
            found = sorted(found, key=lambda h: (h[3], h[0]["entry_number"], h[1]["entry_number"]))
            for i, h in enumerate(found):  # the largest group of shares within RATIO_TOL, each payment/receipt once
                group, used = [], set()
                for g in found[i:]:
                    if g[3] - h[3] > 2 * RATIO_TOL * h[3]:
                        break
                    if g[0]["entry_number"] not in used and g[1]["entry_number"] not in used:
                        used.update((g[0]["entry_number"], g[1]["entry_number"]))
                        group.append(g)
                if len(group) > len(best):
                    best = group
        found = [None] * counts[(payee, cid)]
        reason = links.get((payee, cid))
        k = len(best)
        if k < (1 if reason else MIN_UNLINKED):
            continue
        expected = len(found) * (2 * RATIO_TOL) / MARGIN_MAX
        by_chance = min(1.0, chance(k, expected) * positions * (1 if reason else max(1, tested)))
        if not reason and by_chance > UNLINKED_MAX_CHANCE:
            continue
        total = sum(r["amount"] for _, r, _, _ in best)
        score = strength(1 - by_chance, total, typical, k) * (1 - by_chance)
        if k == 1:
            score = min(score, SINGLE_CAP)
        if score < 0.05:
            continue
        share = statistics.median(h[3] for h in best)
        payee_label = f"{names.get(payee, payee[1])} ({payee[1]})"
        cust_label = f"{names.get(('customer', cid), cid)} ({cid})"
        best.sort(key=lambda h: (h[0]["date"], h[0]["entry_number"]))
        listed = "; ".join(f"paid {p['entry_number']} {p['date']} {money(p['amount'])} -> received {r['entry_number']} "
                           f"{r['date']} {money(r['amount'])} ({g} days)" for p, r, g, _ in best)
        why = f"the payee {reason}" if reason else f"no shared identifying value; linked only by {k} repeated cycles"
        summary = (f"Customer {cust_label} paid back {share:.1%} of amounts the company had just paid out to "
                   f"{payee_label} ({why}), the same share each time (the intermediary keeps the rest): {k} cycle(s) "
                   f"within {WINDOW_DAYS} days, total {money(total)}; {len(found)} payment/receipt pairs of these two "
                   f"in the window, chance {by_chance:.0%}. {listed}. The ledger ties no person to these entries "
                   f"beyond the preparer field, so no candidate.")
        ids = [e for p, r, _, _ in best for e in (p["entry_number"], r["entry_number"])]
        leads.append(make_lead(PATTERN, ids, request_entry_id=best[0][1]["entry_number"],
                               counterparties=[cust_label, payee_label], candidate_person_ids=[],
                               proving_document_kinds=PROVING, strength=round(score, 4), innocent_checks=INNOCENT,
                               summary=summary, tags=["circular_funding", "returned_share"]
                               + ([f"link: {reason}"] if reason else [])))
    return leads


@finder(PATTERN, requires=REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    columns = table_columns(db)
    missing = [r for r in REQUIRES if r.partition(".")[2] not in columns.get(r.partition(".")[0], set())]
    if missing:
        return [], [f"{PATTERN}: skipped — missing {', '.join(missing)}"]
    if "customers" not in columns:
        return [], [f"{PATTERN}: skipped — no customer list to tie receipts to customers"]
    types = books.account_types(db)
    if not types.cash or not types.receivable:
        return [], []
    notes = [f"{PATTERN}: {n}" for n in types.notes]
    rows = [r for r in books.entry_rows(db) if r["entry_number"] != types.opening_entry]
    customers = books.party_matches(db, "customers", "customer_id")
    suppliers = books.party_matches(db, "suppliers", "supplier_id") if "suppliers" in columns else {}
    links, link_notes = _links(db, columns)
    notes += link_notes
    receipts = defaultdict(list)   # customer id -> receipts
    payments = defaultdict(list)   # payee key -> payments
    names = {}
    for r in rows:
        if r["debited"] & types.cash and r["credited"] & types.receivable and r["entry_number"] in customers:
            cid, name = customers[r["entry_number"]]
            receipts[cid].append(r)
            names[("customer", cid)] = name
        elif r["credited"] & types.cash and not r["debited"] & types.cash:
            if r["entry_number"] in suppliers:
                key = ("supplier", suppliers[r["entry_number"]][0])
                names[key] = suppliers[r["entry_number"]][1]
            elif r["entry_number"] in customers:
                key = ("customer", customers[r["entry_number"]][0])
                names[key] = customers[r["entry_number"]][1]
            else:
                continue
            payments[key].append(r)
    if not receipts or not payments:
        return [], notes
    span = max(1, (max(r["date"] for r in rows) - min(r["date"] for r in rows)).days)
    typical = books.median([r["amount"] for lst in receipts.values() for r in lst]) or 1.0
    all_receipts = sorted(((r["amount"], cid, r) for cid, lst in receipts.items() for r in lst),
                          key=lambda x: (x[0], x[2]["date"], x[2]["entry_number"], x[1]))
    amounts = [x[0] for x in all_receipts]
    stats = defaultdict(lambda: {"matching": 0, "hits": [], "used": set()})
    for payee, plist in payments.items():
        for p in sorted(plist, key=lambda x: (x["date"], x["entry_number"])):
            lo = bisect.bisect_left(amounts, p["amount"] * (1 - AMOUNT_TOL))
            hi = bisect.bisect_right(amounts, p["amount"] * (1 + AMOUNT_TOL))
            for _, cid, r in all_receipts[lo:hi]:
                st = stats[(payee, cid)]
                exact = abs(r["amount"] - p["amount"]) < 0.005
                st["matching"] += 1
                st["exact"] = st.get("exact", 0) + exact
                gap = (r["date"] - p["date"]).days
                if 0 <= gap <= WINDOW_DAYS and r["entry_number"] not in st["used"] and p["entry_number"] not in st["used"]:
                    st["used"].update((r["entry_number"], p["entry_number"]))
                    st["hits"].append((p, r, gap, exact))
    tested = sum(1 for st in stats.values() if st.get("exact"))
    leads = _margin_leads(payments, all_receipts, amounts, links, names, stats, span, typical)

    for (payee, cid), st in stats.items():
        if not st["hits"]:
            continue
        reason = "is the customer itself" if payee == ("customer", cid) else links.get((payee, cid))
        hits, matching = st["hits"], st["matching"]
        if reason is None:  # behaviour only: exact amounts, corrected for every pair tested
            hits, matching = [h for h in hits if h[3]], st.get("exact", 0)
        cycles = len(hits)
        if not cycles or (reason is None and cycles < MIN_UNLINKED):
            continue
        expected = matching * WINDOW_DAYS / span
        by_chance = chance(cycles, expected)
        if reason is None:
            by_chance = min(1.0, by_chance * tested)
            if by_chance > UNLINKED_MAX_CHANCE:
                continue
        total = sum(r["amount"] for _, r, _, _ in hits)
        score = strength(1 - by_chance, total, typical, cycles) * (1 - by_chance)
        if cycles == 1:
            score = min(score, SINGLE_CAP)
        if score < 0.05:
            continue
        payee_label = f"{names.get(payee, payee[1])} ({payee[1]})"
        cust_label = f"{names.get(('customer', cid), cid)} ({cid})"
        listed = "; ".join(f"paid {p['entry_number']} {p['date']} {money(p['amount'])} -> received "
                           f"{r['entry_number']} {r['date']} {money(r['amount'])} ({g} days)" for p, r, g, _ in hits)
        why = (f"the payee {reason}" if reason else f"no shared identifying value; linked only by {cycles} "
               f"repeated cycles")
        summary = (f"Customer {cust_label} paid amounts that the company had just paid out to {payee_label} "
                   f"({why}): {cycles} cycle(s) within {WINDOW_DAYS} days, total {money(total)}; expected by "
                   f"chance {expected:.2f} (chance {by_chance:.0%}). {listed}. The ledger ties no person to "
                   f"these entries beyond the preparer field, so no candidate.")
        ids = [e for p, r, _, _ in hits for e in (p["entry_number"], r["entry_number"])]
        leads.append(make_lead(PATTERN, ids, request_entry_id=hits[0][1]["entry_number"],
                               counterparties=[cust_label] + ([payee_label] if payee_label != cust_label else []),
                               candidate_person_ids=[], proving_document_kinds=PROVING,
                               strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
                               tags=["circular_funding"] + ([f"link: {reason}"] if reason else [])))
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id))
    # one lead per customer: its strongest money circle, the other payees named in the summary
    per_customer: dict[str, Lead] = {}
    others: dict[str, list[str]] = defaultdict(list)
    for lead in leads:
        cust = lead.counterparties[0]
        if cust in per_customer:
            others[cust].append(lead.counterparties[-1])
        else:
            per_customer[cust] = lead
    for cust, extra in others.items():
        lead = per_customer[cust]
        lead.summary += f" Weaker circles with the same customer through: {', '.join(sorted(set(extra))[:5])}."
    leads = list(per_customer.values())
    leads = books.cap_leads(leads, notes, PATTERN)
    return leads, notes
