"""Hypotheses, case files and the accusation gate.

A hypothesis groups every lead about one subject (counterparty or payee) and one scheme. A case
file is one person on one hypothesis: their roles (see `auditclue.roles`), the facts behind them,
counter-facts (the decoy checklist) and gaps. `gate(case)` decides whether the records are strong
enough to accuse; nothing here sends anything.

Gate (all must hold):
  a. a very strong or strong role established by a fact from a document in our PBC log, naming the
     person by ID or exact name (`person_id` set). Preparer and approver roles never qualify;
  b. one independent confirmation from another source: a ledger lead on the hypothesis with
     strength >= LEDGER_SIGNAL_MIN, or a received fact of a different document kind (another
     document of the same kind, or another fact of the same document, is the same source), or a
     registry row not derived from the fact used for (a);
  c. no counter-fact without an auditor's answer (`answer_counter`); the LLM never answers one;
  d. the document used for (a) was returned for an entry of this hypothesis.
Schemes with no cash benefit (period-end sales, costs booked as assets, manual journals) cannot pass
through (a): they need a caller-flagged motive fact plus a received document, on a hypothesis entry,
showing the person requested or instructed the booking, from a different document than the motive.

LEDGER_SIGNAL_MIN = 0.4. Lead strength is 0.5*extremity + 0.3*money + 0.2*repetition
(`auditclue.leads.strength`), and a finder caps a single uncorroborated occurrence at 0.3
(`fast_payment.SINGLE_CAP`). 0.4 is the lowest round value above that cap: a lone weak occurrence
never confirms, while a pattern fully past its threshold (extremity 1 -> 0.5 on its own) or a
moderately extreme repeated one does.
"""

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.models import Lead
from auditclue.people import PeopleGraph, ref_id
from auditclue.roles import (
    MEDIUM,
    RANK,
    STRONG,
    EntryPeople,
    Role,
    derive_roles,
    related_facts,
    resolved,
)

__all__ = [
    "LEDGER_SIGNAL_MIN",
    "CaseFile",
    "CounterFact",
    "EntryPeople",
    "EvidenceItem",
    "Hypothesis",
    "Role",
    "answer_counter",
    "build_cases",
    "counter_check",
    "evidence_points",
    "gate",
    "group_leads",
    "load_pbc_log",
    "refresh",
]

LEDGER_SIGNAL_MIN = 0.4
SubjectKind = Literal["supplier", "customer", "employee", "landlord", "lender", "internal", "unknown"]
SUBJECT_KINDS = ("supplier", "customer", "employee", "landlord", "lender", "internal", "unknown")
SCHEME_OF_PATTERN = {"fast_payment": "fast_payment", "duplicate_payment": "duplicate_payments",
                     "split_under_limit": "split_purchases"}
SCHEME_SUBJECT = {"fast_payment": "supplier", "duplicate_payments": "supplier", "split_purchases": "supplier",
                  "phantom_supplier": "supplier", "price_drift": "supplier", "ghost_payroll": "employee",
                  "expense_claims": "employee", "period_end_sales": "customer"}
NO_CASH = re.compile(r"period_end|cut_?off|costs_as_assets|capitali[sz]|manual_journal", re.IGNORECASE)
CONTROL = re.compile(r"split|over_limit|self_approv|self_or_over", re.IGNORECASE)
REVERSAL_TEXT = re.compile(r"revers|correct|void|credit|refund|cancel", re.IGNORECASE)
REVERSAL_DOC = re.compile(r"credit_note|adjustment|reversal", re.IGNORECASE)
APPROVER_ONLY = "approver only: needs a document showing interest or benefit"
LEVEL_POINTS = {1: 1, 2: 3, 3: 9, 4: 27}
LEVEL_CAPS = {1: 2, 2: 6}


class LeadRef(BaseModel):
    lead_id: str
    pattern: str
    strength: float
    entry_ids: list[str]


class Hypothesis(BaseModel):
    hypothesis_id: str
    subject_id: str
    subject_kind: SubjectKind
    scheme: str
    lead_ids: list[str]
    entry_ids: list[str]
    subject_name: str = ""
    leads: list[LeadRef] = Field(default_factory=list)
    innocent_checks: list[str] = Field(default_factory=list)
    candidate_person_ids: list[str] = Field(default_factory=list)

    @property
    def no_cash(self) -> bool:
        return bool(NO_CASH.search(self.scheme))

    @property
    def control_violation(self) -> bool:
        return bool(CONTROL.search(self.scheme))


class CounterFact(BaseModel):
    counter_id: str
    kind: Literal["declared_interest", "delegation", "reversal", "llm_explanation"]
    question: str
    source: Literal["registry", "history", "document"]
    level: int
    ref: dict = Field(default_factory=dict)
    fact_ids: list[str] = Field(default_factory=list)


class EvidenceItem(BaseModel):
    kind: Literal["supporting", "counter"]
    source: Literal["registry", "history", "document"]
    level: int = Field(ge=1, le=4)
    summary: str
    ref: dict = Field(default_factory=dict)


class CaseFile(BaseModel):
    person_id: str
    hypothesis_id: str
    lead_id: str
    role: str = ""  # the strongest role
    roles: list[Role] = Field(default_factory=list)
    supporting: list[Fact] = Field(default_factory=list)
    counter: list[CounterFact] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    status: Literal["open", "ready", "cleared", "held"] = "open"
    reasons: list[str] = Field(default_factory=list)
    answers: dict[str, str] = Field(default_factory=dict)
    not_to_blame: str | None = None
    hypothesis: Hypothesis
    received: list[str] = Field(default_factory=list)  # supporting/motive document ids in our PBC log
    motive_facts: list[Fact] = Field(default_factory=list)
    person_name: str = ""
    title: str = ""

    def role_names(self) -> set[str]:
        return {r.role for r in self.roles}

    def contract_roles(self) -> list[str]:
        names = self.role_names()
        out = []
        if "preparer" in names:
            out.append("preparer")
        if "approver" in names:
            out.append("approver")
        if names & {"payee", "account_holder"}:
            out.append("beneficiary")
        shares = any(r.role == "account_holder" and "shares" in r.note for r in self.roles)
        if names & {"owner_or_director", "undeclared_interest", "declared_interest"} or shares:
            out.append("interested_party")
        return out

    def evidence(self) -> list[EvidenceItem]:
        return _evidence(self)

    def evidence_points(self) -> int:
        return evidence_points(self.evidence())


# ---------------------------------------------------------------- hypotheses


def _subject(counterparty: str) -> tuple[str, str]:
    """("Name (id)") -> (id, name); a bare text is both."""
    sid = ref_id(counterparty)
    name = re.sub(r"\s*\([^()]*\)\s*$", "", counterparty).strip()
    return (sid or name, name)


def _subject_kind(subject_id: str, scheme: str, people: PeopleGraph | None) -> str:
    if not subject_id:
        return "unknown"
    prefix = re.match(r"[A-Za-z]+", subject_id)
    if prefix and prefix.group(0).lower() in SUBJECT_KINDS:
        return prefix.group(0).lower()
    if people is not None and people.by_id(subject_id):
        return "employee"
    return SCHEME_SUBJECT.get(scheme, "unknown")


def group_leads(leads: list[Lead], people: PeopleGraph | None = None) -> list[Hypothesis]:
    """Same counterparties + same pattern -> one hypothesis; a lead with no counterparty stands alone."""
    groups: dict[tuple, list[Lead]] = {}
    for lead in leads:
        key = (lead.pattern, tuple(sorted(lead.counterparties))) if lead.counterparties else (lead.pattern, lead.lead_id)
        groups.setdefault(key, []).append(lead)
    out = []
    for key, members in groups.items():
        scheme = SCHEME_OF_PATTERN.get(members[0].pattern, members[0].pattern)
        subject_id, subject_name = _subject(members[0].counterparties[0]) if members[0].counterparties else ("", "")
        digest = hashlib.sha1(json.dumps([scheme, list(key[1]) if isinstance(key[1], tuple) else key[1]])
                              .encode()).hexdigest()[:10]
        out.append(Hypothesis(
            hypothesis_id=f"H-{digest}", subject_id=subject_id, subject_name=subject_name, scheme=scheme,
            subject_kind=_subject_kind(subject_id, scheme, people),
            lead_ids=[m.lead_id for m in members],
            entry_ids=list(dict.fromkeys(e for m in members for e in m.entry_ids)),
            leads=[LeadRef(lead_id=m.lead_id, pattern=m.pattern, strength=m.strength, entry_ids=m.entry_ids)
                   for m in members],
            innocent_checks=list(dict.fromkeys(c for m in members for c in m.innocent_checks)),
            candidate_person_ids=list(dict.fromkeys(p for m in members for p in m.candidate_person_ids)),
        ))
    return out


# ---------------------------------------------------------------- building cases


def load_pbc_log(path: Path) -> tuple[set[str], dict[str, str]]:
    """(document ids we received, entry id -> reason for each unavailable document) from pbc.jsonl."""
    received: set[str] = set()
    unavailable: dict[str, str] = {}
    if not Path(path).exists():
        return received, unavailable
    for line in Path(path).read_text().splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        received |= {d["document_id"] for d in record.get("documents") or [] if d.get("document_id")}
        for item in record.get("unavailable") or []:
            if isinstance(item, dict):
                entry = item.get("entry_id") or item.get("transaction_id") or ""
                reason = item.get("reason") or item.get("status") or "unavailable"
            else:
                entry, reason = str(item), "unavailable"
            for e in [entry] if entry else record.get("entry_ids") or []:
                unavailable[e] = reason
    return received, unavailable


def build_cases(leads: list[Lead], facts: list[Fact], people: PeopleGraph, *,
                received: set[str] | None = None, entry_people: dict[str, EntryPeople] | None = None,
                unavailable: dict[str, str] | None = None,
                motive_fact_ids: set[str] | None = None) -> list[CaseFile]:
    """One case per (person, hypothesis), already evaluated.

    `received`: document ids from our PBC log (none -> no document can satisfy the gate).
    `entry_people`: entry id -> who keyed and approved it (ledger), see `load_entry_people`.
    `unavailable`: entry id -> reason a document was not served (recorded as a gap only).
    `motive_fact_ids`: facts the caller flags as motive (board papers, covenants, incentives).
    """
    received = set(received or ())
    motive_ids = set(motive_fact_ids or ())
    cases = []
    for hyp in group_leads(leads, people):
        related = related_facts(hyp.entry_ids, hyp.subject_id, hyp.subject_name, facts)
        result = derive_roles(hyp.entry_ids, hyp.subject_id, hyp.subject_kind, hyp.subject_name, related,
                              people, entry_people)
        gaps = list(result.gaps) + [f"{e}: {reason} (a missing document is a gap, not evidence)"
                                    for e, reason in (unavailable or {}).items() if e in hyp.entry_ids]
        motives = [f for f in facts if f.fact_id in motive_ids]  # the caller vouches for their relevance
        reversals = [f for f in related if set(f.entry_ids) & set(hyp.entry_ids) and _is_reversal(f)]
        persons = list(dict.fromkeys([*hyp.candidate_person_ids, *result.roles]))
        for pid in persons:
            roles = result.roles.get(pid, [])
            fact_ids = list(dict.fromkeys(fid for r in roles for fid in r.fact_ids))
            supporting = [result.facts[fid] for fid in fact_ids if fid in result.facts]
            own_motives = [f for f in motives if f.person_id in (None, pid)]
            person = people.by_id(pid)
            case = CaseFile(
                person_id=pid, hypothesis_id=hyp.hypothesis_id, hypothesis=hyp,
                lead_id=max(hyp.leads, key=lambda lr: lr.strength).lead_id if hyp.leads else "",
                role=roles[0].role if roles else "", roles=roles, supporting=supporting, gaps=gaps,
                motive_facts=own_motives,
                received=sorted({f.document_id for f in supporting + own_motives if f.document_id in received}),
                person_name=person.name if person else "", title=person.title if person else "",
            )
            case.counter = _counters(case, people, entry_people or {}, reversals)
            refresh(case)
            cases.append(case)
    return cases


def load_entry_people(db, entry_ids: list[str]) -> dict[str, EntryPeople]:
    """Preparer, approver and posting date per entry from the ledger `entries` table (free)."""
    from auditclue.leads import query_rows, sql_list
    from auditclue.people import table_columns

    columns = table_columns(db).get("entries", set())
    if "entry_number" not in columns or not entry_ids:
        return {}
    prep = "toString(preparer_id)" if "preparer_id" in columns else "''"
    appr = "toString(approver_id)" if "approver_id" in columns else "''"
    posted = "toString(posting_date)" if "posting_date" in columns else "''"
    rows = query_rows(db, f"SELECT entry_number, any({prep}) AS p, any({appr}) AS a, any({posted}) AS d FROM entries "
                          f"WHERE entry_number IN {sql_list(entry_ids)} GROUP BY entry_number")
    return {r["entry_number"]: EntryPeople(r["p"].strip(), r["a"].strip(), r["d"][:10]) for r in rows}


def _is_reversal(fact: Fact) -> bool:
    if REVERSAL_DOC.search(fact.doc_kind):
        return True
    return bool(fact.label and re.search(r"status|revers", fact.label, re.IGNORECASE)
                and re.search(r"revers|void|cancel", fact.value or "", re.IGNORECASE))


def _cid(*parts) -> str:
    return "C-" + hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:10]


def _counters(case: CaseFile, people: PeopleGraph, entry_people: dict[str, EntryPeople],
              reversals: list[Fact]) -> list[CounterFact]:
    hyp, out = case.hypothesis, []
    subject = hyp.subject_name or hyp.subject_id
    for role in case.roles:
        if role.role != "declared_interest":
            continue
        for ref in role.registry_refs:
            out.append(CounterFact(
                counter_id=_cid("declared", case.person_id, hyp.hypothesis_id, ref.get("row")), kind="declared_interest",
                source="registry", level=3, ref={"type": "row", **ref},
                question=f"{case.person_id} declared an interest in {subject} on the disclosures register "
                         f"(filed {ref.get('filed_on') or 'date not given'}: {ref.get('note') or 'nature not given'}). "
                         f"Is this the declared look-alike rather than a concealed interest?"))
        for fid in role.fact_ids:
            f = next(x for x in case.supporting if x.fact_id == fid)
            out.append(CounterFact(
                counter_id=_cid("declared", case.person_id, fid), kind="declared_interest", source="document", level=3,
                fact_ids=[fid], ref={"type": "document", "document_id": f.document_id, "locator": f.locator},
                question=f"{f.doc_kind} {f.document_id} records an interest declared by {case.person_id} in {subject}. "
                         f"Is this the declared look-alike rather than a concealed interest?"))
    approver = next((r for r in case.roles if r.role == "approver"), None)
    if approver and hyp.control_violation:
        dates = {entry_people[e].posting_date for e in approver.entry_ids if e in entry_people}
        dates |= {f.date[:10] for f in case.supporting if f.fact_id in approver.fact_ids and f.date}
        seen = set()
        for day in sorted(d for d in dates if d):
            try:
                rows = people.delegations_to(case.person_id, date.fromisoformat(day))
            except ValueError:
                continue
            for row in rows:
                index = people.delegations.index(row) + 1
                if index in seen:
                    continue
                seen.add(index)
                out.append(CounterFact(
                    counter_id=_cid("delegation", case.person_id, hyp.hypothesis_id, index), kind="delegation",
                    source="registry", level=2, ref={"type": "row", "file": "delegations", "row": index},
                    question=f"A delegation from {row.get('from')} to {case.person_id} was valid on {day} "
                             f"(scope: {row.get('scope') or 'not given'}). Does that delegation cover these approvals?"))
    for check in hyp.innocent_checks:
        if REVERSAL_TEXT.search(check):
            out.append(CounterFact(
                counter_id=_cid("reversal-check", hyp.hypothesis_id, check), kind="reversal", source="history", level=1,
                ref={"type": "entries", "entry_ids": hyp.entry_ids},
                question=f"Was any entry reversed or corrected later? Lead check: {check}"))
    by_doc: dict[str, list[Fact]] = {}
    for f in reversals:  # one counter per document, citing all of its facts
        by_doc.setdefault(f.document_id, []).append(f)
    for doc, items in by_doc.items():
        f = items[0]
        out.append(CounterFact(
            counter_id=_cid("reversal", hyp.hypothesis_id, doc), kind="reversal", source="document", level=4,
            fact_ids=[x.fact_id for x in items], ref={"type": "document", "document_id": doc, "locator": f.locator},
            question=f"{f.doc_kind} {doc} may reverse or correct {', '.join(f.entry_ids)} "
                     f"(\"{'; '.join(x.quote for x in items[:3])}\"). Was the entry corrected (an honest mistake)?"))
    return list({c.counter_id: c for c in out}.values())


# ---------------------------------------------------------------- the gate


def _strong(role: Role) -> bool:
    return RANK[role.strength] >= RANK[STRONG] and role.role not in ("preparer", "approver", "declared_interest")


def gate(case: CaseFile) -> tuple[bool, list[str]]:
    """(ready, reasons). Reasons explain every rule that fails (empty when ready)."""
    hyp = case.hypothesis
    facts = {f.fact_id: f for f in case.supporting}
    received = set(case.received)
    entries = set(hyp.entry_ids)
    reasons: list[str] = []
    names = case.role_names()

    def held(f: Fact) -> bool:
        return f.document_id in received

    if hyp.no_cash:
        reasons += _no_cash_reasons(case, facts, held, entries)
    else:
        strong = [r for r in case.roles if _strong(r)]
        if not strong:
            present = ", ".join(sorted(names)) or "none"
            reasons.append(f"no very strong or strong role (roles: {present})")
            if names and names <= {"preparer"}:
                reasons.append("preparer only: keying an entry never supports an accusation on its own")
            elif "approver" in names and hyp.control_violation:
                reasons.append(APPROVER_ONLY)
            elif "approver" in names and names <= {"preparer", "approver"}:
                reasons.append("approver/preparer only: approving or keying needs a control violation and a "
                               "document showing interest or benefit")
        else:
            best: list[str] | None = None
            for role in strong:
                for fid in role.fact_ids:
                    f = facts.get(fid)
                    if f is None:
                        continue
                    fails = _anchor_failures(f, role, case, facts, held, entries)
                    if not fails:
                        best = []
                        break
                    if best is None or len(fails) < len(best):
                        best = fails
                if best == []:
                    break
            if best is None:
                reasons.append("strong roles rest on registry rows only; a document from the PBC log is needed")
            else:
                reasons += best

    for counter in case.counter:
        if not case.answers.get(counter.counter_id, "").strip():
            reasons.append(f"unanswered counter-fact {counter.counter_id} ({counter.kind}): {counter.question}")
    return (not reasons, reasons)


def _anchor_failures(f: Fact, role: Role, case: CaseFile, facts: dict[str, Fact], held, entries: set[str]) -> list[str]:
    fails = []
    where = f"{role.role} via {f.doc_kind} {f.document_id}"
    if not resolved(f) or f.person_id != case.person_id:
        fails.append(f"{where}: the person is not identified by ID or exact name")
    if getattr(f, "unverified_quote", False):
        fails.append(f"{where}: the quote is unverified (LLM fact from a document with no checkable text)")
    if not held(f):
        fails.append(f"{where}: the document is not in our PBC log")
    if not entries & set(f.entry_ids):
        fails.append(f"{where}: the document does not cite an entry of this hypothesis")
    if not _confirmed(f, case, facts, held):
        fails.append(f"{where}: no independent confirmation (ledger lead >= {LEDGER_SIGNAL_MIN}, a document of "
                     f"another kind, or a registry row)")
    return fails


def _confirmed(anchor: Fact, case: CaseFile, facts: dict[str, Fact], held) -> bool:
    if any(lr.strength >= LEDGER_SIGNAL_MIN for lr in case.hypothesis.leads):
        return True
    for role in case.roles:
        if role.role in ("preparer", "approver", "declared_interest"):
            continue
        if role.registry_refs and anchor.fact_id not in role.fact_ids:
            return True
        if RANK[role.strength] < RANK[MEDIUM]:
            continue
        for fid in role.fact_ids:
            f = facts.get(fid)
            if f and held(f) and resolved(f) and f.person_id == case.person_id \
                    and f.document_id != anchor.document_id \
                    and f.doc_kind != anchor.doc_kind:
                return True
    return False


def _no_cash_reasons(case: CaseFile, facts: dict[str, Fact], held, entries: set[str]) -> list[str]:
    decisions = [facts[fid] for r in case.roles if r.role in ("requester", "instructed")
                 for fid in r.fact_ids if fid in facts]
    decisions = [f for f in decisions if resolved(f) and f.person_id == case.person_id and held(f)
                 and entries & set(f.entry_ids) and not getattr(f, "unverified_quote", False)]
    reasons = []
    if not decisions:
        reasons.append("no cash benefit in this scheme: needs a document from our PBC log, on an entry of this "
                       "hypothesis, showing the person decided or instructed the booking (keying or approving "
                       "is not enough)")
    motives = [m for m in case.motive_facts if held(m)]
    if not motives:
        reasons.append("no cash benefit in this scheme: needs a motive fact (board papers, loan covenants or "
                       "incentive statements)")
    elif decisions and not any(m.document_id != d.document_id for m in motives for d in decisions):
        reasons.append("the motive and the instruction come from one document; they must be independent")
    return reasons


def refresh(case: CaseFile) -> CaseFile:
    """Re-evaluate status, reasons and the not-to-blame sentence."""
    ready, reasons = gate(case)
    unanswered = {c.kind for c in case.counter if not case.answers.get(c.counter_id, "").strip()}
    other_strong = [r for r in case.roles if _strong(r) and r.role != "owner_or_director"]
    if "declared_interest" in unanswered and not other_strong:
        case.status = "cleared"
    elif "llm_explanation" in unanswered:
        case.status = "held"
    elif ready:
        case.status = "ready"
    else:
        case.status = "open"
    case.reasons = reasons
    case.not_to_blame = _not_to_blame(case)
    return case


def answer_counter(case: CaseFile, counter_id: str, text: str) -> CaseFile:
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


def counter_check(case: CaseFile, llm) -> list[str]:
    """Ask the LLM for innocent explanations; each one becomes a counter-fact needing an auditor's answer
    and sets status `held`. It can only hold a case back. With llm=None nothing happens."""
    if llm is None:
        return []
    lines = [f"- [{f.doc_kind}] {f.quote}" for f in case.supporting + case.motive_facts]
    result = llm.extract([COUNTER_PROMPT, "\n".join(lines) or "(no documents)"], InnocentExplanations)
    found = [t.strip() for t in getattr(result, "explanations", []) if t and t.strip()]
    found = list(dict.fromkeys(found))
    existing = {c.counter_id for c in case.counter}
    for text in found:
        cid = _cid("llm", case.person_id, case.hypothesis_id, text)
        if cid not in existing:
            case.counter.append(CounterFact(counter_id=cid, kind="llm_explanation", source="document", level=1,
                                            question=f"Possible innocent explanation: {text}"))
    refresh(case)
    if found and case.status == "ready":  # defensive: an explanation can never leave a case ready
        case.status = "held"
    return found


# ---------------------------------------------------------------- evidence and explanations


def evidence_points(items: list[EvidenceItem]) -> int:
    """1/3/9/27 per supporting item by level; level 1 capped at 2 points, level 2 at 6. Display only."""
    totals = {level: 0 for level in LEVEL_POINTS}
    for item in items:
        if item.kind == "supporting":
            totals[item.level] += LEVEL_POINTS[item.level]
    return sum(min(v, LEVEL_CAPS.get(level, v)) for level, v in totals.items())


ROLE_LEVEL = {"owner_or_director": 3, "pressed_for_payment": 3, "requester": 2, "onboarder": 2,
              "changed_master_data": 2, "instructed": 2}
ROLE_TEXT = {
    "requester": "requested the purchase", "receiver": "accepted the goods", "onboarder": "brought the counterparty in",
    "changed_master_data": "changed master data", "owner_or_director": "is named as owner or director of the counterparty",
    "account_holder": "holds the bank account the money went to", "payee": "is named as the payee",
    "pressed_for_payment": "asked for payment", "instructed": "instructed the booking",
    "undeclared_interest": "has an interest in the counterparty",
}


def _evidence(case: CaseFile) -> list[EvidenceItem]:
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
    for role in case.roles:
        if role.role in ("preparer", "declared_interest"):
            continue
        if role.role == "approver":
            if hyp.control_violation and role.entry_ids:
                items.append(EvidenceItem(kind="supporting", source="history", level=2,
                                          ref={"type": "entries", "entry_ids": role.entry_ids},
                                          summary=f"{who} approved {len(role.entry_ids)} entries flagged as {hyp.scheme}."))
            continue
        if role.role == "undeclared_interest":
            items.append(EvidenceItem(kind="supporting", source="registry", level=2,
                                      ref={"type": "row", **role.registry_refs[0]} if role.registry_refs else {},
                                      summary=f"The disclosures register holds no declaration by {who} of the "
                                              f"proven interest in {subject}."))
            continue
        level = ROLE_LEVEL.get(role.role, 2)
        if role.role in ("account_holder", "payee"):
            level = 4 if role.strength == "very_strong" else 2
        if role.role == "receiver":
            level = 4 if role.strength == STRONG else 2
        seen_docs = set()
        for fid in role.fact_ids:
            f = facts.get(fid)
            if f is None or f.person_id != case.person_id or f.document_id in seen_docs:
                continue
            seen_docs.add(f.document_id)
            note = f" ({role.note})" if role.note else ""
            items.append(EvidenceItem(kind="supporting", source="document", level=level,
                                      ref={"type": "document", "document_id": f.document_id, "locator": f.locator,
                                           "entry_ids": f.entry_ids},
                                      summary=f"{f.doc_kind} {f.document_id}: {who} {ROLE_TEXT.get(role.role, role.role)}"
                                              f"{note}: \"{f.quote}\"."))
    for m in case.motive_facts:
        items.append(EvidenceItem(kind="supporting", source="document", level=3,
                                  ref={"type": "document", "document_id": m.document_id, "locator": m.locator},
                                  summary=f"{m.doc_kind} {m.document_id} states a motive: \"{m.quote}\"."))
    for c in case.counter:
        items.append(EvidenceItem(kind="counter", source=c.source, level=c.level, ref=c.ref, summary=c.question))
    return items


def _not_to_blame(case: CaseFile) -> str | None:
    if case.status in ("ready", "held"):
        return None
    hyp = case.hypothesis
    subject = hyp.subject_name or hyp.subject_id or "the counterparty"
    names = case.role_names()
    if case.status == "cleared":
        declared = next(r for r in case.roles if r.role == "declared_interest")
        ref = declared.registry_refs[0] if declared.registry_refs else {}
        when = f" (filed {ref['filed_on']})" if ref.get("filed_on") else ""
        return (f"declared an interest in {subject} on the disclosures register{when}, as the rules require; "
                f"a declared interest is the innocent look-alike, not a concealed one")
    if names - {"preparer", "approver"}:
        return None
    if "approver" in names and hyp.control_violation:
        return None
    as_title = f" as {case.title}" if case.title else ""
    keyed = _entry_count(case, "preparer")
    approved = _entry_count(case, "approver")
    parts = []
    if keyed:
        parts.append(f"keyed {keyed} entr{'y' if keyed == 1 else 'ies'}")
    if approved:
        parts.append(f"approved {approved} entr{'y' if approved == 1 else 'ies'}")
    did = " and ".join(parts) if parts else f"is named on the ledger lines for {subject}"
    return f"{did}{as_title}; no document shows an interest, request, receipt or instruction"


def _entry_count(case: CaseFile, role_name: str) -> int:
    role = next((r for r in case.roles if r.role == role_name), None)
    if role is None:
        return 0
    entries = set(role.entry_ids)
    facts = {f.fact_id: f for f in case.supporting}
    for fid in role.fact_ids:
        if fid in facts:
            entries |= set(facts[fid].entry_ids) & set(case.hypothesis.entry_ids)
    return len(entries)
