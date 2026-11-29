"""The accusation gate: evidence components and the status of one case file (fix round 1, rulings R1-R12).

A case is `ready` only with three components, each backed by established facts (`not needs_review and
not unverified_quote`; a person link also needs `resolution in ("id", "name")`) and each tied to scheme
entries (entries an established payment, payslip, claim or receipt fact ties to the contradicted account,
claim or record; a change-history row, a personnel file or a document merely served for an entry is not):

- contradiction (routes): `routed_account` (a third party's payment went to an account established as
  the arranger's or their household's) or a cross-check mismatch the cross-check assigns to the person
  (`person_components`), not explained, and for claims at least MATERIAL_SHARE of the receipt and
  MATERIAL_MIN in amount (below that: a rounding note, nothing else);
- own_benefit (routes): `arranged_routing` (money owed to SOMEONE ELSE routed by the person's own change,
  record creation or keyed payee to their own or household account; directing one's own pay or claim
  anywhere is ordinary), `own_claim` (their own claim materially above its receipt), `ownership`
  (owner/director of the counterparty with no dated disclosure filed before the first payment);
- knowledge (routes): `self_dealing` (the arrangement itself is knowing), `told_or_asserted` (the
  cross-check's per-person knowledge, backed by an established message of the person),
  `repetition` (the same material contradiction by the person's own act on REPEAT_MIN scheme entries).

Route B (schemes without a monetary benefit: period shifts, costs as assets, write-offs, self-funded customers,
manual top-side entries) replaces own benefit by a documented target and is stricter: `ready` needs
B1 contradiction (as above, explained or reversed items clear), B2 `target_motive` (a documented target the
contradicted entries were needed to reach, with the person certifying, measured by or paid on it; a narrow pass
alone is not a motive), B3 the person's own `decision` (a verbatim instruction, their own manual journal per the
change history, or their approval/override of the entry; never the Preparer field) AND knowledge
(`told_or_asserted`, `repetition` or `held_true_document`: they signed the document showing the true state).
B1 + B3 without B2 is `strong_candidate`. Route B never weakens route A: a complete route A is ready as always.

Counter-facts live in `auditclue.gate_counters`, evidence and not-to-blame in `auditclue.gate_evidence`.
"""

import bisect
import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.people import PeopleGraph, normalise
from auditclue.roles import EntryPeople, established, resolved
from auditclue import instructions

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

# --- materiality (R3): a claim above its receipt counts only when the excess reaches both ----------
MATERIAL_SHARE = Decimal("0.02")  # 2% of the receipt
MATERIAL_MIN = Decimal("1.00")  # 1.00 in the ledger currency
REPEAT_MIN = 3  # R4c: distinct contradictions by the person's own act
# Repetition without a told-and-maintained message needs, per item, at least this share AND this amount (review 3).
REPEAT_SHARE = Decimal("0.10")
REPEAT_MIN_AMOUNT = Decimal("10.00")
# Route B can reach at most this status until a statement-scheme cross-check exists and has been reviewed.
ROUTE_B_MAX_STATUS = "strong_candidate"

ACT_KINDS = {"claimed_by", "entered_by", "changed_by", "requested_by", "received_by", "prepared_by",
             "overridden_by", "onboarded_by", "released_by"}
PAYMENT_KINDS = {"payee_account", "claimed_by", "received_by", "bank_account", "beneficiary", "payee_name", "amount"}
RECORD_DOC_KINDS = {"changed_by", "household_contact", "owner_of", "director", "onboarded_by"}
MESSAGE_KINDS = {"statement", "sent_message", "received_message"}
REPAY = re.compile(r"repa(y|id|yment)|refund|revers|void|credit(ed)? (note|back)|returned|r[uü]ckzahl|erstatt|"
                   r"deduct|correct|recover", re.IGNORECASE)
VOIDED = re.compile(r"void|cancel|revers|returned|rejected|storn", re.IGNORECASE)
CREATION = re.compile(r"\b(creat\w*|added|new record|onboard\w*|angelegt|erstellt|cr[eé]{2}\w*|hired)\b", re.IGNORECASE)
REQUEST_OF = re.compile(r"request(?:ed)? (?:of|by)\s+(?P<who>.+)$", re.IGNORECASE)
OLD_WORDS = ("old", "previous", "before", "from", "alt", "ancien", "vorher", "prior", "was")
NEW_WORDS = ("new", "current", "after", "to", "neu", "nouveau", "now", "is")
RECORD_WORDS = ("record", "object", "datensatz", "entity", "objekt")
ACTION_WORDS = ("action", "operation", "aktion", "change type", "event")
META_WORDS = ("changed", "user", "geaendert", "geändert", "field", "feld", "attribute", "at", "time", "date", "request")
PARTNER = re.compile(r"\b(?<!business )(spouse|partner|husband|wife|civil|domestic|married|fianc\w*|cohabit\w*)\b", re.IGNORECASE)
RELATIVE = re.compile(r"\b(son|daughter|child|parent|mother|father|brother|sister|sibling|relative|in-law|cousin|aunt|"
                      r"uncle|niece|nephew|grand\w*|step\w*)\b", re.IGNORECASE)
OFFICER_ROLE = re.compile(r"\b(director|officer|secretary|employee|manager|managing|ceo|cfo|chair\w*|president|board|"
                          r"agent|signatory)\b", re.IGNORECASE)
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{4,}[A-Za-z0-9]")
BANK_DETAILS = re.compile(r"\b(bank|remittance|new account|account details|account number)\b", re.IGNORECASE)
# task 23: an own message is an act about an account only where the person instructs or asserts it
FORWARD = re.compile(r"^\s*(fw|fwd)\s*:|\bforwarded message\b|\bbegin forwarded\b", re.IGNORECASE | re.MULTILINE)
QUOTED_TAIL = re.compile(r"-{2,}\s*original message|_{5,}|\bwrote\s*:|^\s*(from|sent)\s*:.*$|^\s*>",
                         re.IGNORECASE | re.MULTILINE)
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»")
SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n+")
QUESTION = re.compile(r"^\W*(why|what|when|who|whom|whose|which|where|how|is|are|was|were|did|do|does|has|have|had|"
                      r"can|could|would|should|will|shall|may|might|any idea|wondering|i wonder|not sure)\b|\?\W*$",
                      re.IGNORECASE)
NEGATED = re.compile(r"\b(not|never|no longer|cannot|stop|cancel\w*|hold off|refrain|avoid|instead of|rather than|"
                     r"reject\w*)\b|n't\b|n’t\b", re.IGNORECASE)
ACKNOWLEDGED = re.compile(r"^\W*(noted|thanks|thank you|ok|okay|received|got it|understood|acknowledged|fyi|"
                          r"for your information|see below)\b", re.IGNORECASE)
# the writer's own assertion that an account or payment route has changed or is to be used (task 23); an instruction is
# read by the shared grammar (`auditclue.instructions`, task 49)
ASSERTS_CHANGE = re.compile(
    r"\b(i|we)\s+(have\s+|'ve\s+|’ve\s+)?(changed|updated|set|entered|switched|amended|moved|keyed|added)\b"
    r"|\b(i|we)\s+(will|'ll|’ll)\s+(change|update|set|enter|switch|pay|send|use)\b"
    r"|\b(has|have)\s+(been\s+)?(changed|updated|switched|moved)\b|\b(is|are)\s+now\b|\bnow\s+(uses?|banks?)\b"
    r"|\b(new|updated|correct|current)\s+(bank|account|remittance|details)\b|\bgoing forward\b|\bfrom now on\b"
    r"|\bwith immediate effect\b|\b(must|should|needs? to|is to|are to)\s+(be\s+)?(paid|go|goes|used?|sent|remitted)\b",
    re.IGNORECASE)
CONTRAST = re.compile(r"\b(?:instead of|rather than)\b", re.IGNORECASE)
LEADING_CONTRAST = re.compile(r"^\W*(?:instead of|rather than)\b[^,;:]*[,;:]\s*", re.IGNORECASE)


def instructs_or_asserts(sentence: str) -> bool:
    """Task 49: the sentence is the writer's instruction to do a payment or bookkeeping act (`instructions.instructs`),
    or, in a clause not headed by a check verb, their own assertion that an account or route changed or is to be used.
    "Please check why the payment was changed" is neither."""
    if instructions.instructs(sentence):
        return True
    if instructions.NEGATED.search(sentence) or instructions.is_question(sentence):
        return False
    return any(ASSERTS_CHANGE.search(c) for c in instructions.clauses(sentence) if not instructions.HEAD_CHECK.search(c))


def own_assertions(f: Fact) -> list[str]:
    """The parts of the person's own message or statement that instruct or assert (task 23): the body's own
    sentences (quoted text, forwarded or replied-to messages cut off) that instruct or assert and are not questions,
    not negated and not mere acknowledgements, plus the subject when no sentence of the body was a question or a
    negation; empty when none of them instructs or asserts, when the message is a forward, or when its From names
    someone else. Task 44: a polite request ("Could you please update ...?") and an instruction after a thank-you
    count; only what comes before "instead of / rather than" is asserted; a request only to check counts as none."""
    subject = (f.details.get("Subject") or (f.value if f.kind == "sent_message" else "") or "").strip()
    sender = f.details.get("From") or ""
    name = normalise(f.subject_name or "")
    if sender and f.person_id and f.person_id not in sender and (not name or name not in normalise(sender)):
        return []
    body = f.quote or ""
    if FORWARD.search(subject) or FORWARD.search(body):
        return []
    cut = QUOTED_TAIL.search(body)
    body = QUOTED.sub(" ", body[:cut.start()] if cut else body)
    kept, doubted = [], False
    for s in (s.strip() for s in SENTENCE_END.split(body) if s and s.strip()):
        if CONTRAST.search(s):  # the rejected alternative names an account too: the subject no longer counts
            # task 49: "Instead of the old account, please pay X" keeps what follows the leading contrast
            lead = LEADING_CONTRAST.match(s)
            s, doubted = (s[lead.end():] if lead else CONTRAST.split(s, 1)[0]).strip(), True
        ack = ACKNOWLEDGED.search(s)
        if ack:
            s = s[ack.end():].strip(" ,:;-")
            if not s or not instructs_or_asserts(s):
                continue  # "Noted, thanks: ..." acknowledges; "Thanks, please pay ..." still instructs
        if instructions.is_question(s) or NEGATED.search(s):
            doubted = True
            continue
        if instructs_or_asserts(s):
            kept.append(s)
    if not kept:
        return []
    if subject and not doubted and not QUESTION.search(subject) and not NEGATED.search(subject):
        kept.append(subject)
    return kept


class MismatchRef(BaseModel):
    """What the gate reads from `auditclue.crosschecks.base.Mismatch` (built against 79e5523; read defensively)."""

    check: str
    entry_ids: list[str] = Field(default_factory=list)  # the scheme the disagreement is about
    context_entry_ids: list[str] = Field(default_factory=list)  # entries of documents cited for context only
    document_ids: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)
    persons: list[str] = Field(default_factory=list)
    person_roles: dict[str, list[str]] = Field(default_factory=dict)
    context_persons: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    counterparties: list[str] = Field(default_factory=list)
    description: str = ""
    innocent_checks: list[str] = Field(default_factory=list)
    severity_hint: float = 0.0
    severity_components: dict = Field(default_factory=dict)
    person_components: dict[str, dict] = Field(default_factory=dict)
    document_requests: list[dict] = Field(default_factory=list)  # task 17: what would decide it, per person

    @classmethod
    def of(cls, m) -> "MismatchRef":
        if isinstance(m, MismatchRef):
            return m
        get = lambda name, default: getattr(m, name, None) or default
        return cls(check=m.check, entry_ids=list(get("entry_ids", [])),
                   context_entry_ids=list(get("context_entry_ids", [])), document_ids=list(get("document_ids", [])),
                   fact_ids=list(get("fact_ids", [])), persons=list(get("persons", [])),
                   person_roles=dict(get("person_roles", {})), context_persons=list(get("context_persons", [])),
                   names=list(get("names", [])), counterparties=list(get("counterparties", [])),
                   description=get("description", ""), innocent_checks=list(get("innocent_checks", [])),
                   severity_hint=float(get("severity_hint", 0.0)),
                   severity_components=dict(get("severity_components", {})),
                   person_components=dict(get("person_components", {})),
                   document_requests=[dict(r) for r in get("document_requests", [])])

    @property
    def explained(self) -> bool:
        return bool(self.severity_components.get("explained"))

    def components_for(self, pid: str) -> dict | None:
        """R7: per-person components when the cross-check gives them; the mismatch's own components only
        when it has exactly one candidate and no per-person split."""
        if self.person_components:
            return self.person_components.get(pid)
        if self.persons == [pid]:
            return self.severity_components
        return None


class Component(BaseModel):
    name: Literal["contradiction", "own_benefit", "knowledge", "motive", "decision"]
    route: str
    summary: str
    fact_ids: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)
    scheme_entry_ids: list[str] = Field(default_factory=list)  # entries an established payment fact ties to it


@dataclass
class HypContext:
    related: list[Fact]  # established facts related to the hypothesis
    facts: dict[str, Fact]  # every fact by id
    mismatches: list[MismatchRef]  # attached to this hypothesis
    all_mismatches: list[MismatchRef]
    people: PeopleGraph
    entry_people: dict[str, EntryPeople]
    index: "AccountIndex"
    repetition: dict[tuple[str, str], set[str]] = field(default_factory=dict)  # (person, check) -> scheme entries
    motive_ids: set[str] = field(default_factory=set)
    motives: list = field(default_factory=list)  # route B targets (auditclue.motives.Motive or any MotiveLike)
    motive_links: list = field(default_factory=list)  # auditclue.motives.MotiveLink: a lead's computed effect on a target
    ledger_rows: list[dict] = field(default_factory=list)


class MotiveLike(Protocol):
    """What route B reads from a target (Task 16's `auditclue.motives.Motive`; read defensively, dicts accepted):
    motive_id, metric, threshold, period, persons (who certify it, are measured by it or paid on it), lead_ids
    and/or entry_ids (the leads/entries whose effect it was computed for), would_miss (without those entries the
    threshold would have been missed), ref (records file + row or passage), summary."""

    motive_id: str
    persons: list[str]
    would_miss: bool


def _get(obj, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _cid(*parts) -> str:
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
    return "C-" + hashlib.sha1("|".join(str(p) for p in parts).encode(), usedforsecurity=False).hexdigest()[:10]


def _amount(text) -> Decimal | None:
    try:
        value = Decimal(str(text).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


ADDRESS_WORDS = {"st": "street", "rd": "road", "ave": "avenue", "av": "avenue", "ln": "lane", "dr": "drive",
                 "ct": "court", "pl": "place", "sq": "square", "blvd": "boulevard", "hwy": "highway", "str": "strasse"}
UNIT = re.compile(r"\b(apt|apartment|unit|flat|suite|ste|no|#)\.?\s*[0-9a-z]+\b", re.IGNORECASE)


def _street(text: str | None) -> str:
    """The FULL normalised address (street AND town; a street alone never matches): case, punctuation, common
    abbreviations (St/Street, Rd/Road, Ave/Avenue, ...), unit/apartment markers and whitespace are normalised. A unit
    marker is a whole word followed by an identifier ('Unit 4', 'Apt. 2B'), never the start of a longer word ('Norton',
    'Stewarton', 'Flatbush' stay)."""
    text = UNIT_MARK.sub(" ", (text or "").casefold())
    words = re.findall(r"[0-9a-zäöüßéè]+", text)
    return " ".join(ADDRESS_WORDS.get(w, w) for w in words)


UNIT_MARK = re.compile(r"\b(?:apt|apartment|unit|flat|suite|ste|no|#)(?:\.\s*|\s+)([0-9]+[a-z]?|[a-z])\b", re.IGNORECASE)
REGISTRY_TOKEN = re.compile(r"\b[A-Za-z]{2,}-\d{4,}\b")


def address_key(text: str | None) -> tuple[str, tuple[str, ...]] | None:
    """A home or holder address for a BENEFIT link (task 17): the full normalised address (street AND town, the same
    abbreviations as `_street`) plus its unit/apartment numbers, so two parties in one building with different units
    are different addresses. Stricter than `_street` (which drops units): equal keys always have equal `_street`.
    Registry numbers written after an address are dropped. None when the text has no separate town part."""
    text = REGISTRY_TOKEN.sub(" ", text or "")
    units = tuple(sorted(m.group(1).casefold() for m in UNIT_MARK.finditer(text)))
    rest = UNIT_MARK.sub(" ", text)
    parts = [p for p in re.split(r"[;,\n]", rest) if re.search(r"[0-9a-zäöüßéè]", p.casefold())]
    words = re.findall(r"[0-9a-zäöüßéè]+", rest.casefold())
    if len(parts) < 2 or len(words) < 3:
        return None  # a street alone (or a single word) never identifies a home
    return " ".join(ADDRESS_WORDS.get(w, w) for w in words), units


def _shape(token: str) -> str:
    """Character-exact shape: 'p-00019' -> 'a-99999', 'ACCT-12..' -> 'AAAA-99..' (learned, never hardcoded)."""
    return re.sub(r"[a-z]", "a", re.sub(r"[A-Z]", "A", re.sub(r"\d", "9", token.strip())))


# ---------------------------------------------------------------- change logs (R9)


@dataclass
class ChangeRow:
    record: str
    old: str
    new: str
    action: str
    creation: bool
    requester: str  # text after "request of", if any


ENVELOPE = {"from", "to", "cc", "bcc", "sent", "date", "subject", "at", "attachments"}


def is_change_row(f: Fact) -> bool:
    """A change-log row (old/new value columns, or a value labelled new/old/previous) is never a payment (R5). Task 49:
    a message's envelope (From / To / Subject) is no old/new pair: a message, or a row whose only old/new columns are a
    bare From and To beside a subject or a time, is never a change row."""
    if f.kind in MESSAGE_KINDS:
        return False
    keys = list(f.details)
    envelope = {k.strip().casefold() for k in keys} & ENVELOPE
    if {"from", "to"} <= envelope and envelope & {"subject", "at", "sent", "cc", "bcc", "attachments"}:
        keys = [k for k in keys if k.strip().casefold() not in ("from", "to")]
    if any(_is(k, OLD_WORDS) for k in keys) and any(_is(k, NEW_WORDS) for k in keys):
        return True
    return bool(f.label) and (_is(f.label, NEW_WORDS) or _is(f.label, OLD_WORDS))


def _words(key: str) -> list[str]:
    return re.findall(r"[a-zäöüéè]+", key.casefold())


def _is(key: str, vocabulary) -> bool:
    words = _words(key)
    return bool(words) and any(w == v or (len(v) >= 3 and w.startswith(v)) for w in words[:1] for v in vocabulary)


def parse_change(f: Fact) -> ChangeRow:
    """Old/new value, record and creation from a change-log row, whatever the column names."""
    details = f.details or {}
    old = next((v for k, v in details.items() if _is(k, OLD_WORDS)), None)
    new = next((v for k, v in details.items() if _is(k, NEW_WORDS)), None)
    record = next((v for k, v in details.items() if _is(k, RECORD_WORDS)), "") or (f.counterparty or "")
    action = next((v for k, v in details.items() if any(a in k.casefold() for a in ACTION_WORDS)), "") or ""
    if old is None and new is None:  # fall back to the last two value-like columns
        values = [v for k, v in details.items() if not any(m in _words(k) for m in META_WORDS)
                  and not _is(k, RECORD_WORDS) and not any(a in k.casefold() for a in ACTION_WORDS)]
        old, new = (values[-2], values[-1]) if len(values) >= 2 else ("", values[-1] if values else "")
    old, new = old or "", new or ""
    creation = bool(CREATION.search(action) or CREATION.search(new))
    asked = REQUEST_OF.search(new) or REQUEST_OF.search(action)
    return ChangeRow(record=record.strip(), old=old.strip(), new=new.strip(), action=action.strip(),
                     creation=creation, requester=asked.group("who").strip() if asked else "")


# ---------------------------------------------------------------- the account index (R1, R5, R6, R9)


@dataclass
class Arrangement:
    account: str
    record: str  # the record whose money the account receives (normalised id)
    fact: Fact
    how: str
    confirmed: bool | None = True  # False: only a clerk's note names this person (at most strong_candidate)
    acts: list = field(default_factory=list)  # the person's own established acts confirming a requested change
    # task 17: "change" (change row / record creation / keyed payee, as before) or an own act that gets money owed to a
    # non-employee payee into an account tied to the person: "self_approved", "own_goods", "instruction"
    kind: str = "change"
    knowing: bool = True  # the act itself shows knowledge (self-dealing); "own_goods" does not
    entries: set = field(default_factory=set)  # own acts: only payments served for these entries are scheme entries



class AccountIndex:
    """Accounts, holders, payments, households and arrangements over every established fact."""

    def __init__(self, facts: list[Fact], people: PeopleGraph | None = None):
        self.people = people
        self.issuer_facts = [f for f in facts if f.kind == "issuer" and f.subject_name]  # established or not (task 17)
        facts = [f for f in facts if established(f)]
        self.staff_shapes = {_shape(p.person_id) for p in people.persons()} if people else set()
        self.staff_shapes |= {_shape(f.person_id) for f in facts if resolved(f)}
        self.entry_shapes = {_shape(e) for f in facts for e in f.entry_ids}
        record_docs = self.record_docs = {f.document_id for f in facts if f.kind in RECORD_DOC_KINDS}
        self.repay_facts = [f for f in facts if f.kind == "amount" and REPAY.search(f"{f.label or ''} {f.quote}")]
        self.status_facts = [f for f in facts if f.label and re.search(r"status|state|zustand", f.label, re.IGNORECASE)
                             and VOIDED.search(f.value or "")]
        self.by_doc: dict[str, list[Fact]] = {}
        for f in facts:
            self.by_doc.setdefault(f.document_id, []).append(f)
        self.holders: dict[str, list[Fact]] = {}
        self.holder_streets: dict[str, set[str]] = {}
        self.homes: dict[str, set[str]] = {}
        self.contacts: dict[str, list[Fact]] = {}
        self.own: dict[str, dict[str, list[Fact]]] = {}  # person -> account -> facts establishing it as theirs
        self.payments: dict[str, list[Fact]] = {}  # account -> payment facts into it
        self.by_person: dict[str, list[Fact]] = {}
        self.record_names: dict[str, set[str]] = {}
        if people:
            for p in people.persons():
                self.record_names.setdefault(normalise(p.person_id), set()).add(normalise(p.name))
        for f in facts:
            cp = (f.counterparty or "").strip()
            if resolved(f):
                self.by_person.setdefault(f.person_id, []).append(f)
            name = next((v for k, v in f.details.items() if k.strip().casefold() in ("name", "supplier name")), "")
            rid = f.details.get("Supplier ID") or (cp if name else "")
            if name and rid:
                self.record_names.setdefault(normalise(rid), set()).add(normalise(name))
            if f.kind == "party" and f.value and f.subject_name:
                self.record_names.setdefault(normalise(f.value), set()).add(normalise(f.subject_name))
            if f.kind == "household_contact" and cp:
                self.contacts.setdefault(normalise(cp), []).append(f)
            elif f.kind == "address" and cp:
                street = _street(f.value or f.quote.split(":", 1)[-1])
                if self.is_staff(cp) and not f.details:
                    self.homes.setdefault(normalise(cp), set()).add(street)
                elif self.account(cp):
                    self.holder_streets.setdefault(self.account(cp), set()).add(street)
            elif f.kind == "account_holder" and self.account(cp):
                self.holders.setdefault(self.account(cp), []).append(f)
                if resolved(f):
                    self._own(f.person_id, self.account(cp), f)
            elif f.kind == "payee_name" and resolved(f) and self.account(cp):
                self._own(f.person_id, self.account(cp), f)
        for f in facts:
            cp = (f.counterparty or "").strip()
            if f.kind in ("payee_account", "bank_account") and self.account(f.value):
                account = self.account(f.value)
                if f.kind == "bank_account" and resolved(f) and normalise(cp) == normalise(f.person_id):
                    self._own(f.person_id, account, f)  # the person's own record lists the account
                elif (f.document_id not in record_docs and not self.is_staff(cp) and not is_change_row(f)
                      and normalise(cp) not in self.record_names):
                    self.payments.setdefault(account, []).append(f)
                    if f.kind == "payee_account" and resolved(f):
                        self._own(f.person_id, account, f)  # their own pay or claim landed there
        self._index_ties(facts)

    # ------------------------------------------------------------ task 17: accounts tied to an employee

    def _index_ties(self, facts: list[Fact]) -> None:
        """Home addresses (own personnel file), holder addresses, registered addresses of parties, and which documents
        name which party, for the L1/L2 links."""
        self.home_keys: dict[str, set] = {}
        self.reg_addresses: dict[str, list[Fact]] = {}
        self.entry_docs: dict[str, set[str]] = {}
        self.party_docs: dict[str, set[str]] = {}  # normalised party name or id -> documents naming it as a party
        self.keyed_payees: dict[str, list[Fact]] = {}  # account -> payee name as keyed on a payee setup record
        reg_of: dict[str, str] = {}
        entity_of: dict[str, str] = {}  # registry document -> normalised entity name it is about
        for f in facts:
            for e in f.entry_ids:
                self.entry_docs.setdefault(e, set()).add(f.document_id)
            cp = normalise(f.counterparty or "")
            if f.kind == "field" and "regist" in (f.label or "").casefold() and f.value and cp \
                    and cp != normalise(f.value) and not self.is_staff(cp):
                reg_of.setdefault(normalise(f.value), cp)
            if f.kind == "address" and resolved(f) and not f.details and normalise(f.person_id) == cp \
                    and address_key(f.value) is not None:
                self.home_keys.setdefault(cp, set()).add(address_key(f.value))
            if f.kind == "payee_name" and self.account(f.counterparty) and f.subject_name \
                    and not any(x.kind == "amount" for x in self.by_doc.get(f.document_id, [])):
                self.keyed_payees.setdefault(self.account(f.counterparty), []).append(f)
            if f.kind in ("owner_of", "director") and f.counterparty:
                entity_of.setdefault(f.document_id, normalise(f.counterparty))
            if f.kind == "party" and (f.label or "").strip().casefold() == "entity" and f.subject_name:
                entity_of.setdefault(f.document_id, normalise(f.subject_name))
            if f.kind in ("party", "beneficiary", "payee_name", "bank_counterparty") and not f.details.get("signatory_for"):
                for name in (f.value, f.subject_name):
                    if name and not self.is_staff(name):
                        self.party_docs.setdefault(normalise(name), set()).add(f.document_id)
        for f in facts:
            if f.kind == "address" and "regist" in (f.label or "").casefold() and f.counterparty and f.value:
                cp = normalise(f.counterparty)
                self.reg_addresses.setdefault(reg_of.get(cp, cp), []).append(f)
                entity = entity_of.get(f.document_id)
                if entity and reg_of.get(cp, cp) != entity:  # a registry extract about the payee, by entity name
                    self.reg_addresses.setdefault(entity, []).append(f)

    def registered(self, record: str) -> list[Fact]:
        """Registered addresses of a payee: its master record or a registry extract (by registry number or entity)."""
        found = {f.fact_id: f for n in sorted(self.party_names(record)) for f in self.reg_addresses.get(n, [])}
        return sorted(found.values(), key=lambda f: (f.document_id, f.fact_id))

    def is_payment_fact(self, f: Fact) -> bool:
        """A payment document's payee account (the document states an amount) or a bank-statement row: never a
        payee setup, holder letter or master record."""
        if f.kind in ("bank_account", "bank_counterparty") and f.details:
            return True
        if f.kind != "payee_account":
            return False
        docs = self.__dict__.get("_amount_docs_cache")  # task 49, speed: the documents stating an amount, listed once
        if docs is None:
            docs = self._amount_docs_cache = {d for d, xs in self.by_doc.items() if any(x.kind == "amount" for x in xs)}
        return f.document_id in docs

    def record_of(self, names: set[str]) -> str:
        """The record key for a party named by id or name: its id when a master record gives one, else the name."""
        names = frozenset(n for n in names if n)
        cache = self.__dict__.setdefault("_record_of", {})
        if names not in cache:
            if "_records_by_name" not in self.__dict__:
                by_name: dict[str, set[str]] = {}
                for r, known in self.record_names.items():
                    if not self.is_staff(r):
                        for n in known | {r}:
                            by_name.setdefault(n, set()).add(r)
                self._records_by_name = by_name
            ids = sorted({r for n in names for r in self._records_by_name.get(n, ())})
            cache[names] = ids[0] if ids else (sorted(names)[0] if names else "")
        return cache[names]

    def party_names(self, record: str) -> set[str]:
        """The payee's id and names, whether it is given by id or by name."""
        out = self.record_names.get(record, set()) | {record}
        rid = self.record_of({record})
        if rid and rid != record:
            out |= self.record_names.get(rid, set()) | {rid}
        return out

    def payee_records(self) -> dict[str, set[str]]:
        """Account -> the non-employee payees its payment documents name (computed once)."""
        if not hasattr(self, "_payee_records"):
            self._payee_records = {}
            for acc, pays in self.payments.items():
                records = {r for p in pays if self.is_payment_fact(p) for r in self.payee_of(p)}
                if records:
                    self._payee_records[acc] = records
        return self._payee_records

    def paid_accounts(self, record: str) -> set[str]:
        names = self.party_names(record)
        return {acc for acc, records in self.payee_records().items() if records & names}

    def own_pay_entries(self, pid: str, account: str) -> set[str]:
        """Entries of the person's own pay or claims into the account: never scheme entries. Task 44: only a payment
        document (an amount, or a bank-statement row) pays them; a payee setup or holder record naming them does not."""
        pays = [p for p in self.payments.get(account, []) if self.is_payment_fact(p)]
        own = {e for p in pays if normalise(pid) in self.payment_records(p) for e in self.entries_of(p)}
        # an entry whose own payment document pays someone else is not their pay, even where the bank row names them
        # as the receiving holder (task 44)
        others = {e for p in pays if (r := self.payment_records(p)) and normalise(pid) not in r
                  and not any(self.is_staff(x) for x in r) for e in self.entries_of(p)}
        return own - others

    def payment_days(self, doc: str) -> set:
        from auditclue.registers import to_day

        days = set()
        for f in self.by_doc.get(doc, []):
            if f.kind == "date" and not f.details and re.search(r"value|payment|pay date|paid|posting", f.label or "", re.I):
                day = to_day(f.value or f.date)
                if day is not None:
                    days.add(day)
        return days

    def payment_day(self, doc: str):
        days = self.payment_days(doc)
        return days.pop() if len(days) == 1 else None

    def not_another_party(self, pid: str, record: str) -> str:
        """Why the party is not someone else's (empty when it is): it carries the person's own name, a registry fact
        names the person its owner or director, or it carries the name of a household contact of the person."""
        names = self.party_names(record)
        person = self.people.by_id(pid) if self.people else None
        if person and normalise(person.name) in names:
            return "the payee carries their own name (their own business: the ownership and disclosure check decides)"
        for f in self.by_person.get(pid, []):
            if f.kind in ("owner_of", "director") and normalise(f.counterparty or "") in names:
                return f"the registry names them {f.kind.replace('_of', '')} of the payee (ownership check, not routing)"
        contacts, _, _ = self.household(pid)
        if contacts & names:
            return "the payee carries the name of their household contact (a household business, not routing)"
        return ""

    def _holder_addresses(self, account: str) -> list[tuple[Fact, Fact]]:
        """(holder or payee-as-keyed fact, the address given with it on the same record) for the account."""
        out = []
        for h in self.holders.get(account, []) + self.keyed_payees.get(account, []):
            for a in self.by_doc.get(h.document_id, []):
                if a.kind == "address" and a.value and self.account(a.counterparty) == account \
                        and "regist" not in (a.label or "").casefold():
                    out.append((h, a))
        return out

    def tied(self, pid: str, account: str, record: str) -> tuple[list[Fact], str] | None:
        """(facts, how) when the account paid for a non-employee payee is tied to the person (task 17):
        L1 the person's own current or former account (their own record lists it, a bank-change row shows it as their
        old account, their own pay or claims went there, or the holder is the person); L2 the holder is someone else (the
        payee itself), but at the person's own home address (their personnel file; full address with unit numbers), while
        the payee's registered address is held and differs. Never for the person's own or household business."""
        if self.not_another_party(pid, record):
            return None
        if self.payee_holds_at_registered(account, record):
            return None  # the bank names the payee itself as holder, at its registered address: no tie (review 1, C1)
        own = self.own.get(pid, {}).get(account, [])
        if own:
            kinds = sorted({f"{f.doc_kind} {f.document_id}" for f in own})
            return own[:3], f"established as their own account ({', '.join(kinds[:3])})"
        person = self.people.by_id(pid) if self.people else None
        pname = normalise(person.name) if person else ""
        homes = self.home_keys.get(normalise(pid), set())
        regs = self.registered(record)
        reg_keys = [address_key(f.value) for f in regs]
        if not regs or None in reg_keys:
            return None
        for h, a in self._holder_addresses(account):
            if resolved(h) or normalise(h.subject_name or "") == pname:
                continue
            key = address_key(a.value)
            if key is None or key not in homes or key in reg_keys:
                continue
            home = next((x for x in self.by_person.get(pid, []) if x.kind == "address" and address_key(x.value) == key), a)
            return [h, a, home, regs[0]], (f"held in the name of {h.subject_name} at their own home address ({a.value}), "
                                           f"while the payee is registered at {regs[0].value}")
        return None

    def payee_holds_at_registered(self, account: str, record: str) -> bool:
        """A held account-holder document names the payee itself as holder, at one of the payee's registered addresses
        (a number the bank reassigned, a card issuer's account): the account is the payee's own."""
        names = self.party_names(record)
        regs = self.registered(record)
        for h, a in self._holder_addresses(account):
            if h.kind != "account_holder" or normalise(h.subject_name or "") not in names:
                continue
            key = address_key(a.value)
            if any((key is not None and key == address_key(r.value)) or _street(a.value) == _street(r.value) for r in regs):
                return True
        return False

    def declared_household_business(self, pid: str, record: str):
        """The payee is the registered business of the person or of a member of their household (registry owner or
        director), declared on the disclosures register on or before its first payment: (owner, register row) or None.
        Paying such a business into its owner's account is not someone else's money routed to the household."""
        names = self.party_names(record)
        contacts, _, _ = self.household(pid)
        owners = set()
        if "_owner_facts" not in self.__dict__:  # task 44, speed: the registry links, listed once per index
            self._owner_facts = [x for xs in self.by_person.values() for x in xs if x.kind in ("owner_of", "director")]
        for f in self._owner_facts:
            if normalise(f.counterparty or "") in names and (f.person_id == pid or self.is_household(pid, f.person_id)):
                owners.add(f.person_id)
        if not owners or self.people is None:
            return None
        days = [d for acc in self.paid_accounts(record) for p in self.payments.get(acc, [])
                if self.is_payment_fact(p) and self.payment_records(p) & names and (d := self.payment_day(p.document_id))]
        first = min(days) if days else None
        from auditclue.registers import to_day

        for who in sorted(owners | {pid}):
            for row in self.people.disclosures_of(who):
                if normalise(row.get("supplier_id") or "") in names or normalise(row.get("supplier") or "") in names:
                    filed = to_day(row.get("filed_on"))
                    if filed is None:
                        continue
                    if first is None or filed <= first:
                        return who, row
        return None

    def tied_requests(self, pid: str, account: str, record: str) -> list[dict]:
        """The one document that would decide an L2 link: the acting person's personnel file (home address), or the
        payee's registry extract / master record (registered address)."""
        if self.not_another_party(pid, record) or self.own.get(pid, {}).get(account):
            return []
        out = []
        holders = [(h, a) for h, a in self._holder_addresses(account) if not resolved(h)]
        if not holders:
            return out
        homes = self.home_keys.get(normalise(pid), set())
        if not homes:
            out.append({"kind": "personnel_file", "subject_person": pid,
                        "reason": f"the holder address of {account} ({holders[0][1].value}) may be the home of {pid}, who "
                                  f"acted for the payee; their personnel file (home address) decides"})
        elif any(address_key(a.value) in homes for _, a in holders) and not self.registered(record):
            out.append({"kind": "registry_extract", "subject_person": "", "subject_party": record,
                        "reason": f"the holder address of {account} is the home of {pid}; the payee's registered address "
                                  f"(registry extract or master record) decides whether it is a business at that home"})
        return out

    def _recorded_in_others_name(self, pid: str, docs: set[str]) -> list[Fact]:
        """'Approval recorded by' the person on the payment's voucher AND their own change row setting the approval
        ('pending' -> 'approved as ...'): they approved it themselves in another approver's name."""
        recorded = [f for d in docs for f in self.by_doc.get(d, []) if f.kind == "approval_recorded_by" and resolved(f)
                    and f.person_id == pid]
        rows = [f for d in docs for f in self.by_doc.get(d, []) if f.kind == "changed_by" and resolved(f)
                and f.person_id == pid and re.search(r"\bapprov", " ".join([f.value or "", *f.details.values()]), re.I)]
        return recorded[:1] + rows[:1] if recorded and rows else []

    def own_acts(self, pid: str) -> list["Arrangement"]:
        """The person's own acts getting money owed to a non-employee payee into an account (task 17): prepared AND
        approved the payment themselves with no valid delegation on its date; onboarded the supplier and requested and
        accepted its goods themselves with no stores entry; or their own message naming the account (or the payee
        together with its bank details). Whether the account is tied to them is decided in `tied`."""
        out: list[Arrangement] = []
        mine = self.by_person.get(pid, [])
        prepared_docs = {d for f in mine if f.kind == "prepared_by" for e in f.entry_ids for d in self.entry_docs.get(e, ())}
        candidates = {id(f) for d in prepared_docs for f in self.by_doc.get(d, [])}
        for account, pays in self.payments.items():
            for p in pays:
                if id(p) not in candidates:
                    continue  # only payments on the entries of documents the person prepared
                records = self.payee_of(p)
                if not records or normalise(pid) in self.payment_records(p) or not self.is_payment_fact(p):
                    continue
                # the payment's own document first, then the entry's other documents by id (a total order)
                docs = list(dict.fromkeys([p.document_id, *sorted(
                    {d for e in self.entries_of(p) or p.entry_ids for d in self.entry_docs.get(e, ())})]))
                own = {k: [f for d in docs for f in self.by_doc.get(d, []) if f.kind == k and not f.details
                           and resolved(f) and f.person_id == pid] for k in ("prepared_by", "approved_by")}
                if not own["approved_by"]:  # the approval recorded by the preparer in another approver's name
                    own["approved_by"] = self._recorded_in_others_name(pid, docs)
                if not own["prepared_by"] or not own["approved_by"]:
                    continue
                days = sorted(self.payment_days(p.document_id))
                covered = [d for d in days if self.people is not None and self.people.delegations_to(pid, d)]
                # task 49 (ruling): a delegation authorises the approval, never the money going to an account tied to
                # the approver, so it excuses the self-approval only when the account is not theirs (L1/L2)
                if not days or (covered and not self.tied(pid, account, self.record_of(records))):
                    continue  # self-approval under a valid delegation is the confirmed innocent pattern
                # task 44: a voucher with a posting and a value date is no undated payment; any of its days under a
                # delegation still excuses it
                day = days[0]
                out.append(Arrangement(account, self.record_of(records), own["approved_by"][0],
                                       f"prepared and approved the payment themselves ({p.doc_kind} {p.document_id}, "
                                       f"{day.isoformat()}, " + ("under a delegation, which never explains an account "
                                       "tied to them)" if covered else "no valid delegation)"), True,
                                       acts=[own["prepared_by"][0], own["approved_by"][0]], kind="self_approved",
                                       entries=set(p.entry_ids)))
        out += self._overrides(pid, mine)
        onboarded = [f for f in mine if f.kind == "onboarded_by"]
        for f in [x for x in mine if x.kind == "received_by" and not x.details]:
            doc = self.by_doc.get(f.document_id, [])
            if any(x.kind == "logged_by" for x in doc):
                continue  # stores logged the delivery
            names = {normalise(n) for x in doc if x.kind == "party" and not x.details.get("signatory_for")
                     for n in (x.value, x.subject_name) if n}
            asked = [r for r in mine if r.kind == "requested_by" and normalise(r.counterparty or "") == normalise(f.counterparty or "")]
            party_entries = {e for n in names for d in self.party_docs.get(n, ()) for x in self.by_doc.get(d, [])
                             for e in x.entry_ids}
            brought = [o for o in onboarded if set(o.entry_ids) & party_entries]
            if not names or not asked or not brought:
                continue
            record = self.record_of(names)
            for account in sorted(self.paid_accounts(record)):
                out.append(Arrangement(account, record, f, "onboarded the supplier and requested and accepted its goods "
                                       "themselves, with no stores entry", True, acts=[brought[0], asked[0], f],
                                       kind="own_goods", knowing=False, entries=set(f.entry_ids)))
        for f in [x for x in mine if x.kind in ("sent_message", "statement")]:
            # only what the person themselves instructs or asserts about the account (task 23): never a question, a
            # negation, a forward, an acknowledgement or someone else's words quoted in a reply
            said = own_assertions(f)
            if not said:
                continue
            for account, records in self.payee_records().items():
                record = self.record_of(records)
                text = " ".join(said)
                named = any(n and n in normalise(text) for n in self.party_names(record))
                if account not in normalise(text).replace(" ", "") and not (named and BANK_DETAILS.search(text)):
                    continue
                out.append(Arrangement(account, record, f, f"instructed the use of the account by their own message "
                                       f"({f.doc_kind} {f.document_id})", True, acts=[f], kind="instruction"))
        return out

    def _overrides(self, pid: str, mine: list[Fact]) -> list["Arrangement"]:
        """Task 26: the person's own override of a control on a payment's documents (ap_voucher 'Duplicate check
        overridden by', a release or hold overridden) that got money owed to a non-employee payee into an account. The
        override is an own act only: whether the account is tied to them is decided in `tied`, and an override is never
        knowledge by itself (`knowing=False`)."""
        out: list[Arrangement] = []
        overrides = [f for f in mine if f.kind == "overridden_by" and not f.details]
        if not overrides:
            return out
        for account in sorted(self.payments):
            for p in self.payments[account]:
                if not self.is_payment_fact(p) or not self.payee_of(p) or normalise(pid) in self.payment_records(p):
                    continue
                entries = set(self.entries_of(p) or p.entry_ids)
                docs = {p.document_id} | {d for e in entries for d in self.entry_docs.get(e, ())}
                done = [f for f in overrides if f.document_id in docs or set(f.entry_ids) & entries]
                if not done:
                    continue
                f = min(done, key=lambda x: (x.document_id, x.fact_id))
                thing = re.sub(r"\s*overridden by\s*$", "", f.label or "", flags=re.IGNORECASE).strip().lower() \
                    or "control"
                out.append(Arrangement(account, self.record_of(self.payee_of(p)), f,
                                       f"overrode the {thing} on the payment ({f.doc_kind} {f.document_id})", True,
                                       acts=[f], kind="override", knowing=False, entries=set(p.entry_ids)))
        return out

    def registry_links(self) -> list[Fact]:
        """Every owner/director fact (a registry's member or director rows, staff or not), listed once per index."""
        if "_registry_links" not in self.__dict__:
            self._registry_links = [x for xs in self.by_doc.values() for x in xs if x.kind in ("owner_of", "director")]
        return self._registry_links

    def entries_of(self, f: Fact) -> list[str]:
        """The entries a payment fact establishes. A bank-statement row belongs to the journal entry the row
        itself references; a row that references none establishes nothing (review 2, I4)."""
        if f.kind in ("bank_account", "bank_counterparty") and f.details:
            return [v.strip() for v in f.details.values() if v and _shape(v.strip()) in self.entry_shapes][:1]
        return list(f.entry_ids)

    def is_household(self, a: str, b: str) -> list[Fact]:
        """Facts showing persons a and b share a household: either lists the other as a household contact by
        exact name, or both personnel files give the same FULL home address."""
        out = []
        for x, y in ((a, b), (b, a)):
            names = self.record_names.get(normalise(y), set())
            out += [c for c in self.contacts.get(normalise(x), [])
                    if normalise(c.subject_name or c.details.get("Contact", "")) in names]
        if self.homes.get(normalise(a), set()) & self.homes.get(normalise(b), set()):
            out += [f for f in self.by_person.get(a, []) + self.by_person.get(b, []) if f.kind == "address"][:2]
        return out

    def has_personnel_record(self, pid: str) -> bool:
        """A held personnel record of this person: an established home address, household-contact row or the
        bank account on their own record (what can show or rule out a household link)."""
        key = normalise(pid)
        return key in self.homes or key in self.contacts

    def _own(self, pid: str, account: str, f: Fact) -> None:
        self.own.setdefault(pid, {}).setdefault(account, []).append(f)

    def is_staff(self, text: str | None) -> bool:
        if not text:
            return False
        cache = self.__dict__.setdefault("_is_staff", {})
        if text not in cache:
            cache[text] = _shape(text) in self.staff_shapes
        return cache[text]

    def account(self, text: str | None) -> str:
        """The first account-like token: letters and digits, not a staff ID or entry ID shape."""
        for token in TOKEN.findall(text or ""):
            if re.search(r"\d", token) and re.search(r"[A-Za-z]", token) and _shape(token) not in self.staff_shapes \
                    and _shape(token) not in self.entry_shapes:
                return normalise(token).replace(" ", "")
        return ""

    def payment_records(self, f: Fact) -> set[str]:
        """Who the payment is for: the payslip/claim employee, or the party named on the same document. Computed once
        per fact for the index's life (one build; task 44, speed)."""
        cache = self.__dict__.setdefault("_payment_records_cache", {})
        found = cache.get(id(f))
        if found is None or found[0] is not f:
            found = cache[id(f)] = (f, frozenset(self._payment_records(f)))
        return set(found[1])

    def _payment_records(self, f: Fact) -> set[str]:
        if resolved(f) and f.kind == "payee_account":
            return {normalise(f.person_id)}
        out = set()
        siblings = self.by_doc.get(f.document_id, [])
        if f.details:  # a table row: only the facts of the same row say who it pays
            siblings = [x for x in siblings if x.details == f.details]
        for x in siblings:
            if x.details.get("signatory_for"):
                continue  # a person who signed for a company is not the payee
            if x.kind in ("party", "beneficiary", "payee_name", "bank_counterparty"):
                out |= {normalise(v) for v in (x.value, x.subject_name, x.person_id if resolved(x) else None) if v}
        return out

    def payee_of(self, f: Fact) -> set[str]:
        """Who a payment pays (task 17): its beneficiary / payee name / statement counterparty when the document names
        one (a wire's 'To' party is the bank), else its party."""
        siblings = self.by_doc.get(f.document_id, [])
        if f.details:
            siblings = [x for x in siblings if x.details == f.details]
        named = {normalise(v) for x in siblings if x.kind in ("beneficiary", "payee_name", "bank_counterparty")
                 for v in (x.value, x.subject_name) if v}
        return {r for r in (named or self.payment_records(f)) if not self.is_staff(r)}

    def payments_for(self, account: str, record: str) -> list[Fact]:
        names = self.record_names.get(record, set()) | {record}
        return [f for f in self.payments.get(account, []) if self.payment_records(f) & names]

    def household(self, pid: str) -> tuple[set[str], set[str], list[Fact]]:
        contacts = self.contacts.get(normalise(pid), [])
        names = {normalise(f.subject_name or f.details.get("Contact", "")) for f in contacts} - {""}
        streets = {_street(f.details.get("Address")) for f in contacts} | self.homes.get(normalise(pid), set())
        return names, streets - {""}, contacts

    def household_members(self, pid: str) -> list[Fact]:
        """Task 49 (review 2): the person's household per their own personnel file: a spouse or partner, or a relative
        at the person's own full home address. An emergency contact, a friend, or a relative living elsewhere is not."""
        homes = self.homes.get(normalise(pid), set())
        out = []
        for c in self.contacts.get(normalise(pid), []):
            relation = c.details.get("Relationship") or c.value or ""
            street = _street(c.details.get("Address"))
            if PARTNER.search(relation) or (RELATIVE.search(relation) and street and street in homes):
                out.append(c)
        return out

    def household_owner_links(self, pid: str, names: set[str]) -> list[tuple[Fact, Fact]]:
        """Task 49 (review 2): (registry fact, household contact) where a household member of the person (see
        `household_members`) is a registry OWNER (member, shareholder; never an officer or director) of the party named
        by `names`, and the owner is not on staff themselves (a staff owner's interest is their own benefit, not the
        person's)."""
        staff_names = {normalise(p.name) for p in self.people.persons()} if self.people else set()
        members = {normalise(c.subject_name or c.details.get("Contact", "")): c for c in self.household_members(pid)}
        out = []
        for f in self.registry_links():
            owner = normalise(f.subject_name or "")
            if f.kind != "owner_of" or OFFICER_ROLE.search(f.value or "") or owner not in members or owner in staff_names:
                continue
            if established(f) and normalise(f.counterparty or "") in names and not resolved(f):
                out.append((f, members[owner]))
        return out

    def owner_identity_confirmed(self, link: Fact, contact: Fact, pid: str) -> bool:
        """Task 49 (review 2): a name-only registry owner is the household member only when a second attribute agrees:
        the registry row's address is the contact's address or the person's own full home address."""
        addresses = [v for k, v in link.details.items() if re.search(r"address|residen|domicile", k, re.IGNORECASE) and v]
        keys = {address_key(a) for a in addresses} - {None}
        mine = {address_key(contact.details.get("Address"))} | self.home_keys.get(normalise(pid), set())
        return bool(keys & (mine - {None}))

    def own_or_household(self, pid: str, account: str) -> tuple[list[Fact], str] | None:
        if account in self.own.get(pid, {}):
            return self.own[pid][account][:2], "established as their own account"
        names, streets, contacts = self.household(pid)
        for h in self.holders.get(account, []):
            if normalise(h.subject_name or "") in names:
                contact = next(c for c in contacts if normalise(c.subject_name or c.details.get("Contact", "")) ==
                               normalise(h.subject_name or ""))
                return [h, contact], f"held by {h.subject_name}, their household contact"
            if self.holder_streets.get(account, set()) & streets and self._same_units(pid, account, contacts):
                home = [x for x in self.by_person.get(pid, []) if x.kind == "address"] or contacts
                return [h, *home[:1]], f"held by {h.subject_name} at their own home address"
        return None

    def _same_units(self, pid: str, account: str, contacts: list[Fact]) -> bool:
        """A benefit link by address needs the same unit/apartment numbers too (task 17: two parties in one building are
        not one home); the household side (`is_household`) keeps comparing streets only."""
        own = [x.value for x in self.by_person.get(pid, []) if x.kind == "address" and not x.details]
        own += [c.details.get("Address", "") for c in contacts]
        held = [a.value for _, a in self._holder_addresses(account)]
        units = lambda t: tuple(sorted(m.group(1).casefold() for m in UNIT_MARK.finditer(t or "")))
        return any(_street(x) == _street(y) and units(x) == units(y) for x in held for y in own if x and y)

    def unresolved_holders(self, pid: str, account: str) -> list[Fact]:
        names, _, contacts = self.household(pid)
        if not contacts:
            return []
        return [h for h in self.holders.get(account, []) if not resolved(h) and normalise(h.subject_name or "") not in names]

    def resolve_id(self, text: str) -> str | None:
        """A requester written as a staff ID (by the learned staff ID shape). A bare name is never resolved here:
        name resolution belongs to the reader (R6)."""
        for token in re.findall(r"[A-Za-z0-9-]+", text or ""):
            if self.is_staff(token):
                return token
        return None

    def changes(self) -> list[tuple[Fact, "ChangeRow", str | None]]:
        """Every established change-log row by a resolved person, with the staff ID of a requester the row names."""
        if not hasattr(self, "_changes"):
            self._changes = []
            for f in [x for xs in self.by_person.values() for x in xs if x.kind == "changed_by"]:
                row = parse_change(f)
                self._changes.append((f, row, self.resolve_id(row.requester) if row.requester else None))
        return self._changes

    def own_act(self, pid: str, record: str, account: str, entries: set[str]) -> list[Fact]:
        """An established act of the person's own about this record or account (I5): their message, request,
        approval or change row naming the record or the account, or on one of its entries."""
        kinds = {"sent_message", "statement", "requested_by", "changed_by"}  # never a routine approval (review 3)
        out = []
        for f in self.by_person.get(pid, []):
            if f.kind not in kinds:
                continue
            if f.kind in ("sent_message", "statement"):  # task 44: only what the person instructs or asserts (task 23)
                said = own_assertions(f)
                if not said:
                    continue
                text = normalise(" ".join(said))
            else:
                text = normalise(" ".join([f.counterparty or "", f.value or "", f.quote, *f.details.values()]))
            if record in text or (account and account in text.replace(" ", "")):
                out.append(f)
        return out

    def arrangements(self, pid: str) -> list[Arrangement]:
        """Accounts this person put on someone's record or payment (R1; R10 for keyed payees). Computed once per
        person (the index is shared by every case)."""
        cache = self.__dict__.setdefault("_arrangement_cache", {})
        if pid not in cache:
            cache[pid] = self._arrangements(pid)
        return list(cache[pid])

    def _arrangements(self, pid: str) -> list[Arrangement]:
        out: list[Arrangement] = []
        for f, row, requester in self.changes():
            if f.person_id == pid and not requester:
                how = ("changed the record's bank account", "created the record that is paid into it")
                confirmed = True
            elif requester == pid:  # the clerk's note names this person; it needs an act of their own (I5)
                how = ("is named as requester of the bank change", "is named as requester of the record")
                confirmed = None
            else:
                continue
            record = normalise(row.record)
            account = self.account(row.new)
            if account and record:
                out.append(Arrangement(account, record, f, how[0], confirmed))
            if row.creation and record:
                for acc, payments in self.payments.items():
                    if any(record in self.payment_records(p) for p in payments):
                        out.append(Arrangement(acc, record, f, how[1], confirmed))
        for f in self.by_person.get(pid, []):
            if f.kind != "entered_by":
                continue
            # the account is the fact's own reference or, on a payment document ('Beneficiary account keyed manually
            # by', task 26), the beneficiary account the same document gives
            same_doc = [self.account(x.value) for x in self.by_doc.get(f.document_id, [])
                        if x.kind == "payee_account" and not x.details and not resolved(x)]
            for account in dict.fromkeys(a for a in [self.account(f.counterparty), *same_doc] if a in self.payments):
                for p in self.payments.get(account, []):
                    if set(p.entry_ids) & set(f.entry_ids):
                        for record in sorted(self.payment_records(p)):
                            out.append(Arrangement(account, record, f, "keyed the account on the payment", True))
        out += self.own_acts(pid)
        for arr in out:
            if arr.confirmed is None:
                entries = {e for p in self.payments_for(arr.account, arr.record) for e in self.entries_of(p)}
                acts = self.own_act(pid, arr.record, arr.account, entries)
                arr.confirmed = bool(acts)
                arr.acts = acts
        return out


# ---------------------------------------------------------------- mismatch interpretation (R2, R3, R7)


def material_floor(base: Decimal) -> Decimal:
    return max(MATERIAL_SHARE * abs(base), MATERIAL_MIN)


@dataclass
class Reading:
    facts: list[Fact]
    scheme: list[str]
    excess: Decimal | None = None
    receipt: Decimal | None = None
    claim_facts: list[Fact] = field(default_factory=list)
    note: str = ""


def scheme_entries(facts: list[Fact], entries: list[str], index: AccountIndex, pid: str = "",
                   own_claim: bool = False, any_kind: bool = False) -> list[str]:
    """R5: entries an established payment/claim/receipt fact ties to the mismatch. A change-log row is not a
    payment, and the person's own pay is never a scheme entry (their own claim is, when it is the contradicted one)."""
    out, own = [], set()
    for f in facts:
        if (not any_kind and f.kind not in PAYMENT_KINDS) or f.document_id in index.record_docs or is_change_row(f):
            continue
        if pid and not own_claim and normalise(pid) in index.payment_records(f) | (
                {normalise(f.person_id)} if resolved(f) and f.kind == "claimed_by" else set()):
            own |= set(index.entries_of(f))  # this entry is the person's own pay: never a scheme entry
            continue
        out += [e for e in index.entries_of(f) if e in entries]
    return [e for e in dict.fromkeys(out) if e not in own]


# task 44: cross-checks whose contradiction is the invoice line itself (no payment fact among the cited facts)
LINE_CHECKS = {"invoice_price_above_standard"}


def is_judgement(m: MismatchRef) -> bool:
    """A cross-check that marks its finding `judgement` (task 19b: split orders, one receipt on two claims, a price
    above standard without a tie, a count the movements do not support): a documented contradiction whose
    benefit and knowledge no document shows. At most a strong candidate for a human (task 26)."""
    return m.severity_components.get("route") == "judgement"


def read_mismatch(m: MismatchRef, pid: str, facts: dict[str, Fact], index: AccountIndex,
                  any_kind: bool = False) -> Reading | None:
    """The person's material, unexplained contradiction in this mismatch, or None (with a note)."""
    pc = m.components_for(pid)
    if not pc or m.explained or pc.get("explained") or float(pc.get("contradiction") or 0) <= 0:
        return None
    cited = [facts[i] for i in m.fact_ids if i in facts]
    est = [f for f in cited if established(f)]
    if not est:
        return None
    claims = [f for f in cited if f.kind == "claimed_by"]
    reading = Reading(facts=est, scheme=scheme_entries(est, m.entry_ids, index, pid, own_claim=bool(claims),
                                                       any_kind=any_kind or m.check in LINE_CHECKS))
    if claims and is_judgement(m):  # task 26: one receipt on two claims is no claim-above-receipt comparison
        own = {e for f in claims if established(f) and resolved(f) and f.person_id == pid for e in f.entry_ids}
        reading.scheme = [e for e in reading.scheme if e in own]
        return reading
    if claims:  # R3: claim versus receipt must be material
        claim_docs = {f.document_id for f in claims}
        claimed = [_amount(f.value) for f in est if f.kind == "amount" and f.document_id in claim_docs]
        receipt = [_amount(f.value) for f in est if f.kind == "amount" and f.document_id not in claim_docs
                   and not REPAY.search(f"{f.label or ''} {f.quote}")]
        claimed, receipt = sorted({x for x in claimed if x is not None}), sorted({x for x in receipt if x is not None})
        if not claimed or not receipt:
            return None
        if len(claimed) > 1 or len(receipt) > 1:  # I6: one claim line against its receipt, never the largest amounts
            reading.note = (f"ambiguous amounts: the mismatch cites claim amounts {[str(x) for x in claimed]} and receipt "
                            f"amounts {[str(x) for x in receipt]}; no single line pair to compare")
            reading.facts = []
            return reading
        excess = claimed[0] - receipt[0]
        floor = material_floor(receipt[0])
        if excess < floor:
            reading.note = (f"rounding: claimed {claimed[0]} against a receipt of {receipt[0]} ({excess} more) is "
                            f"below the materiality floor ({floor}); not a contradiction")
            reading.facts = []
            return reading
        reading.excess = excess
        reading.receipt = receipt[0]
        reading.claim_facts = [f for f in claims if resolved(f) and f.person_id == pid]
    return reading


@dataclass
class Repayment:
    certain: bool
    summary: str
    fact_ids: list[str]
    entry_ids: list[str]
    kind: str = "repayment"  # or "reversal"


def repayments(m: MismatchRef, reading: Reading, pid: str, facts: dict[str, Fact], index: AccountIndex,
               ledger_rows: list[dict], people: PeopleGraph | None) -> list[Repayment]:
    """Repayment or recovery of a contradicted claim in any form (review 2, I2): documents of any kind and ledger
    rows, tied to the person and the item, summed (instalments), compared with the excess within the materiality
    floor. A repayment-like item tied to the person that cannot be matched with certainty is returned uncertain."""
    if reading.excess is None:
        return []
    refs = {normalise(f.counterparty or "") for f in reading.claim_facts} - {""}
    claim_entries = set(reading.scheme)
    person = people.by_id(pid) if people else None
    full = {normalise(x) for x in (getattr(person, "name", ""), getattr(person, "employee_no", "")) if x}
    surname = normalise(getattr(person, "name", "").split()[-1]) if person and person.name else ""
    floor = material_floor(reading.excess)
    out: list[Repayment] = []
    tied_item, tied_person = [], []
    for f in index.repay_facts:
        doc_text = normalise(" ".join(x.quote + " " + (x.value or "") for x in index.by_doc.get(f.document_id, [])))
        on_item = bool(set(f.entry_ids) & claim_entries) or any(r and r in doc_text for r in refs)
        mine = resolved(f) and f.person_id == pid
        if on_item and (mine or not f.person_id):
            tied_item.append(f)
        elif mine:
            tied_person.append(f)
    paid = sum((abs(_amount(f.value) or Decimal(0)) for f in tied_item), Decimal(0))
    if tied_item and reading.excess - paid < floor:
        out.append(Repayment(True, f"repaid {paid} of the {reading.excess} overclaim "
                                   f"({', '.join(sorted({f.doc_kind + ' ' + f.document_id for f in tied_item}))})",
                             [f.fact_id for f in tied_item], sorted({e for f in tied_item for e in f.entry_ids})))
    elif tied_item or tied_person:
        found = tied_item + tied_person
        out.append(Repayment(False, f"a repayment-like item tied to {pid} cannot be matched with certainty "
                                    f"({', '.join(sorted({f.doc_kind + ' ' + f.document_id for f in found}))})",
                             [f.fact_id for f in found], sorted({e for f in found for e in f.entry_ids})))
    for row in ledger_rows:
        memo = normalise(str(row.get("memo", "")))
        amount = abs(_amount(row.get("amount")) or Decimal(0))
        if not REPAY.search(memo):
            continue
        certain_tie = any(r and r in memo for r in refs | full)
        loose_tie = bool(surname) and surname in memo.split()
        close = abs(reading.excess - amount) < floor
        if certain_tie and close:
            out.append(Repayment(True, f"ledger {row.get('entry_number')} '{row.get('memo')}' repays {amount}", [],
                                 [row.get("entry_number")]))
        elif certain_tie or loose_tie or amount == reading.excess:  # tied loosely, or only the amount matches: hold
            out.append(Repayment(False, f"ledger {row.get('entry_number')} '{row.get('memo')}' ({amount}) may repay "
                                        f"the {reading.excess} overclaim; it cannot be matched with certainty", [],
                                 [row.get("entry_number")]))
    return out


def _voided_rows(index: AccountIndex, ledger_rows: list[dict]) -> tuple[list[dict], str, list[int]]:
    """(the ledger rows whose memo voids, cancels or reverses something, their memos joined by newlines, each memo's
    start offset), once per set of rows (task 44, speed: `voided` ran this scan for every case). Cached on the index,
    which lives for one build; the key is the rows themselves (the same row objects, in the same order)."""
    key = (len(ledger_rows), id(ledger_rows[0]) if ledger_rows else 0, id(ledger_rows[-1]) if ledger_rows else 0)
    cache = index.__dict__.setdefault("_voided_cache", {})
    if key not in cache:
        rows = [row for row in ledger_rows if VOIDED.search(str(row.get("memo", "")))]
        memos = [str(row.get("memo", "")) for row in rows]
        starts, at = [], 0
        for memo in memos:
            starts.append(at)
            at += len(memo) + 1
        cache[key] = (rows, "\n".join(memos), starts)
    return cache[key]


def voided(entries: set[str], facts: dict[str, Fact], index: AccountIndex, ledger_rows: list[dict]) -> list[Repayment]:
    """A document or ledger row that voids, cancels, reverses or returns an entry of the scheme (I1)."""
    out = []
    for f in index.status_facts:
        if set(index.entries_of(f) or f.entry_ids) & entries:
            out.append(Repayment(True, f"{f.doc_kind} {f.document_id}: status {f.value}", [f.fact_id], list(f.entry_ids),
                                 "reversal"))
    wanted = sorted(e for e in entries if e)
    if not wanted or not ledger_rows:
        return out
    rows, text, starts = _voided_rows(index, ledger_rows)
    if any("\n" in e for e in wanted):  # never in an entry id; the plain scan keeps the rule exact if it were
        hit = [i for i, row in enumerate(rows) if any(e in str(row.get("memo", "")) for e in wanted)]
    else:  # a memo holds an entry id exactly when one search over the joined memos finds it inside that memo
        pattern = re.compile("|".join(re.escape(e) for e in wanted))
        hit = sorted({bisect.bisect_right(starts, m.start()) - 1 for m in pattern.finditer(text)})
    for i in hit:
        row = rows[i]
        memo = str(row.get("memo", ""))
        out.append(Repayment(True, f"ledger {row.get('entry_number')} '{memo}'", [], [row.get("entry_number")],
                             "reversal"))
    return out


def repetition_index(mismatches: list[MismatchRef], facts: dict[str, Fact], index: AccountIndex,
                     ledger_rows: list[dict] | None = None, people: PeopleGraph | None = None) -> dict:
    """(person, check) -> {distinct contradiction (its documents): scheme entries}, for material, unexplained,
    unrepaid contradictions by the person's own act (review 2, I2 and I3)."""
    out: dict[tuple[str, str], dict[frozenset, set[str]]] = {}
    for m in mismatches:
        if is_judgement(m):
            continue  # task 26: a judgement finding never gives knowledge, by repetition or otherwise
        for pid in sorted(set(m.persons) | set(m.person_components)):
            reading = read_mismatch(m, pid, facts, index)
            if not reading or not reading.facts or not reading.scheme:
                continue
            acts = [f for f in reading.facts if resolved(f) and f.person_id == pid and f.kind in ACT_KINDS]
            if reading.excess is not None and (reading.excess < REPEAT_SHARE * abs(reading.receipt or 0)
                                               or reading.excess < REPEAT_MIN_AMOUNT):
                continue  # below 10% / 10.00 an item repeats as tips and fees do: it needs told-and-maintained
            if not acts or repayments(m, reading, pid, facts, index, ledger_rows or [], people) \
                    or voided(set(reading.scheme), facts, index, ledger_rows or []):
                continue
            key = frozenset(f.document_id for f in reading.facts if f.kind in PAYMENT_KINDS)
            out.setdefault((pid, m.check), {}).setdefault(key, set()).update(reading.scheme)
    return out


# ---------------------------------------------------------------- components


def _comp(name: str, route: str, summary: str, facts: list[Fact], scheme) -> Component:
    facts = list({f.fact_id: f for f in facts}.values())
    return Component(name=name, route=route, summary=summary, fact_ids=[f.fact_id for f in facts],
                     document_ids=sorted({f.document_id for f in facts}), scheme_entry_ids=sorted(set(scheme)))


def components(case: "CaseFile", ctx: HypContext) -> tuple[list[Component], dict[str, str], list[str]]:
    """(components, scheme entry -> reason, gap notes)."""
    hyp, pid, idx = case.hypothesis, case.person_id, ctx.index
    who = case.person_name or pid
    hyp_entries = set(hyp.entry_ids) | {e for m in hyp.mismatches for e in m.entry_ids}
    out: list[Component] = []
    reasons: dict[str, str] = {}
    gaps: list[str] = []
    case.document_requests = []
    # R1 / R4a: third-party money routed by the person's own arrangement to their own or household account
    subject = normalise(hyp.subject_id or "")
    for arr in idx.arrangements(pid):
        if arr.record == normalise(pid):
            continue  # directing one's own pay or reimbursement anywhere is ordinary
        own_act = arr.kind != "change"  # task 17: an own act on a non-employee payee's payment, not a record change
        payments = [p for p in idx.payments_for(arr.account, arr.record) if normalise(pid) not in idx.payment_records(p)
                    and (not own_act or idx.is_payment_fact(p)) and (not arr.entries or set(p.entry_ids) & arr.entries)]
        paid = {e for p in payments for e in idx.entries_of(p)} - idx.own_pay_entries(pid, arr.account)
        scheme = sorted(paid if subject and subject == arr.record else paid & hyp_entries)
        if not scheme:
            continue
        household = idx.is_household(pid, arr.record)
        if household:
            gaps.append(f"conflict of interest: {who} {arr.how} for {arr.record}, a member of their own household "
                        f"({household[0].doc_kind} {household[0].document_id}); that is not a benefit from someone "
                        f"else's money")
            continue
        declared = idx.declared_household_business(pid, arr.record) if not idx.is_staff(arr.record) else None
        if declared:
            gaps.append(f"declared business: {arr.record} is the registered business of {declared[0]}, declared on the "
                        f"disclosures register (filed {declared[1].get('filed_on')}); {who} {arr.how}, but its money went "
                        f"to its owner, not routed to someone else")
            continue
        names = idx.record_names.get(arr.record, set()) | {arr.record}
        holder_is_payee = any((resolved(h) and normalise(h.person_id) == arr.record) or normalise(h.subject_name or "")
                              in names for h in idx.holders.get(arr.account, []))
        tied = idx.tied(pid, arr.account, arr.record) if not idx.is_staff(arr.record) else None
        if holder_is_payee and tied is None:
            if own_act:
                case.document_requests += [r for r in idx.tied_requests(pid, arr.account, arr.record)
                                           if r not in case.document_requests]
            continue  # the account belongs to the party being paid: their own money, not routed (C1)
        if own_act and tied is None:  # an own act alone, without the account tied to the person, is nothing (task 17)
            case.document_requests += [r for r in idx.tied_requests(pid, arr.account, arr.record)
                                       if r not in case.document_requests]
            continue
        mine = tied or idx.own_or_household(pid, arr.account)
        if mine is None:
            for h in idx.unresolved_holders(pid, arr.account):
                gaps.append(f"holder name unresolved: {h.doc_kind} {h.document_id} names '{h.subject_name}' as holder of "
                            f"{arr.account}; it matches no household contact of {who} exactly")
            continue
        own_facts, how = mine
        for p in payments:
            for e in sorted(set(p.entry_ids) & set(scheme)):
                reasons.setdefault(e, f"{p.doc_kind} {p.document_id} pays {arr.account} for {arr.record}")
        pay = [p for p in payments if set(idx.entries_of(p)) & set(scheme)]
        out.append(_comp("contradiction", "routed_account", f"payments owed to {arr.record} went to account {arr.account}, "
                         f"{how} ({who})", pay[:3] + own_facts, scheme))
        record_pid = next((k for k in idx.by_person if normalise(k) == arr.record), arr.record)
        missing_files = [x for x in (pid, record_pid) if not idx.has_personnel_record(x)]
        if idx.is_staff(arr.record) and missing_files:
            # an employee payee: both personnel files must be held to rule out a household link (review 3, C1)
            for subject in missing_files:
                case.document_requests.append({"kind": "personnel_file", "subject_person": subject,
                                               "reason": f"rule out a household link between {pid} and {record_pid} "
                                                         f"before {arr.account} counts as routed"})
            gaps.append(f"missing document: the personnel file(s) of {', '.join(missing_files)} to rule out a household link; "
                        f"until one is held the routing to {arr.account} is not self-dealing")
            out.append(_comp("own_benefit", "arranged_routing", f"{who} {arr.how} ({arr.fact.doc_kind} "
                             f"{arr.fact.document_id}); the account is {how} (household link not yet ruled out)",
                             [arr.fact, *own_facts, *pay[:1]], scheme))
            continue
        if not arr.confirmed:  # only the clerk's note names this person: at most a strong candidate (I5)
            out.append(_comp("own_benefit", "requested_routing", f"a change log by {arr.fact.subject_name} says {who} "
                             f"requested it ({arr.fact.doc_kind} {arr.fact.document_id}); the account is {how}; no "
                             f"established act of {who}'s own confirms the request", [arr.fact, *own_facts, *pay[:1]],
                             scheme))
            gaps.append(f"requester unconfirmed: an established message, request or approval of {who}'s own for the change that "
                        f"{arr.fact.subject_name} recorded as made at their request")
            continue
        out.append(_comp("own_benefit", "arranged_routing", f"{who} {arr.how} ({arr.fact.doc_kind} {arr.fact.document_id}); "
                         f"the account is {how}", [arr.fact, *arr.acts, *own_facts, *pay[:1]], scheme))
        if arr.knowing:  # an own act that keeps goods flowing is not knowing by itself (task 17)
            out.append(_comp("knowledge", "self_dealing", f"{who} personally routed {arr.record}'s money to an account "
                             f"{how}; that cannot be done unknowingly", [arr.fact, *arr.acts], scheme))
    # R7: contradictions and knowledge the cross-checks assign to this person
    for m in ctx.mismatches:
        reading = read_mismatch(m, pid, ctx.facts, idx, any_kind=hyp.no_cash)
        pc = m.components_for(pid) or {}
        if reading and reading.note:
            gaps.append(reading.note)
        scheme = reading.scheme if reading and reading.facts else []
        if reading and reading.facts and scheme:
            for e in scheme:
                reasons.setdefault(e, f"{m.check}: {m.description[:120]}")
            out.append(_comp("contradiction", m.check, m.description, reading.facts, scheme))
            if reading.claim_facts and reading.excess is not None:
                out.append(_comp("own_benefit", "own_claim", f"{who}'s own claim exceeds its receipt by {reading.excess}",
                                 reading.claim_facts + [f for f in reading.facts if f.kind == "amount"], scheme))
            distinct = ctx.repetition.get((pid, m.check), {})
            mine_here = frozenset(f.document_id for f in reading.facts if f.kind in PAYMENT_KINDS)
            if len(distinct) >= REPEAT_MIN and mine_here in distinct:
                entries = sorted({e for es in distinct.values() for e in es})
                for key, es in sorted(distinct.items(), key=lambda kv: sorted(kv[0])):
                    for e in sorted(es):
                        reasons.setdefault(e, f"{m.check}: the same contradiction on documents {', '.join(sorted(key))}")
                out.append(_comp("knowledge", "repetition", f"the same material contradiction ({m.check}) by {who}'s own "
                                 f"act {len(distinct)} times, on distinct documents ({len(entries)} scheme entries)",
                                 reading.facts, scheme))
        if pc.get("knowledge") and not m.explained:
            said = [ctx.facts[i] for i in m.fact_ids if i in ctx.facts and ctx.facts[i].kind in MESSAGE_KINDS
                    and resolved(ctx.facts[i]) and ctx.facts[i].person_id == pid]
            told = [ctx.facts[i] for i in m.fact_ids if i in ctx.facts and ctx.facts[i].kind in MESSAGE_KINDS
                    and established(ctx.facts[i]) and ctx.facts[i].person_id != pid]
            tie = scheme or scheme_entries([ctx.facts[i] for i in m.fact_ids if i in ctx.facts and
                                            established(ctx.facts[i])], m.entry_ids, idx, pid)
            if said:
                out.append(_comp("knowledge", "told_or_asserted", f"the cross-check shows {who} was told or asserted "
                                 f"something the documents contradict: \"{said[0].quote}\"", told[:1] + said[:1], tie))
    for m in ctx.mismatches:  # task 17: the document the cross-check says would decide the link for this person
        for r in m.document_requests:
            if r.get("for_person") == pid:
                req = {k: v for k, v in r.items() if k != "for_person"}
                if req not in case.document_requests:
                    case.document_requests.append(req)
    # R1: ownership of the counterparty without a dated disclosure before the first payment
    owner = next((r for r in case.roles if r.role == "owner_or_director"), None)
    if owner:
        from auditclue.gate_counters import timely_disclosure

        if not timely_disclosure(case, ctx):
            facts = [ctx.facts[i] for i in owner.fact_ids if i in ctx.facts and resolved(ctx.facts[i])]
            tie = sorted({e for c in out if c.name == "contradiction" for e in c.scheme_entry_ids})
            if facts:
                out.append(_comp("own_benefit", "ownership", f"{who} owns or directs {hyp.subject_name or hyp.subject_id} "
                                 f"with no dated disclosure filed before the first payment", facts, tie))
    elif hyp.subject_id or hyp.subject_name:
        # task 44: the same for a member of the person's household (a household contact on their own personnel file,
        # by exact name) who owns or directs the counterparty, with no timely disclosure (field guide: "the registry
        # names her as the supplier's only member ... she declared no interest")
        from auditclue.gate_counters import timely_disclosure

        names = {normalise(x) for x in (hyp.subject_id, hyp.subject_name) if x}
        names |= idx.party_names(idx.record_of(names)) if names else set()
        links = idx.household_owner_links(pid, names)
        declared = idx.declared_household_business(pid, idx.record_of(names)) if names else None
        if links and not timely_disclosure(case, ctx) and not declared:
            link, contact = links[0]
            tie = sorted({e for c in out if c.name == "contradiction" for e in c.scheme_entry_ids})
            relation = contact.details.get("Relationship") or contact.value or "household member"
            out.append(_comp("own_benefit", "household_ownership", f"{who}'s {relation} {link.subject_name} is "
                             f"{link.kind.replace('_of', '')} of {hyp.subject_name or hyp.subject_id} ({link.doc_kind} "
                             f"{link.document_id}), with no dated disclosure filed before the first payment",
                             [link, contact], tie))
    if hyp.no_cash:
        out += route_b(case, ctx, out, reasons)
    unique, seen_keys = [], set()
    for c in out:
        key = (c.name, c.route, tuple(c.scheme_entry_ids), tuple(c.document_ids))
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(c)
    return unique, reasons, list(dict.fromkeys(gaps))


# ---------------------------------------------------------------- route B (no monetary benefit)

ACT_EVIDENCE = {"sent_message", "statement", "requested_by", "approved_by", "overridden_by", "released_by", "changed_by"}
SIGNED_KINDS = {"approved_by", "received_by", "released_by", "counted_by"}
SIGNED = re.compile(r"\bsign|accepted|unterschr", re.IGNORECASE)


def _persons(value) -> set[str]:
    """The persons a target is tied to; one who only administers it (approves, prepares the statement) never is."""
    return {p if isinstance(p, str) else _get(p, "person_id", "") for p in (value or [])
            if isinstance(p, str) or _get(p, "role", "") != "administers"} - {""}


def _metric_material(reported, without) -> bool:
    """B1 floor against the metric: the entries move it by at least MATERIAL_SHARE of the reported value."""
    if reported is None or without is None:
        return True  # nothing to compare: the motive module decided
    try:
        return abs(float(reported) - float(without)) >= float(MATERIAL_SHARE) * abs(float(reported))
    except (TypeError, ValueError, OverflowError):
        return True


def _targets(ctx: HypContext, hyp, entries: set[str]):
    """(summary, ref, persons, would_miss) for each target tied to this hypothesis: Task 16's MotiveLink (its
    `missed_without`, for a lead of the hypothesis) joined to its Motive, or a plain MotiveLike object."""
    by_id = {_get(m, "motive_id"): m for m in ctx.motives}
    linked = set()
    lead_entries = {lr.lead_id: set(lr.entry_ids) for lr in hyp.leads}
    for link in ctx.motive_links:
        if _get(link, "lead_id") not in set(hyp.lead_ids) or not lead_entries.get(_get(link, "lead_id"), set()) & entries:
            continue  # the link must concern a lead that holds the contradicted entries
        motive = by_id.get(_get(link, "motive_id"))
        if motive is None:
            continue
        linked.add(_get(link, "motive_id"))
        summary = f"{_get(motive, 'kind', '')} {_get(motive, 'metric', '')} ({_get(motive, 'period', '')})".strip()
        ref = f"{_get(motive, 'source_path', '')} {_get(motive, 'location', '')}; {_get(link, 'reasoning', '')}".strip()
        material = _metric_material(_get(link, "reported"), _get(link, "reported_without"))
        yield summary, ref, _persons(_get(motive, "persons")), bool(_get(link, "missed_without", False)) and material
    for t in ctx.motives:
        if _get(t, "motive_id") in linked or _get(t, "would_miss") is None:
            continue  # a Motive without a computed link to this hypothesis says nothing about these entries
        t_leads = set(_get(t, "lead_ids", []) or []) & set(hyp.lead_ids)
        if not (any(lead_entries.get(lid, set()) & entries for lid in t_leads) or set(_get(t, "entry_ids", []) or []) & entries):
            continue
        summary = _get(t, "summary", "") or f"{_get(t, 'metric', 'target')} {_get(t, 'threshold', '')} ({_get(t, 'period', '')})"
        material = _metric_material(_get(t, "reported"), _get(t, "reported_without"))
        yield summary, _get(t, "ref", {}), _persons(_get(t, "persons")), bool(_get(t, "would_miss")) and material


def route_b(case: "CaseFile", ctx: HypContext, found: list[Component], reasons: dict[str, str]) -> list[Component]:
    """B2 target motive, B3 own decision and `held_true_document` knowledge (B1 and the other knowledge routes come
    from the cross-checks in `components`)."""
    hyp, pid, idx = case.hypothesis, case.person_id, ctx.index
    who = case.person_name or pid
    out: list[Component] = []
    contra = [c for c in found if c.name == "contradiction"]
    tie = sorted({e for c in contra for e in c.scheme_entry_ids})
    entries = set(tie)  # B2 and B3 must concern the contradicted entries themselves (review 3)
    contra_docs = {d for c in contra for d in c.document_ids}
    # B2: a documented target the contradicted entries were needed to reach, tied to this person
    for summary, ref, persons, would_miss in _targets(ctx, hyp, entries):
        if pid not in persons:
            continue
        if not would_miss:
            reasons.setdefault("_motive_note", f"target {summary}: the threshold is met without these entries too "
                                               f"(a narrow pass or headroom used is not a motive finding)")
            continue
        out.append(Component(name="motive", route="target_motive", scheme_entry_ids=tie,
                             summary=f"{who} certifies, is measured by or paid on {summary}; without the contradicted "
                                     f"entries the threshold would have been missed ({ref})"))
    for f in case.motive_facts:  # a caller-flagged statement is shown, but it is not a target finding
        if established(f):
            out.append(_comp("motive", "motive_fact", f"stated motive: \"{f.quote}\"", [f], []))
    # B3: the person's own act on the booking (never the Preparer field)
    acts = []
    for f in idx.by_person.get(pid, []):
        if f.kind not in ACT_EVIDENCE or not set(f.entry_ids) & entries:
            continue
        if f.document_id in contra_docs and f.kind not in ("sent_message", "statement"):
            continue  # a signature on the document showing the true state is knowledge, not the booking act
        if f.kind in ("sent_message", "statement") and not any(instructions.instructs(x, booking=True)
                                                                 for x in own_assertions(f)):
            continue  # task 44: the instruction must be the person's own words (own_assertions, task 23)
        acts.append(f)
    if acts and tie:
        kinds = {"sent_message": "a verbatim instruction", "statement": "a verbatim instruction",
                 "changed_by": "their own manual journal per the change history", "requested_by": "their own request",
                 "approved_by": "their approval of the entry", "overridden_by": "their override of the entry",
                 "released_by": "their release of the entry"}
        out.append(_comp("decision", "own_act", f"{who} made or instructed the booking: {kinds[acts[0].kind]} "
                         f"({acts[0].doc_kind} {acts[0].document_id}: \"{acts[0].quote}\")", acts[:3], tie))
    # task 49: knowledge by repetition, route A's REPEAT_MIN rule for a statement finding: the contradicted booking made or
    # instructed by the person's own act on REPEAT_MIN distinct entries, each act on its own document (an instruction
    # per journal, an own journal per change history, an override, a release; an approval only of their own entry)
    per_entry: dict[str, set[str]] = {}
    for f in acts:
        for e in set(f.entry_ids) & entries:
            who_prepared = ctx.entry_people.get(e)
            if f.kind in ("approved_by", "requested_by") and not (who_prepared and who_prepared.preparer_id == pid):
                continue
            per_entry.setdefault(e, set()).add(f.document_id)
    if len(per_entry) >= REPEAT_MIN and len({frozenset(v) for v in per_entry.values()}) >= REPEAT_MIN:
        facts = [f for f in acts if set(f.entry_ids) & set(per_entry)]
        out.append(_comp("knowledge", "repetition", f"{who} made or instructed the contradicted booking by their own act "
                         f"on {len(per_entry)} entries, each on its own document", facts[:REPEAT_MIN], sorted(per_entry)))
    # B3 knowledge: the document they held at the time shows the true state (they signed it). Task 26: never a
    # document of a judgement finding (a count sheet they signed is the disputed record, not the true state)
    judged = {m.check for m in ctx.mismatches if is_judgement(m)}
    true_docs = {d for c in contra if c.route not in judged for d in c.document_ids}
    message_docs = {f.document_id for f in idx.by_person.get(pid, []) if f.kind in ("sent_message", "statement")}
    signed = [f for f in idx.by_person.get(pid, []) if f.kind in SIGNED_KINDS and f.document_id in true_docs - message_docs
              and (f.kind in ("received_by", "counted_by") or SIGNED.search(f"{f.label or ''} {f.quote}"))]
    if signed and tie:
        out.append(_comp("knowledge", "held_true_document", f"{who} signed the document that shows the true state "
                         f"({signed[0].doc_kind} {signed[0].document_id}: \"{signed[0].quote}\")", signed[:1], tie))
    return out


# ---------------------------------------------------------------- the gate and status


CORE = ("contradiction", "own_benefit", "knowledge")
EXPLAINS_CONTRADICTION = {"explained", "repayment", "reversal", "hr_action", "stores_present"}
APPROVER_ONLY = "approver only: needs a document showing interest or benefit"


def _held(c: Component, received: set[str]) -> bool:
    return bool(set(c.document_ids) & received)


def present(case: "CaseFile") -> set[str]:
    """Component names backed by a document in our PBC log and tied to scheme entries. A route-B target motive
    comes from the free records, not from a PBC document; a caller-flagged motive statement never counts."""
    received = set(case.received)
    out = {c.name for c in case.components if c.name != "motive" and _held(c, received) and c.scheme_entry_ids}
    if any(c.name == "motive" and c.route == "target_motive" and c.scheme_entry_ids for c in case.components):
        out.add("motive")
    return out


def route_a_complete(have: set[str]) -> bool:
    return set(CORE) <= have


ROUTE_B = ("contradiction", "motive", "decision", "knowledge")


def unanswered(case: "CaseFile") -> list:
    return [c for c in case.counter if not case.answers.get(c.counter_id, "").strip() and not c.answered_by]


def gate(case: "CaseFile") -> tuple[bool, list[str]]:
    """(ready, reasons). Reasons name every missing component and unanswered counter-fact."""
    hyp = case.hypothesis
    have = present(case)
    reasons: list[str] = []
    names = case.role_names()
    if hyp.no_cash and not route_a_complete(have):
        texts = {"contradiction": "no established document contradicts the booking in substance on a scheme entry "
                                  "(explained or reversed items are not contradictions)",
                 "motive": "no documented target (covenant, bonus or incentive plan, budget) that these entries were "
                           "needed to reach, which this person certifies, is measured by or is paid on (a narrow pass "
                           "alone is not a motive)",
                 "decision": "no document shows this person made or instructed the booking (a verbatim instruction, "
                             "their own manual journal, their approval or override of the entry; the Preparer field "
                             "never counts)",
                 "knowledge": "no cross-check showing they were told and maintained it, no repetition on "
                              f"{REPEAT_MIN} scheme entries, and no document they signed showing the true state"}
        for name in ROUTE_B:
            if name not in have:
                reasons.append(f"missing {name}: {texts[name]}")
        if not [r for r in reasons if r.startswith("missing")]:
            docs = {d for c in case.components if c.name in ROUTE_B and c.name != "motive" for d in c.document_ids
                    if d in case.received}
            if len(docs) < 2:
                reasons.append("the components rest on a single document; at least two are needed")
            if ROUTE_B_MAX_STATUS != "ready":
                reasons.append(f"route B is capped at {ROUTE_B_MAX_STATUS} until a statement-scheme cross-check "
                               f"exists and has been reviewed")
    else:
        if "contradiction" not in have:
            reasons.append("missing contradiction: no established document contradicts the booking about money, account "
                           "or record for this person on a scheme entry (explained items, rounding-size differences and "
                           "empty logs are not contradictions)")
        if "own_benefit" not in have:
            reasons.append("missing own benefit: no established fact shows money owed to someone else routed by this "
                           "person's own arrangement to their own or household account, a material overclaim of their "
                           "own, or an undisclosed ownership of the counterparty")
        if "knowledge" not in have:
            reasons.append("missing knowledge: no self-dealing arrangement, no cross-check showing they were told and "
                           f"maintained it, and no material contradiction by their own act on {REPEAT_MIN} scheme entries")
        if not [r for r in reasons if r.startswith("missing")]:
            core = [c for c in case.components if c.name in CORE and _held(c, set(case.received))]
            if len({d for c in core for d in c.document_ids if d in case.received}) < 2:
                reasons.append("the components rest on a single document; at least two are needed")
        if names and names <= {"preparer"}:
            reasons.append("preparer only: keying an entry never supports an accusation on its own")
        elif "approver" in names and hyp.control_violation and "own_benefit" not in have:
            reasons.append(APPROVER_ONLY)
    for counter in unanswered(case):
        label = "clearing counter-fact" if counter.clears else "unanswered counter-fact"
        reasons.append(f"{label} {counter.counter_id} ({counter.kind}): {counter.question}")
    return (not reasons, reasons)


def judged_contradiction(case: "CaseFile") -> bool:
    """Task 26: a held contradiction of a `judgement` cross-check (split orders, one receipt on two claims, ...) that
    names this person as its candidate (their own order or claim), resting on at least two held documents. It can make
    a case a strong candidate, never ready: such a check never gives benefit or knowledge."""
    checks = {m.check for m in case.hypothesis.mismatches if is_judgement(m) and case.person_id in m.persons
              and not m.explained and not m.severity_components.get("unresolved")}
    received = set(case.received)
    comps = [c for c in case.components if c.name == "contradiction" and c.route in checks and c.scheme_entry_ids
             and _held(c, received)]
    return len({d for c in comps for d in c.document_ids if d in received}) >= 2


ROUTING_CHECKS = {"payee_account_held_by_other", "payee_account_vs_master", "bank_change_before_payment"}
NO_BENEFIT_CHECK = "benefit (human decision): "


def own_routing_without_benefit(case: "CaseFile", have: set[str], structural: list[str]) -> str | None:
    """Task 77: route A with a routing contradiction (money paid to an account held by someone else) established by
    the person's own act and knowledge by the same contradiction repeated by their own act (the repetition rule only
    counts contradictions with the person's own act among the facts), but no own benefit. Only a strong candidate for a
    human: returns the reviewer's note, or None. A preparer-only or approver-only person never qualifies."""
    if case.hypothesis.no_cash or "own_benefit" in have or not {"contradiction", "knowledge"} <= have:
        return None
    if any(r.startswith("preparer only") or r == APPROVER_ONLY for r in structural):
        return None
    received = set(case.received)
    routing = [c for c in case.components if c.name == "contradiction" and c.route in ROUTING_CHECKS
               and c.scheme_entry_ids and _held(c, received)]
    repeated = [c for c in case.components if c.name == "knowledge" and c.route == "repetition"
                and c.scheme_entry_ids and _held(c, received)]
    pair = next((r for r in routing for k in repeated if set(k.fact_ids) == set(r.fact_ids)), None)
    if pair is None:
        return None
    by_id = {f.fact_id: f for f in case.component_facts}
    holders = sorted({by_id[i].subject_name for i in pair.fact_ids if i in by_id
                      and by_id[i].kind == "account_holder" and by_id[i].subject_name})
    holder = ", ".join(holders) or "someone other than the payee"
    who = case.person_name or case.person_id
    staff = ", who is not on the staff list" if "not on the staff list" in (pair.summary or "") else ""
    return (f"money went to an account held by {holder}{staff}; no document held ties {holder} to {who} or to "
            f"{who}'s documented household, and no document shows {who}'s own benefit: a human must decide")


def refresh(case: "CaseFile") -> "CaseFile":
    """Re-evaluate status, reasons, knowledge gaps and the not-to-blame sentence."""
    from auditclue.gate_evidence import not_to_blame

    ready, reasons = gate(case)
    have = present(case)
    open_counters = unanswered(case)
    structural = [r for r in reasons if not r.startswith(("clearing counter-fact", "unanswered counter-fact"))]
    case.gaps = [g for g in case.gaps if not g.startswith(("knowledge:", "motive:", NO_BENEFIT_CHECK))]
    case.open_checks = [c for c in case.open_checks if not c.startswith(NO_BENEFIT_CHECK)]
    case.scheme_entry_ids = sorted({e for c in case.components if c.name in CORE for e in c.scheme_entry_ids})
    hyp_entries = list(dict.fromkeys(case.hypothesis.entry_ids + [e for m in case.hypothesis.mismatches
                                                                 for e in m.entry_ids + m.context_entry_ids]))
    # related entries share the subject and pattern but no document ties them: NEVER cite them in an accusation
    case.related_entry_ids = [e for e in hyp_entries if e not in case.scheme_entry_ids]
    if ready:
        case.status = "ready"
    elif any(c.clears and c.kind in EXPLAINS_CONTRADICTION for c in open_counters):
        case.status = "cleared"  # R2: a repaid, reversed or explained item contributes nothing
    elif case.hypothesis.no_cash and not route_a_complete(have) and set(ROUTE_B) <= have \
            and ROUTE_B_MAX_STATUS != "ready" and not any(c.kind == "llm_explanation" for c in open_counters) \
            and not [r for r in structural if not r.startswith("route B is capped")]:
        case.status = ROUTE_B_MAX_STATUS  # all of B1, B2, B3, but route B is capped (review 3)
    elif ((route_a_complete(have) or (case.hypothesis.no_cash and set(ROUTE_B) <= have)) and not structural) \
            or any(c.kind == "llm_explanation" for c in open_counters):
        case.status = "held"
    elif any(c.clears and "contradiction" not in have for c in open_counters):
        case.status = "cleared"  # an explanation of ownership or authority never clears a documented contradiction
    elif case.hypothesis.no_cash and {"contradiction", "decision", "knowledge"} <= have:
        case.status = "strong_candidate"  # route B without a documented target: shown, never auto-ready
        case.gaps.append("motive: a documented target (covenant, bonus or incentive plan, budget) that these entries "
                         "were needed to reach, tied to this person")
    elif case.hypothesis.no_cash and {"contradiction", "decision", "motive"} <= have:
        case.status = "strong_candidate"  # task 26: route B with the target and the act, knowledge for a human
        case.gaps.append("knowledge: a message showing the person was told the true state and kept the booking, the "
                         "same contradiction by their own act on three entries, or a document they signed showing it")
    elif {"contradiction", "own_benefit"} <= have:
        case.status = "strong_candidate"
        entries = ", ".join(case.scheme_entry_ids[:3])
        case.gaps.append(f"knowledge: a cross-check of correspondence for {entries} showing {case.person_name or case.person_id} "
                         f"was told and maintained it, or the same material contradiction by their own act on "
                         f"{REPEAT_MIN} scheme entries")
    elif note := own_routing_without_benefit(case, have, structural):
        case.status = "strong_candidate"  # task 77: never ready, never automatic; benefit is the human's call
        case.gaps.append(NO_BENEFIT_CHECK + note)
        case.open_checks.append(NO_BENEFIT_CHECK + note)
    elif judged_contradiction(case):
        case.status = "strong_candidate"  # task 26: a judgement finding by the person's own act, for a human only
        case.gaps.append("judgement: the documents show the contradiction and the person's own act; no document shows "
                         "a personal gain or that they knew, so only an auditor can decide")
    else:
        case.status = "open"
    case.reasons = reasons
    case.not_to_blame = not_to_blame(case)
    return case


def answer_counter(case: "CaseFile", counter_id: str, text: str) -> "CaseFile":
    """An auditor's answer to one counter-fact. Only an auditor calls this; the LLM never does."""
    if counter_id not in {c.counter_id for c in case.counter}:
        raise KeyError(f"no counter-fact {counter_id} on this case")
    if not text or not text.strip():
        raise ValueError("an answer must say why the counter-fact does not apply")
    case.answers[counter_id] = text.strip()
    return refresh(case)


class InnocentExplanations(BaseModel):
    explanations: list[str] = Field(default_factory=list)


COUNTER_PROMPT = """You are checking an audit case for innocent explanations before anyone is accused.
Below are statements quoted from company documents, each with its document kind.
List innocent explanations that are consistent with ALL of these documents (for example a normal
business process, a delegation, a correction, a declared interest). Use only what the quotes allow;
do not invent facts. Return an empty list if there is no innocent explanation consistent with them."""


def counter_check(case: "CaseFile", llm) -> list[str]:
    """Ask the LLM for innocent explanations; each becomes a counter-fact needing an auditor's answer and
    holds the case. It can only hold a case back. With llm=None nothing happens. LLM errors propagate."""
    from auditclue.gate_counters import CounterFact

    if llm is None:
        return []
    cited = {i for c in case.components for i in c.fact_ids}
    facts = [f for f in case.supporting + case.motive_facts] + [f for f in case.component_facts if f.fact_id in cited]
    lines = list(dict.fromkeys(f"- [{f.doc_kind}] {f.quote}" for f in facts))
    result = llm.extract([COUNTER_PROMPT, "\n".join(lines) or "(no documents)"], InnocentExplanations)
    found = list(dict.fromkeys(t.strip() for t in getattr(result, "explanations", []) if t and t.strip()))
    existing = {c.counter_id for c in case.counter}
    for text in found:
        cid = _cid("llm", case.person_id, case.hypothesis_id, text)
        if cid not in existing:
            case.counter.append(CounterFact(counter_id=cid, kind="llm_explanation",
                                            question=f"Possible innocent explanation: {text}"))
    refresh(case)
    if found and case.status == "ready":  # defensive: an explanation never leaves a case ready
        case.status = "held"
    return found


def assess(case: "CaseFile", ctx: HypContext, received: set[str]) -> "CaseFile":
    """Compute components, scheme entries and counter-facts from the hypothesis context, then the status."""
    from auditclue.gate_counters import counters, open_checks

    case.components, case.scheme_entry_reasons, notes = components(case, ctx)
    cited = dict.fromkeys(i for c in case.components for i in c.fact_ids)  # first citation order (not a set)
    case.component_facts = [ctx.facts[i] for i in cited if i in ctx.facts]
    case.received = sorted(set(case.received) | ({d for c in case.components for d in c.document_ids} & received))
    case.gaps = list(dict.fromkeys(case.gaps + notes))
    case.scheme_entry_ids = sorted({e for c in case.components if c.name in CORE for e in c.scheme_entry_ids})
    case.counter = counters(case, ctx)  # after the scheme entries are known (review 2, I1)
    case.open_checks = open_checks(case, ctx)
    case.scheme_entry_reasons = dict(sorted(case.scheme_entry_reasons.items()))
    return refresh(case)


__all__ = ["APPROVER_ONLY", "MATERIAL_MIN", "MATERIAL_SHARE", "REPEAT_MIN", "AccountIndex", "Component", "HypContext",
           "MismatchRef", "answer_counter", "assess", "counter_check", "gate", "parse_change", "present", "read_mismatch",
           "refresh", "repetition_index"]
