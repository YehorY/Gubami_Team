"""Task 39, outside review of the selector and loop (gemreview1/selector.neon.md, selector.carbon.md): one test per
finding judged real, written to fail before the fix."""

import json

import httpx
import pytest

from auditclue.cases import CaseFile, group_leads
from auditclue.models import Lead
from auditclue.roles import Role
from auditclue.selector import Signals, batch, next_request, plan, skipped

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


def staff(mapping):
    return lambda pid: list(mapping.get(pid, []))


def self_case(leads, lead_id="self-L", person="p-031"):
    h = next(h for h in group_leads(leads) if lead_id in h.lead_ids)
    return CaseFile(person_id=person, hypothesis_id=h.hypothesis_id, lead_id=lead_id, hypothesis=h, status="open",
                    person_name="Tamsin R. Vale",
                    roles=[Role(role="preparer", strength="ledger", entry_ids=["WR-10"]),
                           Role(role="approver", strength="ledger", entry_ids=["WR-10"])])


SWEEP = [{"name": "Brask Studio", "payments": 2, "total": 5000.0, "preparers": ["p-1"], "first_entry_id": "WR-1",
          "entry_ids": ["WR-1"], "lookalike": None, "person_prepared": True}]


# neon 1: kinds learned from one entry of a mixed source replaced what the request needs
def test_a_sweep_payment_in_a_mixed_source_survives_kinds_learned_from_an_accrual():
    sig = Signals(sweep=SWEEP, sweep_budget=5, entry_family={"WR-1": "General"},
                  family_kinds={"General": ["journal_voucher", "entry_correspondence", "entry_change_history"]},
                  learned_families=["General"])
    picked = plan([], [], Held(), 5, signals=sig)
    assert [c.entry_id for c in picked] == ["WR-1"]
    assert {"payee_setup", "account_holder"} <= set(picked[0].expected_document_kinds)


# neon 4: the link check stopped when either person-file kind was held; it needs both
def test_the_link_check_still_asks_bank_history_when_only_the_personnel_file_is_held():
    leads = [lead("self-L", "self_approval", ["WR-10", "WR-11"], 0.4, "Pellam Advisory", candidates=("p-031",))]
    c = self_case(leads)
    choice = next_request(leads, [c], Held({"WR-10"}),
                          held_kinds={"Pellam Advisory": {"payee_setup"}, "person:p-031": {"personnel_file"}},
                          person_entries=staff({"p-031": ["PR-01"]}))
    assert choice is not None and (choice.entry_id, choice.tier) == ("PR-01", "T3")


# carbon 3b: a gate request for a party (registry extract) after the person's file is held had no standing
def test_a_party_request_stands_on_the_persons_own_act_after_their_file_is_held():
    leads = [lead("self-L", "self_approval", ["WR-10", "AP-10"], 0.4, "Pellam Advisory", candidates=("p-031",))]
    c = self_case(leads)
    c.document_requests = [{"kind": "registry_extract", "subject_person": "", "subject_party": "Pellam Advisory",
                            "reason": "the payee's registered address decides"}]
    kinds = {"Pellam Advisory": {"payee_setup", "account_holder"},
             "person:p-031": {"personnel_file", "bank_change_history"}}
    choice = next_request(leads, [c], Held({"WR-10"}), held_kinds=kinds)
    assert choice is not None and (choice.entry_id, choice.tier) == ("AP-10", "T3")


# selector side of the pruning x L1 conflict (the pruning rule itself is Task 44's): with the case present after the
# payee's documents arrived, the actor's own pay entry is planned next
def test_the_l1_follow_up_is_planned_after_the_first_document_arrives():
    leads = [lead("self-L", "self_approval", ["WR-10"], 0.4, "Pellam Advisory", candidates=("p-031",))]
    before = plan(leads, [self_case(leads)], Held(), 5, person_entries=staff({"p-031": ["PR-01"]}))
    assert "PR-01" not in {c.entry_id for c in before}  # nothing about the payee is held yet
    after = plan(leads, [self_case(leads)], Held({"WR-10"}), 5, held_kinds={"Pellam Advisory": {"payee_setup"}},
                 person_entries=staff({"p-031": ["PR-01"]}))
    assert [(c.entry_id, c.tier) for c in after] == [("PR-01", "T3")]


# neon 6: a lead naming several counterparties stamped all its entries with the first one
def test_a_lead_naming_several_payees_does_not_mask_another_payees_intersection():
    over = lead("ol-1", "fast_payment", ["E-1", "E-2"], 0.55, None)  # (task 51: a finder of another signal family)
    over.counterparties = [SUP_A, "Brask Studio"]
    sweep = [dict(SWEEP[0], first_entry_id="E-2", entry_ids=["E-2"])]
    choice = next_request([over], [], Held({"E-1"}), held_kinds={"supplier-001": {"supplier_invoice"}},
                          signals=Signals(sweep=sweep))
    assert choice is not None and (choice.entry_id, choice.tier) == ("E-2", "T1")


# carbon 2: dependent signals (all from the person-approval family) and weak: no T1 ahead of a strong signal
def test_two_weak_dependent_signals_are_no_intersection():
    u = lead("unreg-tax", "unregistered_payee", ["WR-1"], 0.3, "City Tax Office")
    s = lead("self-tax", "self_approval", ["WR-1"], 0.3, "City Tax Office")
    strong = lead("exp-1", "expense_claims", ["EC-1"], 0.92, candidates=("p-009",))
    picks = plan([u, s, strong], [], Held(), 1)
    assert picks[0].entry_id == "EC-1"
    assert "WR-1" not in {c.entry_id for c in plan([u, s, strong], [], Held(), 10)}
    # task 51 (gemreview2 carbon 2): a dependent pair is one signal however strong (practice's Holwick, no culprit, was
    # kept in T1 by a 0.5 floor that let every strong split or payee lead skip T2's decile)
    u2 = lead("unreg-H", "unregistered_payee", ["WR-7"], 0.5, "Holwick Estates LLC")
    o2 = lead("over-H", "approval_over_limit", ["WR-7"], 0.32, "Holwick Estates LLC")
    assert next_request([u2, o2], [], Held()) is None or next_request([u2, o2], [], Held()).tier != "T1"


# carbon 4: one batch bought several entries of one target through different tiers
def test_a_batch_buys_one_entry_per_target_across_tiers():
    f = lead("fast-A", "fast_payment", ["AP-1"], 0.4, SUP_A)
    f.flagged_entry_ids = {"AP-1": "fast"}
    d = lead("dup-A", "duplicate_payment", ["AP-2"], 0.9, SUP_A)
    sig = Signals(entry_flags=[{"entry_id": "AP-1", "finder": "manual_approval_band", "target": SUP_A,
                                "reason": "person approved"}])
    assert [c.entry_id for c in batch([f, d], [], Held(), 5, signals=sig)] == ["AP-1"]


# carbon 1 / neon 3: single signals outside the top decile (or under the floor) were never reachable
def test_the_rest_of_the_single_signals_is_reachable_in_rank_order_within_its_budget():
    noisy = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], 0.95, f"S{i} (supplier-1{i:02d})") for i in range(40)]
    pay = [lead("pay-0", "payroll_outliers", ["PR-0"], 0.91, candidates=()),
           lead("pay-1", "payroll_outliers", ["PR-1"], 0.86, candidates=()),
           lead("pay-2", "payroll_outliers", ["PR-2"], 0.30, candidates=())]  # pay after the final payslip, capped
    for i, item in enumerate(pay):
        item.subject = f"employee 10{i}"
    pool = noisy + pay
    without = {c.entry_id for c in plan(pool, [], Held(), 80)}
    assert "PR-1" not in without and "PR-2" not in without  # default: no budget, as before
    one = plan(pool, [], Held(), 80, signals=Signals(rest_budget=1))
    assert [c.entry_id for c in one if c.tier == "T5"] == ["PR-1"]  # rank order, within the budget
    rest = plan(pool, [], Held(), 80, signals=Signals(rest_budget=5))
    assert [c.entry_id for c in rest if c.tier == "T5"] == ["PR-1", "PR-2"]  # under the floor, too
    assert [c.tier for c in rest][-2:] == ["T5", "T5"]  # after every other tier
    rows = {r["entry_id"]: r for r in skipped(pool, [], Held())}
    assert "--rest-budget" in rows["PR-1"]["reason"] and "rest rank 1" in rows["PR-1"]["reason"]


# neon 5 / carbon 5: budgets and parked gaps were loaded before a crashed step was finished on restart
def test_a_restart_after_a_crash_counts_the_finished_steps_budgets(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    settings = Settings(token="t", gemini_keys=[], base_url="https://example.test")
    inv = Investigation("practice", settings, unit_cap=10, transport=httpx.MockTransport(lambda r: 1 / 0))
    choices = [{"entry_id": "W-1", "tier": "T4"}, {"entry_id": "C-1", "tier": "T_COVER"},
               {"entry_id": "PR-1", "tier": "T3", "gap_key": "document|personnel_file|p-031"}]
    inv._append_line({"type": "intent", "step": 1, "choices": choices, "choice": choices[0], "units_before": 0})
    for e in ("W-1", "C-1", "PR-1"):  # charged before the crash
        inv.gateway._append_log({"entry_ids": [e], "status": "ready", "units": 1, "documents": [], "unavailable": [],
                                 "dataset": "practice", "idempotency_key": f"k-{e}"})
    restarted = Investigation("practice", settings, unit_cap=10, transport=httpx.MockTransport(lambda r: 1 / 0),
                              sweep_budget=1, cover_budget=1)
    assert restarted.finish_open_steps() == [1]
    restarted.reload_counts()
    assert restarted.sweep_used == 1 and restarted.cover_used == 1
    assert restarted.parked == {"document|personnel_file|p-031": 1}
    rows = [json.loads(x) for x in (tmp_path / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    assert [r["type"] for r in rows] == ["intent", "step"]


# carbon 6: a pruned case appearing decided, or a new document request, was counted as no progress
def test_a_case_appearing_decided_and_a_new_document_request_are_progress(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    inv = Investigation("practice", Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    leads = [lead("dup-A", "duplicate_payment", ["AP-1"], 0.8, SUP_A)]
    h = group_leads(leads)[0]
    open_ = CaseFile(person_id="p-001", hypothesis_id=h.hypothesis_id, lead_id="dup-A", hypothesis=h)
    cleared = open_.model_copy(update={"status": "cleared"})
    asking = open_.model_copy(update={"document_requests": [{"kind": "personnel_file", "subject_person": "p-001"}]})
    key = ("p-001", h.hypothesis_id)
    new_cleared = [{"from": "new", "to": "cleared"}]
    assert inv._progress({}, {key: cleared}, new_cleared, set(), set())["status_changes"] == 1
    assert inv._progress({}, {key: open_}, [{"from": "new", "to": "open"}], set(), set())["status_changes"] == 0
    assert inv._progress({key: open_}, {key: asking}, [], set(), set())["requests_added"] == 1


# carbon 7: a delegations table with headers and no rows (no delegation granted) read as unreadable
def test_an_empty_delegations_table_means_no_delegations(tmp_path):
    from chdb import session as chs

    from auditclue.leads.unregistered_payee import delegation_windows
    from auditclue.people import PeopleGraph

    db = chs.Session(str(tmp_path / "db"))
    db.query("CREATE TABLE staff (person_id String, employee_no String, name String, title String, department String,"
             " site String, manager String) ENGINE = MergeTree ORDER BY tuple()")
    db.query("INSERT INTO staff VALUES ('p-003', '103', 'Cy D. Boss', 'Finance manager', 'Finance', '', '')")
    db.query("CREATE TABLE delegations (delegated_by String, delegated_to String, valid_from String, valid_to String,"
             " scope String) ENGINE = MergeTree ORDER BY tuple()")
    assert delegation_windows(db, PeopleGraph.load(db)) == ({}, None)
    db.close()
