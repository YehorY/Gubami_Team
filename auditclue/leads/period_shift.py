"""period_shift: sales (or cost credits) booked just before a period end and reversed just after.

Periods are the ledger's own fiscal months, quarters and years (`books.fiscal_calendar`). The window
"last days" of a period, used by the bunching signal, is W = max(3, min(10, round(length / 6))) days.

Signal 1 - cut-off reversal (tag `cutoff_reversal`). A pair is a profit-raising entry s (revenue
credited, or expense credited) and a later entry r that takes the same amount back (|r| within
AMOUNT_TOL of s), for the same counterparty (customer from the customer list, else the memo's first
words) or with r's memo citing s's entry or document number, within PAIR_MAX_DAYS. A pair crosses a
period end when s is booked in a period and r falls in the next one: the credit lag is whatever the
data shows, not a fixed window. For a group (one customer, and one sales owner = the person whose
employee number the memo names), the number of crossing pairs k is compared with the number expected
if the group's pairs fell anywhere in the year: E = sum over the group's pairs of p(gap), p(g) =
min(g, length) / length. by_chance = min(1, 3 * m_k * min over month/quarter/year of P(Poisson(E) >= k)),
m_k being the number of groups of that kind with at least k pairs (so many customers with ordinary
returns do not produce a lead by luck). strength = common strength(1 - by_chance, reversed amount,
typical sale, k) * (1 - by_chance); a single crossing pair, or a count with by_chance above LIKELY, is
capped at SINGLE_CAP. Owner leads are kept only when they span two or more customers (otherwise the
customer lead says the same).

Signal 2 - end-of-period bunching (tag `end_of_period_share`). For a sales owner and a quarter or year,
the share of their sales invoices dated in its last W days is compared with the larger of their own
share in their other periods, the other owners' share in the same period, and W / length. by_chance =
P(Poisson(n * p_ref) >= k) times the number of owner-periods tested (a lead needs <= 5%); strength = strength(1 - by_chance, bunched amount, typical sale, k) *
(1 - by_chance), capped at SINGLE_CAP below BUNCH_MIN invoices. A company-wide push lifts the peers'
share and is not attributed to one person.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from auditclue.leads import chance, finder, make_lead, money, strength
from auditclue.leads import books
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "period_shift"
AMOUNT_TOL = 0.02
PAIR_MAX_DAYS = 60
SINGLE_CAP = 0.3
MIN_STRENGTH = 0.05
LIKELY = 0.1  # a crossing count this likely by chance is capped like a single pair
BUNCH_MIN = 4
LEVELS = ("month", "quarter", "year")
REQUIRES = ["ledger_lines.entry_number", "ledger_lines.posting_date", "ledger_lines.account",
            "ledger_lines.debit", "ledger_lines.credit"]
PROVING = ["sales_order", "customer_invoice", "dispatch_record", "delivery_note", "credit_note",
           "incentive_statement", "entry_change_history", "entry_correspondence"]
PROVING_COST = ["journal_voucher", "supplier_invoice", "entry_change_history", "entry_correspondence"]
INNOCENT = [
    "The credit is a genuine return: a credit note with a return reason and goods received back.",
    "Goods were shipped before the period end (dispatch record / delivery note dated in the period).",
    "The reversal corrects a billing error, re-billed at once for the same goods.",
    "A bill-and-hold or advance billing under a signed customer agreement (revenue policy).",
]


def window(period: books.Period) -> int:
    return max(3, min(10, round(period.days / 6)))


def _key_customer(row, parties) -> tuple[str, str] | None:
    if parties is not None:
        hit = parties.get(row["entry_number"])
        return (hit[0], f"{hit[1]} ({hit[0]})") if hit else None
    words = [w for w in row["memo"].split() if not any(ch.isdigit() for ch in w)][:2]
    return ("memo:" + " ".join(words).lower(), " ".join(words)) if words else None


def _effect(row) -> tuple[str, float] | None:
    """('revenue'|'cost', amount) of a profit-raising entry, or the negative for its reversal."""
    if abs(row["revenue_net"]) >= 0.01:
        return "revenue", row["revenue_net"]
    if abs(row["expense_net"]) >= 0.01:
        return "cost", -row["expense_net"]
    return None


def _pairs(rows, parties) -> list[dict]:
    ups, downs = [], []
    for r in rows:
        eff = _effect(r)
        if eff is None:
            continue
        kind, value = eff
        item = {"row": r, "kind": kind, "value": value, "party": _key_customer(r, parties) if kind == "revenue"
                else ("family:" + r["family"], r["family"])}
        (ups if value > 0 else downs).append(item)
    by_ref, by_party = {}, defaultdict(list)
    for u in ups:
        for ref in (u["row"]["entry_number"], u["row"]["document_number"]):
            if ref and len(ref) >= 3:
                by_ref.setdefault(ref.upper(), u)
        if u["party"]:
            by_party[(u["kind"], u["party"][0])].append(u)
    for lst in by_party.values():
        lst.sort(key=lambda u: (u["row"]["date"], u["row"]["entry_number"]))
    used, pairs = set(), []
    for d in sorted(downs, key=lambda x: (x["row"]["date"], x["row"]["entry_number"])):
        r = d["row"]
        target = -d["value"]
        cands = [by_ref[t.upper()] for t in r["memo_tokens"] if t.upper() in by_ref]
        if d["party"] and d["kind"] == "revenue":
            cands += list(reversed(by_party.get((d["kind"], d["party"][0]), [])))
        for u in cands:
            s = u["row"]
            gap = (r["date"] - s["date"]).days
            if (u["kind"] == d["kind"] and s["entry_number"] not in used and 0 <= gap <= PAIR_MAX_DAYS
                    and abs(u["value"] - target) <= AMOUNT_TOL * u["value"]):
                used.add(s["entry_number"])
                pairs.append({"sale": u, "rev": d, "gap": gap, "party": u["party"] or d["party"]})
                break
    return pairs


def _crossing(pair, cal: books.Calendar, level: str, periods) -> books.Period | None:
    """The period whose end the pair straddles: booked in it, taken back in the next one."""
    s, r = pair["sale"]["row"]["date"], pair["rev"]["row"]["date"]
    for i, p in enumerate(periods):
        if p.start <= s <= p.end:
            nxt = periods[i + 1] if i + 1 < len(periods) else None
            if r > p.end and (nxt is None or r <= nxt.end):
                return p
            return None
    return None


def _p(gap: int, period: books.Period) -> float:
    """Chance that a pair this far apart, placed at random, straddles one end of a period of this length."""
    return min(max(gap, 0), period.days) / period.days


def _group_lead(label, members, cal, periods, typical, people, owner_ids, kind_label,
                tested: dict[int, int] | None = None) -> Lead | None:
    best = None
    for level in LEVELS:
        plist = periods[level]
        ref = plist[len(plist) // 2] if plist else None
        if ref is None:
            continue
        crossing = [(m, _crossing(m, cal, level, plist)) for m in members]
        hits = [(m, p) for m, p in crossing if p is not None]
        if not hits:
            continue
        expected = sum(_p(m["gap"], ref) for m in members)
        prob = chance(len(hits), expected)
        if best is None or prob < best[0]:
            best = (prob, level, hits, expected)
    if best is None:
        return None
    prob, level, hits, expected = best
    # corrected for the three period lengths and for the groups that had as many pairs to cross
    competing = max(1, (tested or {}).get(len(hits), 1))
    by_chance = min(1.0, 3 * prob * competing)
    total = sum(m["sale"]["value"] for m, _ in hits)
    score = strength(1 - by_chance, total, typical, len(hits)) * (1 - by_chance)
    single = len(hits) == 1
    if single or by_chance > LIKELY:
        score = min(score, SINGLE_CAP)
    if score < MIN_STRENGTH:
        return None  # as likely as not by chance: not worth a lead
    hits.sort(key=lambda h: (-h[0]["sale"]["value"], h[0]["sale"]["row"]["date"], h[0]["sale"]["row"]["entry_number"]))
    entry_ids = [e for m, _ in hits for e in (m["sale"]["row"]["entry_number"], m["rev"]["row"]["entry_number"])]
    kinds = {m["sale"]["kind"] for m, _ in hits}
    listed = "; ".join(f"{m['sale']['row']['entry_number']} {m['sale']['row']['date']} {money(m['sale']['value'])} "
                       f"-> {m['rev']['row']['entry_number']} {m['rev']['row']['date']} (end of {p.label})"
                       for m, p in hits)
    persons = sorted({pid for pid in owner_ids if people.by_id(pid) is not None})
    who = ("Tied by the employee number in the memo to: " + ", ".join(people.describe(p) for p in persons)
           if persons else "The ledger ties no person to these entries beyond the preparer field, so no candidate.")
    summary = (f"{kind_label} {label}: {len(hits)} of {len(members)} booked-and-taken-back pairs straddle a "
               f"{level} end (booked in its last days, reversed in the first days after), total "
               f"{money(total)}; expected by chance {expected:.2f} crossings for pairs this far apart "
               f"(chance of {len(hits)} or more across month/quarter/year: {by_chance:.0%})"
               f"{'; a single pair, so weak' if single else ''}. Pairs: {listed}. {who}")
    return make_lead(PATTERN, entry_ids, request_entry_id=hits[0][0]["sale"]["row"]["entry_number"],
                     counterparties=[label] if kind_label == "Customer" else [],
                     candidate_person_ids=persons,
                     proving_document_kinds=PROVING if "revenue" in kinds else PROVING_COST,
                     strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
                     tags=["cutoff_reversal", f"level: {level}"] + [f"period: {p.label}" for _, p in hits])


def _bunching(rows, cal, periods, typical, people) -> list[Lead]:
    sales = [r for r in rows if r["revenue_net"] > 0 and r["memo_person"]]
    owners = {r["memo_person"] for r in sales}
    if len(owners) < 2:
        return []
    leads = []
    for level in ("quarter", "year"):
        stats = {}  # (owner, period label) -> [n, k, amount_in_window, ids]
        plist = periods[level]
        for r in sales:
            for p in plist:
                if p.start <= r["date"] <= p.end:
                    st = stats.setdefault((r["memo_person"], p.label), [0, 0, 0.0, [], p])
                    st[0] += 1
                    if r["date"] > p.end - timedelta(days=window(p)):
                        st[1] += 1
                        st[2] += r["revenue_net"]
                        st[3].append(r["entry_number"])
                    break
        for (owner, label), (n, k, amount, ids, p) in stats.items():
            if k == 0:
                continue
            own = [(v[0], v[1]) for (o, lab), v in stats.items() if o == owner and lab != label]
            peers = [(v[0], v[1]) for (o, lab), v in stats.items() if o != owner and lab == label]
            p_own = (sum(x[1] for x in own) + 1) / (sum(x[0] for x in own) + 2) if own else 0.0
            p_peer = (sum(x[1] for x in peers) + 1) / (sum(x[0] for x in peers) + 2) if peers else 0.0
            p_ref = max(p_own, p_peer, window(p) / p.days)
            prob = min(1.0, chance(k, n * p_ref) * len(stats))  # corrected for the owner-periods tested
            if prob > 0.05:
                continue
            score = strength(1 - prob, amount, typical, k) * (1 - prob)
            if k < BUNCH_MIN:
                score = min(score, SINGLE_CAP)
            persons = [owner] if people.by_id(owner) is not None else []
            summary = (f"Sales owner {people.describe(owner) if persons else owner}: {k} of {n} sales invoices in "
                       f"{label} are dated in its last {window(p)} days ({money(amount)}), against an expected share "
                       f"of {p_ref:.0%} (own other periods {p_own:.0%}, other owners in {label} {p_peer:.0%}); "
                       f"chance {prob:.1%}. Tied by the employee number in the memo.")
            leads.append(make_lead(PATTERN, ids, request_entry_id=ids[0], counterparties=[],
                                   candidate_person_ids=persons, proving_document_kinds=PROVING,
                                   strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
                                   tags=["end_of_period_share", f"level: {level}", f"period: {label}"]))
    return leads


@finder(PATTERN, requires=REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    columns = table_columns(db)
    missing = [r for r in REQUIRES if r.partition(".")[2] not in columns.get(r.partition(".")[0], set())]
    if missing:
        return [], [f"{PATTERN}: skipped — missing {', '.join(missing)}"]
    types = books.account_types(db)
    if not types.of("revenue") and not types.of("expense"):
        return [], []
    notes = [f"{PATTERN}: {n}" for n in types.notes]
    cal = books.fiscal_calendar(db)
    notes += [f"{PATTERN}: {n}" for n in cal.notes]
    rows = books.entry_rows(db)
    if types.opening_entry:
        rows = [r for r in rows if r["entry_number"] != types.opening_entry]
    parties = books.party_matches(db, "customers", "customer_id") if "customers" in columns else None
    if parties is None:
        notes.append(f"{PATTERN}: no customer list; customers are keyed by the memo's first words")
    periods = {level: cal.periods(level) for level in LEVELS}
    sale_values = [r["revenue_net"] for r in rows if r["revenue_net"] > 0]
    typical = books.median(sale_values) or 1.0
    pairs = _pairs(rows, parties)
    by_party, by_owner = defaultdict(list), defaultdict(list)
    for m in pairs:
        if m["party"]:
            by_party[m["party"]].append(m)
        owner = m["sale"]["row"]["memo_person"]
        if owner and m["sale"]["kind"] == "revenue":
            by_owner[owner].append(m)
    def tested_counts(groups) -> dict[int, int]:
        sizes = [len(m) for m in groups.values()]
        return {k: sum(1 for n in sizes if n >= k) for k in range(1, max(sizes, default=0) + 1)}

    party_tested, owner_tested = tested_counts(by_party), tested_counts(by_owner)
    by_id = books.rows_by_id(db)
    leads = []
    for (key, label), members in by_party.items():
        owners = {m["sale"]["row"]["memo_person"] for m in members} - {""}
        kind = "Customer" if not key.startswith("family:") else "Memo family"
        lead = _group_lead(label, members, cal, periods, typical, people, owners, kind, party_tested)
        if lead:
            # name only owners of the crossing sales
            crossing_owners = {by_id[e]["memo_person"] for e in lead.entry_ids} - {""}
            lead.candidate_person_ids = [p for p in lead.candidate_person_ids if p in crossing_owners]
            leads.append(lead)
    for owner, members in by_owner.items():
        label = people.describe(owner) if people.by_id(owner) else owner
        lead = _group_lead(label, members, cal, periods, typical, people, {owner}, "Sales owner", owner_tested)
        if lead is None:
            continue
        parties_hit = {m["party"] for m in members if m["sale"]["row"]["entry_number"] in lead.entry_ids}
        if len(parties_hit) >= 2:
            leads.append(lead)
    leads += _bunching(rows, cal, periods, typical, people)
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id))
    leads = books.cap_leads(leads, notes, PATTERN)
    return leads, notes
