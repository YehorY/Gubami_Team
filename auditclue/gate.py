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

Counter-facts live in `auditclue.gate_counters`, evidence and not-to-blame in `auditclue.gate_evidence`.
"""

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.people import PeopleGraph, normalise
from auditclue.roles import EntryPeople, established, resolved

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

# --- materiality (R3): a claim above its receipt counts only when the excess reaches both ----------
MATERIAL_SHARE = Decimal("0.02")  # 2% of the receipt
MATERIAL_MIN = Decimal("1.00")  # 1.00 in the ledger currency
REPEAT_MIN = 3  # R4c: distinct scheme entries with the same material contradiction

ACT_KINDS = {"claimed_by", "entered_by", "changed_by", "requested_by", "received_by", "prepared_by",
             "overridden_by", "onboarded_by", "released_by"}
PAYMENT_KINDS = {"payee_account", "claimed_by", "received_by", "bank_account", "beneficiary", "payee_name", "amount"}
RECORD_DOC_KINDS = {"changed_by", "household_contact", "owner_of", "director", "onboarded_by"}
MESSAGE_KINDS = {"statement", "sent_message", "received_message"}
REPAY = re.compile(r"repa(y|id|yment)|refund|revers|void|credit(ed)? (note|back)|returned|r[uü]ckzahl", re.IGNORECASE)
CREATION = re.compile(r"\b(creat\w*|added|new record|onboard\w*|angelegt|erstellt|cr[eé]{2}\w*|hired)\b", re.IGNORECASE)
REQUEST_OF = re.compile(r"request(?:ed)? (?:of|by)\s+(?P<who>.+)$", re.IGNORECASE)
OLD_WORDS = ("old", "previous", "before", "from", "alt", "ancien", "vorher", "prior", "was")
NEW_WORDS = ("new", "current", "after", "to", "neu", "nouveau", "now", "is")
RECORD_WORDS = ("record", "object", "datensatz", "entity", "objekt")
ACTION_WORDS = ("action", "operation", "aktion", "change type", "event")
META_WORDS = ("changed", "user", "geaendert", "geändert", "field", "feld", "attribute", "at", "time", "date", "request")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{4,}[A-Za-z0-9]")


class MismatchRef(BaseModel):
    """What the gate reads from `auditclue.crosschecks.base.Mismatch` (built against 79e5523; read defensively)."""

    check: str
    entry_ids: list[str] = Field(default_factory=list)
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

    @classmethod
    def of(cls, m) -> "MismatchRef":
        if isinstance(m, MismatchRef):
            return m
        get = lambda name, default: getattr(m, name, None) or default
        return cls(check=m.check, entry_ids=list(get("entry_ids", [])), document_ids=list(get("document_ids", [])),
                   fact_ids=list(get("fact_ids", [])), persons=list(get("persons", [])),
                   person_roles=dict(get("person_roles", {})), context_persons=list(get("context_persons", [])),
                   names=list(get("names", [])), counterparties=list(get("counterparties", [])),
                   description=get("description", ""), innocent_checks=list(get("innocent_checks", [])),
                   severity_hint=float(get("severity_hint", 0.0)),
                   severity_components=dict(get("severity_components", {})),
                   person_components=dict(get("person_components", {})))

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
    ledger_rows: list[dict] = field(default_factory=list)


def _cid(*parts) -> str:
    return "C-" + hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def _amount(text) -> Decimal | None:
    try:
        value = Decimal(str(text).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


def _street(text: str | None) -> str:
    return normalise((text or "").split(";")[0])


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


def is_change_row(f: Fact) -> bool:
    """A change-log row (old/new value columns, or a value labelled new/old/previous) is never a payment (R5)."""
    keys = list(f.details)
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


class AccountIndex:
    """Accounts, holders, payments, households and arrangements over every established fact."""

    def __init__(self, facts: list[Fact], people: PeopleGraph | None = None):
        self.people = people
        facts = [f for f in facts if established(f)]
        self.staff_shapes = {_shape(p.person_id) for p in people.persons()} if people else set()
        self.staff_shapes |= {_shape(f.person_id) for f in facts if resolved(f)}
        self.entry_shapes = {_shape(e) for f in facts for e in f.entry_ids}
        record_docs = self.record_docs = {f.document_id for f in facts if f.kind in RECORD_DOC_KINDS}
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

    def _own(self, pid: str, account: str, f: Fact) -> None:
        self.own.setdefault(pid, {}).setdefault(account, []).append(f)

    def is_staff(self, text: str | None) -> bool:
        return bool(text) and _shape(text) in self.staff_shapes

    def account(self, text: str | None) -> str:
        """The first account-like token: letters and digits, not a staff ID or entry ID shape."""
        for token in TOKEN.findall(text or ""):
            if re.search(r"\d", token) and re.search(r"[A-Za-z]", token) and _shape(token) not in self.staff_shapes \
                    and _shape(token) not in self.entry_shapes:
                return normalise(token).replace(" ", "")
        return ""

    def payment_records(self, f: Fact) -> set[str]:
        """Who the payment is for: the payslip/claim employee, or the party named on the same document."""
        if resolved(f) and f.kind == "payee_account":
            return {normalise(f.person_id)}
        out = set()
        siblings = self.by_doc.get(f.document_id, [])
        if f.details:  # a table row: only the facts of the same row say who it pays
            siblings = [x for x in siblings if x.details == f.details]
        for x in siblings:
            if x.kind in ("party", "beneficiary", "payee_name", "bank_counterparty"):
                out |= {normalise(v) for v in (x.value, x.subject_name, x.person_id if resolved(x) else None) if v}
        return out

    def payments_for(self, account: str, record: str) -> list[Fact]:
        names = self.record_names.get(record, set()) | {record}
        return [f for f in self.payments.get(account, []) if self.payment_records(f) & names]

    def household(self, pid: str) -> tuple[set[str], set[str], list[Fact]]:
        contacts = self.contacts.get(normalise(pid), [])
        names = {normalise(f.subject_name or f.details.get("Contact", "")) for f in contacts} - {""}
        streets = {_street(f.details.get("Address")) for f in contacts} | self.homes.get(normalise(pid), set())
        return names, streets - {""}, contacts

    def own_or_household(self, pid: str, account: str) -> tuple[list[Fact], str] | None:
        if account in self.own.get(pid, {}):
            return self.own[pid][account][:2], "established as their own account"
        names, streets, contacts = self.household(pid)
        for h in self.holders.get(account, []):
            if normalise(h.subject_name or "") in names:
                contact = next(c for c in contacts if normalise(c.subject_name or c.details.get("Contact", "")) ==
                               normalise(h.subject_name or ""))
                return [h, contact], f"held by {h.subject_name}, their household contact"
            if self.holder_streets.get(account, set()) & streets:
                home = [x for x in self.by_person.get(pid, []) if x.kind == "address"] or contacts
                return [h, *home[:1]], f"held by {h.subject_name} at their own home address"
        return None

    def unresolved_holders(self, pid: str, account: str) -> list[Fact]:
        names, _, contacts = self.household(pid)
        if not contacts:
            return []
        return [h for h in self.holders.get(account, []) if not resolved(h) and normalise(h.subject_name or "") not in names]

    def resolve_name(self, text: str) -> str | None:
        """A requester written as an ID (by the staff ID shape) or as an exact staff name."""
        for token in re.findall(r"[A-Za-z0-9-]+", text):
            if self.is_staff(token):
                return token
        if self.people is not None:
            person = self.people.by_name(re.sub(r"\s*\(.*\)\s*$", "", text))
            return person.person_id if person else None
        return None

    def changes(self) -> list[tuple[Fact, "ChangeRow", str | None]]:
        """Every established change-log row by a resolved person, with who arranged it (the requester when
        the row says it was made at someone's request)."""
        if not hasattr(self, "_changes"):
            self._changes = []
            for f in [x for xs in self.by_person.values() for x in xs if x.kind == "changed_by"]:
                row = parse_change(f)
                self._changes.append((f, row, self.resolve_name(row.requester) if row.requester else f.person_id))
        return self._changes

    def arrangements(self, pid: str) -> list[Arrangement]:
        """Accounts this person put on someone's record or payment (R1; R10 for keyed payees)."""
        out: list[Arrangement] = []
        rows = [(f, row) for f, row, arranger in self.changes() if arranger == pid]
        for f, row in rows:
            record = normalise(row.record)
            account = self.account(row.new)
            if account and record:
                out.append(Arrangement(account, record, f, "changed the record's bank account"))
            if row.creation and record:
                for acc, payments in self.payments.items():
                    if any(record in self.payment_records(p) for p in payments):
                        out.append(Arrangement(acc, record, f, "created the record that is paid into it"))
        for f in self.by_person.get(pid, []):
            if f.kind == "entered_by" and self.account(f.counterparty):
                account = self.account(f.counterparty)
                for p in self.payments.get(account, []):
                    if set(p.entry_ids) & set(f.entry_ids):
                        for record in self.payment_records(p):
                            out.append(Arrangement(account, record, f, "keyed the account on the payment"))
        return out


# ---------------------------------------------------------------- mismatch interpretation (R2, R3, R7)


@dataclass
class Reading:
    facts: list[Fact]
    scheme: list[str]
    excess: Decimal | None = None
    claim_facts: list[Fact] = field(default_factory=list)
    note: str = ""


def scheme_entries(facts: list[Fact], entries: list[str], index: AccountIndex, pid: str = "",
                   own_claim: bool = False) -> list[str]:
    """R5: entries an established payment/claim/receipt fact ties to the mismatch. A change-log row is not a
    payment, and the person's own pay is never a scheme entry (their own claim is, when it is the contradicted one)."""
    out, own = [], set()
    for f in facts:
        if f.kind not in PAYMENT_KINDS or f.document_id in index.record_docs or is_change_row(f):
            continue
        if pid and not own_claim and normalise(pid) in index.payment_records(f) | (
                {normalise(f.person_id)} if resolved(f) and f.kind == "claimed_by" else set()):
            own |= set(f.entry_ids)  # this entry is the person's own pay: never a scheme entry
            continue
        out += [e for e in f.entry_ids if e in entries]
    return [e for e in dict.fromkeys(out) if e not in own]


def read_mismatch(m: MismatchRef, pid: str, facts: dict[str, Fact], index: AccountIndex) -> Reading | None:
    """The person's material, unexplained contradiction in this mismatch, or None (with a note)."""
    pc = m.components_for(pid)
    if not pc or m.explained or pc.get("explained") or float(pc.get("contradiction") or 0) <= 0:
        return None
    cited = [facts[i] for i in m.fact_ids if i in facts]
    est = [f for f in cited if established(f)]
    if not est:
        return None
    claims = [f for f in cited if f.kind == "claimed_by"]
    reading = Reading(facts=est, scheme=scheme_entries(est, m.entry_ids, index, pid, own_claim=bool(claims)))
    if claims:  # R3: claim versus receipt must be material
        claim_docs = {f.document_id for f in claims}
        claimed = [_amount(f.value) for f in est if f.kind == "amount" and f.document_id in claim_docs]
        receipt = [_amount(f.value) for f in est if f.kind == "amount" and f.document_id not in claim_docs
                   and not REPAY.search(f"{f.label or ''} {f.quote}")]
        claimed, receipt = [x for x in claimed if x is not None], [x for x in receipt if x is not None]
        if not claimed or not receipt:
            return None
        excess = max(claimed) - max(receipt)
        floor = max(MATERIAL_SHARE * max(receipt), MATERIAL_MIN)
        if excess < floor:
            reading.note = (f"rounding: claimed {max(claimed)} against a receipt of {max(receipt)} ({excess} more) is "
                            f"below the materiality floor ({floor}); not a contradiction")
            reading.facts = []
            return reading
        reading.excess = excess
        reading.claim_facts = [f for f in claims if resolved(f) and f.person_id == pid]
    return reading


def repetition_index(mismatches: list[MismatchRef], facts: dict[str, Fact], index: AccountIndex) -> dict:
    """(person, check) -> scheme entries of material, unexplained contradictions by the person's own act."""
    out: dict[tuple[str, str], set[str]] = {}
    for m in mismatches:
        for pid in set(m.persons) | set(m.person_components):
            reading = read_mismatch(m, pid, facts, index)
            if not reading or not reading.facts:
                continue
            acts = [f for f in reading.facts if resolved(f) and f.person_id == pid and f.kind in ACT_KINDS]
            if acts:
                out.setdefault((pid, m.check), set()).update(reading.scheme)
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
    # R1 / R4a: third-party money routed by the person's own arrangement to their own or household account
    for arr in idx.arrangements(pid):
        if arr.record == normalise(pid):
            continue  # directing one's own pay or reimbursement anywhere is ordinary
        payments = [p for p in idx.payments_for(arr.account, arr.record) if normalise(pid) not in idx.payment_records(p)]
        scheme = sorted({e for p in payments for e in p.entry_ids} & hyp_entries)
        if not scheme:
            continue
        mine = idx.own_or_household(pid, arr.account)
        if mine is None:
            for h in idx.unresolved_holders(pid, arr.account):
                gaps.append(f"holder name unresolved: {h.doc_kind} {h.document_id} names '{h.subject_name}' as holder of "
                            f"{arr.account}; it matches no household contact of {who} exactly")
            continue
        own_facts, how = mine
        for p in payments:
            for e in set(p.entry_ids) & set(scheme):
                reasons.setdefault(e, f"{p.doc_kind} {p.document_id} pays {arr.account} for {arr.record}")
        pay = [p for p in payments if set(p.entry_ids) & set(scheme)]
        out.append(_comp("contradiction", "routed_account", f"payments owed to {arr.record} went to account {arr.account}, "
                         f"{how} ({who})", pay[:3] + own_facts, scheme))
        out.append(_comp("own_benefit", "arranged_routing", f"{who} {arr.how} ({arr.fact.doc_kind} {arr.fact.document_id}); "
                         f"the account is {how}", [arr.fact, *own_facts, *pay[:1]], scheme))
        out.append(_comp("knowledge", "self_dealing", f"{who} personally routed {arr.record}'s money to an account "
                         f"{how}; that cannot be done unknowingly", [arr.fact], scheme))
    # R7: contradictions and knowledge the cross-checks assign to this person
    for m in ctx.mismatches:
        reading = read_mismatch(m, pid, ctx.facts, idx)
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
            seen = ctx.repetition.get((pid, m.check), set())
            if len(seen) >= REPEAT_MIN:
                out.append(_comp("knowledge", "repetition", f"the same material contradiction ({m.check}) by {who}'s own "
                                 f"act on {len(seen)} scheme entries", reading.facts, sorted(seen)))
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
    # no cash benefit: motive + decision (never more than strong_candidate)
    if hyp.no_cash:
        motives = [f for f in case.motive_facts if established(f)]
        decisions = [ctx.facts[i] for r in case.roles if r.role in ("requester", "instructed") for i in r.fact_ids
                     if i in ctx.facts and resolved(ctx.facts[i]) and set(ctx.facts[i].entry_ids) & set(hyp.entry_ids)]
        if motives:
            out.append(_comp("motive", "motive", f"motive: \"{motives[0].quote}\"", motives, []))
        if decisions:
            out.append(_comp("decision", "decision", f"decided or instructed the booking: \"{decisions[0].quote}\"",
                             decisions, decisions[0].entry_ids))
    unique, seen_keys = [], set()
    for c in out:
        key = (c.name, c.route, tuple(c.scheme_entry_ids), tuple(c.document_ids))
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(c)
    return unique, reasons, list(dict.fromkeys(gaps))


# ---------------------------------------------------------------- the gate and status


CORE = ("contradiction", "own_benefit", "knowledge")
EXPLAINS_CONTRADICTION = {"explained", "repayment", "reversal", "hr_action", "stores_present"}
APPROVER_ONLY = "approver only: needs a document showing interest or benefit"


def _held(c: Component, received: set[str]) -> bool:
    return bool(set(c.document_ids) & received)


def present(case: "CaseFile") -> set[str]:
    """Component names backed by a document in our PBC log and tied to scheme entries."""
    received = set(case.received)
    return {c.name for c in case.components if _held(c, received) and (c.scheme_entry_ids or c.name == "motive")}


def unanswered(case: "CaseFile") -> list:
    return [c for c in case.counter if not case.answers.get(c.counter_id, "").strip() and not c.answered_by]


def gate(case: "CaseFile") -> tuple[bool, list[str]]:
    """(ready, reasons). Reasons name every missing component and unanswered counter-fact."""
    hyp = case.hypothesis
    have = present(case)
    reasons: list[str] = []
    names = case.role_names()
    if hyp.no_cash:
        reasons.append("no cash benefit in this scheme: a motive and a decision document make it a strong candidate "
                       "at most, never ready, until a real case validates the rule")
        for name, text in (("motive", "no motive fact (board papers, loan covenants, incentive statements)"),
                           ("decision", "no document shows the person decided or instructed the booking")):
            if name not in have:
                reasons.append(f"missing {name}: {text}")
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


def refresh(case: "CaseFile") -> "CaseFile":
    """Re-evaluate status, reasons, knowledge gaps and the not-to-blame sentence."""
    from auditclue.gate_evidence import not_to_blame

    ready, reasons = gate(case)
    have = present(case)
    open_counters = unanswered(case)
    structural = [r for r in reasons if not r.startswith(("clearing counter-fact", "unanswered counter-fact"))]
    case.gaps = [g for g in case.gaps if not g.startswith("knowledge:")]
    case.scheme_entry_ids = sorted({e for c in case.components if c.name in CORE for e in c.scheme_entry_ids})
    hyp_entries = list(dict.fromkeys(case.hypothesis.entry_ids + [e for m in case.hypothesis.mismatches
                                                                 for e in m.entry_ids]))
    case.related_entry_ids = [e for e in hyp_entries if e not in case.scheme_entry_ids]
    if ready:
        case.status = "ready"
    elif any(c.clears and c.kind in EXPLAINS_CONTRADICTION for c in open_counters):
        case.status = "cleared"  # R2: a repaid, reversed or explained item contributes nothing
    elif set(CORE) <= have and not structural and not case.hypothesis.no_cash or any(c.kind == "llm_explanation" for c in open_counters):
        case.status = "held"
    elif any(c.clears and "contradiction" not in have for c in open_counters):
        case.status = "cleared"  # an explanation of ownership or authority never clears a documented contradiction
    elif case.hypothesis.no_cash:
        case.status = "strong_candidate" if {"motive", "decision"} <= have else "open"
    elif {"contradiction", "own_benefit"} <= have:
        case.status = "strong_candidate"
        entries = ", ".join(case.scheme_entry_ids[:3])
        case.gaps.append(f"knowledge: a cross-check of correspondence for {entries} showing {case.person_name or case.person_id} "
                         f"was told and maintained it, or the same material contradiction by their own act on "
                         f"{REPEAT_MIN} scheme entries")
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
    cited = {i for c in case.components for i in c.fact_ids}
    case.component_facts = [ctx.facts[i] for i in cited if i in ctx.facts]
    case.received = sorted(set(case.received) | ({d for c in case.components for d in c.document_ids} & received))
    case.gaps = list(dict.fromkeys(case.gaps + notes))
    case.counter = counters(case, ctx)
    case.open_checks = open_checks(case, ctx)
    case.scheme_entry_reasons = {e: r for e, r in case.scheme_entry_reasons.items()}
    return refresh(case)


__all__ = ["APPROVER_ONLY", "MATERIAL_MIN", "MATERIAL_SHARE", "REPEAT_MIN", "AccountIndex", "Component", "HypContext",
           "MismatchRef", "answer_counter", "assess", "counter_check", "gate", "parse_change", "present", "read_mismatch",
           "refresh", "repetition_index"]
