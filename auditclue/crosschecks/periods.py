"""Cross-checks for schemes that make the books look better (no money taken): held documents that
contradict when or where an entry was booked, and documents an investigator still has to obtain.

A document that is merely NOT HELD is never a contradiction. Such a finding is conduct-only
(contradiction 0, severity at most UNRESOLVED_SEVERITY) and carries in `severity_components`
`unresolved` ("<document> not held") and `request_entry_id` (the entry whose request would return it).

- revenue_before_delivery (contradiction): an entry credits revenue while the held shipment/dispatch
  dates of its goods all (or partly: the late share of the rows) fall after the end of the fiscal
  quarter/year it was booked in; a month end inside a quarter counts for less. Only shipped/dispatched
  dates count (not requested, expected or delivered-to-customer dates). A held advance-billing contract
  whose term covers the invoice date explains it (no mismatch); an expired one is reported as such.
- credit_after_period_no_return (unresolved): revenue taken back in a later fiscal quarter than its sale,
  with no held record of the goods coming back. A credit entry that itself restocks the goods (an asset
  debited against an expense credited) is a return and is not reported.
- costs_booked_as_asset (unresolved): an asset account that is never relieved to an expense (a fixed
  asset or project, not stock) is debited while every line of the held invoice reads as running costs;
  installation and commissioning are exempt; the capital approval is not held.
- writeoff_without_count (unresolved): stock/assets (not receivables) moved to an expense outside the
  account's routine flow, the amount being the expense leg, with no held count record or approval.

Candidates come only from an established instruction about THIS entry's timing (a message or statement
by the person that names the entry's invoice/entry number and asks to release, date or book it) or, task 26,
from their own override of the billing release (sales_order "Billing release overridden by") when no other
person's written instruction names the entry. A person who changed the entry, or overrode the release on
someone else's written instruction, is context; so are the ledger Preparer and a voucher's "Prepared by".
costs_booked_as_asset is a contradiction (not unresolved) when the entry's own voucher or invoice codes the
cost to an expense account of the chart; its candidates are the people whose instruction names the entry.

Speed: everything the checks need from the ledger (the held entries, the entries their documents name,
the routine flows) is read once per Context in a few queries limited to those entries; account types
and the fiscal calendar come from leads/books.py, cached by the data's identity across sessions.
"""

import re
from collections import defaultdict
from datetime import timedelta

from auditclue.crosschecks.base import MISSING, REVERSED, Severity, crosscheck, fact_date, to_date
from auditclue.crosschecks.context import Context

SHIP_LABEL = re.compile(r"\b(shipped|dispatched|despatched|dispatch date|shipment date|date shipped|ship date)\b",
                        re.I)
NOT_SHIP = re.compile(r"\b(request\w*|expect\w*|planned|promised|due|estimated|target)\b", re.I)
RETURN_WORDS = re.compile(r"\b(return\w*|received back)\b", re.I)
RUNNING_COST_WORDS = re.compile(
    r"\b(hours?|labou?r|clean\w*|repairs?|maintenance|servic\w*|consumables?|supplies|guarding|fees?|"
    r"subscriptions?|rent|travel|utilit\w*|polish|insurance|consult\w*|advisory|recharged?|"
    r"call[- ]?out|inspection|training)\b", re.I)
CAPITALISABLE_WORDS = re.compile(r"\b(install\w*|commission\w*|freight[- ]in|construction|upgrade)\b", re.I)
CAPITAL_WORDS = re.compile(r"\b(capital|capex|capitali[sz]\w*|asset register|fixed asset addition)\b", re.I)
COUNT_WORDS = re.compile(r"\b(count\w*|disposal|scrap\w*|write-?off)\b", re.I)
DESCRIPTION_KEY = re.compile(r"descr|item text|particulars", re.I)
# task 26: the account a voucher or invoice codes the cost to ("Expense account: X200 Upkeep and cleaning")
CODING_LABEL = re.compile(r"expense account|gl (account|code)|general ledger account|account cod\w*|nominal (account|code)|"
                          r"cost (type|account)|coded to|charge to|booking account|expense type", re.I)
OPEX_WORDS = re.compile(r"\b(operating expense|opex|revenue expenditure|period cost|running cost)\b", re.I)
MESSAGE_KINDS = ("sent_message", "statement", "received_message")
CONTRACT_TYPE_KEY = re.compile(r"contract type|agreement type|type of contract", re.I)
ADVANCE = re.compile(r"advance|bill[- _]?and[- _]?hold|prepay", re.I)
TERM_START_KEY = re.compile(r"term start|valid from|start date|effective from", re.I)
TERM_END_KEY = re.compile(r"term end|valid to|valid until|end date|expir\w*", re.I)
INSTRUCT = re.compile(r"\b(release|dated?|this (month|quarter|period|year)|before the (month|quarter|year)|"
                      r"book (it|this)|count(s)? (this|in)|overrid\w*)\b", re.I)
# task 44: an instruction to book a cost as an asset names no period ("Please capitalise INV-1 as plant")
CAPITALISE_INSTRUCT = re.compile(r"\b(capitali[sz]\w*|capex|fixed assets?|asset account|asset register|"
                                 r"(code|book|post|put)\b.{0,40}\b(asset|plant|equipment|capital|project)\w*)", re.I)
ASSET_INSTRUCT = re.compile(f"{INSTRUCT.pattern}|{CAPITALISE_INSTRUCT.pattern}", re.I)
ORDER_REF_LABEL = re.compile(r"order|invoice|\bpo\b|\bso\b|reference|ref\b|document n", re.I)
REF_SHAPE = re.compile(r"^[A-Za-z]{1,6}-[\w.-]*\d[\w.-]*$")
RELEASE_FIELD = re.compile(r"release|hold|status|posting|date", re.I)
CREDIT_HORIZON_DAYS = 120  # a credit this long after its sale is no longer "just after" the period
UNRESOLVED_SEVERITY = 0.3
MONTH_WEIGHT = 0.5  # a month end inside a quarter matters less than a quarter or year end

CUTOFF_INNOCENT = [
    "bill-and-hold or advance billing under a signed customer agreement (revenue policy)",
    "the dispatch row is a re-delivery or a later copy: check the dispatch log for the original shipment",
    REVERSED,
]
CREDIT_INNOCENT = [
    "a genuine return whose goods-received record was not among the documents held",
    "a price or billing correction agreed with the customer, documented in correspondence",
    MISSING,
]
ASSET_INNOCENT = [
    "the work is part of a capital project approved elsewhere (board resolution, capital approval form)",
    "the lines describe installation or commissioning of a new asset, which may be capitalised",
    MISSING,
]
WRITEOFF_INNOCENT = [
    "a routine count adjustment whose count sheet was not among the documents held",
    "a documented disposal of damaged or obsolete items",
    MISSING,
]


class _NoLedger(Exception):
    pass


def _guard(func):
    def wrapped(ctx: Context):
        try:
            return func(ctx)
        except _NoLedger:
            return []
    wrapped.__doc__ = func.__doc__
    wrapped.__name__ = func.__name__
    return wrapped


def _q(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


class _Index:
    """What the four checks need, read once per Context."""

    def __init__(self, ctx: Context):
        from auditclue.leads import books
        db = ctx.ledger.db
        with books.pinned(db):
            self.types = books.account_types(db)
            self.cal = books.fiscal_calendar(db)
            self.store = books._cache(db)
        t = self.types
        self.rev, self.exp = t.of("revenue"), t.of("expense")
        self.fixed = t.of("asset") - t.cash - t.receivable
        self.held = {e for f in ctx.facts for e in f.entry_ids}
        refs = {(f.value or "").strip().upper() for f in ctx.facts
                if f.kind in ("field", "line") and f.value and 3 <= len(f.value.strip()) <= 40}
        refs |= {e.upper() for e in self.held}
        ref_list = ", ".join(_q(r) for r in sorted(refs)) or "''"
        line_cols = ctx.ledger._query("SELECT name FROM system.columns WHERE database = currentDatabase() "
                                      "AND table = 'ledger_lines'")
        cols = {r["name"] for r in line_cols}
        if not {"entry_number", "account", "debit", "credit", "posting_date"} <= cols:
            raise _NoLedger
        doc = "document_number" if "document_number" in cols else "''"
        rows = ctx.ledger._query(f"""
SELECT entry_number, toString(min(posting_date)) AS d, min({doc}) AS doc,
       arraySort(groupArray((toString(account), toFloat64(debit), toFloat64(credit)))) AS legs
FROM ledger_lines
WHERE upper(entry_number) IN ({ref_list}) OR upper({doc}) IN ({ref_list})
GROUP BY entry_number ORDER BY entry_number""")
        self.rows = {}
        for r in rows:
            legs = [(a, d, c) for a, d, c in r["legs"]]
            row = {"entry": r["entry_number"], "date": to_date(r["d"]), "doc": (r["doc"] or "").strip(), "legs": legs,
                   "debited": {a for a, d, _ in legs if d > 0}, "credited": {a for a, _, c in legs if c > 0}}
            row["revenue"] = round(sum(c - d for a, d, c in legs if a in self.rev), 2)
            row["expense_leg"] = round(sum(d - c for a, d, c in legs if a in self.exp), 2)
            row["restocks"] = bool(row["debited"] & (t.of("asset") - t.cash - t.receivable)
                                   and row["credited"] & self.exp)
            self.rows[row["entry"]] = row
        self.by_ref = defaultdict(list)
        for row in self.rows.values():
            self.by_ref[row["entry"].upper()].append(row["entry"])
            if row["doc"]:
                self.by_ref[row["doc"].upper()].append(row["entry"])
        self.docs_of = defaultdict(list)
        for doc, facts in ctx.by_doc.items():
            tied = {e for f in facts for e in f.entry_ids}
            for f in facts:
                if f.kind in ("field", "line") and f.value:
                    tied |= set(self.by_ref.get(f.value.strip().upper(), []))
            for e in tied:
                self.docs_of[e].append(doc)
        self.messages = []  # (text, person) of established messages and statements (filtered per check)
        for kind in ("sent_message", "statement"):
            for f in ctx.by_kind.get(kind, []):
                pid = ctx.resolve(f)
                text = " ".join([f.quote or "", f.value or ""] + list((f.details or {}).values()))
                if pid:
                    self.messages.append((text, pid))
        self._routine = None
        self._relieved = None
        self.ctx = ctx

    def _flows(self):
        """(credited asset, debited expense) pairs that are an asset's routine flow, and assets ever relieved
        to an expense: one pass over the ledger, cached with the account types."""
        if self._routine is None:
            store = self.store
            if "periods_flows" not in store:
                assets = self.types.of("asset") - self.types.cash
                a_list = ", ".join(_q(a) for a in sorted(assets)) or "''"
                e_list = ", ".join(_q(a) for a in sorted(self.exp)) or "''"
                rows = self.ctx.ledger._query(f"""
SELECT a, e, count() AS n FROM (
  SELECT groupUniqArrayIf(toString(account), credit > 0 AND account IN ({a_list})) AS ca,
         groupUniqArrayIf(toString(account), debit > 0 AND account IN ({e_list})) AS de
  FROM ledger_lines GROUP BY entry_number HAVING length(ca) > 0)
ARRAY JOIN ca AS a ARRAY JOIN de AS e GROUP BY a, e""")
                credits = self.ctx.ledger._query(f"""
SELECT toString(account) AS a, uniqExact(entry_number) AS n FROM ledger_lines
WHERE credit > 0 AND account IN ({a_list}) GROUP BY a""")
                total = {r["a"]: int(r["n"]) for r in credits}
                pairs = {(r["a"], r["e"]): int(r["n"]) for r in rows}
                store["periods_flows"] = ({p for p, n in pairs.items() if n >= 0.5 * total.get(p[0], 1)},
                                          {a for a, _ in pairs})
            self._routine, self._relieved = store["periods_flows"]
        return self._routine, self._relieved

    def period_end(self, day, kind):
        return self.cal.period_of(day, kind).end


def _index(ctx: Context, check: str) -> _Index:
    if "periods_index" not in ctx._cache:
        try:
            ctx._cache["periods_index"] = _Index(ctx)
        except _NoLedger:
            ctx._cache["periods_index"] = None
        except Exception as exc:  # a ledger without what these checks read: say so, find nothing
            ctx.note(check, f"ledger not readable for this check: {type(exc).__name__}: {str(exc)[:120]}")
            ctx._cache["periods_index"] = None
    if ctx._cache["periods_index"] is None:
        raise _NoLedger
    return ctx._cache["periods_index"]


def _unresolved(m, missing: str, entry: str):
    m.severity_components["unresolved"] = f"{missing} not held"
    m.severity_components["request_entry_id"] = entry
    return m


def _instructors(ctx: Context, row: dict, asks=INSTRUCT) -> list[tuple[str, str]]:
    """People whose established message or statement names this entry and asks to release, date or book it (`asks`).
    Task 44: the entry is also named by the order or invoice references its own documents carry (the sales order a
    billing release is about, the PO of a capitalised invoice)."""
    ix = ctx._cache["periods_index"]
    refs = {r for r in ({row["entry"]} | ({row["doc"]} if row["doc"] else set())) if r}
    for doc in ix.docs_of.get(row["entry"], []):
        for f in ctx.doc_facts(doc):
            items = (list(f.details.items()) if f.details else [(f.label or "", f.value or "")]) \
                if f.kind in ("field", "line") else []
            refs |= {v.strip() for k, v in items if v and ORDER_REF_LABEL.search(k or "") and REF_SHAPE.match(v.strip())}
    pattern = re.compile(r"(^|[^0-9A-Za-z])(" + "|".join(re.escape(r) for r in sorted(refs)) + r")($|[^0-9A-Za-z])")
    found = [(pid, "instructed") for text, pid in ix.messages if asks.search(text) and pattern.search(text)]
    return list(dict.fromkeys(found))


def _releasers(ctx: Context, row: dict, docs: list[str]) -> list[tuple[str, str]]:
    found = []
    for doc in docs:
        for f in ctx.doc_facts(doc):
            if f.kind == "overridden_by" or (f.kind == "changed_by" and RELEASE_FIELD.search(
                    f"{f.value or ''} {f.label or ''}")):
                pid = ctx.resolve(f)
                if pid:
                    found.append((pid, "released" if f.kind == "overridden_by" else "changed the entry"))
    return list(dict.fromkeys(found))


def _ship_dates(ctx: Context, docs: list[str]) -> list:
    out = []
    for doc in docs:
        for f in ctx.doc_facts(doc):
            if f.details:
                for k, v in f.details.items():
                    if SHIP_LABEL.search(k) and not NOT_SHIP.search(k) and (day := to_date(v, doc)):
                        out.append((day, f, k))
            elif f.kind == "date" and SHIP_LABEL.search(f.label or "") and not NOT_SHIP.search(f.label or ""):
                if day := fact_date(f):
                    out.append((day, f, f.label))
    seen, unique = set(), []
    for day, f, label in out:  # one date per shipment row/document
        key = (f.document_id, day, f.locator.split(" col ")[0] if f.details else "header")
        if key not in seen:
            seen.add(key)
            unique.append((day, f, label))
    by_doc_day = {}
    for day, f, label in unique:
        by_doc_day.setdefault((f.document_id, day), (day, f, label))
    return list(by_doc_day.values())


def _contracts(ctx: Context, docs: list[str]) -> list[tuple]:
    """(type, start, end, fact) of held contracts in rows of the entry's documents."""
    out = []
    for doc in docs:
        for f in ctx.doc_facts(doc):
            if not f.details:
                continue
            ctype = next((v for k, v in f.details.items() if CONTRACT_TYPE_KEY.search(k)), None)
            if not ctype:
                continue
            start = next((to_date(v, doc) for k, v in f.details.items() if TERM_START_KEY.search(k)), None)
            end = next((to_date(v, doc) for k, v in f.details.items() if TERM_END_KEY.search(k)), None)
            out.append((ctype, start, end, f))
    return out


@crosscheck("revenue_before_delivery", needs=(("date", "line"), ("ledger",)))
@_guard
def revenue_before_delivery(ctx: Context):
    """Revenue booked in a fiscal period whose goods, per the held dispatch records, shipped after its end."""
    ix = _index(ctx, "revenue_before_delivery")
    out = []
    for entry, row in sorted(ix.rows.items()):
        if row["revenue"] <= 0 or not row["date"]:
            continue
        docs = ix.docs_of.get(entry, [])
        ships = _ship_dates(ctx, docs)
        if not ships:
            continue
        level, end = None, None
        for kind in ("year", "quarter", "month"):
            e = ix.period_end(row["date"], kind)
            if any(day > e for day, _, _ in ships):
                level, end = kind, e
                break
        if level is None:
            continue
        late = [s for s in ships if s[0] > end]
        share = len(late) / len(ships)
        contracts = [c for c in _contracts(ctx, docs) if ADVANCE.search(c[0])]
        covering = [c for c in contracts if c[1] and c[2] and c[1] <= row["date"] <= c[2]]
        if covering:
            continue  # advance billing under a contract valid on the invoice date: explained
        strength = 0.7 * share * (MONTH_WEIGHT if level == "month" else 1.0)
        releasers = _releasers(ctx, row, docs)
        instructors = _instructors(ctx, row)
        # task 26: overriding the billing release is the person's own act on the booking, unless another person's
        # written instruction names the entry (the clerk who overrode on instruction is then context)
        told = {p for p, _ in instructors}
        overriders = [(p, "overrode the release") for p, r in releasers if r == "released" and p not in told
                      and not (told - {p})]
        period_label = ix.cal.period_of(row["date"], level).label
        text = (f"{entry} books revenue of {row['revenue']:,.2f} on {row['date']} in {period_label} (ends {end}), but "
                f"the held dispatch {'records show' if len(ships) > 1 else 'record shows'} "
                + ", ".join(f"'{label}' {day}" for day, _, label in sorted(ships, key=lambda s: (s[0], s[2])))
                + (f": {len(late)} of {len(ships)} shipments after the period end (partial)" if share < 1 else
                   ": shipped after the period end")
                + ".")
        if contracts:
            c = contracts[0]
            text += (f" A held advance-billing contract ({c[0]}, term {c[1]} to {c[2]}) does not cover the invoice "
                     f"date: advance billing outside the contract term.")
        if releasers:
            text += " Released or changed by " + ", ".join(f"{ctx.describe(p)} ({r})" for p, r in releasers) + "."
        if instructors:
            text += " Instructed by " + ", ".join(ctx.describe(p) for p, _ in instructors) + "."
        elif overriders:
            text += " No written request to release it is on file; the release was overridden by " + \
                ", ".join(ctx.describe(p) for p, _ in overriders) + "."
        else:
            text += " No request to release or date this invoice is on file, so no candidate."
        cited = [f for _, f, _ in late][:3] + ([contracts[0][3]] if contracts else [])
        if not any(entry in f.entry_ids for f in cited):
            # task 44: a delivery note may sit on the cost entry only; cite one fact that ties the documents to the
            # booked entry itself (from a document with no override or release on it: that act stays the decision)
            tying = [f for d in docs for f in ctx.doc_facts(d) if entry in f.entry_ids]
            acted = {f.document_id for d in docs for f in ctx.doc_facts(d) if f.kind in ("overridden_by", "released_by")}
            cited += ([f for f in tying if f.document_id not in acted] or tying)[:1]
        out.append(ctx.mismatch("revenue_before_delivery", cited, text, Severity(contradiction=strength),
                                CUTOFF_INNOCENT, persons=instructors + overriders,
                                context=[r for r in releasers if r[0] not in {p for p, _ in overriders}],
                                auto_persons=False,
                                scheme_entries=[entry]))
    return out


def _original_sale(ix: _Index, ctx: Context, credit: dict, docs: list[str]) -> dict | None:
    for doc in docs:
        for f in ctx.doc_facts(doc):
            if f.kind in ("field", "line") and f.value:
                for e in ix.by_ref.get(f.value.strip().upper(), []):
                    r = ix.rows[e]
                    if e != credit["entry"] and r["revenue"] > 0 and r["date"] and r["date"] <= credit["date"]:
                        return r
    return None


@crosscheck("credit_after_period_no_return", needs=(("date", "field"), ("ledger",)))
@_guard
def credit_after_period_no_return(ctx: Context):
    """Revenue taken back in a later fiscal quarter than its sale; the record of the goods coming back is not held."""
    ix = _index(ctx, "credit_after_period_no_return")
    out = []
    for entry in sorted(ix.held):
        row = ix.rows.get(entry)
        if row is None or row["revenue"] >= 0 or not row["date"] or row["restocks"]:
            continue  # a credit that restocks the goods is a return
        docs = ix.docs_of.get(entry, [])
        sale = _original_sale(ix, ctx, row, docs)
        if sale is None:
            continue
        end = ix.period_end(sale["date"], "quarter")
        if not (end < row["date"] <= sale["date"] + timedelta(days=CREDIT_HORIZON_DAYS)):
            continue
        docs = list(dict.fromkeys(docs + ix.docs_of.get(sale["entry"], [])))
        returned = [f for d in docs for f in ctx.doc_facts(d)
                    if f.kind in ("date", "received_by", "logged_by") and RETURN_WORDS.search(f.label or "")]
        if returned:
            continue
        cited = [f for d in ix.docs_of.get(entry, []) for f in ctx.doc_facts(d) if f.kind in ("field", "date")][:3]
        reason = next((f.value for d in ix.docs_of.get(entry, []) for f in ctx.doc_facts(d)
                       if re.search(r"\breason\b", f.label or "", re.I)), None)
        text = (f"Unresolved: {entry} takes back {-row['revenue']:,.2f} of revenue on {row['date']}, after the quarter of "
                f"the sale {sale['entry']} ({sale['date']}, quarter ends {end})"
                f"{', reason given: ' + repr(reason) if reason else ''}; the ledger does not restock goods and no "
                f"record of goods coming back is held. Request {entry} for the return record; this is not a "
                f"contradiction until a document says the goods did not come back.")
        m = ctx.mismatch("credit_after_period_no_return", cited, text, Severity(conduct=UNRESOLVED_SEVERITY),
                         CREDIT_INNOCENT, persons=_instructors(ctx, row), auto_persons=False,
                         scheme_entries=[entry, sale["entry"]])
        out.append(_unresolved(m, "return record (goods received back)", entry))
    return out


def _descriptions(ctx: Context, docs: list[str]) -> list:
    found, seen = [], set()
    for d in docs:
        for f in ctx.doc_facts(d):
            items = ([(k, v) for k, v in f.details.items() if DESCRIPTION_KEY.search(k) and v] if f.details else
                     [(f.label, f.value)] if f.kind in ("field", "line") and DESCRIPTION_KEY.search(f.label or "")
                     and f.value else [])
            for _, v in items:
                if v not in seen:
                    seen.add(v)
                    found.append((v, f))
    return found


def _names_account(value: str, account: str) -> bool:
    """The coding names this chart account: its whole name, or its leading code (a token with a digit, never a
    word such as "Plant" of "Plant maintenance")."""
    code = account.split()[0] if account.split() else ""
    return account.casefold() in value.casefold() or (any(ch.isdigit() for ch in code) and bool(re.search(
        rf"(?<![\w-]){re.escape(code)}(?![\w-])", value)))


def _expense_coding(ix: _Index, ctx: Context, docs: list[str], row: dict | None = None) -> list[tuple]:
    """(fact, label, value) of held facts of the entry's own documents (never a message) that code the cost to an
    expense account of the chart (by its code or its name) or call it an operating expense. Task 44: a table row's
    coding column counts too; a coding that names a fixed-asset account, or an expense account the entry itself
    debits, is no contradiction."""
    debited = set(row["debited"]) if row else set()
    expense = [a for a in sorted(ix.exp) if a.strip() and a not in debited]
    fixed = [a for a in sorted(ix.fixed) if a.strip()]
    found = []
    for d in docs:
        for f in ctx.doc_facts(d):
            if f.kind in MESSAGE_KINDS or f.kind not in ("field", "line"):
                continue
            items = ([(k, v) for k, v in f.details.items() if CODING_LABEL.search(k)] if f.details else
                     [(f.label, f.value)] if CODING_LABEL.search(f.label or "") else [])
            for label, v in items:
                value = (v or "").strip()
                if not value or any(_names_account(value, a) for a in fixed):
                    continue
                if any(_names_account(value, a) for a in expense) or OPEX_WORDS.search(value):
                    found.append((f, label, value))
                    break
    return sorted(found, key=lambda x: (x[0].document_id, x[0].fact_id))


@crosscheck("costs_booked_as_asset", needs=(("line", "field"), ("ledger",)))
@_guard
def costs_booked_as_asset(ctx: Context):
    """A fixed asset debited for an invoice whose every line reads as running costs; the capital approval is not held."""
    ix = _index(ctx, "costs_booked_as_asset")
    _, relieved = ix._flows()
    fixed = ix.fixed - relieved  # stock and other accounts relieved to an expense are not fixed assets
    out = []
    for entry in sorted(ix.held):
        row = ix.rows.get(entry)
        if row is None or not (row["debited"] & fixed):
            continue
        docs = ix.docs_of.get(entry, [])
        lines = _descriptions(ctx, docs)
        if not lines or not all(RUNNING_COST_WORDS.search(v) for v, _ in lines) \
                or any(CAPITALISABLE_WORDS.search(v) for v, _ in lines):
            continue
        if any(CAPITAL_WORDS.search(f"{f.label or ''} {f.value or ''}") for d in docs for f in ctx.doc_facts(d)
               if f.kind not in MESSAGE_KINDS):  # a request to capitalise is no capital approval (task 26)
            continue
        amount = sum(d for a, d, _ in row["legs"] if a in fixed)
        listed = "; ".join(v for v, _ in lines[:4])
        assets = ", ".join(sorted(row["debited"] & fixed))
        coded = _expense_coding(ix, ctx, docs, row)
        instructors = _instructors(ctx, row, ASSET_INSTRUCT)
        if coded:  # task 26: the entry's own voucher or invoice codes it to an expense account: a contradiction
            f0, label0, value0 = coded[0]
            text = (f"{entry} debits asset account {assets} with {amount:,.2f}, while the held invoice lines read as "
                    f"running costs ({listed}) and the {f0.doc_kind.replace('_', ' ')} codes it to "
                    f"{label0 or 'account'} {value0}; no capital approval is held."
                    + (" Instructed by " + ", ".join(ctx.describe(p) for p, _ in instructors) + "." if instructors
                       else " No request to book it as an asset is on file, so no candidate."))
            out.append(ctx.mismatch("costs_booked_as_asset", [f for f, _, _ in coded[:2]] + [f for _, f in lines[:3]], text,
                                    Severity(contradiction=0.6), ASSET_INNOCENT, persons=instructors,
                                    auto_persons=False, scheme_entries=[entry]))
            continue
        text = (f"Unresolved: {entry} debits asset account {assets} with "
                f"{amount:,.2f}, while the held invoice lines read as running costs ({listed}); no capital approval "
                f"is held. Request it before treating this as a contradiction.")
        m = ctx.mismatch("costs_booked_as_asset", [f for _, f in lines[:4]], text,
                         Severity(conduct=UNRESOLVED_SEVERITY), ASSET_INNOCENT, persons=instructors, auto_persons=False,
                         scheme_entries=[entry])
        out.append(_unresolved(m, "capital approval", entry))
    return out


@crosscheck("writeoff_without_count", needs=(("field", "line", "date"), ("ledger",)))
@_guard
def writeoff_without_count(ctx: Context):
    """Stock or assets written off outside the routine flow; no count record or approval is held."""
    ix = _index(ctx, "writeoff_without_count")
    routine, _ = ix._flows()
    assets = ix.types.of("asset") - ix.types.cash - ix.types.receivable
    out = []
    for entry in sorted(ix.held):
        row = ix.rows.get(entry)
        if row is None:
            continue
        flows = [(a, e) for a in row["credited"] & assets for e in row["debited"] & ix.exp if (a, e) not in routine]
        if not flows:
            continue
        docs = ix.docs_of.get(entry, [])
        if not docs:
            continue
        cleared = [f for d in docs for f in ctx.doc_facts(d)
                   if f.kind in ("counted_by", "approved_by") or (f.kind == "date" and COUNT_WORDS.search(f.label or ""))]
        if cleared:
            continue
        loss = sum(d - c for a, d, c in row["legs"] if any(a == e for _, e in flows))
        cited = [f for d in docs for f in ctx.doc_facts(d) if f.kind in ("field", "date")][:3]
        text = (f"Unresolved: {entry} writes off {loss:,.2f} ({', '.join(sorted({x for p in flows for x in p}))}) on "
                f"{row['date']}; none of the {len(docs)} held document(s) records a count or an approval. Request "
                f"{entry} for the count sheet or disposal approval.")
        m = ctx.mismatch("writeoff_without_count", cited, text, Severity(conduct=UNRESOLVED_SEVERITY),
                         WRITEOFF_INNOCENT, persons=[], auto_persons=False, scheme_entries=[entry])
        out.append(_unresolved(m, "count sheet or disposal approval", entry))
    return out
