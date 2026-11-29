"""Task 49: the remaining gate and accomplice gaps (outside owner on a round trip, no-cash counters, household ownership,
the delegation ruling, the instruction grammar). All names, accounts and addresses are invented."""

import pytest

from auditclue.cases import CaseFile, EntryPeople, Hypothesis
from auditclue.gate import AccountIndex, HypContext, MismatchRef, assess, components
from auditclue.gate_counters import counters
from test_cases import (
    GLACCT, W1, WIRE_PAYEE, l1_facts, lf, name17, personnel, run17, staff17, statuses,
)

OUTSIDER = "Corin T. Vasquell"
CUSTOMER = "Kestrel Media Partners Inc"


def _ctx(facts, people=None, mismatches=(), entry_people=None):
    people = people or staff17()
    idx = AccountIndex(facts, people)
    ms = [MismatchRef.of(m) for m in mismatches]
    return HypContext(related=facts, facts={f.fact_id: f for f in facts}, mismatches=ms, all_mismatches=ms,
                      people=people, entry_people=entry_people or {}, repetition={}, motive_ids=set(), index=idx,
                      ledger_rows=[], motives=[], motive_links=[])


def _case(scheme="fast_payment", subject=WIRE_PAYEE, pid=GLACCT):
    hyp = Hypothesis(hypothesis_id="H-49", subject_id="", subject_kind="supplier", scheme=scheme, subject_name=subject,
                     lead_ids=[], entry_ids=[W1])
    return CaseFile(person_id=pid, hypothesis_id="H-49", lead_id="", hypothesis=hyp, person_name=name17(pid))


def _registry(party, doc, name=OUTSIDER, value="100 percent", kind="owner_of", entries=(W1,)):
    return lf(doc, "registry_extract", kind, "Name", name=name, cp=party, value=value, entries=entries)


def _vendor_and_customer(shared_account: bool):
    """The vendor is owned by an outsider; the same outsider owns a customer. With `shared_account` the customer's
    receipts come from the vendor's own account (the round trip)."""
    facts = [_registry(WIRE_PAYEE, "d49-reg-v"), _registry(CUSTOMER, "d49-reg-c", entries=("GJ-9-4901",)),
             lf("d49-vm", "vendor_master", "bank_account", "Remittance account", cp=WIRE_PAYEE, value="ACCT-949000000001")]
    facts += [lf("d49-ra", "receipt_advice", "payer", "Payer", name=CUSTOMER, cp="RCPT-49", entries=("GJ-9-4901",)),
              lf("d49-ra", "receipt_advice", "bank_account", "Payer account", cp="RCPT-49", entries=("GJ-9-4901",),
                 value="ACCT-949000000001" if shared_account else "ACCT-949000000077")]
    return facts


def _outside(case, ctx):
    return [c for c in counters(case, ctx) if c.kind == "outside_owner"]


# ---------------------------------------------------------------- item 1: the outside owner on a round trip


def test_an_outside_owner_who_also_owns_the_customer_paying_from_the_vendors_account_never_clears():
    facts = _vendor_and_customer(shared_account=True)
    assert not _outside(_case(), _ctx(facts))


def test_an_outside_owner_of_two_parties_with_no_money_between_them_still_clears():
    facts = _vendor_and_customer(shared_account=False)
    found = _outside(_case(), _ctx(facts))
    assert found and found[0].clears


def test_a_cross_check_naming_the_vendor_and_the_outsiders_customer_also_stops_the_clearance():
    facts = _vendor_and_customer(shared_account=False)
    m = MismatchRef(check="payee_account_held_by_other", entry_ids=[W1], names=[CUSTOMER, WIRE_PAYEE],
                    description=f"Account on file for {CUSTOMER}, but the bank details name {WIRE_PAYEE}")
    assert not _outside(_case(), _ctx(facts, mismatches=[m]))


@pytest.mark.parametrize("scheme", ["self_funded_customer", "manual_topside", "revenue_before_delivery"])
def test_no_ownership_or_authority_explanation_is_raised_on_a_scheme_where_nobody_takes_money(scheme):
    facts = _vendor_and_customer(shared_account=False)
    delegation = {"from": "Bram C. Ottley (p-90076)", "to": f"{name17(GLACCT)} ({GLACCT})", "valid_from": "2025-01-01",
                  "valid_to": "2025-12-31", "scope": "journals"}
    case = _case(scheme=scheme)
    from auditclue.roles import Role

    case.roles = [Role(role="approver", strength="medium", entry_ids=[W1]), Role(role="preparer", strength="weak",
                                                                                  entry_ids=[W1])]
    ctx = _ctx(facts, people=staff17(delegations=[delegation]),
               entry_people={W1: EntryPeople(GLACCT, GLACCT, "2025-04-02")})
    kinds = {c.kind for c in counters(case, ctx)}
    assert not kinds & {"outside_owner", "delegation", "declared_interest", "household"}
    # the same on a cash scheme still raises both (the honest twin of the rule)
    cash = _case(scheme="self_approval")
    cash.roles = case.roles
    assert {"outside_owner", "delegation"} <= {c.kind for c in counters(cash, ctx)}


# ---------------------------------------------------------------- item 6: the delegation ruling


def test_a_delegation_still_clears_a_self_approval_with_no_benefit_to_the_approver():
    from test_cases import test_decoy_self_approval_under_a_delegation_is_cleared

    test_decoy_self_approval_under_a_delegation_is_cleared()  # the control finding: cleared, delegation counter


def test_a_delegation_never_clears_or_holds_a_case_whose_benefit_is_the_approvers_own_account():
    delegation = {"from": "Bram C. Ottley (p-90076)", "to": f"{name17(GLACCT)} ({GLACCT})",
                  "valid_from": "2025-03-25", "valid_to": "2025-04-10", "scope": "payments"}
    cases = run17(l1_facts(), people=staff17(delegations=[delegation]))
    assert statuses(cases, GLACCT) == {"ready"}
    assert not [c for x in cases for c in x.counter if c.kind == "delegation"]


# ---------------------------------------------------------------- review 2 #1: household ownership


def _household(relationship="spouse", contact_home="5 Canal Row; Portwick", kind="owner_of", value="40 percent",
               owner=None, registry_address=None):
    owner = owner or "Ilka R. Brannigan"
    facts = personnel(GLACCT, home="5 Canal Row; Portwick")
    facts.append(lf(f"d17-pf-{GLACCT}", "personnel_file", "household_contact", "Contact", name=owner, entries=("GJ-9-1702",),
                    cp=GLACCT, value=relationship,
                    details={"Contact": owner, "Relationship": relationship, "Address": contact_home}))
    reg = lf("d49-reg", "registry_extract", kind, "Name", name=owner, cp=WIRE_PAYEE, value=value,
             details={"Name": owner, **({"Address": registry_address} if registry_address else {})})
    return facts + [reg]


def _benefit(facts, people=None):
    case = _case()
    found, _, _ = components(case, _ctx(facts, people))
    return [c.route for c in found if c.name == "own_benefit"]


def test_a_spouse_who_owns_the_payee_is_household_ownership():
    assert _benefit(_household()) == ["household_ownership"]


@pytest.mark.parametrize("variant", ["emergency_contact_elsewhere", "friend", "relative_elsewhere", "officer",
                                     "director_row"])
def test_an_emergency_contact_a_relative_elsewhere_or_a_salaried_officer_is_no_ownership_benefit(variant):
    facts = {"emergency_contact_elsewhere": _household("emergency contact", contact_home="9 Mill Street; Dunholt"),
             "friend": _household("friend", contact_home="5 Canal Row; Portwick"),
             "relative_elsewhere": _household("brother", contact_home="9 Mill Street; Dunholt"),
             "officer": _household(value="finance director"),
             "director_row": _household(kind="director", value="director")}[variant]
    assert _benefit(facts) == []


def test_a_relative_at_the_persons_own_home_is_household():
    assert _benefit(_household("daughter")) == ["household_ownership"]


def test_an_owner_who_is_on_staff_is_their_own_benefit_not_the_household_members():
    assert _benefit(_household(owner=name17("p-90076"))) == []


def _assessed(facts):
    case = _case()
    return assess(case, _ctx(facts), {f.document_id for f in facts})


def test_a_household_owner_matched_by_name_only_is_held_as_same_name():
    case = _assessed(_household())
    assert any(c.kind == "same_name" and not c.clears for c in case.counter)


def test_a_household_owner_whose_registry_address_is_the_persons_home_is_confirmed():
    case = _assessed(_household(registry_address="5 Canal Row; Portwick"))
    assert not any(c.kind == "same_name" for c in case.counter)


# ---------------------------------------------------------------- review 2 #3: an HR action and pay into another's account


def test_an_approved_rehire_never_clears_pay_routed_to_the_clerks_spouse_outside_the_staff():
    from test_cases import AP17, TECH
    from test_review_fixes import _ghost_pay

    facts = [f.model_copy(update={"person_id": None, "resolution": None, "subject_name": "Ilka R. Brannigan"})
             if f.kind == "account_holder" else f for f in _ghost_pay(AP17)]
    facts += personnel(AP17, home="5 Canal Row; Portwick", contact=("Ilka R. Brannigan", "spouse"))
    facts += personnel(TECH, home="9 Other Street; Portwick", entry="GJ-9-4999")
    cases = run17(facts)
    assert "cleared" not in statuses(cases, AP17)
    assert not [c for x in cases if x.person_id == AP17 for c in x.counter if c.kind == "hr_action"]


def test_an_approved_rehire_into_a_joint_account_with_the_employees_partner_still_explains_it():
    from test_cases import AP17, TECH
    from test_review_fixes import _ghost_pay

    facts = [f.model_copy(update={"person_id": None, "resolution": None, "subject_name": "Rhea L. Brenning"})
             if f.kind == "account_holder" else f for f in _ghost_pay(TECH)]
    facts += personnel(TECH, home="9 Other Street; Portwick", entry="GJ-9-4999", contact=("Rhea L. Brenning", "spouse"))
    cases = run17(facts)
    assert any(c.kind == "hr_action" for x in cases for c in x.counter)



# ---------------------------------------------------------------- review 2 #4 (neon 2): unreadable registers


@pytest.mark.parametrize("register", ["disclosures", "delegations"])
def test_an_unreadable_register_does_not_hold_a_real_overclaim_whose_bundle_names_the_claimants_own_account(register):
    from test_cases import CLAIM, CLAIMANT, claim_case, claim_facts, correspondence, fact, of, run, staff
    from test_review_fixes import TOLD

    facts = claim_facts(claimed="72.79") + correspondence(TOLD, "The amounts are as submitted.")
    facts += [fact("d-claim", "claim_form", "payee_account", CLAIMANT, "Silas R. Vantor", (CLAIM,), "EC-1",
                   value="ACCT-904900000001"),
              fact("d-ah", "account_holder", "account_holder", CLAIMANT, "Silas R. Vantor", (CLAIM,),
                   "ACCT-904900000001")]
    cases = run(facts, [claim_case(facts, knowledge=True)], people=staff(**{register: [{"x": "bad"}]}))
    assert of(cases, CLAIMANT).status == "ready"
