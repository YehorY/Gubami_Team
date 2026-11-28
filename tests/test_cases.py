"""Case files and the accusation gate.

The first tests reproduce the organisers' worked example (field guide) with invented names:
a department manager who requested, received and owns the supplier (ready), the accounts-payable
clerk whose name is on the ledger lines (the trap: not ready, with a not-to-blame sentence) and
an operator who declared an interest in the supplier (the innocent look-alike: cleared).
"""

import pytest
from pydantic import BaseModel

from auditclue.cases import (
    LEDGER_SIGNAL_MIN,
    EntryPeople,
    EvidenceItem,
    answer_counter,
    build_cases,
    counter_check,
    evidence_points,
    gate,
    group_leads,
)
from auditclue.facts import Fact
from auditclue.models import Lead, Person
from auditclue.people import PeopleGraph

MANAGER, CLERK, OPERATOR, APPROVER = "p-90001", "p-90002", "p-90003", "p-90004"
SUPPLIER = "Ketterby Bearings LLC"
SUPPLIER_ID = "supplier-90001"
INV, PAY = "GJ-9-0001", "GJ-9-0002"
OTHER_ENTRY = "GJ-9-0777"


def staff(disclosures=(), delegations=()):
    persons = [
        Person(person_id=MANAGER, name="Wren P. Halvard", title="Department manager"),
        Person(person_id=CLERK, name="Odo T. Marrick", title="Accounts payable specialist"),
        Person(person_id=OPERATOR, name="Ines B. Courtney", title="Machine operator"),
        Person(person_id=APPROVER, name="Basil K. Thorne", title="Finance manager"),
    ]
    return PeopleGraph(persons, list(disclosures), list(delegations), [])


OPERATOR_DISCLOSURE = {"filed_on": "2024-03-01", "employee": f"Ines B. Courtney ({OPERATOR})",
                       "supplier": SUPPLIER, "supplier_id": SUPPLIER_ID,
                       "nature": "ownership, family or signing interest in supplier"}


def lead(pattern="fast_payment", entries=(INV, PAY), strength=0.6, counterparties=None,
         candidates=(CLERK, OPERATOR), checks=("Contract grants shorter terms for this purchase.",),
         lead_id=None):
    return Lead(
        lead_id=lead_id or f"{pattern}-{'-'.join(entries)}", pattern=pattern, entry_ids=list(entries),
        counterparties=[f"{SUPPLIER} ({SUPPLIER_ID})"] if counterparties is None else counterparties,
        candidate_person_ids=list(candidates), proving_document_kinds=[], strength=strength,
        innocent_checks=list(checks), summary="test lead",
    )


def fact(doc, doc_kind, kind, person=None, name=None, entries=(INV,), counterparty=None, quote=None,
         locator=None, value=None, date=None, details=None, source="parser"):
    return Fact(
        document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, subject_name=name,
        person_id=person, resolution="id" if person else None, counterparty=counterparty, value=value,
        date=date, quote=quote or f"{kind} {name or person or ''}".strip(),
        locator=locator or f"{kind} {person or name}", details=details or {}, source=source,
    )


def owner(person=MANAGER, doc="d-reg", entries=(INV,), name="Wren P. Halvard"):
    return fact(doc, "registry_extract", "owner_of", person, name, entries, SUPPLIER,
                quote=f"{name} | 100 percent | 2019-04-02", value="100 percent")


def requester(person=MANAGER, doc="d-po", entries=(INV,)):
    return fact(doc, "purchase_order", "requested_by", person, "Wren P. Halvard", entries, "PO-1",
                quote="Requested by: Wren P. Halvard (p-90001)")


def field_guide_facts():
    return [
        requester(),
        fact("d-inv", "supplier_invoice", "payment_terms", counterparty="INV-1", value="30",
             quote="Terms: net 30 days"),
        fact("d-gr", "goods_receipt", "received_by", MANAGER, "Wren P. Halvard", counterparty="PO-1",
             quote="Accepted by: Wren P. Halvard (p-90001)"),
        fact("d-st", "stock_movements", "line", counterparty="MV-1", quote="MV-1 | PO-7 | bearings | 40",
             locator="row 1", details={"Movement": "MV-1", "Reference": "PO-7"}),
        owner(),
        fact("d-ch", "entry_change_history", "onboarded_by", MANAGER, "Wren P. Halvard",
             quote="Supplier onboarded by: Wren P. Halvard (p-90001)"),
        fact("d-cor", "entry_correspondence", "statement", MANAGER, "Wren P. Halvard", source="llm",
             quote="I signed for them myself. Please pay this one today.", locator="msg 1 body"),
        fact("d-apv", "ap_voucher", "prepared_by", CLERK, "Odo T. Marrick", entries=(INV, PAY),
             quote="Prepared by: Odo T. Marrick (p-90002)"),
    ]


LEDGER = {INV: EntryPeople(CLERK, APPROVER, "2025-02-13"), PAY: EntryPeople(CLERK, APPROVER, "2025-02-18")}


def received(facts):
    return {f.document_id for f in facts}


def cases_by_person(cases):
    return {c.person_id: c for c in cases}


def field_guide(**overrides):
    facts = overrides.pop("facts", field_guide_facts())
    people = overrides.pop("people", staff([OPERATOR_DISCLOSURE]))
    leads = overrides.pop("leads", [lead()])
    kwargs = {"received": received(facts), "entry_people": LEDGER} | overrides
    return cases_by_person(build_cases(leads, facts, people, **kwargs))


# ---------------------------------------------------------------- the worked example


def test_field_guide_manager_is_ready():
    case = field_guide()[MANAGER]

    ready, reasons = gate(case)

    assert ready, reasons
    assert case.status == "ready"
    names = {r.role for r in case.roles}
    assert {"requester", "receiver", "owner_or_director", "onboarder", "pressed_for_payment",
            "undeclared_interest"} <= names
    assert "interested_party" in case.contract_roles()
    receiver = next(r for r in case.roles if r.role == "receiver")
    assert receiver.strength == "strong"  # the stores log holds no entry for PO-1


def test_field_guide_clerk_is_the_trap():
    case = field_guide()[CLERK]

    ready, reasons = gate(case)

    assert not ready
    assert case.status == "open"
    assert any("preparer" in r for r in reasons)
    assert case.contract_roles() == ["preparer"]
    assert case.not_to_blame and "keyed 2 entries" in case.not_to_blame
    assert "Accounts payable specialist" in case.not_to_blame


def test_field_guide_operator_with_declared_interest_is_cleared():
    case = field_guide()[OPERATOR]

    assert case.status == "cleared"
    assert any(c.kind == "declared_interest" for c in case.counter)
    assert case.not_to_blame and "declared" in case.not_to_blame


def test_ready_case_evidence_carries_contract_fields():
    case = field_guide()[MANAGER]

    items = case.evidence()

    assert items and all(isinstance(i, EvidenceItem) for i in items)
    assert {i.kind for i in items} == {"supporting"}
    assert {"document", "history"} <= {i.source for i in items}
    assert all(i.level in (1, 2, 3, 4) for i in items)
    owner_item = next(i for i in items if i.ref.get("document_id") == "d-reg")
    assert owner_item.level == 3 and owner_item.ref["locator"]
    ledger_item = next(i for i in items if i.source == "history")
    assert ledger_item.level == 1 and ledger_item.ref["entry_ids"] == [INV, PAY]
    assert case.evidence_points() > 0


# ---------------------------------------------------------------- hypotheses


def test_group_leads_by_counterparty_and_pattern():
    a = lead(entries=(INV, PAY), lead_id="a")
    b = lead(entries=("GJ-9-0003", "GJ-9-0004"), lead_id="b")
    c = lead(pattern="duplicate_payment", lead_id="c")
    d = lead(counterparties=[], lead_id="d")
    e = lead(counterparties=[], lead_id="e")

    hyps = group_leads([a, b, c, d, e])

    assert len(hyps) == 4
    fast = next(h for h in hyps if h.lead_ids == ["a", "b"])
    assert fast.subject_id == SUPPLIER_ID and fast.subject_kind == "supplier"
    assert fast.scheme == "fast_payment"
    assert fast.entry_ids == [INV, PAY, "GJ-9-0003", "GJ-9-0004"]
    assert next(h for h in hyps if h.lead_ids == ["c"]).scheme == "duplicate_payments"
    loose = [h for h in hyps if h.lead_ids in (["d"], ["e"])]
    assert len(loose) == 2 and all(h.subject_kind == "unknown" for h in loose)


def test_case_carries_hypothesis_id():
    cases = build_cases([lead()], field_guide_facts(), staff(), received=received(field_guide_facts()))
    hyp = group_leads([lead()])[0]

    assert {c.hypothesis_id for c in cases} == {hyp.hypothesis_id}


# ---------------------------------------------------------------- gate rules


def test_rule_a_needs_a_strong_role():
    facts = [requester(), fact("d-ch", "entry_change_history", "onboarded_by", MANAGER, "Wren P. Halvard")]
    case = field_guide(facts=facts)[MANAGER]

    ready, reasons = gate(case)

    assert not ready
    assert any("strong role" in r for r in reasons)


def test_rule_a_needs_a_received_document():
    facts = [owner(), requester()]
    case = field_guide(facts=facts, received={"d-po"})[MANAGER]

    ready, reasons = gate(case)

    assert not ready
    assert any("PBC" in r for r in reasons)


def test_rule_a_unresolved_name_never_counts():
    unresolved = owner(person=None)  # same name, but the reader could not resolve it exactly
    facts = [unresolved, requester()]
    cases = field_guide(facts=facts)
    case = cases[MANAGER]

    assert not gate(case)[0]
    assert "owner_or_director" not in {r.role for r in case.roles}
    assert any("Wren P. Halvard" in g for g in case.gaps)


def test_rule_b_ledger_signal_confirms():
    facts = [owner()]
    weak = field_guide(facts=facts, leads=[lead(strength=LEDGER_SIGNAL_MIN - 0.01)])[MANAGER]
    strong = field_guide(facts=facts, leads=[lead(strength=LEDGER_SIGNAL_MIN)])[MANAGER]

    assert not gate(weak)[0]
    assert any("independent" in r for r in gate(weak)[1])
    assert gate(strong)[0]


def test_rule_b_other_document_kind_confirms():
    facts = [owner(), requester()]
    case = field_guide(facts=facts, leads=[lead(strength=0.1)])[MANAGER]

    assert gate(case)[0]


def test_rule_b_two_facts_from_one_document_are_one_source():
    director = fact("d-reg", "registry_extract", "director", MANAGER, "Wren P. Halvard", counterparty=SUPPLIER,
                    quote="Wren P. Halvard | director | 2019-04-02", locator="directors row 1")
    case = field_guide(facts=[owner(), director], leads=[lead(strength=0.1)])[MANAGER]

    ready, reasons = gate(case)

    assert not ready
    assert any("independent" in r for r in reasons)


def test_rule_c_unanswered_counter_blocks_until_an_auditor_answers():
    checks = ("Entry was reversed or corrected by a later journal.",)
    case = field_guide(facts=[owner(), requester()], leads=[lead(checks=checks)])[MANAGER]

    ready, reasons = gate(case)
    assert not ready and any("counter" in r for r in reasons)
    counter = next(c for c in case.counter if c.kind == "reversal")

    answer_counter(case, counter.counter_id, "No reversal: checked the January journals, none touches GJ-9-0001.")

    assert gate(case)[0]
    assert case.status == "ready"


def test_rule_d_document_must_belong_to_a_hypothesis_entry():
    # the registry extract was returned for another entry; it names the supplier, so it is
    # related, but it does not cite any entry of this hypothesis
    facts = [owner(entries=(OTHER_ENTRY,)), requester(doc="d-po2", entries=(OTHER_ENTRY,))]
    case = field_guide(facts=facts)[MANAGER]

    ready, reasons = gate(case)

    assert not ready
    assert any("entry" in r for r in reasons)


# ---------------------------------------------------------------- counter-facts


def test_counter_declared_interest_fact_clears():
    declared = fact("d-cf", "supplier_contract_file", "declared_interest", OPERATOR, "Ines B. Courtney",
                    counterparty=SUPPLIER, quote="Interest declared by Ines B. Courtney")
    case = field_guide(facts=field_guide_facts() + [declared], people=staff())[OPERATOR]

    assert case.status == "cleared"


def test_counter_delegation_covers_the_approval():
    delegation = {"from": "Chief (p-90009)", "to": f"Basil K. Thorne ({APPROVER})", "valid_from": "2025-01-01",
                  "valid_to": "2025-12-31", "scope": "purchase approvals"}
    split = lead(pattern="split_under_limit", candidates=(APPROVER, CLERK), checks=())
    facts = [owner(person=APPROVER, name="Basil K. Thorne"), requester(person=APPROVER)]

    case = field_guide(facts=facts, leads=[split], people=staff(delegations=[delegation]))[APPROVER]

    counter = next(c for c in case.counter if c.kind == "delegation")
    assert "delegation" in counter.question
    assert not gate(case)[0]
    answer_counter(case, counter.counter_id, "Delegation covers journals only, not purchases.")
    assert gate(case)[0]


def test_counter_reversal_fact():
    credit = fact("d-cn", "credit_note", "amount", entries=(PAY,), counterparty="CN-1", value="2524.28",
                  quote="Credit note CN-1 reverses INV-1")
    case = field_guide(facts=[owner(), requester(), credit])[MANAGER]

    assert any(c.kind == "reversal" and "d-cn" in c.ref.get("document_id", "") for c in case.counter)
    assert not gate(case)[0]


def test_missing_document_is_a_gap_not_evidence():
    facts = [owner(), requester()]
    case = field_guide(facts=facts, unavailable={PAY: "Invoice not on file"})[MANAGER]

    assert any(PAY in g and "not on file" in g for g in case.gaps)
    assert not any(PAY in str(i.ref) and i.source == "document" for i in case.evidence())
    assert gate(case)[0]  # a gap neither proves nor blocks


# ---------------------------------------------------------------- special cases


def test_approver_only_with_violation_stays_open():
    split = lead(pattern="split_under_limit", candidates=(APPROVER, CLERK), checks=())
    case = field_guide(facts=[], leads=[split])[APPROVER]

    assert case.status == "open"
    assert "approver only: needs a document showing interest or benefit" in case.reasons
    assert case.not_to_blame is None  # a control violation is not a reason to call them innocent


def test_no_cash_scheme_needs_motive_and_instruction():
    period = lead(pattern="period_end_sales", candidates=(MANAGER,), checks=())
    instruction = fact("d-jv", "journal_voucher", "requested_by", MANAGER, "Wren P. Halvard",
                       quote="Requested by: Wren P. Halvard (p-90001)")
    motive = fact("d-board", "board_papers", "statement", None, None, entries=(INV,),
                  quote="Management bonus depends on reaching the year-end revenue target.")
    keyed = fact("d-jv", "journal_voucher", "prepared_by", CLERK, "Odo T. Marrick",
                 quote="Prepared by: Odo T. Marrick (p-90002)")
    facts = [instruction, motive, keyed, owner()]

    without = field_guide(facts=facts, leads=[period])
    with_motive = field_guide(facts=facts, leads=[period], motive_fact_ids={motive.fact_id})

    assert not gate(without[MANAGER])[0]  # ownership alone cannot pass: nobody took cash
    assert any("motive" in r for r in gate(without[MANAGER])[1])
    assert gate(with_motive[MANAGER])[0]
    assert not gate(with_motive[CLERK])[0]  # keying the journal is not deciding it


def test_pressing_for_payment_without_any_other_tie_is_not_strong():
    chaser = fact("d-cor", "entry_correspondence", "statement", CLERK, "Odo T. Marrick",
                  quote="The supplier is asking when this will be paid.", source="llm")
    case = field_guide(facts=[chaser])[CLERK]

    pressed = next(r for r in case.roles if r.role == "pressed_for_payment")
    assert pressed.strength == "medium"
    assert not gate(case)[0]


# ---------------------------------------------------------------- LLM counter check


class FakeLlm:
    def __init__(self, explanations):
        self.explanations = explanations
        self.calls = []

    def extract(self, parts, schema: type[BaseModel]):
        self.calls.append(parts)
        return schema(explanations=self.explanations)


def test_counter_check_holds_a_ready_case():
    case = field_guide()[MANAGER]
    llm = FakeLlm(["The manager may have accepted goods on behalf of stores during a stock-take."])

    found = counter_check(case, llm)

    assert found == llm.explanations
    assert case.status == "held"
    assert not gate(case)[0]
    prompt = "\n".join(str(p) for p in llm.calls[0])
    assert "registry_extract" in prompt and "Accepted by" in prompt
    llm_counter = next(c for c in case.counter if c.kind == "llm_explanation")
    answer_counter(case, llm_counter.counter_id, "Stores confirm no stock-take that week.")
    assert case.status == "ready"


def test_counter_check_never_makes_a_case_ready():
    case = field_guide()[CLERK]

    assert counter_check(case, FakeLlm([])) == []
    assert case.status == "open"
    counter_check(case, FakeLlm(["Clerk followed the standard process."]))
    assert case.status == "held" and not gate(case)[0]


def test_counter_check_without_llm_changes_nothing():
    case = field_guide()[MANAGER]

    assert counter_check(case, None) == []
    assert case.status == "ready"


# ---------------------------------------------------------------- points


def test_evidence_points_caps():
    def item(level):
        return EvidenceItem(kind="supporting", source="history", level=level, summary="x", ref={})

    assert evidence_points([item(1)] * 5) == 2
    assert evidence_points([item(2)] * 5) == 6
    assert evidence_points([item(1)] * 5 + [item(2)] * 5 + [item(3), item(4)]) == 2 + 6 + 9 + 27
    counter = EvidenceItem(kind="counter", source="registry", level=3, summary="x", ref={})
    assert evidence_points([item(3), counter]) == 9


# ---------------------------------------------------------------- regressions found on practice data


def payroll_lead():
    return lead(pattern="ghost_payroll", entries=("GJ-9-0100",), counterparties=[], candidates=(), checks=())


def test_payee_on_own_payslip_is_the_rightful_payee():
    entries = ("GJ-9-0100",)
    facts = [
        fact("d-slip", "payslip", "payee_account", MANAGER, "Wren P. Halvard", entries, "SLIP-1", value="ACCT-1",
             quote="Paid to account: ACCT-1"),
        fact("d-set", "payee_setup", "payee_name", MANAGER, "Wren P. Halvard", entries, "ACCT-1",
             quote="Payee name as keyed: Wren P. Halvard"),
        fact("d-acc", "account_holder", "account_holder", MANAGER, "Wren P. Halvard", entries, "ACCT-1",
             quote="Account holder: Wren P. Halvard"),
    ]
    case = field_guide(facts=facts, leads=[payroll_lead()])[MANAGER]

    assert {r.strength for r in case.roles if r.role in ("payee", "account_holder")} == {"medium"}
    assert "undeclared_interest" not in case.role_names()
    assert not gate(case)[0]


def test_someone_else_paid_from_a_payslip_is_very_strong():
    entries = ("GJ-9-0100",)
    facts = [
        fact("d-slip", "payslip", "payee_account", MANAGER, "Wren P. Halvard", entries, "SLIP-1", value="ACCT-9",
             quote="Paid to account: ACCT-9"),
        fact("d-set", "payee_setup", "payee_name", OPERATOR, "Ines B. Courtney", entries, "ACCT-9",
             quote="Payee name as keyed: Ines B. Courtney"),
        fact("d-acc", "account_holder", "account_holder", OPERATOR, "Ines B. Courtney", entries, "ACCT-9",
             quote="Account holder: Ines B. Courtney"),
    ]
    case = field_guide(facts=facts, leads=[payroll_lead()])[OPERATOR]

    assert {r.strength for r in case.roles if r.role in ("payee", "account_holder")} == {"very_strong"}
    assert "beneficiary" in case.contract_roles()
    assert gate(case)[0]


def test_routine_pay_request_is_not_pressing_for_payment():
    notice = fact("d-cor", "entry_correspondence", "statement", MANAGER, "Wren P. Halvard", source="llm",
                  quote="Employee 1234 leaves on 2025-03-30. Please process final pay.")
    case = field_guide(facts=[notice, requester()])[MANAGER]

    assert "pressed_for_payment" not in case.role_names()


def test_one_reversal_counter_per_document():
    lines = [fact("d-cn", "credit_note", kind, entries=(PAY,), counterparty="CN-1", quote=q, locator=q)
             for kind, q in (("amount", "Amount: 10.00"), ("date", "Posted on: 2025-03-01"), ("party", "Supplier: X"))]
    case = field_guide(facts=[owner(), requester(), *lines])[MANAGER]

    assert len([c for c in case.counter if c.kind == "reversal"]) == 1


def test_id_not_confirmed_by_the_staff_list_never_counts():
    # newer readers keep an ID that the staff list does not confirm (unknown, or given to another
    # name); built without validation so the test also runs against older Fact models
    base = owner()
    mismatch = Fact.model_construct(**(base.model_dump() | {"fact_id": "fact-mismatch",
                                                             "resolution": "id_name_mismatch"}))
    case = field_guide(facts=[mismatch, requester()])[MANAGER]

    assert "owner_or_director" not in case.role_names()
    assert not gate(case)[0]


@pytest.mark.skipif("unverified_quote" not in Fact.model_fields, reason="Fact has no unverified_quote yet")
def test_unverified_llm_quote_cannot_anchor_the_gate():
    base = owner()
    unverified = Fact.model_construct(**(base.model_dump() | {"fact_id": "fact-unverified", "source": "llm",
                                                               "unverified_quote": True}))
    case = field_guide(facts=[unverified, requester()])[MANAGER]

    ready, reasons = gate(case)
    assert not ready
    assert any("unverified" in r for r in reasons)
