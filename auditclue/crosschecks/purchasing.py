"""Purchasing cross-checks (task 19b, fix round 1): orders, deliveries, prices, receipts and stock counts.

These checks are evidence for a HUMAN. Every mismatch carries `severity_components["route"]`:
- "judgement": route to strong candidate at most (a reviewer decides); benefit and knowledge are never set by the
  check, severity at most JUDGEMENT_CAP;
- "gate_tie" (B5 only): the check found a tie to the supplier and names it as a fact reference
  (`severity_components["tie_fact_ids"]`, `["tie"]`, `["disclosure"]`); the gate's own tie and disclosure rule decides
  any benefit. B5 never sets benefit itself;
- "money" (B1 only): over-standard prices, with peer evidence, on invoices of a supplier tied to the person, with no
  disclosure before the supplier's first payment; benefit is set for that supplier's invoices only.

A document merely NOT HELD (or a page of it, or a reference the check cannot recognise) is never a contradiction:
such findings are conduct only (UNRESOLVED_SEVERITY) and carry `unresolved` (what is missing) and
`request_entry_id` (the entry whose request would return it).

- self_accepted_tied_supplier (B5, the worked example): the person who requested an order also accepted the
  delivery, no stores log names the order, and their own statement vouches for the delivery. The stores record
  counts only when it (a) comes from a stores or receiving role, or is a complete movement listing covering the
  goods; (b) names this supplier or this order; (c) is dated on or after the acceptance; (d) is not retracted
  later and not answered by a receipt record. Knowledge only when such a record exists and the person's own reply
  after it vouches for the receipt. Conduct only.
- invoice_price_above_standard (B1): invoice unit prices above the item master's standard (or the same supplier's
  earlier price) beyond PRICE_FLOOR_SHARE and PRICE_FLOOR_AMOUNT per line. A contradiction needs peer evidence: a
  held invoice line of the same item and unit, by another requester, at or near the reference. No peer, or a unit
  of measure that differs from the item master's, is unresolved. Peers paying the high price, or a held price
  document of that supplier covering it, clear the line. One invoice is counted once (copies, vouchers).
- receipt_claimed_twice (B2): two paid claims (different claim references) citing a held receipt with the same
  number, merchant, date and total, neither rejected, withdrawn or repaid, and claimed amounts that do not merely
  add up to the receipt (a shared bill).
- split_orders_under_limit (B4): held orders of one requester to one supplier within SPLIT_WINDOW_DAYS with the
  same goods lines, approved ON THE ORDER by a person whose authority-matrix limit each order is below and the total
  above. No approval on the orders: a note, no mismatch.
- count_not_supported (B3): a signed count above book beyond the floors and the spread of all held count
  variances, while a complete held movement listing covering the item, the site and the date shows no inbound
  movement that explains it. The counter is a candidate only with their own act on the adjustment.

Everything is read once per Context (`_index`), with lookups by order, supplier, entry, reference and item.
"""

import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from auditclue.crosschecks.base import (
    DECLARED,
    DELEGATION,
    MISSING,
    REVERSED,
    SAME_NAME,
    Mismatch,
    Severity,
    crosscheck,
    fact_date,
    has_word,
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
REPEAT_MIN = 3  # distinct invoices above reference for one person (no tie) before it is reported with a candidate
PRICE_LIST_TOLERANCE = Decimal("0.005")  # a price list entry at or above the invoiced price (0.5% rounding)
SPLIT_WINDOW_DAYS = 7  # the same window as the ledger finder split_under_limit
COUNT_LATE_RECEIPT_DAYS = 7  # inbound movements this close to a count may be goods counted before or after booking
RECEIPT_NEAR_DAYS = (3, 7)  # a receipt of the goods this many days before / after an acceptance answers it
SHARED_BILL_TOLERANCE = Decimal("0.01")
SINGLE_PRICE_SEVERITY = 0.15
UNRESOLVED_SEVERITY = 0.3
JUDGEMENT_CAP = 0.45

# --- column words (row keys of the reader's table facts) ---------------------------------------
ITEM_KEY = re.compile(r"^\s*(item|item\s*(no|number|code|id)\.?|part(\s*(no|number))?\.?|sku|article|"
                      r"material(\s*(no|number|code))?\.?)\s*$", re.I)
DESC_KEY = re.compile(r"descr|item text|particulars", re.I)
QTY_KEY = re.compile(r"\b(qty|quantity)\b", re.I)
PRICE_KEY = re.compile(r"\b(unit\s*(price|cost)|price|rate)\b", re.I)
NOT_PRICE_KEY = re.compile(r"\b(amount|total|standard|extended)\b", re.I)
MOVE_KEY = re.compile(r"\b(movement|transaction|type)\b", re.I)
MOVE_DOC_KEY = re.compile(r"\b(document|reference|ref|order)\b", re.I)
SITE_KEY = re.compile(r"\b(site|location|warehouse|store)\b", re.I)
DATE_KEY = re.compile(r"\bdate\b", re.I)
RECEIPT_MOVE = re.compile(r"\b(receipt|received|goods\s*in|inbound|delivery|grn)\b", re.I)
INBOUND_MOVE = re.compile(r"\b(receipt|received|goods\s*in|inbound|delivery|grn|transfer\s*in|return(ed)?\s*in|"
                          r"returns?)\b", re.I)
BOOK_KEY = re.compile(r"\b(book|system|expected)\b", re.I)
COUNTED_KEY = re.compile(r"\bcount(ed)?\b", re.I)
SUPPLIER_LABEL = re.compile(r"\b(supplier|vendor|seller)\b", re.I)
RECEIPT_NO_LABEL = re.compile(r"\breceipt\b.*\b(no|number|nr|#)\b|\breceipt\s*no\b", re.I)
FURTHER_PAGES = re.compile(r"further pages|more pages|continued", re.I)
# A stores sentence positively saying nothing from the supplier was received or booked.
STORES_NONE = re.compile(r"\bno (delivery|deliveries|receipt|receipts|goods)\b(?: (?:from|for|of|by|against) [^.?!:;]*?)? "
                         r"(has|have|was|were) "
                         r"(been )?(booked|logged|received|recorded)\b|\b(has|have|was|were) not (been )?"
                         r"(booked|logged|received|recorded) (through|in|into|by|at) (the )?(stores?|goods[- ]in)\b",
                         re.I)
QUESTION_START = re.compile(r"^\s*(is|are|was|were|did|do|does|has|have|can|could|would|will|why|where|when)\b", re.I)
RETRACT = re.compile(r"\b(found it|found the|booked in|now booked|since been (booked|logged|received)|has been "
                     r"(booked|logged|received) (now|today)|arrived|received (it|them|the goods)|ignore my|"
                     r"(was|were|has been|have been) (booked|logged|received)(?! through stores this))\b", re.I)
STORES_ROLE = {"stores", "store", "storekeeper", "receiving", "warehouse", "goods", "logistics", "inventory",
               "storeman", "storeperson"}
VOUCH = re.compile(r"\b(signed|sign|accepted|received)\b.*\b(myself|himself|herself|themselves|own)\b|"
                   r"\b(myself|own)\b.*\b(signed|accepted|received)\b", re.I)
NEGATION = re.compile(r"\b(not|never|no|haven't|hasn't|didn't|don't|won't|cannot|can't)\b|n't\b", re.I)
REJECTED = re.compile(r"\b(reject\w*|withdraw\w*|cancel\w*|void\w*|resubmit\w*|declin\w*|returned to claimant)\b", re.I)
REPAID_LABEL = re.compile(r"\b(repa\w*|refund\w*|recover\w*|reimbursed to company|returned|clawback|adjust\w*)\b", re.I)
PAID_LABEL = re.compile(r"\b(reimburs\w*|paid)\b", re.I)
UNIT_WORDS = re.compile(r"\b(unit|units|conversion|convert\w*|pack|packs|box|boxes|case|cases|carton|cartons|"
                        r"per (box|pack|case))\b", re.I)
SITE_TOKEN = re.compile(r"[A-Za-z]+[- ]?\d+")

INNOCENT_B5 = [DELEGATION, DECLARED, SAME_NAME,
               "direct delivery to the line: confirm with the user department and the carrier", MISSING]
INNOCENT_PRICE = ["a price increase agreed in a contract amendment or price list not among the documents held",
                  "the item master's standard cost is out of date (check its last revision)",
                  "a different unit of measure or pack size under the same item code", MISSING]
INNOCENT_RECEIPT = ["the second claim was rejected or repaid: check later adjustments naming either claim", REVERSED,
                    "a shared bill split between claims", "two genuine purchases with the same receipt number"]
INNOCENT_SPLIT = ["separate deliveries or call-offs under a framework contract", DELEGATION,
                  "the approver's limit was raised, or a higher approver signed the combined total"]
INNOCENT_COUNT = ["a later documented recount corrected the count", "goods received or transferred in but booked "
                  "after the count", "a unit-of-measure conversion", MISSING]


# --- small parsers ------------------------------------------------------------------------------


def _first_number(text: str | None) -> Decimal | None:
    match = re.search(r"-?\d+(?:\.\d+)?", (text or "").replace(",", ""))
    return Decimal(match.group(0)) if match else None


def _unit(text: str | None) -> str | None:
    """The unit after a quantity ('6 each' -> 'each', '2 boxes' -> 'box')."""
    match = re.search(r"-?\d+(?:\.\d+)?\s*([A-Za-z]+)", (text or "").replace(",", ""))
    if not match:
        return None
    u = match.group(1).casefold()
    u = {"ea": "each", "pcs": "each", "pc": "each", "piece": "each", "pieces": "each", "units": "unit",
         "boxes": "box", "kgs": "kg", "lots": "lot", "hours": "hour", "hrs": "hour"}.get(u, u)
    return u.rstrip("s") if len(u) > 3 and u.endswith("s") and u not in ("pcs",) else u


_KEY_CACHE: dict[tuple, str | None] = {}


def _key(details: dict, pattern, exclude=None) -> str | None:
    """The first column name matching the pattern (and not the exclusion); memoised per column set, since table
    rows repeat the same headers."""
    sig = (tuple(details), pattern.pattern, exclude.pattern if exclude is not None else None)
    if sig not in _KEY_CACHE:
        if len(_KEY_CACHE) > 50000:
            _KEY_CACHE.clear()
        _KEY_CACHE[sig] = next((k for k in details if pattern.search(k)
                                and not (exclude is not None and exclude.search(k))), None)
    return _KEY_CACHE[sig]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.findall(r"[^.!?]+[.!?]?", text or "") if s.strip()]


def _names_in(text: str, names: set[str], refs: set[str]) -> bool:
    low = normalise(text or "")
    return any(n and re.search(r"(^|\s)" + re.escape(n) + r"($|\s)", low) for n in names) or any(
        r and re.search(r"(^|[^0-9A-Za-z])" + re.escape(r) + r"($|[^0-9A-Za-z])", text or "") for r in refs)


def _route(m: Mismatch, route: str = "judgement", wipe: bool = True) -> Mismatch:
    """Mark the route; a judgement finding (B1 untied, B2, B3, B4) never carries benefit or knowledge."""
    m.severity_components["route"] = route
    if route == "judgement" and wipe:
        for values in m.person_components.values():
            values.update(benefit=False, knowledge=False)
        m.severity_components.update(benefit=False, knowledge=False)
        m.severity_hint = min(m.severity_hint, JUDGEMENT_CAP)
    return m


def _unresolved(m: Mismatch, missing: str, entry: str | None) -> Mismatch:
    m.severity_components["unresolved"] = f"{missing} not held"
    m.severity_components["request_entry_id"] = entry
    m.severity_hint = min(m.severity_hint, UNRESOLVED_SEVERITY)
    return m


class Line:
    __slots__ = ("item", "desc", "qty", "unit", "price", "fact")

    def __init__(self, fact):
        d = fact.details
        ik, dk = _key(d, ITEM_KEY), _key(d, DESC_KEY)
        qk, pk = _key(d, QTY_KEY), _key(d, PRICE_KEY, NOT_PRICE_KEY)
        self.item = ((d.get(ik) or "").strip() or None) if ik else None
        self.desc = ((d.get(dk) or "").strip() or None) if dk else None
        self.qty = _first_number(d.get(qk)) if qk else None
        self.unit = _unit(d.get(qk)) if qk else None
        self.price = to_amount(d.get(pk)) if pk else None
        self.fact = fact

    @property
    def goods(self) -> str | None:
        return self.item or (normalise(self.desc) if self.desc else None)


# --- the purchasing index (built once per Context) ------------------------------------------------


class Order:
    def __init__(self, ref):
        self.ref = ref
        self.docs: list[str] = []
        self.requested: list = []
        self.accepted: list = []
        self.receipt_docs: list[str] = []
        self.logged = False
        self.suppliers: set[str] = set()
        self.supplier_ids: set[str] = set()
        self.supplier_label: str | None = None
        self.day: date | None = None
        self.accepted_day: date | None = None
        self.lines: list[Line] = []
        self.total: Decimal | None = None
        self.total_fact = None
        self.approvers: set[str] = set()
        self.entries: list[str] = []
        self._req = self._acc = None

    def requesters(self, ctx) -> set[str]:
        if self._req is None:
            self._req = {p for f in self.requested if (p := ctx.resolve(f))}
        return self._req

    def acceptors(self, ctx) -> set[str]:
        if self._acc is None:
            self._acc = {p for f in self.accepted if (p := ctx.resolve(f))}
        return self._acc


class Invoice:
    def __init__(self, doc):
        self.doc = doc
        self.order: Order | None = None
        self.suppliers: set[str] = set()
        self.label: str | None = None
        self.day: date | None = None
        self.lines: list[Line] = []
        self.number: str | None = None
        self.approvers: set[str] = set()
        self.entries: list[str] = []
        self.identity: tuple = ()


class _Lazy(dict):
    def __init__(self, read):
        super().__init__()
        self._read = read

    def __missing__(self, key):
        value = self[key] = self._read(key)
        return value

    def get(self, key, default=None):
        return self[key]


class _Index:
    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.facts_of = _Lazy(ctx.doc_facts)  # established facts of a document, read when first asked
        self.entries_of = _Lazy(ctx.doc_entries)
        # the people's addresses once (Context.address_facts_of scans every address fact per call; same result)
        addresses = defaultdict(list)
        for f in ctx.by_kind.get("address", []):
            if f.person_id and f.value:
                addresses[f.person_id].append(f)
        if "purchasing_addresses" not in ctx._cache:
            ctx._cache["purchasing_addresses"] = addresses
            ctx.address_facts_of = lambda pid, _a=addresses: list(_a.get(pid, []))
        self.lines_of: dict[str, list[Line]] = {}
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
                facts = self.facts_of.get(doc, [])
                for p in self.supplier_parties(doc):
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
                    if g.kind == "approved_by" and not g.details and (p := ctx.resolve(g)):
                        order.approvers.add(p)
                order.lines += self.lines(doc)
                order.entries += [e for e in self.entries_of.get(doc, []) if e not in order.entries]
        # stores logs naming an order (on the receipt form or held separately)
        logged_refs = set()
        for f in ctx.by_kind.get("logged_by", []):
            logged_refs.add(f.counterparty or "")
            logged_refs |= {g.value for g in self.facts_of.get(f.document_id, []) if g.kind == "field" and g.value}
        for f in ctx.by_kind.get("received_by", []):
            order = self.orders.get(f.counterparty or "")
            if order is None:
                continue
            order.accepted.append(f)
            if f.document_id not in order.receipt_docs:
                order.receipt_docs.append(f.document_id)
                order.entries += [e for e in self.entries_of.get(f.document_id, []) if e not in order.entries]
            day = next((d for g in self.facts_of.get(f.document_id, []) if g.kind == "date" and (d := fact_date(g))),
                       None)
            order.accepted_day = order.accepted_day or day
        for order in self.orders.values():
            order.logged = order.ref in logged_refs
        # invoices: other documents with priced lines that quote an order's reference
        self.invoices: list[Invoice] = []
        order_docs = {d for o in self.orders.values() for d in o.docs + o.receipt_docs}
        claims = {f.document_id for f in ctx.by_kind.get("claimed_by", [])}
        quoting = {f.document_id for f in ctx.by_kind.get("field", []) if not f.details and f.value in self.orders}
        for doc in sorted(quoting):
            if doc in order_docs or doc in claims:
                continue
            facts = self.facts_of[doc]
            refs = [g.value for g in facts if g.kind == "field" and not g.details and g.value in self.orders]
            if not refs:
                continue
            lines = [ln for ln in self.lines(doc) if ln.price is not None]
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
            inv.entries = self.entries_of.get(doc, [])
            inv.approvers = {p for f in facts if f.kind == "approved_by" and not f.details and (p := ctx.resolve(f))}
            inv.approvers |= inv.order.approvers
            inv.identity = (inv.order.ref, frozenset((ln.item, ln.price, ln.qty) for ln in lines))
            self.invoices.append(inv)
        # statements, once: by entry, by reference token, by speaker
        self.statements = []
        self.st_by_entry = defaultdict(list)
        self.st_by_token = defaultdict(list)
        self.st_by_pid = defaultdict(list)
        for f in ctx.by_kind.get("statement", []):
            pid = ctx.resolve(f)
            text = (f.quote or "").strip() or (f.value or "")
            st = {"fact": f, "pid": pid, "text": text, "all": f"{f.quote or ''} {f.value or ''}", "day": fact_date(f),
                  "entries": set(f.entry_ids)}
            self.statements.append(st)
            for e in f.entry_ids:
                self.st_by_entry[e].append(st)
            for tok in set(re.findall(r"[A-Za-z]+-[0-9A-Za-z-]*\d", st["all"])):
                self.st_by_token[tok].append(st)
            if pid:
                self.st_by_pid[pid].append(st)
        self._movements = None
        self._payments = None

    def supplier_parties(self, doc: str) -> list:
        facts = self.facts_of.get(doc, [])
        labelled = [f for f in facts if f.kind == "party" and f.subject_name and "signatory_for" not in f.details
                    and SUPPLIER_LABEL.search(f.label or "")]
        return labelled or [f for f in facts if f.kind == "issuer" and f.subject_name]

    def lines(self, doc: str) -> list[Line]:
        if doc not in self.lines_of:
            rows: dict[str, object] = {}
            for f in self.facts_of.get(doc, []):
                if f.details and f.kind == "line":
                    rows.setdefault(row_key(f), f)
            if not rows:
                for f in self.facts_of.get(doc, []):
                    if f.details:
                        rows.setdefault(row_key(f), f)
            self.lines_of[doc] = [ln for ln in (Line(f) for f in rows.values()) if ln.goods]
        return self.lines_of[doc]

    def statements_about(self, entries, refs) -> list[dict]:
        found = {id(s): s for e in entries for s in self.st_by_entry.get(e, [])}
        found.update({id(s): s for r in refs for s in self.st_by_token.get(r, [])})
        return list(found.values())

    # --- stock movement listings ----------------------------------------------------------
    def movements(self):
        """(rows, rows by doc, rows by item, items covered per listing, listings with further pages not held)."""
        if self._movements is None:
            rows, by_doc, by_item, covered = [], defaultdict(list), defaultdict(list), defaultdict(set)
            keys: dict[tuple, tuple] = {}
            for f in self.ctx.by_kind.get("line", []):
                d, doc = f.details, f.document_id
                if not d:
                    continue
                sig = tuple(d)
                if sig not in keys:
                    keys[sig] = (_key(d, MOVE_KEY), _key(d, ITEM_KEY), _key(d, SITE_KEY), _key(d, MOVE_DOC_KEY),
                                 _key(d, DATE_KEY), _key(d, QTY_KEY))
                mk, ik, sk, rk, dk, qk = keys[sig]
                if not mk or not ik or not d.get(ik):
                    continue
                r = {"doc": doc, "day": to_date(d.get(dk), doc) if dk else fact_date(f), "kind": d.get(mk) or "",
                     "site": (d.get(sk) or "").strip() if sk else "", "item": d[ik].strip(),
                     "qty": _first_number(d.get(qk)) if qk else None,
                     "ref": (d.get(rk) or "").strip() if rk else "", "fact": f}
                rows.append(r)
                by_doc[doc].append(r)
                by_item[r["item"]].append(r)
                covered[doc].add(r["item"])
            partial = set()
            for doc in list(covered):
                for f in self.facts_of.get(doc, []):
                    if f.kind == "field" and not f.details and f.value:
                        if re.search(r"filter|items?", f.label or "", re.I):
                            covered[doc] |= {t for t in re.split(r"[=,;\s]+", f.value) if t}
                        if FURTHER_PAGES.search(f.label or "") and re.match(r"\s*(yes|y|true|more)\b", f.value, re.I):
                            partial.add(doc)
            spans = {doc: (min(ds), max(ds)) for doc, rs in by_doc.items() if (ds := [r["day"] for r in rs if r["day"]])}
            self._movements = (rows, by_doc, by_item, covered, partial, spans)
        return self._movements

    # --- payments by payee key and normalised name ---------------------------------------
    def payments_to(self, names: set[str], ids: set[str]) -> list:
        if self._payments is None:
            by_key, by_name = defaultdict(list), defaultdict(list)
            for p in self.ctx.payments():
                if p.source == "account_record":
                    continue
                if p.payee_key:
                    by_key[p.payee_key].append(p)
                if p.payee_name:
                    by_name[normalise(p.payee_name)].append(p)
            self._payments = (by_key, by_name)
        by_key, by_name = self._payments
        found = {id(p): p for k in sorted(ids) for p in by_key.get(k, [])}
        found.update({id(p): p for n in sorted(names) for p in by_name.get(n, [])})
        return list(found.values())


def _index(ctx: Context) -> _Index:
    if "purchasing_index" not in ctx._cache:
        ctx._cache["purchasing_index"] = _Index(ctx)
    return ctx._cache["purchasing_index"]


# --- ties between a person and a supplier (reusing parties.py and accounts.py) ---------------------


def _ties(ctx: Context, pid: str, names: set[str], ids: set[str]) -> list[tuple[list, str]]:
    """(facts, text) for every held document tying the person to the supplier."""
    from auditclue.crosschecks.accounts import _arranger_benefit
    from auditclue.crosschecks.parties import _owner_facts, _role_text

    ix = _index(ctx)
    who = ctx.person_name(pid) or pid
    found = []
    owners = [f for f in _owner_facts(ctx) if normalise(f.counterparty or "") in names]
    for f in owners:
        if ctx.resolve(f) == pid:
            found.append(([f], f"the registry names {who} as {_role_text(f)} of {f.counterparty}"))
    contacts = [f for f in ctx.by_kind.get("household_contact", []) if f.subject_name
                and (f.counterparty == pid or pid in ctx.doc_subjects(f.document_id))] if owners else []
    for f in owners:
        for c in contacts:
            if f.subject_name and normalise(c.subject_name) == normalise(f.subject_name) and ctx.resolve(f) != pid:
                found.append(([f, c], f"the registry names {f.subject_name} as {_role_text(f)} of {f.counterparty}, "
                                      f"listed as {c.value or 'household contact'} in {who}'s personnel file"))
    homes = {normalise(a.value): a for a in ctx.address_facts_of(pid) if not a.details}
    for doc in sorted({f.document_id for f in owners}):
        for a in ix.facts_of.get(doc, []):
            if a.kind == "address" and a.value and normalise(a.value) in homes:
                found.append(([a, homes[normalise(a.value)]], f"the supplier is registered at {a.value}, "
                                                              f"{who}'s home address"))
    seen = set()
    holders = None
    for p in ix.payments_to(names, ids):
        if p.account in seen:
            continue
        seen.add(p.account)
        if holders is None:
            holders = defaultdict(list)
            for h in ctx.holders():
                holders[h.account].append(h)
        for h in holders.get(p.account, []) or [None]:
            texts, cited, _ = _arranger_benefit(ctx, pid, p.account, h.name if h else None,
                                                h.address_fact if h else None, h.pid if h else None)
            text = f"{p.payee_name or 'the supplier'} is paid into {p.account}: " + "; ".join(texts)
            if texts and text not in {t for _, t in found}:
                found.append(([p.account_fact] + cited, text))
    return found


def _disclosure(ctx: Context, pid: str, label: str, ids: set[str]) -> tuple[str, str]:
    """('timely' | 'late' | 'none', text): the person's disclosure about the supplier, judged against the supplier's
    FIRST PAYMENT (filed before it: timely), as the gate and parties.py judge it."""
    from auditclue.crosschecks.parties import _disclosures, _first_payment, _timing

    found = _disclosures(ctx, pid, label, ids)
    if not found:
        return "none", ""
    first, _ = _first_payment(ctx, label, ids)
    timing = _timing(found, first, None)
    return ("timely" if timing in ("timely", "before_payment") else timing), ", ".join(t for t, _, _ in found)


def _stores_role(ctx: Context, pid: str | None) -> bool:
    person = ctx.person(pid)
    if person is None:
        return False
    return bool(set(re.findall(r"[a-z]+", f"{person.title} {person.department}".casefold())) & STORES_ROLE)


# --- B5: requester accepted, stores record, own statement ---------------------------------------------

B5 = "self_accepted_tied_supplier"


def _stores_records(ctx: Context, pid: str, order: Order) -> tuple[list[tuple[date, object, str]], list[str]]:
    """([(date, fact, how)] records that stores received nothing for this order, [why none could count])."""
    ix = _index(ctx)
    why = []
    day = order.accepted_day
    if day is None:
        return [], ["the acceptance date is not shown"]
    refs = {order.ref}
    found = []
    candidates = ix.statements_about(order.entries, refs)
    for st in candidates:
        speaker, f = st["pid"], st["fact"]
        if not speaker or speaker == pid or st["day"] is None or not _stores_role(ctx, speaker):
            continue
        hits = [s for s in _sentences(st["text"]) if STORES_NONE.search(s) and not s.endswith("?")
                and not QUESTION_START.search(s) and _names_in(s, order.suppliers, refs)]
        if not hits:
            continue
        if st["day"] < day:
            why.append(f"the stores message of {st['day']} predates the acceptance on {day}")
            continue
        retracted = [o for o in candidates if o is not st and o["pid"] == speaker and o["day"] and o["day"] >= st["day"]
                     and o["fact"].locator != f.locator and RETRACT.search(o["text"])
                     and not STORES_NONE.search(o["text"])]
        if retracted:
            why.append(f"stores later wrote on {retracted[0]['day']}: {quoted(retracted[0]['fact'])}")
            continue
        found.append((st["day"], f, "stores"))
    rows, by_doc, by_item, covered, partial, spans = ix.movements()
    items = {ln.item for ln in order.lines if ln.item}
    goods = {i for i in items if i in by_item or any(i in c for c in covered.values())}
    for doc, items_covered in covered.items():
        if not goods or not goods <= items_covered or doc not in spans:
            continue
        lo, hi = spans[doc]
        if not lo <= day <= hi:
            continue
        if doc in partial:
            why.append(f"movement listing {doc} has further pages not held")
            continue
        near = [r for r in by_doc[doc] if (r["ref"] == order.ref and RECEIPT_MOVE.search(r["kind"])) or (
            r["item"] in goods and RECEIPT_MOVE.search(r["kind"]) and r["day"]
            and day - timedelta(days=RECEIPT_NEAR_DAYS[0]) <= r["day"] <= day + timedelta(days=RECEIPT_NEAR_DAYS[1]))]
        if near:
            why.append(f"movement listing {doc} shows a receipt of the goods on {near[0]['day']}")
            continue
        header = next((f for f in ix.facts_of.get(doc, []) if not f.details), None) or by_doc[doc][0]["fact"]
        found.append((day, header, "listing"))
    return found, why


def _vouching(ix: _Index, pid: str, entries, refs, names) -> list[dict]:
    out = []
    for st in ix.st_by_pid.get(pid, []):
        tied = st["entries"] & set(entries) or _names_in(st["all"], names, refs)
        if tied and any(VOUCH.search(s) and not NEGATION.search(s) for s in _sentences(st["text"])):
            out.append(st)
    return out


@crosscheck(B5, needs=(("requested_by",), ("received_by",), ("statement",)),
            summary="Requester accepted the goods, no stores log, they vouched for the delivery against a stores "
                    "record of no receipt; any tie to the supplier is named for the gate.")
def self_accepted_tied_supplier(ctx: Context) -> list[Mismatch]:
    """The requester accepted the delivery with no stores log naming the order and vouched for it in writing; the
    stores record (stores role or complete movement listing, naming the supplier or order, on or after acceptance, not
    retracted) is cited; a tie to the supplier is reported as a fact reference. Conduct only; benefit is the gate's."""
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
        names = set().union(*(o.suppliers for o in orders))
        entries = {e for o in orders for e in o.entries}
        said = _vouching(ix, pid, entries, refs, names)
        said = list({st["text"]: st for st in said}.values())
        if not said:
            continue  # requester = acceptor alone is requester_accepted_no_stores; this check needs the vouching
        ids = set().union(*(o.supplier_ids for o in orders))
        label = next((o.supplier_label for o in orders if o.supplier_label), None) or sorted(refs)[0]
        records, reasons, backed = [], [], []
        for o in sorted(orders, key=lambda o: (o.accepted_day or date.max, o.ref)):
            rec, why = _stores_records(ctx, pid, o)
            reasons += why
            if rec:
                records += rec
                backed.append(o)
        records = list({(how, f.quote or f.value or f.fact_id): (d, f, how)
                        for d, f, how in sorted(records, key=lambda r: (r[0], r[1].fact_id), reverse=True)}.values())  # earliest date
        first_record = min((d for d, _, _ in records), default=None)
        knowing = [st for st in said if first_record and st["day"] and st["day"] >= first_record]
        knowledge = bool(records) and bool(knowing)
        delegated = ctx.people is not None and any(ctx.people.delegations_to(pid, o.accepted_day) for o in orders
                                                   if o.accepted_day)
        ties = _ties(ctx, pid, names, ids)
        timing, filed = _disclosure(ctx, pid, label, ids) if ties else ("none", "")
        who = ctx.describe(pid)
        text = (f"{who} requested and accepted {len(orders)} order(s) from {label} ({', '.join(sorted(refs))}) with no "
                f"stores log naming them, and wrote: " + "; ".join(f"on {st['day']} {quoted(st['fact'])}"
                                                                   for st in said[:2]))
        if records:
            text += "; stores record of no receipt: " + "; ".join(
                f"{f.subject_name} on {d}: {quoted(f)}" if how == "stores" else
                f"the held movement listing {f.document_id} covering the goods shows no receipt" for d, f, how in records[:2])
            unbacked = sorted(refs - {o.ref for o in backed})
            if unbacked:
                text += f" (not for {', '.join(unbacked)}: accepted after it or not covered)"
        else:
            text += "; no stores record that counts is held" + (f" ({'; '.join(dict.fromkeys(reasons))})"
                                                                 if reasons else "")
        if ties:
            text += "; tie to the supplier (for the gate to judge): " + "; ".join(t for _, t in ties)
            text += {"timely": f"; disclosed before the first payment ({filed})",
                     "late": f"; disclosed after payments began ({filed})"}.get(timing, "; no disclosure found")
        severity = Severity(conduct=0.4 if records else UNRESOLVED_SEVERITY, knowledge=knowledge, explained=delegated)
        if delegated:
            text += "; a delegation to this person was valid on the acceptance date"
        own = [f for o in orders for f in o.requested + o.accepted if ctx.resolve(f) == pid]
        facts = own + [st["fact"] for st in said]
        context = [(ctx.resolve(f), "stores_statement") for _, f, how in records if how == "stores" and ctx.resolve(f)]
        scheme = [e for o in (backed or orders) for e in o.entries]
        m = ctx.mismatch(B5, facts, text + ".", severity, INNOCENT_B5, persons=[
            (pid, "requested_by"), (pid, "received_by"), (pid, "vouched_for_delivery")], context=context,
            auto_persons=False, context_facts=[f for _, f, _ in records], counterparties=[label, *sorted(refs)],
            scheme_entries=scheme, person_components={pid: {"benefit": False, "knowledge": knowledge}})
        m.severity_components["tie"] = [t for _, t in ties]
        m.severity_components["tie_fact_ids"] = list(dict.fromkeys(f.fact_id for fs, _ in ties for f in fs if f))
        m.severity_components["disclosure"] = timing
        if not records:
            _unresolved(m, "stores log or complete movement listing for the order", scheme[0] if scheme else None)
        _route(m, "gate_tie" if ties and records else "judgement", wipe=False)
        m.severity_hint = min(m.severity_hint, JUDGEMENT_CAP)
        found.append(m)
    return found


# --- B1: invoice price above standard ---------------------------------------------------------------

B1 = "invoice_price_above_standard"


def _standard_costs(ctx: Context) -> dict[str, tuple[Decimal, str | None]]:
    """Item -> (standard cost, unit) from an item-master table in the case database (any table with an item column
    and a standard-cost column; a unit column when present); empty without a ledger or such a table."""
    def build():
        if ctx.ledger is None:
            return {}
        cols = ctx.ledger._query("SELECT table, name FROM system.columns WHERE database = currentDatabase() "
                                 "ORDER BY table, position")
        tables = defaultdict(list)
        for r in cols:
            tables[r["table"]].append(r["name"])
        for table, names in sorted(tables.items()):
            item = next((n for n in names if re.fullmatch(r"item(_?(no|id|code|number))?", n, re.I)), None)
            cost = next((n for n in names if re.search(r"standard", n, re.I) and re.search(r"cost|price", n, re.I)),
                        None)
            unit = next((n for n in names if re.fullmatch(r"unit|uom|unit_of_measure|unit_of_issue", n, re.I)), None)
            if item and cost:
                u = f"toString(`{unit}`)" if unit else "''"
                rows = ctx.ledger._file_order(f"SELECT toString(`{item}`) AS i, toString(`{cost}`) AS c, {u} AS u "
                                              f"FROM `{table}`")
                return {r["i"].strip(): (v, _unit("1 " + r["u"]) if r["u"] else None) for r in rows
                        if (v := to_amount((r["c"] or "").replace(",", "")))}
        return {}
    return ctx._cached("purchasing_standard", build)


def _price_lists(ctx: Context, ix: _Index) -> dict[tuple[str, str], list[tuple[Decimal, object]]]:
    """(supplier name, item) -> (price, fact) from held purchase-side price documents of that supplier: documents
    outside orders, invoices, receipts, claims, counts and movement listings that name the supplier and carry rows
    with the item and a price."""
    def build():
        skip = {d for o in ix.orders.values() for d in o.docs + o.receipt_docs} | {i.doc for i in ix.invoices}
        skip |= {f.document_id for k in ("claimed_by", "counted_by") for f in ctx.by_kind.get(k, [])}
        suppliers = set().union(*(o.suppliers for o in ix.orders.values())) if ix.orders else set()
        ids = {i: s for o in ix.orders.values() for i in sorted(o.supplier_ids) for s in sorted(o.suppliers)}
        out = defaultdict(list)
        docs = {f.document_id for f in ctx.by_kind.get("line", []) if f.details} - skip
        for doc in sorted(docs):
            facts = ix.facts_of.get(doc, [])
            named = {normalise(f.subject_name) for f in facts if f.kind in ("party", "issuer") and f.subject_name} & suppliers
            named |= {ids[f.value] for f in facts if f.kind == "field" and f.value in ids}
            named |= {ids[f.counterparty] for f in facts if f.counterparty in ids}
            if not named:
                continue
            for ln in ix.lines(doc):
                if ln.item and ln.price is not None and not _key(ln.fact.details, MOVE_KEY) \
                        and not _key(ln.fact.details, COUNTED_KEY):
                    for s in named:
                        out[(s, ln.item)].append((ln.price, ln.fact))
        return out
    return ctx._cached("purchasing_price_lists", build)


@crosscheck(B1, needs=(("line",), ("requested_by",)),
            summary="Invoice unit prices above standard cost or the supplier's earlier price, with peer evidence; "
                    "money only for invoices of a supplier tied to the person.")
def invoice_price_above_standard(ctx: Context) -> list[Mismatch]:
    """Supplier invoice unit prices above the item's standard cost (or the supplier's earlier price) beyond the floor.
    A contradiction needs peers (same item and unit, another requester) at the reference; benefit only for invoices of
    a supplier tied to the person; no peer or a unit mismatch is unresolved."""
    ix = _index(ctx)
    if not ix.invoices:
        return []
    standard = _standard_costs(ctx)
    if not standard:
        ctx.note(B1, "no item master with standard costs: compared with the same supplier's earlier invoice prices only")
    lists = _price_lists(ctx, ix)
    invoices, seen = [], set()
    for inv in sorted(ix.invoices, key=lambda i: (i.day or date.max, i.doc)):
        if inv.identity in seen:
            continue  # the same invoice held again (copy, voucher, match sheet): once
        seen.add(inv.identity)
        invoices.append(inv)
    by_item = defaultdict(list)
    for inv in invoices:
        for ln in inv.lines:
            if ln.item:
                by_item[ln.item].append((inv, ln))
    generic = _generic_goods(ix)
    flagged = []  # (invoice, line, reference, how, excess, status) status: evidence | no_peer | unit
    for inv in invoices:
        requesters = inv.order.requesters(ctx)
        for ln in inv.lines:
            if not ln.item or ln.price is None or ln.price <= 0 or (ln.item in generic and ln.item not in standard):
                continue  # freight and handling lines are lump sums, not unit prices
            std = standard.get(ln.item)
            ref, how, status = (std[0], "standard cost", "evidence") if std else (None, "", "evidence")
            if std and std[1] and ln.unit and std[1] != ln.unit:
                status = "unit"
            if ref is None:
                earlier = [(o.day, o_ln.price) for o, o_ln in by_item[ln.item] if o is not inv
                           and o.suppliers & inv.suppliers and o.day and inv.day and o.day < inv.day
                           and (o_ln.unit == ln.unit or not o_ln.unit or not ln.unit)]
                if not earlier:
                    continue
                ref, how = min(earlier)[1], "the supplier's earlier price"  # its earliest held price
            if ref <= 0 or ln.price < ref * (1 + PRICE_FLOOR_SHARE):
                continue
            excess = (ln.price - ref) * (ln.qty if ln.qty and ln.qty > 0 else Decimal(1))
            if excess < PRICE_FLOOR_AMOUNT:
                continue
            others = [(o, o_ln) for o, o_ln in by_item[ln.item] if o is not inv
                      and not o.order.requesters(ctx) & requesters and (o_ln.unit == ln.unit or not o_ln.unit
                                                                        or not ln.unit)]
            prices = [o_ln.price for _, o_ln in others if o_ln.price]
            if prices and Decimal(str(statistics.median(prices))) * (1 + PRICE_FLOOR_SHARE) >= ln.price:
                continue  # others pay this price too: a market or supplier-wide increase
            if any(p >= ln.price * (1 - PRICE_LIST_TOLERANCE) for s in inv.suppliers
                   for p, _ in lists.get((s, ln.item), [])):
                continue  # a held price document of this supplier covers the invoiced price
            if status == "evidence" and how == "standard cost" and not any(
                    p <= ref * (1 + PRICE_FLOOR_SHARE) for p in prices):
                status = "no_peer"  # the standard alone, with nobody paying it, does not contradict the invoice
            flagged.append((inv, ln, ref, how, excess, status))
    # per person (requester, or approver on the order or invoice), per supplier
    by_person: dict[tuple[str, str], list] = defaultdict(list)
    for row in flagged:
        inv = row[0]
        for pid in inv.order.requesters(ctx):
            by_person[(pid, "requested_by")].append(row)
        for pid in inv.approvers:
            by_person[(pid, "approved_by")].append(row)
    found, reported = [], set()

    def describe(rows):
        return "; ".join(f"{r[0].number or r[0].doc} {r[1].item} {money(r[1].price)} against {r[3]} {money(r[2])} "
                         f"(+{float(r[1].price / r[2] - 1):.1%}, {money(r[4])} on the line"
                         + {"no_peer": ", no held invoice of another requester pays the standard",
                            "unit": f", invoiced per {r[1].unit}"}.get(r[5], "") + ")" for r in rows[:6])

    for (pid, role), rows in sorted(by_person.items()):
        by_supplier = defaultdict(list)
        for r in rows:
            by_supplier[sorted(r[0].suppliers)[0] if r[0].suppliers else r[0].order.ref].append(r)
        untied = []
        for supplier, srows in sorted(by_supplier.items()):
            names = set().union(*(r[0].suppliers for r in srows))
            ids = set().union(*(r[0].order.supplier_ids for r in srows))
            ties = _ties(ctx, pid, names, ids)
            label = next((r[0].label for r in srows if r[0].label), supplier)
            timing, filed = _disclosure(ctx, pid, label, ids) if ties else ("none", "")
            if not ties or timing == "timely":
                untied += srows
                continue
            evidence = [r for r in srows if r[5] == "evidence"]
            reported |= {id(r[1]) for r in srows}
            text = (f"Invoices of {label} for orders {'requested' if role == 'requested_by' else 'approved'} by "
                    f"{ctx.describe(pid)} charge more than the reference: {describe(srows)}; tie to {label}: "
                    + "; ".join(t for _, t in ties)
                    + ("; disclosed after payments began (" + filed + ")" if timing == "late" else "; no disclosure found"))
            facts = [r[1].fact for r in srows] + [f for r in srows for f in r[0].order.requested if ctx.resolve(f) == pid]
            facts += [f for fs, _ in ties for f in fs if f is not None]
            scheme = [e for r in (evidence or srows) for e in r[0].entries]
            if evidence:
                ratios = [float(r[1].price / r[2] - 1) for r in evidence]
                severity = Severity(contradiction=min(1.0, 0.5 + statistics.mean(ratios)))
                m = ctx.mismatch(B1, facts, text + ".", severity, INNOCENT_PRICE, persons=[(pid, role)],
                                 auto_persons=False, doc_context=False, counterparties=[label], scheme_entries=scheme,
                                 person_components={pid: {"benefit": True}})
                found.append(_route(m, "money"))
            else:
                m = ctx.mismatch(B1, facts, "Unresolved: " + text + "; no held invoice of another requester shows the "
                                 "reference price for these items (or the unit differs), so the excess is not "
                                 "established.", Severity(conduct=UNRESOLVED_SEVERITY), INNOCENT_PRICE,
                                 persons=[(pid, role)], auto_persons=False, doc_context=False, counterparties=[label],
                                 scheme_entries=scheme, person_components={pid: {"benefit": False}})
                found.append(_route(_unresolved(m, "invoices of the item by other requesters", scheme[0]), "judgement"))
        numbers = list(dict.fromkeys(r[0].identity for r in untied))
        if len(numbers) < REPEAT_MIN:
            continue
        reported |= {id(r[1]) for r in untied}
        evidence = [r for r in untied if r[5] == "evidence"]
        ratios = [float(r[1].price / r[2] - 1) for r in (evidence or untied)]
        total = sum((r[4] for r in untied), Decimal(0))
        text = (f"{len(numbers)} supplier invoices for orders {'requested' if role == 'requested_by' else 'approved'} "
                f"by {ctx.describe(pid)} charge more than the reference: {describe(untied)}; together {money(total)} "
                f"above reference (floor {PRICE_FLOOR_SHARE:.0%} and {money(PRICE_FLOOR_AMOUNT)} per line); no held "
                f"document ties them to these suppliers (no personal gain shown)")
        facts = [r[1].fact for r in untied] + [f for r in untied for f in r[0].order.requested if ctx.resolve(f) == pid]
        scheme = [e for r in untied for e in r[0].entries]
        if len({r[0].identity for r in evidence}) >= REPEAT_MIN:
            m = ctx.mismatch(B1, facts, text + ".", Severity(contradiction=min(1.0, 0.5 + statistics.mean(ratios))),
                             INNOCENT_PRICE, persons=[(pid, role)], auto_persons=False, doc_context=False,
                             counterparties=sorted({r[0].label for r in untied if r[0].label}), scheme_entries=scheme)
        else:
            m = ctx.mismatch(B1, facts, "Unresolved: " + text + "; for some lines no held invoice of another "
                             "requester shows the reference price, or the unit differs.",
                             Severity(conduct=UNRESOLVED_SEVERITY), INNOCENT_PRICE, persons=[(pid, role)],
                             auto_persons=False, doc_context=False,
                             counterparties=sorted({r[0].label for r in untied if r[0].label}), scheme_entries=scheme)
            _unresolved(m, "invoices of the item by other requesters", scheme[0])
        found.append(_route(m, "judgement"))
    for inv, ln, ref, how, excess, status in flagged:  # the rest: context, no candidate
        if id(ln) in reported:
            continue
        holders = sorted(inv.order.requesters(ctx) | inv.approvers)
        text = (f"Context: {inv.number or inv.doc} ({inv.label or 'supplier'}) charges {money(ln.price)} for "
                f"{ln.item} against {how} {money(ref)} (+{float(ln.price / ref - 1):.1%}, {money(excess)} on the line); "
                f"no candidate.")
        m = ctx.mismatch(B1, [ln.fact], text, Severity(conduct=SINGLE_PRICE_SEVERITY), INNOCENT_PRICE,
                         context=[(p, "order_person") for p in holders], auto_persons=False, doc_context=False,
                         counterparties=[inv.label or ""], scheme_entries=inv.entries)
        found.append(_route(m, "judgement"))
    return found


# --- B2: one receipt claimed twice ------------------------------------------------------------------

B2 = "receipt_claimed_twice"


def _receipt_index(ctx: Context, ix: _Index) -> dict:
    """Merchant -> [(receipt doc, entries)], and receipt doc -> (number, merchant, date, total)."""
    def build():
        from auditclue.crosschecks.amounts import _receipt_total

        claims = {f.document_id for f in ctx.by_kind.get("claimed_by", [])}
        claim_entries = {e for d in claims for e in ix.entries_of[d]}
        by_merchant, identity = defaultdict(list), {}
        for f in ctx.by_kind.get("issuer", []):
            doc = f.document_id
            if doc in claims or doc in identity or not f.subject_name or not claim_entries.intersection(f.entry_ids):
                continue  # only receipts held for a claim's entry can pair with its lines
            facts = ix.facts_of.get(doc, [])
            if not any(g.kind == "amount" for g in facts):
                continue
            merchant = normalise(f.subject_name)
            day = next((d for g in facts if g.kind == "date" and not g.details and (d := fact_date(g))), None)
            total, _ = _receipt_total(ctx, doc)
            number = next((g.value.strip() for g in facts if g.kind == "field" and not g.details and g.value
                           and RECEIPT_NO_LABEL.search(g.label or "")), None)
            identity[doc] = (number, merchant, day, total)
            by_merchant[merchant].append((doc, set(ix.entries_of.get(doc, []))))
        return by_merchant, identity
    return ctx._cached("purchasing_receipts", build)


def _claim_lines(ctx: Context, ix: _Index, doc: str) -> list:
    """(claimed amount fact) per claim line: the row's only amount, or its amount labelled as claimed."""
    rows = defaultdict(list)
    for f in ix.facts_of.get(doc, []):
        if f.kind == "amount" and f.details and to_amount(f.value) is not None:
            rows[row_key(f)].append(f)
    out = []
    for facts in rows.values():
        chosen = facts if len(facts) == 1 else [f for f in facts if has_word(f.label, ("claim",))]
        if len(chosen) == 1:
            out.append(chosen[0])
    return out


@crosscheck(B2, needs=(("claimed_by",), ("issuer",), ("amount",)),
            summary="Two paid claims cite one held receipt (same number, merchant, date and total).")
def receipt_claimed_twice(ctx: Context) -> list[Mismatch]:
    """Two paid claims with different references are paired with held receipts carrying the same receipt number,
    merchant, date and total; neither claim rejected, withdrawn or repaid; the claimed amounts do not merely add up
    to the receipt. Judgement only: benefit and knowledge are never set here."""
    ix = _index(ctx)
    by_merchant, identity = _receipt_index(ctx, ix)
    field_docs = defaultdict(set)  # a claim reference -> documents naming it in a field (adjustments, repayments)
    for f in ctx.by_kind.get("field", []):
        if f.value:
            field_docs[f.value.strip()].add(f.document_id)
    claims = {}
    for f in ctx.by_kind.get("claimed_by", []):
        claims.setdefault(f.document_id, f)
    uses: dict[tuple, list] = defaultdict(list)
    found = []
    for doc, claimant in claims.items():
        ref = claimant.counterparty or doc
        facts = ix.facts_of.get(doc, [])
        entries = set(ix.entries_of.get(doc, []))
        rejected = any(REJECTED.search(f"{g.label or ''} {g.value or ''}") for g in facts if g.kind == "field"
                       and not g.details)
        paid = any(g.kind == "date" and PAID_LABEL.search(g.label or "") for g in facts) or any(
            g.kind == "payee_account" for g in facts)
        lines = _claim_lines(ctx, ix, doc)
        groups, taken = defaultdict(list), set()
        for line in lines:
            merchant = normalise(line.counterparty or line.details.get("Merchant", "") or "")
            day = fact_date(line)
            candidates = [d for d, ents in by_merchant.get(merchant, []) if ents & entries and d not in taken]
            if len(candidates) > 1 and day:
                candidates = [d for d in candidates if identity[d][2] == day]
            exact = [d for d in candidates if identity[d][3] == to_amount(line.value)]
            receipt = exact[0] if len(exact) == 1 else (candidates[0] if len(candidates) == 1 else None)
            groups[(merchant, day, to_amount(line.value))].append((line, receipt))
            if receipt is None:
                continue
            taken.add(receipt)  # one receipt pairs with one line of a claim
            number, r_merchant, r_day, total = identity[receipt]
            if not number or r_day is None or total is None:
                uses[("doc", receipt)].append((ref, doc, line, receipt, claimant, paid, rejected))
            else:
                uses[("number", number, r_merchant, r_day, total)].append((ref, doc, line, receipt, claimant, paid,
                                                                             rejected))
        for (merchant, day, amount), same in groups.items():  # identical lines of one claim, one receipt held
            if len(same) < 2 or not merchant or day is None or len({r for _, r in same if r}) != 1 \
                    or sum(1 for _, r in same if r) != 1:
                continue
            pid = ctx.resolve(claimant)
            text = (f"Unresolved: claim {ref} has {len(same)} lines for {same[0][0].counterparty} on {day} of "
                    f"{money(amount)} each, but only one receipt for them is held; request the claim's receipts.")
            m = ctx.mismatch(B2, [x for x, _ in same] + [claimant], text, Severity(conduct=UNRESOLVED_SEVERITY),
                             INNOCENT_RECEIPT + [MISSING], persons=[(pid, "claimed_by")] if pid else [],
                             auto_persons=False, doc_context=False, counterparties=[ref],
                             scheme_entries=ix.entries_of.get(doc, []))
            found.append(_route(_unresolved(m, "second receipt", next(iter(ix.entries_of.get(doc, [])), None))))
    for key, rows in uses.items():
        by_claim = {}
        for r in rows:
            by_claim.setdefault(r[0], r)  # the same claim held twice (copy, corrected version) counts once
        rows = list(by_claim.values())
        if len(rows) < 2:
            continue
        number = key[1] if key[0] == "number" else None
        receipt = rows[0][3]
        total = identity[receipt][3]
        claimed = sum((to_amount(r[2].value) or Decimal(0) for r in rows), Decimal(0))
        if total is not None and claimed <= total * (1 + SHARED_BILL_TOLERANCE):
            continue  # parts of one bill: the claims add up to the receipt
        if any(r[6] for r in rows):
            continue  # one of the claims was rejected or withdrawn
        repaid = [g for r in rows for d in field_docs.get(r[0], set()) - {r[1]} for g in ix.facts_of.get(d, [])
                  if g.kind == "amount" and REPAID_LABEL.search(g.label or "")
                  and (to_amount(g.value) or 0) >= min(to_amount(x[2].value) or 0 for x in rows)]
        if repaid:
            continue  # a repayment naming one of the claims
        merchant = next((f.subject_name for f in ix.facts_of.get(receipt, []) if f.kind == "issuer"), "the merchant")
        listed = ", ".join(f"{r[0]} line {r[2].details.get('Line') or '?'} ({money(to_amount(r[2].value) or Decimal(0))})"
                           for r in rows)
        pids = list(dict.fromkeys(p for r in rows if (p := ctx.resolve(r[4]))))
        text = (f"Receipt {number or receipt} from {merchant} dated {identity[receipt][2] or '?'} for "
                f"{money(total) if total is not None else '?'} is cited by {len(rows)} claims: {listed}"
                + (f"; claimants: {', '.join(ctx.describe(p) for p in pids)}" if pids else ""))
        both_paid = all(r[5] for r in rows)
        approvers = [(p, "approved_claim") for r in rows for f in ctx.actors(r[1]) if f.kind == "approved_by"
                     and (p := ctx.resolve(f))]
        facts = [r[2] for r in rows] + [r[4] for r in rows] + [
            f for r in rows for f in ix.facts_of.get(r[3], []) if f.kind == "field" and RECEIPT_NO_LABEL.search(f.label or "")]
        scheme = [e for r in rows for e in ix.entries_of.get(r[1], [])]
        persons = [(p, "claimed_same_receipt") for p in pids]
        if number and both_paid:
            m = ctx.mismatch(B2, facts, text + "; both claims were paid.", Severity(contradiction=0.5),
                             INNOCENT_RECEIPT, persons=persons, context=approvers, auto_persons=False,
                             doc_context=False, counterparties=[merchant, number], scheme_entries=scheme)
            found.append(_route(m))
        else:
            why = "one receipt document is attached to both claims and carries no number" if not number else \
                "the payment of both claims is not shown"
            m = ctx.mismatch(B2, facts, f"Unresolved: {text}; {why}.", Severity(conduct=UNRESOLVED_SEVERITY),
                             INNOCENT_RECEIPT, persons=persons, context=approvers, auto_persons=False,
                             doc_context=False, counterparties=[merchant, number or receipt], scheme_entries=scheme)
            found.append(_route(_unresolved(m, "claim payment records" if number else "the receipts of each claim",
                                            scheme[-1] if scheme else None)))
    return found


# --- B4: orders split to stay under an approval limit ------------------------------------------------

B4 = "split_orders_under_limit"
GENERIC_SHARE = 0.2  # an item on more than this share of all held orders ...
GENERIC_SUPPLIERS = 3  # ... and from at least this many suppliers (freight, handling) is not "the goods"


def _generic_goods(ix: _Index) -> set[str]:
    """Goods on more than GENERIC_SHARE of all held orders from GENERIC_SUPPLIERS or more suppliers (freight,
    handling): not "the goods" of an order and not a unit price."""
    if not hasattr(ix, "_generic"):
        counts, sellers = defaultdict(int), defaultdict(set)
        for o in ix.orders.values():
            for g in {ln.goods for ln in o.lines}:
                counts[g] += 1
                sellers[g] |= o.suppliers
        ix._generic = {g for g, n in counts.items() if n > GENERIC_SHARE * len(ix.orders)
                       and len(sellers[g]) >= GENERIC_SUPPLIERS}
    return ix._generic


def _limit(ctx: Context, pid: str) -> Decimal | None:
    person = ctx.person(pid)
    return ctx.people.approval_limit(person.title) if person is not None and ctx.people is not None else None


def _order_total(o: Order) -> Decimal | None:
    if o.total is not None:
        return o.total
    parts = [ln.price * ln.qty for ln in o.lines if ln.price is not None and ln.qty is not None]
    return sum(parts, Decimal(0)) if parts and len(parts) == len(o.lines) else None


@crosscheck(B4, needs=(("requested_by",),),
            summary="Orders of one requester to one supplier within a week, same goods lines, approved on the order "
                    "under a limit each is below and the total above.")
def split_orders_under_limit(ctx: Context) -> list[Mismatch]:
    """Held orders of one requester to one supplier within SPLIT_WINDOW_DAYS with the same goods lines, each below the
    authority-matrix limit of the person who approved it ON THE ORDER and together above it; an approver whose limit
    covers the total clears it, a delegation explains it. Judgement only."""
    if ctx.people is None:
        return []
    ix = _index(ctx)
    generic = _generic_goods(ix)
    groups = defaultdict(list)
    for o in ix.orders.values():
        if o.day is None or _order_total(o) is None:
            continue
        for pid in o.requesters(ctx):
            groups[(pid, tuple(sorted(o.suppliers)) or (o.ref,))].append(o)
    found, used, unapproved = [], set(), 0
    for (pid, _), orders in sorted(groups.items()):
        orders.sort(key=lambda o: (o.day, o.ref))
        for i, start in enumerate(orders):
            if start.ref in used:
                continue
            goods = frozenset({ln.goods for ln in start.lines} - generic)
            if not goods:
                continue
            cluster = [start]
            for o in orders[i + 1:]:
                if (o.day - start.day).days > SPLIT_WINDOW_DAYS:
                    break
                if o.ref not in used and frozenset({ln.goods for ln in o.lines} - generic) == goods:
                    cluster.append(o)
            if len(cluster) < 2:
                continue
            if any(not o.approvers for o in cluster):
                unapproved += 1
                continue  # who approved the order is not on it: nothing to compare
            signers = set().union(*(o.approvers for o in cluster))
            limits = {a: _limit(ctx, a) for a in signers}
            if any(v is None for v in limits.values()):
                continue
            total = sum((_order_total(o) for o in cluster), Decimal(0))
            lim = min(limits.values())
            if not lim.is_finite() or any(_order_total(o) >= lim for o in cluster) or total <= lim:
                continue
            if any(v >= total for v in limits.values()):
                continue  # someone whose limit covers the combined total approved part of it
            delegated = any(ctx.people.delegations_to(a, o.day) for a in signers for o in cluster)
            used |= {o.ref for o in cluster}
            listed = "; ".join(f"{o.ref} {o.day} {money(_order_total(o))}" for o in cluster)
            text = (f"{ctx.describe(pid)} raised {len(cluster)} orders to {cluster[0].supplier_label or 'one supplier'} "
                    f"within {(cluster[-1].day - cluster[0].day).days} days for the same goods ({', '.join(sorted(goods))}): "
                    f"{listed}; each is below the {money(lim)} approval limit of "
                    + ", ".join(ctx.describe(a) for a in sorted(signers)) + f" who approved them on the order, together "
                    f"{money(total)}, which needs a higher authority")
            if delegated:
                text += "; a delegation to the approver was valid then (check its limit)"
            facts = [f for o in cluster for f in o.requested if ctx.resolve(f) == pid]
            facts += [o.total_fact for o in cluster if o.total_fact is not None]
            m = ctx.mismatch(B4, facts, text + ".", Severity(contradiction=0.4, explained=delegated), INNOCENT_SPLIT,
                             persons=[(pid, "split_orders")],
                             context=[(a, "approved_under_limit") for a in sorted(signers) if a != pid],
                             auto_persons=False, doc_context=False,
                             counterparties=[cluster[0].supplier_label or "", *[o.ref for o in cluster]],
                             scheme_entries=[e for o in cluster for e in o.entries])
            found.append(_route(m))
    if unapproved:
        ctx.note(B4, f"{unapproved} group(s) of same-goods orders within {SPLIT_WINDOW_DAYS} days carry no approval on "
                     f"the order, so the limit they would need is not compared (the ledger posting approver is not the "
                     f"order's approver)")
    return found


# --- B3: a signed count the movement records do not support ------------------------------------------

B3 = "count_not_supported"
COUNT_FLOOR_SHARE = 0.05  # a count gain counts from 5% of book ...
COUNT_FLOOR_AMOUNT = Decimal("100.00")  # ... and 100.00 at unit cost
COUNT_IQR_FACTOR = 3.0  # and above Q3 + 3 IQR of the relative count variances of all held count lines
COUNT_POPULATION_MIN = 10
RECOUNT_DAYS = 120


def _count_lines(ctx: Context, ix: _Index) -> list[dict]:
    out = []
    for doc in sorted({f.document_id for f in ctx.by_kind.get("counted_by", [])}):
        facts = ix.facts_of.get(doc, [])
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
                        "fact": f, "entries": ix.entries_of.get(doc, [])})
    return out


def _site_tokens(text: str) -> set[str]:
    return {re.sub(r"[- ]", "", t).upper() for t in SITE_TOKEN.findall(text or "")}


def _site_match(count_site: str, row_site: str) -> bool:
    if not row_site:
        return False
    if re.search(r"(^|[^0-9A-Za-z])" + re.escape(row_site) + r"($|[^0-9A-Za-z])", count_site or "", re.I):
        return True
    return bool(_site_tokens(count_site) & _site_tokens(row_site))


def _preparers(ctx: Context, entries: list[str]) -> set[str]:
    if ctx.ledger is None or not entries:
        return set()
    listed = ", ".join(ctx.ledger._q(e) for e in entries)
    return {r["preparer_id"].strip() for r in ctx.ledger._query(
        f"SELECT preparer_id FROM entries WHERE entry_number IN ({listed})") if (r.get("preparer_id") or "").strip()}


def _count_raisers(ctx: Context, x: dict) -> dict[str, tuple[list, list[str]]]:
    """Task 48: person -> (change-log rows, "old -> new") of rows on the count's adjustment entry or count sheet that
    raised the counted quantity of this item (the row names the item; its old and new values are quantities and the
    new one is higher). The counter whose sheet was changed afterwards is not the one who raised it."""
    out: dict[str, tuple[list, list[str]]] = {}
    for f in ctx.by_kind.get("changed_by", []):
        pid = ctx.resolve(f)
        d = f.details or {}
        if not pid or not (set(f.entry_ids) & set(x["entries"]) or (f.counterparty or "") == x["ref"]):
            continue
        text = " ".join([f.label or "", f.value or "", *d.values()])
        if not re.search(r"(^|[^0-9A-Za-z])" + re.escape(x["item"]) + r"($|[^0-9A-Za-z])", text) \
                or not re.search(r"count|quant|qty", text, re.I):
            continue
        old = next((_first_number(v) for k, v in d.items() if re.search(r"\bold\b|previous|before|\bfrom\b", k, re.I)), None)
        new = next((_first_number(v) for k, v in d.items() if re.search(r"\bnew\b|after|\bto\b", k, re.I)), None)
        if old is None or new is None or new <= old:
            continue
        rows, shown = out.setdefault(pid, ([], []))
        rows.append(f)
        shown.append(f"{old} -> {new}")
    return out


@crosscheck(B3, needs=(("counted_by",),),
            summary="A signed count above book for an item at a site that a complete held movement listing does not "
                    "support.")
def count_not_supported(ctx: Context) -> list[Mismatch]:
    """A count line above book beyond the floors and the spread of all held count variances, while a complete held
    movement listing covering the item, the site and the date shows no inbound movement explaining it; a recount
    taking the gain back, or a message about a unit conversion, clears it. Judgement only; the counter is a candidate
    only with their own act on the adjustment."""
    ix = _index(ctx)
    lines = _count_lines(ctx, ix)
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
    rows, by_doc, by_item, covered, partial, spans = ix.movements()
    by_item_lines = defaultdict(list)
    for y in lines:
        by_item_lines[y["item"]].append(y)
    found = []
    for x in lines:
        gain = x["counted"] - x["book"]
        if gain <= 0 or x["book"] <= 0 or x["day"] is None:
            continue
        share = float(gain / x["book"])
        value = gain * (x["cost"] or Decimal(0))
        if share < bar or (x["cost"] is not None and value < COUNT_FLOOR_AMOUNT):
            continue
        recount = [y for y in by_item_lines[x["item"]] if y is not x and y["doc"] != x["doc"] and y["day"]
                   and x["day"] <= y["day"] <= x["day"] + timedelta(days=RECOUNT_DAYS)
                   and (not y["site"] or not x["site"] or _site_match(x["site"], y["site"])
                        or _site_match(y["site"], x["site"]))
                   and y["counted"] <= x["counted"] - gain / 2]
        if recount:
            continue  # a documented recount takes the gain back
        lo_day, hi_day = x["day"] - timedelta(days=COUNT_LATE_RECEIPT_DAYS), x["day"] + timedelta(days=COUNT_LATE_RECEIPT_DAYS)
        inbound = [r for r in by_item.get(x["item"], []) if INBOUND_MOVE.search(r["kind"]) and r["day"]
                   and lo_day <= r["day"] <= hi_day and (not r["site"] or _site_match(x["site"], r["site"]))]
        if sum((r["qty"] or 0) for r in inbound) >= gain:
            continue  # inbound movements around the count date explain the gain
        unit_note = [st for e in x["entries"] for st in ix.st_by_entry.get(e, []) if UNIT_WORDS.search(st["all"])]
        listings = [doc for doc, items in covered.items() if x["item"] in items and doc in spans
                    and spans[doc][0] <= x["day"] <= spans[doc][1]]
        complete = [doc for doc in listings if doc not in partial
                    and any(_site_match(x["site"], r["site"]) for r in by_doc[doc] if r["site"])]
        counters = {ctx.resolve(f) for f in x["counters"]}
        own = counters & _preparers(ctx, x["entries"])
        own |= {ctx.resolve(f) for f in ctx.by_kind.get("changed_by", []) if ctx.resolve(f) in counters
                and set(f.entry_ids) & set(x["entries"])}
        raised = _count_raisers(ctx, x)  # task 48: whoever raised this item's count in the change log acted, not the counter
        persons = [(p, "counted_and_adjusted") for p in sorted(own)] + [
            (p, "raised the counted quantity") for p in sorted(raised) if p not in own]
        context = [(p, "counted_by") for p in sorted(counters - own - set(raised))]
        text = (f"Count {x['ref']} on {x['day']} ({x['site'] or 'site not stated'}) records {x['counted']} of "
                f"{x['item']} against a book quantity of {x['book']}: {gain} more ({share:.1%}"
                + (f", {money(value)} at unit cost" if x["cost"] is not None else "")
                + f"; normal count variances in the held sheets stay below {bar:.1%})")
        if own:
            text += "; " + ", ".join(ctx.describe(p) for p in sorted(own)) + " signed the count and acted on its adjustment"
        if set(raised) - own:
            text += "; the change log shows " + ", ".join(
                f"{ctx.describe(p)} raising the counted quantity ({', '.join(raised[p][1])})"
                for p in sorted(set(raised) - own)) + " after the count was signed"
        if complete and not unit_note:
            text += (f"; the held movement listing {complete[0]} covering {x['item']} at that site shows no inbound "
                     f"movement within {COUNT_LATE_RECEIPT_DAYS} days of the count that would explain it")
            # task 26: the listing the contradiction rests on is cited too (its row for the item, else its first held
            # fact), so the finding shows both documents
            listing = [f for f in ctx.doc_facts(complete[0]) if f.details and x["item"] in f.details.values()][:1] \
                or ctx.doc_facts(complete[0])[:1]
            # task 48: the adjustment's own records that restate this count (its voucher's purpose naming the sheet) are
            # the disputed booking, cited so that they never "explain" it
            restating = [f for f in ctx.by_kind.get("field", []) if set(f.entry_ids) & set(x["entries"])
                         and f.document_id != x["doc"] and not f.details and x["ref"] in (f.value or "")
                         and f.value != x["ref"]][:2]
            # the change-log rows that raised the count are cited: they restate the disputed count (never "explain" it)
            m = ctx.mismatch(B3, [x["fact"]] + x["counters"] + listing + [f for p in sorted(raised) for f in raised[p][0]]
                             + restating, text + ".", Severity(contradiction=0.5),
                             INNOCENT_COUNT,
                             persons=persons, context=context, auto_persons=False, doc_context=False,
                             counterparties=[x["ref"], x["item"]], scheme_entries=x["entries"])
            found.append(_route(m))
            continue
        why = ("a message about the count mentions units or a conversion" if unit_note else
               "the movement listing covering the item has further pages not held" if listings and set(listings) <= partial
               else "no complete held movement listing covers the item at that site on that date")
        m = ctx.mismatch(B3, [x["fact"]] + x["counters"], f"Unresolved: {text}; {why}.",
                         Severity(conduct=UNRESOLVED_SEVERITY), INNOCENT_COUNT, persons=persons, context=context,
                         auto_persons=False, doc_context=False, counterparties=[x["ref"], x["item"]],
                         scheme_entries=x["entries"])
        found.append(_route(_unresolved(m, "complete stock movement listing for the item and site",
                                        next(iter(x["entries"]), None))))
    return found
