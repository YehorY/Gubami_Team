"""Case files and the accusation gate.

The worked example (field guide) and the practice oracle's answers, all with invented names:
two confirmed culprits (an expense claimant who kept an overstated claim after being told; a manager
who redirected two suppliers' re-issued invoices to his partner's account) must be `ready`; the
decoys (household account holder, buyer who accepted his own services order, AP clerk with overrides,
finance manager self-approving under a delegation, threshold structuring) must not be.
"""

import pytest
from pydantic import BaseModel

from auditclue.cases import (
    APPROVER_ONLY,
    EntryPeople,
    EvidenceItem,
    answer_counter,
    build_cases,
    counter_check,
    evidence_points,
    gate,
    group_leads,
)
from auditclue.crosschecks.base import (
    DELEGATION,
    HOUSEHOLD,
    MISSING,
    NOT_ARRANGED,
    REVERSED,
    SETTLEMENT,
    SPLIT,
    Mismatch,
)
from auditclue.facts import Fact
from auditclue.models import Lead, Person
from auditclue.people import PeopleGraph

MANAGER, CLERK, OPERATOR, APPROVER = "p-90001", "p-90002", "p-90003", "p-90004"
SUPPLIER = "Ketterby Bearings LLC"
SUPPLIER_ID = "supplier-90001"
INV, PAY = "GJ-9-0001", "GJ-9-0002"
CLAIMANT, AP2, EXPAPP, HOLDER, LEAVER, PAYADMIN, HRAPP, BUYER, FINMGR, CFO, CULPRIT2, ALLOW, ALLOWMGR = (
    f"p-900{n}" for n in range(10, 23))
EXTRA = {
    CLAIMANT: ("Silas R. Vantor", "Department manager"), AP2: ("Mara J. Quell", "Accounts payable specialist"),
    EXPAPP: ("Owen T. Brask", "Operations director"), HOLDER: ("Petra L. Wynn", "Production technician"),
    LEAVER: ("Elias K. Dorne", "Machine operator"), PAYADMIN: ("Jory M. Calder", "Payroll administrator"),
    HRAPP: ("Talia S. Ferro", "HR business partner"), BUYER: ("Gideon F. Harl", "Buyer"),
    FINMGR: ("Cassius D. Rowe", "Finance manager"), CFO: ("Lena V. Ostrom", "Chief financial officer"),
    CULPRIT2: ("Rufus A. Kettle", "Department manager"), ALLOW: ("Nina P. Sorrel", "Field technician"),
    ALLOWMGR: ("Hector B. Lanne", "Field manager"),
}
OTHER_ENTRY = "GJ-9-0777"


def staff(disclosures=(), delegations=()):
    persons = [
        Person(person_id=MANAGER, name="Wren P. Halvard", title="Department manager"),
        Person(person_id=CLERK, name="Odo T. Marrick", title="Accounts payable specialist"),
        Person(person_id=OPERATOR, name="Ines B. Courtney", title="Machine operator"),
        Person(person_id=APPROVER, name="Basil K. Thorne", title="Finance manager"),
        *[Person(person_id=pid, name=name, title=title) for pid, (name, title) in EXTRA.items()],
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
         locator=None, value=None, date=None, details=None, source="parser", resolution="id"):
    return Fact(
        document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, subject_name=name,
        person_id=person, resolution=resolution if person else None, counterparty=counterparty, value=value,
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




def run(facts, mismatches=(), leads=(), people=None, **kw):
    kwargs = {"received": received(facts), "mismatches": list(mismatches)} | kw
    return build_cases(list(leads), facts, people or staff([OPERATOR_DISCLOSURE]), **kwargs)


def of(cases, pid):
    found = [c for c in cases if c.person_id == pid]
    assert found, f"no case for {pid}"
    return found[0]


def missing(case, component):
    return any(r.startswith(f"missing {component}") for r in case.reasons)


# ---------------------------------------------------------------- the worked example


def test_field_guide_manager_is_ready():
    # ownership without disclosure = own benefit; "I signed for them" against a stores log with no entry
    # for the order = contradiction and knowledge
    case = field_guide()[MANAGER]

    ready, reasons = gate(case)

    assert ready, reasons
    assert case.status == "ready"
    assert {"contradiction", "own_benefit", "knowledge"} <= case.component_names()
    assert {"requester", "receiver", "owner_or_director", "onboarder"} <= case.role_names()
    assert "interested_party" in case.contract_roles()


def test_field_guide_clerk_is_the_trap():
    case = field_guide()[CLERK]

    assert not gate(case)[0]
    assert case.status == "open"
    assert any("preparer" in r for r in case.reasons)
    assert case.contract_roles() == ["preparer"]
    assert case.not_to_blame and "keyed 2 entries" in case.not_to_blame
    assert "Accounts payable specialist" in case.not_to_blame


def test_field_guide_operator_with_declared_interest_is_cleared():
    case = field_guide()[OPERATOR]

    assert case.status == "cleared"
    assert any(c.kind == "declared_interest" and c.clears for c in case.counter)
    assert case.not_to_blame and "declared" in case.not_to_blame


def test_field_guide_without_the_assertion_is_not_ready():
    facts = [f for f in field_guide_facts() if f.document_id != "d-cor"]
    case = field_guide(facts=facts)[MANAGER]

    assert not gate(case)[0]
    assert missing(case, "contradiction")  # an empty stores log alone is a gap


def test_ready_case_evidence_carries_contract_fields():
    case = field_guide()[MANAGER]

    items = case.evidence()

    assert items and all(isinstance(i, EvidenceItem) for i in items)
    assert {i.kind for i in items} == {"supporting"}
    assert {"document", "history"} <= {i.source for i in items}
    assert all(i.level in (1, 2, 3, 4) for i in items)
    assert any(i.level == 4 and i.summary.startswith("Contradiction") for i in items)
    ledger_item = next(i for i in items if i.source == "history")
    assert ledger_item.level == 1 and ledger_item.ref["entry_ids"] == [INV, PAY]
    assert case.evidence_points() > 0


# ---------------------------------------------------------------- culprit 1: expense claim kept after being told

CLAIM = "GJ-9-0300"
SECOND_RECEIPT = "second receipt: check whether another receipt covers the rest"


def claim_facts(entry=CLAIM, n="", doc=None):
    claim, receipt = doc or f"d-claim{n}", doc or f"d-rcpt{n}"
    return [
        fact(claim, "claim_form", "claimed_by", CLAIMANT, "Silas R. Vantor", (entry,), f"EC-{n or 1}",
             quote="Claimed by: Silas R. Vantor (p-90010)"),
        fact(claim, "claim_form", "line", None, None, (entry,), f"EC-{n or 1}", quote="2 | Car rental | 96.58",
             locator="line 2", details={"Merchant": "Car rental", "Amount": "96.58"}),
        fact(receipt, "expense_receipt", "amount", None, None, (entry,), f"R-{n or 1}", value="71.36",
             quote="Total: 71.36"),
        fact(claim, "claim_form", "approved_by", EXPAPP, "Owen T. Brask", (entry,), f"EC-{n or 1}",
             quote="Approved by: Owen T. Brask (p-90012)"),
    ]


def claim_mismatch(facts, entry=CLAIM, checks=(REVERSED, MISSING, SECOND_RECEIPT)):
    return Mismatch(
        check="claim_above_receipt", entry_ids=[entry], document_ids=sorted({f.document_id for f in facts[:3]}),
        fact_ids=[facts[1].fact_id, facts[2].fact_id, facts[0].fact_id], persons=[CLAIMANT, EXPAPP],
        person_roles={CLAIMANT: ["claimed_by"], EXPAPP: ["approved_by"]},
        description="Claim line 2 claims 96.58, but this receipt shows a total of 71.36",
        innocent_checks=list(checks), severity_hint=0.67)


def correspondence(entry=CLAIM, doc="d-mail"):
    return [
        fact(doc, "entry_correspondence", "statement", AP2, "Mara J. Quell", (entry,), "Silas R. Vantor (p-90010)",
             quote="One receipt total differs from the amount claimed on your latest claim. Please confirm which is "
                   "right.", date="2025-10-11", source="llm", locator="msg 1 body"),
        fact(doc, "entry_correspondence", "statement", CLAIMANT, "Silas R. Vantor", (entry,), "Mara J. Quell (p-90011)",
             quote="The amounts are as submitted.", date="2025-10-12", source="llm", locator="msg 2 body"),
    ]


def test_culprit_claimant_told_and_maintained_is_ready():
    facts = claim_facts() + correspondence()
    cases = run(facts, [claim_mismatch(facts)])
    case = of(cases, CLAIMANT)

    assert case.status == "ready", case.reasons
    assert {"contradiction", "own_benefit", "knowledge"} <= case.component_names()
    assert "beneficiary" in case.contract_roles()
    approver = of(cases, EXPAPP)
    assert approver.status != "ready" and missing(approver, "own benefit")


def test_culprit_without_correspondence_is_a_strong_candidate():
    facts = claim_facts()
    case = of(run(facts, [claim_mismatch(facts)]), CLAIMANT)

    assert case.status == "strong_candidate"
    assert missing(case, "knowledge")
    assert any(g.startswith("knowledge:") and "correspondence" in g for g in case.gaps)


def test_same_contradiction_on_three_entries_is_ready_by_repetition():
    facts, mismatches = [], []
    for n, entry in enumerate(("GJ-9-0301", "GJ-9-0302", "GJ-9-0303"), start=1):
        chunk = claim_facts(entry, str(n))
        facts += chunk
        mismatches.append(claim_mismatch(chunk, entry))
    cases = [c for c in run(facts, mismatches) if c.person_id == CLAIMANT]

    assert len(cases) == 3
    assert all(c.status == "ready" for c in cases), [c.reasons for c in cases]
    assert all(any("recurs" in k.summary for k in c.components if k.name == "knowledge") for c in cases)


def test_two_repetitions_are_not_enough():
    facts, mismatches = [], []
    for n, entry in enumerate(("GJ-9-0301", "GJ-9-0302"), start=1):
        chunk = claim_facts(entry, str(n))
        facts += chunk
        mismatches.append(claim_mismatch(chunk, entry))

    assert {c.status for c in run(facts, mismatches) if c.person_id == CLAIMANT} == {"strong_candidate"}


# ---------------------------------------------------------------- culprit 2: supplier bank change to his household

E_ORIG, E_COPY, E_COPY2 = "GJ-9-0400", "GJ-9-0401", "GJ-9-0402"
HH_ACCT = "ACCT-777000111222"
SUP_A, SUP_B = ("Brindle Valves Ltd", "supplier-90100"), ("Corwick Tools Inc", "supplier-90101")


def bank_change_facts(changer=CULPRIT2, changer_name="Rufus A. Kettle", instruct=True):
    entries = (E_COPY, E_COPY2)
    out = [
        fact("d-pf", "personnel_file", "household_contact", None, "Ivy M. Pell", entries, CULPRIT2, value="partner",
             quote="Ivy M. Pell | partner | 12 Elm Row; Townley", locator="contacts row 1",
             details={"Contact": "Ivy M. Pell", "Relationship": "partner", "Address": "12 Elm Row; Townley"}),
        fact("d-pf", "personnel_file", "address", None, None, entries, CULPRIT2, value="12 Elm Row; Townley",
             quote="Home address: 12 Elm Row; Townley", locator="home"),
        fact("d-ah", "account_holder", "account_holder", None, "Ivy M. Pell", entries, HH_ACCT,
             quote="Account holder: Ivy M. Pell"),
        fact("d-ah", "account_holder", "address", None, None, entries, HH_ACCT, value="12 Elm Row; Townley",
             quote="Holder address: 12 Elm Row; Townley"),
    ]
    for (name, sid), entry, doc in ((SUP_A, E_COPY, "d-bc-a"), (SUP_B, E_COPY2, "d-bc-b")):
        out += [
            fact(doc, "vendor_change_history", "changed_by", changer, changer_name, (entry,), sid,
                 value="remittance_account", quote=f"2025-05-02 | {changer_name} ({changer}) | {sid} | remittance_account",
                 details={"Changed by": f"{changer_name} ({changer})", "Record": sid, "Field": "remittance_account",
                          "Old value": "ACCT-100200300400", "New value": HH_ACCT}),
            fact(f"d-pay-{entry}", "payment_instruction", "payee_account", None, None, (entry,), "PAYREF-9",
                 value=HH_ACCT, quote=f"Beneficiary account: {HH_ACCT}"),
        ]
    if instruct:
        out.append(fact("d-mail2", "entry_correspondence", "sent_message", CULPRIT2, "Rufus A. Kettle", entries,
                        "Mara J. Quell (p-90011)", quote="Please use the new bank details for the reissued invoices.",
                        date="2025-05-03", locator="msg 1"))
    return out


REFUNDED = ("Supplier refunded or credited the second payment outside the ledger window "
            "(check bank statement, credit note).")


def dup_lead(supplier, entries):
    return Lead(lead_id=f"duplicate_payment-{supplier[1]}", pattern="duplicate_payment", entry_ids=list(entries),
                counterparties=[f"{supplier[0]} ({supplier[1]})"], candidate_person_ids=[AP2, CULPRIT2],
                proving_document_kinds=[], strength=0.8, summary="re-numbered invoice paid twice",
                innocent_checks=[REFUNDED])


def test_culprit_bank_change_to_household_account_is_ready():
    facts = bank_change_facts()
    leads = [dup_lead(SUP_A, (E_ORIG, E_COPY)), dup_lead(SUP_B, (E_COPY2,))]
    cases = [c for c in run(facts, leads=leads) if c.person_id == CULPRIT2]

    assert len(cases) == 2
    for case in cases:
        assert case.status == "ready", case.reasons
        assert {"contradiction", "own_benefit", "knowledge"} <= case.component_names()
        own = next(c for c in case.components if c.name == "own_benefit")
        assert "household" in own.summary or "home address" in own.summary


def test_household_link_without_arranging_is_not_ready():
    facts = bank_change_facts(changer=AP2, changer_name="Mara J. Quell", instruct=False)
    leads = [dup_lead(SUP_A, (E_ORIG, E_COPY))]
    case = of(run(facts, leads=leads), CULPRIT2)

    assert case.status != "ready"
    assert missing(case, "own benefit")


# ---------------------------------------------------------------- culprit 3: employee records he created

GHOST1, GHOST2 = "p-90050", "p-90051"
OWN_OLD = "ACCT-555000111999"
PAY_ENTRIES = [f"GJ-9-05{n:02d}" for n in range(6)]


def ghost_facts(creator=HRAPP, creator_name="Talia S. Ferro"):
    entries = tuple(PAY_ENTRIES)
    out = [
        fact("d-pf3", "personnel_file", "household_contact", None, "Ivy M. Pell", entries, HRAPP, value="partner",
             quote="Ivy M. Pell | partner | 4 Mill Lane; Townley", locator="contacts row 1",
             details={"Contact": "Ivy M. Pell", "Relationship": "partner", "Address": "4 Mill Lane; Townley"}),
        fact("d-ah3", "account_holder", "account_holder", None, "Ivy M. Pell", entries, HH_ACCT,
             quote="Account holder: Ivy M. Pell"),
        # his own January payslip went to OWN_OLD
        fact("d-own-slip", "payslip", "payee_account", HRAPP, "Talia S. Ferro", ("GJ-9-0490",), "SLIP-JAN",
             value=OWN_OLD, quote=f"Paid to account: {OWN_OLD}"),
    ]
    for ghost, doc in ((GHOST1, "d-hr-1"), (GHOST2, "d-hr-2")):
        out.append(fact(doc, "entry_change_history", "changed_by", creator, creator_name, entries, ghost, value="record",
                        quote=f"2025-05-07 | {creator_name} ({creator}) | {ghost} | people | record | - | created",
                        details={"Changed by": f"{creator_name} ({creator})", "Record": ghost, "Field": "record",
                                 "Old value": "", "New value": "created"}))
    for i, entry in enumerate(PAY_ENTRIES):
        ghost, account = (GHOST1, HH_ACCT) if i % 2 == 0 else (GHOST2, OWN_OLD)
        out.append(fact(f"d-slip-{entry}", "payslip", "payee_account", ghost, None, (entry,), f"SLIP-{entry}",
                        value=account, quote=f"Paid to account: {account}"))
    return out


def ghost_lead():
    return Lead(lead_id="ghost_payroll-1", pattern="ghost_payroll", entry_ids=list(PAY_ENTRIES), counterparties=[],
                candidate_person_ids=[HRAPP, PAYADMIN], proving_document_kinds=[], strength=0.7,
                summary="two new employees paid far above grade with identical timesheets", innocent_checks=[])


def test_culprit_creator_of_ghost_employees_is_ready():
    facts = ghost_facts()
    slip = next(f for f in facts if f.document_id == f"d-slip-{PAY_ENTRIES[0]}")
    holder = next(f for f in facts if f.kind == "account_holder")
    household_question = Mismatch(
        check="payee_account_held_by_other", entry_ids=[PAY_ENTRIES[0]], document_ids=[slip.document_id, "d-ah3"],
        fact_ids=[slip.fact_id, holder.fact_id], persons=[HRAPP], description="ghost pay goes to Ivy M. Pell's account",
        innocent_checks=[HOUSEHOLD, NOT_ARRANGED, MISSING], severity_hint=0.4)
    case = of(run(facts, [household_question], leads=[ghost_lead()]), HRAPP)

    assert case.status == "ready", case.reasons
    owns = [c.summary for c in case.components if c.name == "own_benefit"]
    assert any("household contact" in s for s in owns) and any("their own pay" in s for s in owns)


def test_account_holder_who_did_not_create_the_records_is_not_ready():
    case = of(run(ghost_facts(creator=PAYADMIN, creator_name="Jory M. Calder"), leads=[ghost_lead()]), HRAPP)

    assert case.status != "ready"
    assert missing(case, "own benefit")


# ---------------------------------------------------------------- decoys from the oracle

SEV = "GJ-9-0600"
H_ACCT = "ACCT-630000000001"


def household_decoy_facts():
    e = (SEV,)
    return [
        fact("d-slip", "payslip", "payee_account", LEAVER, "Elias K. Dorne", e, "SLIP-1", value=H_ACCT,
             quote=f"Paid to account: {H_ACCT}"),
        fact("d-slip", "payslip", "field", LEAVER, "Elias K. Dorne", e, "SLIP-1", value="severance",
             quote="Pay type: severance", locator="pay type"),
        fact("d-ah", "account_holder", "account_holder", HOLDER, "Petra L. Wynn", e, H_ACCT, resolution="name",
             quote="Account holder: Petra L. Wynn"),
        fact("d-ah", "account_holder", "address", None, None, e, H_ACCT, value="9 Weaver Road; Wexcombe",
             quote="Holder address: 9 Weaver Road; Wexcombe"),
        fact("d-set", "payee_setup", "payee_name", HOLDER, "Petra L. Wynn", e, H_ACCT, resolution="name",
             quote="Payee name as keyed: Petra L. Wynn"),
        fact("d-pfl", "personnel_file", "address", None, None, e, LEAVER, value="9 Weaver Road; Wexcombe",
             quote="Home address: 9 Weaver Road; Wexcombe", locator="home"),
        fact("d-pfl", "personnel_file", "household_contact", None, "Petra L. Wynn", e, LEAVER, value="spouse",
             quote="Petra L. Wynn | spouse | 9 Weaver Road; Wexcombe", locator="contacts row 1",
             details={"Contact": "Petra L. Wynn", "Relationship": "spouse", "Address": "9 Weaver Road; Wexcombe"}),
        fact("d-hist", "entry_change_history", "approved_by", HRAPP, "Talia S. Ferro", e, SEV,
             quote="severance_agreement | 2025-03-30 | 3412.37 | Talia S. Ferro (p-90016)", locator="hr row 1",
             details={"HR action": "severance_agreement", "Amount": "3412.37", "Approved by": "Talia S. Ferro (p-90016)"}),
        fact("d-hist", "entry_change_history", "changed_by", PAYADMIN, "Jory M. Calder", e, LEAVER,
             value="payroll_status", quote="Jory M. Calder | payroll_status | leaver | active", locator="change row 1",
             details={"Record": LEAVER, "Field": "payroll_status", "Old value": "leaver", "New value": "active"}),
    ]


def test_decoy_household_account_holder_is_cleared():
    facts = household_decoy_facts()
    held = Mismatch(check="payee_account_held_by_other", entry_ids=[SEV], document_ids=["d-slip", "d-ah"],
                    fact_ids=[facts[0].fact_id, facts[2].fact_id], persons=[PAYADMIN],
                    context_persons=[LEAVER, HOLDER], description="pay of the leaver went to an account held by Petra",
                    innocent_checks=[HOUSEHOLD, NOT_ARRANGED, MISSING], severity_hint=0.2)
    leaver = Mismatch(check="leaver_paid_or_reactivated", entry_ids=[SEV], document_ids=["d-hist", "d-slip"],
                      fact_ids=[facts[8].fact_id, facts[0].fact_id], persons=[PAYADMIN], context_persons=[LEAVER],
                      description="paid after leaving", innocent_checks=[SETTLEMENT], severity_hint=0.75)
    cases = run(facts, [held, leaver])
    case = of(cases, HOLDER)

    assert case.status == "cleared", case.reasons
    assert missing(case, "own benefit")
    assert {c.kind for c in case.counter if c.clears} >= {"household", "hr_action"}
    assert case.not_to_blame and "household" in case.not_to_blame
    assert of(cases, PAYADMIN).status != "ready"


def test_ownership_explanation_never_clears_a_contradicted_assertion():
    facts = field_guide_facts()
    facts[4] = owner(person=None, name="Ansel Q. Morrow")  # an outside owner: no own benefit for the manager
    case = field_guide(facts=facts)[MANAGER]

    assert {"contradiction", "knowledge"} <= case.component_names()
    assert any(c.kind == "outside_owner" for c in case.counter)
    assert case.status == "open" and missing(case, "own benefit")


def test_decoy_buyer_who_accepted_his_own_services_order_is_not_ready():
    e = ("GJ-9-0700",)
    supplier = ("Fenmoor Legal LLP", "supplier-90200")
    facts = [
        fact("d-po7", "purchase_order", "requested_by", BUYER, "Gideon F. Harl", e, "PO-7", quote="Requested by: G"),
        fact("d-gr7", "goods_receipt", "received_by", BUYER, "Gideon F. Harl", e, "PO-7", quote="Accepted by: G"),
        fact("d-ch7", "entry_change_history", "onboarded_by", BUYER, "Gideon F. Harl", e, quote="Onboarded by: G"),
        fact("d-reg7", "registry_extract", "owner_of", None, "Ansel Q. Morrow", e, supplier[0], value="100 percent",
             quote="Ansel Q. Morrow | 100 percent"),
    ]
    no_stores = Mismatch(check="requester_accepted_no_stores", entry_ids=list(e), document_ids=["d-po7", "d-gr7"],
                         fact_ids=[facts[0].fact_id, facts[1].fact_id], persons=[BUYER],
                         person_roles={BUYER: ["requested_by", "received_by", "onboarded_by"]},
                         counterparties=[f"{supplier[0]} ({supplier[1]})"],
                         description="requested and accepted by the same person; no stores entry",
                         innocent_checks=[DELEGATION, MISSING, "non-stock purchase: services may have no stores log"],
                         severity_hint=0.55)
    case = of(run(facts, [no_stores]), BUYER)

    assert case.status == "cleared", case.reasons
    assert missing(case, "contradiction") and missing(case, "own benefit")
    assert any(c.kind == "outside_owner" for c in case.counter)


def test_decoy_ap_clerk_with_unexplained_overrides_is_not_ready():
    entries = [f"GJ-9-08{n:02d}" for n in range(6)]
    facts = []
    for entry in entries:
        facts += [
            fact(f"d-v-{entry}", "ap_voucher", "prepared_by", AP2, "Mara J. Quell", (entry,), quote="Prepared by: M"),
            fact(f"d-v-{entry}", "ap_voucher", "overridden_by", AP2, "Mara J. Quell", (entry,), entry,
                 quote="Duplicate check overridden by: Mara J. Quell (p-90011)", details={"Override reason": ""}),
        ]
    dup = Lead(lead_id="duplicate_payment-x", pattern="duplicate_payment", entry_ids=entries,
               counterparties=[f"{SUPPLIER} ({SUPPLIER_ID})"], candidate_person_ids=[AP2], proving_document_kinds=[],
               strength=0.86, innocent_checks=[], summary="re-keyed duplicates")
    case = of(run(facts, leads=[dup]), AP2)

    assert case.status == "open"
    assert missing(case, "own benefit") and missing(case, "contradiction")
    assert case.not_to_blame and "overrode a control" in case.not_to_blame


def test_decoy_self_approval_under_a_delegation_is_cleared():
    wires = ["GJ-9-0900", "GJ-9-0901"]
    facts = []
    for entry in wires:
        facts += [
            fact(f"d-w-{entry}", "wire_instruction", "prepared_by", FINMGR, "Cassius D. Rowe", (entry,), quote="Prep: C"),
            fact(f"d-w-{entry}", "wire_instruction", "approved_by", FINMGR, "Cassius D. Rowe", (entry,), quote="Appr: C"),
            fact(f"d-w-{entry}", "wire_instruction", "overridden_by", FINMGR, "Cassius D. Rowe", (entry,), entry,
                 quote="Approval override: Cassius D. Rowe", details={"Reason": ""}),
        ]
    lead_ = Lead(lead_id="self_or_over_limit-1", pattern="self_or_over_limit", entry_ids=wires, counterparties=[],
                 candidate_person_ids=[FINMGR], proving_document_kinds=[], strength=0.7, innocent_checks=[],
                 summary="self-approved wires, one above limit")
    delegation = {"from": f"Lena V. Ostrom ({CFO})", "to": f"Cassius D. Rowe ({FINMGR})", "valid_from": "2025-01-01",
                  "valid_to": "2025-12-31", "scope": "standing payment approval"}
    ledger = {w: EntryPeople(FINMGR, FINMGR, f"2025-06-0{i + 1}") for i, w in enumerate(wires)}
    case = of(run(facts, leads=[lead_], people=staff(delegations=[delegation]), entry_people=ledger), FINMGR)

    assert case.status == "cleared", case.reasons
    assert any(c.kind == "delegation" and c.clears for c in case.counter)
    assert any("delegation" in r for r in case.reasons)
    assert "delegation" in case.not_to_blame


def test_decoy_threshold_structuring_without_contradiction_stays_open():
    entries = [f"GJ-9-10{n:02d}" for n in range(8)]
    facts = []
    for entry in entries:
        facts += [
            fact(f"d-c-{entry}", "claim_form", "claimed_by", ALLOW, "Nina P. Sorrel", (entry,), quote="Claimed by: N"),
            fact(f"d-c-{entry}", "claim_form", "amount", None, None, (entry,), value="489.00", quote="Daily allowance 489.00"),
            fact(f"d-c-{entry}", "claim_form", "approved_by", ALLOWMGR, "Hector B. Lanne", (entry,), quote="Approved: H"),
        ]
    split = Lead(lead_id="split_under_limit-allow", pattern="split_under_limit", entry_ids=entries, counterparties=[],
                 candidate_person_ids=[ALLOW, ALLOWMGR], proving_document_kinds=[], strength=0.9, innocent_checks=[],
                 summary="73 allowances just under the second-approval threshold")
    cases = run(facts, leads=[split])

    for pid in (ALLOW, ALLOWMGR):
        case = of(cases, pid)
        assert case.status == "open"
        assert missing(case, "contradiction")


# ---------------------------------------------------------------- hypotheses and mismatches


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


def test_mismatch_attaches_to_the_lead_sharing_its_entry_or_stands_alone():
    facts = claim_facts()
    shared = run(facts, [claim_mismatch(facts)], leads=[lead(entries=(CLAIM,), candidates=())])
    alone = run(facts, [claim_mismatch(facts)])

    assert len({c.hypothesis_id for c in shared}) == 1
    assert of(shared, CLAIMANT).hypothesis.lead_ids == [f"fast_payment-{CLAIM}"]
    assert of(alone, CLAIMANT).hypothesis.scheme == "expense_claims"


def test_case_carries_hypothesis_id():
    cases = build_cases([lead()], field_guide_facts(), staff(), received=received(field_guide_facts()))
    hyp = group_leads([lead()])[0]

    assert {c.hypothesis_id for c in cases} == {hyp.hypothesis_id}


# ---------------------------------------------------------------- gate rules


def test_conduct_roles_never_satisfy_the_gate():
    facts = [requester(),
             fact("d-gr", "goods_receipt", "received_by", MANAGER, "Wren P. Halvard", counterparty="PO-1"),
             fact("d-ch", "entry_change_history", "onboarded_by", MANAGER, "Wren P. Halvard"),
             fact("d-cor", "entry_correspondence", "statement", MANAGER, "Wren P. Halvard",
                  quote="The supplier is asking when this will be paid.")]
    case = field_guide(facts=facts)[MANAGER]

    assert case.status == "open"
    assert missing(case, "contradiction") and missing(case, "own benefit")


def test_documents_not_in_the_pbc_log_never_count():
    facts = claim_facts() + correspondence()
    case = of(run(facts, [claim_mismatch(facts)], received=set()), CLAIMANT)

    assert case.status != "ready"
    assert missing(case, "contradiction")


def test_unresolved_owner_name_is_not_own_benefit():
    facts = field_guide_facts()
    facts[4] = owner(person=None)  # same name, but the reader could not resolve it exactly
    case = field_guide(facts=facts)[MANAGER]

    assert "owner_or_director" not in case.role_names()
    assert missing(case, "own benefit")
    assert any("Wren P. Halvard" in g for g in case.gaps)


def test_components_from_one_document_are_not_enough():
    facts = claim_facts(doc="d-one") + correspondence(doc="d-one")
    case = of(run(facts, [claim_mismatch(facts)]), CLAIMANT)

    assert case.status != "ready"
    assert any("single document" in r for r in case.reasons)


def test_open_innocent_check_holds_until_an_auditor_answers():
    facts = claim_facts() + correspondence()
    mismatch = claim_mismatch(facts, checks=(REVERSED, MISSING, SECOND_RECEIPT, SPLIT))
    case = of(run(facts, [mismatch]), CLAIMANT)

    assert case.status == "held"
    counter = next(c for c in case.counter if c.kind == "check")
    assert "split" in counter.question
    answer_counter(case, counter.counter_id, "Bank statement shows one payment of the full amount, no fees.")
    assert case.status == "ready"
    assert any("reversed later" in a for a in case.checks_answered)


def test_reversal_document_holds_a_case_with_all_three_components():
    credit = fact("d-cn", "credit_note", "amount", entries=(PAY,), counterparty="CN-1", value="2524.28",
                  quote="Credit note CN-1 reverses INV-1")
    case = field_guide(facts=field_guide_facts() + [credit])[MANAGER]

    assert any(c.kind == "reversal" and c.clears for c in case.counter)
    assert case.status == "held"


def test_one_reversal_counter_per_document():
    lines = [fact("d-cn", "credit_note", kind, entries=(PAY,), counterparty="CN-1", quote=q, locator=q)
             for kind, q in (("amount", "Amount: 10.00"), ("date", "Posted on: 2025-03-01"), ("party", "Supplier: X"))]
    case = field_guide(facts=field_guide_facts() + lines)[MANAGER]

    assert len([c for c in case.counter if c.kind == "reversal"]) == 1


def test_missing_document_is_a_gap_not_evidence():
    case = field_guide(unavailable={PAY: "Invoice not on file"})[MANAGER]

    assert any(PAY in g and "not on file" in g for g in case.gaps)
    assert case.status == "ready"


def test_approver_only_with_violation_stays_open():
    split = lead(pattern="split_under_limit", candidates=(APPROVER, CLERK), checks=())
    case = field_guide(facts=[], leads=[split])[APPROVER]

    assert case.status == "open"
    assert APPROVER_ONLY in case.reasons
    assert case.not_to_blame is None  # a control violation is not a reason to call them innocent


def test_no_cash_scheme_reaches_strong_candidate_at_most():
    period = lead(pattern="period_end_sales", candidates=(MANAGER,), checks=())
    instruction = fact("d-jv", "journal_voucher", "requested_by", MANAGER, "Wren P. Halvard",
                       quote="Requested by: Wren P. Halvard (p-90001)")
    motive = fact("d-board", "board_papers", "statement", None, None, entries=(INV,),
                  quote="Management bonus depends on reaching the year-end revenue target.")
    keyed = fact("d-jv", "journal_voucher", "prepared_by", CLERK, "Odo T. Marrick", quote="Prepared by: O")
    facts = [instruction, motive, keyed, owner()]

    without = field_guide(facts=facts, leads=[period])
    with_motive = field_guide(facts=facts, leads=[period], motive_fact_ids={motive.fact_id})

    assert without[MANAGER].status == "open"
    assert any("motive" in r for r in without[MANAGER].reasons)
    assert with_motive[MANAGER].status == "strong_candidate"
    assert not gate(with_motive[MANAGER])[0]
    assert with_motive[CLERK].status == "open"  # keying the journal is not deciding it


def test_pressing_for_payment_without_any_other_tie_is_medium():
    chaser = fact("d-cor", "entry_correspondence", "statement", CLERK, "Odo T. Marrick",
                  quote="The supplier is asking when this will be paid.", source="llm")
    case = field_guide(facts=[chaser])[CLERK]

    assert next(r for r in case.roles if r.role == "pressed_for_payment").strength == "medium"
    assert not gate(case)[0]


def test_routine_pay_request_is_not_pressing_for_payment():
    notice = fact("d-cor", "entry_correspondence", "statement", MANAGER, "Wren P. Halvard", source="llm",
                  quote="Employee 1234 leaves on 2025-03-30. Please process final pay.")
    case = field_guide(facts=[notice, requester()])[MANAGER]

    assert "pressed_for_payment" not in case.role_names()


def test_payee_on_own_payslip_is_the_rightful_payee():
    entries = ("GJ-9-0100",)
    facts = [
        fact("d-slip", "payslip", "payee_account", MANAGER, "Wren P. Halvard", entries, "SLIP-1", value="ACCT-1X1X1X",
             quote="Paid to account: ACCT-1X1X1X"),
        fact("d-set", "payee_setup", "payee_name", MANAGER, "Wren P. Halvard", entries, "ACCT-1X1X1X",
             quote="Payee name as keyed: Wren P. Halvard"),
        fact("d-acc", "account_holder", "account_holder", MANAGER, "Wren P. Halvard", entries, "ACCT-1X1X1X",
             quote="Account holder: Wren P. Halvard"),
    ]
    payroll = lead(pattern="ghost_payroll", entries=entries, counterparties=[], candidates=(), checks=())
    case = field_guide(facts=facts, leads=[payroll])[MANAGER]

    assert {r.strength for r in case.roles if r.role in ("payee", "account_holder")} == {"medium"}
    assert not gate(case)[0]


# ---------------------------------------------------------------- established facts only


def test_id_not_confirmed_by_the_staff_list_never_counts():
    facts = field_guide_facts()
    facts[4] = Fact.model_construct(**(owner().model_dump() | {"fact_id": "fact-mismatch",
                                                                "resolution": "id_name_mismatch"}))
    case = field_guide(facts=facts)[MANAGER]

    assert "owner_or_director" not in case.role_names()
    assert case.status != "ready"


@pytest.mark.skipif("needs_review" not in Fact.model_fields, reason="Fact has no needs_review yet")
@pytest.mark.parametrize("flag", ["needs_review", "unverified_quote"])
def test_facts_not_established_are_not_used(flag):
    facts = claim_facts() + correspondence()
    facts[-1] = facts[-1].model_copy(update={flag: True})  # the claimant's reply is not established
    case = of(run(facts, [claim_mismatch(facts)]), CLAIMANT)

    assert case.status == "strong_candidate"
    assert any("not established" in g for g in case.gaps)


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
