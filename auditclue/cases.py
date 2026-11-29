"""Hypotheses and case files: who is on which hypothesis, with which roles and evidence.

A hypothesis groups every lead about one subject (counterparty or payee) and one scheme; a cross-check
mismatch attaches to the hypothesis whose entries it shares, or becomes its own hypothesis. A case
file is one person on one hypothesis: their roles (`auditclue.roles`), the facts behind them, the
evidence components and counter-facts the gate computes (`auditclue.gate`), gaps and status.
Nothing here sends anything. The gate's rules are documented in `auditclue/gate.py`.
"""

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from auditclue.facts import Fact
from auditclue.gate import (
    APPROVER_ONLY,
    MATERIAL_MIN,
    MATERIAL_SHARE,
    REPEAT_MIN,
    AccountIndex,
    Component,
    HypContext,
    MismatchRef,
    answer_counter,
    assess,
    counter_check,
    gate,
    refresh,
    repetition_index,
)
from auditclue.gate_counters import CounterFact
from auditclue.gate_evidence import EvidenceItem, evidence_items, evidence_points
from auditclue.models import Lead
from auditclue.people import PeopleGraph, ref_id
from auditclue.roles import EntryPeople, Role, derive_roles, related_facts

__all__ = [
    "APPROVER_ONLY", "MATERIAL_MIN", "MATERIAL_SHARE", "REPEAT_MIN", "CaseFile", "Component", "CounterFact", "EntryPeople", "EvidenceItem",
    "Hypothesis", "MismatchRef", "Role", "answer_counter", "build_cases", "counter_check", "evidence_points",
    "gate", "group_leads", "load_entry_people", "load_pbc_log", "refresh",
]

SubjectKind = Literal["supplier", "customer", "employee", "landlord", "lender", "internal", "unknown"]
SUBJECT_KINDS = ("supplier", "customer", "employee", "landlord", "lender", "internal", "unknown")
SCHEME_OF_PATTERN = {"fast_payment": "fast_payment", "duplicate_payment": "duplicate_payments",
                     "split_under_limit": "split_purchases",
                     "crosscheck:claim_above_receipt": "expense_claims",
                     "crosscheck:leaver_paid_or_reactivated": "ghost_payroll",
                     "crosscheck:requester_accepted_no_stores": "phantom_supplier"}
SCHEME_SUBJECT = {"fast_payment": "supplier", "duplicate_payments": "supplier", "split_purchases": "supplier",
                  "phantom_supplier": "supplier", "price_drift": "supplier", "ghost_payroll": "employee",
                  "expense_claims": "employee", "period_end_sales": "customer"}
# Schemes where nobody takes money (route B). Task 26: also the scheme names a loose statement cross-check gives its
# own hypothesis (revenue_before_delivery, credit_after_period_no_return, costs_booked_as_asset, count_not_supported).
NO_CASH = re.compile(r"period_end|period_shift|cut_?off|costs_as_assets|capitali[sz]|manual_journal|manual_topside|"
                     r"topside|write_?offs?|self_funded|revenue_before_delivery|credit_after_period|"
                     r"costs_booked_as_asset|count_not_supported|reserve_released|scrapped_stock", re.IGNORECASE)
CONTROL = re.compile(r"split|over_limit|self_approv|self_or_over", re.IGNORECASE)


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
    mismatches: list[MismatchRef] = Field(default_factory=list)

    @property
    def no_cash(self) -> bool:
        """Route B: a scheme in which nobody takes money; task 49: also the own hypothesis of a cross-check that marks
        its finding a statement finding (route "statement"), whatever the check is called."""
        return bool(NO_CASH.search(self.scheme)) or any(m.check == self.scheme and is_statement(m) for m in self.mismatches)

    @property
    def control_violation(self) -> bool:
        return bool(CONTROL.search(self.scheme))


class CaseFile(BaseModel):
    person_id: str
    hypothesis_id: str
    lead_id: str
    role: str = ""  # the strongest role
    roles: list[Role] = Field(default_factory=list)
    supporting: list[Fact] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    component_facts: list[Fact] = Field(default_factory=list)  # the facts the components cite
    scheme_entry_ids: list[str] = Field(default_factory=list)  # R5: entries an established payment fact ties to it
    scheme_entry_reasons: dict[str, str] = Field(default_factory=dict)  # entry -> the fact that ties it
    related_entry_ids: list[str] = Field(default_factory=list)  # same hypothesis (ledger pattern), not document-tied
    counter: list[CounterFact] = Field(default_factory=list)
    open_checks: list[str] = Field(default_factory=list)  # innocent checks for the reviewer (questions, not facts)
    document_requests: list[dict] = Field(default_factory=list)  # {kind, subject_person, reason}: what would decide it
    gaps: list[str] = Field(default_factory=list)
    status: Literal["open", "strong_candidate", "ready", "cleared", "held"] = "open"
    reasons: list[str] = Field(default_factory=list)
    answers: dict[str, str] = Field(default_factory=dict)
    not_to_blame: str | None = None
    hypothesis: Hypothesis
    received: list[str] = Field(default_factory=list)  # supporting/component document ids in our PBC log
    motive_facts: list[Fact] = Field(default_factory=list)
    person_name: str = ""
    title: str = ""
    # task 37 (auditclue.accomplices): on a ready/strong case, the verdict on every other acting person (None: not
    # examined); on an accomplice candidate, the primary it acted with
    accomplices: list[dict] | None = None
    accomplice_of: dict | None = None

    def role_names(self) -> set[str]:
        return {r.role for r in self.roles}

    def component_names(self) -> set[str]:
        return {c.name for c in self.components}

    def contract_roles(self) -> list[str]:
        names = self.role_names()
        out = []
        if "preparer" in names:
            out.append("preparer")
        if "approver" in names:
            out.append("approver")
        if names & {"payee", "account_holder"} or "own_benefit" in self.component_names():
            out.append("beneficiary")
        shares = any(r.role == "account_holder" and "shares" in r.note for r in self.roles)
        if names & {"owner_or_director", "undeclared_interest", "declared_interest"} or shares:
            out.append("interested_party")
        return out

    def evidence(self) -> list[EvidenceItem]:
        return evidence_items(self)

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
        scheme = SCHEME_OF_PATTERN.get(members[0].pattern, members[0].pattern.removeprefix("crosscheck:"))
        subject_id, subject_name = _subject(members[0].counterparties[0]) if members[0].counterparties else ("", "")
        # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
        digest = hashlib.sha1(json.dumps([scheme, list(key[1]) if isinstance(key[1], tuple) else key[1]])
                              .encode(), usedforsecurity=False).hexdigest()[:10]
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


STRONG_SHARE = 0.1  # task 21: a single signal is strong in the top decile of its finder's leads or of all leads ...
STRONG_FLOOR = 0.5  # ... and above every finder's cap for weak, uncorroborated evidence (0.3 to 0.5)


def ledger_finder(pattern: str) -> bool:
    """A free ledger finder (not a cross-check of held documents)."""
    return not pattern.startswith("crosscheck:")


def _top_count(n: int) -> int:
    return max(1, math.ceil(round(n * STRONG_SHARE, 9)))


def _ranked(leads: list[Lead]) -> tuple[dict[str, list[Lead]], float]:
    """(finder -> its free ledger leads by strength then id, the strength of the weakest lead in the run's top share)."""
    by_finder: dict[str, list[Lead]] = {}
    for lead in leads:
        if ledger_finder(lead.pattern):
            by_finder.setdefault(lead.pattern, []).append(lead)
    every = sorted((lead.strength for ls in by_finder.values() for lead in ls), reverse=True)
    overall = every[_top_count(len(every)) - 1] if every else 1.0
    return {f: sorted(by_finder[f], key=lambda x: (-x.strength, x.lead_id)) for f in sorted(by_finder)}, overall


def finder_thresholds(leads: list[Lead]) -> dict[str, float]:
    """Finder -> the strength a single lead of it must reach to be strong: the weakest lead in the top share of its own
    finder's leads or, if lower, of all ledger leads of the run (a finder with few leads is not held to its own
    decile alone), and above STRONG_FLOOR. Derived from this run's leads only."""
    by_finder, overall = _ranked(leads)
    return {f: max(min(ranked[_top_count(len(ranked)) - 1].strength, overall), STRONG_FLOOR)
            for f, ranked in by_finder.items()}


def strong_leads(leads: list[Lead]) -> dict[str, dict]:
    """Lead id -> {finder, rank, of, threshold} for every strong single signal of this run: at or above its finder's
    threshold (`finder_thresholds`) and strictly above STRONG_FLOOR."""
    by_finder, _ = _ranked(leads)
    thresholds = finder_thresholds(leads)
    out: dict[str, dict] = {}
    for finder, ranked in by_finder.items():
        for rank, lead in enumerate(ranked, start=1):
            if lead.strength >= thresholds[finder] and lead.strength > STRONG_FLOOR:
                out[lead.lead_id] = {"finder": finder, "rank": rank, "of": len(ranked),
                                     "threshold": thresholds[finder]}
    return out


def _mismatch_lead(m: MismatchRef) -> Lead:
    """Same shape as `auditclue.crosschecks.mismatches_to_leads`, without importing the package."""
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
    digest = hashlib.sha1(",".join(sorted(m.fact_ids)).encode(), usedforsecurity=False).hexdigest()[:10]
    pattern = f"crosscheck:{m.check}"
    return Lead(lead_id=f"{pattern}-{digest}", pattern=pattern, entry_ids=list(m.entry_ids),
                counterparties=list(m.counterparties), candidate_person_ids=list(m.persons), proving_document_kinds=[],
                strength=m.severity_hint, innocent_checks=list(m.innocent_checks), summary=m.description)


def is_statement(m: MismatchRef) -> bool:
    """Task 49: a finding about what the books say rather than about money: a no-cash check, or one the cross-check
    marks route "statement"."""
    return bool(NO_CASH.search(m.check)) or m.severity_components.get("route") == "statement"


def _own_hypothesis(m: MismatchRef, hits: list[Hypothesis]) -> bool:
    """Task 44: a finding that shares entries with hypotheses about something else also stands as its own: a no-cash
    finding when none of them is a no-cash scheme (its route-B case would be lost), and a finding that names a person
    and a party by name when none of them is about that party (an undisclosed tie to a landlord found on a payroll
    entry). Task 49, one rule for item 2: a statement finding (`is_statement`) on a cash or control hypothesis stands as
    its own no-cash hypothesis, and on the cash hypothesis it ties no entries (`gate.components` reads only payment
    facts there): its contradiction is about the books, never about money."""
    if is_statement(m) and not any(h.no_cash for h in hits):
        return True
    parties = [c for c in m.counterparties if c and not re.search(r"\d", c)]
    if not m.persons or not parties:
        return False
    from auditclue.roles import matches_subject

    return not any(matches_subject(c, h.subject_id, h.subject_name) for h in hits for c in parties)


def attach_mismatches(hyps: list[Hypothesis], mismatches: list[MismatchRef],
                      people: PeopleGraph | None = None) -> list[Hypothesis]:
    """Attach each mismatch to every hypothesis sharing an entry; an unattached one becomes a hypothesis
    (mismatches with the same check and counterparties share one)."""
    loose: list[MismatchRef] = []
    for m in mismatches:
        hits = [h for h in hyps if set(h.entry_ids) & set(m.entry_ids)]
        for h in hits:
            h.mismatches.append(m)
            h.candidate_person_ids = list(dict.fromkeys([*h.candidate_person_ids, *m.persons, *m.context_persons]))
        if not hits or _own_hypothesis(m, hits):
            loose.append(m)
    by_lead = {}
    new = group_leads([_mismatch_lead(m) for m in loose], people)
    for m in loose:
        by_lead[_mismatch_lead(m).lead_id] = m
    for h in new:
        for lead_id in h.lead_ids:
            m = by_lead[lead_id]
            h.mismatches.append(m)
            h.candidate_person_ids = list(dict.fromkeys([*h.candidate_person_ids, *m.context_persons]))
    # a later loose mismatch sharing entries with a new hypothesis joins it instead of standing alone
    merged: list[Hypothesis] = []
    for h in new:
        # task 49 (review 2): a no-cash finding never joins a hypothesis that is not no-cash, nor the reverse
        target = next((x for x in merged if set(x.entry_ids) & set(h.entry_ids) and x.no_cash == h.no_cash), None)
        if target is None:
            merged.append(h)
        else:
            target.mismatches += h.mismatches
            target.lead_ids += h.lead_ids
            target.leads += h.leads
            target.entry_ids = list(dict.fromkeys(target.entry_ids + h.entry_ids))
            target.candidate_person_ids = list(dict.fromkeys(target.candidate_person_ids + h.candidate_person_ids))
            target.innocent_checks = list(dict.fromkeys(target.innocent_checks + h.innocent_checks))
    return hyps + merged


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
    rows = query_rows(db, f"SELECT entry_number, min({prep}) AS p, min({appr}) AS a, min({posted}) AS d FROM entries "
                          f"WHERE entry_number IN {sql_list(entry_ids)} GROUP BY entry_number ORDER BY entry_number")
    return {r["entry_number"]: EntryPeople(r["p"].strip(), r["a"].strip(), r["d"][:10]) for r in rows}


def load_ledger_rows(db) -> list[dict]:
    """Ledger entries whose memo speaks of a repayment, refund, void or reversal (free; R2)."""
    from auditclue.leads import query_rows
    from auditclue.people import table_columns

    columns = table_columns(db).get("entries", set())
    if not {"entry_number", "memo", "amount"} <= columns:
        return []
    return query_rows(db, "SELECT entry_number, memo, toString(amount) AS amount, toString(posting_date) AS posting_date "
                          "FROM entries WHERE match(lower(memo), 'repa(y|id)|refund|revers|void|credit note|returned') "
                          "ORDER BY entry_number")


def build_cases(leads: list[Lead], facts: list[Fact], people: PeopleGraph, *,
                mismatches: list | None = None, received: set[str] | None = None,
                entry_people: dict[str, EntryPeople] | None = None, unavailable: dict[str, str] | None = None,
                motive_fact_ids: set[str] | None = None, ledger_rows: list[dict] | None = None,
                motives: list | None = None, motive_links: list | None = None, prune: bool = False,
                notes: list[str] | None = None) -> list[CaseFile]:
    """One case per (person, hypothesis), already assessed.

    `mismatches`: `auditclue.crosschecks.Mismatch` objects (or MismatchRef), see `run_crosschecks`.
    `received`: document ids from our PBC log (none -> no document can support the gate).
    `entry_people`: entry id -> who keyed and approved it (ledger), see `load_entry_people`.
    `unavailable`: entry id -> reason a document was not served (recorded as a gap only).
    `motive_fact_ids`: facts the caller flags as motive (board papers, covenants, incentives).
    `motives`: route-B targets (Task 16's `auditclue.motives.Motive`, or any object/dict with motive_id, persons,
    lead_ids/entry_ids, would_miss, metric, threshold, period, ref); see `auditclue.gate.MotiveLike`.
    `motive_links`: `auditclue.motives.MotiveLink`s (`link_leads`): B2 needs `missed_without` for a lead of the
    hypothesis and the person among the motive's persons (certifies, measured by, paid on).
    `ledger_rows`: ledger entries ({entry_number, memo, amount, posting_date}) to find repayments, refunds,
    voids and reversals of a contradicted amount (see `load_ledger_rows`).
    `prune` (task 21, speed): a hypothesis whose every case would be an open file with no component and no document
    request, and none of whose leads is a strong single signal (`strong_leads`), keeps no case files (every case is still
    assessed first: free records alone can clear one). The count goes to `notes`. Such a hypothesis stays visible to
    the selector through its leads, exactly like one without cases.
    """
    received = set(received or ())
    motive_ids = set(motive_fact_ids or ())
    refs = [MismatchRef.of(m) for m in mismatches or []]
    by_id = {f.fact_id: f for f in facts}
    index = AccountIndex(facts, people)
    repetition = repetition_index(refs, by_id, index, list(ledger_rows or []), people)
    cases = []
    strong = set(strong_leads(leads)) if prune else set()
    pruned_pairs = pruned_hyps = 0
    # task 45: the flagged motive facts depend on `facts` and `motive_ids` only, so they are listed once (this scan of
    # every fact ran once per hypothesis); each hypothesis below still builds its own lists from it
    flagged_all = [f for f in facts if f.fact_id in motive_ids]
    for hyp in attach_mismatches(group_leads(leads, people), refs, people):
        mismatch_entries = [e for m in hyp.mismatches for e in m.entry_ids]
        related = related_facts(list(dict.fromkeys(hyp.entry_ids + mismatch_entries)), hyp.subject_id,
                                hyp.subject_name, facts)
        related += [by_id[i] for m in hyp.mismatches for i in m.fact_ids if i in by_id]
        related = list({f.fact_id: f for f in related}.values())
        result = derive_roles(hyp.entry_ids, hyp.subject_id, hyp.subject_kind, hyp.subject_name, related,
                              people, entry_people)
        # assessed even with no related document fact: free records alone can clear a case (a timely disclosure)
        weak = prune and not any(r.lead_id in strong for r in hyp.leads)
        ctx = HypContext(related=list(result.facts.values()), facts=by_id, mismatches=hyp.mismatches,
                         all_mismatches=refs, people=people, entry_people=entry_people or {},
                         repetition=repetition, motive_ids=motive_ids, index=index, ledger_rows=list(ledger_rows or []),
                         motives=list(motives or []), motive_links=list(motive_links or []))
        gaps = list(result.gaps) + [f"{e}: {reason} (a missing document is a gap, not evidence)"
                                    for e, reason in (unavailable or {}).items() if e in hyp.entry_ids]
        flagged = list(flagged_all)  # the caller vouches for their relevance
        built: list[CaseFile] = []
        for pid in dict.fromkeys([*hyp.candidate_person_ids, *result.roles]):
            if not pid:
                continue
            roles = result.roles.get(pid, [])
            fact_ids = list(dict.fromkeys(fid for r in roles for fid in r.fact_ids))
            supporting = [result.facts[fid] for fid in fact_ids if fid in result.facts]
            own_motives = [f for f in flagged if f.person_id in (None, pid)]
            person = people.by_id(pid)
            case = CaseFile(
                person_id=pid, hypothesis_id=hyp.hypothesis_id, hypothesis=hyp,
                lead_id=min(hyp.leads, key=lambda lr: (-lr.strength, lr.lead_id)).lead_id if hyp.leads else "",
                role=roles[0].role if roles else "", roles=roles, supporting=supporting, gaps=list(gaps),
                motive_facts=own_motives,
                received=sorted({f.document_id for f in supporting + own_motives if f.document_id in received}),
                person_name=person.name if person else "", title=person.title if person else "",
            )
            assess(case, ctx, received)
            built.append(case)
        from auditclue.accomplices import examine  # task 37: the second person of a pair; never makes anyone ready

        built += examine(hyp, built, ctx, received)
        # task 44: never a case the selector's L1/L2 link request waits on (selector._link_gap: the person prepared and
        # approved an entry, or keyed the payee's account, and a document of it is held)
        # task 49 (review 2): a ledger self-approval counts when a document of that entry is held, even where the held
        # documents carry no Prepared by / Approved by field of the person's (a payment instruction)
        def _self_approved_held(c) -> bool:
            both = ({e for r in c.roles if r.role == "preparer" for e in r.entry_ids}
                    & {e for r in c.roles if r.role == "approver" for e in r.entry_ids})
            return any(set(ctx.index.entry_docs.get(e, ())) & received for e in both)

        link_pending = [c for c in built if (c.received and "changed_master_data" in c.role_names())
                        or _self_approved_held(c)]
        if weak and built and not link_pending and all(c.status == "open" and not c.components
                                                       and not c.document_requests for c in built):
            pruned_pairs += len(built)
            pruned_hyps += 1
            continue
        cases += built
    if prune and notes is not None:
        notes.append(f"cases: {pruned_pairs} case file(s) on {pruned_hyps} hypothesis(es) not built: open, no evidence "
                     f"component, no document request, and no strong single signal (they stay visible as leads)")
    return cases
