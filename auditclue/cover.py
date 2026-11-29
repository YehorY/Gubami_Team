"""What no finder sees: ledger strata for the coverage tier, clean reversal pairs, and a per-person rollup (task 39).

All of it is free (the ledger and the staff list) and deterministic. Nothing names the practice company's accounts or
sources: an account's meaning is read from its ledger text plus its chart-of-accounts name, a source's from its name,
and account types (asset, revenue, ...) and the fiscal calendar come from `auditclue.leads.books`.

`strata(db, people)` - the non-routine (source, account class) buckets of the ledger, each with its entries largest
first (`STRATA` lists them and the rule that places an entry). A bucket the ledger does not have is skipped with a
note. `rising_payee`: a supplier's recurring invoices (same day of the month in 6+ months) rising steeply (last third
1.5x the first, Spearman 0.6+). Each entry carries its `series` (payee, else memo form) so a second pick looks at
another series. Each entry carries `preferred` when a rare preparer (few entries of its source) or a senior title (title words,
or the highest authority-matrix limit) prepared or approved it; the selector (`T_COVER`) drops entries a finder
flags, held and reversed ones, and takes the largest plus the largest preferred.

`reversal_pairs(db)` - entries cleanly taken back: a later entry within REVERSAL_DAYS with the same accounts on the
opposite sides for the same amounts (every account's net flipped) and the same counterparty (the same supplier or
customer when the memo names one, else memos that share their name words or cite the other's document number). A
profit-raising entry reversed across a fiscal quarter or year end is NOT netted: sales booked before a period end
and credited after it are the cut-off scheme, not an honest correction.

`companions(db, entries)` - entries whose memo or document number cites one of the given entries' document number.

`people_rollup(db, people, leads, flags)` - per person: the distinct finders whose leads or flags name them, entries
they prepared in a source their department rarely keys, and journals keyed by a senior title. A list for humans and
the opening report; the tiers do not read it.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import date, timedelta

REVERSAL_DAYS = 30
PERIOD_END_DAYS = 5          # a journal posted in the last days of a fiscal quarter ...
AFTER_YEAR_END_DAYS = 10     # ... or the first days after the fiscal year end
CREDIT_AFTER_YEAR_END_DAYS = 45
SYSTEM_SHARE = 0.9           # a source is system-posted when at least this share of its entries has no preparer
SYSTEM_MIN = 50
RARE_SOURCE_SHARE = 0.005    # a source with fewer than this share of all entries is a stratum of its own
RARE_SOURCE_MIN = 5          # ... or fewer than this many
RARE_PREPARER_SHARE = 0.02   # a preparer with at most this share of a source's person-keyed entries (at least 2)
OFF_CYCLE_SHARE = 0.1        # a payroll date with under this share of the median payroll date's entries
KEEP = 60                    # entries kept per stratum (largest) plus KEEP preferred ones
OUTSIDE_SHARE = 0.05         # a department keying under this share of a source's person-keyed entries
SELF_SERVICE_SHARE = 0.05   # a source keyed by this many distinct people per entry is self-service (claims) ...
SELF_SERVICE_MIN = 10        # ... and at least this many people
PEOPLE_TOP = 15

SENIOR_WORDS = re.compile(r"\b(chief|ceo|cfo|coo|cto|president|vice president|vp|svp|evp|director|controller|"
                          r"head of|managing|treasurer|partner|owner|comptroller)\b", re.I)
JOURNAL_SOURCE = re.compile(r"general|journal|manual|adjust|\bgl\b|closing|accrual|reclass|topside|\bjv\b", re.I)
FIXED_ASSET = re.compile(r"fixed asset|property and equipment|\bproperty\b|\bplant\b|equipment|machinery|vehicle|"
                         r"building|\bland\b|\bppe\b|capital work|construction in progress|\bcip\b|capex|tooling|"
                         r"furniture", re.I)
NOT_FIXED_ASSET = re.compile(r"accum|depreciat|amortis|amortiz|expense|repair|maint|\btax\b|rent|lease", re.I)
STOCK = re.compile(r"inventor|\bstock\b|\bstores\b|warehouse", re.I)
STOCK_MEMO = re.compile(r"\bcount|\badjust|write.?(off|down)|shrink|scrap|obsolete|variance|\blost\b|damaged",
                        re.I)
RISING_MIN = 6               # a supplier with at least this many invoices ...
RISING_RATIO = 1.5           # ... whose last third averages this much more than its first third ...
RISING_CORR = 0.6            # ... with amounts rising in rank order (Spearman) at least this much
STOCK_ADJ = re.compile(r"\badj|variance|write|shrink|obsol|scrap|\bcount|\bloss|reserve|provision|damage|"
                       r"impair|spoil|\blost\b", re.I)
COGS = re.compile(r"cost of (goods|sales|revenue)|\bcogs\b", re.I)
PROPERTY = re.compile(r"\brent|lease|\bproperty\b|occupancy|landlord|real estate|premises|building|\bland\b|"
                      r"mortgage", re.I)
PROPERTY_SOURCE = re.compile(r"property|real estate|lease|rent|facilit", re.I)
FINANCE = re.compile(r"\bloan|borrow|facility|credit line|line of credit|\bdebt\b|mortgage|interest|dividend|"
                     r"share capital|share premium|paid.in|\bequity\b|treasury|retained|bond|note payable|"
                     r"intercompany|related party", re.I)
FINANCE_SOURCE = re.compile(r"treasury|financ|loan|\bdebt\b|capital|intercompany", re.I)
PAYABLE = re.compile(r"payable|creditors|\bap\b", re.I)
NOT_TRADE_PAYABLE = re.compile(r"wage|salar|payroll|withhold|\btax\b|dividend|interest|\bvat\b|loan|accrued", re.I)
CASH = re.compile(r"\bcash\b|\bbank\b|checking|current account|petty", re.I)
PAYROLL_SOURCE = re.compile(r"payroll|salar|wage|\bpay run\b", re.I)
PAYROLL_ACCOUNT = re.compile(r"wage|salar|payroll|severance|redundan|termination|bonus|commission", re.I)
PAYROLL_SPECIAL = re.compile(r"severance|redundan|termination|bonus|settlement|ex.gratia", re.I)
REVERSAL_MEMO_WORDS = {"reversal", "reverse", "reversed", "reversing", "void", "voided", "cancel", "cancelled",
                       "canceled", "correction", "correct", "corrected", "credit", "note", "inv", "invoice", "pymt",
                       "payment", "ref", "of", "for", "the", "and", "to", "re", "on", "from", "by", "adj"}
_WORD = re.compile(r"[A-Za-z]{3,}")

# (key, label): the strata in the order the coverage tier serves them
STRATA = [
    ("journal_period_end", "manual and general journals at a period end"),
    ("manual_in_system_source", "person-keyed entries in a source the system otherwise posts"),
    ("fixed_asset_additions", "fixed-asset additions"),
    ("stock_adjustments", "inventory adjustments, write-offs and count entries"),
    ("credit_notes_after_year_end", "revenue reduced after the year end (credit notes)"),
    ("property_rent", "property, lease and rent entries"),
    ("financing", "loan, interest, treasury and equity entries"),
    ("ap_adjustments", "payables reduced without cash (accounts-payable adjustments)"),
    ("payroll_off_cycle", "payroll off the regular cycle, severance and bonuses"),
    ("rising_payee", "a supplier's recurring invoices rising steeply over the year"),
]


# ---------------------------------------------------------------- shared inputs


def account_text(db, accounts) -> dict[str, str]:
    """Ledger account -> its meaning text: the ledger string plus the chart-of-accounts name of the code it holds."""
    from auditclue.leads import query_rows
    from auditclue.people import table_columns

    chart: dict[str, str] = {}
    if {"account", "name"} <= table_columns(db).get("chart_of_accounts", set()):
        for r in query_rows(db, "SELECT toString(account) AS a, toString(name) AS n FROM chart_of_accounts "
                                "ORDER BY a"):
            if r["a"].strip():
                chart[r["a"].strip().lower()] = r["n"]
    out = {}
    codes = sorted(chart, key=lambda c: (-len(c), c))
    for a in accounts:
        low = a.lower().strip()
        name = chart.get(low)
        if name is None:
            name = next((chart[c] for c in codes if re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", low)), "")
        out[a] = f"{a} {name}".strip()
    return out


def _senior_ids(people) -> set[str]:
    if people is None:
        return set()
    finite = people.limits()
    top = finite[-1] if finite else None
    out = set()
    for p in people.persons():
        limit = people.approval_limit(p.title)
        if (limit is not None and (not limit.is_finite() or (top is not None and limit >= top))) \
                or SENIOR_WORDS.search(p.title or ""):
            out.add(p.person_id)
    return out


class _Ledger:
    """The per-entry rows of `books.entry_rows` with account meanings, calendar and parties, computed once."""

    def __init__(self, db, people):
        from auditclue.leads import books

        self.db, self.people = db, people
        self.rows = [r for r in books.entry_rows(db)]
        self.types = books.account_types(db)
        self.cal = books.fiscal_calendar(db)
        accounts = sorted({a for r in self.rows for a, _, _ in r["legs"]})
        self.text = account_text(db, accounts)
        self.opening = self.types.opening_entry
        self.quarter_ends = sorted(self.cal.ends("quarter"))
        self.period_ends = sorted(set(self.cal.ends("month")) | set(self.quarter_ends))
        self.year_ends = sorted(self.cal.ends("year"))
        self.senior = _senior_ids(people)
        self.parties: dict[str, tuple[str, str]] = {}
        for table, column in (("suppliers", "supplier_id"), ("customers", "customer_id")):
            try:
                for e, party in books.party_matches(db, table, column).items():
                    self.parties.setdefault(e, party)
            except Exception:  # noqa: BLE001 - no party table: memos decide  # nosec B110
                pass

    def accounts(self, r, side: str | None = None) -> list[str]:
        if side == "debit":
            return sorted(r["debited"])
        if side == "credit":
            return sorted(r["credited"])
        return sorted(r["debited"] | r["credited"])

    def means(self, account: str, pattern: re.Pattern) -> bool:
        return bool(pattern.search(self.text.get(account, account)))


# ---------------------------------------------------------------- reversals


def _signature(r) -> tuple:
    net: dict[str, float] = defaultdict(float)
    for a, d, c in r["legs"]:
        net[a] += float(d) - float(c)
    return tuple(sorted((a, round(v, 2)) for a, v in net.items() if abs(v) >= 0.005))


def _name_words(memo: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(memo or "")} - REVERSAL_MEMO_WORDS


def _same_counterparty(a, b, parties) -> bool:
    ma, mb = a.get("memo_person") or "", b.get("memo_person") or ""
    if ma and mb and ma != mb:  # task 51: two employees' claims (their numbers are no name words)
        return False
    pa, pb = parties.get(a["entry_number"]), parties.get(b["entry_number"])
    if pa and pb:
        return pa[0] == pb[0]
    doc_a, doc_b = a.get("document_number") or "", b.get("document_number") or ""
    if (doc_a and doc_a.lower() in (b.get("memo") or "").lower()) or (doc_b and doc_b.lower() in
                                                                     (a.get("memo") or "").lower()):
        return True
    if pa or pb:  # one names a party: the other must name it too
        name = (pa or pb)[1].lower()
        other = b if pa else a
        return bool(name) and name in (other.get("memo") or "").lower()
    wa, wb = _name_words(a.get("memo", "")), _name_words(b.get("memo", ""))
    if not wa and not wb:
        return True  # neither names anyone: the accounts and amounts decide
    return bool(wa & wb) and len(wa & wb) >= 0.5 * min(len(wa), len(wb))


def _raises_profit(r) -> bool:
    """Revenue credited, else a cost credited: the profit-raising side of period_shift's cut-off pairs (`_effect`)."""
    if abs(r.get("revenue_net", 0)) >= 0.01:
        return r["revenue_net"] > 0
    return r.get("expense_net", 0) <= -0.01


def _crosses(first: date, later: date, ends: list[date]) -> bool:
    return any(first <= e < later for e in ends)


def reversal_pairs(db, people=None, *, days: int = REVERSAL_DAYS, ledger: _Ledger | None = None) -> dict:
    """{"pairs": {entry: partner} (both sides), "kept": [{entry, partner, why}] (cut-off pairs not netted),
    "days": days}."""
    led = ledger or _Ledger(db, people)
    by_sig: dict[tuple, list[dict]] = defaultdict(list)
    sigs = {}
    for r in led.rows:
        if r["entry_number"] == led.opening:
            continue
        sig = _signature(r)
        if not sig:
            continue
        sigs[r["entry_number"]] = sig
        by_sig[sig].append(r)
    for items in by_sig.values():
        items.sort(key=lambda x: (x["date"], x["entry_number"]))
    pairs: dict[str, str] = {}
    kept: list[dict] = []
    consumed: set[str] = set()  # both sides of a kept cut-off pair
    for r in sorted(led.rows, key=lambda x: (x["date"], x["entry_number"])):
        e = r["entry_number"]
        if e in pairs or e in consumed or e not in sigs:
            continue
        mirror = tuple(sorted((a, -v) for a, v in sigs[e]))
        for m in by_sig.get(mirror, []):
            f = m["entry_number"]
            if f == e or f in pairs or f in consumed:
                continue
            gap = (m["date"] - r["date"]).days
            if gap < 0:
                continue
            if gap > days:
                break
            if not _same_counterparty(r, m, led.parties):
                continue
            # a profit-raising entry (revenue or a cost credited) taken back after a month, quarter or year end is the
            # cut-off scheme (period_shift's own pairs), not netted (task 51: revenue alone missed cost cut-offs)
            if _raises_profit(r) and _crosses(r["date"], m["date"], led.period_ends):
                kept.append({"entry": e, "partner": f, "why": f"profit raised {r['date']} and taken back {m['date']}, "
                                                             f"across a period end: the cut-off scheme, not netted"})
                consumed.update((e, f))
                break
            pairs[e], pairs[f] = f, e
            break
    return {"pairs": pairs, "kept": kept, "days": days}


# ---------------------------------------------------------------- strata


def _period_end(d: date, led: _Ledger) -> bool:
    for q in led.quarter_ends:  # the last days of a quarter and the first days after it (post-closing adjustments)
        if q - timedelta(days=PERIOD_END_DAYS - 1) <= d <= q + timedelta(days=PERIOD_END_DAYS):
            return True
    return any(y < d <= y + timedelta(days=AFTER_YEAR_END_DAYS) for y in led.year_ends)


def _after_year_end(d: date, led: _Ledger) -> bool:
    return any(y < d <= y + timedelta(days=CREDIT_AFTER_YEAR_END_DAYS) for y in led.year_ends)


def _classify(led: _Ledger) -> tuple[dict[str, list[dict]], dict[str, str], list[str]]:
    """stratum key -> entry rows, stratum key -> label, and notes."""
    notes: list[str] = []
    labels = dict(STRATA)
    rows = [r for r in led.rows if r["entry_number"] != led.opening and r["amount"] > 0]
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_source[r["source"]].append(r)
    total = len(rows) or 1
    system_sources = {s for s, items in by_source.items() if len(items) >= SYSTEM_MIN
                      and sum(1 for r in items if not r["preparer_id"]) >= SYSTEM_SHARE * len(items)}
    journal_sources = {s for s in by_source if JOURNAL_SOURCE.search(s or "")}
    if not journal_sources:
        notes.append("no ledger source is named like a general or manual journal: the period-end journal stratum "
                     "uses every person-keyed entry of a source that is not system-posted")
    payroll_sources = {s for s in by_source if PAYROLL_SOURCE.search(s or "")}
    types = led.types.types
    accounts = sorted(led.text)

    def having(test) -> frozenset:
        return frozenset(a for a in accounts if test(a))

    fixed_asset = having(lambda a: led.means(a, FIXED_ASSET) and not led.means(a, NOT_FIXED_ASSET)
                         and types.get(a, "asset") == "asset")
    stock_adj = having(lambda a: led.means(a, STOCK) and led.means(a, STOCK_ADJ))
    stock_asset = having(lambda a: led.means(a, STOCK) and types.get(a) == "asset")
    other_expense = having(lambda a: types.get(a) == "expense" and not led.means(a, COGS))
    revenue = frozenset(led.types.of("revenue"))
    property_ = having(lambda a: led.means(a, PROPERTY))
    finance = having(lambda a: led.means(a, FINANCE))
    payable = having(lambda a: led.means(a, PAYABLE) and not led.means(a, NOT_TRADE_PAYABLE))
    cash = having(lambda a: led.means(a, CASH)) | frozenset(led.types.cash)
    payroll_acct = having(lambda a: led.means(a, PAYROLL_ACCOUNT))
    payroll_special = having(lambda a: led.means(a, PAYROLL_SPECIAL))
    property_sources = {s for s in by_source if PROPERTY_SOURCE.search(s or "")}
    finance_sources = {s for s in by_source if FINANCE_SOURCE.search(s or "")}
    payroll_rows = [r for r in rows if r["source"] in payroll_sources or not payroll_acct.isdisjoint(r["debited"])
                    or not payroll_acct.isdisjoint(r["credited"])]
    per_date = Counter(r["date"] for r in payroll_rows)
    median_date = sorted(per_date.values())[len(per_date) // 2] if per_date else 0
    payroll_ids = {r["entry_number"] for r in payroll_rows}
    out: dict[str, list[dict]] = {k: [] for k, _ in STRATA}
    for r in rows:
        src, d = r["source"], r["date"]
        debited, credited = r["debited"], r["credited"]
        every = debited | credited
        journal = src in journal_sources if journal_sources else (src not in system_sources and bool(r["preparer_id"]))
        if journal and _period_end(d, led):
            out["journal_period_end"].append(r)
        if src in system_sources and r["preparer_id"]:
            out["manual_in_system_source"].append(r)
        if not fixed_asset.isdisjoint(debited):
            out["fixed_asset_additions"].append(r)
        if not stock_adj.isdisjoint(every) or (not stock_asset.isdisjoint(credited)
                                               and not other_expense.isdisjoint(debited)) \
                or (not stock_asset.isdisjoint(every) and STOCK_MEMO.search(r.get("memo") or "")):
            out["stock_adjustments"].append(r)
        if r.get("revenue_net", 0) < 0 and not revenue.isdisjoint(debited) and _after_year_end(d, led):
            out["credit_notes_after_year_end"].append(r)
        if src in property_sources or not property_.isdisjoint(every):
            out["property_rent"].append(r)
        if src in finance_sources or not finance.isdisjoint(every):
            out["financing"].append(r)
        if not payable.isdisjoint(debited) and cash.isdisjoint(credited):
            out["ap_adjustments"].append(r)
        if r["entry_number"] in payroll_ids and (not payroll_special.isdisjoint(every)
                                                 or (median_date and per_date[d] < OFF_CYCLE_SHARE * median_date)):
            out["payroll_off_cycle"].append(r)
    out["rising_payee"] = _rising_payees(rows, led, payable)
    for s in sorted(by_source, key=lambda x: (x or "")):
        if 0 < len(by_source[s]) < max(RARE_SOURCE_SHARE * total, RARE_SOURCE_MIN):
            key = f"rare_source:{s}"
            out[key] = list(by_source[s])
            labels[key] = f"entries of the rarely used source {s or '(blank)'}"
    for key in list(out):
        if not out[key]:
            notes.append(f"stratum {key} ({labels.get(key, key)}): no entry of this kind in this ledger, skipped")
            del out[key]
    return out, labels, notes


def _spearman(values: list[float]) -> float:
    n = len(values)
    order = sorted(range(n), key=lambda i: (values[i], i))
    rank = [0] * n
    for position, i in enumerate(order):
        rank[i] = position
    mean = (n - 1) / 2
    num = sum((i - mean) * (rank[i] - mean) for i in range(n))
    den = sum((i - mean) ** 2 for i in range(n))
    return num / den if den else 0.0


def _rising_payees(rows: list[dict], led: _Ledger, payable: frozenset) -> list[dict]:
    """Recurring invoices (a trade payable credited, the same day of the month in at least RISING_MIN months) of one
    supplier whose amounts rise steeply over time: prices that drift up for one supplier, without item-level data
    (field guide). The supplier's other invoices do not dilute the series."""
    by_party: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        party = led.parties.get(r["entry_number"])
        if party and not payable.isdisjoint(r["credited"]):
            by_party[party[0]].append(r)
    out = []
    for party in sorted(by_party):
        by_day: dict[int, list[dict]] = defaultdict(list)
        for r in by_party[party]:
            by_day[r["date"].day].append(r)
        for day in sorted(by_day):
            items = sorted(by_day[day], key=lambda x: (x["date"], x["entry_number"]))
            if len({(x["date"].year, x["date"].month) for x in items}) < RISING_MIN:
                continue
            third = len(items) // 3
            first = sum(x["amount"] for x in items[:third]) / third
            last = sum(x["amount"] for x in items[-third:]) / third
            if first > 0 and last >= RISING_RATIO * first and _spearman([x["amount"] for x in items]) >= RISING_CORR:
                out += items
    return out


def _preferred(r, led: _Ledger, keyers: dict[str, Counter]) -> str:
    why = []
    if r["preparer_id"] and r["preparer_id"] == r["approver_id"]:
        why.append(f"prepared and approved by the same person ({r['preparer_id']})")
    for role, pid in (("prepared", r["preparer_id"]), ("approved", r["approver_id"])):
        if pid and pid in led.senior:
            person = led.people.by_id(pid) if led.people is not None else None
            why.append(f"{role} by a senior title ({person.title if person else pid})")
    pid = r["preparer_id"]
    counts = keyers.get(r["source"], Counter())
    if pid and counts:
        limit = max(2, math.floor(RARE_PREPARER_SHARE * sum(counts.values())))
        if counts[pid] <= limit and len(counts) > 1:
            why.append(f"keyed by {pid}, who keyed {counts[pid]} of the {sum(counts.values())} person-keyed "
                       f"entries of {r['source']}")
    return "; ".join(why)


def strata(db, people=None, *, ledger: _Ledger | None = None, reversed_pairs: dict | None = None) -> dict:
    """{"strata": [{key, label, size, reversed, entries: [{entry_id, amount, source, date, preparer_id,
    approver_id, preferred}]}], "notes": [...]} - entries largest first (KEEP of them, plus up to KEEP preferred);
    reversed entries are counted, and marked, not dropped (the selector drops them)."""
    led = ledger or _Ledger(db, people)
    pairs = (reversed_pairs or {}).get("pairs", {})
    by_key, labels, notes = _classify(led)
    keyers: dict[str, Counter] = defaultdict(Counter)
    for r in led.rows:
        if r["preparer_id"]:
            keyers[r["source"]][r["preparer_id"]] += 1
    order = [k for k, _ in STRATA] + sorted(k for k in by_key if k.startswith("rare_source:"))
    out = []
    for key in order:
        if key not in by_key:
            continue
        items = sorted(by_key[key], key=lambda r: (-r["amount"], r["date"], r["entry_number"]))
        rows = []
        pref_kept = 0
        for i, r in enumerate(items):
            pref = _preferred(r, led, keyers)
            if i >= KEEP and (not pref or pref_kept >= KEEP):
                continue
            pref_kept += bool(pref)
            party = led.parties.get(r["entry_number"])
            rows.append({"entry_id": r["entry_number"], "amount": r["amount"], "source": r["source"],
                         "series": f"party:{party[0]}" if party else f"memo:{r.get('family') or ''}",
                         "date": str(r["date"]), "preparer_id": r["preparer_id"], "approver_id": r["approver_id"],
                         "preferred": pref, "reversed": r["entry_number"] in pairs})
        out.append({"key": key, "label": labels.get(key, key), "size": len(items),
                    "reversed": sum(1 for r in items if r["entry_number"] in pairs), "entries": rows})
    return {"strata": out, "notes": notes}


def coverage_inputs(db, people=None) -> dict:
    """Strata and reversal pairs in one pass over the entry rows (what the loop loads in `prepare`)."""
    led = _Ledger(db, people)
    rev = reversal_pairs(db, people, ledger=led)
    found = strata(db, people, ledger=led, reversed_pairs=rev)
    return {"strata": found["strata"], "notes": found["notes"], "reversed": rev["pairs"], "kept": rev["kept"]}


# ---------------------------------------------------------------- people


def people_rollup(db, people, leads, flags: dict[str, dict[str, dict]] | None = None, *, top: int = PEOPLE_TOP,
                  ledger: _Ledger | None = None) -> list[dict]:
    """Per person, best first: distinct finders whose leads name them as a candidate or whose flagged entries they
    prepared or approved; entries they prepared in a source their department keys under OUTSIDE_SHARE of; journals
    (journal-named or person-keyed entries of a system-posted source) prepared by a senior title. Each row: person_id,
    name, title, department, finders, weak_flags, outside_department, senior_journals, score, best_entry, why."""
    led = ledger or _Ledger(db, people)
    by_id = {r["entry_number"]: r for r in led.rows}
    finders: dict[str, set[str]] = defaultdict(set)
    flagged_by: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))  # person -> entry -> finders
    for lead in leads:
        for pid in lead.candidate_person_ids:
            finders[pid].add(lead.pattern)
        for e in (lead.flagged_entry_ids or {e: "" for e in lead.entry_ids}):
            r = by_id.get(e)
            for pid in ({r["preparer_id"], r["approver_id"]} - {""}) if r else ():
                finders[pid].add(lead.pattern)
                flagged_by[pid][e].add(lead.pattern)
    for e, per in (flags or {}).items():
        r = by_id.get(e)
        for pid in ({r["preparer_id"], r["approver_id"]} - {""}) if r else ():
            for f in per:
                finders[pid].add(f)
                flagged_by[pid][e].add(f)
    dept = {p.person_id: (p.department or "").strip() for p in people.persons()} if people is not None else {}
    keyed: dict[str, Counter] = defaultdict(Counter)  # source -> department -> person-keyed entries
    for r in led.rows:
        if r["preparer_id"]:
            keyed[r["source"]][dept.get(r["preparer_id"], "")] += 1
    sizes = Counter(r["source"] for r in led.rows)
    system = {s for s, c in sizes.items() if c >= SYSTEM_MIN and sum(keyed[s].values()) <= (1 - SYSTEM_SHARE) * c}
    who: dict[str, set[str]] = defaultdict(set)
    for r in led.rows:
        if r["preparer_id"]:
            who[r["source"]].add(r["preparer_id"])
    keyers = {s: len(who[s]) for s in sizes}
    self_service = {s for s in sizes if keyers[s] >= max(SELF_SERVICE_MIN,
                                                          SELF_SERVICE_SHARE * sum(keyed[s].values()))}
    outside: dict[str, list[dict]] = defaultdict(list)
    senior_journals: dict[str, list[dict]] = defaultdict(list)
    for r in led.rows:
        pid = r["preparer_id"]
        if not pid or r["entry_number"] == led.opening:
            continue
        d = dept.get(pid, "")
        counts = keyed[r["source"]]
        if d and r["source"] not in self_service and counts[d] < OUTSIDE_SHARE * sum(counts.values()):
            outside[pid].append(r)
        if pid in led.senior and (JOURNAL_SOURCE.search(r["source"] or "") or r["source"] in system):
            senior_journals[pid].append(r)
    rows = []
    for pid in sorted(set(finders) | set(outside) | set(senior_journals)):
        if people is not None and people.by_id(pid) is None:
            continue
        person = people.by_id(pid) if people is not None else None
        n_flags, n_out, n_sen = len(finders.get(pid, ())), len(outside.get(pid, ())), len(senior_journals.get(pid, ()))
        score = n_flags + (1 if n_out else 0) + (1 if n_sen else 0)
        flagged = sorted(flagged_by.get(pid, {}).items(), key=lambda kv: (-len(kv[1]), -by_id[kv[0]]["amount"], kv[0]))
        if flagged:
            best, why = flagged[0][0], f"flagged by {', '.join(sorted(flagged[0][1]))}"
        elif n_out:
            r = max(outside[pid], key=lambda x: (x["amount"], x["entry_number"]))
            best, why = r["entry_number"], f"keyed in {r['source']}, outside {dept.get(pid) or 'their department'}"
        elif n_sen:
            r = max(senior_journals[pid], key=lambda x: (x["amount"], x["entry_number"]))
            best, why = r["entry_number"], f"journal keyed by a senior title in {r['source']}"
        else:
            best, why = "", "named as a candidate by a finder"
        rows.append({"person_id": pid, "name": person.name if person else "", "title": person.title if person else "",
                     "department": dept.get(pid, ""), "finders": sorted(finders.get(pid, ())), "weak_flags": n_flags,
                     "outside_department": n_out, "senior_journals": n_sen, "score": score, "best_entry": best,
                     "why": why})
    rows.sort(key=lambda r: (-r["score"], -r["weak_flags"], -r["outside_department"], -r["senior_journals"],
                             r["person_id"]))
    return rows[:top] if top else rows


# ---------------------------------------------------------------- companions

_DOC_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_.-]*[0-9][A-Za-z0-9/_.-]*")


def companions(db, entries) -> dict[str, list[str]]:
    """Entry -> other entries whose memo or document number cites its document number (a cost-of-sales relief that
    names the sale's invoice, a payment that names the invoice), for the given entries; free (the ledger)."""
    from auditclue.leads import books

    rows = books.entry_rows(db)
    wanted = set(entries)
    doc_of = {r["entry_number"]: r["document_number"].upper() for r in rows
              if r["entry_number"] in wanted and len(r.get("document_number") or "") >= 4
              and any(ch.isdigit() for ch in r["document_number"])}
    by_doc: dict[str, list[str]] = defaultdict(list)
    for e, doc in doc_of.items():
        by_doc[doc].append(e)
    out: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        cited = {t.upper().rstrip(".") for t in _DOC_TOKEN.findall(r.get("memo") or "")}
        cited.add((r.get("document_number") or "").upper())
        for doc in cited & by_doc.keys():
            for e in by_doc[doc]:
                if e != r["entry_number"]:
                    out[e].add(r["entry_number"])
    return {e: sorted(v) for e, v in sorted(out.items())}
