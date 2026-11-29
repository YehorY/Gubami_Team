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


# ---------------------------------------------------------------- item 5: the preparer of an unsupported journal on instruction

from auditclue.cases import build_cases  # noqa: E402
from auditclue.crosschecks.base import Mismatch  # noqa: E402
from auditclue.facts import Fact  # noqa: E402
from auditclue.models import Person  # noqa: E402
from auditclue.people import PeopleGraph  # noqa: E402

CFO5, CTRL5, GL5, CLERK5 = "p-94901", "p-94902", "p-94903", "p-94904"
JOURNALS = ["GJ-9-4910", "GJ-9-4911", "GJ-9-4912"]


def _people5():
    return PeopleGraph([Person(person_id=CFO5, name="Ottilie V. Brandt", title="Chief financial officer"),
                        Person(person_id=CTRL5, name="Ruben K. Sallow", title="Controller", manager_id=CFO5),
                        Person(person_id=GL5, name="Inge P. Marwood", title="Assistant controller", manager_id=CTRL5),
                        Person(person_id=CLERK5, name="Teodor A. Fenn", title="GL clerk", manager_id=CTRL5)], [], [], [])


def _f(doc, kind, entry, person=None, name=None, quote="", details=None, date=None, cp=None, label=None):
    return Fact(document_id=doc, doc_kind="journal_voucher" if doc.startswith("d-jv") else "entry_correspondence",
                entry_ids=[entry], kind=kind, person_id=person, subject_name=name, resolution="id" if person else None,
                quote=quote or f"{kind} {name}", locator=f"{kind} {doc}", details=details or {}, date=date,
                counterparty=cp, label=label)


def _journals(preparer=GL5, instructed=True, unsupported=True):
    facts, people = [], _people5()
    for n, e in enumerate(JOURNALS):
        name = people.by_id(preparer).name
        facts += [_f(f"d-jv-{e}", "prepared_by", e, preparer, name, quote=f"Prepared by: {name} ({preparer})",
                     label="Prepared by"),
                  _f(f"d-jv-{e}", "approved_by", e, preparer, name, quote=f"Approved by: {name} ({preparer})",
                     label="Approved by")]
        if instructed:
            facts.append(_f(f"d-msg-{e}", "sent_message", e, CFO5, "Ottilie V. Brandt", date=f"2025-0{n + 3}-28",
                            quote=f"Close the gap: book {350 + n},000.00 against the allowance before the numbers go out.",
                            cp=f"{name} ({preparer})", details={"From": f"Ottilie V. Brandt ({CFO5})",
                                                               "To": f"{name} ({preparer})", "Subject": "The gap"}))
    mismatches = []
    if unsupported:
        vouchers = [f for f in facts if f.doc_kind == "journal_voucher" and f.kind == "prepared_by"]
        mismatches.append(Mismatch(
            check="topside_without_support", entry_ids=list(JOURNALS), document_ids=sorted({f.document_id for f in vouchers}),
            fact_ids=[f.fact_id for f in vouchers], persons=[preparer, CFO5],
            person_roles={preparer: ["prepared"], CFO5: ["instructed"]},
            description="A round manual journal raises profit at a period end with no support",
            severity_hint=0.7, severity_components={"contradiction": 0.7, "route": "statement"},
            person_components={p: {"contradiction": 0.7, "benefit": False, "knowledge": False} for p in (preparer, CFO5)}))
    ledger = {e: EntryPeople(preparer, preparer, f"2025-0{n + 3}-31") for n, e in enumerate(JOURNALS)}
    return build_cases([], facts, people, mismatches=mismatches, received={f.document_id for f in facts},
                       entry_people=ledger)


def _best(cases, pid):
    mine = [c for c in cases if c.person_id == pid]
    order = {"ready": 0, "strong_candidate": 1, "held": 2, "open": 3, "cleared": 4}
    return min(mine, key=lambda c: (order[c.status], c.hypothesis_id)) if mine else None


def test_the_instructing_superior_of_unsupported_journals_is_the_primary_and_the_preparer_their_accomplice():
    cases = _journals()
    cfo, gl = _best(cases, CFO5), _best(cases, GL5)
    assert cfo.status == "strong_candidate" and cfo.accomplice_of is None
    assert {(c.name, c.route) for c in cfo.components} >= {("decision", "own_act"), ("knowledge", "repetition")}
    assert gl.status == "strong_candidate"
    assert gl.accomplice_of and gl.accomplice_of["person_id"] == CFO5 and gl.accomplice_of["kind"] == "instructed_preparer"
    assert not [c for c in cases if c.status == "ready"]


def test_without_the_cross_checks_finding_nobody_is_raised_on_the_instruction_alone():
    cases = _journals(unsupported=False)
    assert not [c for c in cases if c.status in ("ready", "strong_candidate")]


def test_a_clerk_who_keyed_supported_journals_on_instruction_is_not_raised():
    cases = _journals(preparer=CLERK5, unsupported=False)
    assert not [c for c in cases if c.person_id == CLERK5 and c.status in ("ready", "strong_candidate")]


def test_repetition_knowledge_needs_one_own_act_per_entry_on_its_own_document():
    # a single message about all three journals is one act, not three
    cases = _journals()
    one = [c for c in cases if c.person_id == CFO5 and c.status == "strong_candidate"]
    assert one
    facts_docs = {d for c in one[0].components if c.route == "repetition" for d in c.document_ids}
    assert len(facts_docs) >= 3


# ---------------------------------------------------------------- item 4: a message's envelope is no change row


def test_a_message_with_from_and_to_is_never_a_change_row():
    from auditclue.gate import is_change_row

    msg = _f("d-msg-x", "sent_message", JOURNALS[0], CFO5, "Ottilie V. Brandt", quote="Book it.",
             details={"From": "Ottilie V. Brandt (p-94901)", "To": "Inge P. Marwood (p-94903)", "Subject": "x"})
    field = msg.model_copy(update={"kind": "field", "label": "Reference", "fact_id": ""})
    assert not is_change_row(msg) and not is_change_row(field)
    row = _f("d-ch", "changed_by", JOURNALS[0], GL5, "Inge P. Marwood",
             details={"Field": "remittance_account", "From": "ACCT-1", "To": "ACCT-2"})
    assert is_change_row(row)
    old_new = row.model_copy(update={"details": {"Old value": "ACCT-1", "New value": "ACCT-2"}, "fact_id": ""})
    assert is_change_row(old_new)


# ---------------------------------------------------------------- review 2 (accomplices): the paths that raised or cleared


def test_a_request_only_to_check_is_no_accomplice_message():
    from auditclue.accomplices import own_sentences

    f = Fact(document_id="d-c", doc_kind="entry_correspondence", kind="sent_message", person_id="p-1",
             subject_name="Tess A. Varden", details={"From": "Tess A. Varden"}, resolution="id",
             quote="Please check with the carrier where PO-5 from Ketterby is.", locator="m1")
    assert own_sentences(f) == []
    other = f.model_copy(update={"subject_name": None, "details": {"From": "Other Person (p-999)"},
                                 "quote": "I signed for the goods myself.", "fact_id": ""})
    assert own_sentences(other) == []  # an empty name never matches someone else's From


def test_two_unlogged_receipts_of_the_pair_are_no_peer_that_makes_an_unlogged_receipt_normal():
    from test_accomplices import MGR, RECV, build, of, scenario, verdicts

    facts = [f for f in scenario(second_supplier=True) if f.document_id not in ("d-po3", "d-gr3")]
    cases, _ = build(facts)
    assert verdicts(of(cases, MGR))[RECV]["classification"] == "accomplice_candidate"


def test_pruning_keeps_a_ledger_self_approved_payment_whose_held_documents_name_no_preparer():
    from auditclue.models import Lead
    from test_cases import payee_setup17, received, wire17

    lead = Lead(lead_id="sa-1", pattern="self_approval", entry_ids=[W1], counterparties=[WIRE_PAYEE],
                candidate_person_ids=[GLACCT], proving_document_kinds=[], strength=0.4, innocent_checks=[], summary="x")
    facts = [f for f in wire17() + payee_setup17() if f.kind not in ("prepared_by", "approved_by")]
    cases = build_cases([lead], facts, staff17(), received=received(facts), prune=True,
                        entry_people={W1: EntryPeople(GLACCT, GLACCT, "2025-04-02")})
    assert any(c.person_id == GLACCT for c in cases)
    # the honest twin: an entry prepared and approved by two people is still pruned when nothing else is there
    cases = build_cases([lead], facts, staff17(), received=received(facts), prune=True,
                        entry_people={W1: EntryPeople(GLACCT, "p-90076", "2025-04-02")})
    assert not cases


# ---------------------------------------------------------------- review 2 #5: one date precedence


@pytest.mark.parametrize("ledger", [False, True, None])
def test_dotted_dates_stay_day_first_whatever_the_ledgers_order(ledger):
    from datetime import date

    from auditclue import registers
    from auditclue.reader_common import normalise_date

    try:
        registers.use_ledger_order(ledger)
        assert registers.to_day("05.03.2025") == date(2025, 3, 5)
        assert normalise_date("05.03.2025") == "2025-03-05"
        slashed = date(2025, 3, 5) if ledger else date(2025, 5, 3)  # slashes: the ledger's order, else month first
        assert registers.to_day("05/03/2025") == slashed
        assert normalise_date("05/03/2025") == slashed.isoformat()
    finally:
        registers.use_ledger_order(None)



def _instructed_preparer(question: bool):
    """GL5 prepares three journals the CFO approves and instructed in writing; the cross-check finds them unsupported."""
    people, facts = _people5(), []
    for n, e in enumerate(JOURNALS):
        facts += [_f(f"d-jv-{e}", "prepared_by", e, GL5, "Inge P. Marwood", label="Prepared by"),
                  _f(f"d-jv-{e}", "approved_by", e, CFO5, "Ottilie V. Brandt", label="Approved by"),
                  _f(f"d-msg-{e}", "sent_message", e, CFO5, "Ottilie V. Brandt", date=f"2025-0{n + 3}-28",
                     quote=f"Book {350 + n},000.00 of line costs to prepaid capacity before the release.",
                     cp=f"Inge P. Marwood ({GL5})", details={"From": f"Ottilie V. Brandt ({CFO5})", "Subject": "Close"})]
        if question:
            facts.append(_f(f"d-re-{e}", "sent_message", e, GL5, "Inge P. Marwood", date=f"2025-0{n + 3}-29",
                            quote="Is there an invoice or an asset record behind this transfer? I cannot find one.",
                            cp=f"Ottilie V. Brandt ({CFO5})", details={"From": f"Inge P. Marwood ({GL5})"}))
    cited = [f for f in facts if f.kind == "prepared_by"]
    m = Mismatch(check="capitalised_by_journal", entry_ids=list(JOURNALS), document_ids=sorted({f.document_id for f in cited}),
                 fact_ids=[f.fact_id for f in cited], persons=[CFO5], person_roles={CFO5: ["instructed"]},
                 description="Costs moved to an asset by journal with no invoice or asset record", severity_hint=0.7,
                 severity_components={"contradiction": 0.7, "route": "statement"},
                 person_components={CFO5: {"contradiction": 0.7, "benefit": False, "knowledge": False}})
    ledger = {e: EntryPeople(GL5, CFO5, f"2025-0{n + 3}-31") for n, e in enumerate(JOURNALS)}
    return build_cases([], facts, people, mismatches=[m], received={f.document_id for f in facts}, entry_people=ledger)


def test_the_preparer_of_unsupported_journals_on_written_instruction_is_an_accomplice_candidate():
    cases = _instructed_preparer(question=False)
    cfo = _best(cases, CFO5)
    assert cfo.status == "strong_candidate"
    gl = _best(cases, GL5)
    assert gl is not None and gl.status == "strong_candidate" and gl.accomplice_of["kind"] == "instructed_preparer"
    assert gl.accomplice_of["person_id"] == CFO5


def test_a_preparer_who_asked_in_writing_for_the_support_before_booking_is_not_raised():
    cases = _instructed_preparer(question=True)
    assert _best(cases, CFO5).status == "strong_candidate"
    assert not [c for c in cases if c.person_id == GL5 and c.status in ("ready", "strong_candidate")]
