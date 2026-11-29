"""Task 77: route A with a routing contradiction by the person's own act and knowledge by its repetition, but no own
benefit, is a strong candidate for a human (never ready). Invented names only; no network."""

import re

import pytest

import test_accuse as ta
from auditclue import accuse, gate
from auditclue.cases import CaseFile, Hypothesis, LeadRef
from auditclue.roles import Role

PAY1, PAY2, PAY3 = "AP-0101", "AP-0102", "AP-0103"
HOLDER = "Dara P. Fenmoor"
REASON = "The supplier contacts confirmed in writing that none of them ever gave this account for their invoices."


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


def routed_case(roles=("changed_master_data",), knowledge="repetition", check="payee_account_held_by_other"):
    facts = [
        ta.fact("doc-ch1", "entry_change_history", "changed_by", [PAY1, PAY2, PAY3], ta.CULPRIT, value="bank_account",
                name="Lior S. Benwick", quote="2025-05-07 | Lior S. Benwick (p-90001) | supplier-00001 | bank_account"),
        ta.fact("doc-py1", "payment_run", "payee_account", [PAY1, PAY2, PAY3], label="Paid to account",
                value="ACCT-777", quote="Paid to account: ACCT-777"),
        ta.fact("doc-ah", "account_holder", "account_holder", [PAY1, PAY2, PAY3], counterparty="ACCT-777", name=HOLDER,
                quote=f"Account holder: {HOLDER}"),
    ]
    ids = [f.fact_id for f in facts]
    docs = ["doc-ch1", "doc-py1", "doc-ah"]
    hyp = Hypothesis(hypothesis_id="H-route", subject_id="supplier-00001", subject_kind="supplier",
                     scheme="duplicate_payments", lead_ids=["crosscheck:y"], entry_ids=[PAY1, PAY2, PAY3],
                     leads=[LeadRef(lead_id="crosscheck:y", pattern=f"crosscheck:{check}", strength=0.9,
                                    entry_ids=[PAY1, PAY2, PAY3])],
                     candidate_person_ids=[ta.CULPRIT])
    comps = [ta.comp("contradiction", f"Account ACCT-777 is paid for three suppliers, but the bank details on file "
                     f"name {HOLDER} (a name not on the staff list) as the account holder", ids, docs,
                     [PAY1, PAY2, PAY3], route=check)]
    if knowledge:
        comps.append(ta.comp("knowledge", f"the same material contradiction ({check}) by Lior S. Benwick's own act 3 "
                             f"times, on distinct documents (3 scheme entries)", ids, docs, [PAY1, PAY2, PAY3],
                             route=knowledge))
    case = CaseFile(person_id=ta.CULPRIT, hypothesis_id="H-route", lead_id="crosscheck:y", hypothesis=hyp,
                    status="open", components=comps, person_name="Lior S. Benwick", title="Accounts payable specialist",
                    received=docs)
    case.component_facts = facts
    case.roles = [Role(role=r, strength="strong", entry_ids=[PAY1]) for r in roles]
    case.scheme_entry_reasons = {e: "payment_run doc-py1 pays ACCT-777" for e in (PAY1, PAY2, PAY3)}
    return case, facts


def test_own_act_knowledge_no_benefit_is_strong_candidate():
    case, _ = routed_case()
    gate.refresh(case)
    assert case.status == "strong_candidate"
    notes = [c for c in case.open_checks if c.startswith(gate.NO_BENEFIT_CHECK)]
    assert len(notes) == 1 and HOLDER in notes[0] and "not on the staff list" in notes[0]
    assert "a human must decide" in notes[0] and "own benefit" in notes[0]
    gate.refresh(case)  # idempotent: the note is not duplicated
    assert len([c for c in case.open_checks if c.startswith(gate.NO_BENEFIT_CHECK)]) == 1


def test_preparer_only_stays_open():
    case, _ = routed_case(roles=("preparer",))
    gate.refresh(case)
    assert case.status == "open"
    assert not [c for c in case.open_checks if c.startswith(gate.NO_BENEFIT_CHECK)]


def test_approver_only_with_control_violation_stays_open():
    case, _ = routed_case(roles=("approver",))
    case.hypothesis.scheme = "approval_over_limit"
    assert case.hypothesis.control_violation
    gate.refresh(case)
    assert case.status == "open"


def test_without_knowledge_stays_open():
    case, _ = routed_case(knowledge=None)
    gate.refresh(case)
    assert case.status == "open"


def test_knowledge_not_from_own_repeated_act_stays_open():
    case, _ = routed_case(knowledge="told_or_asserted")
    gate.refresh(case)
    assert case.status == "open"


def test_not_a_routing_contradiction_stays_open():
    case, _ = routed_case(check="three_way_match_failure")
    gate.refresh(case)
    assert case.status == "open"


def test_ready_path_unchanged():
    case, _, _ = ta.ghost_case(status="open")
    gate.refresh(case)
    assert case.status == "ready"
    assert not [c for c in case.open_checks if c.startswith(gate.NO_BENEFIT_CHECK)]


def test_promotable_and_text_claims_no_benefit():
    case, facts = routed_case()
    gate.refresh(case)
    assert accuse.promotion_refusals(case, ta.people()) == []
    checks = accuse.promotion_checks(case)
    assert any(c.startswith(gate.NO_BENEFIT_CHECK) for c in checks)  # the reviewer must acknowledge it
    promo = accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                             case_fingerprint=accuse.case_fingerprint(case), promoted_by="Avery Q. Ledgerwood",
                             reason=REASON, acknowledged_checks=checks, at="2026-11-29T09:00:00Z")
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promo}, ta.people()) is promo
    text = accuse.write_reasoning(case, ta.people(), facts=facts, ledger=accuse.ListLedger([]), promotion=promo)
    assert text.endswith(accuse.own_words(REASON))
    body = text[: -len(accuse.own_words(REASON))]
    assert not re.search(r"household|own account|own payroll|their own|home address|benefit(ed|s)? from", body,
                         re.IGNORECASE), body
    assert "do not by themselves establish a personal gain for Lior S. Benwick" in body
