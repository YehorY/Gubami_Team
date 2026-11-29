"""Task 51, second outside review of the selector and loop (gemreview2/selector.carbon.md, selector.neon.md): one test
per finding judged real, written to fail before the fix."""

import json

import pytest

from auditclue import cover
from auditclue.cases import CaseFile, group_leads
from auditclue.facts import Fact
from auditclue.gate import Component
from auditclue.models import Lead
from auditclue.roles import Role
from auditclue.selector import (
    Signals, batch, breaker_key, breaker_state, choice_breaker_key, plan, unit_productive,
)

SUP_A, SUP_B = "Alder Freight Co (supplier-001)", "Birch Seals LLC (supplier-002)"


class Held:
    def __init__(self, held=()):
        self._held = set(held)

    def held(self, entry_id: str) -> bool:
        return entry_id in self._held


def lead(lead_id, pattern, entries, strength, counterparty=None, candidates=("p-001",), request=None,
         kinds=("supplier_invoice",)):
    return Lead(lead_id=lead_id, pattern=pattern, entry_ids=list(entries),
                counterparties=[counterparty] if counterparty else [], candidate_person_ids=list(candidates),
                proving_document_kinds=list(kinds), strength=strength, innocent_checks=[], summary="test",
                request_entry_id=request or entries[0])


def flagged(lead_obj, flags):
    lead_obj.flagged_entry_ids = dict(flags)
    return lead_obj


def _fact(fid, doc, person=None):
    return Fact(fact_id=fid, document_id=doc, doc_kind="payee_setup", kind="field", label="Changed by",
                person_id=person, resolution="id" if person else None, quote="q", locator="l")


def staff(mapping):
    return lambda pid: list(mapping.get(pid, []))


def self_case(leads, lead_id="self-L", person="p-031"):
    h = next(h for h in group_leads(leads) if lead_id in h.lead_ids)
    return CaseFile(person_id=person, hypothesis_id=h.hypothesis_id, lead_id=lead_id, hypothesis=h, status="open",
                    person_name="Tamsin R. Vale",
                    roles=[Role(role="preparer", strength="ledger", entry_ids=["WR-10"]),
                           Role(role="approver", strength="ledger", entry_ids=["WR-10"])])


# ------------------------------------------------------------------ 1. circuit breaker (both, BLOCKER)

def _l1_case():
    leads = [lead("unreg-1", "unregistered_payee", ["WR-1"], 0.9, "Brask", candidates=("p-031",))]
    h = group_leads(leads)[0]
    return CaseFile(person_id="p-031", hypothesis_id=h.hypothesis_id, lead_id="unreg-1", hypothesis=h)


def test_the_first_hop_of_an_l1_link_is_productive_an_own_act_fact_or_a_new_request_from_its_documents():
    before = _l1_case()
    own = before.model_copy(update={"roles": [Role(role="changed_master_data", strength="medium", fact_ids=["f1"])]})
    asked = before.model_copy(update={"document_requests": [{"kind": "personnel_file", "subject_person": "p-031",
                                                             "document_id": "doc-1"}]})
    held_docs = before.model_copy(update={"received": ["doc-1"], "document_requests": [
        {"kind": "bank_change_history", "subject_person": "p-031"}]})
    facts = {"f1": _fact("f1", "doc-1", "p-031")}
    assert unit_productive({"doc-1"}, [before], [own], facts)            # carbon: an own-act fact of its documents
    assert not unit_productive({"doc-2"}, [before], [own], facts)        # ... of another unit's documents
    assert unit_productive({"doc-1"}, [before], [asked], {})             # neon: a request its document raised
    assert unit_productive({"doc-1"}, [before], [held_docs], {})         # a request on the case holding its documents
    assert not unit_productive({"doc-9"}, [before], [held_docs], {})
    assert unit_productive({"doc-9"}, [before], [before], {}, entry_id="WR-1", followups={"WR-1"})  # a T3 follow-up


def test_pending_units_are_not_dry_and_a_unit_cited_later_is_credited():
    pending = [{"key": "self_approval", "productive": None, "entry_id": f"W-{i}"} for i in range(6)]
    assert breaker_state(pending) == {}
    dry = [{"key": "self_approval", "productive": False, "entry_id": f"W-{i}"} for i in range(5)]
    assert set(breaker_state(dry)) == {"self_approval"}
    assert breaker_state(dry, credited={"W-4"}) == {}  # its documents are cited by a case now


def test_t1_breaks_per_finder_pair_not_as_one_tier():
    assert breaker_key("T1", "fast_payment+manual_approval_band") == "T1:fast_payment+manual_approval_band"
    choice = {"tier": "T1", "justification": {"signals": [{"finder": "manual_approval_band"},
                                                          {"finder": "fast_payment"}]}}
    assert choice_breaker_key(choice) == "T1:fast_payment+manual_approval_band"
    leads = [flagged(lead("fp-1", "fast_payment", ["AP-1"], 0.3, SUP_A), {"AP-1": "fast"}),
             flagged(lead("dp-2", "duplicate_payment", ["AP-2"], 0.3, SUP_B), {"AP-2": "twice"}),
             flagged(lead("fp-2", "fast_payment", ["AP-2"], 0.3, SUP_B), {"AP-2": "fast"})]
    flags = [{"entry_id": "AP-1", "finder": "manual_approval_band", "target": "supplier-001"}]
    paused = {"T1:fast_payment+manual_approval_band": "paused"}
    picked = plan(leads, [], Held(), 5, signals=Signals(entry_flags=flags, paused=paused))
    assert [(c.entry_id, c.tier) for c in picked if c.tier == "T1"] == [("AP-2", "T1")]


def test_the_loop_logs_a_unit_with_documents_unread_or_missing_as_pending(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import Investigation
    from auditclue.selector import Choice

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    log = [{"entry_ids": ["E-1"], "documents": [{"document_id": "d1"}]},
           {"entry_ids": ["E-2"], "documents": [{"document_id": "d2"}]},
           {"entry_ids": ["E-3"], "documents": [{"document_id": "d3"}]}]
    monkeypatch.setattr(inv.gateway, "log", lambda: log)
    inv.facts = [_fact("f3", "d3", None)]  # d1 has no fact yet (read pending); d2 is not on disk
    inv._missing = {"E-2": ["d2"]}
    choices = [Choice(entry_id=e, hypothesis_id="h", lead_ids=[], score=0, reason="r", tier="T2",
                      justification={"signals": [{"finder": "self_approval"}]}) for e in ("E-1", "E-2", "E-3")]
    out = {o["entry_id"]: o["productive"] for o in inv._unit_outcomes(choices, ["E-1", "E-2", "E-3"], [])}
    assert out == {"E-1": None, "E-2": None, "E-3": False}


# ------------------------------------------------------------------ 2. T1 flooding (both)

def test_two_signals_of_the_person_approval_family_are_one_signal_however_strong():
    sp = lead("sp-1", "split_under_limit", ["A-1", "A-2"], 0.52, "Sup 1 (supplier-1)")
    fp = flagged(lead("fp-9", "fast_payment", ["AP-9"], 0.35, "Sup 9 (supplier-9)"), {"AP-9": "fast"})
    ef = [{"entry_id": e, "finder": "manual_approval_band", "target": t}
          for e, t in [("A-1", "supplier-1"), ("A-2", "supplier-1"), ("AP-9", "supplier-9")]]
    picked = batch([sp, fp], [], Held(), 1, signals=Signals(entry_flags=ef))
    assert picked[0].entry_id == "AP-9" and picked[0].tier == "T1"


def _scale_world(overlap_extra=0):
    """1000 AP entries; fast_payment flags 400 (one lead each), the manual band flags 500 of them: at random they
    overlap on 200 entries (the expected count), which says nothing about any one of them."""
    entries = [f"AP-{i:04d}" for i in range(1000)]
    leads = [flagged(lead(f"fp-{i}", "fast_payment", [e], 0.2, f"S{i} (supplier-{i})"), {e: "fast"})
             for i, e in enumerate(entries[:400])]
    flags = [{"entry_id": e, "finder": "manual_approval_band", "target": f"supplier-{i}"}
             for i, e in enumerate(entries) if 200 <= i < 700]
    return leads, flags, {e: "AP" for e in entries}


def test_a_finder_pair_that_coincides_no_more_than_by_chance_is_no_intersection():
    leads, flags, fam = _scale_world()
    picked = plan(leads, [], Held(), 10, signals=Signals(entry_flags=flags, entry_family=fam))
    assert not [c for c in picked if c.tier == "T1"]
    # the same flags in a ledger of 100,000 entries are far from chance: an intersection
    big = dict(fam, **{f"X-{i}": "AP" for i in range(99000)})
    picked = batch(leads, [], Held(), 4, signals=Signals(entry_flags=flags, entry_family=big))
    assert [c.tier for c in picked].count("T1") == 2  # at most half a batch from one finder pair


def test_one_finder_pair_is_capped_per_run():
    leads, flags, fam = _scale_world()
    big = dict(fam, **{f"X-{i}": "AP" for i in range(99000)})
    sig = Signals(entry_flags=flags, entry_family=big, pair_cap=6, pair_used={"fast_payment+manual_approval_band": 4})
    picked = plan(leads, [], Held(), 20, signals=sig, batch_size=10)
    assert [c.tier for c in picked].count("T1") == 2


# ------------------------------------------------------------------ 3. T5 order (both)

def test_t5_buys_a_strong_second_lead_before_weak_capped_finders():  # carbon 3
    noisy = [lead(f"fp-{i}", "fast_payment", [f"F-{i}"], 0.95 - i * 0.001, f"S{i} (supplier-{i})") for i in range(40)]
    # (two employees: the reviewer's version named p-001 on both, one hypothesis, so PR-1 was its subject held)
    pay = [lead("p0", "payroll_outliers", ["PR-0"], 0.91, candidates=("p-101",)),
           lead("p1", "payroll_outliers", ["PR-1"], 0.86, candidates=("p-102",))]
    weak = [lead(f"w-{k}", f, [f"W-{k}"], 0.30, f"X{k}") for k, f in enumerate(
        ["self_approval", "approval_over_limit", "manual_topside", "writeoffs", "costs_as_assets"])]
    chosen = plan(noisy + pay + weak, [], Held(), 50, signals=Signals(rest_budget=5))
    assert "PR-1" in {c.entry_id for c in chosen if c.tier == "T5"}


def test_t5_ranks_a_finders_next_lead_by_strength_among_the_leads_t2_left():  # neon 3
    noisy = [lead(f"f-{i}", "fast_payment", [f"F-{i}"], 0.95, f"S{i} (supplier-{i})") for i in range(40)]
    pay = [lead("p0", "payroll_outliers", ["P0"], 0.91, candidates=()),
           lead("p1", "payroll_outliers", ["P1"], 0.86, candidates=())]
    weak = [lead("w0", "writeoffs", ["W0"], 0.08, candidates=())]
    picks = [c.entry_id for c in plan(noisy + pay + weak, [], Held(), 80, signals=Signals(rest_budget=1))
             if c.tier == "T5"]
    assert picks == ["P1"]


def test_the_automatic_rest_budget_gives_every_finder_one_look(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import AUTO_REST, Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cover, "coverage_inputs", lambda db, people: {"strata": [], "notes": [], "reversed": {},
                                                                       "kept": []})
    monkeypatch.setattr(cover, "companions", lambda db, entries: {})
    finders = ["fast_payment", "payroll_outliers", "self_approval", "approval_over_limit", "manual_topside",
               "writeoffs", "costs_as_assets", "expense_claims"]
    leads = [lead(f"{f}-{i}", f, [f"{f}-E{i}"], 0.3, candidates=()) for f in finders for i in range(3)]
    auto = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=200, dry_run=True)
    auto.leads = leads
    auto._load_coverage()
    assert auto.rest_budget == len(finders) > AUTO_REST
    small = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=40, dry_run=True)
    small.leads = leads
    small._load_coverage()
    assert small.rest_budget == AUTO_REST  # at most a tenth of the cap, never below AUTO_REST
    fixed = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=200, dry_run=True, rest_budget=2)
    fixed.leads = leads
    fixed._load_coverage()
    assert fixed.rest_budget == 2  # an explicit budget is authoritative


# ------------------------------------------------------------------ 4. order (both)

ASSETS = {"key": "fixed_asset_additions", "label": "fixed-asset additions", "size": 2, "reversed": 0,
          "entries": [{"entry_id": "FA-1", "amount": 300000.0, "source": "Property", "date": "2025-12-30",
                       "preparer_id": "p-020", "approver_id": "", "preferred": "", "reversed": False}],
          "all_ids": ["FA-1"]}


def test_the_explicit_sweep_runs_before_the_automatic_cover():
    sweep = [{"name": "Brask", "payments": 2, "total": 9000.0, "preparers": ["p-1"], "first_entry_id": "WR-1",
              "entry_ids": ["WR-1"], "lookalike": None, "person_prepared": True}]
    picked = plan([], [], Held(), 2, signals=Signals(cover=[ASSETS], cover_budget=12, sweep=sweep, sweep_budget=2))
    assert [c.tier for c in picked] == ["T4", "T_COVER"]
    rest = [lead("w0", "writeoffs", ["W0"], 0.2, candidates=())]
    picked = plan(rest, [], Held(), 3, signals=Signals(cover=[ASSETS], cover_budget=1, rest_budget=1))
    assert [c.tier for c in picked] == ["T5", "T_COVER"]  # a signal before a blind look


# ------------------------------------------------------------------ 6. solved subject, unsolved second person (carbon)

def _solved_world():
    leads = [lead("dup-A", "duplicate_payment", ["AP-1", "CD-1"], 0.8, SUP_A, candidates=("p-001", "p-002"))]
    entries = {"p-001": ["PR-1"], "p-002": ["PR-2"]}
    return leads, (lambda pid: list(entries.get(pid, []))), {"supplier-001": {"supplier_invoice"}}


def _case(leads, person, status, requests=(), accomplices=None):
    h = group_leads(leads)[0]
    c = CaseFile(person_id=person, hypothesis_id=h.hypothesis_id, lead_id="dup-A", hypothesis=h, status=status)
    c.document_requests = [dict(r) for r in requests]
    c.components = [Component(name="knowledge", route="told_or_asserted", summary="told of it")]
    c.accomplices = accomplices
    return c


def test_an_unsolved_case_fetches_the_ready_persons_file_to_rule_out_a_household_link():
    leads, entries, kinds = _solved_world()
    cases = [_case(leads, "p-001", "ready"),
             _case(leads, "p-002", "open", [{"kind": "personnel_file", "subject_person": "p-001", "reason": "r"}])]
    picked = plan(leads, cases, Held({"AP-1"}), 5, held_kinds=kinds, person_entries=entries)
    assert [(c.entry_id, c.tier) for c in picked] == [("PR-1", "T3")]


def test_an_accomplice_not_examined_is_a_gap_once_per_person():
    leads, entries, kinds = _solved_world()
    verdict = {"person_id": "p-002", "classification": "not_examined", "settle": [
        {"kind": "approval_record", "entry_id": "CD-1", "subject_person": "p-002", "reason": "who approved it"}]}
    cases = [_case(leads, "p-001", "ready", accomplices=[verdict])]
    picked = plan(leads, cases, Held({"AP-1"}), 5, held_kinds=kinds, person_entries=entries)
    assert [(c.entry_id, c.tier, c.gap_key) for c in picked] == [("CD-1", "T3", "accomplice|p-002")]
    assert plan(leads, cases, Held({"AP-1"}), 5, held_kinds=kinds, person_entries=entries,
                parked={"accomplice|p-002": 1}) == []
    # a settle document of the person's own file: their own entry returns it
    verdict["settle"] = [{"kind": "personnel_file", "subject_person": "p-002", "reason": "home address"}]
    picked = plan(leads, cases, Held({"AP-1"}), 5, held_kinds=kinds, person_entries=entries)
    assert [(c.entry_id, c.tier) for c in picked] == [("PR-2", "T3")]


# ------------------------------------------------------------------ 7. link gap with the personnel file held (carbon)

def test_the_link_gap_skips_a_held_kind_and_prefers_an_unlearned_source_over_one_that_lacks_the_kind():
    leads = [lead("self-L", "self_approval", ["WR-10"], 0.4, "Pellam", candidates=("p-031",))]
    sig = Signals(entry_family={"EC-1": "Expense Claims", "EC-2": "Expense Claims", "PR-1": "Payroll"},
                  family_kinds={"Expense Claims": ["claim_form", "personnel_file"]}, learned_families=["Expense Claims"])
    picks = plan(leads, [self_case(leads)], Held({"WR-10"}), 5,
                 held_kinds={"Pellam": {"payee_setup"}, "person:p-031": {"personnel_file"}},
                 person_entries=staff({"p-031": ["EC-1", "EC-2", "PR-1"]}), signals=sig)
    assert picks and picks[0].entry_id == "PR-1"
    assert "personnel_file" not in picks[0].expected_document_kinds[:1]


# ------------------------------------------------------------------ 5. reversal netting (carbon, neon HIGH)

def test_reversal_netting_keeps_a_cost_cut_off_and_distinct_employees(tmp_path, monkeypatch):
    import tests.test_selector_cover as base

    more = [  # two employees' claims of the same amount (their numbers are no name words); a cost credited on 30
        # December and booked back on 5 January (profit raised across the year end: period_shift's cost cut-off)
        ("EC-1", "2025-05-01", "Expense Claims", "Expense claim EC-1 employee 101", [("6000", 500, 0), ("2000", 0, 500)],
         "", ""),
        ("EC-2", "2025-05-10", "Expense Claims", "Expense claim adj EC-2 employee 102",
         [("2000", 500, 0), ("6000", 0, 500)], "", ""),
        ("JV-1", "2025-12-30", "General", "accrual release", [("2000", 8000, 0), ("6000", 0, 8000)], "p-003", ""),
        ("JV-2", "2026-01-05", "General", "accrual rebook", [("6000", 8000, 0), ("2000", 0, 8000)], "p-003", "")]
    ledger = base._ledger
    monkeypatch.setattr(base, "_ledger", lambda path, entries, chart, staff: ledger(path, entries + more, chart, staff))
    db = base._company(tmp_path)
    found = cover.reversal_pairs(db)
    assert found["pairs"]["GJ-1"] == "GJ-2"  # the honest accrual reversal is still netted
    assert not {"EC-1", "EC-2", "JV-1", "JV-2"} & set(found["pairs"])
    assert sorted(k["entry"] for k in found["kept"]) == ["JV-1", "SA-DEC"]


def test_a_period_shift_lead_is_never_netted():
    lead_ = lead("ps-1", "period_shift", ["SA-1", "SA-2"], 0.9, "Corlan (customer-1)")
    picked = plan([lead_], [], Held(), 1, signals=Signals(reversed={"SA-1": "SA-2", "SA-2": "SA-1"}))
    assert [c.entry_id for c in picked] == ["SA-1"]



def test_a_dry_batch_of_budgeted_blind_looks_only_does_not_count_towards_the_dry_stop(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import Investigation, StepResult

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=False, dry_batches=2)
    dry = {"status_changes": 0, "mismatches_added": 0, "person_links_added": 0, "requests_added": 0}
    tiers = iter([["T_COVER"], ["T5", "T_COVER"], ["T2"], ["T4"], ["T1", "T_COVER"], None])

    def step(batch=None):
        batch_tiers = next(tiers)
        if batch_tiers is None:
            return None
        n = inv._next_step_number()
        inv._append_line({"type": "step", "step": n})
        rows = [{"entry_id": f"E-{n}-{i}", "tier": t} for i, t in enumerate(batch_tiers)]
        return StepResult(step=n, choice=rows[0], choices=rows, requested=[r["entry_id"] for r in rows],
                          progress=dict(dry))

    monkeypatch.setattr(inv, "step", step)
    results = inv.run()
    assert len(results) == 5 and inv.stop_reason.startswith("no progress")  # stopped by T2 and T1+T_COVER batches
    stop = [json.loads(x) for x in (tmp_path / "practice" / "state" / "steps.jsonl").read_text().splitlines()][-1]
    assert [b["step"] for b in stop["batches"]] == [3, 5]


def test_a_restart_replays_the_open_request_before_closing_the_crashed_step(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=10, sweep_budget=1)
    inv._append_line({"type": "intent", "step": 1, "choices": [{"entry_id": "W-1", "tier": "T4"}],
                      "choice": {"entry_id": "W-1"}})
    held: set[str] = set()
    monkeypatch.setattr(inv.gateway, "held", lambda e: e in held)
    monkeypatch.setattr(inv.gateway, "replay_pending", lambda: held.add("W-1") or ["W-1"])
    assert inv.replay_pending() == ["W-1"]
    assert inv.finish_open_steps() == [1]
    inv.reload_counts()
    assert inv.sweep_used == 1  # the crashed step's unit counts against the sweep budget
