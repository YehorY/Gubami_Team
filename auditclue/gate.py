"""The accusation gate: evidence components, counter-facts and the status of one case file.

Ground truth from the practice oracle (seven answers) set these rules. Passive receipt, conduct
without interest, a knowing-looking act against a control, self-approval under a delegation and
threshold structuring are not responsibility. A confirmed culprit shows three things, each backed
by established facts (`not needs_review and not unverified_quote`; a person link additionally needs
`resolution in ("id", "name")`):

- contradiction: a document contradicts the booking (or another document) about money, quantity,
  account or date on an entry of the hypothesis. A missing document or an empty log is a gap, not
  a contradiction, unless another document positively states the opposite (the person says they
  signed for goods that stores never logged);
- own_benefit: the person is the claimant/payee of the contradicted amount by their own act; or the
  money went to an account held by them or their household (personnel-file household contact, or
  the same home address) AND a document shows THIS person arranged it (entered the bank change,
  keyed the payee, instructed the payment); or they own/direct the counterparty with no timely
  disclosure. A passive holder never has own_benefit;
- knowledge: the person was told of the discrepancy and maintained it, or said something the
  documents contradict, or gave the instruction themselves; or the same contradiction recurs for
  them on at least REPEAT_MIN separate entries.

Status: `ready` needs all three, on the hypothesis, from at least two documents in our PBC log,
citing at least one hypothesis entry, and no unanswered counter-fact (otherwise `held`).
Contradiction + own_benefit without knowledge is `strong_candidate` (gaps say what would show
knowledge). A documented innocent explanation (clearing counter-fact) makes the case `cleared`
unless all three components are present, in which case it is `held` for an auditor. Everything
else is `open`. Schemes with no cash benefit reach at most `strong_candidate` (motive + decision).
"""

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.people import PeopleGraph, normalise, ref_id
from auditclue.roles import EntryPeople, acct, established, resolved

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile

REPEAT_MIN = 3
NUMERIC_MIN = 0.5  # a Mismatch's numeric component counts when at least this
# Checks whose mismatch is a documentary contradiction by itself (fallback when the Mismatch has no
# numeric `contradiction`). Absence checks (no stores entry), timing and name-similarity are not.
CONTRADICTION_CHECKS = {"claim_above_receipt", "amount_vs_bank_or_ledger", "payment_account_vs_bank",
                        "payee_account_vs_master", "payee_account_held_by_other", "leaver_paid_or_reactivated",
                        "duplicate_payment", "same_invoice_paid_twice"}
OWNER_CHECKS = {"registry_owner_is_employee"}
NO_STORES_CHECKS = {"requester_accepted_no_stores"}
OWNER_LINK_CHECKS = {"registry_owner_is_employee", "registry_owner_household_or_address", "possible_relative_or_alias"}

DISCREPANCY = re.compile(r"differ|discrepan|does(n't| not) match|mismatch|which is (right|correct)|more than the "
                         r"receipt|exceeds", re.IGNORECASE)
MAINTAIN = re.compile(r"as submitted|as claimed|(is|are) correct|stands? as|no (error|mistake)|correct as", re.IGNORECASE)
ADMIT = re.compile(r"in error|my mistake|will repay|repay the|refund|will return", re.IGNORECASE)
ASSERT_RECEIPT = re.compile(r"\bI signed\b|\bsigned for\b|\bsigned the (receipt|deliver)", re.IGNORECASE)
PAY_INSTRUCTION = re.compile(r"new bank details|new (bank )?account|updated bank|use the (new|updated)|pay (it )?into",
                             re.IGNORECASE)
HR_WORDS = re.compile(r"severance|final pay|settlement|re-?hire|reinstat|withdrawn resignation|resignation withdrawn",
                      re.IGNORECASE)
REVERSAL_TEXT = re.compile(r"revers|void|refund|credited|corrected", re.IGNORECASE)
REVERSAL_DOC = re.compile(r"credit_note|adjustment|reversal", re.IGNORECASE)
REASON_KEY = re.compile(r"reason|justification|comment", re.IGNORECASE)
EMPTY = {"", "-", "none", "none recorded", "n/a"}
LEVEL_POINTS = {1: 1, 2: 3, 3: 9, 4: 27}
LEVEL_CAPS = {1: 2, 2: 6}
EXPLAINS_CONTRADICTION = {"reversal", "hr_action", "stores_present"}
APPROVER_ONLY = "approver only: needs a document showing interest or benefit"


class MismatchRef(BaseModel):
    """What the gate reads from an `auditclue.crosschecks.Mismatch` (read defensively)."""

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
    contradiction: float | None = None
    own_benefit: float | None = None
    knowledge: float | None = None

    @classmethod
    def of(cls, m) -> "MismatchRef":
        if isinstance(m, MismatchRef):
            return m
        get = lambda name, default: getattr(m, name, default) or default
        return cls(check=m.check, entry_ids=list(get("entry_ids", [])), document_ids=list(get("document_ids", [])),
                   fact_ids=list(get("fact_ids", [])), persons=list(get("persons", [])),
                   person_roles=dict(get("person_roles", {})), context_persons=list(get("context_persons", [])),
                   names=list(get("names", [])), counterparties=list(get("counterparties", [])),
                   description=get("description", ""), innocent_checks=list(get("innocent_checks", [])),
                   severity_hint=float(get("severity_hint", 0.0)), contradiction=getattr(m, "contradiction", None),
                   own_benefit=getattr(m, "own_benefit", None), knowledge=getattr(m, "knowledge", None))

    @property
    def is_contradiction(self) -> bool:
        if self.contradiction is not None:
            return self.contradiction >= NUMERIC_MIN
        return self.check in CONTRADICTION_CHECKS


class Component(BaseModel):
    name: Literal["contradiction", "own_benefit", "knowledge", "motive", "decision"]
    summary: str
    fact_ids: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)
    entry_ids: list[str] = Field(default_factory=list)


class CounterFact(BaseModel):
    counter_id: str
    kind: Literal["declared_interest", "delegation", "override_reason", "reversal", "hr_action", "household",
                  "outside_owner", "stores_present", "admission", "check", "llm_explanation"]
    question: str
    clears: bool = False  # a documented innocent explanation (not just a question)
    because: str = ""  # one clause for the not-to-blame sentence when it clears
    source: Literal["registry", "history", "document"] = "document"
    level: int = 1
    ref: dict = Field(default_factory=dict)
    fact_ids: list[str] = Field(default_factory=list)


class EvidenceItem(BaseModel):
    kind: Literal["supporting", "counter"]
    source: Literal["registry", "history", "document"]
    level: int = Field(ge=1, le=4)
    summary: str
    ref: dict = Field(default_factory=dict)


@dataclass
class HypContext:
    related: list[Fact]  # established facts related to the hypothesis
    facts: dict[str, Fact]  # every fact by id
    mismatches: list[MismatchRef]  # attached to this hypothesis
    all_mismatches: list[MismatchRef]
    people: PeopleGraph
    entry_people: dict[str, EntryPeople]
    repetition: dict[tuple[str, str], set[str]] = field(default_factory=dict)  # (person, check) -> entries
    motive_ids: set[str] = field(default_factory=set)
    index: "AccountIndex | None" = None


def _cid(*parts) -> str:
    return "C-" + hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def _comp(name: str, summary: str, facts: list[Fact], entries: list[str] | None = None) -> Component:
    facts = list({f.fact_id: f for f in facts}.values())
    return Component(name=name, summary=summary, fact_ids=[f.fact_id for f in facts],
                     document_ids=sorted({f.document_id for f in facts}),
                     entry_ids=sorted(set(entries or []) | {e for f in facts for e in f.entry_ids}))


def _text(f: Fact) -> str:
    return f"{f.quote} {f.value or ''}"


def _addressed_to(f: Fact, pid: str, name: str) -> bool:
    targets = [f.counterparty or "", f.details.get("To", "")]
    return any(ref_id(t) == pid or (name and normalise(re.sub(r"\s*\(.*\)$", "", t)) == normalise(name))
               for t in targets if t)


def _street(text: str | None) -> str:
    return normalise((text or "").split(";")[0])


# ---------------------------------------------------------------- components


def components(case: "CaseFile", ctx: HypContext) -> list[Component]:
    hyp, pid = case.hypothesis, case.person_id
    rel = ctx.related
    entries = set(hyp.entry_ids)
    mine = [f for f in rel if resolved(f) and f.person_id == pid]
    out: list[Component] = []

    def mfacts(m: MismatchRef) -> list[Fact]:
        return [ctx.facts[i] for i in m.fact_ids if i in ctx.facts and established(ctx.facts[i])]

    # --- contradiction ---
    contradicted: list[tuple[MismatchRef, list[Fact]]] = []
    for m in ctx.mismatches:
        facts = mfacts(m)
        if pid in m.persons and m.is_contradiction and facts:
            contradicted.append((m, facts))
            out.append(_comp("contradiction", m.description, facts, m.entry_ids))
    assertions = [f for f in mine if f.kind in ("statement", "sent_message") and ASSERT_RECEIPT.search(_text(f))]
    no_stores = [m for m in ctx.mismatches if m.check in NO_STORES_CHECKS and pid in m.persons]
    receiver = next((r for r in case.roles if r.role == "receiver"), None)
    if assertions and (no_stores or (receiver and receiver.strength == "strong")):
        base = mfacts(no_stores[0]) if no_stores else [ctx.facts[i] for i in receiver.fact_ids if i in ctx.facts]
        stores_note = no_stores[0].description if no_stores else receiver.note
        out.append(_comp("contradiction", f"{case.person_name or pid} says \"{assertions[0].quote}\", but the stores "
                                          f"records hold no entry ({stores_note})", base + assertions))
        out.append(_comp("knowledge", f"asserted something the stores records contradict: \"{assertions[0].quote}\"",
                         assertions))
    idx = ctx.index
    arranged = idx.arranged(pid) if idx else {}
    routed: set[str] = set()  # entries paid into accounts this person arranged for themselves or their household
    routed_facts: list[Fact] = []
    tied_any = False
    for account, (acts, records) in arranged.items():
        own, link = idx.own(pid, account)
        paid_entries = idx.paid_entries(account, exclude=pid)
        if own:
            routed |= paid_entries
            routed_facts += acts
        # only an account paid on this hypothesis (or arranged on one of its entries) speaks to it
        tied = (paid_entries | {e for a in acts for e in a.entry_ids}) & entries
        if not tied:
            continue
        foreign = idx.foreign(account, records, pid)
        if foreign:
            out.append(_comp("contradiction", f"account {account}, put on {', '.join(sorted(records)) or 'the record'} "
                                              f"through {case.person_name or pid}'s act, belongs to "
                                              f"{_who(foreign[0])}, not to the party it pays", acts + foreign[:1],
                             sorted(tied)))
        if own:
            tied_any = True
            out.append(_comp("own_benefit", f"the money went to account {account}, {own[1]}, and "
                                            f"{case.person_name or pid} arranged it ({acts[0].doc_kind} {acts[0].document_id})",
                             acts + [own[0]] + link[:1], sorted(tied)))
    if tied_any and len(routed) >= REPEAT_MIN:
        out.append(_comp("knowledge", f"accounts {case.person_name or pid} arranged for themselves or their household "
                                      f"were paid on {len(routed)} entries", routed_facts, sorted(routed)))
    # --- own benefit: own claim on a contradicted entry; ownership without timely disclosure ---
    contradicted_entries = {e for c in out if c.name == "contradiction" for e in c.entry_ids}
    for f in mine:
        if f.kind == "claimed_by" and set(f.entry_ids) & contradicted_entries:
            out.append(_comp("own_benefit", f"{case.person_name or pid} is the claimant of the contradicted claim", [f]))
    for m, facts in contradicted:
        roles = set(m.person_roles.get(pid, []))
        single = m.persons == [pid]
        if ("claimed_by" in roles or "payee" in roles) or (single and (m.own_benefit or 0) >= NUMERIC_MIN):
            own = [f for f in facts if resolved(f) and f.person_id == pid] or facts
            out.append(_comp("own_benefit", f"{case.person_name or pid} is the claimant/payee in: {m.description}", own))
        if single and (m.knowledge or 0) >= NUMERIC_MIN:
            out.append(_comp("knowledge", f"the cross-check shows knowledge: {m.description}", facts))
        seen = ctx.repetition.get((pid, m.check), set())
        if len(seen) >= REPEAT_MIN:
            out.append(_comp("knowledge", f"the same contradiction ({m.check}) recurs for {case.person_name or pid} "
                                          f"on {len(seen)} entries", facts, sorted(seen)))
    owner = next((r for r in case.roles if r.role == "owner_or_director"), None)
    if owner and not _timely_disclosure(case, ctx):
        facts = [ctx.facts[i] for i in owner.fact_ids if i in ctx.facts]
        out.append(_comp("own_benefit", f"{case.person_name or pid} owns or directs {hyp.subject_name or hyp.subject_id} "
                                        f"with no disclosure filed before the first payment", facts))
    for m in ctx.mismatches:
        if m.check in OWNER_CHECKS and (pid in m.persons or pid in m.context_persons) and not _timely_disclosure(case, ctx):
            out.append(_comp("own_benefit", m.description, mfacts(m), m.entry_ids))
    # --- knowledge: told and maintained; own payment instruction about an arranged account ---
    told = [f for f in rel if f.kind in ("statement", "sent_message") and f.person_id != pid
            and _addressed_to(f, pid, case.person_name) and DISCREPANCY.search(_text(f))]
    for t in told:
        replies = [f for f in mine if f.kind in ("statement", "sent_message") and f.document_id == t.document_id
                   and (f.date or "") >= (t.date or "")]
        kept = [r for r in replies if MAINTAIN.search(_text(r))]
        if kept:
            out.append(_comp("knowledge", f"told \"{t.quote}\", {case.person_name or pid} answered \"{kept[0].quote}\"",
                             [t, kept[0]]))
    if arranged:
        instructions = [f for f in mine if f.kind in ("statement", "sent_message") and PAY_INSTRUCTION.search(_text(f))]
        if instructions:
            out.append(_comp("knowledge", f"{case.person_name or pid} instructed the payment: \"{instructions[0].quote}\"",
                             instructions[:1]))
    # --- no cash benefit: motive + decision (never more than strong_candidate) ---
    if hyp.no_cash:
        motives = [f for f in case.motive_facts if established(f)]
        decisions = [ctx.facts[i] for r in case.roles if r.role in ("requester", "instructed")
                     for i in r.fact_ids if i in ctx.facts]
        decisions = [f for f in decisions if resolved(f) and f.person_id == pid and set(f.entry_ids) & entries]
        if motives:
            out.append(_comp("motive", f"motive: \"{motives[0].quote}\"", motives))
        if decisions:
            out.append(_comp("decision", f"decided or instructed the booking: \"{decisions[0].quote}\"", decisions))
    return _dedupe(out)


def _dedupe(items: list[Component]) -> list[Component]:
    seen, out = set(), []
    for c in items:
        key = (c.name, tuple(c.fact_ids), c.summary)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)(?=\S*[A-Za-z])[A-Za-z0-9-]{6,}$")
NAME_KEYS = {"name", "supplier name", "customer name", "party name", "legal name"}
CREATED = re.compile(r"^\s*created\b", re.IGNORECASE)
REQUEST_OF = re.compile(r"request of\s+(?:.*?\()?(p-[\w-]+)", re.IGNORECASE)


def _who(f: Fact) -> str:
    return f.subject_name or f.person_id or "someone else"


def _new_value(f: Fact) -> str:
    return next((v for k, v in f.details.items() if k.strip().casefold().startswith("new")), "") or ""


class AccountIndex:
    """Accounts, holders, household links and record creations over every established fact.

    Accounts are global identifiers, so a payslip or holder record served for another entry still
    tells who holds an account; household links come from the personnel files we hold."""

    def __init__(self, facts: list[Fact], people: PeopleGraph | None = None):
        facts = [f for f in facts if established(f)]
        self.record_names: dict[str, set[str]] = {}  # record id -> the party's names
        if people is not None:
            for person in people.persons():
                self.record_names.setdefault(normalise(person.person_id), set()).add(person.name)
        self.holders: dict[str, list[Fact]] = {}
        self.addresses: dict[str, list[str]] = {}
        self.paid: dict[str, list[Fact]] = {}
        self.record_accounts: dict[str, dict[str, list[Fact]]] = {}
        self.contacts: dict[str, list[Fact]] = {}
        self.homes: dict[str, set[str]] = {}
        self.creations: list[tuple[str, str, Fact]] = []  # (arranger, record, fact)
        self.by_person: dict[str, list[Fact]] = {}
        for f in facts:
            cp = (f.counterparty or "").strip()
            if f.kind == "account_holder" and ACCOUNT_LIKE.match(cp):
                self.holders.setdefault(acct(cp), []).append(f)
            elif f.kind == "address" and ACCOUNT_LIKE.match(cp):
                self.addresses.setdefault(acct(cp), []).append(f.value or f.quote.split(":", 1)[-1])
            elif f.kind == "address" and not f.details and cp:
                self.homes.setdefault(normalise(cp), set()).add(_street(f.value or f.quote.split(":", 1)[-1]))
            if f.kind == "payee_account" and f.value and ACCOUNT_LIKE.match(f.value.strip()):
                self.paid.setdefault(acct(f.value), []).append(f)
                if f.person_id:
                    self.record_accounts.setdefault(normalise(f.person_id), {}).setdefault(acct(f.value), []).append(f)
            if f.kind == "bank_account" and f.value and ACCOUNT_LIKE.match(f.value.strip()) and cp:
                self.record_accounts.setdefault(normalise(cp), {}).setdefault(acct(f.value), []).append(f)
            if f.kind == "household_contact" and cp:
                self.contacts.setdefault(normalise(cp), []).append(f)
            if f.kind == "changed_by":
                record = normalise(f.details.get("Record") or cp)
                new = _new_value(f)
                if ACCOUNT_LIKE.match(new.strip()) and record:
                    self.record_accounts.setdefault(record, {}).setdefault(acct(new), []).append(f)
                if CREATED.match(new) and record:
                    asked = REQUEST_OF.search(new)
                    arranger = asked.group(1) if asked else (f.person_id if resolved(f) else None)
                    if arranger:
                        self.creations.append((arranger, record, f))
            if resolved(f):
                self.by_person.setdefault(f.person_id, []).append(f)
            name = next((v for k, v in f.details.items() if k.strip().casefold() in NAME_KEYS), "")
            record = f.details.get("Supplier ID") or f.details.get("Customer ID") or cp
            if name and record:
                self.record_names.setdefault(normalise(record), set()).add(name)

    def household(self, pid: str) -> tuple[set[str], set[str], list[Fact]]:
        contacts = self.contacts.get(normalise(pid), [])
        names = {normalise(f.subject_name or f.details.get("Contact", "")) for f in contacts} - {""}
        streets = {_street(f.details.get("Address")) for f in contacts} | self.homes.get(normalise(pid), set())
        return names, streets - {""}, contacts

    def arranged(self, pid: str) -> dict[str, tuple[list[Fact], set[str]]]:
        """account -> (the facts showing this person put it where it is paid, the records it pays)."""
        out: dict[str, tuple[list[Fact], set[str]]] = {}

        def add(account: str, fact: Fact, record: str) -> None:
            facts, records = out.setdefault(account, ([], set()))
            if fact not in facts:
                facts.append(fact)
            if record:
                records.add(record)

        for f in self.by_person.get(pid, []):
            cp = (f.counterparty or "").strip()
            if f.kind == "entered_by" and ACCOUNT_LIKE.match(cp):
                add(acct(cp), f, "")
            elif (f.kind == "changed_by" and ACCOUNT_LIKE.match(_new_value(f).strip())
                  and not REQUEST_OF.search(_new_value(f))):
                add(acct(_new_value(f)), f, normalise(f.details.get("Record") or cp))
        for arranger, record, f in self.creations:
            if arranger == pid:
                for account, facts in self.record_accounts.get(record, {}).items():
                    add(account, f, record)
                    for x in facts[:1]:
                        if x not in out[account][0]:
                            out[account][0].append(x)
        return out

    def own(self, pid: str, account: str) -> tuple[tuple[Fact, str] | None, list[Fact]]:
        """((fact, how the account is the person's or their household's), household facts) or (None, [])."""
        names, streets, contacts = self.household(pid)
        address = {_street(a) for a in self.addresses.get(account, [])}
        for h in self.holders.get(account, []):
            if resolved(h) and h.person_id == pid:
                return (h, f"held by {_who(h)} themself"), []
            if normalise(h.subject_name or "") in names:
                return (h, f"held by {_who(h)}, their household contact"), contacts
            if address & streets:
                return (h, f"held by {_who(h)} at their own home address"), contacts
        for f in self.paid.get(account, []):
            if f.person_id == pid and f.doc_kind not in ("payee_setup",):
                return (f, "which earlier received their own pay"), []
        return None, []

    def foreign(self, account: str, records: set[str], pid: str) -> list[Fact]:
        """Facts showing the account belongs to someone other than the record(s) it pays."""
        out = []
        party_names = {normalise(n) for r in records for n in self.record_names.get(r, set())} | set(records)
        for h in self.holders.get(account, []):
            name = (h.subject_name or "").strip()
            if not name or not name[0].isupper():
                continue  # not a name (a label the reader kept as the holder)
            holder = normalise(h.person_id or "") if resolved(h) else ""
            if (holder and holder in records) or normalise(name) in party_names:
                continue
            out.append(h)
        if not out:
            out = [f for f in self.paid.get(account, []) if f.person_id and normalise(f.person_id) not in records
                   and records and f.person_id == pid]
        return out

    def paid_entries(self, account: str, exclude: str = "") -> set[str]:
        return {e for f in self.paid.get(account, []) if f.person_id != exclude for e in f.entry_ids}


def _first_payment(case: "CaseFile", ctx: HypContext) -> date | None:
    days = [ctx.entry_people[e].posting_date for e in case.hypothesis.entry_ids if e in ctx.entry_people]
    parsed = [d for d in (_day(x) for x in days) if d]
    return min(parsed) if parsed else None


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except (TypeError, ValueError):
        return None


def _timely_disclosure(case: "CaseFile", ctx: HypContext) -> bool:
    """A declaration by this person naming the subject, filed before the first payment (or undated)."""
    first = _first_payment(case, ctx)
    for role in case.roles:
        if role.role != "declared_interest":
            continue
        for ref in role.registry_refs:
            filed = _day(ref.get("filed_on"))
            if filed is None or first is None or filed <= first:
                return True
        for fid in role.fact_ids:
            f = ctx.facts.get(fid)
            filed = _day(f.date) if f else None
            if filed is None or first is None or filed <= first:
                return True
    return False


# ---------------------------------------------------------------- counter-facts


def counters(case: "CaseFile", ctx: HypContext) -> tuple[list[CounterFact], list[str]]:
    """(counter-facts, innocent checks the facts already answer, with the answer)."""
    hyp, pid, people = case.hypothesis, case.person_id, ctx.people
    rel = ctx.related
    subject = hyp.subject_name or hyp.subject_id or "the counterparty"
    names = case.role_names()
    comps = {c.name for c in case.components}
    out: list[CounterFact] = []
    answered: list[str] = []
    first = _first_payment(case, ctx)
    # declared interest
    for role in case.roles:
        if role.role != "declared_interest":
            continue
        for ref in role.registry_refs:
            filed = _day(ref.get("filed_on"))
            timely = filed is None or first is None or filed <= first
            out.append(CounterFact(
                counter_id=_cid("declared", pid, hyp.hypothesis_id, ref.get("row")), kind="declared_interest",
                clears=timely, source="registry", level=3, ref={"type": "row", **ref},
                because=f"declared an interest in {subject} on the disclosures register (filed {ref.get('filed_on') or 'undated'})"
                        f", as the rules require; a declared interest is the innocent look-alike",
                question=f"{pid} declared an interest in {subject} (filed {ref.get('filed_on') or 'date not given'}: "
                         f"{ref.get('note') or 'nature not given'})" + ("" if timely else ", but only after the first "
                                                                         f"payment on {first}: declared late")))
        for fid in role.fact_ids:
            f = ctx.facts[fid]
            out.append(CounterFact(
                counter_id=_cid("declared", pid, fid), kind="declared_interest", clears=True, level=3, fact_ids=[fid],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                because=f"declared an interest in {subject} ({f.doc_kind} {f.document_id})",
                question=f"{f.doc_kind} {f.document_id} records an interest declared by {pid} in {subject}"))
    # delegation covering self-approval or an over-limit / control-violating approval
    approver = next((r for r in case.roles if r.role == "approver"), None)
    if approver and (hyp.control_violation or names & {"preparer", "overrode"}):
        days = {ctx.entry_people[e].posting_date for e in approver.entry_ids if e in ctx.entry_people}
        days |= {ctx.facts[i].date[:10] for i in approver.fact_ids if i in ctx.facts and ctx.facts[i].date}
        covered = {}
        for day in sorted(d for d in days if d):
            parsed = _day(day)
            for row in people.delegations_to(pid, parsed) if parsed else []:
                covered.setdefault(people.delegations.index(row) + 1, (row, []))[1].append(day)
        for index, (row, on) in covered.items():
            out.append(CounterFact(
                counter_id=_cid("delegation", pid, hyp.hypothesis_id, index), kind="delegation", clears=True,
                source="registry", level=2, ref={"type": "row", "file": "delegations", "row": index},
                because=f"approved under a delegation from {row.get('from')} valid on every approval date "
                        f"({row.get('scope') or 'scope not given'})" if len(on) == len(days) else
                        f"approved under a delegation from {row.get('from')} valid on {len(on)} approval date(s)",
                question=f"A delegation from {row.get('from')} to {pid} (scope: {row.get('scope') or 'not given'}) was "
                         f"valid on {', '.join(on[:3])}{'…' if len(on) > 3 else ''}"))
    # override with a recorded reason
    for f in rel:
        if f.kind == "overridden_by" and resolved(f) and f.person_id == pid:
            reason = next((v for k, v in f.details.items() if REASON_KEY.search(k)), "")
            if normalise(reason) not in EMPTY:
                out.append(CounterFact(
                    counter_id=_cid("override", pid, f.fact_id), kind="override_reason", clears=True, fact_ids=[f.fact_id],
                    ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                    because=f"recorded a reason for the override ({reason})",
                    question=f"{f.doc_kind} {f.document_id}: override with recorded reason \"{reason}\""))
    # reversal / void / refund documents on the entries
    reversal_docs: dict[str, list[Fact]] = {}
    for f in rel:
        if set(f.entry_ids) & set(hyp.entry_ids) and (REVERSAL_DOC.search(f.doc_kind) or (
                f.label and re.search(r"status|revers", f.label, re.IGNORECASE)
                and re.search(r"revers|void|cancel", f.value or "", re.IGNORECASE))):
            reversal_docs.setdefault(f.document_id, []).append(f)
    for doc, items in reversal_docs.items():
        f = items[0]
        out.append(CounterFact(
            counter_id=_cid("reversal", hyp.hypothesis_id, doc), kind="reversal", clears=True, level=4,
            fact_ids=[x.fact_id for x in items], ref={"type": "document", "document_id": doc, "locator": f.locator},
            because=f"the entry was reversed or corrected ({f.doc_kind} {doc})",
            question=f"{f.doc_kind} {doc} may reverse or correct {', '.join(f.entry_ids)} "
                     f"(\"{'; '.join(x.quote for x in items[:3])}\")"))
    # approved HR action explaining the payment
    for f in rel:
        if set(f.entry_ids) & set(hyp.entry_ids) and f.kind == "approved_by" and HR_WORDS.search(
                " ".join([f.quote, *f.details.values()])):
            action = f.details.get("HR action") or HR_WORDS.search(" ".join([f.quote, *f.details.values()])).group(0)
            out.append(CounterFact(
                counter_id=_cid("hr", hyp.hypothesis_id, f.fact_id), kind="hr_action", clears=True, fact_ids=[f.fact_id],
                ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                because=f"the payment is explained by an approved HR action ({action}, approved by {f.subject_name})",
                question=f"Approved HR action {action} ({f.doc_kind} {f.document_id}) explains the payment"))
    # household account: holder and payee share a home or are household contacts, and the holder did
    # not arrange the payment (an arranged household account is own benefit, not a counter-fact)
    idx = ctx.index
    arranged = idx.arranged(pid) if idx else {}
    for role in case.roles:
        if role.role != "account_holder" or idx is None:
            continue
        for fid in role.fact_ids:
            f = ctx.facts.get(fid)
            if f is None or f.kind != "account_holder":
                continue
            account = acct(f.counterparty)
            if account in arranged:
                continue
            payees = {x.person_id for x in idx.paid.get(account, []) if x.person_id and x.person_id != pid}
            streets = {_street(a) for a in idx.addresses.get(account, [])}
            for payee in sorted(payees):
                names, homes, _ = idx.household(payee)
                if normalise(f.subject_name or "") in names or streets & homes:
                    out.append(CounterFact(
                        counter_id=_cid("household", pid, account, payee), kind="household", clears=True, fact_ids=[fid],
                        ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                        because=f"holds account {account} in the household of {payee} (household contact or same home "
                                f"address); no document shows {case.person_name or pid} arranged the payment",
                        question=f"Account {account} is shared openly by {pid} and payee {payee} (same household)"))
    # outside owner with no link to any employee
    owners = [f for f in rel if f.kind in ("owner_of", "director") and hyp.subject_name
              and normalise(f.counterparty or "") == normalise(hyp.subject_name)]
    if owners and not any(resolved(f) for f in owners) and "owner_or_director" not in names \
            and "own_benefit" not in comps:
        owner_names = {normalise(f.subject_name or "") for f in owners}
        linked = any(m.check in OWNER_LINK_CHECKS and owner_names & {normalise(n) for n in m.names}
                     for m in ctx.all_mismatches)
        if not linked:
            out.append(CounterFact(
                counter_id=_cid("outside", hyp.hypothesis_id), kind="outside_owner", clears=True,
                fact_ids=[f.fact_id for f in owners], ref={"type": "document", "document_id": owners[0].document_id,
                                                           "locator": owners[0].locator},
                because=f"{subject} is owned by outsiders ({', '.join(sorted({f.subject_name or '' for f in owners}))}) "
                        f"with no link to any employee",
                question=f"{subject}'s owners are not staff and no document links them to an employee"))
    # stores log present for the goods
    receiver = next((r for r in case.roles if r.role == "receiver"), None)
    if receiver and receiver.note.startswith("receipt confirmed by"):
        out.append(CounterFact(counter_id=_cid("stores", pid, hyp.hypothesis_id), kind="stores_present", clears=True,
                               fact_ids=receiver.fact_ids, because=receiver.note,
                               question=f"Stores record confirms the receipt: {receiver.note}"))
    # admission of an error (not clearing: a promise to repay is not a refund)
    for f in rel:
        if resolved(f) and f.person_id == pid and f.kind in ("statement", "sent_message") and ADMIT.search(_text(f)):
            out.append(CounterFact(counter_id=_cid("admit", pid, f.fact_id), kind="admission", fact_ids=[f.fact_id],
                                   ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                                   question=f"{pid} called it an error and offered to correct it: \"{f.quote}\". "
                                            f"Was it corrected (an honest mistake)?"))
            break
    # innocent checks of the leads (reversal-worded only) and of mismatches involving this person
    checks = [c for c in hyp.innocent_checks if REVERSAL_TEXT.search(c)]
    for m in ctx.mismatches:
        if pid in m.persons or pid in m.context_persons:
            checks += m.innocent_checks
    held_docs = {f.document_id for f in rel if set(f.entry_ids) & set(hyp.entry_ids)}
    kinds = {c.kind for c in out}
    for check in dict.fromkeys(checks):
        answer = _answer(check, case, comps, kinds, bool(reversal_docs), held_docs, approver)
        if answer is None:
            out.append(CounterFact(counter_id=_cid("check", hyp.hypothesis_id, check), kind="check", source="history",
                                   ref={"type": "entries", "entry_ids": hyp.entry_ids},
                                   question=f"Innocent explanation to rule out: {check}"))
        elif answer:
            answered.append(f"{check} -> {answer}")
    return list({c.counter_id: c for c in out}.values()), answered


def _answer(check: str, case: "CaseFile", comps: set[str], kinds: set[str], reversed_: bool, held_docs: set[str],
            approver) -> str | None:
    """The facts' answer to an innocent check, '' when a counter-fact already covers it, None if open."""
    low = check.casefold()
    if low.startswith("reversed") or "revers" in low or "refund" in low or "credited" in low:
        if reversed_:
            return ""
        return f"no reversal, void or refund document among the {len(held_docs)} documents held" if held_docs else None
    if "missing paperwork" in low or "evidence gap" in low:
        return "the contradiction rests on documents that state the opposite" if "contradiction" in comps else None
    if "delegation" in low:
        if "delegation" in kinds:
            return ""
        return "no approval by this person is involved" if approver is None else None
    if "declared" in low:
        if "declared_interest" in kinds:
            return ""
        return "no declaration by this person names the counterparty" if "own_benefit" not in comps or \
            not any(r.role == "owner_or_director" for r in case.roles) else "no declaration filed before the first payment"
    if low.startswith("household") or "joint account" in low:
        if "household" in kinds:
            return ""
        arranged = any(c.name == "own_benefit" and "arranged it" in c.summary for c in case.components)
        return ("this person arranged the routing to their own household; that is the benefit, not an open joint "
                "account") if arranged else None
    if "may not have arranged" in low:
        return "a document shows this person arranged it" if "own_benefit" in comps else None
    if "authorised request" in low or "change request" in low:
        return ("the change routes the money to the arranger or their household; a request form would not make that "
                "legitimate") if "own_benefit" in comps else None
    if "second receipt" in low:
        return "the person maintained the amount when told / the overstatement recurs" if "knowledge" in comps else None
    if "non-stock" in low:
        return "the person asserted signing for goods" if "knowledge" in comps and "contradiction" in comps else None
    if "final settlement" in low or "re-hire" in low or "rehire" in low:
        return "" if "hr_action" in kinds else None
    if "same name" in low:
        ids = [r for r in case.supporting if r.person_id == case.person_id and r.resolution == "id"]
        return "linked by written ID" if ids else None
    return None


# ---------------------------------------------------------------- the gate


def _held(c: Component, received: set[str]) -> bool:
    return bool(set(c.document_ids) & received)


def gate(case: "CaseFile") -> tuple[bool, list[str]]:
    """(ready, reasons). Reasons name every missing component and unanswered counter-fact."""
    hyp = case.hypothesis
    received = set(case.received)
    have = {c.name for c in case.components if _held(c, received)}
    reasons: list[str] = []
    names = case.role_names()
    if hyp.no_cash:
        reasons.append("no cash benefit in this scheme: a motive and a decision document make it a strong candidate "
                       "at most, never ready, until a real case validates the rule")
        if "motive" not in have:
            reasons.append("missing motive: no motive fact (board papers, loan covenants or incentive statements)")
        if "decision" not in have:
            reasons.append("missing decision: no document shows the person decided or instructed the booking "
                           "(keying or approving is not enough)")
    else:
        if "contradiction" not in have:
            reasons.append("missing contradiction: no document held contradicts the booking or another document about "
                           "money, quantity, account or date for this person (a missing record or an empty log is a gap)")
        if "own_benefit" not in have:
            reasons.append("missing own benefit: no document shows this person's own claim, an account of theirs or their "
                           "household that they arranged, or an undisclosed ownership of the counterparty")
        if "knowledge" not in have:
            reasons.append("missing knowledge: no correspondence shows they were told and maintained it or asserted "
                           "something the documents contradict, and it does not recur on "
                           f"{REPEAT_MIN} entries")
        core = [c for c in case.components if c.name in ("contradiction", "own_benefit", "knowledge") and _held(c, received)]
        if not reasons:
            if len({d for c in core for d in c.document_ids if d in received}) < 2:
                reasons.append("the components rest on a single document; at least two are needed")
            for name in ("contradiction", "own_benefit", "knowledge"):
                if not any(set(hyp.entry_ids) & set(c.entry_ids) for c in core if c.name == name):
                    reasons.append(f"the {name.replace('_', ' ')} does not cite an entry of this hypothesis")
        if names and names <= {"preparer"}:
            reasons.append("preparer only: keying an entry never supports an accusation on its own")
        elif "approver" in names and hyp.control_violation and "own_benefit" not in have:
            reasons.append(APPROVER_ONLY)
    for counter in case.counter:
        if not case.answers.get(counter.counter_id, "").strip():
            label = "clearing counter-fact" if counter.clears else "unanswered counter-fact"
            reasons.append(f"{label} {counter.counter_id} ({counter.kind}): {counter.question}")
    return (not reasons, reasons)


def _all_three(case: "CaseFile") -> bool:
    received = set(case.received)
    have = {c.name for c in case.components if _held(c, received)}
    return {"contradiction", "own_benefit", "knowledge"} <= have


def refresh(case: "CaseFile") -> "CaseFile":
    """Re-evaluate status, reasons, knowledge gaps and the not-to-blame sentence."""
    ready, reasons = gate(case)
    received = set(case.received)
    have = {c.name for c in case.components if _held(c, received)}
    unanswered = [c for c in case.counter if not case.answers.get(c.counter_id, "").strip()]
    structural = [r for r in reasons if not r.startswith(("clearing counter-fact", "unanswered counter-fact"))]
    case.gaps = [g for g in case.gaps if not g.startswith("knowledge:")]
    if ready:
        case.status = "ready"
    elif _all_three(case) and not structural or any(c.kind == "llm_explanation" for c in unanswered):
        case.status = "held"
    elif any(c.clears and (c.kind in EXPLAINS_CONTRADICTION or "contradiction" not in have) for c in unanswered):
        # an explanation of ownership or authority never clears a documented contradiction;
        # a reversal, an approved HR action or a stores record explains the contradiction itself
        case.status = "cleared"
    elif case.hypothesis.no_cash:
        case.status = "strong_candidate" if {"motive", "decision"} <= have else "open"
    elif {"contradiction", "own_benefit"} <= have:
        case.status = "strong_candidate"
        entries = ", ".join(case.hypothesis.entry_ids[:3])
        case.gaps.append(f"knowledge: correspondence for {entries} (was {case.person_name or case.person_id} told of the "
                         f"discrepancy, or did they instruct or assert it?), or other entries of the same kind showing "
                         f"the same contradiction at least {REPEAT_MIN} times")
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


# ---------------------------------------------------------------- LLM counter check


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
    if llm is None:
        return []
    lines = [f"- [{f.doc_kind}] {f.quote}" for f in case.supporting + case.motive_facts]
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


# ---------------------------------------------------------------- explanations and evidence


VERBS = {"requester": "requested the order", "receiver": "accepted the goods", "onboarder": "onboarded the counterparty",
         "changed_master_data": "changed master data", "overrode": "overrode a control",
         "pressed_for_payment": "chased payment", "instructed": "instructed a booking",
         "account_holder": "holds the account the money went to", "payee": "is named as payee"}


def not_to_blame(case: "CaseFile") -> str | None:
    if case.status in ("ready", "held", "strong_candidate"):
        return None
    clearing = [c for c in case.counter if c.clears and not case.answers.get(c.counter_id, "").strip()]
    if case.status == "cleared" and clearing:
        return "; ".join(dict.fromkeys(c.because or c.question for c in clearing[:2]))
    received = set(case.received)
    have = {c.name for c in case.components if _held(c, received)}
    if "own_benefit" in have:
        return None  # an unproven benefit is not a reason to call anyone innocent
    names = case.role_names()
    if "approver" in names and case.hypothesis.control_violation:
        return None
    parts = []
    keyed, approved = _entry_count(case, "preparer"), _entry_count(case, "approver")
    if keyed:
        parts.append(f"keyed {keyed} entr{'y' if keyed == 1 else 'ies'}")
    if approved:
        parts.append(f"approved {approved} entr{'y' if approved == 1 else 'ies'}")
    parts += [VERBS[r.role] for r in case.roles if r.role in VERBS]
    subject = case.hypothesis.subject_name or case.hypothesis.subject_id or "the counterparty"
    did = ", ".join(dict.fromkeys(parts)) if parts else f"appears on the ledger lines for {subject}"
    as_title = f" as {case.title}" if case.title else ""
    missing = "an interest, request, receipt or instruction" if names <= {"preparer", "approver"} else \
        "an own benefit in a contradicted amount, account or date"
    return f"{did}{as_title}; no document shows {missing}"


def _entry_count(case: "CaseFile", role_name: str) -> int:
    role = next((r for r in case.roles if r.role == role_name), None)
    if role is None:
        return 0
    entries = set(role.entry_ids)
    facts = {f.fact_id: f for f in case.supporting}
    for fid in role.fact_ids:
        if fid in facts:
            entries |= set(facts[fid].entry_ids) & set(case.hypothesis.entry_ids)
    return len(entries)


def evidence_points(items: list[EvidenceItem]) -> int:
    """1/3/9/27 per supporting item by level; level 1 capped at 2 points, level 2 at 6. Display only."""
    totals = {level: 0 for level in LEVEL_POINTS}
    for item in items:
        if item.kind == "supporting":
            totals[item.level] += LEVEL_POINTS[item.level]
    return sum(min(v, LEVEL_CAPS.get(level, v)) for level, v in totals.items())


COMPONENT_LEVEL = {"contradiction": 4, "own_benefit": 3, "knowledge": 3, "motive": 3, "decision": 2}
ROLE_TEXT = {**VERBS, "owner_or_director": "is named as owner or director of the counterparty",
             "undeclared_interest": "has an undeclared interest in the counterparty"}


def evidence_items(case: "CaseFile") -> list[EvidenceItem]:
    hyp = case.hypothesis
    subject = hyp.subject_name or hyp.subject_id or "the counterparty"
    facts = {f.fact_id: f for f in case.supporting}
    who = case.person_name or case.person_id
    items: list[EvidenceItem] = []
    for lr in hyp.leads:
        items.append(EvidenceItem(kind="supporting", source="history", level=1,
                                  ref={"type": "entries", "entry_ids": lr.entry_ids},
                                  summary=f"Ledger signal {lr.pattern} on {len(lr.entry_ids)} entries for {subject} "
                                          f"(strength {lr.strength:.2f})."))
    for c in case.components:
        doc = c.document_ids[0] if c.document_ids else None
        items.append(EvidenceItem(kind="supporting", source="document" if doc else "history",
                                  level=COMPONENT_LEVEL[c.name],
                                  ref={"type": "document", "document_id": doc, "document_ids": c.document_ids,
                                       "fact_ids": c.fact_ids, "entry_ids": c.entry_ids,
                                       "locator": next((facts[i].locator for i in c.fact_ids if i in facts), "")}
                                  if doc else {"type": "entries", "entry_ids": c.entry_ids},
                                  summary=f"{c.name.replace('_', ' ').capitalize()}: {c.summary}."))
    for role in case.roles:
        if role.role in ("preparer", "approver", "declared_interest", "undeclared_interest"):
            continue
        for fid in role.fact_ids[:1]:
            f = facts.get(fid)
            if f is None or f.person_id != case.person_id:
                continue
            items.append(EvidenceItem(kind="supporting", source="document", level=2,
                                      ref={"type": "document", "document_id": f.document_id, "locator": f.locator,
                                           "entry_ids": f.entry_ids},
                                      summary=f"{f.doc_kind} {f.document_id}: {who} {ROLE_TEXT.get(role.role, role.role)}: "
                                              f"\"{f.quote}\"."))
    for m in case.motive_facts:
        items.append(EvidenceItem(kind="supporting", source="document", level=3,
                                  ref={"type": "document", "document_id": m.document_id, "locator": m.locator},
                                  summary=f"{m.doc_kind} {m.document_id} states a motive: \"{m.quote}\"."))
    for c in case.counter:
        items.append(EvidenceItem(kind="counter", source=c.source, level=max(1, min(4, c.level)), ref=c.ref,
                                  summary=c.question))
    return items


def assess(case: "CaseFile", ctx: HypContext, received: set[str]) -> "CaseFile":
    """Compute components and counter-facts from the hypothesis context, then the status."""
    case.components = components(case, ctx)
    comp_docs = {d for c in case.components for d in c.document_ids}
    case.received = sorted(set(case.received) | (comp_docs & received))
    case.counter, case.checks_answered = counters(case, ctx)
    return refresh(case)
