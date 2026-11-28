"""Purchasing cross-checks (task 19b): the field-guide patterns around orders, deliveries, prices, receipts and
stock counts that had no document check yet.

- self_accepted_tied_supplier (B5, the worked example): the person who requested an order also accepted the
  delivery, stores logged nothing, the same person's own statement vouches for the delivery, and a held
  document ties that person to the supplier (owner/director/household per registry and personnel file, the
  supplier's registered address is their home, or the supplier's payee account is theirs or their
  household's) with no timely disclosure. A stores record that positively shows no receipt (a stores
  statement, or a held movement listing covering the goods with no receipt for the order) is the
  contradiction. Without the tie it is conduct only (capped, no benefit).
- invoice_price_above_standard (B1): supplier invoice unit prices above the item master's standard cost (or,
  with no standard, above the same supplier's earlier price for the item) beyond a materiality floor
  (PRICE_FLOOR_SHARE and PRICE_FLOOR_AMOUNT per line), on at least REPEAT_MIN invoices tied to one requester or
  approver. A price that peers pay too (other requesters, other suppliers of the item) or that a held price list
  covers is not an excess. Fewer than REPEAT_MIN invoices: context only, no candidate.
- receipt_claimed_twice (B2): one receipt (same receipt number, merchant, date and total) held for two claims.
- split_orders_under_limit (B4): held orders of one requester to one supplier within SPLIT_WINDOW_DAYS, for the
  same goods, each below the approver's authority-matrix limit and together above it.
- count_not_supported (B3): a signed count above book for an item at a site, while the held movement records
  for that item and site show no receipt that would explain it; candidate only when the counter also prepared
  the adjustment or was told.

Candidates come only from established facts and the person's own act. Clerks who keyed or released, stores
staff who reported, and approvers of a claim are context. A document merely not held is never a
contradiction. Everything is read once per Context (`_index`).
"""

import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from auditclue.crosschecks.base import (
    DECLARED,
    DECLARED_LATE,
    DELEGATION,
    MISSING,
    REVERSED,
    SIGNED_TOPIC,
    Mismatch,
    Severity,
    crosscheck,
    fact_date,
    money,
    quoted,
    row_key,
    to_amount,
    to_date,
)
from auditclue.crosschecks.context import Context
from auditclue.people import normalise

# --- thresholds (stated materiality floors; nothing fitted to a company) ------------------------
PRICE_FLOOR_SHARE = Decimal("0.05")  # a line counts as above its reference from 5% ...
PRICE_FLOOR_AMOUNT = Decimal("10.00")  # ... and 10.00 on the line (price excess x quantity)
REPEAT_MIN = 3  # invoices above reference tied to one person before it is a contradiction
PRICE_LIST_TOLERANCE = Decimal("0.005")  # a price list entry at or above the invoiced price (0.5% rounding)
SPLIT_WINDOW_DAYS = 7  # the same window as the ledger finder split_under_limit
COUNT_LATE_RECEIPT_DAYS = 7  # a receipt booked this soon after a count may be goods counted before booking
SINGLE_PRICE_SEVERITY = 0.15

# --- column words (row keys of the reader's table facts) ---------------------------------------
ITEM_KEY = re.compile(r"^\s*(item|item\s*(no|number|code|id)\.?|part(\s*(no|number))?\.?|sku|article|material)\s*$",
                      re.I)
DESC_KEY = re.compile(r"descr|item text|particulars", re.I)
QTY_KEY = re.compile(r"\b(qty|quantity)\b", re.I)
PRICE_KEY = re.compile(r"\b(unit\s*(price|cost)|price|rate)\b", re.I)
NOT_PRICE_KEY = re.compile(r"\b(amount|total|standard|extended)\b", re.I)
MOVE_KEY = re.compile(r"\b(movement|transaction|type)\b", re.I)
MOVE_DOC_KEY = re.compile(r"\b(document|reference|ref|order)\b", re.I)
SITE_KEY = re.compile(r"\b(site|location|warehouse|store)\b", re.I)
DATE_KEY = re.compile(r"\bdate\b", re.I)
RECEIPT_MOVE = re.compile(r"\b(receipt|received|goods\s*in|inbound|delivery)\b", re.I)
BOOK_KEY = re.compile(r"\b(book|system|expected)\b", re.I)
COUNTED_KEY = re.compile(r"\bcount(ed)?\b", re.I)
SUPPLIER_LABEL = re.compile(r"\b(supplier|vendor|seller)\b", re.I)
RECEIPT_NO_LABEL = re.compile(r"\breceipt\b.*\b(no|number|nr|#)\b|\breceipt\s*no\b", re.I)
# A stores statement positively saying nothing was received or booked (verbatim or summary).
STORES_NONE = re.compile(r"\bno (delivery|deliveries|receipt|receipts|goods)\b[^.]*\b(stores?|booked|logged|received)\b|"
                         r"\b(not|never) (been )?(booked|logged|received) (through|in|into|by) (the )?stores?\b", re.I)
NEGATED_NONE = re.compile(r"\b(now|since|has since|have since) (been )?(booked|logged|received)\b", re.I)

INNOCENT_B5 = [DELEGATION, DECLARED, "direct delivery to the line: confirm with the user department and the carrier",
               MISSING]
INNOCENT_PRICE = ["a price increase agreed in a contract amendment or price list not among the documents held",
                  "the item master's standard cost is out of date (check its last revision)", MISSING]
INNOCENT_RECEIPT = ["the second claim was rejected or repaid: check later adjustments naming the claim", REVERSED,
                    "two genuine purchases with the same receipt number at different merchants"]
INNOCENT_SPLIT = ["separate deliveries or call-offs under a framework contract", DELEGATION,
                  "the approver's limit was raised, or a higher approver signed the combined total"]
INNOCENT_COUNT = ["a later documented recount corrected the count", "goods received but booked after the count",
                  MISSING]


# --- small parsers ------------------------------------------------------------------------------


def _first_number(text: str | None) -> Decimal | None:
    match = re.search(r"-?\d+(?:\.\d+)?", (text or "").replace(",", ""))
    return Decimal(match.group(0)) if match else None


def _key(details: dict, pattern, exclude=None) -> str | None:
    for k in details:
        if pattern.search(k) and not (exclude is not None and exclude.search(k)):
            return k
    return None


class Line:
    __slots__ = ("item", "desc", "qty", "price", "fact")

    def __init__(self, fact):
        d = fact.details
        ik, dk = _key(d, ITEM_KEY), _key(d, DESC_KEY)
        qk, pk = _key(d, QTY_KEY), _key(d, PRICE_KEY, NOT_PRICE_KEY)
        self.item = (d.get(ik) or "").strip() or None if ik else None
        self.desc = (d.get(dk) or "").strip() or None if dk else None
        self.qty = _first_number(d.get(qk)) if qk else None
        self.price = to_amount(d.get(pk)) if pk else None
        self.fact = fact

    @property
    def goods(self) -> str | None:
        return self.item or (normalise(self.desc) if self.desc else None)


def _lines(ctx: Context, doc: str) -> list[Line]:
    """One Line per table row (the reader gives a `line` fact per row; else any row fact)."""
    rows: dict[str, object] = {}
    for f in ctx.doc_facts(doc):
        if f.details and f.kind == "line":
            rows.setdefault(row_key(f), f)
    if not rows:
        for f in ctx.doc_facts(doc):
            if f.details:
                rows.setdefault(row_key(f), f)
    return [ln for ln in (Line(f) for f in rows.values()) if ln.goods]


# --- the purchasing index (built once per Context) ------------------------------------------------


class Order:
    def __init__(self, ref):
        self.ref = ref
        self.docs: list[str] = []
        self.requested: list = []  # requested_by facts
        self.accepted: list = []  # received_by facts on receipts for this order
        self.receipt_docs: list[str] = []
        self.logged = False
        self.suppliers: set[str] = set()  # normalised supplier names
        self.supplier_ids: set[str] = set()
        self.supplier_label: str | None = None
        self.day: date | None = None
        self.accepted_day: date | None = None
        self.lines: list[Line] = []
        self.total: Decimal | None = None
        self.total_fact = None

    def requesters(self, ctx) -> set[str]:
        return {p for f in self.requested if (p := ctx.resolve(f))}

    def acceptors(self, ctx) -> set[str]:
        return {p for f in self.accepted if (p := ctx.resolve(f))}


class Invoice:
    def __init__(self, doc):
        self.doc = doc
        self.order: Order | None = None
        self.suppliers: set[str] = set()
        self.label: str | None = None
        self.day: date | None = None
        self.lines: list[Line] = []
        self.number: str | None = None


def _supplier_parties(ctx: Context, doc: str) -> list:
    facts = ctx.doc_facts(doc)
    labelled = [f for f in facts if f.kind == "party" and f.subject_name and "signatory_for" not in f.details
                and SUPPLIER_LABEL.search(f.label or "")]
    return labelled or [f for f in facts if f.kind == "issuer" and f.subject_name]


class _Index:
    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.orders: dict[str, Order] = {}
        for f in ctx.by_kind.get("requested_by", []):
            if not f.counterparty:
                continue
            order = self.orders.setdefault(f.counterparty, Order(f.counterparty))
            order.requested.append(f)
            if f.document_id not in order.docs:
                order.docs.append(f.document_id)
        for order in self.orders.values():
            for doc in order.docs:
                facts = ctx.doc_facts(doc)
                for p in _supplier_parties(ctx, doc):
                    order.suppliers.add(normalise(p.subject_name))
                    order.supplier_label = order.supplier_label or p.subject_name
                    if p.value and p.value != p.counterparty:
                        order.supplier_ids.add(p.value)
                for g in facts:
                    if g.kind == "field" and not g.details and g.value and SUPPLIER_LABEL.search(g.label or "") \
                            and re.search(r"\bid\b|\bno\b|number|code", g.label or "", re.I):
                        order.supplier_ids.add(g.value)
                    if g.kind == "date" and not g.details and order.day is None:
                        order.day = fact_date(g)
                    if g.kind == "amount" and not g.details and re.search(r"total", g.label or "", re.I):
                        order.total, order.total_fact = to_amount(g.value), g
                order.lines += _lines(ctx, doc)
        for f in ctx.by_kind.get("received_by", []):
            order = self.orders.get(f.counterparty or "")
            if order is None:
                continue
            order.accepted.append(f)
            if f.document_id not in order.receipt_docs:
                order.receipt_docs.append(f.document_id)
            if ctx.doc_has(f.document_id, "logged_by"):
                order.logged = True
            day = next((d for g in ctx.doc_facts(f.document_id) if g.kind == "date" and (d := fact_date(g))), None)
            order.accepted_day = order.accepted_day or day
        # invoices: other documents with priced lines that quote an order's reference
        self.invoices: list[Invoice] = []
        order_docs = {d for o in self.orders.values() for d in o.docs + o.receipt_docs}
        for doc in ctx.by_doc:
            if doc in order_docs or ctx.doc_has(doc, "claimed_by"):
                continue
            facts = ctx.doc_facts(doc)
            refs = [g.value for g in facts if g.kind == "field" and not g.details and g.value in self.orders]
            if not refs:
                continue
            lines = [ln for ln in _lines(ctx, doc) if ln.price is not None]
            if not lines:
                continue
            inv = Invoice(doc)
            inv.order = self.orders[refs[0]]
            issuers = [g for g in facts if g.kind == "issuer" and g.subject_name]
            inv.suppliers = {normalise(g.subject_name) for g in issuers} or set(inv.order.suppliers)
            inv.label = issuers[0].subject_name if issuers else inv.order.supplier_label
            inv.day = next((d for g in facts if g.kind == "date" and not g.details and (d := fact_date(g))), None) \
                or inv.order.day
            inv.number = next((g.counterparty for g in facts if g.counterparty and g.counterparty not in self.orders),
                              None)
            inv.lines = lines
            self.invoices.append(inv)
        self._movements = None

    # --- stock movement listings ----------------------------------------------------------
    def movements(self) -> list[dict]:
        """Held movement rows: {doc, day, kind, site, item, qty, ref, fact}; and per listing the items covered."""
        if self._movements is None:
            rows, covered = [], defaultdict(set)
            for f in self.ctx.by_kind.get("line", []):
                d, doc = f.details, f.document_id
                if not d:
                    continue
                mk, ik = _key(d, MOVE_KEY), _key(d, ITEM_KEY)
                if not mk or not ik or not d.get(ik):
                    continue
                sk, rk, dk, qk = _key(d, SITE_KEY), _key(d, MOVE_DOC_KEY), _key(d, DATE_KEY), _key(d, QTY_KEY)
                rows.append({"doc": doc, "day": to_date(d.get(dk)) if dk else fact_date(f), "kind": d.get(mk) or "",
                             "site": (d.get(sk) or "").strip() if sk else "", "item": d[ik].strip(),
                             "qty": _first_number(d.get(qk)) if qk else None,
                             "ref": (d.get(rk) or "").strip() if rk else "", "fact": f})
                covered[doc].add(d[ik].strip())
            for doc in list(covered):  # a header filter listing the items asked for covers them too
                for f in self.ctx.doc_facts(doc):
                    if f.kind == "field" and not f.details and f.value and re.search(r"filter|items?", f.label or "", re.I):
                        covered[doc] |= {t for t in re.split(r"[=,;\s]+", f.value) if t}
            self._movements = (rows, covered)
        return self._movements[0]

    def covered(self) -> dict[str, set[str]]:
        self.movements()
        return self._movements[1]


def _index(ctx: Context) -> _Index:
    if "purchasing_index" not in ctx._cache:
        ctx._cache["purchasing_index"] = _Index(ctx)
    return ctx._cache["purchasing_index"]


# --- ties between a person and a supplier (reusing parties.py and accounts.py) ---------------------


def _ties(ctx: Context, pid: str, names: set[str], ids: set[str]) -> list[tuple[list, str]]:
    """(facts, text) for every held document tying the person to the supplier."""
    from auditclue.crosschecks.accounts import _arranger_benefit
    from auditclue.crosschecks.parties import _owner_facts, _role_text

    who = ctx.person_name(pid) or pid
    found = []
    owners = [f for f in _owner_facts(ctx) if normalise(f.counterparty or "") in names]
    for f in owners:
        if ctx.resolve(f) == pid:
            found.append(([f], f"the registry names {who} as {_role_text(f)} of {f.counterparty}"))
    contacts = [f for f in ctx.by_kind.get("household_contact", []) if f.subject_name
                and (f.counterparty == pid or pid in ctx.doc_subjects(f.document_id))]
    for f in owners:
        for c in contacts:
            if f.subject_name and normalise(c.subject_name) == normalise(f.subject_name) and ctx.resolve(f) != pid:
                found.append(([f, c], f"the registry names {f.subject_name} as {_role_text(f)} of {f.counterparty}, "
                                      f"listed as {c.value or 'household contact'} in {who}'s personnel file"))
    homes = {normalise(a.value): a for a in ctx.address_facts_of(pid) if not a.details}
    for doc in {f.document_id for f in owners}:
        for a in ctx.doc_facts(doc):
            if a.kind == "address" and a.value and normalise(a.value) in homes:
                found.append(([a, homes[normalise(a.value)]], f"the supplier is registered at {a.value}, "
                                                              f"{who}'s home address"))
    seen = set()
    for p in ctx.payments():
        if p.source == "account_record" or p.account in seen:
            continue
        if not (p.payee_key in ids or normalise(p.payee_name or "") in names):
            continue
        seen.add(p.account)
        for h in [h for h in ctx.holders() if h.account == p.account] or [None]:
            texts, cited, _ = _arranger_benefit(ctx, pid, p.account, h.name if h else None,
                                                h.address_fact if h else None, h.pid if h else None)
            text = f"{p.payee_name or 'the supplier'} is paid into {p.account}: " + "; ".join(texts)
            if texts and text not in {t for _, t in found}:
                found.append(([p.account_fact] + cited, text))
    return found


def _disclosure(ctx: Context, pid: str, label: str, ids: set[str], first: date | None) -> tuple[str, str]:
    """('timely' | 'late' | 'none', text) of the person's disclosure about the supplier."""
    from auditclue.crosschecks.parties import _disclosures, _timing

    found = _disclosures(ctx, pid, label, ids)
    timing = _timing(found, first, None)
    return ("timely" if timing in ("timely", "before_payment") else timing,
            ", ".join(t for t, _, _ in found))


# --- B5: requester accepted, stores empty, own statement, tie ---------------------------------------


def _stores_none(ctx: Context, pid: str, order: Order) -> list:
    """Facts positively showing stores received nothing for the order: a statement by someone else, tied to the
    order's documents, saying no delivery was booked or logged; or a held movement listing that covers the order's
    items over the acceptance date with no receipt row for the order."""
    ix = _index(ctx)
    entries = {e for d in order.docs + order.receipt_docs for e in ctx.doc_entries(d)}
    out = []
    for f in ctx.by_kind.get("statement", []):
        text = f"{f.quote or ''} {f.value or ''}"
        speaker = ctx.resolve(f)
        tied = set(f.entry_ids) & entries or order.ref in text
        if speaker and speaker != pid and tied and STORES_NONE.search(text) and not NEGATED_NONE.search(text):
            out.append(f)
    items = {ln.item for ln in order.lines if ln.item}
    day = order.accepted_day or order.day
    if items and day:
        rows = ix.movements()
        for doc, covered in ix.covered().items():
            days = [r["day"] for r in rows if r["doc"] == doc and r["day"]]
            if not (items <= covered) or not days or not (min(days) <= day <= max(days)):
                continue
            if not any(r["ref"] == order.ref and RECEIPT_MOVE.search(r["kind"]) for r in rows if r["doc"] == doc):
                header = next((f for f in ctx.doc_facts(doc) if not f.details), None) or \
                    next(r["fact"] for r in rows if r["doc"] == doc)
                out.append(header)
    return out


@crosscheck("self_accepted_tied_supplier", needs=(("requested_by",), ("received_by",), ("statement",)),
            summary="Requester accepted the goods, stores logged nothing, they vouched for delivery, and are tied to "
                    "the supplier.")
def self_accepted_tied_supplier(ctx: Context) -> list[Mismatch]:
    """The requester accepted the delivery themselves with no stores entry and vouched for it in writing; a held
    document ties them to the supplier with no timely disclosure (without the tie: conduct only)."""
    ix = _index(ctx)
    groups: dict[tuple[str, str], list[Order]] = defaultdict(list)
    for order in ix.orders.values():
        if order.logged or not order.accepted:
            continue
        for pid in order.requesters(ctx) & order.acceptors(ctx):
            key = sorted(order.suppliers)[0] if order.suppliers else order.ref
            groups[(pid, key)].append(order)
    found = []
    for (pid, _), orders in sorted(groups.items()):
        refs = {o.ref for o in orders}
        docs = {d for o in orders for d in o.docs + o.receipt_docs}
        said = list({(f.quote or f.value): f for f in ctx.said(pid, SIGNED_TOPIC, docs=docs, refs=refs)}.values())
        if not said:
            continue  # requester = acceptor alone is requester_accepted_no_stores; this check needs the vouching
        names = set().union(*(o.suppliers for o in orders))
        ids = set().union(*(o.supplier_ids for o in orders))
        label = next((o.supplier_label for o in orders if o.supplier_label), None) or sorted(refs)[0]
        if ctx.people is not None and any(ctx.people.delegations_to(pid, d) for o in orders
                                          for d in filter(None, (o.accepted_day,))):
            delegated = True
        else:
            delegated = False
        ties = _ties(ctx, pid, names, ids)
        none = list({(f.quote or f.value or f.document_id): f for o in orders for f in _stores_none(ctx, pid, o)}.values())
        first = min((o.day for o in orders if o.day), default=None)
        timing, filed = _disclosure(ctx, pid, label, ids, first) if ties else ("none", "")
        who = ctx.describe(pid)
        listed = ", ".join(sorted(refs))
        text = (f"{who} requested and accepted {len(orders)} order(s) from {label} ({listed}) with no stores log entry, "
                f"and wrote: " + "; ".join(f"on {f.date} {quoted(f)}" for f in said[:2]))
        if none:
            text += "; stores records show no receipt: " + "; ".join(
                f"{f.subject_name} on {f.date}: {quoted(f)}" if f.kind == "statement" else
                f"the held movement listing {f.document_id} has no receipt for the order" for f in none[:2])
        severity = Severity(conduct=0.4)
        if ties:
            text += "; tie to the supplier: " + "; ".join(t for _, t in ties)
            if timing == "timely":
                text += f"; disclosed in time ({filed})"
                severity.explained = True
            elif timing == "late":
                text += f"; disclosed late ({filed})"
            else:
                text += "; no disclosure found"
            if none:
                severity.contradiction = 0.5 + 0.1 * min(4, len(orders) - 1)
        else:
            text += "; no held document ties them to the supplier, so this is conduct only (no benefit shown)"
        if delegated:
            text += "; a delegation to this person was valid on the acceptance date"
            severity.explained = True
        benefit = bool(ties) and not severity.explained
        knowledge = bool(none) and bool(ties)
        facts = [f for o in orders for f in o.requested + o.accepted if ctx.resolve(f) == pid] + said
        facts += [f for fs, _ in ties for f in fs if f is not None]
        context = [(ctx.resolve(f), "stores_statement") for f in none if f.kind == "statement" and ctx.resolve(f)]
        scheme = [e for o in orders for d in o.docs + o.receipt_docs for e in ctx.doc_entries(d)]
        innocent = INNOCENT_B5 + ([DECLARED_LATE] if timing == "late" else [])
        roles = [(pid, "requested_by"), (pid, "received_by"), (pid, "vouched_for_delivery")]
        found.append(ctx.mismatch("self_accepted_tied_supplier", facts, text + ".", severity, innocent,
                                  persons=roles, context=context, auto_persons=False, context_facts=none,
                                  counterparties=[label, *sorted(refs)], scheme_entries=scheme,
                                  person_components={pid: {"benefit": benefit, "knowledge": knowledge}}))
    return found


# --- B1: invoice price above standard ---------------------------------------------------------------


def _standard_costs(ctx: Context) -> dict[str, Decimal]:
    """Item -> standard cost from an item-master table in the case database (any table with an item column and a
    standard-cost column); empty without a ledger or such a table."""
    def build():
        if ctx.ledger is None:
            return {}
        cols = ctx.ledger._query("SELECT table, name FROM system.columns WHERE database = currentDatabase()")
        tables = defaultdict(list)
        for r in cols:
            tables[r["table"]].append(r["name"])
        for table, names in sorted(tables.items()):
            item = next((n for n in names if re.fullmatch(r"item(_?(no|id|code|number))?", n, re.I)), None)
            cost = next((n for n in names if re.search(r"standard", n, re.I) and re.search(r"cost|price", n, re.I)),
                        None)
            if item and cost:
                rows = ctx.ledger._query(f"SELECT toString(`{item}`) AS i, toString(`{cost}`) AS c FROM `{table}`")
                return {r["i"].strip(): v for r in rows if (v := to_amount((r["c"] or "").replace(",", "")))}
        return {}
    return ctx._cached("purchasing_standard", build)


def _price_lists(ctx: Context, ix: _Index) -> dict[str, list[tuple[Decimal, object]]]:
    """Item -> (price, fact) from held rows outside orders and invoices that carry an item and a price (a price
    list or contract schedule)."""
    def build():
        skip = {d for o in ix.orders.values() for d in o.docs + o.receipt_docs} | {i.doc for i in ix.invoices}
        out = defaultdict(list)
        claims = {f.document_id for f in ctx.by_kind.get("claimed_by", [])}
        for f in ctx.by_kind.get("line", []):
            if not f.details or f.document_id in skip or f.document_id in claims \
                    or _key(f.details, MOVE_KEY) or _key(f.details, COUNTED_KEY):
                continue
            ln = Line(f)
            if ln.item and ln.price is not None:
                out[ln.item].append((ln.price, f))
        return out
    return ctx._cached("purchasing_price_lists", build)


def _approvers(ctx: Context, inv: Invoice) -> set[str]:
    """Who approved the purchase: approved_by on the order or on the invoice itself (an approval of the payment on a
    voucher or payment document is the payment step, not the price, and is context)."""
    if not hasattr(inv, "_approvers"):
        inv._approvers = {p for d in [inv.doc, *inv.order.docs] for f in ctx.actors(d)
                          if f.kind == "approved_by" and (p := ctx.resolve(f))}
    return inv._approvers


@crosscheck("invoice_price_above_standard", needs=(("line",), ("requested_by",)),
            summary="Invoice unit prices above standard cost or the supplier's earlier price, repeatedly, for one "
                    "requester or approver.")
def invoice_price_above_standard(ctx: Context) -> list[Mismatch]:
    """Supplier invoice unit prices above the item's standard cost (or the supplier's earlier price) beyond the
    floor, on REPEAT_MIN or more invoices tied to one requester or approver; peers paying the same, or a held price
    list covering the price, explain a line."""
    ix = _index(ctx)
    if not ix.invoices:
        return []
    standard = _standard_costs(ctx)
    if not standard:
        ctx.note("invoice_price_above_standard", "no item master with standard costs: compared with the same "
                                                 "supplier's earlier invoice prices only")
    lists = _price_lists(ctx, ix)
    by_item = defaultdict(list)  # item -> (invoice, line)
    for inv in ix.invoices:
        for ln in inv.lines:
            if ln.item:
                by_item[ln.item].append((inv, ln))
    flagged = []  # (invoice, line, reference, how, excess)
    for inv in ix.invoices:
        people_ = inv.order.requesters(ctx) | _approvers(ctx, inv)
        for ln in inv.lines:
            if not ln.item or ln.price is None or ln.price <= 0:
                continue
            ref, how = standard.get(ln.item), "standard cost"
            if ref is None:
                earlier = [(o.day, o_ln.price) for o, o_ln in by_item[ln.item]
                           if o.suppliers & inv.suppliers and o.day and inv.day and o.day < inv.day]
                if not earlier:
                    continue
                ref, how = min(earlier)[1], "the supplier's earlier price"
            if ref <= 0 or ln.price < ref * (1 + PRICE_FLOOR_SHARE):
                continue
            excess = (ln.price - ref) * (ln.qty if ln.qty and ln.qty > 0 else Decimal(1))
            if excess < PRICE_FLOOR_AMOUNT:
                continue
            peers = [o_ln.price for o, o_ln in by_item[ln.item] if o is not inv
                     and not (o.order.requesters(ctx) | _approvers(ctx, o)) & people_]
            if peers and Decimal(str(statistics.median(peers))) * (1 + PRICE_FLOOR_SHARE) >= ln.price:
                continue  # others pay this price too: a market or supplier-wide increase, not this person's
            listed = [f for p, f in lists.get(ln.item, []) if p >= ln.price * (1 - PRICE_LIST_TOLERANCE)]
            if listed:
                continue  # a held price list covers the invoiced price
            flagged.append((inv, ln, ref, how, excess))
    by_person: dict[str, list] = defaultdict(list)
    for row in flagged:
        inv = row[0]
        for pid in inv.order.requesters(ctx):
            by_person[(pid, "requested_by")].append(row)
        for pid in _approvers(ctx, inv):
            by_person[(pid, "approved_by")].append(row)
    found, reported = [], set()
    for (pid, role), rows in sorted(by_person.items()):
        invoices = list(dict.fromkeys(r[0].number or r[0].doc for r in rows))  # copies of one invoice count once
        if len(invoices) < REPEAT_MIN:
            continue
        reported |= {id(r[1]) for r in rows}
        ratios = [float(r[1].price / r[2] - 1) for r in rows]
        total = sum((r[4] for r in rows), Decimal(0))
        names = set().union(*(r[0].suppliers for r in rows))
        ids = set().union(*(r[0].order.supplier_ids for r in rows))
        ties = _ties(ctx, pid, names, ids)
        first = min((r[0].day for r in rows if r[0].day), default=None)
        label = next((r[0].label for r in rows if r[0].label), "the suppliers")
        timing, filed = _disclosure(ctx, pid, label, ids, first) if ties else ("none", "")
        severity = Severity(contradiction=min(1.0, 0.5 + statistics.mean(ratios)), explained=timing == "timely")
        text = (f"{len(invoices)} supplier invoices for orders {'requested' if role == 'requested_by' else 'approved'} "
                f"by {ctx.describe(pid)} charge more than the reference price: " + "; ".join(
                    f"{r[0].number or r[0].doc} {r[1].item} {money(r[1].price)} against {r[3]} {money(r[2])} "
                    f"(+{float(r[1].price / r[2] - 1):.1%}, {money(r[4])} on the line)" for r in rows[:6])
                + f"; together {money(total)} above reference (floor: {PRICE_FLOOR_SHARE:.0%} and "
                  f"{money(PRICE_FLOOR_AMOUNT)} per line; peers pay less)")
        accepted = [r[0].order.ref for r in rows if pid in r[0].order.acceptors(ctx)]
        if accepted:
            text += f"; {ctx.person_name(pid)} also accepted the deliveries of {', '.join(sorted(set(accepted)))}"
        if ties:
            text += "; tie to the supplier: " + "; ".join(t for _, t in ties)
            text += f"; disclosed in time ({filed})" if timing == "timely" else (
                f"; disclosed late ({filed})" if timing == "late" else "; no disclosure found")
        else:
            text += "; no held document ties them to the supplier (no personal gain shown)"
        facts = [r[1].fact for r in rows] + [f for r in rows for f in r[0].order.requested if ctx.resolve(f) == pid]
        facts += [f for fs, _ in ties for f in fs if f is not None]
        scheme = [e for r in rows for e in ctx.doc_entries(r[0].doc)]
        found.append(ctx.mismatch("invoice_price_above_standard", facts, text + ".", severity, INNOCENT_PRICE,
                                  persons=[(pid, role)], auto_persons=False, doc_context=False,
                                  counterparties=sorted({r[0].label for r in rows if r[0].label}),
                                  scheme_entries=scheme,
                                  person_components={pid: {"benefit": bool(ties) and timing != "timely"}}))
    for inv, ln, ref, how, excess in flagged:  # one or two high prices: context, no candidate
        if id(ln) in reported:
            continue
        holders = sorted(inv.order.requesters(ctx) | _approvers(ctx, inv))
        text = (f"Context: {inv.number or inv.doc} ({inv.label or 'supplier'}) charges {money(ln.price)} for "
                f"{ln.item} against {how} {money(ref)} (+{float(ln.price / ref - 1):.1%}, {money(excess)} on the line); "
                f"fewer than {REPEAT_MIN} such invoices are tied to one person, so no one is a candidate.")
        m = ctx.mismatch("invoice_price_above_standard", [ln.fact], text, Severity(conduct=SINGLE_PRICE_SEVERITY),
                         INNOCENT_PRICE, context=[(p, "order_person") for p in holders], auto_persons=False,
                         doc_context=False, counterparties=[inv.label or ""], scheme_entries=ctx.doc_entries(inv.doc))
        found.append(m)
    return found


# --- B2: one receipt claimed twice ------------------------------------------------------------------

B2 = "receipt_claimed_twice"


def _receipt_identity(ctx: Context, doc: str) -> tuple | None:
    """(number, merchant, date, total) of a held receipt; number None when the receipt shows none."""
    from auditclue.crosschecks.amounts import _receipt_total

    facts = ctx.doc_facts(doc)
    merchant = next((normalise(f.subject_name) for f in facts if f.kind == "issuer" and f.subject_name), None)
    day = next((d for f in facts if f.kind == "date" and not f.details and (d := fact_date(f))), None)
    total, _ = _receipt_total(ctx, doc)
    number = next((f.value.strip() for f in facts if f.kind == "field" and not f.details and f.value
                   and RECEIPT_NO_LABEL.search(f.label or "")), None)
    if merchant is None or day is None or total is None:
        return None
    return number, merchant, day, total


def _submitted(ctx: Context, doc: str) -> date | None:
    return next((d for f in ctx.doc_facts(doc) if f.kind == "date" and not f.details
                 and re.search(r"submit|claim", f.label or "", re.I) and (d := fact_date(f))), None)


@crosscheck(B2, needs=(("claimed_by",), ("issuer",), ("amount",)),
            summary="One receipt (same number, merchant, date and total) is claimed on two claim lines.")
def receipt_claimed_twice(ctx: Context) -> list[Mismatch]:
    """The same receipt - one held receipt document, or two held receipts with the same receipt number, merchant,
    date and total - is paired with two claim lines (two claims, or two lines of one claim)."""
    from auditclue.crosschecks.amounts import _line_amounts, _pair_receipts, _repayments

    uses: dict[tuple, list] = defaultdict(list)  # identity -> [(claim doc, line, receipt doc, claimant fact)]
    unnumbered: dict[tuple, set[str]] = defaultdict(set)
    seen = set()
    for claimant in ctx.by_kind.get("claimed_by", []):
        doc = claimant.document_id
        if doc in seen:
            continue
        seen.add(doc)
        for line, receipt in _pair_receipts(ctx, doc, _line_amounts(ctx, doc)):
            ident = _receipt_identity(ctx, receipt)
            if ident is None:
                continue
            number, merchant, day, total = ident
            key = ("number", number, merchant, day, total) if number else ("doc", receipt)
            if not number:
                unnumbered[(merchant, day, total)].add(receipt)
            uses[key].append((doc, line, receipt, claimant))
    found = []
    for doc in seen:  # two identical lines of one claim with only one receipt held for them: unresolved
        lines = _line_amounts(ctx, doc)
        paired = {id(line) for line, _ in _pair_receipts(ctx, doc, lines)}
        groups = defaultdict(list)
        for line in lines:
            groups[(normalise(line.counterparty or ""), fact_date(line), to_amount(line.value))].append(line)
        for (merchant, day, amount), same in groups.items():
            if len(same) < 2 or not merchant or day is None or sum(id(x) in paired for x in same) != 1:
                continue
            claimant = next(f for f in ctx.by_kind.get("claimed_by", []) if f.document_id == doc)
            pid = ctx.resolve(claimant)
            text = (f"Unresolved: claim {claimant.counterparty or doc} has {len(same)} lines for {same[0].counterparty} on "
                    f"{day} of {money(amount)} each, but only one receipt for them is held; request the claim's receipts "
                    f"before treating it as one receipt claimed twice.")
            m = ctx.mismatch(B2, same + [claimant], text, Severity(conduct=0.3), INNOCENT_RECEIPT + [MISSING],
                             persons=[(pid, "claimed_by")] if pid else [], auto_persons=False, doc_context=False,
                             counterparties=[claimant.counterparty or doc], scheme_entries=ctx.doc_entries(doc))
            m.severity_components["unresolved"] = "second receipt not held"
            m.severity_components["request_entry_id"] = next(iter(ctx.doc_entries(doc)), None)
            found.append(m)
    for (merchant, day, total), receipts in unnumbered.items():
        if len(receipts) > 1:
            ctx.note(B2, f"{len(receipts)} held receipts from {merchant} on {day} for {money(total)} carry no receipt "
                         f"number, so whether they are one receipt or two is not shown")
    for key, rows in uses.items():
        distinct = list(dict.fromkeys((doc, row_key(line)) for doc, line, _, _ in rows))
        if len(distinct) < 2:
            continue
        rows = sorted(rows, key=lambda r: (_submitted(ctx, r[0]) or date.max, r[3].counterparty or "", r[1].locator))
        first, later = rows[0], rows[1:]
        claimants = [ctx.resolve(r[3]) for r in rows]
        number = key[1] if key[0] == "number" else None
        merchant = next((f.subject_name for f in ctx.doc_facts(first[2]) if f.kind == "issuer"), "the merchant")
        total = _receipt_identity(ctx, first[2])[3]
        claims = ", ".join(f"{r[3].counterparty or r[0]} line {r[1].details.get('Line') or '?'} "
                           f"({money(to_amount(r[1].value) or Decimal(0))})" for r in rows)
        text = (f"Receipt {number or first[2]} from {merchant} dated {fact_date(first[1]) or '?'} for {money(total)} is "
                f"claimed {len(distinct)} times: {claims}")
        severity = Severity(contradiction=0.7)
        repaid = [f for r in later for f in _repayments(ctx, r[0], r[3].counterparty)
                  if (a := to_amount(f.value)) is not None and a >= (to_amount(r[1].value) or Decimal(0))]
        if repaid:
            text += f"; a later document naming the claim records {money(to_amount(repaid[0].value))}"
            severity.explained = True
        persons, context, personal = [], [], {}
        for r, pid in zip(rows, claimants):
            if not pid:
                continue
            if r in later:
                persons.append((pid, "claimed_again"))
                personal[pid] = {"benefit": not severity.explained}
            elif pid not in {c for c, _ in persons}:
                context.append((pid, "claimed_first"))
        if claimants[0] and claimants[0] in {p for p, _ in persons}:
            text += f"; both claims are by {ctx.describe(claimants[0])}"
        elif persons:
            text += ("; claimed first by " + (ctx.describe(claimants[0]) if claimants[0] else "an unidentified claimant")
                     + ", then by " + ", ".join(ctx.describe(p) for p, _ in persons))
        approvers = [(f_pid, "approved_claim") for r in rows for f in ctx.actors(r[0])
                     if f.kind == "approved_by" and (f_pid := ctx.resolve(f))]
        facts = [r[1] for r in rows] + [r[3] for r in rows] + [f for r in rows for f in ctx.doc_facts(r[2])
                                                                 if f.kind == "field" and RECEIPT_NO_LABEL.search(f.label or "")]
        facts += repaid
        scheme = [e for r in later for e in ctx.doc_entries(r[0])]
        found.append(ctx.mismatch(B2, facts, text + ".", severity, INNOCENT_RECEIPT, persons=persons,
                                  context=context + approvers, auto_persons=False, doc_context=False,
                                  counterparties=[merchant, number or first[2]], scheme_entries=scheme,
                                  person_components=personal))
    return found


# --- B4: orders split to stay under an approval limit ------------------------------------------------

B4 = "split_orders_under_limit"
GENERIC_SHARE = 0.2  # an item on more than this share of all held orders ...
GENERIC_SUPPLIERS = 3  # ... and from at least this many suppliers (freight, handling) is not "the goods"


def _order_approvers(ctx: Context, ix: _Index) -> dict[str, set[str]]:
    """Order ref -> approvers: approved_by on the order; else the approver the ledger records for its entries."""
    def build():
        out = {}
        ledger_approver = {}
        entries = sorted({e for o in ix.orders.values() for d in o.docs for e in ctx.doc_entries(d)})
        if ctx.ledger is not None and entries:
            listed = ", ".join(ctx.ledger._q(e) for e in entries)
            for r in ctx.ledger._query(f"SELECT entry_number, approver_id FROM entries WHERE entry_number IN ({listed})"):
                if (r.get("approver_id") or "").strip():
                    ledger_approver[r["entry_number"]] = r["approver_id"].strip()
        for ref, o in ix.orders.items():
            own = {p for d in o.docs for f in ctx.actors(d) if f.kind == "approved_by" and (p := ctx.resolve(f))}
            out[ref] = own or {ledger_approver[e] for d in o.docs for e in ctx.doc_entries(d) if e in ledger_approver}
        return out
    return ctx._cached("purchasing_order_approvers", build)


def _limit(ctx: Context, pid: str) -> Decimal | None:
    person = ctx.person(pid)
    return ctx.people.approval_limit(person.title) if person is not None and ctx.people is not None else None


def _order_total(o: Order) -> Decimal | None:
    if o.total is not None:
        return o.total
    parts = [ln.price * ln.qty for ln in o.lines if ln.price is not None and ln.qty is not None]
    return sum(parts, Decimal(0)) if parts and len(parts) == len(o.lines) else None


@crosscheck(B4, needs=(("requested_by",),),
            summary="Orders of one requester to one supplier within a week, same goods, each under the approver's "
                    "limit and together over it.")
def split_orders_under_limit(ctx: Context) -> list[Mismatch]:
    """Held orders of one requester to one supplier within SPLIT_WINDOW_DAYS, for the same goods, each below the
    approval limit of the person who approved it and together above it; an approver whose limit covers the total, or
    a delegation to the approver, clears it."""
    if ctx.people is None:
        return []
    ix = _index(ctx)
    approvers = _order_approvers(ctx, ix)
    counts, sellers = defaultdict(int), defaultdict(set)
    for o in ix.orders.values():
        for g in {ln.goods for ln in o.lines}:
            counts[g] += 1
            sellers[g] |= o.suppliers
    generic = {g for g, n in counts.items() if n > GENERIC_SHARE * len(ix.orders)
               and len(sellers[g]) >= GENERIC_SUPPLIERS}
    groups = defaultdict(list)
    for o in ix.orders.values():
        if o.day is None or _order_total(o) is None:
            continue
        for pid in o.requesters(ctx):
            groups[(pid, tuple(sorted(o.suppliers)) or (o.ref,))].append(o)
    found, used = [], set()
    for (pid, _), orders in sorted(groups.items()):
        orders.sort(key=lambda o: (o.day, o.ref))
        for i, start in enumerate(orders):
            if start.ref in used:
                continue
            goods = {ln.goods for ln in start.lines} - generic
            cluster = [start] + [o for o in orders[i + 1:] if (o.day - start.day).days <= SPLIT_WINDOW_DAYS
                                 and o.ref not in used and goods & ({ln.goods for ln in o.lines} - generic)]
            if len(cluster) < 2:
                continue
            signers = set().union(*(approvers.get(o.ref, set()) for o in cluster))
            limits = {a: _limit(ctx, a) for a in signers}
            if not signers or any(v is None for v in limits.values()):
                continue  # who approved, or their limit, is not shown: nothing to compare
            total = sum((_order_total(o) for o in cluster), Decimal(0))
            lim = min(limits.values())
            if not lim.is_finite() or any(_order_total(o) >= lim for o in cluster) or total <= lim:
                continue
            if any(v >= total for v in limits.values()):
                continue  # someone whose limit covers the combined total approved part of it
            delegated = any(ctx.people.delegations_to(a, o.day) for a in signers for o in cluster)
            used |= {o.ref for o in cluster}
            listed = "; ".join(f"{o.ref} {o.day} {money(_order_total(o))}" for o in cluster)
            shared = ", ".join(sorted(goods & set().union(*({ln.goods for ln in o.lines} for o in cluster[1:]))))
            text = (f"{ctx.describe(pid)} raised {len(cluster)} orders to {cluster[0].supplier_label or 'one supplier'} "
                    f"within {(cluster[-1].day - cluster[0].day).days} days for the same goods ({shared}): {listed}; "
                    f"each is below the {money(lim)} approval limit of "
                    + ", ".join(ctx.describe(a) for a in sorted(signers))
                    + f", together {money(total)}, which needs a higher authority")
            severity = Severity(conduct=0.4, explained=delegated)
            if delegated:
                text += "; a delegation to the approver was valid then (check its limit)"
            names = set().union(*(o.suppliers for o in cluster))
            ids = set().union(*(o.supplier_ids for o in cluster))
            ties = _ties(ctx, pid, names, ids)
            if ties:
                text += "; tie to the supplier: " + "; ".join(t for _, t in ties)
            else:
                text += "; no held document ties the requester to the supplier (no personal gain shown)"
            facts = [f for o in cluster for f in o.requested if ctx.resolve(f) == pid]
            facts += [o.total_fact for o in cluster if o.total_fact is not None]
            facts += [f for fs, _ in ties for f in fs if f is not None]
            found.append(ctx.mismatch(B4, facts, text + ".", severity, INNOCENT_SPLIT,
                                      persons=[(pid, "split_orders")],
                                      context=[(a, "approved_under_limit") for a in sorted(signers) if a != pid],
                                      auto_persons=False, doc_context=False,
                                      counterparties=[cluster[0].supplier_label or "", *[o.ref for o in cluster]],
                                      scheme_entries=[e for o in cluster for d in o.docs for e in ctx.doc_entries(d)],
                                      person_components={pid: {"benefit": bool(ties) and not delegated}}))
    return found


# --- B3: a signed count the movement records do not support ------------------------------------------

B3 = "count_not_supported"
COUNT_FLOOR_SHARE = 0.05  # a count gain counts from 5% of book ...
COUNT_FLOOR_AMOUNT = Decimal("100.00")  # ... and 100.00 at unit cost
COUNT_IQR_FACTOR = 3.0  # and above Q3 + 3 IQR of the relative count variances of all held count lines
COUNT_POPULATION_MIN = 10
RECOUNT_DAYS = 120
COUNT_TOPIC = ({"count", "counted", "counts", "variance", "recount", "stock"},)


def _count_lines(ctx: Context) -> list[dict]:
    """Every held count line: {doc, ref, day, site, counters, item, book, counted, cost, fact, entries}."""
    out = []
    for doc in {f.document_id for f in ctx.by_kind.get("counted_by", [])}:
        facts = ctx.doc_facts(doc)
        counters = [f for f in facts if f.kind == "counted_by" and ctx.resolve(f)]
        day = next((d for f in facts if f.kind == "date" and not f.details and (d := fact_date(f))), None)
        site = next((f.value for f in facts if f.kind == "field" and not f.details and SITE_KEY.search(f.label or "")
                     and f.value), "")
        ref = next((f.counterparty for f in counters if f.counterparty), doc)
        for f in facts:
            d = f.details
            if not d or f.kind != "line":
                continue
            ik = _key(d, ITEM_KEY)
            bk = next((k for k in d if BOOK_KEY.search(k) and QTY_KEY.search(k)), None)
            ck = next((k for k in d if COUNTED_KEY.search(k) and QTY_KEY.search(k)), None)
            cost_k = _key(d, PRICE_KEY, NOT_PRICE_KEY)
            book, counted = (_first_number(d.get(bk)) if bk else None), (_first_number(d.get(ck)) if ck else None)
            if not ik or book is None or counted is None:
                continue
            out.append({"doc": doc, "ref": ref, "day": day, "site": site, "counters": counters, "item": d[ik].strip(),
                        "book": book, "counted": counted, "cost": to_amount(d.get(cost_k)) if cost_k else None,
                        "fact": f, "entries": ctx.doc_entries(doc)})
    return out


def _site_match(count_site: str, row_site: str) -> bool:
    return bool(row_site) and re.search(r"(^|[^0-9A-Za-z])" + re.escape(row_site) + r"($|[^0-9A-Za-z])",
                                        count_site or "", re.I) is not None


def _count_knowledge(ctx: Context, pid: str, line: dict) -> list:
    """The counter's own adjustment (ledger preparer or a change of the adjustment entry), or a message to the counter
    about the count tied to its entry."""
    out = []
    for e in line["entries"]:
        for f in ctx.by_kind.get("changed_by", []):
            if ctx.resolve(f) == pid and e in f.entry_ids:
                out.append(f)
    for f in ctx.by_kind.get("statement", []):
        if set(f.entry_ids) & set(line["entries"]) and ctx._addressee(f) == pid and ctx.resolve(f) != pid \
                and words_about(f, COUNT_TOPIC):
            out.append(f)
    return out


def words_about(fact, topic) -> bool:
    from auditclue.crosschecks.base import about
    return about(f"{fact.quote or ''} {fact.value or ''}", topic)


def _preparers(ctx: Context, entries: list[str]) -> set[str]:
    if ctx.ledger is None or not entries:
        return set()
    listed = ", ".join(ctx.ledger._q(e) for e in entries)
    return {r["preparer_id"].strip() for r in ctx.ledger._query(
        f"SELECT preparer_id FROM entries WHERE entry_number IN ({listed})") if (r.get("preparer_id") or "").strip()}


@crosscheck(B3, needs=(("counted_by",),),
            summary="A signed count above book for an item at a site that the held movement records do not support.")
def count_not_supported(ctx: Context) -> list[Mismatch]:
    """A count line counted above book beyond the floors and beyond the spread of all held count variances, while the
    held movement listing covering the item shows no receipt at that site booked soon after the count; a later
    recount that takes the gain back clears it. The counter is a candidate only with their own adjustment or a
    message telling them."""
    lines = _count_lines(ctx)
    if not lines:
        return []
    rel = sorted(abs(float((x["counted"] - x["book"]) / x["book"])) for x in lines if x["book"] > 0
                 and x["counted"] != x["book"])
    bar = COUNT_FLOOR_SHARE
    if len(rel) >= COUNT_POPULATION_MIN:
        q1, q3 = rel[len(rel) // 4], rel[(3 * len(rel)) // 4]
        bar = max(bar, q3 + COUNT_IQR_FACTOR * (q3 - q1))
    else:
        ctx.note(B3, f"only {len(rel)} held count lines with a variance: the spread of normal variances is not known, "
                     f"the floor {COUNT_FLOOR_SHARE:.0%} alone is used")
    ix = _index(ctx)
    rows, covered = ix.movements(), ix.covered()
    found = []
    for x in lines:
        gain = x["counted"] - x["book"]
        if gain <= 0 or x["book"] <= 0 or x["day"] is None:
            continue
        share = float(gain / x["book"])
        value = gain * (x["cost"] or Decimal(0))
        if share < bar or (x["cost"] is not None and value < COUNT_FLOOR_AMOUNT):
            continue
        later = [y for y in lines if y["item"] == x["item"] and y["site"] == x["site"] and y["day"] and x["day"]
                 < y["day"] <= x["day"] + timedelta(days=RECOUNT_DAYS) and y["counted"] <= x["counted"] - gain / 2]
        if later:
            continue  # a later documented recount takes the gain back
        listings = [doc for doc, items in covered.items() if x["item"] in items]
        spans = [(min(ds), max(ds)) for doc in listings
                 if (ds := [r["day"] for r in rows if r["doc"] == doc and r["day"]])]
        covering = [doc for doc, (lo, hi) in zip(listings, spans) if lo <= x["day"] <= hi]
        late = [r for r in rows if r["item"] == x["item"] and RECEIPT_MOVE.search(r["kind"]) and r["day"]
                and x["day"] <= r["day"] <= x["day"] + timedelta(days=COUNT_LATE_RECEIPT_DAYS)
                and (not r["site"] or _site_match(x["site"], r["site"])) and (r["qty"] or 0) >= gain]
        if late:
            continue  # goods counted before their receipt was booked
        counters = {ctx.resolve(f) for f in x["counters"]}
        preparers = _preparers(ctx, x["entries"])
        persons, context, cited = [], [], [x["fact"]] + x["counters"]
        for pid in sorted(counters):
            knew = _count_knowledge(ctx, pid, x)
            own = pid in preparers
            if knew or own:
                persons.append((pid, "counted_by"))
                cited += knew
            else:
                context.append((pid, "counted_by"))
        context += [(p, "prepared_adjustment") for p in sorted(preparers - counters)]
        text = (f"Count {x['ref']} on {x['day']} ({x['site'] or 'site not stated'}) records {x['counted']} of "
                f"{x['item']} against a book quantity of {x['book']}: {gain} more ({share:.1%}"
                + (f", {money(value)} at unit cost" if x["cost"] is not None else "")
                + f"; normal count variances in the held sheets stay below {bar:.1%})")
        if covering:
            text += (f"; the held movement listing {covering[0]} covering {x['item']} shows no receipt at that site "
                     f"within {COUNT_LATE_RECEIPT_DAYS} days after the count that would explain it")
            severity = Severity(contradiction=min(1.0, 0.4 + share))
        else:
            text = ("Unresolved: " + text + f"; no held movement listing covers {x['item']} on that date, so whether "
                                            f"the stock is there is not shown")
            severity = Severity(conduct=0.3)
        if persons:
            text += "; " + ", ".join(ctx.describe(p) for p, _ in persons) + (
                " signed the count and prepared or was told about the adjustment")
        else:
            text += "; no document shows the counter knew or made the adjustment, so no candidate"
        m = ctx.mismatch(B3, cited, text + ".", severity, INNOCENT_COUNT, persons=persons, context=context,
                         auto_persons=False, doc_context=False, counterparties=[x["ref"], x["item"]],
                         scheme_entries=x["entries"],
                         person_components={p: {"knowledge": bool(persons)} for p, _ in persons})
        if not covering:
            m.severity_components["unresolved"] = "stock movement listing for the item not held"
            m.severity_components["request_entry_id"] = next(iter(x["entries"]), None)
        found.append(m)
    return found
