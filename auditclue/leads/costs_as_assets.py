"""costs_as_assets: everyday costs booked to an asset account, so profit looks higher.

Asset accounts come from the account types (`books.account_types`: the chart's type column, else the
opening entry); cash and receivable accounts are excluded, which leaves stock, equipment, projects and
similar accounts that can hold a cost.

Signal 1 - a supplier's posting that does not fit its history (tag `supplier_history`). A purchase is
an entry that debits an expense or asset account and credits anything else. Suppliers are matched
from the supplier list (else the memo's first two words, with a note). For each purchase debiting an
asset account, the supplier's other purchases give its history: when at least EXPENSE_SHARE of them
(and at least MIN_HISTORY) went to expense accounts, the asset posting is out of pattern.
extremity = expense share of the history * (1 if the amount lies inside the supplier's own expense
amounts, else 0.6) * (1 if posted in the last days of a quarter or year, else 0.8);
strength = common strength(extremity, total, typical asset purchase, k), a single posting capped at
SINGLE_CAP unless it lies at a period end inside the supplier's expense amounts. A supplier that
always bills assets (a machine builder) or splits its bills between stock and costs never trips it.

Signal 2 - reclassification from expense to asset (tag `reclass`): an entry that only debits asset
accounts and credits expense accounts, on account pairs never booked the other way (stock count gains
on an account that also takes count losses are adjustments). extremity 1 in the last days of a quarter
or year, 0.5 otherwise; an entry later taken back (same accounts, same amount the other way) is dropped as a
corrected error. One lead per entry.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from auditclue.leads import finder, make_lead, money, strength
from auditclue.leads import books
from auditclue.models import Lead
from auditclue.people import PeopleGraph, table_columns

PATTERN = "costs_as_assets"
EXPENSE_SHARE = 0.8
MIN_HISTORY = 4
SINGLE_CAP = 0.3
REQUIRES = ["ledger_lines.entry_number", "ledger_lines.posting_date", "ledger_lines.account",
            "ledger_lines.debit", "ledger_lines.credit"]
PROVING = ["supplier_invoice", "purchase_order", "goods_receipt", "ap_voucher", "journal_voucher",
           "entry_change_history", "entry_correspondence"]
INNOCENT = [
    "A real capital project: board resolution, capital approval or asset register entry for this purchase.",
    "The invoice is for equipment or a lasting improvement, not running costs (check the invoice lines).",
    "The posting was corrected later (a reclassification back to expense).",
]


def _period_end_days(cal: books.Calendar, d) -> str | None:
    for level in ("year", "quarter"):
        for p in cal.periods(level):
            if p.start <= d <= p.end:
                w = max(3, min(10, round(p.days / 6)))
                if d > p.end - timedelta(days=w):
                    return p.label
                break
    return None


def _supplier_key(row, parties):
    if parties is not None:
        hit = parties.get(row["entry_number"])
        return (hit[0], f"{hit[1]} ({hit[0]})") if hit else None
    words = [w for w in row["memo"].split() if not any(ch.isdigit() for ch in w)][:2]
    return ("memo:" + " ".join(words).lower(), " ".join(words)) if words else None


@finder(PATTERN, requires=REQUIRES, needs_prepared=False)
def find(db, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    columns = table_columns(db)
    missing = [r for r in REQUIRES if r.partition(".")[2] not in columns.get(r.partition(".")[0], set())]
    if missing:
        return [], [f"{PATTERN}: skipped — missing {', '.join(missing)}"]
    types = books.account_types(db)
    assets = types.of("asset") - types.cash - types.receivable
    expenses = types.of("expense")
    if not assets or not expenses:
        return [], []
    rows = [r for r in books.entry_rows(db) if r["entry_number"] != types.opening_entry]
    notes = [f"{PATTERN}: {n}" for n in types.notes]
    cal = books.fiscal_calendar(db)
    parties = books.party_matches(db, "suppliers", "supplier_id") if "suppliers" in columns else None
    if parties is not None and not parties:
        parties = None
    if parties is None:
        notes.append(f"{PATTERN}: no supplier list matched; suppliers are keyed by the memo's first words")
    purchases = defaultdict(list)
    reclasses = []
    for r in rows:
        debit_targets = r["debited"] & (assets | expenses)
        if not debit_targets:
            continue
        if r["debited"] <= assets and r["credited"] and r["credited"] <= expenses:
            reclasses.append(r)
            continue
        if r["credited"] & (assets | expenses):
            continue  # internal transfers and reversals are not purchases
        key = _supplier_key(r, parties)
        if key:
            purchases[key].append(r)
    asset_amounts = [r["amount"] for lst in purchases.values() for r in lst if r["debited"] & assets]
    typical = books.median(asset_amounts) or books.median([r["amount"] for r in rows]) or 1.0
    leads = []
    for (key, label), lst in purchases.items():
        flagged = []
        for r in lst:
            if not r["debited"] & assets:
                continue
            others = [o for o in lst if o is not r]
            exp_others = [o for o in others if o["debited"] <= expenses]
            if len(exp_others) < MIN_HISTORY or len(exp_others) < EXPENSE_SHARE * len(others):
                continue
            share = len(exp_others) / len(others)
            amounts = sorted(o["amount"] for o in exp_others)
            in_profile = amounts[0] <= r["amount"] <= amounts[-1]
            end = _period_end_days(cal, r["date"])
            extremity = share * (1.0 if in_profile else 0.6) * (1.0 if end else 0.8)
            flagged.append((r, extremity, in_profile, end, len(exp_others), len(others)))
        if not flagged:
            continue
        total = sum(f[0]["amount"] for f in flagged)
        extremity = max(f[1] for f in flagged)
        score = strength(extremity, total, typical, len(flagged))
        if len(flagged) == 1 and not (flagged[0][2] and flagged[0][3]):
            score = min(score, SINGLE_CAP)
        flagged.sort(key=lambda f: (-f[1], f[0]["date"], f[0]["entry_number"]))
        accounts = sorted({a for f in flagged for a in f[0]["debited"] & assets})
        listed = "; ".join(f"{f[0]['entry_number']} {f[0]['date']} {money(f[0]['amount'])}"
                           f"{' (end of ' + f[3] + ')' if f[3] else ''}"
                           f"{'' if f[2] else ' (amount outside its usual bills)'}" for f in flagged)
        summary = (f"{label}: {len(flagged)} bill(s) debited to asset account(s) {', '.join(accounts)} although "
                   f"{flagged[0][4]} of its other {flagged[0][5]} bills went to expense accounts; total "
                   f"{money(total)}. Entries: {listed}. The ledger ties no person to these entries beyond the "
                   f"preparer field, so no candidate.")
        leads.append(make_lead(PATTERN, [f[0]["entry_number"] for f in flagged],
                               request_entry_id=flagged[0][0]["entry_number"],
                               counterparties=[label], candidate_person_ids=[], proving_document_kinds=PROVING,
                               strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
                               tags=["supplier_history"]))
    taken_back = {(frozenset(r["debited"]), frozenset(r["credited"]), r["amount"]) for r in rows}
    # pairs also booked the other way (asset credited, expense debited) are two-way adjustment flows,
    # such as stock count gains and losses, not reclassifications
    two_way = {(a, e) for r in rows for a in r["credited"] & assets for e in r["debited"] & expenses}
    for r in reclasses:
        if any((a, e) in two_way for a in r["debited"] for e in r["credited"]):
            continue
        if (frozenset(r["credited"]), frozenset(r["debited"]), r["amount"]) in taken_back:
            later = [o for o in rows if o["debited"] == r["credited"] and o["credited"] == r["debited"]
                     and o["amount"] == r["amount"] and o["date"] >= r["date"]]
            if later:
                continue
        end = _period_end_days(cal, r["date"])
        extremity = 1.0 if end else 0.5
        score = strength(extremity, r["amount"], typical, 1)
        who = r["preparer_id"]
        summary = (f"Reclassification {r['entry_number']} on {r['date']}: {money(r['amount'])} moved from expense "
                   f"{', '.join(sorted(r['credited']))} to asset {', '.join(sorted(r['debited']))}"
                   f"{' in the last days of ' + end if end else ''}; memo '{r['memo']}'. Prepared by "
                   f"{people.describe(who) if who and people.by_id(who) else who or 'nobody recorded'} "
                   f"(the preparer field only, so no candidate).")
        leads.append(make_lead(PATTERN, [r["entry_number"]], request_entry_id=r["entry_number"], counterparties=[],
                               candidate_person_ids=[], proving_document_kinds=["journal_voucher",
                                                                                 "entry_change_history",
                                                                                 "entry_correspondence"],
                               strength=round(score, 4), innocent_checks=INNOCENT, summary=summary,
                               tags=["reclass"] + ([f"period: {end}"] if end else [])))
    leads = books.cap_leads(leads, notes, PATTERN)
    return leads, notes
