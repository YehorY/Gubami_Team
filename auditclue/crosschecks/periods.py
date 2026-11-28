"""Cross-checks for schemes that make the books look better (no money taken): held documents that
contradict when or where an entry was booked.

- revenue_before_delivery: an entry credits revenue in a period while a held document tied to it dates
  the shipment/delivery/acceptance after that period's end.
- credit_after_period_no_return: an entry takes revenue back within a period after the period in which
  the sale was booked, and no held document records goods coming back (a return/received date on a
  document other than the credit note itself).
- costs_booked_as_asset: an entry debits an asset account (not cash or receivables) while every line
  description on its held invoice reads as running costs (labour hours, repairs, cleaning, services,
  consumables ...), and no held fact records a capital approval.
- writeoff_without_count: an entry moves stock/assets to an expense outside the account's routine flow
  (see leads/writeoffs.py) and its held documents record no count or disposal approval.

Periods are the ledger's fiscal months (leads/books.py). Account types and roles come from
books.account_types. Candidates come only from established facts showing the person's own act on the
scheme entry: `changed_by` (entry change history) and `overridden_by`. The ledger Preparer field and a
voucher's "Prepared by" are never candidates here. Label vocabularies are listed below, as in base.py.
"""

import re
from datetime import date, timedelta

from auditclue.crosschecks.base import MISSING, REVERSED, Severity, crosscheck, fact_date
from auditclue.crosschecks.context import Context

SHIP_WORDS = re.compile(r"\b(shipped|dispatch\w*|deliver\w*|accepted on|acceptance|received on|goods received)\b",
                        re.I)
RETURN_WORDS = re.compile(r"\b(return\w*|received back)\b", re.I)
RUNNING_COST_WORDS = re.compile(
    r"\b(hours?|labou?r|clean\w*|repairs?|maintenance|servic\w*|consumables?|supplies|guarding|fees?|"
    r"subscriptions?|rent|travel|freight|utilit\w*|polish|insurance|consult\w*|advisory|recharged?|"
    r"call[- ]?out|inspection|training)\b", re.I)
CAPITAL_WORDS = re.compile(r"\b(capital|capex|capitali[sz]\w*|asset register|fixed asset addition)\b", re.I)
COUNT_WORDS = re.compile(r"\b(count\w*|disposal|scrap\w* approv\w*|write-?off approv\w*)\b", re.I)
DESCRIPTION_KEY = re.compile(r"descr|item text|details|particulars", re.I)
CREDIT_WINDOW_DAYS = 31

CUTOFF_INNOCENT = [
    "bill-and-hold or advance billing under a signed customer agreement (revenue policy)",
    "the document's date is a re-delivery or a later copy: check the dispatch log for the original shipment",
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


def _books(ctx: Context, check: str):
    from auditclue.leads import books
    try:
        db = ctx.ledger.db
        return books, books.account_types(db), books.rows_by_id(db)
    except Exception as exc:  # a ledger without the columns these checks read: say so, find nothing
        ctx.note(check, f"ledger not readable for this check: {type(exc).__name__}: {str(exc)[:120]}")
        raise _NoLedger from exc


def _guard(func):
    def wrapped(ctx: Context):
        try:
            return func(ctx)
        except _NoLedger:
            return []
    wrapped.__doc__ = func.__doc__
    wrapped.__name__ = func.__name__
    return wrapped


def _month_end(d: date) -> date:
    first_next = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return first_next - timedelta(days=1)


def _docs_for(ctx: Context, entry: str, row: dict) -> list[str]:
    """Held documents tied to an entry: requested for it, or naming its entry or document number."""
    refs = {entry.upper()} | ({row["document_number"].upper()} if row.get("document_number") else set())
    docs = []
    for doc, facts in ctx.by_doc.items():
        if any(entry in f.entry_ids for f in facts) or any(
                (f.value or "").strip().upper() in refs for f in facts if f.kind == "field"):
            docs.append(doc)
    return docs


def _actors(ctx: Context, entry: str, docs: list[str]) -> list[tuple[str, str]]:
    """People whose own act on this entry an established fact records (change history, override)."""
    found = []
    for doc in docs:
        for f in ctx.doc_facts(doc):
            if f.kind in ("changed_by", "overridden_by") and (f.counterparty in (None, "", entry) or
                                                              entry in f.entry_ids):
                pid = ctx.resolve(f)
                if pid:
                    found.append((pid, f.kind))
    return list(dict.fromkeys(found))


def _held_entries(ctx: Context) -> set[str]:
    return {e for f in ctx.facts for e in f.entry_ids}


@crosscheck("revenue_before_delivery", needs=(("date",), ("ledger",)))
@_guard
def revenue_before_delivery(ctx: Context):
    """Revenue booked in a period whose held delivery/acceptance document is dated after the period end."""
    books, types, rows = _books(ctx, "revenue_before_delivery")
    out = []
    for entry in sorted(_held_entries(ctx) | {f.value for f in ctx.by_kind.get("field", []) if f.value in rows}):
        row = rows.get(entry)
        if row is None or row["revenue_net"] <= 0:
            continue
        end = _month_end(row["date"])
        docs = _docs_for(ctx, entry, row)
        late = [f for d in docs for f in ctx.doc_facts(d)
                if f.kind == "date" and SHIP_WORDS.search(f.label or "") and (day := fact_date(f)) and day > end]
        if not late:
            continue
        f = late[0]
        severity = Severity(contradiction=0.7)
        text = (f"{entry} books revenue of {row['revenue_net']:,.2f} on {row['date']} (period ending {end}), but "
                f"{ctx.doc_kind(f.document_id)} {f.document_id} states '{f.label}' {fact_date(f)}, after the period end.")
        out.append(ctx.mismatch("revenue_before_delivery", [f], text, severity, CUTOFF_INNOCENT,
                                persons=_actors(ctx, entry, docs), auto_persons=False, scheme_entries=[entry]))
    return out


def _original_sale(ctx, credit_entry, docs, rows):
    for d in docs:
        for f in ctx.doc_facts(d):
            v = (f.value or "").strip().upper()
            for e, r in rows.items():
                if f.kind == "field" and e != credit_entry and r["revenue_net"] > 0 and v in (
                        e.upper(), (r["document_number"] or "#").upper()):
                    return e
    return None


@crosscheck("credit_after_period_no_return", needs=(("date", "field"), ("ledger",)))
@_guard
def credit_after_period_no_return(ctx: Context):
    """Revenue taken back just after the sale's period with no held document recording goods coming back."""
    books, types, rows = _books(ctx, "credit_after_period_no_return")
    out = []
    for entry in sorted(_held_entries(ctx)):
        row = rows.get(entry)
        if row is None or row["revenue_net"] >= 0:
            continue
        docs = _docs_for(ctx, entry, row)
        sale = _original_sale(ctx, entry, docs, rows)
        if sale is None:
            continue
        end = _month_end(rows[sale]["date"])
        if not (end < row["date"] <= end + timedelta(days=CREDIT_WINDOW_DAYS)):
            continue
        docs = list(dict.fromkeys(docs + _docs_for(ctx, sale, rows[sale])))
        credit_docs = {d for d in docs if any((f.label or "").lower() == "reason" for f in ctx.doc_facts(d))}
        returned = [f for d in docs if d not in credit_docs for f in ctx.doc_facts(d)
                    if f.kind in ("date", "received_by", "logged_by") and RETURN_WORDS.search(f.label or "")]
        if returned:
            continue
        cited = [f for d in docs for f in ctx.doc_facts(d) if d in credit_docs and f.kind in ("field", "date")][:3]
        if not cited:
            cited = [f for d in docs for f in ctx.doc_facts(d)][:1]
        reason = next((f.value for d in credit_docs for f in ctx.doc_facts(d) if (f.label or "").lower() == "reason"),
                      None)
        text = (f"{entry} takes back {-row['revenue_net']:,.2f} of revenue on {row['date']}, after the period of the "
                f"sale {sale} ({rows[sale]['date']}, period ending {end})"
                f"{', reason given: ' + repr(reason) if reason else ''}; no held document records the goods coming back.")
        out.append(ctx.mismatch("credit_after_period_no_return", cited, text, Severity(contradiction=0.5),
                                CREDIT_INNOCENT, persons=_actors(ctx, entry, docs) + _actors(ctx, sale, docs),
                                auto_persons=False, scheme_entries=[entry, sale]))
    return out


def _descriptions(ctx: Context, docs: list[str]) -> list:
    found = []
    for d in docs:
        for f in ctx.doc_facts(d):
            if f.details:
                for k, v in f.details.items():
                    if DESCRIPTION_KEY.search(k) and v:
                        found.append((v, f))
            elif f.kind in ("field", "line") and DESCRIPTION_KEY.search(f.label or "") and f.value:
                found.append((f.value, f))
    seen, out = set(), []
    for v, f in found:
        if v not in seen:
            seen.add(v)
            out.append((v, f))
    return out


@crosscheck("costs_booked_as_asset", needs=(("line", "field"), ("ledger",)))
@_guard
def costs_booked_as_asset(ctx: Context):
    """An asset debited for an invoice whose every line reads as running costs, with no capital approval held."""
    books, types, rows = _books(ctx, "costs_booked_as_asset")
    assets = types.of("asset") - types.cash - types.receivable
    out = []
    for entry in sorted(_held_entries(ctx)):
        row = rows.get(entry)
        if row is None or not (row["debited"] & assets):
            continue
        docs = _docs_for(ctx, entry, row)
        lines = _descriptions(ctx, docs)
        if not lines or not all(RUNNING_COST_WORDS.search(v) for v, _ in lines):
            continue
        if any(CAPITAL_WORDS.search(f"{f.label or ''} {f.value or ''}") for d in docs for f in ctx.doc_facts(d)):
            continue
        listed = "; ".join(v for v, _ in lines[:4])
        text = (f"{entry} debits asset account {', '.join(sorted(row['debited'] & assets))} with "
                f"{row['amount']:,.2f}, but the held invoice lines read as running costs ({listed}) and no capital "
                f"approval is among the documents held.")
        out.append(ctx.mismatch("costs_booked_as_asset", [f for _, f in lines[:4]], text, Severity(contradiction=0.6),
                                ASSET_INNOCENT, persons=_actors(ctx, entry, docs), auto_persons=False,
                                scheme_entries=[entry]))
    return out


@crosscheck("writeoff_without_count", needs=(("field", "line", "date"), ("ledger",)))
@_guard
def writeoff_without_count(ctx: Context):
    """Stock or assets written off with no held count record or disposal approval."""
    books, types, rows = _books(ctx, "writeoff_without_count")
    assets = types.of("asset") - types.cash
    expenses = types.of("expense")
    credits, pairs = {}, {}
    for r in rows.values():
        if r["entry_number"] == types.opening_entry:
            continue
        for a in r["credited"] & assets:
            credits[a] = credits.get(a, 0) + 1
            for e in r["debited"] & expenses:
                pairs[(a, e)] = pairs.get((a, e), 0) + 1
    routine = {p for p, n in pairs.items() if n >= 0.5 * credits[p[0]]}
    out = []
    for entry in sorted(_held_entries(ctx)):
        row = rows.get(entry)
        if row is None:
            continue
        flows = [(a, e) for a in row["credited"] & assets for e in row["debited"] & expenses if (a, e) not in routine]
        if not flows:
            continue
        docs = _docs_for(ctx, entry, row)
        counted = [f for d in docs for f in ctx.doc_facts(d)
                   if f.kind == "counted_by" or (f.kind in ("date", "approved_by") and COUNT_WORDS.search(f.label or ""))]
        if counted or not docs:
            continue
        cited = [f for d in docs for f in ctx.doc_facts(d) if f.kind in ("field", "date")][:3]
        text = (f"{entry} writes off {row['amount']:,.2f} ({', '.join(sorted({x for p in flows for x in p}))}) on "
                f"{row['date']}; none of the {len(docs)} held document(s) records a count or a disposal approval.")
        out.append(ctx.mismatch("writeoff_without_count", cited, text, Severity(contradiction=0.5), WRITEOFF_INNOCENT,
                                persons=_actors(ctx, entry, docs), auto_persons=False, scheme_entries=[entry]))
    return out
