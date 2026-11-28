"""Which ONE ledger entry to request next, and why.

The unit of choice is a hypothesis (one subject, one scheme; see `auditclue.cases`) and its case files.
Every metered request should change the status of some case:

- a hypothesis about which no document is held yet is worth `strength of its best lead x share of its
  cases still undecided`; an entry shared by several such hypotheses counts for each;
- one entry per subject (a supplier, an employee, a customer) first: once any entry of a subject is held,
  its file (master data, registry, contract, bank history, personnel file) is held too, so a second entry
  is requested only when a case file's gap names something only another entry can supply;
- a `strong_candidate` with such a gap comes before any fresh hypothesis: finishing a case beats
  starting one;
- hypotheses whose every case is `cleared`, `ready` or `held` (waiting for an auditor) score zero;
- a held entry is never returned.

`held_kinds` maps a subject key (`subject_key`: a counterparty ID, or `person:<id>` for a scheme about one
employee) to the document kinds already held about it; a subject with any is treated as held, and the kinds
learned for subjects of the same kind and scheme become a choice's `expected_document_kinds`.

The stop rule: nothing fresh scores above a floor derived from the current score distribution (half the
median of the undecided hypotheses' scores, at least `FLOOR_MIN`), and no strong candidate has a
requestable gap. `static` (lead strength order, ignoring cases) and `random` (seeded) exist only to
compare strategies.
"""

import random
import re
import statistics
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from auditclue.cases import CaseFile, Hypothesis, group_leads
from auditclue.models import Lead

Strategy = Literal["utility", "static", "random"]
FLOOR_MIN = 0.05
FLOOR_SHARE_OF_MEDIAN = 0.5
GAP_PRIORITY = 10.0  # added to a gap entry so it outranks every fresh hypothesis
GAP_LIMIT = 2  # requests per case gap without a status change; then the gap is parked for an auditor
CLOSED = {"cleared", "ready", "held"}
ENTRY_TOKEN = re.compile(r"[A-Za-z]{1,6}-[0-9][A-Za-z0-9-]*[0-9]")
SCHEME_WORDS = {
    "duplicate_payments": "duplicate payments",
    "fast_payment": "unusually fast payment",
    "split_purchases": "purchases split under an approval limit",
    "expense_claims": "expense claims above their receipts",
    "payroll_outliers": "unusual payroll payments",
    "ghost_payroll": "pay to employees who should not be paid",
    "phantom_supplier": "goods accepted without a stores record",
    "claim_above_receipt": "expense claims above their receipts",
    "payee_account_held_by_other": "payments into an account held by someone else",
    "payee_account_vs_master": "payments to an account that differs from the master record",
    "leaver_paid_or_reactivated": "pay to a leaver",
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
    subjects = {getattr(lead_map[r.lead_id], "subject", None) for r in h.leads if lead_map and r.lead_id in lead_map}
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


# ---------------------------------------------------------------- gaps


def _gaps(c: CaseFile, h: Hypothesis, order: list[str], held: HeldLike, held_kinds: dict[str, set[str]] | None,
          person_entries, parked: dict[str, int]) -> list[tuple[list[str], str, str, str]]:
    """(entries not held, kind wanted, subject person, gap key) for each open gap of this case, read only from
    structured data: the case's `document_requests` (a kind wanted for a person: their own pay or claim entry
    returns it), and a strong candidate's knowledge gap (the entries it names, then the hypothesis' others).
    A kind already held for that person is no gap; a gap asked GAP_LIMIT times is parked."""
    out = []
    for req in getattr(c, "document_requests", None) or []:
        kind, subject = str(req.get("kind") or ""), str(req.get("subject_person") or "")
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


# ---------------------------------------------------------------- utility


class _Candidate:
    def __init__(self, entry_id: str):
        self.entry_id = entry_id
        self.score = 0.0
        self.hyps: list[Hypothesis] = []
        self.lead_ids: list[str] = []
        self.finishing: tuple[CaseFile, str] | None = None


def _expected_kinds(h: Hypothesis, leads: dict[str, Lead], held_kinds: dict[str, set[str]] | None,
                    hyps: list[Hypothesis]) -> list[str]:
    kinds: list[str] = []
    for ref in sorted(h.leads, key=lambda r: (-r.strength, r.lead_id)):
        if ref.lead_id in leads:
            kinds += leads[ref.lead_id].proving_document_kinds
    if held_kinds:  # what entries about subjects of the same kind returned before
        same = {subject_key(x) for x in hyps if x.subject_kind == h.subject_kind and x.scheme == h.scheme}
        for key in sorted(same):
            kinds += sorted(held_kinds.get(key, ()))
    return list(dict.fromkeys(kinds))


def _subject_held(hyps: list[Hypothesis], held: HeldLike, held_kinds: dict[str, set[str]] | None,
                  lead_map: dict[str, Lead] | None = None) -> set[str]:
    """Hypothesis ids whose subject's file is held: an entry of the same subject is held, or the main document
    kind this hypothesis' leads expect (the first proving kind, e.g. the claim form) is already held about the
    subject (any kind if they expect none)."""
    by_key: dict[str, list[Hypothesis]] = {}
    for h in hyps:
        by_key.setdefault(subject_key(h, lead_map), []).append(h)
    out = set()
    for key, members in by_key.items():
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
    positive = [v for v in base.values() if v > 0]
    if not positive:
        return FLOOR_MIN
    return round(max(FLOOR_MIN, FLOOR_SHARE_OF_MEDIAN * statistics.median(positive)), 6)


def _candidates(leads: list[Lead], cases: list[CaseFile], held: HeldLike,
                held_kinds: dict[str, set[str]] | None, person_entries=None, parked: dict[str, int] | None = None):
    hyps, by_hyp = _hypotheses(leads, cases)
    lead_map = _lead_map(leads)
    base = _base_scores(hyps, by_hyp)
    cut = floor(base)
    held_subjects = _subject_held(hyps, held, held_kinds, lead_map)
    parked = parked or {}
    cands: dict[str, _Candidate] = {}
    for h in hyps:
        score = base[h.hypothesis_id]
        order = _ordered_entries(h, lead_map)
        for c in sorted(by_hyp.get(h.hypothesis_id, []), key=lambda c: c.status != "strong_candidate"):
            if c.status in CLOSED:
                continue
            for entries, kind, subject, key in _gaps(c, h, order, held, held_kinds, person_entries, parked):
                weight = GAP_PRIORITY + _strength(h)
                cand = cands.setdefault(entries[0], _Candidate(entries[0]))
                if cand.finishing is None:
                    cand.finishing = (c, kind, subject, key)
                cand.score += weight
                cand.hyps.append(h)
                cand.lead_ids += [r.lead_id for r in h.leads if entries[0] in r.entry_ids] or h.lead_ids[:1]
        if score <= 0 or h.hypothesis_id in held_subjects:
            continue  # decided, or the subject's file is held: only a gap justifies another of its entries
        entry = next((e for e in order if not held.held(e)), None)
        if entry is None:
            continue
        cand = cands.setdefault(entry, _Candidate(entry))
        cand.score += score
        cand.hyps.append(h)
        cand.lead_ids += [r.lead_id for r in h.leads if entry in r.entry_ids] or h.lead_ids[:1]
    # an entry chosen for one hypothesis also serves every other undecided, fresh hypothesis containing it
    for entry, cand in cands.items():
        for h in hyps:
            if h in cand.hyps or base[h.hypothesis_id] <= 0 or h.hypothesis_id in held_subjects:
                continue
            if entry in h.entry_ids:
                cand.score += base[h.hypothesis_id]
                cand.hyps.append(h)
                cand.lead_ids += [r.lead_id for r in h.leads if entry in r.entry_ids]
    return hyps, by_hyp, lead_map, base, cut, cands


def _reason(cand: _Candidate, by_hyp: dict[str, list[CaseFile]]) -> str:
    h = cand.hyps[0]
    cases = by_hyp.get(h.hypothesis_id, [])
    subject = _subject_text(h, cases)
    words = scheme_words(h.scheme)
    if cand.finishing is not None:
        c, kind, person, _ = cand.finishing
        who = c.person_name or c.person_id
        if kind == "knowledge":
            return (f"Entry {cand.entry_id} of {subject} may show whether {who} was told of the discrepancy and kept it, "
                    f"or whether it repeats: the documents already held point to {who} over {words}, and this is the "
                    f"one point not yet shown.")
        named = next((x.person_name for x in cases if x.person_id == person and x.person_name), "") or person
        return (f"Entry {cand.entry_id}, a pay or claim entry of {named}, should return their "
                f"{kind.replace('_', ' ')}, which the case against {who} over {words} still needs.")
    also = len({x.hypothesis_id for x in cand.hyps}) - 1
    shared = (f", and the same entry also covers {also} other suspicion{'s' if also > 1 else ''} about it"
              if also else "")
    if not subject:
        return (f"Entry {cand.entry_id} is the first look at a ledger pattern of {words} that names no counterparty; "
                f"no document about it is held yet{shared}.")
    return (f"Entry {cand.entry_id} opens the file of {subject}, suspected of {words}, about which no document "
            f"is held yet{shared}.")


def _choice(cand: _Candidate, by_hyp, lead_map, hyps, held_kinds) -> Choice:
    h = cand.hyps[0]
    return Choice(entry_id=cand.entry_id, hypothesis_id=h.hypothesis_id,
                  lead_ids=list(dict.fromkeys(cand.lead_ids)), score=round(cand.score, 4),
                  reason=_reason(cand, by_hyp), expected_document_kinds=_expected_kinds(h, lead_map, held_kinds, hyps),
                  hypothesis_ids=list(dict.fromkeys(x.hypothesis_id for x in cand.hyps)),
                  finishing=cand.finishing is not None, gap_key=cand.finishing[3] if cand.finishing else "")


def _utility(leads, cases, held, held_kinds, person_entries=None, parked=None) -> list[Choice]:
    hyps, by_hyp, lead_map, base, cut, cands = _candidates(leads, cases, held, held_kinds, person_entries, parked)
    ranked = sorted(cands.values(), key=lambda c: (-c.score, c.entry_id))
    return [_choice(c, by_hyp, lead_map, hyps, held_kinds) for c in ranked
            if c.finishing is not None or c.score > cut]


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
                  expected_document_kinds=list(lead.proving_document_kinds), hypothesis_ids=[h.hypothesis_id])


# ---------------------------------------------------------------- public API


def choices(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, strategy: Strategy = "utility",
            seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
            parked: dict[str, int] | None = None) -> list[Choice]:
    """Every requestable entry, best first (the first is what `next_request` returns). `person_entries(pid)`
    lists a person's own pay/claim entries (for document requests); `parked` counts requests per gap key."""
    if strategy == "utility":
        return _utility(leads, cases, gateway, held_kinds, person_entries, parked)
    if strategy == "static":
        return _static(leads, gateway)
    if strategy == "random":
        return _random(leads, gateway, seed)
    raise ValueError(f"unknown strategy {strategy!r}")


def next_request(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, strategy: Strategy = "utility",
                 seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
                 parked: dict[str, int] | None = None) -> Choice | None:
    """The one entry to request next, or None when the stop rule holds. Never a held entry."""
    found = choices(leads, cases, gateway, strategy=strategy, seed=seed, held_kinds=held_kinds,
                    person_entries=person_entries, parked=parked)
    return found[0] if found else None


class _Simulated:
    def __init__(self, gateway: HeldLike):
        self.gateway, self.extra = gateway, set()

    def held(self, entry_id: str) -> bool:
        return entry_id in self.extra or self.gateway.held(entry_id)


def plan(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, n: int, *, strategy: Strategy = "utility",
         seed: int = 0, held_kinds: dict[str, set[str]] | None = None, person_entries=None,
         parked: dict[str, int] | None = None) -> list[Choice]:
    """The next `n` choices if no document changed any case (a dry run: nothing is requested). Gap requests
    count towards parking as the loop would count them."""
    sim = _Simulated(gateway)
    parked = dict(parked or {})
    out = []
    for _ in range(n):
        choice = next_request(leads, cases, sim, strategy=strategy, seed=seed, held_kinds=held_kinds,
                              person_entries=person_entries, parked=parked)
        if choice is None:
            break
        out.append(choice)
        sim.extra.add(choice.entry_id)
        if choice.gap_key:
            parked[choice.gap_key] = parked.get(choice.gap_key, 0) + 1
    return out


def ranking(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *, top: int | None = None,
            held_kinds: dict[str, set[str]] | None = None, person_entries=None,
            parked: dict[str, int] | None = None) -> list[dict]:
    """Hypotheses by the value of their best requestable entry now (0 when nothing more is worth asking)."""
    hyps, by_hyp, lead_map, base, cut, cands = _candidates(leads, cases, gateway, held_kinds, person_entries, parked)
    best: dict[str, tuple[float, str]] = {}
    for cand in cands.values():
        for h in cand.hyps:
            if cand.score > best.get(h.hypothesis_id, (0.0, ""))[0]:
                best[h.hypothesis_id] = (cand.score, cand.entry_id)
    rows = []
    for h in hyps:
        score, entry = best.get(h.hypothesis_id, (0.0, ""))
        statuses = sorted({c.status for c in by_hyp.get(h.hypothesis_id, [])})
        rows.append({"hypothesis_id": h.hypothesis_id, "score": round(score, 4), "base": base[h.hypothesis_id],
                     "entry_id": entry, "subject": subject_key(h, lead_map), "subject_kind": h.subject_kind,
                     "scheme": h.scheme, "statuses": statuses})
    rows.sort(key=lambda r: (-r["score"], -r["base"], r["hypothesis_id"]))
    return rows[:top] if top else rows


def why_stopped(leads: list[Lead], cases: list[CaseFile], gateway: HeldLike, *,
                held_kinds: dict[str, set[str]] | None = None, person_entries=None,
                parked: dict[str, int] | None = None) -> str:
    """Why `next_request` returns None (or, if it does not, that it has not stopped)."""
    hyps, by_hyp, lead_map, base, cut, cands = _candidates(leads, cases, gateway, held_kinds, person_entries, parked)
    if any(c.finishing is not None or c.score > cut for c in cands.values()):
        return "not stopped: an entry is still worth requesting"
    closed = sum(1 for h in hyps if base[h.hypothesis_id] == 0)
    best = max(cands.values(), key=lambda c: c.score, default=None)
    best_text = f"the best remaining entry {best.entry_id} is worth {best.score:.3f}" if best else \
        "no unrequested entry remains on any undecided suspicion"
    return (f"stopped: no fresh suspicion is above the floor {cut:.3f} (half the median of the undecided ones); "
            f"{best_text}; {closed} of {len(hyps)} suspicions are decided (cleared, ready or held); "
            "no case has an open gap another entry could fill (gaps asked twice are parked for an auditor)")
