"""Who did what on one hypothesis: fine-grained roles derived from facts, ledger and records.

A role never judges anyone by itself; it says what a document, ledger line or register row shows
about one person and one hypothesis, with the IDs that establish it. Since revision 1 the gate
(`auditclue/gate.py`) no longer reads role strength: roles are the `acted` narrative, the contract
roles and evidence display. Strength still follows the team playbook (§4) for display:

- very strong: owner_or_director of the counterparty; account_holder / payee of an account paid by
  the entries when the person is shown not to be the rightful payee (the entries pay a known
  counterparty, or a payslip/claim of another person routes the money to them; never assumed);
- strong: receiver when the stores records hold no matching entry; pressed_for_payment (urgency,
  or chasing when something will be paid) when the person also has another documented tie to the
  purchase; undeclared_interest (owning/directing the counterparty or sharing its bank account,
  proven by a document, and no matching row in the disclosures register);
- medium: requester, onboarder, changed_master_data, instructed; receiver when no stores record is
  held; pressed_for_payment with no other tie (chasing payment is part of an accounts-payable job);
  account_holder / payee when the person is, or may be, the rightful payee;
- weak: approver, receiver confirmed by an independent stores record;
- none: preparer (keying is never responsibility), declared_interest (a counter).

Only facts naming a staff member by a confirmed ID or exact staff name (`resolved`) create roles.
A role-relevant fact with an unresolved name becomes a gap: it can never support anyone.
"""

import operator
import re
from dataclasses import dataclass

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.instructions import instructions_in
from auditclue.people import PeopleGraph, normalise, ref_id

ID_SHAPE = re.compile(r"^[A-Za-z]+-[\w.-]*\d[\w.-]*$")  # a party id ("supplier-00123"), not a name

VERY_STRONG, STRONG, MEDIUM, WEAK, NONE = "very_strong", "strong", "medium", "weak", "none"
RANK = {VERY_STRONG: 4, STRONG: 3, MEDIUM: 2, WEAK: 1, NONE: 0}

ROLE_NAMES = (
    "requester", "receiver", "approver", "preparer", "onboarder", "changed_master_data",
    "owner_or_director", "account_holder", "payee", "pressed_for_payment", "undeclared_interest",
    "declared_interest", "instructed", "overrode",
)
# Roles that are a documented tie to the purchase (used to qualify pressed_for_payment).
TIES = {"requester", "receiver", "onboarder", "changed_master_data", "owner_or_director",
        "account_holder", "payee", "undeclared_interest"}

KIND_ROLE = {
    "requested_by": "requester",
    "received_by": "receiver",
    "approved_by": "approver",
    "prepared_by": "preparer",
    "approval_recorded_by": "preparer",  # recording someone else's approval is keying
    "onboarded_by": "onboarder",
    "changed_by": "changed_master_data",
    "entered_by": "changed_master_data",
    "overridden_by": "overrode",
}
PAYEE_KINDS = {"payee_name", "beneficiary", "claimed_by"}
MESSAGE_KINDS = {"statement", "sent_message"}
RECEIPT_KINDS = {"received_by", "logged_by", "counted_by"}

# Urgency, or chasing when something will be paid; a routine "please process final pay" is not pressing.
PRESSING = re.compile(r"\b(prioriti[sz]\w*|urgent\w*|asap|quick\w*|faster|immediately|today|chas\w+|hurry|expedit\w*)\b"
                      r"|\bwhen\b.{0,60}\b(paid|pay|payment)\b", re.IGNORECASE)
# An instruction to book something is read by the shared grammar (task 49, `auditclue.instructions`, bookkeeping acts):
# a verb "in passing" (R12) never counts, only one heading a clause in the imperative or a modal request.
STORES_DOC = re.compile(r"stock|stores|warehouse|inventory", re.IGNORECASE)


class Role(BaseModel):
    role: str
    strength: str
    fact_ids: list[str] = Field(default_factory=list)
    entry_ids: list[str] = Field(default_factory=list)  # ledger entries (preparer / approver)
    registry_refs: list[dict] = Field(default_factory=list)  # {"file", "row", "note"}
    note: str = ""


@dataclass(frozen=True)
class EntryPeople:
    """Who keyed and approved one ledger entry, and its posting date (ISO)."""

    preparer_id: str = ""
    approver_id: str = ""
    posting_date: str = ""


def matches_subject(text: str | None, subject_id: str, subject_name: str) -> bool:
    """True when `text` names the hypothesis subject by id, by exact name, or as "Name (id)"."""
    if not text or not (subject_id or subject_name):
        return False
    norm = normalise(text)
    if subject_id and (norm == normalise(subject_id) or ref_id(text) == subject_id):
        return True
    return bool(subject_name) and (norm == normalise(subject_name)
                                   or normalise(re.sub(r"\s*\([^()]*\)\s*$", "", text)) == normalise(subject_name))


def related_facts(entry_ids: list[str], subject_id: str, subject_name: str, facts: list[Fact]) -> list[Fact]:
    """Facts of any document returned for a hypothesis entry, plus facts naming the subject. The fact list is indexed
    once (per list object) and reused for every hypothesis: same result, in the same order, as checking every fact."""
    index = _RelatedIndex.of(facts)
    return index.related(entry_ids, subject_id, subject_name)


class _RelatedIndex:
    """Entry -> fact positions of their documents, and counterparty forms -> fact positions, for `related_facts`."""

    _last: "_RelatedIndex | None" = None

    def __init__(self, facts: list[Fact]):
        self.facts, self.snapshot = facts, list(facts)  # the snapshot keeps the indexed fact objects alive
        doc_positions: dict[str, list[int]] = {}
        self.entry_docs: dict[str, set[str]] = {}
        self.exact: dict[str, list[int]] = {}  # normalise(counterparty) -> positions
        self.ref: dict[str, list[int]] = {}  # ref_id(counterparty) -> positions
        self.bare: dict[str, list[int]] = {}  # normalise(counterparty without a trailing "(...)") -> positions
        for i, f in enumerate(facts):
            doc_positions.setdefault(f.document_id, []).append(i)
            for e in f.entry_ids:
                self.entry_docs.setdefault(e, set()).add(f.document_id)
            text = f.counterparty
            if text:
                self.exact.setdefault(normalise(text), []).append(i)
                rid = ref_id(text)
                if rid:
                    self.ref.setdefault(rid, []).append(i)
                self.bare.setdefault(normalise(re.sub(r"\s*\([^()]*\)\s*$", "", text)), []).append(i)
        self.doc_positions = doc_positions

    @classmethod
    def of(cls, facts: list[Fact]) -> "_RelatedIndex":
        last = cls._last
        # reused only for the very same list holding the very same fact objects (a list changed in place is re-indexed)
        if last is None or last.facts is not facts or len(last.snapshot) != len(facts) \
                or not all(map(operator.is_, last.snapshot, facts)):  # task 45: the same test, element by element in C
            cls._last = last = cls(facts)
        return last

    def related(self, entry_ids, subject_id: str, subject_name: str) -> list[Fact]:
        positions: set[int] = set()
        for e in set(entry_ids):
            for doc in self.entry_docs.get(e, ()):
                positions.update(self.doc_positions[doc])
        if subject_id or subject_name:  # the same tests as `matches_subject`
            if subject_id:
                positions.update(self.exact.get(normalise(subject_id), ()))
                positions.update(self.ref.get(subject_id, ()))
            if subject_name:
                positions.update(self.exact.get(normalise(subject_name), ()))
                positions.update(self.bare.get(normalise(subject_name), ()))
        return [self.facts[i] for i in sorted(positions)]


def established(fact: Fact) -> bool:
    """The reader is sure of the fact: not flagged for review, and its quote was checked."""
    return not getattr(fact, "needs_review", False) and not getattr(fact, "unverified_quote", False)


def resolved(fact: Fact) -> bool:
    """An established fact naming a staff member by a confirmed ID or an exact staff name. Newer readers
    keep an ID the staff list does not confirm (`id_unknown`, `id_name_mismatch`); that never counts."""
    return established(fact) and bool(fact.person_id) and fact.resolution in ("id", "name")


def acct(text: str | None) -> str:
    """An account number normalised for comparison."""
    return normalise(text or "").replace(" ", "")


_acct = acct


def _mentions(fact: Fact, ref: str) -> bool:
    ref = normalise(ref)
    texts = [fact.quote, fact.counterparty or "", fact.value or "", *fact.details.values()]
    return any(re.search(rf"(?<![\w-]){re.escape(ref)}(?![\w-])", normalise(t)) for t in texts if t)


@dataclass
class RoleResult:
    roles: dict[str, list[Role]]
    facts: dict[str, Fact]
    gaps: list[str]


def derive_roles(entry_ids: list[str], subject_id: str, subject_kind: str, subject_name: str,
                 related: list[Fact], people: PeopleGraph,
                 entry_people: dict[str, EntryPeople] | None = None) -> RoleResult:
    entries = set(entry_ids)
    pending = sum(1 for f in related if not established(f))
    related = [f for f in related if established(f)]
    by_id = {f.fact_id: f for f in related}
    found: dict[tuple[str, str], Role] = {}
    gaps: list[str] = []

    def add(pid: str, role: str, strength: str = NONE, fact: Fact | None = None, entry: str | None = None,
            registry: dict | None = None, note: str = "") -> Role:
        item = found.setdefault((pid, role), Role(role=role, strength=strength, note=note))
        if fact is not None and fact.fact_id not in item.fact_ids:
            item.fact_ids.append(fact.fact_id)
        if entry and entry not in item.entry_ids:
            item.entry_ids.append(entry)
        if registry is not None:
            item.registry_refs.append(registry)
        return item

    def unresolved(fact: Fact, what: str) -> None:
        if fact.subject_name and not matches_subject(fact.subject_name, subject_id, subject_name):
            gaps.append(f"{fact.doc_kind} {fact.document_id} names '{fact.subject_name}' as {what}, but the "
                        f"name does not match one person on the staff list exactly, so it supports no one")

    # accounts paid by the entries, and the counterparty's own bank accounts
    paid = {_acct(f.value): f for f in related if f.kind == "payee_account" and entries & set(f.entry_ids) and f.value}
    subject_accounts = {_acct(f.value) for f in related if f.kind == "bank_account" and f.value
                        and matches_subject(f.counterparty, subject_id, subject_name)}

    # people whose own payslip / claim the entries paid (the document's employee)
    intended = {f.person_id for f in paid.values() if f.person_id}

    def wrongful(pid: str, account: str | None = None) -> bool:
        """Shown NOT to be the rightful payee; unknown -> False (never assumed)."""
        if subject_kind == "employee" and subject_id == pid:
            return False
        if account and account in paid and paid[account].person_id:
            return paid[account].person_id != pid
        if intended:
            return pid not in intended
        return bool(subject_id) and subject_kind != "unknown"

    for f in related:
        pid = f.person_id if resolved(f) else None
        if f.kind in KIND_ROLE:
            if pid:
                add(pid, KIND_ROLE[f.kind], fact=f)
            elif f.kind in ("requested_by", "received_by", "onboarded_by"):
                unresolved(f, KIND_ROLE[f.kind])
        elif f.kind in ("owner_of", "director") and matches_subject(f.counterparty, subject_id, subject_name):
            if pid:
                add(pid, "owner_or_director", VERY_STRONG, f)
            else:
                unresolved(f, f"{'owner' if f.kind == 'owner_of' else 'director'} of {f.counterparty}")
        elif f.kind == "account_holder" and _acct(f.counterparty) in (paid.keys() | subject_accounts):
            account = _acct(f.counterparty)
            if pid:
                fair = not wrongful(pid, account)
                note = "shares the counterparty's bank account" if account in subject_accounts else \
                    "holds an account the entries paid"
                add(pid, "account_holder", MEDIUM if fair else VERY_STRONG, f, note=note)
                if account in paid:
                    add(pid, "account_holder", fact=paid[account])
            else:
                unresolved(f, f"holder of account {f.counterparty}")
        elif f.kind in PAYEE_KINDS and pid:
            fair = f.kind == "claimed_by" or not wrongful(pid)
            add(pid, "payee", MEDIUM if fair else VERY_STRONG, f)
        elif f.kind in MESSAGE_KINDS and pid:
            text = f"{f.quote} {f.value or ''}"
            if PRESSING.search(text):
                add(pid, "pressed_for_payment", fact=f)
            if instructions_in(text, booking=True):
                add(pid, "instructed", MEDIUM, f)
        elif f.kind == "declared_interest" and pid and matches_subject(f.counterparty, subject_id, subject_name):
            add(pid, "declared_interest", fact=f)

    for entry in entry_ids:
        who = (entry_people or {}).get(entry)
        if who is None:
            continue
        if who.preparer_id:
            add(who.preparer_id, "preparer", entry=entry)
        if who.approver_id:
            add(who.approver_id, "approver", entry=entry)

    if subject_id or subject_name:
        for index, row in enumerate(people.disclosures, start=1):
            pid = ref_id(row.get("employee", ""))
            supplier_id = (row.get("supplier_id") or "").strip()
            # task 44: by name unless the row and the hypothesis carry two different party ids
            other_id = bool(supplier_id.strip("-") and ID_SHAPE.match(subject_id or "") and supplier_id != subject_id)
            if pid and ((subject_id and supplier_id == subject_id)
                        or (not other_id and matches_subject(row.get("supplier"), "", subject_name))):
                add(pid, "declared_interest", registry={"file": "disclosures", "row": index, "note": row.get("nature", ""),
                                                        "filed_on": row.get("filed_on", "")})

    persons = {pid for pid, _ in found}
    for pid in persons:
        declared = (pid, "declared_interest") in found
        # an interest in the counterparty: owning/directing it, or sharing its bank account
        # (merely receiving money is benefit, not an interest a disclosures register would hold)
        interest = [r for (who, _), r in found.items() if who == pid and r.strength == VERY_STRONG and (
            r.role == "owner_or_director" or (r.role == "account_holder" and r.note.startswith("shares")))]
        if interest and not declared:
            if not people.disclosures:
                gaps.append("no disclosures register is loaded, so an undeclared interest cannot be shown")
                continue
            role = add(pid, "undeclared_interest", STRONG, registry={
                "file": "disclosures", "row": None, "note": f"no declaration by {pid} naming {subject_name or subject_id}"})
            for item in interest:
                for fid in item.fact_ids:
                    if fid not in role.fact_ids:
                        role.fact_ids.append(fid)

    for (pid, name), role in found.items():
        if name == "approver":
            role.strength = WEAK
        elif name == "receiver":
            role.strength, role.note = _receipt_strength(role, by_id, related)
        elif name in ("requester", "onboarder", "changed_master_data"):
            role.strength = MEDIUM
        elif name == "pressed_for_payment":
            tied = any((pid, t) in found for t in TIES)
            role.strength = STRONG if tied else MEDIUM
            role.note = "" if tied else "asked about payment, but no document ties them to the purchase"

    roles: dict[str, list[Role]] = {}
    for (pid, _), role in found.items():
        roles.setdefault(pid, []).append(role)
    for items in roles.values():
        items.sort(key=lambda r: (-RANK[r.strength], ROLE_NAMES.index(r.role)))
    if pending:
        gaps.append(f"{pending} related fact(s) are not established (needs review or unverified quote) and were not used")
    return RoleResult(roles, by_id, list(dict.fromkeys(gaps)))


def _receipt_strength(role: Role, by_id: dict[str, Fact], related: list[Fact]) -> tuple[str, str]:
    """strong when a stores record is held and none of it mentions the received order; weak when an
    independent record confirms the receipt; medium (with a note) when no stores record is held."""
    receipts = [by_id[f] for f in role.fact_ids]
    refs = {r.counterparty or r.value for r in receipts} - {None, ""}
    own_docs = {r.document_id for r in receipts}
    others = [f for f in related if f.document_id not in own_docs]
    stores = [f for f in others if STORES_DOC.search(f.doc_kind)]
    confirming = [f for f in others if (f in stores or f.kind in RECEIPT_KINDS) and any(_mentions(f, r) for r in refs)]
    if confirming:
        return WEAK, f"receipt confirmed by {confirming[0].doc_kind} {confirming[0].document_id}"
    if stores and refs:
        doc = stores[0]
        return STRONG, f"{doc.doc_kind} {doc.document_id} holds no entry for {', '.join(sorted(refs))}"
    return MEDIUM, "no independent stores record is held to confirm the receipt"
