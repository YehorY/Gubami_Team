"""Task 21 case-file hygiene: no empty open case files for weak hypotheses; every decided result stays the same."""

import httpx

from test_loop import CLAIM_LEAD, SETTINGS, FakeLlm, FakePbc, mini  # noqa: F401 - the fixture
from auditclue.cases import STRONG_FLOOR, build_cases, finder_thresholds, strong_leads
from auditclue.loop import Investigation
from auditclue.models import Lead


def _inv(db, pbc, prune):
    return Investigation("practice", SETTINGS, unit_cap=20, db=db, transport=httpx.MockTransport(pbc.handler),
                         extra_leads=[CLAIM_LEAD], llm=FakeLlm(), batch=3, prune_cases=prune)


def _decided(cases):
    return sorted((c.person_id, c.hypothesis_id, c.status) for c in cases if c.status != "open")


def test_pruning_keeps_every_decided_case_and_counts_what_it_skips(mini):  # noqa: F811
    db, root = mini
    pbc = FakePbc()
    full, pruned = _inv(db, pbc, False), _inv(db, pbc, True)
    full.prepare()
    pruned.prepare()
    assert len(pruned.cases) < len(full.cases)
    assert any("not built" in n for n in pruned.case_notes)
    assert _decided(pruned.cases) == _decided(full.cases)
    strong = set(strong_leads(pruned.leads))
    for c in full.cases:  # what was dropped: open, empty, weak
        if (c.person_id, c.hypothesis_id) not in {(x.person_id, x.hypothesis_id) for x in pruned.cases}:
            assert c.status == "open" and not c.components and not c.document_requests
            assert not any(r.lead_id in strong for r in c.hypothesis.leads)
    pruned.step()  # the claim's documents arrive: the ready case is the same whether or not empty files are built
    full.facts, full.mismatches = pruned.facts, pruned.mismatches
    full.cases = full._build()
    assert _decided(pruned._build()) == _decided(full.cases)
    assert any(c.status == "ready" for c in pruned.cases)


def test_build_cases_does_not_prune_unless_asked(mini):  # noqa: F811
    db, root = mini
    inv = _inv(db, FakePbc(), False)
    inv.prepare()
    again = build_cases(inv.leads, inv.facts, inv.people, entry_people=inv.entry_people)
    assert len(again) == len(inv.cases)


def _lead(i, pattern, strength):
    return Lead(lead_id=f"{pattern}-{i}", pattern=pattern, entry_ids=[f"E-{pattern}-{i}"], counterparties=[],
                candidate_person_ids=[], proving_document_kinds=[], strength=strength, innocent_checks=[], summary="t")


def test_thresholds_come_from_the_runs_own_leads():
    leads = [_lead(i, "fast_payment", round(0.9 - i * 0.01, 3)) for i in range(20)] + \
        [_lead(0, "crosscheck:claim_above_receipt", 0.99)]
    assert finder_thresholds(leads) == {"fast_payment": 0.89}  # top two of twenty; cross-checks are not finders
    assert sorted(strong_leads(leads)) == ["fast_payment-0", "fast_payment-1"]
    weak = [_lead(i, "fast_payment", 0.4) for i in range(3)]
    assert strong_leads(weak) == {} and finder_thresholds(weak)["fast_payment"] == STRONG_FLOOR
