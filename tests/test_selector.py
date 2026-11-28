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
    gateway = FakeGateway({"AP-1"})
    gap = "knowledge: correspondence for AP-1, CD-1, CD-2 (was Ann told of the discrepancy?)"
    cases = [case(leads, "dup-A", status="strong_candidate", gaps=[gap], name="Ann Q. Clerk")]
    choice = next_request(leads, cases, gateway)
    assert choice.entry_id == "CD-1"
    assert choice.hypothesis_id == hyp_of(leads, "dup-A").hypothesis_id


def test_a_strong_candidate_gap_outranks_a_fresh_hypothesis(leads):
    strong = [lead("claim-X", "expense_claims", ["EX-1", "EX-2"], 0.1, candidates=("p-009",))] + leads
    gateway = FakeGateway({"EX-1"})
    gap = "knowledge: correspondence for EX-1 (was Ivo told?), or other entries of the same kind"
    cases = [case(strong, "claim-X", person="p-009", status="strong_candidate", gaps=[gap], name="Ivo Z. Claim")]
    choice = next_request(strong, cases, gateway)
    assert choice.entry_id == "EX-2"  # weak lead, but finishing a case beats starting one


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
    assert chosen == ["AP-1", "AP-2", "AP-5"]  # one per supplier, then nothing without a gap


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
    gateway = FakeGateway({"AP-1"})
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
              lead("fast-B", "fast_payment", ["AP-2"], 0.4, SUP_B)]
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


def requesting(leads, lead_id, person="p-001", requests=(), status="open", name="Ann Q. Clerk"):
    c = case(leads, lead_id, person=person, status=status, name=name)
    c.document_requests = [dict(r) for r in requests]
    return c


PF = {"kind": "personnel_file", "subject_person": "p-077", "reason": "rule out a household link"}


def test_a_document_request_maps_to_the_persons_own_entry_and_outranks_new_leads(leads):
    cases = [requesting(leads, "split-C", requests=[PF])]
    choice = next_request(leads, cases, FakeGateway(), person_entries=staff_entries({"p-077": ["PR-77"]}))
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
    first = next_request(leads, cases, FakeGateway({"AP-1"}))
    assert first.finishing
    later = next_request(leads, cases, FakeGateway({"AP-1", first.entry_id}), parked={first.gap_key: 2})
    assert not later.finishing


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
