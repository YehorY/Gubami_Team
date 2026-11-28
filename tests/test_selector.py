"""The request selector: which one entry would most change the status of which cases."""

import re

import pytest

from auditclue.cases import CaseFile, group_leads
from auditclue.models import Lead
from auditclue.selector import Choice, next_request, plan, ranking, why_stopped

SUP_A, SUP_B, SUP_C = "Alder Freight Co (supplier-001)", "Birch Seals LLC (supplier-002)", "Cedar Tools Ltd (supplier-003)"


class FakeGateway:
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


def hyp_of(leads, lead_id):
    return next(h for h in group_leads(leads) if lead_id in h.lead_ids)


def case(leads, lead_id, person="p-001", status="open", gaps=(), name=""):
    h = hyp_of(leads, lead_id)
    return CaseFile(person_id=person, hypothesis_id=h.hypothesis_id, lead_id=lead_id, hypothesis=h, status=status,
                    gaps=list(gaps), person_name=name)


@pytest.fixture
def leads():
    return [
        lead("dup-A", "duplicate_payment", ["AP-1", "CD-1", "CD-2"], 0.8, SUP_A, request="AP-1"),
        lead("fast-A", "fast_payment", ["AP-9", "CD-9"], 0.5, SUP_A),
        lead("fast-B", "fast_payment", ["AP-2", "CD-3"], 0.6, SUP_B),
        lead("split-C", "split_under_limit", ["AP-3", "AP-4", "AP-5"], 0.3, SUP_C, request="AP-5"),
    ]


# ------------------------------------------------------------------ the brief's tests


def test_never_returns_a_held_entry(leads):
    gateway = FakeGateway({"AP-1"})
    for strategy in ("utility", "static", "random"):
        for choice in plan(leads, [], gateway, 10, strategy=strategy):
            assert not gateway.held(choice.entry_id)


def test_a_resolved_hypothesis_is_never_chosen(leads):
    cases = [case(leads, "dup-A", status="ready"), case(leads, "dup-A", person="p-002", status="cleared")]
    chosen = plan(leads, cases, FakeGateway(), 10)
    dup = hyp_of(leads, "dup-A").hypothesis_id
    assert dup not in {c.hypothesis_id for c in chosen}
    assert "AP-1" not in {c.entry_id for c in chosen}


def test_static_ignores_cases(leads):
    cases = [case(leads, "dup-A", status="ready")]
    with_cases = next_request(leads, cases, FakeGateway(), strategy="static")
    without = next_request(leads, [], FakeGateway(), strategy="static")
    assert with_cases.entry_id == without.entry_id == "AP-1"


def test_random_is_reproducible_per_seed(leads):
    first = [c.entry_id for c in plan(leads, [], FakeGateway(), 4, strategy="random", seed=7)]
    again = [c.entry_id for c in plan(leads, [], FakeGateway(), 4, strategy="random", seed=7)]
    assert first == again
    others = {tuple(c.entry_id for c in plan(leads, [], FakeGateway(), 4, strategy="random", seed=s))
              for s in range(8)}
    assert len(others) > 1


def test_none_when_every_hypothesis_is_resolved(leads):
    cases = [case(leads, lid, status=status) for lid, status in
             [("dup-A", "ready"), ("fast-A", "cleared"), ("fast-B", "cleared"), ("split-C", "ready")]]
    assert next_request(leads, cases, FakeGateway()) is None
    assert "no" in why_stopped(leads, cases, FakeGateway()).lower()


# ------------------------------------------------------------------ the rulings


def test_utility_prefers_the_strongest_fresh_hypothesis(leads):
    choice = next_request(leads, [], FakeGateway())
    assert isinstance(choice, Choice)
    assert choice.entry_id == "AP-1"  # the lead's own request entry
    assert choice.lead_ids == ["dup-A"]
    assert choice.expected_document_kinds == ["supplier_invoice"]


def test_second_entry_for_a_held_supplier_is_not_chosen_without_a_gap(leads):
    gateway = FakeGateway({"AP-1"})  # supplier-001's file is held through the duplicate's invoice
    chosen = [c.entry_id for c in plan(leads, [case(leads, "dup-A"), case(leads, "fast-A")], gateway, 10)]
    assert "AP-9" not in chosen and "CD-9" not in chosen  # fast-A is about the same supplier
    assert chosen[0] == "AP-2"


def test_a_gap_naming_another_entry_allows_a_second_entry(leads):
    gateway = FakeGateway({"AP-1", "AP-2"})  # every strong fresh signal is held: the gap comes next
    gap = "knowledge: correspondence for AP-1, CD-1, CD-2 (was Ann told of the discrepancy?)"
    cases = [case(leads, "dup-A", status="strong_candidate", gaps=[gap], name="Ann Q. Clerk")]
    choice = next_request(leads, cases, gateway)
    assert choice.entry_id == "CD-1"
    assert choice.hypothesis_id == hyp_of(leads, "dup-A").hypothesis_id


def test_tiers_come_strictly_in_order_and_a_gap_follows_the_strong_signals(leads):
    strong = [lead("claim-X", "expense_claims", ["EX-1", "EX-2"], 0.1, candidates=("p-009",))] + leads
    gateway = FakeGateway({"EX-1"})
    gap = "knowledge: correspondence for EX-1 (was Ivo told?), or other entries of the same kind"
    cases = [case(strong, "claim-X", person="p-009", status="strong_candidate", gaps=[gap], name="Ivo Z. Claim")]
    chosen = plan(strong, cases, gateway, 10)
    assert [(c.entry_id, c.tier) for c in chosen] == [("AP-1", "T2"), ("AP-2", "T2"), ("EX-2", "T3")]


def test_an_entry_shared_by_several_hypotheses_counts_for_each():
    shared = [
        lead("fast-S", "fast_payment", ["AP-7", "CD-7"], 0.5, SUP_A, request="AP-7"),
        lead("split-S", "split_under_limit", ["AP-7", "AP-8"], 0.4, SUP_A, request="AP-7"),
        lead("fast-T", "fast_payment", ["AP-6"], 0.7, SUP_B),
    ]
    choice = next_request(shared, [], FakeGateway())
    assert choice.entry_id == "AP-7"
    assert set(choice.lead_ids) == {"fast-S", "split-S"}


def test_one_entry_per_subject_first(leads):
    chosen = [c.entry_id for c in plan(leads, [], FakeGateway(), 10)]
    assert chosen == ["AP-1", "AP-2"]  # one per supplier; split-C (0.3) is a weak single signal, never bought


def test_stop_rule_has_a_floor_from_the_distribution():
    weak = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], s, f"Sup {i} (supplier-{i:03d})")
            for i, s in enumerate([0.8, 0.7, 0.75, 0.02])]
    chosen = [c.entry_id for c in plan(weak, [], FakeGateway(), 10)]
    assert "AP-3" not in chosen  # far below the rest
    text = why_stopped(weak, [], FakeGateway({"AP-0", "AP-1", "AP-2"}))
    assert "floor" in text


INTERNAL = re.compile(r"score|utility|hypothes|\blead|probe|calibrat|strateg|\btool\b|ignore|instruction|you must|"
                      r"please|confiden|model|prompt", re.IGNORECASE)


def test_reason_is_plain_and_names_the_subject_kind_and_pattern(leads):
    choice = next_request(leads, [], FakeGateway())
    assert "supplier" in choice.reason and "Alder Freight Co" in choice.reason
    assert "duplicate payment" in choice.reason
    assert not INTERNAL.search(choice.reason), choice.reason
    assert choice.reason.count(".") <= 2 and choice.reason.endswith(".")
    gateway = FakeGateway({"AP-1", "AP-2"})
    gap = "knowledge: correspondence for AP-1, CD-1 (was Ann told of the discrepancy?)"
    cases = [case(leads, "dup-A", status="strong_candidate", gaps=[gap], name="Ann Q. Clerk")]
    finishing = next_request(leads, cases, gateway)
    assert "Ann Q. Clerk" in finishing.reason and not INTERNAL.search(finishing.reason), finishing.reason


def test_ranking_lists_hypotheses_with_scores(leads):
    rows = ranking(leads, [], FakeGateway())
    assert rows[0]["hypothesis_id"] == hyp_of(leads, "dup-A").hypothesis_id
    assert all({"hypothesis_id", "score", "subject", "scheme"} <= set(r) for r in rows)
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)


def test_a_person_whose_file_is_held_is_not_opened_again():
    claims = [lead("claim-P", "expense_claims", ["EX-5", "EX-6"], 0.9, candidates=("p-007",)),
              lead("fast-B", "fast_payment", ["AP-2"], 0.6, SUP_B)]
    claims[0].proving_document_kinds = ["claim_form", "personnel_file"]
    held_kinds = {"person:p-007": {"claim_form", "personnel_file"}}
    choice = next_request(claims, [], FakeGateway(), held_kinds=held_kinds)
    assert choice.entry_id == "AP-2"
    only_file = {"person:p-007": {"personnel_file"}}  # the claims themselves are not held yet
    assert next_request(claims, [], FakeGateway(), held_kinds=only_file).entry_id == "EX-5"


def test_static_takes_one_request_entry_per_lead(leads):
    chosen = [c.entry_id for c in plan(leads, [], FakeGateway(), 10, strategy="static")]
    assert chosen == ["AP-1", "AP-2", "AP-9", "AP-5"]


def test_reason_for_a_pattern_without_counterparty():
    loose = [lead("pay-1", "payroll_outliers", ["PR-1"], 0.7, candidates=())]
    choice = next_request(loose, [], FakeGateway())
    assert "payroll" in choice.reason and not INTERNAL.search(choice.reason), choice.reason


# ------------------------------------------------------------------ structured gaps (fix round 1, group 4)


def staff_entries(mapping):
    return lambda pid: list(mapping.get(pid, []))


def requesting(leads, lead_id, person="p-001", requests=(), status="open", name="Ann Q. Clerk", standing=True):
    """A case with document requests; `standing`: it already has an established component (else a request alone is
    no reason to buy)."""
    from auditclue.gate import Component

    c = case(leads, lead_id, person=person, status=status, name=name)
    c.document_requests = [dict(r) for r in requests]
    if standing:
        c.components = [Component(name="knowledge", route="told_or_asserted", summary="told of it")]
    return c


PF = {"kind": "personnel_file", "subject_person": "p-077", "reason": "rule out a household link"}


def test_a_document_request_maps_to_the_persons_own_entry(leads):
    cases = [requesting(leads, "split-C", requests=[PF])]
    chosen = plan(leads, cases, FakeGateway(), 10, person_entries=staff_entries({"p-077": ["PR-77"]}))
    choice = next(c for c in chosen if c.tier == "T3")
    assert choice.entry_id == "PR-77" and choice.finishing and choice.gap_key
    assert "personnel file" in choice.reason and not INTERNAL.search(choice.reason), choice.reason


def test_a_requested_kind_already_held_for_that_person_is_not_a_gap(leads):
    cases = [requesting(leads, "split-C", requests=[PF])]
    choice = next_request(leads, cases, FakeGateway(), person_entries=staff_entries({"p-077": ["PR-77"]}),
                          held_kinds={"person:p-077": {"personnel_file"}})
    assert choice.entry_id == "AP-1"


def test_a_gap_is_parked_after_two_requests(leads):
    cases = [requesting(leads, "split-C", requests=[PF])]
    first = next_request(leads, cases, FakeGateway(), person_entries=staff_entries({"p-077": ["PR-77", "PR-78"]}))
    parked = {first.gap_key: 2}
    choice = next_request(leads, cases, FakeGateway({"PR-77"}), parked=parked,
                          person_entries=staff_entries({"p-077": ["PR-77", "PR-78"]}))
    assert choice.entry_id == "AP-1"


def test_a_knowledge_gap_is_parked_after_two_requests(leads):
    gap = "knowledge: correspondence for AP-1 (was Ann told?), or other entries of the same kind"
    cases = [case(leads, "dup-A", status="strong_candidate", gaps=[gap], name="Ann Q. Clerk")]
    first = next_request(leads, cases, FakeGateway({"AP-1", "AP-2"}))
    assert first.finishing
    later = next_request(leads, cases, FakeGateway({"AP-1", "AP-2", first.entry_id}), parked={first.gap_key: 2})
    assert later is None or not later.finishing


def test_gap_prose_mentioning_a_held_document_kind_is_not_a_request(leads):
    gap = "registry_extract doc-1 names 'Mateo R. Stanwood' as owner of Alder Freight Co, but the name does not match"
    cases = [case(leads, "dup-A", gaps=[gap])]
    chosen = [c.entry_id for c in plan(leads, cases, FakeGateway({"AP-1"}), 10,
                                       held_kinds={"supplier-001": {"supplier_invoice"}, "supplier-009": {"registry_extract"}})]
    assert "CD-1" not in chosen and "CD-2" not in chosen


def test_leads_with_the_same_subject_share_one_file():
    pay = [lead("pay-1", "payroll_outliers", ["PR-1"], 0.8, candidates=()),
           lead("pay-2", "payroll_outliers", ["PR-2"], 0.7, candidates=())]
    for item in pay:
        item.subject = "employee 145397"
    chosen = [c.entry_id for c in plan(pay, [], FakeGateway(), 10)]
    assert chosen == ["PR-1"]


def test_a_document_request_is_parked_per_document_not_per_case(leads):
    cases = [requesting(leads, lid, person=f"p-0{i}", requests=[PF]) for i, lid in enumerate(["split-C", "fast-B"])]
    entries = staff_entries({"p-077": [f"PR-7{i}" for i in range(10)]})
    chosen = plan(leads, cases, FakeGateway(), 10, person_entries=entries)
    assert sum(1 for c in chosen if c.entry_id.startswith("PR-7")) == 2


# ------------------------------------------------------------------ task 21: request only with a reason

from auditclue.roles import Role  # noqa: E402
from auditclue.selector import Signals, batch, budget, skipped  # noqa: E402

SUP_X, SUP_Y = "Quarrow Pumps Inc (supplier-041)", "Tessel Valves Ltd (supplier-042)"


def flagged(lead_obj, flags):
    lead_obj.flagged_entry_ids = dict(flags)
    return lead_obj


def strong_pool(pattern="duplicate_payment", n=1, start=0.9):
    """n strong leads of one finder at distinct suppliers (each the top of its finder when n <= 10)."""
    return [lead(f"{pattern}-{i}", pattern, [f"ZZ-{pattern[:3]}-{i}"], round(start - i * 0.001, 4),
                 f"Strong Co {i} (supplier-9{i:02d})") for i in range(n)]


def test_two_weak_signals_coinciding_on_an_entry_are_a_t1_request():
    leads = [flagged(lead("fast-X", "fast_payment", ["AP-50", "CD-50", "AP-51", "CD-51"], 0.31, SUP_X),
                     {"AP-50": "paid in 1 day", "AP-51": "paid in 2 days"}),
             lead("band-X", "manual_approval_band", ["AP-50"], 0.2, SUP_X),
             *strong_pool("fast_payment", 1), *strong_pool("manual_approval_band", 1)]
    chosen = plan(leads, [], FakeGateway(), 10)
    assert (chosen[0].entry_id, chosen[0].tier) == ("AP-50", "T1")
    assert {s["finder"] for s in chosen[0].justification["signals"]} == {"fast_payment", "manual_approval_band"}


def test_the_same_two_signals_on_different_entries_are_no_intersection():
    leads = [flagged(lead("fast-X", "fast_payment", ["AP-50", "CD-50"], 0.31, SUP_X), {"AP-50": "paid in 1 day"}),
             lead("band-X", "manual_approval_band", ["AP-52"], 0.2, SUP_X),
             *strong_pool("fast_payment", 1), *strong_pool("manual_approval_band", 1)]
    chosen = [c.entry_id for c in plan(leads, [], FakeGateway(), 10)]
    assert not {"AP-50", "CD-50", "AP-52"} & set(chosen)  # at most T2, and both are weak: not bought


def test_a_per_entry_flag_below_a_finders_significance_joins_an_intersection():
    leads = [flagged(lead("fast-X", "fast_payment", ["AP-50", "CD-50"], 0.31, SUP_X), {"AP-50": "paid in 1 day"})]
    signals = Signals(entry_flags=[{"entry_id": "AP-50", "finder": "manual_approval_band", "target": SUP_X,
                                    "reason": "approved by p-010 in a band the system approves"}])
    assert next_request(leads, [], FakeGateway()) is None
    choice = next_request(leads, [], FakeGateway(), signals=signals)
    assert (choice.entry_id, choice.tier) == ("AP-50", "T1")


def test_t1_ranks_targets_by_how_many_flagged_entries_coincide():
    one_of_three = [flagged(lead("fast-Y", "fast_payment", ["AP-60", "AP-61", "AP-62"], 0.3, SUP_Y),
                            {"AP-60": "fast", "AP-61": "fast", "AP-62": "fast"}),
                    lead("band-Y", "manual_approval_band", ["AP-60", "AP-63", "AP-64"], 0.3, SUP_Y)]
    three_of_three = [flagged(lead("fast-X", "fast_payment", ["AP-50", "AP-51", "AP-52", "AP-53"], 0.2, SUP_X),
                              {e: "fast" for e in ("AP-50", "AP-51", "AP-52", "AP-53")}),
                      lead("band-X", "manual_approval_band", ["AP-50", "AP-51", "AP-52"], 0.2, SUP_X)]
    chosen = plan(one_of_three + three_of_three, [], FakeGateway(), 10)
    assert [c.tier for c in chosen] == ["T1", "T1"]
    assert chosen[0].entry_id in {"AP-50", "AP-51", "AP-52"} and chosen[1].entry_id == "AP-60"
    assert len([c for c in chosen if c.entry_id.startswith("AP-5")]) == 1  # one entry per target


def test_nothing_below_t2_is_bought_without_a_second_signal_and_skipped_says_why():
    weak = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], 0.45 - i * 0.01, f"Sup {i} (supplier-{i:03d})")
            for i in range(12)]
    assert plan(weak, [], FakeGateway(), 10) == []
    rows = skipped(weak, [], FakeGateway())
    assert len(rows) == 12 and all("weak single signal" in r["reason"] for r in rows)
    assert "stopped" in why_stopped(weak, [], FakeGateway())


def test_t2_is_the_top_decile_of_its_own_finder_above_the_floor():
    pool = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], round(0.95 - i * 0.02, 3), f"Sup {i} (supplier-{i:03d})")
            for i in range(20)]  # all above the floor; only the top two of twenty are strong
    chosen = plan(pool, [], FakeGateway(), 10)
    assert [c.entry_id for c in chosen] == ["AP-0", "AP-1"] and {c.tier for c in chosen} == {"T2"}


def test_one_finder_cannot_fill_a_batch():
    fast = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], round(0.99 - i * 0.01, 3), f"Sup {i} (supplier-{i:03d})")
            for i in range(40)]  # four strong
    dup = strong_pool("duplicate_payment", 1, 0.6)
    picked = batch(fast + dup, [], FakeGateway(), 4)
    assert sum(1 for c in picked if c.lead_ids[0].startswith("fast")) == 2  # per_finder(4) == 2
    assert any(c.lead_ids[0].startswith("duplicate") for c in picked)
    assert len(picked) == 3  # the batch stays short rather than take a third of the same finder
    assert [c.entry_id for c in plan(fast + dup, [], FakeGateway(), 10, batch_size=4)][:3] == \
        [c.entry_id for c in picked]


def _payee_case(leads, held_kinds_subject_has_payee=True):
    h = hyp_of(leads, "self-L")
    c = CaseFile(person_id="p-031", hypothesis_id=h.hypothesis_id, lead_id="self-L", hypothesis=h, status="open",
                 person_name="Tamsin R. Vale",
                 roles=[Role(role="preparer", strength="ledger", entry_ids=["WR-10"]),
                        Role(role="approver", strength="ledger", entry_ids=["WR-10"])])
    return c


def test_the_l1_link_requests_the_actors_earliest_pay_entry_after_a_payee_entry_is_held():
    leads = [lead("self-L", "self_approval", ["WR-10", "WR-11"], 0.4, "Pellam Advisory", candidates=("p-031",))]
    leads[0].subject = "Pellam Advisory"
    c = _payee_case(leads)
    key = "Pellam Advisory"  # the counterparty's file
    signals = Signals(entry_family={"PR-12": "Payroll", "PR-01": "Payroll", "EC-05": "Expense Claims"},
                      entry_date={"PR-12": "2025-12-26", "PR-01": "2025-01-27", "EC-05": "2025-01-05"},
                      family_kinds={"Payroll": ["payslip", "personnel_file", "bank_change_history"],
                                    "Expense Claims": ["claim_form", "expense_receipt"]},
                      learned_families=["Payroll"])
    entries = staff_entries({"p-031": ["PR-12", "PR-01", "EC-05"]})  # newest first, as the ledger lists them
    held = FakeGateway({"WR-10"})
    choice = next_request(leads, [c], held, held_kinds={key: {"payee_setup", "account_holder"}},
                          person_entries=entries, signals=signals)
    assert (choice.entry_id, choice.tier) == ("PR-01", "T3")
    assert choice.gap_key == "document|bank_change_history|p-031"
    assert {"element": "benefit", "hypothesis_id": c.hypothesis_id} in [
        {k: v for k, v in s.items() if k != "by"} for s in choice.justification["settles"]]
    assert not INTERNAL.search(choice.reason), choice.reason
    # once the person's own file is held (bank history AND personnel file: either alone does not settle it - task 39
    # review neon 4), or while no payee account is on file, there is no link to check
    assert next_request(leads, [c], held, held_kinds={key: {"payee_setup"}, "person:p-031": {
        "personnel_file", "bank_change_history"}}, person_entries=entries, signals=signals) is None
    assert next_request(leads, [c], held, held_kinds={key: {"wire_instruction"}}, person_entries=entries,
                        signals=signals) is None


def test_a_document_request_on_a_case_with_nothing_established_is_no_reason(leads):
    cases = [requesting(leads, "split-C", requests=[PF], standing=False)]
    chosen = plan(leads, cases, FakeGateway(), 10, person_entries=staff_entries({"p-077": ["PR-77"]}))
    assert "PR-77" not in {c.entry_id for c in chosen}


def test_a_party_document_request_asks_an_entry_of_the_party(leads):
    req = {"kind": "registry_extract", "subject_person": "", "subject_party": "Alder Freight Co",
           "reason": "the payee's registered address decides"}
    cases = [requesting(leads, "dup-A", requests=[req])]
    chosen = plan(leads, cases, FakeGateway({"AP-1", "AP-2"}), 10)
    gap = next(c for c in chosen if c.tier == "T3")
    assert gap.entry_id in {"CD-1", "CD-2", "AP-9", "CD-9"} and gap.gap_key.startswith("document|registry_extract|party:")
    assert "registry extract" in gap.reason


def test_an_approver_named_by_a_finder_does_not_merge_two_suppliers():
    a = lead("band-A", "manual_approval_band", ["AP-71"], 0.9, SUP_X)
    b = lead("band-B", "manual_approval_band", ["AP-72"], 0.8, SUP_Y)
    a.subject = b.subject = "approver p-050"
    pool = [a, b] + [lead(f"band-{i}", "manual_approval_band", [f"AP-8{i}"], 0.1, f"S {i} (supplier-8{i:02d})")
                     for i in range(18)]  # twenty leads: the top two are strong
    assert [c.entry_id for c in plan(pool, [], FakeGateway({"AP-71"}), 10)] == ["AP-72"]


def test_the_entry_whose_family_returns_most_of_the_needed_paperwork_is_chosen():
    lead_obj = lead("dup-Q", "duplicate_payment", ["CD-90", "AP-90"], 0.8, SUP_X, request="CD-90",
                    kinds=("supplier_invoice", "purchase_order", "payment_confirmation"))
    signals = Signals(entry_family={"CD-90": "Cash Disbursements", "AP-90": "Accounts Payable"},
                      family_kinds={"Cash Disbursements": ["payment_confirmation"],
                                    "Accounts Payable": ["supplier_invoice", "purchase_order", "payment_confirmation"]},
                      learned_families=["Accounts Payable", "Cash Disbursements"])
    assert next_request([lead_obj], [], FakeGateway()).entry_id == "CD-90"  # nothing learned: the finder's order
    choice = next_request([lead_obj], [], FakeGateway(), signals=signals)
    assert choice.entry_id == "AP-90"
    assert choice.expected_document_kinds == ["supplier_invoice", "purchase_order", "payment_confirmation"]


SWEEP = [{"name": "Corlan Partners", "payments": 3, "total": 9000.0, "preparers": [], "first_entry_id": "WR-21",
          "entry_ids": ["WR-21", "WR-22", "WR-23"], "sources": ["General"], "lookalike": None, "person_prepared": False},
         {"name": "Brask Studio", "payments": 2, "total": 4000.0, "preparers": ["p-020"], "first_entry_id": "WR-31",
          "entry_ids": ["WR-31", "WR-32"], "sources": ["General"], "lookalike": None, "person_prepared": True},
         {"name": "City Water Board", "payments": 12, "total": 50000.0, "preparers": [], "first_entry_id": "WR-41",
          "entry_ids": ["WR-41"], "sources": ["General"], "lookalike": "a utility", "person_prepared": False}]


def test_the_payee_sweep_is_bought_only_within_its_budget():
    assert plan([], [], FakeGateway(), 10, signals=Signals(sweep=SWEEP)) == []
    one = plan([], [], FakeGateway(), 10, signals=Signals(sweep=SWEEP, sweep_budget=1))
    assert [(c.entry_id, c.tier) for c in one] == [("WR-31", "T4")]  # person-prepared first, one entry per payee
    both = plan([], [], FakeGateway(), 10, signals=Signals(sweep=SWEEP, sweep_budget=5))
    assert [c.entry_id for c in both] == ["WR-31", "WR-21"]  # the look-alike is never swept
    rows = skipped([], [], FakeGateway(), signals=Signals(sweep=SWEEP))
    assert [r["target"] for r in rows] == ["Corlan Partners", "Brask Studio"]


def test_every_planned_request_has_a_justification(leads):
    gap = "knowledge: correspondence for AP-1, CD-1 (was Ann told of the discrepancy?)"
    cases = [case(leads, "dup-A", status="strong_candidate", gaps=[gap], name="Ann Q. Clerk")]
    extra = [flagged(lead("fast-X", "fast_payment", ["AP-50"], 0.2, SUP_X), {"AP-50": "fast"}),
             lead("band-X", "manual_approval_band", ["AP-50"], 0.2, SUP_X)]
    chosen = plan(leads + extra, cases, FakeGateway({"AP-1"}), 20, signals=Signals(sweep=SWEEP, sweep_budget=1))
    assert {c.tier for c in chosen} == {"T1", "T2", "T3", "T4"}
    for c in chosen:
        j = c.justification
        assert j["tier"] == c.tier and j["target"] and j["signals"] and j["expected_document_kinds"], j
        assert j["settles"] and all(s["element"] in ("contradiction", "benefit", "knowledge") and s["hypothesis_id"]
                                    for s in j["settles"]), j
    assert [r["units"] for r in budget(chosen)] == [sum(1 for c in chosen if c.tier == t) for t in
                                                    ("T1", "T2", "T3", "T4")]


def test_a_t1_entry_follows_the_finders_own_order_on_ties():
    wires = ["WR-03", "WR-09", "WR-05"]
    leads = [lead("self-W", "self_approval", wires, 0.6, "Ferrow Counsel", request="WR-09"),
             lead("unreg-W", "unregistered_payee", wires, 0.55, "Ferrow Counsel", request="WR-09")]
    assert leads[0].entry_ids[0] == "WR-03"  # the helper keeps the given order; the request entry is named apart
    leads[0].entry_ids = ["WR-09", "WR-03", "WR-05"]
    choice = next_request(leads, [], FakeGateway())
    assert (choice.entry_id, choice.tier) == ("WR-09", "T1")


def test_a_finder_with_few_leads_is_not_held_to_its_own_decile_alone():
    fast = [lead(f"fast-{i}", "fast_payment", [f"AP-{i}"], round(0.62 - i * 0.002, 4), f"Sup {i} (supplier-{i:03d})")
            for i in range(30)]
    dup = [lead(f"dup-{i}", "duplicate_payment", [f"DP-{i}"], s, f"Dup {i} (supplier-5{i:02d})")
           for i, s in enumerate([0.9, 0.85, 0.4])]
    chosen = [c.entry_id for c in plan(fast + dup, [], FakeGateway(), 20)]
    assert "DP-1" in chosen  # second of three duplicates, but in the top decile of the whole run
    assert "DP-2" not in chosen and chosen.count("AP-0") == 1
    assert [e for e in chosen if e.startswith("AP-")] == ["AP-0", "AP-1", "AP-2"]  # fast: its own top three of 30
