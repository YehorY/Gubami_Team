"""manual_topside: manual journals near a period end that raise profit, by a person outside their pattern.

Manual sources are inferred: a ledger source is a sub-ledger when at least SUBLEDGER_SHARE of its
entries name a party (customer, supplier, or an employee number in the memo) or carry no preparer /
"SYSTEM"; every other source holds manual journals.

A candidate is a manual entry that raises profit (revenue credited or expense credited net of the
rest), dated in the last W days of a fiscal quarter or year (W as in period_shift), and is not a
reversal (its memo cites an earlier entry or document number, or it mirrors an earlier entry's
accounts and amount within REVERSAL_DAYS).

A preparer's pattern is their manual entries outside those period-end windows. A candidate is out of
pattern when its account signature (accounts debited, accounts credited) never occurs in that
pattern (extremity 1), or its amount exceeds every amount the preparer posted with that signature
(extremity 1 - max / amount). Round or "just enough" amounts are not used. One lead per preparer:
strength = common strength(max extremity, total profit raised, typical manual journal, k), a single
entry capped at SINGLE_CAP. The preparer field alone never makes a candidate person; it is named in
the summary and in a `preparer: <id>` tag.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta

from auditclue.leads import finder, make_lead, money, strength
from auditclue.leads import books
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "manual_topside"
SUBLEDGER_SHARE = 0.5
REVERSAL_DAYS = 60
SINGLE_CAP = 0.3
REQUIRES = ["ledger_lines.entry_number", "ledger_lines.posting_date", "ledger_lines.account",
            "ledger_lines.debit", "ledger_lines.credit", "entries.source"]
PROVING = ["journal_voucher", "entry_change_history", "entry_correspondence", "approval_record"]
INNOCENT = [
    "A documented period-end adjustment (accrual release, provision review) approved in the workflow.",
    "The journal reverses or corrects an earlier error, with the support attached to the voucher.",
    "A standing delegation for the close covers the preparer and approver.",
]


def _window(p: books.Period) -> int:
    return max(3, min(10, round(p.days / 6)))


def _end_label(cal: books.Calendar, d) -> str | None:
    for level in ("year", "quarter"):
        for p in cal.periods(level):
            if p.start <= d <= p.end:
                if d > p.end - timedelta(days=_window(p)):
                    return p.label
                break
    return None


@finder(PATTERN, requires=REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    columns = table_columns(db)
    missing = [r for r in REQUIRES if r.partition(".")[2] not in columns.get(r.partition(".")[0], set())]
    if missing:
        return [], [f"{PATTERN}: skipped — missing {', '.join(missing)}"]
    types = books.account_types(db)
    if not types.of("revenue") and not types.of("expense"):
        return [], []
    rows = [r for r in books.entry_rows(db) if r["entry_number"] != types.opening_entry]
    customers = books.party_matches(db, "customers", "customer_id") if "customers" in columns else {}
    suppliers = books.party_matches(db, "suppliers", "supplier_id") if "suppliers" in columns else {}
    size, tied = Counter(), Counter()
    for r in rows:
        size[r["source"]] += 1
        if (r["entry_number"] in customers or r["entry_number"] in suppliers or r["memo_person"]
                or r["preparer_id"].upper() in ("", "SYSTEM")):
            tied[r["source"]] += 1
    manual_sources = {s for s, n in size.items() if tied[s] < SUBLEDGER_SHARE * n}
    notes = [f"{PATTERN}: {n}" for n in types.notes]
    if not manual_sources:
        return [], notes + [f"{PATTERN}: no manual journal source found (every source names parties or a system "
                            f"preparer)"]
    cal = books.fiscal_calendar(db)
    manual = [r for r in rows if r["source"] in manual_sources and r["preparer_id"].upper() not in ("", "SYSTEM")]
    refs = {}
    for r in manual:
        for ref in (r["entry_number"], r["document_number"]):
            if ref and len(ref) >= 3:
                refs.setdefault(ref.upper(), r)
    sig = {r["entry_number"]: (frozenset(r["debited"]), frozenset(r["credited"])) for r in manual}
    by_mirror = defaultdict(list)
    for r in manual:
        by_mirror[(frozenset(r["credited"]), frozenset(r["debited"]), r["amount"])].append(r)
    history = defaultdict(list)
    candidates = []
    for r in manual:
        end = _end_label(cal, r["date"])
        if end is None:
            history[r["preparer_id"]].append(r)
            continue
        if r["profit"] <= 0:
            continue
        cites = any(t.upper() in refs and refs[t.upper()] is not r and refs[t.upper()]["date"] <= r["date"]
                    for t in r["memo_tokens"])
        mirrors = any(0 <= (r["date"] - o["date"]).days <= REVERSAL_DAYS and o is not r
                      for o in by_mirror[(frozenset(r["debited"]), frozenset(r["credited"]), r["amount"])])
        if cites or mirrors:
            continue
        candidates.append((r, end))
    typical = books.median([r["amount"] for r in manual]) or 1.0
    flagged = defaultdict(list)
    for r, end in candidates:
        same = [o for o in history[r["preparer_id"]] if sig[o["entry_number"]] == sig[r["entry_number"]]]
        if not same:
            extremity = 1.0
        else:
            top = max(o["amount"] for o in same)
            if r["amount"] <= top:
                continue
            extremity = 1 - top / r["amount"]
        flagged[r["preparer_id"]].append((r, end, extremity, len(same)))
    leads = []
    for pid, items in flagged.items():
        items.sort(key=lambda x: (-x[0]["profit"], x[0]["date"], x[0]["entry_number"]))
        total = sum(x[0]["profit"] for x in items)
        score = strength(max(x[2] for x in items), total, typical, len(items))
        if len(items) == 1:
            score = min(score, SINGLE_CAP)
        if score < 0.05:
            continue
        who = people.describe(pid) if people.by_id(pid) else pid
        listed = "; ".join(f"{r['entry_number']} {r['date']} +{money(r['profit'])} profit (end of {end}; "
                           f"{'never posted with these accounts outside period ends' if n == 0 else 'larger than any earlier one'}"
                           f"; debit {', '.join(sorted(r['debited']))} / credit {', '.join(sorted(r['credited']))}; "
                           f"'{r['memo']}')" for r, end, _, n in items)
        summary = (f"Manual journals prepared by {who} raise profit by {money(total)} in the last days of a period, "
                   f"outside this preparer's usual journals: {listed}. Named from the preparer field only, so no "
                   f"candidate person: the journal voucher and change history show who instructed them.")
        leads.append(make_lead(PATTERN, [x[0]["entry_number"] for x in items],
                               request_entry_id=items[0][0]["entry_number"], counterparties=[],
                               candidate_person_ids=[], proving_document_kinds=PROVING, strength=round(score, 4),
                               innocent_checks=INNOCENT, summary=summary,
                               tags=[f"preparer: {pid}"] + sorted({f"period: {end}" for _, end, _, _ in items})))
    leads.sort(key=lambda lead: (-lead.strength, lead.lead_id))
    leads = books.cap_leads(leads, notes, PATTERN)
    return leads, notes
