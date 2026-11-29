"""Which ledger entries to request, and why: a request is made only when the free signals give a reason.

A request costs one unit and returns the entry's own paperwork and the records of the people and companies involved in
it, so the craft is choosing the ONE right entry per target. Every planned request carries a structured
justification (target, the free signals behind it, the document kinds expected, and which element it would settle -
contradiction, benefit or knowledge - for which hypothesis); a request with no nameable resolution is not planned.
Tiers, strictly in this order (task 21):

- T1 intersection: an entry flagged by two or more INDEPENDENT finders (different patterns), per ENTRY - two signals
  on different entries of the same target are no intersection. Targets rank by how many of their flagged entries
  coincide, then by the largest share of one finder's flagged entries that coincide (3 of 3 beats 1 of 3).
- T2 single strong signal: a lead in the top decile of its own finder's leads in this run AND above a floor
  (`auditclue.cases.strong_leads`), at most `per_finder(batch)` per finder in one batch.
- T3 gap closing: an open or strong-candidate case with a structured `document_request`, a strong candidate's
  knowledge gap naming entries, or an L1/L2 link to check: the person prepared and approved (or keyed the account of)
  a held payment whose payee account is on file, and their own bank history and personnel file are not held - their
  own pay entry returns them.
- T4 payee sweep, only within an explicit budget: unexplained unregistered payees (`sweep_candidates`), person-prepared
  payments and largest totals first, one entry per payee.
- T5 remaining single signals (`Signals.rest_budget`): the free leads T2 does not take, each finder's next (by strength)
  before any finder's following one.
- T_COVER coverage (task 39), only within its budget (`Signals.cover_budget`), served last (task 51: a blind look after
  every tier a signal or an explicit budget asks for):
  entries NO finder flags, from each non-routine stratum of the ledger (`auditclue.cover.strata`: period-end journals,
  person-keyed entries of a system-posted source, fixed-asset additions, stock adjustments, credit notes after the
  year end, property/rent, financing, payables reduced without cash, off-cycle payroll, rarely used sources). Per
  stratum the largest entry not flagged, held or reversed, then the largest one a rare preparer or a senior title
  keyed or approved (else the second largest); every stratum's first pick before any second.

Task 39 rules over all tiers:
- reversal netting: an entry cleanly reversed (`Signals.reversed`, from `auditclue.cover.reversal_pairs`) is never a
  T2 or T_COVER request (a T2 lead takes another of its entries, or is skipped).
- circuit breaker: a T2 finder or a T1 finder pair named in `Signals.paused` is not bought (`breaker_state` decides
  from the unit outcomes the loop logs: BREAKER_UNITS consecutive dry units pause it; a unit whose documents are not
  read yet is not dry). T3 is limited per gap (GAP_LIMIT), T4/T5/T_COVER by their budgets (`BREAKER_TIERS`).
- T1 caps (task 51): a finder pair coinciding no more than chance is no intersection (`_chance_pairs`); at most
  per_finder(batch) T1 per finder pair in a batch and `Signals.pair_cap` over the run.
- reversal netting never applies to a period_shift lead (its signal is the reversal).
- solved: once a person has a ready case, no request is made that only that (subject, person) justifies: a T1/T2 entry
  whose every hypothesis names only people ready on its subject, or a T3 gap that examines a person ready on its
  subject (a T3 request examining another person on it stays).
- T3 also asks a booking's companion entry in another source (it cites the booking's document number) for a kind the
  booking's own source did not return - no-cash schemes, once per hypothesis - and, for a case held on a same-name
  question, the person's own file.
- probe (`batch(probe=True)`): one entry per scheme family (`FAMILY`, at most PROBE_MAX), preferring ledger sources
  whose documents have not been seen, so the first units test every family and the reader.

Nothing else is requested: a weak single signal is listed by `skipped` with the reason, never bought. One entry per
target, chosen for document yield: `Signals.family_kinds` maps an entry family (its ledger source) to the document
kinds its entries return - learned from the documents held in this run, else what the finders expect - and the entry
whose family returns the most of the kinds the justification needs is chosen (ties: the finder's own order). A
person's own entries are taken earliest first: the earliest pay entry's payslip shows the account in force before any
change in the period, and the personnel file and bank history come with every pay entry.

`held_kinds` maps a subject key (`subject_key`) to the document kinds already held about it; a subject with any is held,
and a second entry of a held subject is requested only for a gap. A gap asked GAP_LIMIT times is parked. A held entry
is never returned. `static` (lead strength order) and `random` (seeded) exist only to compare strategies.
"""

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from auditclue.cases import (
    NO_CASH, STRONG_FLOOR, CaseFile, Hypothesis, _subject, finder_thresholds, group_leads, ledger_finder, strong_leads,
)
from auditclue.models import Lead

Strategy = Literal["utility", "static", "random"]
FLOOR_MIN = 0.05  # kept for callers of `floor`
FLOOR_SHARE_OF_MEDIAN = 0.5
GAP_PRIORITY = 10.0
GAP_LIMIT = 2  # requests per case gap without a status change; then the gap is parked for an auditor
CLOSED = {"cleared", "ready", "held"}
TIERS = ("T1", "T2", "T3", "T4")
ORDER = ("T1", "T2", "T3", "T4", "T5", "T_COVER")  # the order the tiers are served in (task 51: blind cover last)
TIER_NAMES = {"T1": "intersection", "T2": "single strong signal", "T3": "gap closing", "T4": "payee sweep",
              "T_COVER": "coverage", "T5": "remaining single signals"}
BREAKER_UNITS = 5  # consecutive dry units of one finder/tier before it is paused
# tiers the breaker pauses: T3 is already limited per gap (GAP_LIMIT) and T4/T_COVER by their explicit budgets; pausing
# them on dry units lost Halworth on practice (sweep 24: ready at 60 units without, never with a T3/T4 breaker)
BREAKER_TIERS = ("T1", "T2")
PROBE_MAX = 8
# signals that share one cause count once in T1 (review carbon 2; task 51: however strong - a strong one is T2's): each
# of these needs a person's approval of the entry (manual band, split under a limit, own or over-limit approval, and the
# unregistered payee built from them)
SIGNAL_FAMILY = {"unregistered_payee": "person approval", "self_approval": "person approval",
                 "approval_over_limit": "person approval", "manual_approval_band": "person approval",
                 "split_under_limit": "person approval"}
TARGET_TIERS = ("T1", "T2", "T4", "T5")  # tiers whose request opens a target's file (T3 asks named gaps)
COMPANION_LIMIT = 1  # companion-entry requests per hypothesis
ACCOMPLICE_LIMIT = 1  # requests per accomplice not examined (task 51: the documents `auditclue.accomplices` names)
# task 51: a finder pair whose entries coincide no more than CHANCE_LIFT times what their flag rates give at random (in
# the ledger sources they flag) is no intersection: at 1M lines two broad flags meet on thousands of entries by chance
CHANCE_LIFT = 2.0
COVER_KINDS = ["journal_voucher", "entry_correspondence", "approval_record"]
FAMILY = {  # finder -> scheme family (the probe buys one entry per family)
    "duplicate_payment": "paid twice", "fast_payment": "purchasing", "split_under_limit": "purchasing",
    "manual_approval_band": "purchasing", "approval_over_limit": "purchasing", "price_drift": "purchasing",
    "unregistered_payee": "payees", "self_approval": "payees", "expense_claims": "expense claims",
    "payroll_outliers": "payroll", "period_shift": "revenue", "self_funded_customer": "revenue",
    "manual_topside": "books", "costs_as_assets": "books", "writeoffs": "stock",
}
ENTRY_TOKEN = re.compile(r"[A-Za-z]{1,6}-[0-9][A-Za-z0-9-]*[0-9]")
PAYEE_KINDS = ("payee_setup", "account_holder")
PERSON_FILE_KINDS = ("bank_change_history", "personnel_file", "payslip")
ELEMENT_KINDS = {  # which element of a case a document kind can settle
    "contradiction": {"supplier_invoice", "purchase_order", "goods_receipt", "ap_voucher", "claim_form",
                      "expense_receipt", "payslip", "timesheet", "journal_voucher", "bank_statement",
                      "payment_instruction", "payment_confirmation", "wire_instruction", "vendor_master",
                      "supplier_contract_file", "stock_count_sheet", "stock_movements", "sales_order",
                      "customer_invoice", "dispatch_record", "delivery_note", "credit_note", "receipt_advice",
                      "customer_master", "incentive_statement"},
    "benefit": {"payee_setup", "account_holder", "bank_change_history", "personnel_file", "registry_extract",
                "vendor_change_history"},
    "knowledge": {"entry_correspondence", "entry_change_history", "approval_record"},
}
SCHEME_WORDS = {
    "duplicate_payments": "duplicate payments",
    "duplicate_payment": "duplicate payments",
    "fast_payment": "unusually fast payment",
    "split_purchases": "purchases split under an approval limit",
    "split_under_limit": "purchases split under an approval limit",
    "manual_approval_band": "person approval where the system normally approves",
    "expense_claims": "expense claims above their receipts",
    "payroll_outliers": "unusual payroll payments",
    "ghost_payroll": "pay to employees who should not be paid",
    "phantom_supplier": "goods accepted without a stores record",
    "claim_above_receipt": "expense claims above their receipts",
    "payee_account_held_by_other": "payments into an account held by someone else",
    "payee_account_vs_master": "payments to an account that differs from the master record",
    "leaver_paid_or_reactivated": "pay to a leaver",
    "self_approval": "payments prepared and approved by the same person",
    "unregistered_payee": "payments to a payee in no supplier, customer or staff list",
    "approval_over_limit": "approval above the approver's limit",
}


class HeldLike(Protocol):
    def held(self, entry_id: str) -> bool: ...


class Choice(BaseModel):
    entry_id: str
    hypothesis_id: str
    lead_ids: list[str]
    score: float
    reason: str  # one plain sentence for an auditor (shown in the UI as selection_reason)
    expected_document_kinds: list[str] = Field(default_factory=list)
    hypothesis_ids: list[str] = Field(default_factory=list)  # every hypothesis the entry serves
    finishing: bool = False  # requested for a named gap of an existing case
    gap_key: str = ""  # which case gap it serves (the loop parks a gap after GAP_LIMIT requests)
    tier: str = ""  # T1..T4 (utility strategy)
    justification: dict = Field(default_factory=dict)  # target, signals, expected kinds, settles


@dataclass
class Signals:
    """Free inputs beyond the leads. `entry_flags`: per-entry flags a finder raises without a lead ({entry_id, finder,
    target, reason}); `sweep`: `sweep_candidates` rows (optionally with `person_prepared`); `sweep_budget`: sweep
    requests still allowed; `entry_family` / `entry_date`: entry -> ledger source / posting date; `family_kinds`: family
    -> document kinds its entries return; `learned_families`: families whose kinds come from held documents."""

    entry_flags: list[dict] = field(default_factory=list)
    sweep: list[dict] = field(default_factory=list)
    sweep_budget: int = 0
    entry_family: dict[str, str] = field(default_factory=dict)
    entry_date: dict[str, str] = field(default_factory=dict)
    family_kinds: dict[str, list[str]] = field(default_factory=dict)
    learned_families: list[str] = field(default_factory=list)
    companions: dict[str, list[str]] = field(default_factory=dict)  # entry -> entries citing its document number
    # task 39: `cover` - `auditclue.cover.strata` rows; `cover_budget` - T_COVER requests still allowed; `reversed` -
    # entry -> the entry that cleanly reverses it; `paused` - breaker key -> why it is paused
    cover: list[dict] = field(default_factory=list)
    cover_budget: int = 0
    rest_budget: int = 0  # T5 requests still allowed (the single signals T2 does not take, in rank order)
    # task 51: T1 requests per finder pair ("a+b") over the run - `pair_used` so far, at most `pair_cap` (0: no cap)
    pair_cap: int = 0
    pair_used: dict[str, int] = field(default_factory=dict)
    reversed: dict[str, str] = field(default_factory=dict)
    paused: dict[str, str] = field(default_factory=dict)


def per_finder(batch: int) -> int:
    """At most this many T2 requests of one finder in one batch: half a batch, so one finder cannot fill it."""
    return max(1, batch // 2)


# ---------------------------------------------------------------- hypotheses and subjects


def _hypotheses(leads: list[Lead], cases: list[CaseFile]) -> tuple[list[Hypothesis], dict[str, list[CaseFile]]]:
    by_hyp: dict[str, list[CaseFile]] = {}
    hyps: dict[str, Hypothesis] = {}
    for c in cases:
        by_hyp.setdefault(c.hypothesis_id, []).append(c)
        hyps.setdefault(c.hypothesis_id, c.hypothesis)
    for h in group_leads(leads):
        hyps.setdefault(h.hypothesis_id, h)
    return list(hyps.values()), by_hyp


def subject_key(h: Hypothesis, lead_map: dict | None = None) -> str:
    """The subject whose file one entry returns: the counterparty, else the single person the scheme is
    about (an employee's claims or pay), else the hypothesis itself."""
    # a lead's `subject` names the file only when it names no counterparty (a counterparty's file is the counterparty's,
    # even when a finder also names, say, the approver who holds its exceptions)
    subjects = {getattr(lead_map[r.lead_id], "subject", None) for r in h.leads if lead_map and r.lead_id in lead_map
                and not lead_map[r.lead_id].counterparties}
    subjects.discard(None)
    if len(subjects) == 1:  # the record the finder names (e.g. "employee 123456")
        return f"subject:{subjects.pop()}"
    if h.subject_kind == "employee" and not h.subject_id.startswith("supplier") and len(h.candidate_person_ids) == 1:
        return f"person:{h.candidate_person_ids[0]}"
    if h.subject_id:
        return h.subject_id
    if len(h.candidate_person_ids) == 1:
        return f"person:{h.candidate_person_ids[0]}"
    return h.hypothesis_id


def scheme_words(scheme: str) -> str:
    scheme = scheme.removeprefix("crosscheck:")
    return SCHEME_WORDS.get(scheme, scheme.replace("_", " "))


def _subject_text(h: Hypothesis, cases: list[CaseFile]) -> str:
    kind = h.subject_kind if h.subject_kind != "unknown" else ""
    if h.subject_id and not subject_key(h).startswith("person:"):
        name = h.subject_name if h.subject_name and h.subject_name != h.subject_id else ""
        label = f"{name} ({h.subject_id})" if name else h.subject_id
        if not kind:
            kind = "account" if h.subject_id.upper().startswith("ACCT") else "counterparty"
        return f"{kind} {label}"
    if len(h.candidate_person_ids) == 1:
        pid = h.candidate_person_ids[0]
        name = next((c.person_name for c in cases if c.person_id == pid and c.person_name), "")
        return f"employee {name} ({pid})" if name else f"employee {pid}"
    return ""


def _lead_map(leads: list[Lead]) -> dict[str, Lead]:
    return {lead.lead_id: lead for lead in leads}


def _ordered_entries(h: Hypothesis, leads: dict[str, Lead]) -> list[str]:
    """The hypothesis' entries, best first: each lead's request entry by lead strength, then the rest in
    each lead's own order (finders put the most informative entry, the invoice, first)."""
    refs = sorted(h.leads, key=lambda r: (-r.strength, r.lead_id))
    first = [leads[r.lead_id].request_entry_id for r in refs if r.lead_id in leads and leads[r.lead_id].request_entry_id]
    rest = [e for r in refs for e in (leads[r.lead_id].entry_ids if r.lead_id in leads else r.entry_ids)]
    return list(dict.fromkeys([*first, *rest, *h.entry_ids]))


def _strength(h: Hypothesis) -> float:
    return max((r.strength for r in h.leads), default=0.0)


def _open_share(cases: list[CaseFile]) -> float:
    if not cases:
        return 1.0
    return sum(1 for c in cases if c.status not in CLOSED) / len(cases)


def _subject_held(hyps: list[Hypothesis], held: HeldLike, held_kinds: dict[str, set[str]] | None,
                  lead_map: dict[str, Lead] | None = None) -> set[str]:
    """Hypothesis ids whose subject's file is held: an entry of the same subject is held, or the main document
    kind this hypothesis' leads expect (the first proving kind, e.g. the claim form) is already held about the
    subject (any kind if they expect none)."""
    by_key: dict[str, list[Hypothesis]] = {}
    for h in hyps:
        by_key.setdefault(subject_key(h, lead_map), []).append(h)
    out = set()
    for key in sorted(by_key):
        members = by_key[key]
        entry_held = any(held.held(e) for h in members for e in h.entry_ids)
        kinds = (held_kinds or {}).get(key, set())
        for h in members:
            expected = {lead_map[r.lead_id].proving_document_kinds[0] for r in h.leads
                        if lead_map and r.lead_id in lead_map and lead_map[r.lead_id].proving_document_kinds}
            if entry_held or (kinds and (not expected or kinds & expected)):
                out.add(h.hypothesis_id)
    return out


def _base_scores(hyps: list[Hypothesis], by_hyp: dict[str, list[CaseFile]]) -> dict[str, float]:
    out = {}
    for h in hyps:
        cases = by_hyp.get(h.hypothesis_id, [])
        out[h.hypothesis_id] = 0.0 if cases and all(c.status in CLOSED for c in cases) else \
            round(_strength(h) * _open_share(cases), 6)
    return out


def floor(base: dict[str, float]) -> float:
    """Half the median of the positive scores, at least FLOOR_MIN (kept for the comparison strategies' callers)."""
    import statistics

    positive = [v for v in base.values() if v > 0]
    if not positive:
        return FLOOR_MIN
    return round(max(FLOOR_MIN, FLOOR_SHARE_OF_MEDIAN * statistics.median(positive)), 6)


# ---------------------------------------------------------------- document yield


def _yield_order(entries: list[str], wanted: list[str], signals: Signals, *, flagged: set[str] | None = None,
                 earliest: bool = False) -> list[str]:
    """Entries best first for the kinds wanted: the family that returns most of them, then (task 51) a family not known
    to lack the first kind wanted before one whose held documents show it does not return it, then flagged entries,
    then (for a person's own entries) the earliest, then the given order."""
    want = set(wanted)
    primary = wanted[0] if wanted else ""
    learned = set(signals.learned_families)

    def key(item):
        index, entry = item
        family = signals.entry_family.get(entry, "")
        kinds = set(signals.family_kinds.get(family, ()))
        lacks = bool(primary) and family in learned and primary not in kinds
        date = signals.entry_date.get(entry, "9999") if earliest and signals.entry_date else ""
        return (-len(kinds & want), lacks, entry not in (flagged or set()), date, index)

    return [e for _, e in sorted(enumerate(entries), key=key)]


def _expected(entry: str, wanted: list[str], signals: Signals) -> list[str]:
    """What the entry should return: its family's kinds learned from held documents, then the kinds wanted (a source
    mixes entry kinds - an accrual and a wire in one journal - so what one entry returned never replaces what this
    request needs; review neon 1)."""
    family = signals.entry_family.get(entry, "")
    if family and family in signals.learned_families:
        return list(dict.fromkeys([*signals.family_kinds.get(family, []), *wanted]))
    return list(dict.fromkeys(wanted))


def _settles(kinds: list[str], hyp_ids: list[str], only: str | None = None) -> list[dict]:
    out = []
    for element in ("contradiction", "benefit", "knowledge"):
        if only and element != only:
            continue
        hits = sorted(ELEMENT_KINDS[element] & set(kinds))
        if hits:
            out += [{"element": element, "hypothesis_id": h, "by": hits} for h in hyp_ids]
    return out


# ---------------------------------------------------------------- gaps (T3)


def _gaps(c: CaseFile, h: Hypothesis, order: list[str], held: HeldLike, held_kinds: dict[str, set[str]] | None,
          person_entries, parked: dict[str, int], lead_map: dict[str, Lead]) -> list[tuple[list[str], str, str, str]]:
    """(entries not held, kind wanted, subject person, gap key) for each open gap of this case, read only from
    structured data: the case's `document_requests` (a kind wanted for a person: their own pay or claim entry
    returns it), the L1/L2 link check (`_link_gap`), and a strong candidate's knowledge gap (the entries it names, then
    the hypothesis' others). A kind already held for that person is no gap; a gap asked GAP_LIMIT times is parked."""
    out = []
    requests = [dict(r) for r in getattr(c, "document_requests", None) or []]
    link = _link_gap(c, h, held, held_kinds, lead_map)
    if link and not any(str(r.get("subject_person") or "") == c.person_id for r in requests):
        requests.append(link)
    # a document request drives a purchase only for a case that already stands on something: an established
    # component, or the person's own act on a held payment (the L1/L2 check); an actor with nothing else is no reason
    standing = bool(c.components) or link is not None or _own_act(c, held)
    for req in requests if standing else []:
        kind, subject = str(req.get("kind") or ""), str(req.get("subject_person") or "")
        party = str(req.get("subject_party") or "")
        if kind and not subject and party:  # e.g. the payee's registry extract: any entry of the party returns it
            key = f"document|{kind}|party:{party}"
            if kind in (held_kinds or {}).get(subject_key(h, lead_map), set()) or parked.get(key, 0) >= GAP_LIMIT:
                continue
            entries = [e for e in order if not held.held(e)]
            if entries:
                out.append((entries, kind, f"party:{party}", key))
            continue
        if not kind or not subject or kind in (held_kinds or {}).get(f"person:{subject}", set()):
            continue
        key = f"document|{kind}|{subject}"  # parked per requested document, whichever cases want it
        if parked.get(key, 0) >= GAP_LIMIT or person_entries is None:
            continue
        entries = [e for e in person_entries(subject) if not held.held(e)]
        if entries:
            out.append((entries, kind, subject, key))
    if c.status == "strong_candidate":
        key = f"{c.person_id}|{c.hypothesis_id}|knowledge"
        for gap in c.gaps:
            if not gap.startswith("knowledge:") or parked.get(key, 0) >= GAP_LIMIT:
                continue
            named = [e for e in ENTRY_TOKEN.findall(gap) if e in h.entry_ids]
            fresh = [e for e in named if not held.held(e)] or [e for e in order if not held.held(e)]
            if fresh:
                out.append((fresh, "knowledge", c.person_id, key))
            break
    return out


def _own_act(c: CaseFile, held: HeldLike) -> bool:
    """The person prepared and approved a held entry themselves, or keyed the payee's account: a case that stands on
    the person's own act (a document request of the gate for it is bought even before any component is shown)."""
    roles = {r.role: set(r.entry_ids) for r in c.roles}
    return "changed_master_data" in roles or any(held.held(e) for e in roles.get("preparer", set())
                                                 & roles.get("approver", set()))


def _link_gap(c: CaseFile, h: Hypothesis, held: HeldLike, held_kinds: dict[str, set[str]] | None,
              lead_map: dict[str, Lead]) -> dict | None:
    """The L1/L2 link check as a document request: the person's own act on a held payment (they prepared AND approved
    it, or keyed the payee's account) whose payee setup or account holder is held, while their own bank history and
    personnel file are not. Those decide whether the account is (or was) their own (L1) or the holder address their
    home (L2); their own pay entry returns both."""
    kinds = held_kinds or {}
    roles = {r.role: set(r.entry_ids) for r in c.roles}
    prepared, approved = roles.get("preparer", set()), roles.get("approver", set())
    own = sorted(e for e in prepared & approved if held.held(e))
    keyed = "changed_master_data" in roles
    if not own and not keyed:
        return None
    if not set(PAYEE_KINDS) & kinds.get(subject_key(h, lead_map), set()):
        return None  # no payee account on file for this subject yet
    if set(PERSON_FILE_KINDS[:2]) <= kinds.get(f"person:{c.person_id}", set()):
        return None  # both the bank history and the personnel file are held (either alone does not settle L1/L2)
    act = f"prepared and approved {own[0]} themselves" if own else "keyed the payee's account"
    return {"kind": "bank_change_history", "subject_person": c.person_id,
            "reason": f"{c.person_id} {act}; their own bank history and personnel file show whether the payee's "
                      f"account is or was their own, or the holder address their home"}


# ---------------------------------------------------------------- the tiers


class _Cand:
    def __init__(self, entry_id: str, tier: str, rank: tuple):
        self.entry_id, self.tier, self.rank = entry_id, tier, rank
        self.score = 0.0
        self.hyps: list[Hypothesis] = []
        self.lead_ids: list[str] = []
        self.finder = ""
        self.finishing: tuple | None = None
        self.gap_key = ""
        self.target = ""
        self.target_text = ""
        self.signals: list[dict] = []
        self.expected: list[str] = []
        self.settles: list[dict] = []
        self.note = ""
        self.reason = ""
        self.stratum: dict | None = None  # T_COVER: the stratum row (key, label, ...)
        self.preferred = ""  # T_COVER: why the entry was preferred (rare preparer, senior title)
        self.askers: set[tuple[str, str]] = set()  # T3: (subject key, person) of every case asking this gap


def _flag_target(lead: Lead) -> str:
    """The target a lead's per-entry flag points at; '' when the lead names several counterparties (its entries are
    not all about the first one; `_entry_flags` then takes the entry's other flags' target; review neon 6)."""
    if len(lead.counterparties) > 1:
        return ""
    if lead.counterparties:
        return _subject(lead.counterparties[0])[0]
    return lead.subject or lead.lead_id


def _entry_flags(leads: list[Lead], signals: Signals) -> dict[str, dict[str, dict]]:
    """Entry -> finder -> flag {finder, lead_id, strength, target, reason}: each free ledger lead's flagged entries (all
    its entries when it names none), then the extra flags of `signals` (a finder's own lead flag wins), then every
    payment to an unexplained unregistered payee (finder unregistered_payee)."""
    out: dict[str, dict[str, dict]] = {}
    for lead in sorted(leads, key=lambda x: (x.pattern, -x.strength, x.lead_id)):
        if not ledger_finder(lead.pattern):
            continue
        flagged = lead.flagged_entry_ids or {e: "" for e in lead.entry_ids}
        for entry, why in flagged.items():
            out.setdefault(entry, {}).setdefault(lead.pattern, {
                "finder": lead.pattern, "lead_id": lead.lead_id, "strength": lead.strength,
                "target": _flag_target(lead), "reason": why or scheme_words(lead.pattern)})
    for f in sorted(signals.entry_flags, key=lambda x: (str(x.get("finder")), str(x.get("entry_id")))):
        entry, finder = str(f.get("entry_id") or ""), str(f.get("finder") or "")
        if entry and finder:
            out.setdefault(entry, {}).setdefault(finder, {
                "finder": finder, "lead_id": "", "strength": 0.0, "target": _subject(str(f.get("target") or ""))[0],
                "reason": str(f.get("reason") or scheme_words(finder))})
    for row in sorted(signals.sweep, key=lambda r: str(r.get("name"))):
        if row.get("lookalike") is not None:
            continue
        for entry in row.get("entry_ids") or []:
            out.setdefault(entry, {}).setdefault("unregistered_payee", {
                "finder": "unregistered_payee", "lead_id": "", "strength": 0.0, "target": str(row.get("name")),
                "reason": f"paid to {row.get('name')}, a payee in no supplier, customer or staff list"})
    for entry in sorted(out):  # a flag of a lead naming several counterparties takes the entry's other target
        flags = out[entry]
        named = Counter(f["target"] for f in flags.values() if f["target"])
        if any(not f["target"] for f in flags.values()):
            fill = max(named, key=lambda t: (named[t], t)) if named else f"entry:{entry}"
            for f in flags.values():
                if not f["target"]:
                    f["target"] = fill
    return out


def pair_key(finders) -> str:
    return "+".join(sorted(finders))


def _independent_pairs(flags: dict[str, dict]) -> list[tuple[str, str]]:
    """The finder pairs on one entry's flags that are of two signal families (`SIGNAL_FAMILY`: two finders of the
    person-approval family are one signal however strong; review carbon 2, task 51)."""
    finders = sorted(flags)
    return [(a, b) for i, a in enumerate(finders) for b in finders[i + 1:]
            if SIGNAL_FAMILY.get(a, a) != SIGNAL_FAMILY.get(b, b)]


_SIZES: dict[int, tuple[int, Counter]] = {}


def _family_sizes(entry_family: dict[str, str]) -> Counter:
    key = id(entry_family)
    hit = _SIZES.get(key)
    if hit is None or hit[0] != len(entry_family):
        _SIZES.clear()
        hit = _SIZES[key] = (len(entry_family), Counter(entry_family.values()))
    return hit[1]


def _chance_pairs(flags: dict[str, dict[str, dict]], entry_family: dict[str, str]) -> set[tuple[str, str]]:
    """Finder pairs whose flags coincide no more than CHANCE_LIFT times the count their flag rates give at random:
    expected = n_a * n_b / N, N the entries of the ledger sources either flags (`entry_family`; none known: no test)."""
    if not entry_family:
        return set()
    flagged: dict[str, int] = Counter()
    sources: dict[str, set[str]] = {}
    together: Counter = Counter()
    for entry, fl in flags.items():
        fam = entry_family.get(entry, "")
        for f in fl:
            flagged[f] += 1
            sources.setdefault(f, set()).add(fam)
        if len(fl) >= 2:
            together.update(_independent_pairs(fl))
    sizes = _family_sizes(entry_family)
    out = set()
    for (a, b), k in sorted(together.items()):
        population = sum(sizes.get(fam, 0) for fam in sources[a] | sources[b])
        if population and k <= CHANCE_LIFT * flagged[a] * flagged[b] / population:
            out.add((a, b))
    return out


def _coincide(flags: dict[str, dict], chance: set[tuple[str, str]] = frozenset()) -> bool:
    """Whether an entry's flags are two independent signals: a pair of finders of two signal families that coincides
    more often than chance (`_chance_pairs`)."""
    return len(flags) >= 2 and any(p not in chance for p in _independent_pairs(flags))


class _MemoHeld:
    """`held` answered once per entry within one selection (the gateway's answer cannot change meanwhile)."""

    def __init__(self, held: HeldLike):
        self._held, self._memo = held, {}

    def held(self, entry_id: str) -> bool:
        found = self._memo.get(entry_id)
        if found is None:
            found = self._memo[entry_id] = bool(self._held.held(entry_id))
        return found


class _Ctx:
    def __init__(self, leads, cases, held, held_kinds, person_entries, parked, signals):
        held = held if isinstance(held, _MemoHeld) else _MemoHeld(held)
        self.leads, self.cases, self.held = leads, cases, held
        self.held_kinds, self.person_entries = held_kinds or {}, person_entries
        self.parked, self.signals = parked or {}, signals or Signals()
        self.hyps, self.by_hyp = _hypotheses(leads, cases)
        self.lead_map = _lead_map(leads)
        self.base = _base_scores(self.hyps, self.by_hyp)
        self.held_subjects = _subject_held(self.hyps, held, held_kinds, self.lead_map)
        self.hyp_of_lead = {lid: h for h in self.hyps for lid in h.lead_ids}
        self.hyps_of_entry: dict[str, list[Hypothesis]] = {}
        for h in self.hyps:
            for e in h.entry_ids:
                self.hyps_of_entry.setdefault(e, []).append(h)
        self.strong = strong_leads(leads)
        self.thresholds = finder_thresholds(leads)
        self.flags = _entry_flags(leads, self.signals)
        self.chance = _chance_pairs(self.flags, self.signals.entry_family)
        self.reversed = self.signals.reversed
        hyp_by_id = {h.hypothesis_id: h for h in self.hyps}
        self.solved = {(subject_key(hyp_by_id.get(c.hypothesis_id, c.hypothesis), self.lead_map), c.person_id)
                       for c in cases if c.status == "ready"}
        self.dropped: list[dict] = []  # candidates a task-39 rule removed: {entry_id, tier, rule, why}

    def closed(self, h: Hypothesis) -> bool:
        return self.base[h.hypothesis_id] <= 0

    def fresh_hyps(self, entry: str) -> list[Hypothesis]:
        return [h for h in self.hyps_of_entry.get(entry, []) if not self.closed(h)
                and h.hypothesis_id not in self.held_subjects]


def _t1(ctx: _Ctx) -> list[_Cand]:
    by_target: dict[str, dict[str, set[str]]] = {}  # target -> finder -> flagged entries
    for entry in sorted(ctx.flags):
        for finder, flag in ctx.flags[entry].items():
            by_target.setdefault(flag["target"], {}).setdefault(finder, set()).add(entry)
    coincide: dict[str, list[str]] = {}
    for entry in sorted(ctx.flags):
        if not _coincide(ctx.flags[entry], ctx.chance):
            continue
        targets = sorted({f["target"] for f in ctx.flags[entry].values()})
        target = max(targets, key=lambda t: (sum(1 for f in ctx.flags[entry].values() if f["target"] == t), t))
        coincide.setdefault(target, []).append(entry)
    out = []
    for target in sorted(coincide):
        entries = coincide[target]
        finders = by_target.get(target, {})
        flagged_all = sorted({e for es in finders.values() for e in es})
        if any(ctx.held.held(e) for e in flagged_all) or ctx.held_kinds.get(target):
            continue  # the target's file is held: only a gap justifies another of its entries
        hyps = list({h.hypothesis_id: h for e in entries for h in ctx.hyps_of_entry.get(e, [])}.values())
        if hyps and all(ctx.closed(h) for h in hyps):
            continue
        if any(h.hypothesis_id in ctx.held_subjects and not _several_parties(h, ctx) for h in hyps):
            continue  # (a hypothesis over several counterparties is held for one of them, not this target)
        fresh = [e for e in entries if not ctx.held.held(e)]
        if not fresh:
            continue
        involved = sorted({f for e in entries for f in ctx.flags[e]})
        shares = {f: sum(1 for e in entries if e in finders.get(f, set())) / max(1, len(finders.get(f, set())))
                  for f in involved}
        best_share = max(shares.values())
        strongest = max((fl["strength"] for e in entries for fl in ctx.flags[e].values()), default=0.0)
        wanted = list(dict.fromkeys(k for e in entries for fl in ctx.flags[e].values() if fl["lead_id"]
                                    for k in ctx.lead_map[fl["lead_id"]].proving_document_kinds))
        pick = _yield_order(sorted(fresh, key=lambda e: (-len(ctx.flags[e]), _finder_order(e, ctx.flags[e], ctx),
                                                         e)), wanted, ctx.signals)[0]
        cand = _Cand(pick, "T1", (-len(entries), -best_share, -strongest, target))
        cand.score = round(len(entries) + best_share, 4)
        cand.target = target
        cand.finder = pair_key(f for pair in _independent_pairs(ctx.flags[pick]) if pair not in ctx.chance
                               for f in pair)
        cand.hyps = [h for h in sorted(hyps, key=lambda h: (-_strength(h), h.hypothesis_id)) if not ctx.closed(h)]
        cand.lead_ids = list(dict.fromkeys(fl["lead_id"] for fl in ctx.flags[pick].values() if fl["lead_id"]))
        cand.signals = [{"finder": f, "lead_id": ctx.flags[pick][f]["lead_id"],
                         "strength": ctx.flags[pick][f]["strength"], "entry_id": pick,
                         "reason": ctx.flags[pick][f]["reason"],
                         "coinciding": f"{sum(1 for e in entries if e in finders.get(f, set()))} of "
                                       f"{len(finders.get(f, set()))} flagged entries"}
                        for f in sorted(ctx.flags[pick])]
        cand.expected = _expected(pick, wanted or ["supplier_invoice", "entry_correspondence"], ctx.signals)
        cand.note = (f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'} of this target carry two independent "
                     f"signals at once: {', '.join(entries[:6])}")
        out.append(cand)
    return out


def _several_parties(h: Hypothesis, ctx: "_Ctx") -> bool:
    return any(len(ctx.lead_map[r.lead_id].counterparties) > 1 for r in h.leads if r.lead_id in ctx.lead_map)


def _finder_order(entry: str, flags: dict[str, dict], ctx: "_Ctx") -> tuple:
    """Where the strongest flagging lead puts the entry (its request entry first, then its own order); entries no lead
    flags come last."""
    leads = sorted((ctx.lead_map[f["lead_id"]] for f in flags.values() if f["lead_id"] in ctx.lead_map),
                   key=lambda x: (-x.strength, x.lead_id))
    for lead in leads:
        if entry in lead.entry_ids:
            return (-lead.strength, lead.entry_ids.index(entry))
    return (0.0, 1 << 30)


def _t2(ctx: _Ctx) -> list[_Cand]:
    out, seen = [], set()
    for lead_id in sorted(ctx.strong, key=lambda i: (-ctx.lead_map[i].strength, i)):
        lead, info = ctx.lead_map[lead_id], ctx.strong[lead_id]
        h = ctx.hyp_of_lead.get(lead_id)
        if h is None or ctx.closed(h) or h.hypothesis_id in ctx.held_subjects:
            continue
        key = subject_key(h, ctx.lead_map)
        if key in seen:
            continue
        fresh = [e for e in lead.entry_ids if not ctx.held.held(e)]
        netted = [e for e in fresh if _netted(e, lead, ctx)]
        fresh = [e for e in fresh if not _netted(e, lead, ctx)]
        if not fresh:
            if netted:
                ctx.dropped.append({"entry_id": netted[0], "tier": "T2", "rule": "reversed", "lead_id": lead_id,
                                    "why": f"every unrequested entry of it is cleanly reversed (e.g. {netted[0]} by "
                                           f"{ctx.reversed[netted[0]]})"})
            continue
        seen.add(key)
        pick = _yield_order(fresh, lead.proving_document_kinds, ctx.signals,
                            flagged=set(lead.flagged_entry_ids) or None)[0]
        cand = _Cand(pick, "T2", (-lead.strength, lead_id))
        cand.score, cand.finder, cand.target = lead.strength, lead.pattern, key
        cand.hyps = [h] + [x for x in ctx.fresh_hyps(pick) if x.hypothesis_id != h.hypothesis_id]
        cand.lead_ids = [lead_id] + [r.lead_id for x in cand.hyps[1:] for r in x.leads if pick in r.entry_ids]
        cand.signals = [{"finder": lead.pattern, "lead_id": lead_id, "strength": lead.strength, "entry_id": pick,
                         "reason": lead.flagged_entry_ids.get(pick) or scheme_words(lead.pattern),
                         "rank": f"{info['rank']} of {info['of']} leads of this finder",
                         "threshold": ctx.thresholds.get(lead.pattern, STRONG_FLOOR)}]
        cand.expected = _expected(pick, lead.proving_document_kinds, ctx.signals)
        out.append(cand)
    return out


NETTING_EXEMPT = ("period_shift",)  # a finder whose signal IS the reversal (cut-off): its entries are never netted


def _netted(entry: str, lead: Lead, ctx: "_Ctx") -> bool:
    return entry in ctx.reversed and lead.pattern not in NETTING_EXEMPT


def _rest_order(ctx: _Ctx) -> list[str]:
    """Free ledger leads T2 does not take (not strong), best first: each finder's next lead before any finder's
    following one (rank within its finder, then strength), so one noisy finder cannot hold the rest back."""
    by_finder: dict[str, list[Lead]] = {}
    for lead in ctx.leads:
        if ledger_finder(lead.pattern):
            by_finder.setdefault(lead.pattern, []).append(lead)
    keyed = []
    for pattern, items in by_finder.items():
        # rank among the leads T2 does not take (task 51: counting the strong ones put a finder's best remaining lead
        # behind every other finder's first, however weak)
        rest = [x for x in sorted(items, key=lambda x: (-x.strength, x.lead_id)) if x.lead_id not in ctx.strong]
        for rank, lead in enumerate(rest):
            keyed.append(((rank, -lead.strength, lead.lead_id), lead.lead_id))
    return [lead_id for _, lead_id in sorted(keyed)]


def _t5(ctx: _Ctx) -> list[_Cand]:
    """T5 (review carbon 1 / neon 3): the single signals outside T2 - below their finder's top decile or under the
    floor (e.g. pay after a final payslip, capped at 0.3) - reachable within an explicit budget, in `_rest_order`."""
    out, seen = [], set()
    for i, lead_id in enumerate(_rest_order(ctx)):
        lead = ctx.lead_map[lead_id]
        h = ctx.hyp_of_lead.get(lead_id)
        if h is None or ctx.closed(h) or h.hypothesis_id in ctx.held_subjects:
            continue
        key = subject_key(h, ctx.lead_map)
        if key in seen:
            continue
        fresh = [e for e in lead.entry_ids if not ctx.held.held(e) and not _netted(e, lead, ctx)]
        if not fresh:
            continue
        seen.add(key)
        pick = _yield_order(fresh, lead.proving_document_kinds, ctx.signals,
                            flagged=set(lead.flagged_entry_ids) or None)[0]
        cand = _Cand(pick, "T5", (i, lead_id))
        cand.score, cand.finder, cand.target = lead.strength, lead.pattern, key
        cand.hyps = [h] + [x for x in ctx.fresh_hyps(pick) if x.hypothesis_id != h.hypothesis_id]
        cand.lead_ids = [lead_id]
        cand.signals = [{"finder": lead.pattern, "lead_id": lead_id, "strength": lead.strength, "entry_id": pick,
                         "reason": lead.flagged_entry_ids.get(pick) or scheme_words(lead.pattern),
                         "rank": f"rest rank {i + 1}",
                         "threshold": ctx.thresholds.get(lead.pattern, STRONG_FLOOR)}]
        cand.expected = _expected(pick, lead.proving_document_kinds, ctx.signals)
        out.append(cand)
    return out


def _t3(ctx: _Ctx) -> list[_Cand]:
    by_key: dict[str, _Cand] = {}
    cases = sorted(ctx.cases, key=lambda c: (c.status != "strong_candidate", -_strength(c.hypothesis), c.person_id,
                                            c.hypothesis_id))
    hyps = {h.hypothesis_id: h for h in ctx.hyps}
    orders: dict[str, list[str]] = {}
    for c in cases:
        identity = _identity_gap(c, ctx)
        accomplice = _accomplice_gaps(c, ctx)
        if c.status in CLOSED and not identity and not accomplice:
            continue
        h = hyps.get(c.hypothesis_id, c.hypothesis)
        if c.status in CLOSED:  # held only on a name the documents cannot tie to the person: their own file decides
            gaps = identity + accomplice
        else:
            gaps = None
        order = orders.get(h.hypothesis_id)
        if order is None:
            order = orders[h.hypothesis_id] = _ordered_entries(h, ctx.lead_map)
        if gaps is None:
            gaps = _gaps(c, h, order, ctx.held, ctx.held_kinds, ctx.person_entries, ctx.parked, ctx.lead_map)
            gaps += _companion_gaps(c, h, ctx) + accomplice
        for entries, kind, subject, key in gaps:
            asker = (subject_key(h, ctx.lead_map), c.person_id)
            if key in by_key:
                cand = by_key[key]
                if h.hypothesis_id not in {x.hypothesis_id for x in cand.hyps}:
                    cand.hyps.append(h)
                cand.askers.add(asker)
                continue
            if kind == "knowledge":
                wanted, pick = ["entry_correspondence", "entry_change_history"], entries[0]
            elif subject.startswith("companion:"):
                wanted, pick = [kind], entries[0]
            elif subject.startswith("party:"):
                wanted = [kind]
                pick = _yield_order(entries, wanted, ctx.signals)[0]
            elif subject.startswith("accomplice:"):
                wanted, pick = [kind], entries[0]
            else:
                # the person-file kinds that come with a pay entry, less those already held (task 51: a held personnel
                # file made a claim entry that returns only it look as good as a pay entry)
                have = ctx.held_kinds.get(f"person:{subject}", set())
                wanted = [kind] + [k for k in PERSON_FILE_KINDS if kind in PERSON_FILE_KINDS and k != kind
                                   and k not in have]
                pick = _yield_order(entries, wanted, ctx.signals, earliest=True)[0]
            cand = _Cand(pick, "T3", (c.status != "strong_candidate", -_strength(h), key))
            cand.score = round(GAP_PRIORITY + _strength(h), 4)
            cand.finishing, cand.gap_key = (c, kind, subject, key), key
            cand.askers = {asker}
            cand.hyps = [h]
            cand.lead_ids = [r.lead_id for r in h.leads if pick in r.entry_ids] or h.lead_ids[:1]
            cand.target = subject if subject.startswith(("party:", "companion:")) else \
                f"person:{subject.removeprefix('accomplice:')}"
            reason = next((str(r.get("reason") or "") for r in c.document_requests if r.get("kind") == kind
                           and r.get("subject_person") == subject), "")
            held_parts = sorted({comp.name for comp in c.components})
            cand.signals = [{"finder": "case", "case": f"{c.person_id} on {c.hypothesis_id} ({c.status})",
                             "established": held_parts, "reason": reason or (
                                 _link_gap(c, h, ctx.held, ctx.held_kinds, ctx.lead_map) or {}).get("reason", "")
                             or f"{kind.replace('_', ' ')} wanted"}]
            cand.expected = _expected(pick, wanted, ctx.signals)
            by_key[key] = cand
    return list(by_key.values())


def _identity_gap(c: CaseFile, ctx: _Ctx) -> list[tuple[list[str], str, str, str]]:
    """A case held on an unanswered same-name question (a document names the person by name only) is settled by the
    person's own file (address, account, date of birth): their own pay or claim entry, as a document request would
    ask (the same gap key, so it parks with it)."""
    if c.status != "held" or ctx.person_entries is None:
        return []
    if not any(getattr(x, "kind", "") == "same_name" and not getattr(x, "answered_by", None)
               for x in getattr(c, "counter", None) or []):
        return []
    kind = "personnel_file"
    key = f"document|{kind}|{c.person_id}"
    if kind in ctx.held_kinds.get(f"person:{c.person_id}", set()) or ctx.parked.get(key, 0) >= GAP_LIMIT:
        return []
    entries = [e for e in ctx.person_entries(c.person_id) if not ctx.held.held(e)]
    return [(entries, kind, c.person_id, key)] if entries else []


def _accomplice_gaps(c: CaseFile, ctx: _Ctx) -> list[tuple[list[str], str, str, str]]:
    """Task 51: a second person of a pair that `auditclue.accomplices` could not examine (`not_examined`) with the
    documents that would settle it: the first settle document not held - its own entry, else the person's own pay or
    claim entry for a file kind, else an entry of the party - once per person (ACCOMPLICE_LIMIT)."""
    out = []
    order = None
    for v in c.accomplices or []:
        pid = str(v.get("person_id") or "")
        if v.get("classification") != "not_examined" or not pid:
            continue
        key = f"accomplice|{pid}"
        if ctx.parked.get(key, 0) >= ACCOMPLICE_LIMIT or any(g[3] == key for g in out):
            continue
        for s in v.get("settle") or []:
            kind, entry = str(s.get("kind") or ""), str(s.get("entry_id") or "")
            person, party = str(s.get("subject_person") or ""), str(s.get("subject_party") or "")
            if not kind:
                continue
            if entry:
                if not ctx.held.held(entry):
                    out.append(([entry], kind, f"accomplice:{pid}", key))
                    break
                continue
            if person and ctx.person_entries is not None:
                if kind in ctx.held_kinds.get(f"person:{person}", set()):
                    continue
                entries = [e for e in ctx.person_entries(person) if not ctx.held.held(e)]
                if entries:
                    out.append((entries, kind, person, key))
                    break
                continue
            if party:
                if order is None:
                    order = [e for e in _ordered_entries(c.hypothesis, ctx.lead_map) if not ctx.held.held(e)]
                if order:
                    out.append((order, kind, f"party:{party}", key))
                    break
    return out


def _companion_gaps(c: CaseFile, h: Hypothesis, ctx: _Ctx) -> list[tuple[list[str], str, str, str]]:
    """A booking's companion entry in another ledger source (its memo or document number cites the held entry's
    document number, e.g. the cost-of-sales relief that cites a sale's invoice) for a kind the hypothesis' leads want
    and the held entry did not return: the companion's source is learned to return that kind, or has never been
    asked. Only for schemes in which nobody takes money (their evidence sits in such companions; a payment chain is
    found by the tiers above), once per hypothesis (`parked`)."""
    if not NO_CASH.search(h.scheme or ""):
        return []
    key = f"companion|{h.hypothesis_id}"
    if ctx.parked.get(key, 0) >= COMPANION_LIMIT:
        return []
    sig = ctx.signals
    wanted = list(dict.fromkeys(k for r in h.leads if r.lead_id in ctx.lead_map
                                for k in ctx.lead_map[r.lead_id].proving_document_kinds))
    have = set(ctx.held_kinds.get(subject_key(h, ctx.lead_map), set()))
    out = []
    for e in h.entry_ids:
        if not ctx.held.held(e) or e not in sig.companions:
            continue
        family = sig.entry_family.get(e, "")
        returned = set(sig.family_kinds.get(family, [])) if family in sig.learned_families else set()
        missing = [k for k in wanted if k not in have and k not in returned]
        if not missing:
            continue
        options = []
        for comp in sig.companions[e]:
            fam = sig.entry_family.get(comp, "")
            if ctx.held.held(comp) or not fam or fam == family:
                continue
            if fam in sig.learned_families:
                kinds = [k for k in missing if k in sig.family_kinds.get(fam, [])]
                if kinds:
                    options.append((0, comp, kinds[0]))
            else:
                options.append((1, comp, missing[0]))  # a source never asked: what it returns is unknown
        if options:
            _, comp, kind = min(options)
            out.append(([comp], kind, f"companion:{e}", key))
            break
    return out


def _t4(ctx: _Ctx) -> list[_Cand]:
    out = []
    rows = [r for r in ctx.signals.sweep if r.get("lookalike") is None]
    rows.sort(key=lambda r: (not r.get("person_prepared", bool(r.get("preparers"))), -float(r.get("total") or 0),
                             str(r.get("name"))))
    for i, row in enumerate(rows):
        entries = list(dict.fromkeys([*([row["first_entry_id"]] if row.get("first_entry_id") else []),
                                      *(row.get("entry_ids") or [])]))
        if not entries or any(ctx.held.held(e) for e in entries) or ctx.held_kinds.get(str(row.get("name"))):
            continue
        pick = _yield_order(entries, list(PAYEE_KINDS), ctx.signals)[0]
        cand = _Cand(pick, "T4", (i,))
        cand.target = cand.target_text = str(row.get("name"))
        cand.score = round(float(row.get("total") or 0.0), 2)
        cand.hyps = ctx.fresh_hyps(pick)
        cand.signals = [{"finder": "unregistered_payee", "entry_id": pick, "payments": row.get("payments"),
                         "total": row.get("total"), "person_prepared": row.get("person_prepared"),
                         "reason": "a payee in no supplier, customer or staff list, not explained by the records"}]
        cand.expected = _expected(pick, list(PAYEE_KINDS) + ["payment_instruction", "entry_correspondence"],
                                  ctx.signals)
        cand.note = f"{row.get('payments')} payment(s), total {float(row.get('total') or 0):,.2f}"
        out.append(cand)
    return out


def _tcover(ctx: _Ctx) -> list[_Cand]:
    """Per stratum the largest entry no finder flags (not held, not reversed), then the largest a rare preparer or a
    senior title keyed or approved, else the second largest; every stratum's first pick ranks before any second."""
    if not ctx.signals.cover:
        return []
    flagged = set(ctx.flags) | {e for lead in ctx.leads for e in lead.entry_ids}
    taken: set[str] = set()
    picks: list[tuple[int, int, dict, dict, str]] = []  # (round, stratum order, stratum, entry row, how)
    pools = []
    for order, s in enumerate(ctx.signals.cover):
        rows = s.get("entries") or []
        bought = sum(1 for r in rows if r["entry_id"] not in flagged and ctx.held.held(r["entry_id"]))
        pool = [r for r in rows if r["entry_id"] not in flagged and not r.get("reversed")
                and r["entry_id"] not in ctx.reversed and not ctx.held.held(r["entry_id"])]
        if bought < 2:
            pools.append((order, s, pool, bought))
    for order, s, pool, bought in pools:  # round 1: the largest of each stratum not yet looked at
        first = next((r for r in pool if r["entry_id"] not in taken), None) if bought == 0 else None
        if first is not None:
            taken.add(first["entry_id"])
            picks.append((0, order, s, first, "largest"))
    for order, s, pool, bought in pools:  # round 2: the largest preferred one, else the next largest
        rest = [r for r in pool if r["entry_id"] not in taken]
        # of another series than the stratum's first look (another payee or memo form), when there is one: a second
        # month of the same rent or payroll run tells little the first did not
        seen_series = {r.get("series") for r in s.get("entries") or []
                       if r.get("series") and (r["entry_id"] in taken or ctx.held.held(r["entry_id"]))}
        rest = [r for r in rest if r.get("series") not in seen_series] or rest
        second = next((r for r in rest if r.get("preferred")), rest[0] if rest else None)
        if second is not None:
            taken.add(second["entry_id"])
            picks.append((1, order, s, second, "preferred" if second.get("preferred") else "next"))
    out = []
    for rnd, order, s, row, how in picks:
        ids = s.get("all_ids") or [r["entry_id"] for r in s.get("entries") or []]
        size = int(s.get("size") or len(ids))
        in_flags = sum(1 for e in ids if e in flagged)
        in_reversed = int(s.get("reversed") or 0)
        open_ = max(0, size - in_flags - in_reversed)
        cand = _Cand(row["entry_id"], "T_COVER", (rnd, order, row["entry_id"]))
        cand.stratum, cand.preferred = s, str(row.get("preferred") or "")
        cand.target = f"stratum:{s['key']}"
        cand.target_text = s.get("label") or s["key"]
        cand.score = round(float(row.get("amount") or 0.0), 2)
        cover = (f"no finder covers {s.get('label') or s['key']}" if not in_flags else
                 f"finders flag {in_flags} of the {size} entries of {s.get('label') or s['key']}, not this one")
        rank = {"largest": f"largest non-reversed unflagged entry of {open_}",
                "next": f"second largest non-reversed unflagged entry of {open_}",
                "preferred": f"largest of the {open_} non-reversed unflagged entries keyed or approved unusually "
                             f"({cand.preferred})"}[how]
        cand.note = f"{cover}; {rank}"
        cand.signals = [{"finder": "coverage", "stratum": s["key"], "entry_id": row["entry_id"],
                         "amount": row.get("amount"), "source": row.get("source"), "date": row.get("date"),
                         "preparer_id": row.get("preparer_id"), "approver_id": row.get("approver_id"),
                         "preferred": cand.preferred, "flagged_in_stratum": in_flags, "reversed_in_stratum": in_reversed,
                         "stratum_size": size, "reason": cand.note}]
        family = ctx.signals.entry_family.get(row["entry_id"]) or str(row.get("source") or "")
        known = ctx.signals.family_kinds.get(family)
        cand.expected = _expected(row["entry_id"], list(known) if known else list(COVER_KINDS), ctx.signals)
        out.append(cand)
    return out


def _finish(cand: _Cand, ctx: _Ctx) -> _Cand | None:
    """Settles, reason and target text; None when the request would settle nothing nameable."""
    hyp_ids = [h.hypothesis_id for h in cand.hyps] or [_fallback_hyp(cand)]
    if cand.tier == "T3":
        _, kind, _, _ = cand.finishing
        only = "knowledge" if kind == "knowledge" else "benefit" if kind in ELEMENT_KINDS["benefit"] else None
        cand.settles = _settles(cand.expected + [kind], hyp_ids[:1], only)
    elif cand.tier == "T4":
        cand.settles = _settles(cand.expected, hyp_ids, "benefit")
    else:
        cand.settles = _settles(cand.expected, hyp_ids)
    if cand.tier == "T_COVER" and not cand.settles:  # a first look: what the stratum's paperwork shows is not known
        cand.settles = [{"element": "contradiction", "hypothesis_id": hyp_ids[0], "by": ["first look at this stratum"]}]
    if not cand.settles:
        return None
    h = cand.hyps[0] if cand.hyps else None
    if not cand.target_text:
        cand.target_text = _subject_text(h, ctx.by_hyp.get(h.hypothesis_id, [])) if h else cand.target
    cand.reason = _reason(cand, ctx)
    return cand


def _fallback_hyp(cand: _Cand) -> str:
    if cand.tier == "T4":
        return f"sweep:{cand.target}"
    if cand.tier == "T_COVER" and cand.stratum:
        return f"cover:{cand.stratum['key']}"
    return f"entry:{cand.entry_id}"


def _reason(cand: _Cand, ctx: _Ctx) -> str:
    subject = cand.target_text or "a ledger pattern that names no counterparty"
    if cand.tier == "T_COVER":
        s = cand.signals[0]
        why = f", {cand.preferred}" if cand.preferred else ""
        return (f"Entry {cand.entry_id} ({s.get('source')}, {float(s.get('amount') or 0):,.2f}{why}) is examined "
                f"because no ledger check flags it among the {subject}: {cand.note.split('; ', 1)[1]}.")
    if cand.tier == "T1":
        words = "; ".join(scheme_words(s["finder"]) for s in cand.signals)
        return (f"Entry {cand.entry_id} of {subject} carries two independent ledger signals at once ({words}); "
                f"{cand.note.split(':')[0]}, and no document about it is held yet.")
    if cand.tier == "T4":
        return (f"Entry {cand.entry_id} is a payment to {subject}, a payee in no supplier, customer or staff list "
                f"({cand.note}); its payee setup and account holder show who was really paid.")
    if cand.tier == "T3":
        c, kind, person, _ = cand.finishing
        h = cand.hyps[0]
        who = c.person_name or c.person_id
        cases = ctx.by_hyp.get(h.hypothesis_id, [])
        words = scheme_words(h.scheme)
        subject = _subject_text(h, cases)
        if kind == "knowledge":
            return (f"Entry {cand.entry_id} of {subject} may show whether {who} was told of the discrepancy and kept "
                    f"it, or whether it repeats: the documents already held point to {who} over {words}, and this is "
                    f"the one point not yet shown.")
        if person.startswith("companion:"):
            held = person.removeprefix("companion:")
            return (f"Entry {cand.entry_id} cites the document of entry {held} of {subject} from another part of the "
                    f"books; the {kind.replace('_', ' ')} that {held}'s own paperwork lacked should come with it, "
                    f"which the case against {who} over {words} still needs.")
        if person.startswith("accomplice:"):
            other = person.removeprefix("accomplice:")
            return (f"Entry {cand.entry_id} of {subject} should return the {kind.replace('_', ' ')} that would settle "
                    f"whether {other} acted with {who} over {words}; their part is not examined yet.")
        if person.startswith("party:"):
            return (f"Entry {cand.entry_id} of {subject} should return the {kind.replace('_', ' ')} of "
                    f"{person.removeprefix('party:')}, which the case against {who} over {words} still needs.")
        named = next((x.person_name for x in cases if x.person_id == person and x.person_name), "") or person
        return (f"Entry {cand.entry_id}, a pay or claim entry of {named}, should return their "
                f"{kind.replace('_', ' ')}, which the case against {who} over {words} still needs.")
    h = cand.hyps[0] if cand.hyps else None
    words = scheme_words(h.scheme) if h else scheme_words(cand.finder)
    if cand.tier == "T5":
        what = f"the file of {subject}" if cand.target_text and h and _subject_text(h, []) else "a ledger pattern"
        return (f"Entry {cand.entry_id} opens {what}, suspected of {words}; its signal is not among the strongest of "
                f"its kind, and it is asked because every stronger one has been and budget for the rest remains.")
    also = len(cand.hyps) - 1
    shared = (f", and the same entry also covers {also} other suspicion{'s' if also > 1 else ''} about it"
              if also > 0 else "")
    if not cand.target_text or not h or not _subject_text(h, []):
        return (f"Entry {cand.entry_id} is the first look at a ledger pattern of {words} that names no counterparty; "
                f"its signal is among the strongest of its kind and no document about it is held yet{shared}.")
    return (f"Entry {cand.entry_id} opens the file of {subject}, suspected of {words}, one of the strongest signals "
            f"of its kind; no document about it is held yet{shared}.")


def breaker_key(tier: str, finder: str = "") -> str:
    """The circuit-breaker unit of a request: a T2 request's finder, a T1 request's finder pair ("T1:a+b"; task 51:
    one noisy pair must not pause every intersection), otherwise its tier ('' for a tier the breaker does not pause,
    see BREAKER_TIERS)."""
    if tier not in BREAKER_TIERS:
        return ""
    if tier == "T1":
        return f"T1:{finder}" if finder else "T1"
    return finder if finder else tier


def choice_breaker_key(choice: "Choice | dict") -> str:
    tier = choice.tier if isinstance(choice, Choice) else str(choice.get("tier") or "")
    j = choice.justification if isinstance(choice, Choice) else (choice.get("justification") or {})
    if j.get("breaker"):
        return str(j["breaker"])
    signals = j.get("signals") or []
    if tier == "T1":
        return breaker_key(tier, pair_key(str(x.get("finder") or "") for x in signals if x.get("finder")))
    return breaker_key(tier, str(signals[0].get("finder") or "") if signals else "")


def _solved_only(cand: _Cand, ctx: _Ctx) -> str:
    """Why the request is justified only by a solved (subject, person), or ''."""
    if not ctx.solved or cand.tier in ("T4", "T_COVER"):
        return ""
    if cand.tier == "T3":
        c, kind, subject, gap = cand.finishing
        key = subject_key(cand.hyps[0], ctx.lead_map)
        if gap.startswith("accomplice|"):  # the second person of a pair is examined, whoever asks
            examined = gap.removeprefix("accomplice|")
            if (key, examined) in ctx.solved:
                return f"{examined} already has a ready case on {key}; this gap only examines them again"
            return ""
        # task 51 (review carbon 5): a gap stays while any case asking it is of a person not ready on its subject (an
        # open case of a second person may need the ready person's file to rule out a household link)
        askers = cand.askers or {(key, c.person_id)}
        if all(a in ctx.solved for a in askers):
            names = ", ".join(sorted({p for _, p in askers}))
            return f"{names} already {'has' if len(askers) == 1 else 'have'} a ready case on {key}; this gap only " \
                   f"examines them again"
        return ""
    if not cand.hyps:
        return ""
    names = []
    for h in cand.hyps:
        key = subject_key(h, ctx.lead_map)
        persons = {c.person_id for c in ctx.by_hyp.get(h.hypothesis_id, []) if c.status not in CLOSED} \
            or set(h.candidate_person_ids)
        if not persons or any((key, p) not in ctx.solved for p in persons):
            return ""
        names += sorted(persons)
    return f"only {', '.join(sorted(set(names)))} would be examined, already ready on this subject"


def _tiered(leads, cases, held, held_kinds, person_entries, parked, signals) -> tuple[_Ctx, list[_Cand]]:
    ctx = _Ctx(leads, cases, held, held_kinds, person_entries, parked, signals)
    out, seen = [], set()
    builders = {"T1": _t1, "T2": _t2, "T3": _t3, "T4": _t4, "T5": _t5, "T_COVER": _tcover}
    for tier in ORDER:
        build = builders[tier]
        for cand in sorted(build(ctx), key=lambda c: c.rank):
            if cand.entry_id in seen:
                continue
            key = breaker_key(cand.tier, cand.finder)
            if key and key in ctx.signals.paused:
                ctx.dropped.append({"entry_id": cand.entry_id, "tier": cand.tier, "rule": "paused", "key": key,
                                    "why": ctx.signals.paused[key]})
                continue
            solved = _solved_only(cand, ctx)
            if solved:
                ctx.dropped.append({"entry_id": cand.entry_id, "tier": cand.tier, "rule": "solved", "why": solved})
                continue
            done = _finish(cand, ctx)
            if done is not None:
                seen.add(cand.entry_id)
                out.append(done)
    return ctx, out


def _choice(cand: _Cand, ctx: _Ctx) -> Choice:
    hyp_ids = [h.hypothesis_id for h in cand.hyps] or [f"sweep:{cand.target}" if cand.tier == "T4"
                                                       else f"entry:{cand.entry_id}"]
    justification = {
        "tier": cand.tier, "tier_name": TIER_NAMES[cand.tier], "target": cand.target_text or cand.target,
        "target_key": cand.target, "signals": cand.signals, "expected_document_kinds": list(cand.expected),
        "settles": cand.settles,
    }
    if cand.note:
        justification["note"] = cand.note
    if breaker_key(cand.tier, cand.finder):
        justification["breaker"] = breaker_key(cand.tier, cand.finder)
    return Choice(entry_id=cand.entry_id, hypothesis_id=hyp_ids[0], lead_ids=list(dict.fromkeys(cand.lead_ids)),
                  score=round(cand.score, 4), reason=cand.reason, expected_document_kinds=list(cand.expected),
                  hypothesis_ids=list(dict.fromkeys(hyp_ids)), finishing=cand.finishing is not None,
                  gap_key=cand.gap_key, tier=cand.tier, justification=justification)


def _select(cands: list[_Cand], ctx: _Ctx, n: int, batch: int) -> list[_Cand]:
    """Up to n candidates in tier order: one per hypothesis, at most per_finder(batch) T2 per finder and T1 per finder
    pair (and `pair_cap` T1 per pair over the run), T4/T_COVER/T5 within their budgets."""
    out: list[_Cand] = []
    hyps: set[str] = set()
    targets: set[str] = set()
    finders: dict[str, int] = {}
    pairs: dict[str, int] = {}
    sweep = cover = rest = 0
    cap, used = ctx.signals.pair_cap, ctx.signals.pair_used
    for cand in cands:
        if len(out) >= n:
            break
        ids = {h.hypothesis_id for h in cand.hyps}
        if ids & hyps:
            continue
        if cand.tier in TARGET_TIERS and cand.target in targets:
            continue  # one entry per target in a batch, whichever tier (review carbon 4); the next batch decides
        if cand.tier == "T5":
            if rest >= ctx.signals.rest_budget:
                continue
            rest += 1
        if cand.tier == "T2" and finders.get(cand.finder, 0) >= per_finder(batch):
            continue
        if cand.tier == "T1":
            mine = pairs.get(cand.finder, 0)
            if mine >= per_finder(batch) or (cap and used.get(cand.finder, 0) + mine >= cap):
                continue
            pairs[cand.finder] = mine + 1
        if cand.tier == "T4":
            if sweep >= ctx.signals.sweep_budget:
                continue
            sweep += 1
        if cand.tier == "T_COVER":
            if cover >= ctx.signals.cover_budget:
                continue
            cover += 1
        if cand.tier == "T2":
            finders[cand.finder] = finders.get(cand.finder, 0) + 1
        if cand.tier in TARGET_TIERS:
            targets.add(cand.target)
        hyps |= ids
        out.append(cand)
    return out


def family_of(cand: "_Cand") -> str:
    """The scheme family a candidate tests (`FAMILY`; T3 by its scheme, T4 payees, T_COVER its stratum)."""
    if cand.tier == "T_COVER" and cand.stratum:
        return f"cover:{cand.stratum['key']}"
    if cand.tier == "T4":
        return "payees"
    if cand.tier == "T3" and cand.hyps:
        h = cand.hyps[0]
        return FAMILY.get(h.leads[0].pattern, h.scheme) if h.leads else h.scheme
    finders = [s.get("finder") for s in cand.signals if s.get("finder")]
    strongest = max(cand.signals, key=lambda s: (float(s.get("strength") or 0), str(s.get("finder"))),
                    default={}).get("finder") if finders else cand.finder
    return FAMILY.get(str(strongest or cand.finder), str(strongest or cand.finder or cand.tier))


def _select_probe(cands: list[_Cand], ctx: _Ctx, n: int) -> list[_Cand]:
    """The probe batch: the best candidate of each scheme family (tier order), at most min(n, PROBE_MAX); within a
    family the first whose ledger source returns kinds not learned yet and not already in the probe. Budgets (T4,
    T_COVER) and one-per-hypothesis hold as in `_select`."""
    limit = min(n, PROBE_MAX)
    families: dict[str, list[_Cand]] = {}
    for cand in cands:
        families.setdefault(family_of(cand), []).append(cand)
    out: list[_Cand] = []
    hyps: set[str] = set()
    sources: set[str] = set()
    learned = set(ctx.signals.learned_families)
    spent = {"T4": 0, "T_COVER": 0, "T5": 0}
    budgets = {"T4": ctx.signals.sweep_budget, "T_COVER": ctx.signals.cover_budget, "T5": ctx.signals.rest_budget}
    targets: set[str] = set()
    for family, members in families.items():
        if len(out) >= limit:
            break
        allowed = [c for c in members if not ({h.hypothesis_id for h in c.hyps} & hyps)
                   and (c.tier not in budgets or spent[c.tier] < budgets[c.tier])
                   and not (c.tier in TARGET_TIERS and c.target in targets)]
        if not allowed:
            continue

        def unseen(c: _Cand) -> bool:
            src = ctx.signals.entry_family.get(c.entry_id, "")
            return bool(src) and src not in learned and src not in sources

        pick = next((c for c in allowed if unseen(c)), allowed[0])
        if pick.tier in spent:
            spent[pick.tier] += 1
        hyps |= {h.hypothesis_id for h in pick.hyps}
        if pick.tier in TARGET_TIERS:
            targets.add(pick.target)
        sources.add(ctx.signals.entry_family.get(pick.entry_id, ""))
        pick.note = (pick.note + "; " if pick.note else "") + f"probe: first look at the family {family}"
        out.append(pick)
    return out


# ---------------------------------------------------------------- baselines


def _static(leads: list[Lead], held: HeldLike) -> list[Choice]:
    out, seen = [], set()
    for lead in sorted(leads, key=lambda x: (-x.strength, x.lead_id)):
        entry = lead.request_entry_id or (lead.entry_ids[0] if lead.entry_ids else None)
        if entry is None or entry in seen or held.held(entry):
            continue
        seen.add(entry)
        out.append(_baseline_choice(lead, entry, lead.strength, "in order of the ledger signal's strength"))
    return out


def _random(leads: list[Lead], held: HeldLike, seed: int) -> list[Choice]:
    by_entry: dict[str, Lead] = {}
    for lead in sorted(leads, key=lambda x: x.lead_id):
        entry = lead.request_entry_id or (lead.entry_ids[0] if lead.entry_ids else None)
        if entry:
            by_entry.setdefault(entry, lead)
    pool = sorted(by_entry)
    random.Random(seed).shuffle(pool)  # one fixed order per seed, so later steps continue it
    return [_baseline_choice(by_entry[e], e, 0.0, "drawn at random for comparison") for e in pool if not held.held(e)]


def _baseline_choice(lead: Lead, entry: str, score: float, how: str) -> Choice:
    h = group_leads([lead])[0]
    subject = _subject_text(h, []) or "a pattern that names no counterparty"
    return Choice(entry_id=entry, hypothesis_id=h.hypothesis_id, lead_ids=[lead.lead_id], score=round(score, 4),
                  reason=f"Entry {entry} of {subject}, suspected of {scheme_words(h.scheme)}, {how}.",
                  expected_document_kinds=list(lead.proving_document_kinds), hypothesis_ids=[h.hypothesis_id],
                  justification={"tier": "", "target": subject, "signals": [{"finder": lead.pattern,
                                                                              "lead_id": lead.lead_id}],
                                 "expected_document_kinds": list(lead.proving_document_kinds),
                                 "settles": [], "note": f"comparison strategy: {how}"})


# ---------------------------------------------------------------- public API


def choices(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, strategy: Strategy = "utility",
            seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
            parked: dict[str, int] | None = None, signals: Signals | None = None) -> list[Choice]:
    """Every requestable entry with a reason, best first (tier order; no batch limits). `person_entries(pid)` lists a
    person's own pay/claim entries (for document requests); `parked` counts requests per gap key."""
    if strategy == "utility":
        ctx, cands = _tiered(leads, cases, gateway, held_kinds, person_entries, parked, signals)
        return [_choice(c, ctx) for c in cands if _budgeted(c, ctx)]
    if strategy == "static":
        return _static(leads, gateway)
    if strategy == "random":
        return _random(leads, gateway, seed)
    raise ValueError(f"unknown strategy {strategy!r}")


def _budgeted(cand: _Cand, ctx: _Ctx) -> bool:
    if cand.tier == "T4":
        return ctx.signals.sweep_budget > 0
    if cand.tier == "T_COVER":
        return ctx.signals.cover_budget > 0
    if cand.tier == "T5":
        return ctx.signals.rest_budget > 0
    return True


def batch(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, n: int, *, strategy: Strategy = "utility",
          seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
          parked: dict[str, int] | None = None, signals: Signals | None = None, probe: bool = False) -> list[Choice]:
    """Up to n entries to request together, each for a different hypothesis (utility: tier order, at most
    per_finder(n) T2 requests per finder, T4 within `signals.sweep_budget`, T_COVER within `signals.cover_budget`).
    `probe`: one entry per scheme family instead (`_select_probe`)."""
    if strategy == "utility":
        ctx, cands = _tiered(leads, cases, gateway, held_kinds, person_entries, parked, signals)
        chosen = _select_probe(cands, ctx, n) if probe else _select(cands, ctx, n, n)
        return [_choice(c, ctx) for c in chosen]
    out: list[Choice] = []
    for choice in choices(leads, cases, gateway, strategy=strategy, seed=seed):
        if len(out) >= n:
            break
        if set(choice.hypothesis_ids or [choice.hypothesis_id]) & {h for c in out for h in c.hypothesis_ids}:
            continue
        out.append(choice)
    return out


def next_request(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, strategy: Strategy = "utility",
                 seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
                 parked: dict[str, int] | None = None, signals: Signals | None = None) -> Choice | None:
    """The one entry to request next, or None when nothing has a reason. Never a held entry."""
    found = batch(leads, cases, gateway, 1, strategy=strategy, seed=seed, held_kinds=held_kinds,
                  person_entries=person_entries, parked=parked, signals=signals)
    return found[0] if found else None


class _Simulated:
    def __init__(self, gateway: HeldLike):
        self.gateway, self.extra = gateway, set()

    def held(self, entry_id: str) -> bool:
        return entry_id in self.extra or self.gateway.held(entry_id)


def plan(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, n: int, *, strategy: Strategy = "utility",
         seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
         parked: dict[str, int] | None = None, signals: Signals | None = None, batch_size: int = 1,
         probe: bool = False) -> list[Choice]:
    """The next `n` choices in batches of `batch_size` if no document changed any case (a dry run: nothing is
    requested). Gap requests count towards parking and sweep/cover picks towards their budgets as the loop counts
    them. `probe`: the first batch is the probe batch (one entry per scheme family)."""
    sim = _Simulated(gateway)
    parked = dict(parked or {})
    signals = signals or Signals()
    budget, cover, rest = signals.sweep_budget, signals.cover_budget, signals.rest_budget
    pair_used = dict(signals.pair_used)
    out: list[Choice] = []
    first = True
    while len(out) < n:
        step_signals = Signals(**{**signals.__dict__, "sweep_budget": budget, "cover_budget": cover,
                                  "rest_budget": rest, "pair_used": dict(pair_used)})
        found = batch(leads, cases, sim, min(batch_size, n - len(out)), strategy=strategy, seed=seed,
                      held_kinds=held_kinds, person_entries=person_entries, parked=parked, signals=step_signals,
                      probe=probe and first and strategy == "utility")
        first = False
        if not found:
            break
        for choice in found:
            out.append(choice)
            sim.extra.add(choice.entry_id)
            if choice.gap_key:
                parked[choice.gap_key] = parked.get(choice.gap_key, 0) + 1
            if choice.tier == "T4":
                budget -= 1
            if choice.tier == "T_COVER":
                cover -= 1
            if choice.tier == "T5":
                rest -= 1
            if choice.tier == "T1":
                pair = choice_pair(choice)
                pair_used[pair] = pair_used.get(pair, 0) + 1
    return out


def choice_pair(choice: "Choice | dict") -> str:
    """The finder pair of a T1 request (the key `Signals.pair_used` counts)."""
    return choice_breaker_key(choice).removeprefix("T1:")


def skipped(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *,
            held_kinds: dict[str, set[str]] | None = None, signals: Signals | None = None,
            planned: list[Choice] | None = None) -> list[dict]:
    """Free ledger leads that are not bought, with the reason: a weak single signal below its finder's threshold and
    with no second finder on any of its entries, a held or decided subject, or (sweep) no budget."""
    ctx = _Ctx(leads, cases, gateway, held_kinds, None, None, signals)
    served = {h for c in planned or [] for h in c.hypothesis_ids}
    rest_rank = {lead_id: i + 1 for i, lead_id in enumerate(_rest_order(ctx))}
    out = []
    for lead in sorted(leads, key=lambda x: (x.pattern, -x.strength, x.lead_id)):
        if not ledger_finder(lead.pattern):
            continue
        h = ctx.hyp_of_lead.get(lead.lead_id)
        if h is None or h.hypothesis_id in served:
            continue
        threshold = ctx.thresholds.get(lead.pattern, STRONG_FLOOR)
        if ctx.closed(h):
            why = "decided: every case on it is cleared, ready or held"
        elif h.hypothesis_id in ctx.held_subjects:
            why = "its subject's file is held; only a case gap justifies another of its entries"
        elif lead.lead_id in ctx.strong:
            why = "strong, but not within the planned requests"
        else:
            why = (f"weak single signal: strength {lead.strength:.3f} below this finder's threshold {threshold:.3f} "
                   f"(top decile of its {sum(1 for x in leads if x.pattern == lead.pattern)} leads, floor "
                   f"{STRONG_FLOOR}), and no entry of it is flagged by a second finder; rest rank "
                   f"{rest_rank.get(lead.lead_id, 0)} (bought in that order with --rest-budget)")
        out.append({"lead_id": lead.lead_id, "finder": lead.pattern, "strength": lead.strength,
                    "entry_id": lead.request_entry_id, "target": subject_key(h, ctx.lead_map),
                    "hypothesis_id": h.hypothesis_id, "reason": why})
    tctx, _ = _tiered(leads, cases, gateway, held_kinds, None, None, signals)
    for d in tctx.dropped:
        out.append({"lead_id": d.get("lead_id", ""), "finder": f"{d['tier']} {d['rule']}", "strength": 0.0,
                    "entry_id": d["entry_id"], "target": d.get("key", ""), "hypothesis_id": "", "reason": d["why"]})
    if ctx.signals.sweep_budget <= 0:
        for row in ctx.signals.sweep:
            if row.get("lookalike") is None:
                out.append({"lead_id": "", "finder": "payee sweep", "strength": 0.0,
                            "entry_id": row.get("first_entry_id"), "target": row.get("name"), "hypothesis_id": "",
                            "reason": "unexplained unregistered payee: bought only with --sweep-budget"})
    return out


def breaker_state(events: list[dict], units: int = BREAKER_UNITS, *,
                  credited: set[str] | None = None) -> dict[str, str]:
    """Breaker key -> why it is paused, from the unit outcomes in order: `{"key", "productive", "entry_id"}` per
    requested unit, `{"unpause": key}` when a human resumes it. A key is paused after `units` consecutive dry units (no
    established contradiction, no new own-act fact and no follow-up request on any case); a productive unit or an
    unpause resets its count. Task 51: a unit whose documents are not read yet (`productive` None) is not counted, and
    a unit in `credited` (its documents are cited by a case now) counts as productive."""
    streak: dict[str, int] = {}
    for ev in events:
        if ev.get("unpause"):
            streak[str(ev["unpause"])] = 0
            continue
        key = str(ev.get("key") or "")
        if not key:
            continue
        good = ev.get("productive") or (credited is not None and ev.get("entry_id") in credited)
        if "productive" in ev and ev["productive"] is None and not good:
            continue  # pending: its documents are not on disk or not read
        streak[key] = 0 if good else streak.get(key, 0) + 1
    if units <= 0:
        return {}
    return {k: f"paused: {k} after {n} dry units (resume with --unpause {k})"
            for k, n in sorted(streak.items()) if n >= units}


def unit_productive(entry_docs: set[str], before: list[CaseFile], after: list[CaseFile], facts: dict, *,
                    entry_id: str = "", followups: set[str] | None = None) -> bool:
    """Whether one requested unit produced an established contradiction, a new own-act fact or a follow-up request on
    any case: a component citation that is new after the batch, of a fact read from this entry's documents, that is a
    contradiction, or a fact that names the case's own person (resolved); (task 51: the first hop of a two-step L1/L2
    link establishes nothing yet) a new role citing such a fact of the case's own person; a new document request
    raised by this entry's documents (the request names one of them, or the case holds one); or the entry in
    `followups` (the loop: a T3 link check it opened)."""
    from auditclue.roles import resolved

    if entry_id and followups and entry_id in followups:
        return True

    def role_cites(cases):
        return {(c.person_id, c.hypothesis_id, r.role, fid) for c in cases for r in c.roles for fid in r.fact_ids}

    for person, _, _, fid in sorted(role_cites(after) - role_cites(before)):
        fact = facts.get(fid)
        if fact is not None and fact.document_id in entry_docs and resolved(fact) and fact.person_id == person:
            return True

    def asks(c):
        return {(str(r.get("kind")), str(r.get("subject_person") or r.get("subject_party") or ""))
                for r in getattr(c, "document_requests", None) or []}

    old = {(c.person_id, c.hypothesis_id): asks(c) for c in before}
    for c in after:
        new = asks(c) - old.get((c.person_id, c.hypothesis_id), set())
        if not new:
            continue
        if set(c.received) & entry_docs or any(
                str(r.get("document_id") or "") in entry_docs for r in c.document_requests
                if (str(r.get("kind")), str(r.get("subject_person") or r.get("subject_party") or "")) in new):
            return True

    def cites(cases):
        out = set()
        for c in cases:
            for comp in c.components:
                out |= {(c.person_id, c.hypothesis_id, comp.name, "fact", fid) for fid in comp.fact_ids}
                out |= {(c.person_id, c.hypothesis_id, comp.name, "doc", d) for d in comp.document_ids}
        return out

    for person, _, name, what, ref in sorted(cites(after) - cites(before)):
        if what == "doc":
            if name == "contradiction" and ref in entry_docs:
                return True
            continue
        fact = facts.get(ref)
        if fact is None or fact.document_id not in entry_docs:
            continue
        if name == "contradiction" or (resolved(fact) and fact.person_id == person):
            return True
    return False


def budget(planned: list[Choice], *, cover: bool = False) -> list[dict]:
    """Per tier: the number of targets and the units they would cost (one unit per entry); T_COVER is listed when
    `cover` or any planned pick is of it."""
    rows = []
    tiers = TIERS + (("T_COVER",) if cover or any(c.tier == "T_COVER" for c in planned) else ()) \
        + (("T5",) if any(c.tier == "T5" for c in planned) else ())
    for tier in tiers:
        picks = [c for c in planned if c.tier == tier]
        rows.append({"tier": tier, "name": TIER_NAMES[tier], "targets": len({c.justification.get("target_key")
                                                                             or c.entry_id for c in picks}),
                     "units": len(picks)})
    return rows


def ranking(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, top: int | None = None,
            held_kinds: dict[str, set[str]] | None = None, person_entries=None,
            parked: dict[str, int] | None = None, signals: Signals | None = None) -> list[dict]:
    """Hypotheses by their best requestable entry now: tier first, then value (0 when nothing is worth asking)."""
    ctx, cands = _tiered(leads, cases, gateway, held_kinds, person_entries, parked, signals)
    return _ranking_rows(ctx, cands, top)


def _ranking_rows(ctx: _Ctx, cands: list[_Cand], top: int | None) -> list[dict]:
    best: dict[str, tuple[int, float, str, str]] = {}
    for cand in cands:
        for h in cand.hyps:
            current = best.get(h.hypothesis_id)
            rank = (ORDER.index(cand.tier), -cand.score)
            if current is None or rank < (current[0], -current[1]):
                best[h.hypothesis_id] = (ORDER.index(cand.tier), cand.score, cand.entry_id, cand.tier)
    rows = []
    for h in ctx.hyps:
        _, score, entry, tier = best.get(h.hypothesis_id, (len(ORDER), 0.0, "", ""))
        rows.append((h, {"hypothesis_id": h.hypothesis_id, "score": round(score, 4), "base": ctx.base[h.hypothesis_id],
                         "entry_id": entry, "tier": tier}))
    rows.sort(key=lambda hr: (ORDER.index(hr[1]["tier"]) if hr[1]["tier"] else len(ORDER), -hr[1]["score"],
                              -hr[1]["base"], hr[1]["hypothesis_id"]))
    out = []
    for h, row in rows[:top] if top else rows:  # the subject and statuses only for the rows returned
        statuses = sorted({c.status for c in ctx.by_hyp.get(h.hypothesis_id, [])})
        row.update({"subject": subject_key(h, ctx.lead_map), "subject_kind": h.subject_kind, "scheme": h.scheme,
                    "statuses": statuses})
        out.append(row)
    return out


def batch_ranked(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, n: int, *, top: int | None = None,
                 strategy: Strategy = "utility", seed: int = 0, held_kinds: dict[str, set[str]] | None = None,
                 person_entries=None, parked: dict[str, int] | None = None, signals: Signals | None = None,
                 probe: bool = False) -> tuple[list[Choice], list[dict]]:
    """`batch` and `ranking` (top `top`) of the same state from one pass over the tiers."""
    ctx, cands = _tiered(leads, cases, gateway, held_kinds, person_entries, parked, signals)
    rows = _ranking_rows(ctx, cands, top)
    if strategy != "utility":
        return batch(leads, cases, gateway, n, strategy=strategy, seed=seed, held_kinds=held_kinds,
                     person_entries=person_entries, parked=parked, signals=signals), rows
    chosen = _select_probe(cands, ctx, n) if probe else _select(cands, ctx, n, n)
    return [_choice(c, ctx) for c in chosen], rows


def why_stopped(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *,
                held_kinds: dict[str, set[str]] | None = None, person_entries=None,
                parked: dict[str, int] | None = None, signals: Signals | None = None) -> str:
    """Why `next_request` returns None (or, if it does not, that it has not stopped)."""
    ctx, cands = _tiered(leads, cases, gateway, held_kinds, person_entries, parked, signals)
    if any(_budgeted(c, ctx) for c in cands):
        return "not stopped: an entry still has a reason to be requested"
    closed = sum(1 for h in ctx.hyps if ctx.closed(h))
    sweep = sum(1 for c in cands if c.tier == "T4")
    cover = sum(1 for c in cands if c.tier == "T_COVER")
    paused = sorted(ctx.signals.paused.items())
    return (f"stopped: no entry has a reason to be requested - no unrequested entry is flagged by two independent "
            f"finders, no fresh signal is in the top decile of its finder above the floor {STRONG_FLOOR}, and no case "
            f"has an open gap one document would settle (gaps asked twice are parked for an auditor); {closed} of "
            f"{len(ctx.hyps)} suspicions are decided (cleared, ready or held)"
            + (f"; {sweep} unexplained payee(s) wait for a payee sweep budget" if sweep else "")
            + (f"; {cover} coverage pick(s) wait for a cover budget" if cover else "")
            + ("; paused: " + "; ".join(f"{k} ({v})" for k, v in paused) if paused else ""))
