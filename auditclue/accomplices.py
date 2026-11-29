"""Task 37: the second person in a pair. Run after the cases of a hypothesis are assessed (`build_cases`).

The gate makes ONE person per case ready: contradiction + own benefit + knowledge. In a pair the act sits with one
person and the benefit or the false confirmation with the other (requester + stores receiver, sales rep + releaser,
preparer + approver, an executive instructing a clerk). This module examines, for every case that is `ready` or
`strong_candidate` (the primary), every OTHER person with an acting role on the case's held documents or on its ledger
entries, and classifies each one. It never makes anyone ready and never touches route A or route B.

Decision table (per person q, per primary P):

| q's acts on the held documents / entries                                   | corroboration (any one)  | verdict |
|----------------------------------------------------------------------------|--------------------------|---------|
| a confirmation or override BY q that another held record contradicts (FC)  | REP, MSG or BEN          | accomplice_candidate (peer) |
| FC                                                                         | none                     | not_examined (documents that settle it) |
| a written instruction from q (P's superior) to P naming the act, before it | -                        | accomplice_candidate (instructing_superior), and a review note on P |
| q prepared an entry a statement cross-check finds unsupported, on P's (or anyone's) written instruction | the instruction | accomplice_candidate (instructed_preparer) |
| no FC; the gate cleared q's own case with a documented reason              | -                        | cleared (the gate's reason) |
| no FC; every act of q has a documented reason (below)                      | -                        | cleared (the reason, cited) |
| anything else                                                              | -                        | not_examined (documents that settle it) |

FC (a confirmation contradicted by another held record): a goods receipt q accepted for a goods order whose stores log
holds no entry (and other receipts of the category do carry one, or none is held to compare); a cross-check
contradiction that names q's own confirmation (count against movements, approval of a claim above its receipt, ...);
an approval above q's approval limit with no delegation valid on its date. An approval "recorded by" someone else whose
own change-log row set it is not q's act at all.
Corroboration: REP the same pair (P acted, q confirmed falsely) on >= 2 distinct subjects, never counted when every
repeated act is an approval by P's line manager or by the only approver of P's department; MSG q's own message that
instructs or asserts (task 23 filters: no question, negation, acknowledgement, forward, quoted text) about the case;
BEN an account paid on P's scheme entries tied to q (L1/L2 links of `AccountIndex.tied`, own or household account),
q owning or directing the subject, or q and P sharing a household.
Documented reasons: approved within the approval limit (authority matrix or personnel file) with no FC; their name
used by someone else per the change log; a receipt the stores log confirms; a services order (no stores entry
expected); keyed or paid after a goods receipt or approval signed by someone else, or on someone else's written
request; a change the change log records as made at someone else's request.
Task 49: acting on a written request clears only an act within the person's routine role on an entry that has the
support such an entry normally carries. A preparer of an entry an unexplained statement cross-check finds unsupported
(a round manual journal with no support at a period end, ...) on someone's written instruction is an accomplice
candidate (never automatic): the instruction is what they knew. When the instructing superior's own case on the
hypothesis is a strong candidate too, the superior is the primary and the instructed person's strong case is marked
as their accomplice (`accomplice_of`, kind instructed_preparer); a ready case is never changed.

Accomplice candidates become `strong_candidate` cases (their own case on the hypothesis; one is opened when they had
none), with the components that show their act, the contradicting record and the corroboration, and
`accomplice_of` naming the primary: promotable only through the human promotion path. The verdicts are on the
primary's case (`accomplices`); `accuse` lists in "Not to blame" only people classified `cleared`.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from auditclue.facts import Fact
from auditclue.gate import (
    ACKNOWLEDGED,
    FORWARD,
    NEGATED,
    QUESTION,
    QUOTED,
    QUOTED_TAIL,
    SENTENCE_END,
    Component,
    HypContext,
    MismatchRef,
    instructs_or_asserts,
    own_assertions,
    parse_change,
    read_mismatch,
)
from auditclue.people import normalise, ref_id
from auditclue.instructions import asked_to_check
from auditclue.roles import KIND_ROLE, Role, established, resolved

if TYPE_CHECKING:  # pragma: no cover
    from auditclue.cases import CaseFile, Hypothesis

PRIMARY = ("ready", "strong_candidate")
CONFIRM_KINDS = ("received_by", "logged_by", "released_by", "counted_by", "approved_by", "overridden_by")
KEY_KINDS = ("prepared_by", "entered_by", "approval_recorded_by")
ACT_KINDS = CONFIRM_KINDS + KEY_KINDS + ("changed_by", "requested_by", "onboarded_by")
VERB = {"received_by": "accepted the goods on", "logged_by": "logged", "released_by": "released",
        "counted_by": "signed the count", "approved_by": "approved", "overridden_by": "overrode",
        "prepared_by": "prepared", "entered_by": "keyed", "approval_recorded_by": "recorded the approval of",
        "changed_by": "changed", "requested_by": "requested", "onboarded_by": "onboarded",
        "ledger_preparer": "keyed", "ledger_approver": "approved"}
NEW_ROLE = {"logged_by": "logger", "released_by": "releaser", "counted_by": "counter"}
SERVICES = re.compile(r"servic", re.IGNORECASE)
STORES_DOC = re.compile(r"stock|stores|warehouse|inventory", re.IGNORECASE)
AMOUNT_LABEL = re.compile(r"total|amount|invoice|net|gross|due|paid out", re.IGNORECASE)
LIMIT_LABEL = re.compile(r"approval limit", re.IGNORECASE)
APPROVAL_WORD = re.compile(r"\bapprov", re.IGNORECASE)
# a sender's own assertion that the confirmed event happened (MSG), in addition to the task 23 instructions
ASSERTS = re.compile(r"\b(i|we)\s+(have\s+)?(signed|accepted|received|counted|checked|confirmed|released|approved)\b"
                     r"|\b(signed for|has arrived|have arrived|arrived|was delivered|were delivered|delivered in full|"
                     r"all present|in stock|on site|is complete|are complete|goods are here)\b", re.IGNORECASE)
SUPERIOR_DEPTH = 4
PREPARE_KINDS = ("prepared_by", "ledger_preparer", "approval_recorded_by", "entered_by", "changed_by")


# ---------------------------------------------------------------- small readers


def _amount(text) -> Decimal | None:
    try:
        value = Decimal(str(text).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


def _day(f: Fact | None) -> str:
    return ((f.date or "") if f is not None else "")[:10]


def _name(ctx: HypContext, pid: str) -> str:
    person = ctx.people.by_id(pid) if ctx.people is not None else None
    return (person.name if person else "") or pid


def _who(ctx: HypContext, pid: str) -> str:
    return f"{_name(ctx, pid)} ({pid})"


def _sorted(facts) -> list[Fact]:
    return sorted({f.fact_id: f for f in facts}.values(), key=lambda f: (f.document_id, f.fact_id))


def own_sentences(f: Fact) -> list[str]:
    """The sentences of the person's own message or statement with the task 23 filters applied (no question, no
    negation, no acknowledgement; forwards, quoted text and replied-to tails cut off; From must be the person) that
    instruct or assert a change (`gate.instructs_or_asserts`, the task 49 grammar) or assert the confirmed event
    (`ASSERTS`)."""
    said = own_assertions(f)
    if said:
        return said
    sender = f.details.get("From") or ""
    name = normalise(f.subject_name or "")  # task 49 (review 2): an empty name never matches every sender
    if sender and f.person_id and f.person_id not in sender and (not name or name not in normalise(sender)):
        return []
    subject = (f.details.get("Subject") or "").strip()
    body = f.quote or ""
    if FORWARD.search(subject) or FORWARD.search(body):
        return []
    cut = QUOTED_TAIL.search(body)
    body = QUOTED.sub(" ", body[:cut.start()] if cut else body)
    kept = [s.strip() for s in SENTENCE_END.split(body) if s and s.strip()]
    kept = [s for s in kept if not QUESTION.search(s) and not NEGATED.search(s) and not ACKNOWLEDGED.search(s)
            and not asked_to_check(s)]  # task 49 (review 2): a request only to check asserts nothing
    return [s for s in kept if ASSERTS.search(s) or instructs_or_asserts(s)]


# ---------------------------------------------------------------- what the module returns


@dataclass
class Finding:
    """One piece of evidence about q: a false confirmation (FC) or a corroboration (REP, MSG, BEN, INS)."""

    kind: str
    summary: str
    facts: list[Fact] = field(default_factory=list)
    entries: list[str] = field(default_factory=list)
    subject: str = ""
    ref: str = ""  # the order a receipt finding is about

    def dump(self) -> dict:
        return {"kind": self.kind, "summary": self.summary, "fact_ids": [f.fact_id for f in _sorted(self.facts)],
                "document_ids": sorted({f.document_id for f in self.facts}), "entry_ids": sorted(set(self.entries))}


@dataclass
class Verdict:
    person_id: str
    name: str
    classification: str  # accomplice_candidate | cleared | not_examined
    kind: str = ""  # peer | instructing_superior (candidates)
    reason: str = ""
    source: str = ""  # documents (or "gate") behind a clearing reason
    acts: list[str] = field(default_factory=list)
    contradiction: Finding | None = None
    corroboration: list[Finding] = field(default_factory=list)
    settle: list[dict] = field(default_factory=list)  # documents that would settle a not_examined person
    note: str = ""
    extra: list = field(default_factory=list)  # components taken over from the primary (instructing superior)

    def dump(self) -> dict:
        out = {"person_id": self.person_id, "name": self.name, "classification": self.classification,
               "kind": self.kind, "reason": self.reason, "source": self.source, "acts": sorted(set(self.acts)),
               "contradiction": self.contradiction.dump() if self.contradiction else None,
               "corroboration": [c.dump() for c in self.corroboration], "settle": list(self.settle)}
        if self.note:
            out["note"] = self.note
        return out


@dataclass
class Act:
    kind: str
    fact: Fact | None = None
    entry: str = ""  # ledger acts

    @property
    def entries(self) -> list[str]:
        return [self.entry] if self.entry else list(self.fact.entry_ids if self.fact else [])

    @property
    def key(self) -> tuple:
        return (self.kind, self.fact.document_id if self.fact else "", self.fact.fact_id if self.fact else self.entry)

    def text(self) -> str:
        if self.fact is None:
            return f"{VERB[self.kind]} ledger entry {self.entry}"
        ref = self.fact.counterparty or self.fact.document_id
        return f"{VERB.get(self.kind, self.kind)} {self.fact.doc_kind.replace('_', ' ')} {ref} [{self.fact.document_id}]"


# ---------------------------------------------------------------- the examination


class _Exam:
    """Everything one hypothesis' examination reads, computed once."""

    def __init__(self, hyp: "Hypothesis", built: list["CaseFile"], ctx: HypContext, received: set[str]):
        self.hyp, self.ctx, self.idx, self.received = hyp, ctx, ctx.index, set(received)
        self.by_pid = {c.person_id: c for c in built}
        self.primaries = sorted((c for c in built if c.status in PRIMARY and c.accomplice_of is None),
                                key=lambda c: c.person_id)
        self.primary_ids = {c.person_id for c in self.primaries}
        self.entries = set(hyp.entry_ids) | {e for m in hyp.mismatches for e in m.entry_ids}
        self.related = [f for f in ctx.related if established(f) and f.document_id in self.received]
        self.docs = {f.document_id for f in self.related}
        self.subject_names = {normalise(n) for n in (hyp.subject_name, hyp.subject_id) if n}

    # -------------------------------------------------- who acted
    def acts(self) -> dict[str, list[Act]]:
        out: dict[str, dict[tuple, Act]] = defaultdict(dict)
        for f in self.related:
            if f.kind in ACT_KINDS and resolved(f) and f.person_id not in self.primary_ids:
                act = Act(f.kind, f)
                out[f.person_id][act.key] = act
        for e in sorted(self.entries):
            who = self.ctx.entry_people.get(e)
            if who is None or not set(self.idx.entry_docs.get(e, ())) & self.received:
                continue  # a ledger line with no held document is no act on the case's documents
            for kind, pid in (("ledger_preparer", who.preparer_id), ("ledger_approver", who.approver_id)):
                if pid and pid not in self.primary_ids and self.ctx.people.by_id(pid) is not None:
                    act = Act(kind, None, e)
                    out[pid][act.key] = act
        return {pid: sorted(acts.values(), key=lambda a: a.key) for pid, acts in sorted(out.items())}

    # -------------------------------------------------- documents of an entry / an act
    def linked(self, entries) -> set[str]:
        """The entries and every entry a held document of theirs also serves (an invoice and its payment)."""
        entries = set(entries)
        docs = {d for e in entries for d in self.idx.entry_docs.get(e, ())} & self.received
        return entries | {e for d in docs for f in self.idx.by_doc.get(d, []) for e in f.entry_ids}

    def entry_facts(self, entries) -> list[Fact]:
        docs = {d for e in entries for d in self.idx.entry_docs.get(e, ())} & self.received
        return [f for d in sorted(docs) for f in self.idx.by_doc.get(d, [])]

    def refs_of(self, entries) -> set[str]:
        """Order, invoice and record references the documents of these entries carry."""
        out = set()
        for f in self.entry_facts(entries):
            for v in (f.counterparty, f.value if f.kind == "field" and not f.details else None):
                if v and re.search(r"\d", v) and len(v) >= 4:
                    out.add(v.strip())
        return out

    def entry_amount(self, entries, doc: str = "") -> Decimal | None:
        facts = self.idx.by_doc.get(doc, []) if doc else []
        if not any(f.kind == "amount" for f in facts):
            facts = self.entry_facts(entries)
        if not any(f.kind == "amount" for f in facts):
            facts = self.entry_facts(self.linked(entries))
        scope = self.linked(entries)  # a document shared with other entries (a contract, a master record) is no amount
        values = [_amount(f.value) for f in facts if f.kind == "amount" and not f.details
                  and AMOUNT_LABEL.search(f.label or "") and not LIMIT_LABEL.search(f.label or "")
                  and not (f.person_id and f.doc_kind == "personnel_file") and set(f.entry_ids) <= scope]
        values = [abs(v) for v in values if v is not None]
        return max(values) if values else None

    def limit(self, pid: str) -> tuple[Decimal | None, str]:
        person = self.ctx.people.by_id(pid)
        found = self.ctx.people.approval_limit(person.title) if person and person.title else None
        if found is not None:
            return found, f"the authority matrix limit for {person.title}"
        own = [f for f in self.idx.by_person.get(pid, []) if f.kind == "amount" and LIMIT_LABEL.search(f.label or "")
               and f.doc_kind == "personnel_file" and normalise(f.counterparty or pid) == normalise(pid)]
        values = sorted({v for f in own if (v := _amount(f.value)) is not None})
        if len(values) == 1:
            return values[0], "the approval limit in their personnel file"
        return None, ""

    # -------------------------------------------------- false confirmations
    def name_used(self, pid: str, act: Act) -> list[Fact]:
        """An approval in q's name that another person recorded, with that person's own change row setting it."""
        docs = {act.fact.document_id} if act.fact else set()
        docs |= {d for e in act.entries for d in self.idx.entry_docs.get(e, ())}
        docs &= self.received
        for d in sorted(docs):
            for g in self.idx.by_doc.get(d, []):
                if g.kind == "approval_recorded_by" and resolved(g) and g.person_id != pid:
                    rows = self.idx._recorded_in_others_name(g.person_id, docs)
                    if rows:
                        return rows
        return []

    def receipt(self, pid: str, f: Fact) -> tuple[str, Finding | None, list[Fact]]:
        """('supported' | 'services' | 'normal' | 'unsupported', FC, facts) for a goods receipt q accepted."""
        doc = self.idx.by_doc.get(f.document_id, [])
        logged = [g for g in doc if g.kind == "logged_by" and established(g)]
        if logged:
            return "supported", None, logged[:1]
        ref = (f.counterparty or "").strip()
        stores = [g for d in sorted(self.received) if d != f.document_id for g in self.idx.by_doc.get(d, [])
                  if STORES_DOC.search(g.doc_kind) and ref and ref in " ".join([g.quote, *g.details.values()])]
        if stores:
            return "supported", None, stores[:1]
        order_docs = {g.document_id for g in self.idx.by_doc.get(f.document_id, [])}
        order_docs |= {g.document_id for p in self.idx.by_person.values() for g in p
                       if g.kind == "requested_by" and (g.counterparty or "") == ref}
        category = next((g.value for d in sorted(order_docs) for g in self.idx.by_doc.get(d, [])
                         if g.kind == "field" and g.value and "category" in (g.label or "").casefold()), "")
        if SERVICES.search(category or ""):
            return "services", None, []
        if category:
            # task 49 (review 2): a peer receipt is an independent one: never one q accepted or a primary acted on
            peers = [d for d, facts in self.idx.by_doc.items() if d != f.document_id
                     and any(g.kind == "received_by" for g in facts) and self.independent(pid, facts)
                     and any(g.kind == "field" and (g.value or "") == category and "category" in (g.label or "").casefold()
                             for g in facts)]
            if peers and not any(any(g.kind == "logged_by" for g in self.idx.by_doc.get(d, [])) for d in peers):
                return "normal", None, []
        requesters = sorted({g.person_id for p in self.idx.by_person.values() for g in p
                             if g.kind == "requested_by" and (g.counterparty or "") == ref and resolved(g)})
        supplier = self.supplier(f.document_id) or ref
        asked = ", ".join(_who(self.ctx, r) for r in requesters if r != pid)
        summary = (f"{_name(self.ctx, pid)} accepted the goods on order {ref} of {supplier}"
                   + (f", which {asked} requested" if asked else "")
                   + "; the goods receipt shows no stores log entry for it")
        po = [g for p in requesters for g in self.idx.by_person.get(p, []) if g.kind == "requested_by"
              and (g.counterparty or "") == ref and g.document_id in self.received]
        return "unsupported", Finding("FC", summary, [f, *po[:1]], list(f.entry_ids), supplier, ref), []

    def independent(self, pid: str, facts: list[Fact]) -> bool:
        """Task 49 (review 2): a receipt neither q nor a primary acted on, on an order no primary requested."""
        actors = {pid} | self.primary_ids
        if any(resolved(g) and g.person_id in actors for g in facts):
            return False
        refs = {g.counterparty for g in facts if g.kind == "received_by" and g.counterparty}
        return not any(g.kind == "requested_by" and (g.counterparty or "") in refs
                       for p in sorted(self.primary_ids) for g in self.idx.by_person.get(p, []))

    def supplier(self, doc: str) -> str:
        facts = list(self.idx.by_doc.get(doc, []))
        ref = next((g.counterparty for g in facts if g.kind == "received_by"), "")
        for d in sorted({g.document_id for p in self.idx.by_person.values() for g in p
                         if g.kind == "requested_by" and ref and (g.counterparty or "") == ref}):
            facts += self.idx.by_doc.get(d, [])
        for g in facts:
            if g.kind == "party" and g.subject_name and not g.details.get("signatory_for") \
                    and re.search(r"supplier|vendor|seller", g.label or "", re.IGNORECASE):
                return g.subject_name
        return next((g.subject_name for g in facts if g.kind == "issuer" and g.subject_name), "")

    def mismatch_fcs(self, pid: str, scope: set[str] | None = None) -> list[Finding]:
        """Cross-check contradictions that cite q's own confirmation (on the hypothesis' entries, or `scope`)."""
        out = []
        for m in self.ctx.all_mismatches:
            if scope is not None and not set(m.entry_ids) & scope:
                continue
            if scope is None and not set(m.entry_ids) & self.entries:
                continue
            reading = read_mismatch(m, pid, self.ctx.facts, self.idx, any_kind=True)
            if not reading or not reading.facts:
                continue
            own = [f for f in reading.facts if resolved(f) and f.person_id == pid and f.kind in CONFIRM_KINDS]
            if not own:
                continue
            others = [f for f in reading.facts if f not in own]
            kinds = sorted({f.doc_kind.replace("_", " ") for f in others if f.document_id not in
                            {g.document_id for g in own}})
            act = Act(own[0].kind, own[0])
            summary = (f"{_name(self.ctx, pid)} {act.text().rsplit(' [', 1)[0]}; "
                       + (f"the {', '.join(kinds)} contradict{'s' if len(kinds) == 1 else ''} it" if kinds else
                          "another held record contradicts it"))
            # task 49 (review 2): the subject of a claim finding is the claimant, never the claim number (two claims of one
            # claimant are one subject for the pair's repetition)
            claimant = next((f.subject_name or f.person_id for f in reading.facts if f.kind == "claimed_by" and resolved(f)), "")
            subject = claimant or (m.counterparties[0] if m.counterparties else "") or ",".join(sorted(m.entry_ids)[:1])
            out.append(Finding("FC", summary, [*own, *others], list(reading.scheme or m.entry_ids), subject))
        return sorted(out, key=lambda x: (x.subject, x.summary))

    def over_limit(self, pid: str, act: Act) -> Finding | None:
        limit, where = self.limit(pid)
        amount = self.entry_amount(act.entries, act.fact.document_id if act.fact else "")
        if limit is None or amount is None or amount <= limit:
            return None
        from auditclue.registers import to_day

        day = to_day((act.fact.date if act.fact else "") or next(
            (self.ctx.entry_people[e].posting_date for e in act.entries if e in self.ctx.entry_people), ""))
        if day is not None and self.ctx.people.delegations_to(pid, day):
            return None
        facts = [act.fact] if act.fact else []
        return Finding("FC", f"{_name(self.ctx, pid)} {act.text().rsplit(' [', 1)[0]} for {amount} although "
                             f"{where} is {limit}, with no delegation valid on its date", facts, act.entries,
                       ",".join(act.entries[:1]))

    def fc_of(self, pid: str, act: Act) -> tuple[Finding | None, str, list[Fact]]:
        """(FC, documented reason if the act is explained, the facts behind the reason) for one act."""
        if act.kind in ("approved_by", "ledger_approver"):
            used = self.name_used(pid, act)
            if used:
                other = next((g.person_id for g in used if g.kind == "approval_recorded_by"), used[0].person_id)
                return None, (f"their name is on the approval, but the change log shows {_who(self.ctx, other)} "
                              f"recorded it"), used
            over = self.over_limit(pid, act)
            if over:
                return over, "", []
            limit, where = self.limit(pid)
            amount = self.entry_amount(act.entries, act.fact.document_id if act.fact else "")
            if limit is not None and amount is not None and amount <= limit:
                shown = "no limit" if not limit.is_finite() else f"{limit:,.2f}"
                return None, f"approved within {where} ({shown})", [act.fact] if act.fact else []
            if limit is not None and amount is not None:  # task 49 (review 2): above the limit, under a delegation
                return None, f"approved {amount:,.2f} above {where} under a delegation valid on its date", \
                    [act.fact] if act.fact else []
            return None, "", []
        if act.kind == "received_by":
            state, fc, facts = self.receipt(pid, act.fact)
            if state == "supported":
                return None, "the stores log confirms the receipt", facts or [act.fact]
            if state == "services":
                return None, "a services order, which carries no stores entry", [act.fact]
            if state == "normal":
                return None, "no held receipt of that category carries a stores entry", [act.fact]
            return fc, "", []
        if act.kind == "logged_by":
            return None, "logged the delivery for stores", [act.fact]
        return None, "", []

    def unsupported_entry(self, entries) -> MismatchRef | None:
        """Task 49: an unexplained statement cross-check finding (`cases.is_statement`) about one of these entries."""
        from auditclue.cases import is_statement

        entries = set(entries)
        return next((m for m in self.ctx.all_mismatches if is_statement(m) and not m.explained
                     and set(m.entry_ids) & entries), None)

    def questioned(self, pid: str, act: Act) -> Fact | None:
        """Task 49: q's own message on the entry, on or before the act, that asks a question (where the support is): a
        preparer who documented the doubt and was overruled is the honest look-alike, never raised automatically."""
        when = _day(act.fact) or next((self.ctx.entry_people[e].posting_date for e in act.entries
                                       if e in self.ctx.entry_people), "")
        for f in _sorted(self.idx.by_person.get(pid, [])):
            if f.kind not in ("sent_message", "statement") or not set(f.entry_ids) & set(act.entries):
                continue
            if when and _day(f) and _day(f) > when[:10]:
                continue
            if any(QUESTION.search(x.strip()) for x in SENTENCE_END.split(f.quote or "") if x.strip()):
                return f
        return None

    def instructed_act(self, pid: str, act: Act) -> tuple[Finding, Finding] | None:
        """Task 49: (FC, INS) when q prepared an entry a statement cross-check finds unsupported on someone's written
        instruction: the instruction never explains such an entry."""
        if act.kind not in PREPARE_KINDS:
            return None
        m = self.unsupported_entry(act.entries)
        if m is None:
            return None
        reason, facts = self.written_request(pid, act)
        if not reason or not facts:
            return None
        if self.questioned(pid, act):
            return None  # they asked in writing for the support before booking: an auditor's question, not raised
        msg = facts[0]
        cited = [self.ctx.facts[i] for i in m.fact_ids if i in self.ctx.facts and established(self.ctx.facts[i])]
        entries = sorted(set(act.entries) & set(m.entry_ids)) or list(act.entries)
        own = [act.fact] if act.fact is not None else []
        fc = Finding("FC", f"{_name(self.ctx, pid)} {act.text().rsplit(' [', 1)[0]}, an entry the cross-check "
                           f"{m.check} finds unsupported: {m.description[:160]}", [*own, *cited[:3]], entries,
                     ",".join(entries[:1]))
        said = " ".join(own_assertions(msg))[:200]
        ins = Finding("INS", f"{reason}: \"{said}\"", [msg], entries)
        return fc, ins

    # -------------------------------------------------- reasons for keyed or changed records
    def on_confirmation(self, pid: str, act: Act) -> tuple[str, list[Fact]]:
        """Keyed or paid after someone else signed the goods receipt or the approval of the same order or entry."""
        entries = self.linked(act.entries)
        refs = self.refs_of(entries)
        found = []
        for f in self.related:
            if f.kind not in ("received_by", "approved_by") or not resolved(f) or f.person_id == pid:
                continue
            if set(f.entry_ids) & entries or (f.counterparty and f.counterparty in refs):
                found.append(f)
        found = _sorted(found)
        receipt = next((f for f in found if f.kind == "received_by"), None)
        if receipt is not None:
            return f"keyed the entries after {_who(self.ctx, receipt.person_id)} signed the goods receipt", [receipt]
        if found:
            return f"keyed the entries after {_who(self.ctx, found[0].person_id)}'s approval", found[:1]
        return "", []

    def written_request(self, pid: str, act: Act, owner: str = "") -> tuple[str, list[Fact]]:
        """A message from someone else to q that instructs (task 23 rule), about the case (or from `owner`, the person
        whose own record q changed), before the act."""
        when = _day(act.fact) or next((self.ctx.entry_people[e].posting_date for e in act.entries
                                       if e in self.ctx.entry_people), "")
        topic = self.topic(act.entries)
        for f in _sorted(self.related + [g for g in self.ctx.related if g.document_id in self.received]):
            if f.kind not in ("sent_message", "statement") or not resolved(f) or f.person_id == pid:
                continue
            if ref_id(f.counterparty or "") != pid and pid not in (f.counterparty or ""):
                continue
            said = own_assertions(f)
            on_entry = bool(set(f.entry_ids) & set(act.entries))  # task 49: filed on the entry's own correspondence
            if not said or not (on_entry or f.person_id == owner
                                or self.about(" ".join(said) + " " + (f.details.get("Subject") or ""), topic)):
                continue
            if when and _day(f) and _day(f) > when[:10]:
                continue
            return f"acted on {_who(self.ctx, f.person_id)}'s written request" + (
                f" of {_day(f)}" if _day(f) else ""), [f]
        return "", []

    def topic(self, entries) -> set[str]:
        out = set(self.subject_names) | {normalise(r) for r in self.refs_of(entries)}
        for c in self.primaries:
            out.add(normalise(c.person_name or ""))
            out.add(normalise(c.person_id))
        return {t for t in out if t and len(t) >= 4}

    @staticmethod
    def about(text: str, topic: set[str]) -> bool:
        low = normalise(text)
        return any(t in low for t in topic)

    def explain(self, pid: str, act: Act) -> tuple[str, list[Fact], list[dict]]:
        """(documented reason, facts, documents that would settle it) for an act that is no false confirmation."""
        if act.kind in ("prepared_by", "ledger_preparer", "approval_recorded_by", "entered_by"):
            # task 49 (review 2): recording an approval in someone else's name is never explained by that approval
            if act.kind not in ("entered_by", "approval_recorded_by"):
                reason, facts = self.on_confirmation(pid, act)
                if reason:
                    return reason, facts, []
            reason, facts = self.written_request(pid, act)
            if reason:
                return reason, facts, []
            e = act.entries[0] if act.entries else ""
            return "", [], [{"kind": "goods_receipt", "entry_id": e, "subject_person": pid,
                             "reason": f"who confirmed the goods or the approval behind the entry {pid} keyed"},
                            {"kind": "entry_correspondence", "entry_id": e, "subject_person": pid,
                             "reason": f"a written request to {pid} before the entry"}]
        if act.kind == "changed_by":
            row = parse_change(act.fact)
            asked = self.idx.resolve_id(row.requester) if row.requester else None
            if asked and asked != pid:
                return f"changed the record at the request of {_who(self.ctx, asked)} per the change log", \
                    [act.fact], []
            owner = self.idx.resolve_id(row.record) if row.record else None
            reason, facts = self.written_request(pid, act, owner=owner if owner and owner != pid else "")
            if reason:
                return reason, facts, []
            return "", [], [{"kind": "entry_correspondence", "entry_id": (act.entries or [""])[0], "subject_person": pid,
                             "reason": f"the written request behind the change {pid} made"}]
        if act.kind in ("approved_by", "ledger_approver"):
            limit, _ = self.limit(pid)
            req = []
            if limit is None:
                req.append({"kind": "personnel_file", "subject_person": pid,
                            "reason": f"the approval limit of {pid} (no authority-matrix row for their title)"})
            else:
                req.append({"kind": "approval_record", "entry_id": (act.entries or [""])[0], "subject_person": pid,
                            "reason": "the amount approved, against their limit"})
            return "", [], req
        if act.kind in ("requested_by", "onboarded_by"):
            return "", [], [{"kind": "registry_extract", "subject_person": "", "subject_party": self.hyp.subject_id
                             or self.hyp.subject_name, "reason": f"who owns the counterparty {pid} {VERB[act.kind]}"},
                            {"kind": "personnel_file", "subject_person": pid,
                             "reason": f"home address and household of {pid}, against the payee's account"}]
        kind = {"counted_by": "stock_movements", "released_by": "dispatch_record",
                "overridden_by": "entry_correspondence"}.get(act.kind, "entry_correspondence")
        return "", [], [{"kind": kind, "entry_id": (act.entries or [""])[0], "subject_person": pid,
                         "reason": f"an independent record of what {pid} {VERB.get(act.kind, act.kind)}"}]

    # -------------------------------------------------- corroboration
    def line_manager(self, primary: str, pid: str) -> bool:
        person = self.ctx.people.by_id(primary)
        if person is not None and person.manager_id == pid:
            return True
        return any(f.kind == "manager" and f.person_id == pid and normalise(f.counterparty or "") == normalise(primary)
                   for f in self.idx.by_person.get(pid, []))

    def only_approver(self, primary: str, pid: str) -> bool:
        """q is the only approver of documents of the primary's department (claims, orders) held."""
        person = self.ctx.people.by_id(primary)
        dept = person.department if person else ""
        if not dept:
            return False
        members = {p.person_id for p in self.ctx.people.persons() if p.department == dept}
        approvers = set()
        for f in [x for xs in self.idx.by_person.values() for x in xs]:
            if f.kind not in ("claimed_by", "requested_by") or f.person_id not in members:
                continue
            approvers |= {g.person_id for g in self.idx.by_doc.get(f.document_id, [])
                          if g.kind == "approved_by" and resolved(g)}
        return approvers == {pid}

    def repetition(self, primary: str, pid: str) -> tuple[Finding | None, str]:
        """REP: q's false confirmations on >= 2 distinct subjects where the primary acted on the same order or entry."""
        found: dict[str, list[Finding]] = {}
        acts_of_primary = self.idx.by_person.get(primary, [])
        for f in self.idx.by_person.get(pid, []):
            if f.kind != "received_by" or f.details or f.document_id not in self.received:
                continue
            if not any(g.kind == "requested_by" and (g.counterparty or "") == (f.counterparty or "")
                       for g in acts_of_primary):
                continue
            state, fc, _ = self.receipt(pid, f)
            if state == "unsupported" and fc is not None:
                found.setdefault(normalise(fc.subject), []).append(fc)
        primary_entries = {e for g in acts_of_primary for e in g.entry_ids}
        for fc in self.mismatch_fcs(pid, scope=primary_entries):
            found.setdefault(normalise(fc.subject), []).append(fc)
        if len(found) < 2:
            return None, ""
        fcs = [x for k in sorted(found) for x in found[k]]
        # task 49 (review 2): only q's confirmations decide whether every repeated act is an approval
        approvals = all(f.kind == "approved_by" for x in fcs for f in x.facts
                        if f.person_id == pid and f.kind in CONFIRM_KINDS)
        if approvals and (self.line_manager(primary, pid) or self.only_approver(primary, pid)):
            why = "line manager" if self.line_manager(primary, pid) else "only approver of the department"
            return None, (f"recurs with {_who(self.ctx, primary)} on {len(found)} subjects only as their {why}; "
                          f"that is the ordinary chain, not a pair")
        subjects = sorted({x.subject for x in fcs if x.subject})
        return Finding("REP", f"{_name(self.ctx, pid)} did the same for {_name(self.ctx, primary)} on "
                              f"{len(found)} distinct subjects ({', '.join(subjects[:4])})",
                       [f for x in fcs for f in x.facts], [e for x in fcs for e in x.entries]), ""

    def message(self, primary: str, pid: str, entries) -> Finding | None:
        """MSG: q's own message that instructs or asserts, about the case."""
        topic = self.topic(entries) | {normalise(_name(self.ctx, primary))}
        for f in _sorted(self.idx.by_person.get(pid, [])):
            if f.kind not in ("sent_message", "statement") or f.document_id not in self.received:
                continue
            said = own_sentences(f)
            if said and self.about(" ".join(said) + " " + (f.details.get("Subject") or ""), topic):
                return Finding("MSG", f"{_name(self.ctx, pid)} wrote: \"{' '.join(said)[:240]}\"", [f], list(entries))
        return None

    def benefit(self, primary: "CaseFile", pid: str) -> Finding | None:
        """BEN: an account paid on the primary's scheme entries tied to q, q owning the subject, or a shared household."""
        scheme = set(primary.scheme_entry_ids)
        for account in sorted(self.idx.payments):
            pays = [p for p in self.idx.payments[account] if set(self.idx.entries_of(p)) & scheme
                    and self.idx.is_payment_fact(p)]
            if not pays:
                continue
            records = sorted({r for p in pays for r in self.idx.payee_of(p)})
            record = self.idx.record_of(set(records)) if records else ""
            tied = self.idx.tied(pid, account, record) if record and not self.idx.is_staff(record) else None
            mine = tied or self.idx.own_or_household(pid, account)
            if mine:
                facts, how = mine
                return Finding("BEN", f"the payments on {_name(self.ctx, primary.person_id)}'s entries went to "
                                      f"{account}, {how} ({_name(self.ctx, pid)})", [*pays[:1], *facts],
                               sorted({e for p in pays for e in self.idx.entries_of(p)}))
        for f in self.idx.by_person.get(pid, []):
            if f.kind in ("owner_of", "director") and normalise(f.counterparty or "") in self.subject_names:
                if not self.ctx.people.disclosures_of(pid):
                    return Finding("BEN", f"the registry names {_name(self.ctx, pid)} {f.kind.replace('_of', '')} of "
                                          f"{f.counterparty}, with no disclosure", [f], list(f.entry_ids))
        link = self.idx.is_household(pid, primary.person_id)
        if link:
            return Finding("BEN", f"{_name(self.ctx, pid)} and {_name(self.ctx, primary.person_id)} share a household",
                           link[:2], sorted(scheme))
        return None

    # -------------------------------------------------- one person
    def classify(self, primary: "CaseFile", pid: str, acts: list[Act]) -> Verdict:
        v = Verdict(pid, _name(self.ctx, pid), "not_examined", acts=[a.text() for a in acts])
        fcs, reasons, settle, unexplained, not_theirs, open_acts = [], [], [], 0, set(), []
        mfc = self.mismatch_fcs(pid)
        instructed: list[Finding] = []
        for act in acts:
            pair = self.instructed_act(pid, act)
            if pair is not None:
                fcs.append(pair[0])
                instructed.append(pair[1])
                continue
            fc, reason, facts = self.fc_of(pid, act)
            if reason.startswith("their name is on the approval") and act.fact is not None:
                not_theirs.add(act.fact.fact_id)  # recorded by someone else: never q's own confirmation
            if fc is None and not reason and act.fact is not None and act.kind in CONFIRM_KINDS:
                fc = next((x for x in mfc if act.fact.fact_id in {f.fact_id for f in x.facts}), None)
            if fc is not None:
                fcs.append(fc)
                continue
            if not reason:
                reason, facts, need = self.explain(pid, act)
                if not reason:
                    settle += need
                    unexplained += 1
                    open_acts.append(act)
                    continue
            docs = sorted({f.document_id for f in facts if f is not None and f.document_id in self.received})
            reasons.append((reason, docs))
        used = {f.fact_id for y in fcs for f in y.facts}
        for x in mfc:  # a cross-check contradiction of q's confirmation on a document q has no act listed for
            own = {f.fact_id for f in x.facts if f.person_id == pid and f.kind in CONFIRM_KINDS}
            if own and not own <= not_theirs and not own & used:
                fcs.append(x)
                used |= {f.fact_id for f in x.facts}
        if fcs:
            fc = fcs[0]
            entries = sorted({e for x in fcs for e in x.entries})
            rep, rep_note = self.repetition(primary.person_id, pid)
            corroboration = [x for x in (rep, self.message(primary.person_id, pid, entries),
                                         self.benefit(primary, pid)) if x is not None] + instructed[:1]
            v.contradiction = Finding("FC", fc.summary, [f for x in fcs for f in x.facts], entries, fc.subject, fc.ref)
            if corroboration:
                v.classification, v.corroboration = "accomplice_candidate", corroboration
                v.kind = "instructed_preparer" if instructed else "peer"
                v.reason = (f"{fc.summary}; " + "; ".join(c.summary for c in corroboration))
                return v
            v.reason = f"{fc.summary}; no recurrence, own message or benefit link of theirs is held"
            v.note = rep_note
            v.settle = [{"kind": "personnel_file", "subject_person": pid,
                         "reason": f"home address and household of {pid}, against the accounts paid (benefit link)"},
                        {"kind": "entry_correspondence", "entry_id": entries[0] if entries else "", "subject_person": pid,
                         "reason": f"what {pid} wrote about the confirmation"},
                        {"kind": "goods_receipt" if any(f.kind == "received_by" for f in fc.facts) else "approval_record",
                         "entry_id": "", "subject_person": pid,
                         "reason": f"another entry where {pid} confirmed for {primary.person_id} (another supplier)"}]
            return v
        case = self.by_pid.get(pid)
        clearing = [c for c in (case.counter if case and case.status == "cleared" else [])
                    if c.clears and c.because and not c.answered_by]
        if clearing:
            v.classification, v.reason, v.source = "cleared", clearing[0].because.strip().rstrip("."), "gate"
            return v
        if acts and unexplained == 0:
            v.classification = "cleared"
            v.reason, docs = reasons[0]
            v.source = ", ".join(docs[:2])
            return v
        v.reason = "no document gives a reason for " + "; ".join(
            a.text() for a in open_acts[:3]) + ("" if len(open_acts) <= 3 else f" and {len(open_acts) - 3} more")
        v.settle = list({(r.get("kind"), r.get("entry_id", ""), r.get("subject_person", ""), r.get("reason")): r
                         for r in settle}.values())[:6]
        return v

    # -------------------------------------------------- the reverse case: a superior's written instruction
    def superiors(self, pid: str) -> list[str]:
        out, seen, current = [], {pid}, pid
        for _ in range(SUPERIOR_DEPTH):
            person = self.ctx.people.by_id(current)
            boss = person.manager_id if person else ""
            if not boss or boss in seen:
                break
            out.append(boss)
            seen.add(boss)
            current = boss
        own = [f.person_id for f in self.related if f.kind == "manager" and resolved(f)
               and normalise(f.counterparty or "") == normalise(pid)]
        return list(dict.fromkeys(out + sorted(own)))

    def instructions(self, primary: "CaseFile") -> list[tuple[str, Fact, list[Component]]]:
        contra = [c for c in primary.components if c.name in ("contradiction", "decision")]
        cited = [self.ctx.facts[i] for c in contra for i in c.fact_ids if i in self.ctx.facts]
        acts = [f for f in cited if resolved(f) and f.person_id == primary.person_id]
        topic = set(self.subject_names)
        for f in cited:
            for v in (f.counterparty, f.value):
                if v and len(v) >= 4 and re.search(r"\d", v):
                    topic.add(normalise(v))
            account = self.idx.account(f.value) or self.idx.account(f.counterparty)
            if account:
                topic.add(account)
        days = sorted(d for d in (_day(f) for f in acts) if d)
        out = []
        for boss in self.superiors(primary.person_id):
            for f in _sorted(self.idx.by_person.get(boss, [])):
                if f.kind not in ("sent_message", "statement") or f.document_id not in self.received:
                    continue
                if primary.person_id not in (f.counterparty or "") and ref_id(f.counterparty or "") != primary.person_id:
                    continue
                said = own_assertions(f)
                text = " ".join(said) + " " + (f.details.get("Subject") or "")
                compact = normalise(text).replace(" ", "")
                # task 49: a message filed on the contradicted entry's own correspondence is about it
                on_entry = bool(set(f.entry_ids) & {e for c in contra for e in c.scheme_entry_ids})
                if not said or not (on_entry or self.about(text, topic)
                                    or any(t in compact for t in topic if t.startswith("acct"))):
                    continue
                if days and _day(f) and _day(f) > days[-1]:
                    continue  # written after the act: not an instruction for it
                out.append((boss, f, contra))
                break
        return out


def _new_case(pid: str, primary: "CaseFile", hyp: "Hypothesis", ctx: HypContext, received: set[str],
              facts: list[Fact]) -> "CaseFile | None":
    """A case for a person who had none on the hypothesis (a stores logger, a releaser, an instructing superior),
    assessed by the gate like any other. Never added when the gate would make it anything but open or cleared."""
    from auditclue.cases import CaseFile
    from auditclue.gate import assess

    roles: dict[str, Role] = {}
    for f in facts:
        if f.person_id != pid:
            continue
        name = KIND_ROLE.get(f.kind) or NEW_ROLE.get(f.kind) or ("instructed" if f.kind in ("sent_message", "statement")
                                                                 else f.kind)
        role = roles.setdefault(name, Role(role=name, strength="none"))
        if f.fact_id not in role.fact_ids:
            role.fact_ids.append(f.fact_id)
    person = ctx.people.by_id(pid)
    case = CaseFile(person_id=pid, hypothesis_id=hyp.hypothesis_id, hypothesis=hyp, lead_id=primary.lead_id,
                    role=next(iter(sorted(roles)), ""), roles=[roles[k] for k in sorted(roles)],
                    supporting=_sorted(f for f in facts if f.person_id == pid),
                    received=sorted({f.document_id for f in facts if f.person_id == pid} & received),
                    person_name=person.name if person else "", title=person.title if person else "")
    assess(case, ctx, received)
    return case if case.status in ("open", "cleared") else None


def _raise(case: "CaseFile", primary: "CaseFile", v: Verdict, ctx: HypContext, received: set[str],
           extra: list[Component] = ()) -> None:
    """Make an open case a strong candidate for a human: components for the act, the contradicting record and the
    corroboration; `accomplice_of` names the primary. Promotion stays the only way to an accusation."""
    comps: list[Component] = list(extra)
    if v.contradiction is not None:
        c = v.contradiction
        comps.append(Component(name="contradiction", route="accomplice_confirmation", summary=c.summary,
                               fact_ids=[f.fact_id for f in _sorted(c.facts)],
                               document_ids=sorted({f.document_id for f in c.facts}),
                               scheme_entry_ids=sorted(set(c.entries))))
    tie = sorted({e for x in comps if x.name == "contradiction" for e in x.scheme_entry_ids})
    for x in v.corroboration:
        name, route = {"REP": ("knowledge", "pair_repetition"), "MSG": ("knowledge", "own_assertion"),
                       "BEN": ("own_benefit", "benefit_link"),
                       "INS": ("decision" if case.hypothesis.no_cash else "knowledge", "written_instruction")}[x.kind]
        comps.append(Component(name=name, route=route, summary=x.summary, fact_ids=[f.fact_id for f in _sorted(x.facts)],
                               document_ids=sorted({f.document_id for f in x.facts}),
                               scheme_entry_ids=sorted(set(x.entries) | set(tie))))
    seen = {(c.name, c.route, tuple(c.document_ids)) for c in case.components}
    case.components = list(case.components) + [c for c in comps if (c.name, c.route, tuple(c.document_ids)) not in seen]
    known = {f.fact_id for f in case.component_facts}
    for c in comps:
        for i in c.fact_ids:
            if i not in known and i in ctx.facts:
                case.component_facts.append(ctx.facts[i])
                known.add(i)
    case.received = sorted(set(case.received) | ({d for c in comps for d in c.document_ids} & received))
    case.scheme_entry_ids = sorted(set(case.scheme_entry_ids) | {e for c in comps for e in c.scheme_entry_ids})
    who = primary.person_name or primary.person_id
    case.status = "strong_candidate"
    case.not_to_blame = None
    case.accomplice_of = {
        "person_id": primary.person_id, "name": who, "hypothesis_id": primary.hypothesis_id, "kind": v.kind,
        "sentence": _sentence(case, primary, v),
        "document_ids": sorted({d for c in comps for d in c.document_ids} & received)}
    case.gaps = list(dict.fromkeys([*case.gaps, (
        f"accomplice: acted with {who} ({primary.person_id}), whose case passed the evidence check; the documents show "
        f"{'their written instruction for the act' if v.kind == 'instructing_superior' else 'their own confirmation contradicted by another record'}"
        f" and {', '.join(sorted({x.kind for x in v.corroboration})) or 'nothing more'}; only an auditor can decide "
        f"(promotion), never automatically")]))


def _sentence(case: "CaseFile", primary: "CaseFile", v: Verdict) -> str:
    """The line the accusation text gives the pair: their act, the contradicting record and the primary by name."""
    who = f"{primary.person_name or primary.person_id} ({primary.person_id})"
    me = case.person_name or case.person_id
    if v.kind == "instructing_superior":
        ins = next((x for x in v.corroboration if x.kind == "INS"), None)
        day = _day(ins.facts[0]) if ins and ins.facts else ""
        return (f"{me} instructed {who} in writing" + (f" on {day}" if day else "")
                + " to carry out the act the documents contradict; " + who.split(" (")[0] + " carried it out")
    fc = v.contradiction
    text = fc.summary if fc else ""
    asked = fc is not None and fc.ref and any(f.kind == "requested_by" and f.person_id == primary.person_id
                                              and (f.counterparty or "") == fc.ref for f in fc.facts)
    if asked:
        return (f"{me} acted with {who}: {primary.person_name or primary.person_id} requested order {fc.ref}"
                + (f" of {fc.subject}" if fc.subject and fc.subject != fc.ref else "")
                + f" and {me} accepted the goods on it; the goods receipt shows no stores log entry for it")
    return f"{me} acted with {who}: {text[len(me) + 1:] if text.startswith(me + ' ') else text}"


def examine(hyp: "Hypothesis", built: list["CaseFile"], ctx: HypContext, received: set[str]) -> list["CaseFile"]:
    """Examine every other acting person of each ready or strong-candidate case of this hypothesis (in place: the
    primary's `accomplices`, accomplice candidates raised to strong_candidate). Returns cases opened for persons who
    had none. Never makes a case ready."""
    exam = _Exam(hyp, built, ctx, received)
    if not exam.primaries:
        return []
    received = set(received)
    new: list = []
    acts = exam.acts()
    for primary in exam.primaries:
        verdicts: dict[str, Verdict] = {}
        for pid, items in acts.items():
            if pid == primary.person_id:
                continue
            verdicts[pid] = exam.classify(primary, pid, items)
        for boss, msg, contra in exam.instructions(primary):
            day = _day(msg)
            note = f"instruction from {_name(ctx, boss)} on {day or 'an undated message'} [{msg.document_id}]: review who " \
                   f"is responsible"
            primary.open_checks = list(dict.fromkeys([*primary.open_checks, note]))
            v = Verdict(boss, _name(ctx, boss), "accomplice_candidate", "instructing_superior",
                        reason=f"wrote to {_who(ctx, primary.person_id)}" + (f" on {day}" if day else "")
                               + f": \"{' '.join(own_assertions(msg))[:240]}\"",
                        acts=[f"sent_message {msg.document_id}"],
                        corroboration=[Finding("INS", f"{_name(ctx, boss)} instructed {_name(ctx, primary.person_id)} "
                                                      f"in writing: \"{' '.join(own_assertions(msg))[:200]}\"", [msg],
                                               list(primary.scheme_entry_ids))])
            v.note = "the primary acted on this written instruction; review who is responsible (not changed automatically)"
            verdicts[boss] = v
            v.extra = [Component(name="contradiction", route="instructed_act",
                                  summary=f"the act {_name(ctx, boss)} instructed: {c.summary}", fact_ids=list(c.fact_ids),
                                  document_ids=list(c.document_ids), scheme_entry_ids=list(c.scheme_entry_ids))
                        for c in contra if c.name == "contradiction"]
        primary.accomplices = [verdicts[k].dump() for k in sorted(verdicts)]
        for pid in sorted(verdicts):
            v = verdicts[pid]
            if v.classification != "accomplice_candidate":
                continue
            case = exam.by_pid.get(pid)
            if case is None:
                facts = [f for x in [v.contradiction, *v.corroboration] if x is not None for f in x.facts]
                case = _new_case(pid, primary, hyp, ctx, received, facts)
                if case is None:
                    _note(primary, pid, "no case could be opened for them without changing the gate's outcome")
                    continue
                new.append(case)
                exam.by_pid[pid] = case
            if case.status != "open" or case.accomplice_of is not None:
                _note(primary, pid, f"their own case is {case.status}; not raised")
                continue
            _raise(case, primary, v, ctx, received, v.extra)
    # task 49: a strong candidate who acted on the written instruction of a superior whose own case on this hypothesis
    # passed the evidence check too is that superior's accomplice (the superior is the primary); never a ready case
    for primary in exam.primaries:
        if primary.status != "strong_candidate" or primary.accomplice_of is not None:
            continue
        for boss, msg, _ in exam.instructions(primary):
            sup = exam.by_pid.get(boss)
            if sup is None or sup.status not in PRIMARY or sup.accomplice_of is not None:
                continue
            who = f"{sup.person_name or boss} ({boss})"
            day = _day(msg)
            primary.accomplice_of = {
                "person_id": boss, "name": sup.person_name or boss, "hypothesis_id": sup.hypothesis_id,
                "kind": "instructed_preparer", "document_ids": sorted({msg.document_id} & received),
                "sentence": (f"{primary.person_name or primary.person_id} carried out the act {who} instructed in "
                             f"writing" + (f" on {day}" if day else "") + "; the documents contradict it")}
            primary.gaps = list(dict.fromkeys([*primary.gaps, (
                f"accomplice: acted on the written instruction of {who}, whose case on this hypothesis passed the "
                f"evidence check; only an auditor can decide (promotion), never automatically")]))
            break
    return new


def _note(primary: "CaseFile", pid: str, text: str) -> None:
    for row in primary.accomplices or []:
        if row["person_id"] == pid:
            row["note"] = "; ".join(x for x in (row.get("note"), text) if x)


# ---------------------------------------------------------------- free pre-signal (no documents)

PAIR_MIN_FLAGGED = 2
PAIR_MIN_LIFT = 3.0


def pair_presignal(rows: list[dict], flagged: set[str], people=None, *, first: str = "preparer_id",
                   second: str = "approver_id", min_flagged: int = PAIR_MIN_FLAGGED,
                   min_lift: float = PAIR_MIN_LIFT) -> list[dict]:
    """Pairs (first, second) that co-occur on flagged entries far more than their volumes explain. `rows` are
    {entry_number, source?, <first>, <second>} (the ledger's preparer/approver, or requester/receiver pairs from held
    documents via `requester_receiver_rows`). Expected flagged co-occurrences under independence within each source:
    sum over sources of n_first(s) * n_second(s) / N(s) * F(s) / N(s); lift = observed flagged / expected. Output only,
    to order examination; sorted by line-manager pairs last, then lift, flagged count and ids (a total order)."""
    clean = [r for r in rows if r.get(first) and r.get(second) and r[first] != r[second]
             and "SYSTEM" not in (str(r[first]).upper(), str(r[second]).upper())]
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in clean:
        by_source[str(r.get("source") or "")].append(r)
    observed: Counter = Counter()
    total: Counter = Counter()
    expected: dict[tuple, float] = defaultdict(float)
    for source in sorted(by_source):
        group = by_source[source]
        n = len(group)
        f = sum(1 for r in group if r["entry_number"] in flagged)
        if not n or not f:
            continue
        nx = Counter(r[first] for r in group)
        ny = Counter(r[second] for r in group)
        pairs = {(r[first], r[second]) for r in group}
        for x, y in pairs:
            expected[(x, y)] += nx[x] * ny[y] / n * f / n
        for r in group:
            key = (r[first], r[second])
            total[key] += 1
            if r["entry_number"] in flagged:
                observed[key] += 1
    out = []
    for (x, y), k in observed.items():
        exp = expected.get((x, y), 0.0)
        lift = k / exp if exp else float("inf")
        if k < min_flagged or lift < min_lift:
            continue
        person = people.by_id(x) if people is not None else None
        line = bool(person and person.manager_id == y)
        out.append({first: x, second: y, "flagged": k, "entries": total[(x, y)], "expected": round(exp, 4),
                    "lift": round(lift, 4) if lift != float("inf") else None, "line_manager": line})
    out.sort(key=lambda d: (d["line_manager"], -(d["lift"] if d["lift"] is not None else 1e18), -d["flagged"],
                            d[first], d[second]))
    return out


def requester_receiver_rows(facts: list[Fact]) -> list[dict]:
    """{entry_number, source, requester, receiver} per entry from held purchase orders and goods receipts (by order)."""
    req: dict[str, set[str]] = defaultdict(set)
    rec: dict[str, list[Fact]] = defaultdict(list)
    for f in facts:
        if not resolved(f) or not f.counterparty:
            continue
        if f.kind == "requested_by":
            req[f.counterparty].add(f.person_id)
        elif f.kind == "received_by":
            rec[f.counterparty].append(f)
    out = {}
    for ref in sorted(rec):
        for g in sorted(rec[ref], key=lambda f: f.fact_id):
            for r in sorted(req.get(ref, ())):
                for e in sorted(g.entry_ids):
                    out[(e, r, g.person_id)] = {"entry_number": e, "source": "purchasing", "requester": r,
                                                "receiver": g.person_id}
    return [out[k] for k in sorted(out)]


def ledger_pair_rows(db) -> list[dict]:
    """{entry_number, source, preparer_id, approver_id} for every ledger entry (free)."""
    from auditclue.leads import query_rows
    from auditclue.people import table_columns

    columns = table_columns(db).get("entries", set())
    if not {"entry_number", "preparer_id", "approver_id"} <= columns:
        return []
    source = "toString(source)" if "source" in columns else "''"
    return query_rows(db, f"SELECT entry_number, {source} AS source, toString(preparer_id) AS preparer_id, "
                          f"toString(approver_id) AS approver_id FROM entries ORDER BY entry_number")


__all__ = ["Verdict", "examine", "ledger_pair_rows", "own_sentences", "pair_presignal", "requester_receiver_rows"]
