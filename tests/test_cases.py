"""Case files and the accusation gate (fix round 1 rulings R1-R12).

All names are invented. The three confirmed culprit shapes must be `ready` in several wordings and,
for the two arrangement culprits, on a single routed payment (knowledge route `self_dealing`); every
reviewer probe that wrongly became ready must not be; the six decoys are held back by a named rule.
Mismatches are real `auditclue.crosschecks.base.Mismatch` objects with `severity_components` and, when
the model has it, `person_components`. Tests assert WHICH route made each component and which entries
are scheme entries, so an accidental route cannot pass them.
"""

import pytest
from pydantic import BaseModel

from auditclue.cases import (
    EntryPeople,
    EvidenceItem,
    MismatchRef,
    answer_counter,
    build_cases,
    counter_check,
    evidence_points,
    gate,
    group_leads,
)
from auditclue.crosschecks import run_crosschecks
from auditclue.crosschecks.base import DELEGATION, HOUSEHOLD, MISSING, NOT_ARRANGED, REVERSED, Mismatch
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


HAS_PERSON_COMPONENTS = "person_components" in Mismatch.model_fields
needs_pc = pytest.mark.skipif(not HAS_PERSON_COMPONENTS, reason="Mismatch has no person_components at this commit")


def run(facts, mismatches=(), leads=(), people=None, **kw):
    kwargs = {"received": received(facts), "mismatches": list(mismatches)} | kw
    return build_cases(list(leads), facts, people or staff([OPERATOR_DISCLOSURE]), **kwargs)


def of(cases, pid):
    found = [c for c in cases if c.person_id == pid]
    assert found, f"no case for {pid}"
    return found[0]


def missing(case, component):
    return any(r.startswith(f"missing {component}") for r in case.reasons)


def routes(case, name):
    return {c.route for c in case.components if c.name == name}


def mismatch(check, facts, persons, components, *, explained=False, entries=None, checks=(), context=(), contradiction=0.7):
    """A real Mismatch the way the cross-checks build one: severity and per-person components."""
    pcs = {pid: {"contradiction": contradiction, "benefit": False, "knowledge": False} | values
           for pid, values in components.items()}
    single = next(iter(pcs.values())) if len(pcs) == 1 else {}
    return Mismatch(
        check=check, entry_ids=list(entries or dict.fromkeys(e for f in facts for e in f.entry_ids)),
        document_ids=list(dict.fromkeys(f.document_id for f in facts)), fact_ids=[f.fact_id for f in facts],
        persons=list(persons), person_roles={p: ["acted"] for p in persons}, context_persons=list(context),
        description=f"{check} on {', '.join(dict.fromkeys(e for f in facts for e in f.entry_ids))}",
        innocent_checks=list(checks), severity_hint=0.6,
        severity_components={"contradiction": contradiction, "benefit": bool(single.get("benefit")),
                             "knowledge": bool(single.get("knowledge")), "explained": explained},
        person_components=pcs)


# ---------------------------------------------------------------- the worked example


def no_stores_mismatch(facts, knowledge=True):
    receipt = next(f for f in facts if f.kind == "received_by")
    said = [f for f in facts if f.kind == "statement" and f.person_id == MANAGER]
    return mismatch("requester_accepted_no_stores", [facts[0], receipt, *said], [MANAGER],
                    {MANAGER: {"knowledge": knowledge}}, contradiction=0.6)


def test_field_guide_manager_is_ready():
    facts = field_guide_facts()
    case = field_guide(mismatches=[no_stores_mismatch(facts)])[MANAGER]

    assert case.status == "ready", case.reasons
    assert routes(case, "own_benefit") == {"ownership"}
    assert routes(case, "knowledge") == {"told_or_asserted"}
    assert case.scheme_entry_ids == [INV]
    assert "interested_party" in case.contract_roles()


def test_field_guide_without_the_cross_check_is_not_ready():
    case = field_guide()[MANAGER]  # the gate no longer reads "I signed" itself

    assert case.status != "ready"
    assert missing(case, "contradiction") and missing(case, "knowledge")


def test_field_guide_clerk_and_operator():
    cases = field_guide(mismatches=[no_stores_mismatch(field_guide_facts())])

    clerk = cases[CLERK]
    assert clerk.status == "open" and clerk.contract_roles() == ["preparer"]
    assert "keyed 2 entries" in clerk.not_to_blame and "Accounts payable specialist" in clerk.not_to_blame
    operator = cases[OPERATOR]
    assert operator.status == "cleared" and "declared" in operator.not_to_blame


def test_undated_disclosure_is_an_open_counter_not_a_timely_one():
    undated = {"filed_on": "", "employee": f"Wren P. Halvard ({MANAGER})", "supplier": SUPPLIER,
               "supplier_id": SUPPLIER_ID, "nature": "ownership"}
    facts = field_guide_facts()
    case = field_guide(people=staff([undated]), mismatches=[no_stores_mismatch(facts)])[MANAGER]

    assert case.status == "held"
    counter = next(c for c in case.counter if c.kind == "declared_interest")
    assert not counter.clears and "undated" in counter.question


# ---------------------------------------------------------------- culprit A: expense claim kept after being told

CLAIM = "GJ-9-0300"


def claim_facts(entry=CLAIM, n="", claimed="96.58", receipt="71.36", doc=None):
    claim, rcpt = doc or f"d-claim{n}", doc or f"d-rcpt{n}"
    return [
        fact(claim, "claim_form", "claimed_by", CLAIMANT, "Silas R. Vantor", (entry,), f"EC-{n or 1}",
             quote="Claimant: Silas R. Vantor"),
        fact(claim, "claim_form", "amount", CLAIMANT, "Silas R. Vantor", (entry,), f"EC-{n or 1}", value=claimed,
             quote=f"2 | Travel | Car rental | {claimed}", locator="line 2", details={"Line": "2", "Claimed": claimed}),
        fact(rcpt, "expense_receipt", "amount", None, None, (entry,), f"R-{n or 1}", value=receipt,
             quote=f"Total: USD {receipt}"),
        fact(claim, "claim_form", "approved_by", EXPAPP, "Owen T. Brask", (entry,), f"EC-{n or 1}",
             quote="Approved by: Owen T. Brask (p-90012)"),
    ]


def correspondence(told, reply, entry=CLAIM, doc="d-mail"):
    return [
        fact(doc, "entry_correspondence", "statement", AP2, "Mara J. Quell", (entry,), "Silas R. Vantor (p-90010)",
             quote=told, date="2025-10-11", source="llm", locator="msg 1 body"),
        fact(doc, "entry_correspondence", "statement", CLAIMANT, "Silas R. Vantor", (entry,), "Mara J. Quell (p-90011)",
             quote=reply, date="2025-10-12", source="llm", locator="msg 2 body"),
    ]


TOLD = "One receipt total differs from the amount claimed on your latest claim. Please confirm which is right."


def claim_case(facts, knowledge, explained=False, entry=CLAIM):
    m = mismatch("claim_above_receipt", facts, [CLAIMANT, EXPAPP],
                 {CLAIMANT: {"benefit": True, "knowledge": knowledge}, EXPAPP: {}}, explained=explained,
                 entries=[entry], checks=[REVERSED, MISSING, "second receipt: check whether another receipt covers the rest"])
    return m


@needs_pc
@pytest.mark.parametrize("told,reply", [
    (TOLD, "The amounts are as submitted."),
    ("The car rental receipt is for 71.36 but you claimed 96.58. Can you check?", "The figures stand."),
    ("Der Belegbetrag weicht vom beantragten Betrag ab.", "Die Betraege stimmen so wie eingereicht."),
])
def test_culprit_a_told_and_maintained_is_ready_in_any_wording(told, reply):
    facts = claim_facts() + correspondence(told, reply)
    cases = run(facts, [claim_case(facts, knowledge=True)])
    case = of(cases, CLAIMANT)

    assert case.status == "ready", case.reasons
    assert routes(case, "contradiction") == {"claim_above_receipt"}
    assert routes(case, "own_benefit") == {"own_claim"}
    assert routes(case, "knowledge") == {"told_or_asserted"}
    assert case.scheme_entry_ids == [CLAIM]
    approver = of(cases, EXPAPP)
    assert approver.status != "ready" and missing(approver, "own benefit")


@needs_pc
def test_culprit_a_without_correspondence_is_a_strong_candidate():
    facts = claim_facts()
    case = of(run(facts, [claim_case(facts, knowledge=False)]), CLAIMANT)

    assert case.status == "strong_candidate"
    assert any(g.startswith("knowledge:") for g in case.gaps)


def three_claims(claimed="96.58", repaid=False, explained=False):
    facts, ms = [], []
    for n in (1, 2, 3):
        entry = f"GJ-9-030{n}"
        chunk = claim_facts(entry, str(n), claimed=claimed)
        if repaid:
            chunk.append(repayment(entry, n, f"{float(claimed) - 71.36:.2f}"))
        facts += chunk
        ms.append(claim_case(chunk, knowledge=False, explained=explained, entry=entry))
    return facts, ms


@needs_pc
def test_culprit_a_three_material_overclaims_are_ready_by_repetition():
    facts, ms = three_claims()
    cases = [c for c in run(facts, ms) if c.person_id == CLAIMANT]

    assert len(cases) == 3 and {c.status for c in cases} == {"ready"}, [c.reasons for c in cases]
    for case in cases:
        assert routes(case, "knowledge") == {"repetition"}
        repeated = next(k for k in case.components if k.route == "repetition")
        assert "3 times" in repeated.summary and repeated.scheme_entry_ids == case.scheme_entry_ids  # own entry only


@needs_pc
def test_rounding_of_four_cents_on_three_claims_is_not_a_contradiction():
    facts, ms = three_claims(claimed="71.40")
    cases = [c for c in run(facts, ms) if c.person_id == CLAIMANT]

    assert {c.status for c in cases} == {"open"}
    assert all(missing(c, "contradiction") for c in cases)
    assert all(any("rounding" in g for g in c.gaps) for c in cases)


def repayment(entry, n, amount="25.22", doc_kind="repayment_receipt"):
    return fact(f"d-rep-{n}", doc_kind, "amount", CLAIMANT, "Silas R. Vantor", (entry,), f"REP-{n}", value=amount,
                quote=f"Repayment of overclaimed amount: {amount}", locator="amt").model_copy(
        update={"label": "Repayment of overclaimed amount"})


@needs_pc
def test_overclaim_marked_explained_is_cleared():
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    case = of(run(facts, [claim_case(facts, knowledge=True, explained=True)]), CLAIMANT)

    assert case.status == "cleared"
    assert missing(case, "contradiction")


@needs_pc
@pytest.mark.parametrize("doc_kind", ["repayment_receipt", "claim_adjustment", "misc_document"])
def test_repaid_overclaim_is_cleared_whatever_the_document_kind(doc_kind):
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.") + [repayment(CLAIM, 1, doc_kind=doc_kind)]
    case = of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT)

    assert case.status == "cleared", case.reasons
    counter = next(c for c in case.counter if c.kind == "repayment")
    assert counter.clears and CLAIM in counter.ref.get("entry_ids", [])


@needs_pc
def test_three_repaid_overclaims_are_not_ready():
    facts, ms = three_claims(repaid=True)

    assert {c.status for c in run(facts, ms) if c.person_id == CLAIMANT} == {"cleared"}


@needs_pc
def test_ledger_repayment_row_clears_the_claim():
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    rows = [{"entry_number": "GJ-9-0399", "memo": "Repayment EC-1 overclaim employee 1010", "amount": "25.22",
             "posting_date": "2025-11-02"}]
    case = of(run(facts, [claim_case(facts, knowledge=True)], ledger_rows=rows), CLAIMANT)

    assert case.status == "cleared"
    assert next(c for c in case.counter if c.kind == "repayment").ref["entry_ids"] == ["GJ-9-0399"]


@needs_pc
@pytest.mark.parametrize("kind,update", [
    ("claimed_by", {"needs_review": True}), ("claimed_by", {"resolution": "id_name_mismatch"}),
    ("claimed_by", {"unverified_quote": True}), ("amount", {"needs_review": True}),
])
def test_claim_resting_on_a_non_established_fact_is_not_ready(kind, update):
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    facts = [f.model_copy(update=update) if f.kind == kind else f for f in facts]
    case = of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT)

    assert case.status not in ("ready", "strong_candidate"), case.components


@needs_pc
def test_knowledge_needs_an_established_message():
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    facts = [f.model_copy(update={"needs_review": True}) if f.kind == "statement" else f for f in facts]
    case = of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT)

    assert case.status == "strong_candidate" and missing(case, "knowledge")


# ---------------------------------------------------------------- culprit B: supplier bank change to his household

E_ORIG, E_COPY, E_COPY2 = "GJ-9-0400", "GJ-9-0401", "GJ-9-0402"
HH_ACCT = "ACCT-777000111222"
SUP_A, SUP_B = ("Brindle Valves Ltd", "supplier-90100"), ("Corwick Tools Inc", "supplier-90101")
STD = ("Old value", "New value")


def change_row(changer, changer_name, record, account, entry, doc, cols=STD, field_name="bank_notice", extra=None):
    old, new = cols
    details = {"Changed by": f"{changer_name} ({changer})", "Record": record, "Field": field_name, old: "", new: account}
    if extra:
        details = extra(record, account)
    return fact(doc, "entry_change_history", "changed_by", changer, changer_name, (entry,), record, value=field_name,
                quote=f"2025-05-02 | {changer_name} ({changer}) | {record} | {field_name} | {account}", details=details)


def payment(entry, account, supplier):
    doc = f"d-pay-{entry}"
    return [fact(doc, "payment_instruction", "payee_account", None, None, (entry,), "PAYREF-9", value=account,
                 quote=f"Beneficiary account: {account}"),
            fact(doc, "payment_instruction", "party", None, supplier[0], (entry,), "PAYREF-9", value=supplier[1],
                 quote=f"Supplier: {supplier[0]} ({supplier[1]})")]


def bank_change(changer=CULPRIT2, changer_name="Rufus A. Kettle", household=("contact", "address"), msg=None,
                suppliers=((SUP_A, E_COPY, "d-bc-a"), (SUP_B, E_COPY2, "d-bc-b")), cols=STD, extra=None,
                holder="Ivy M. Pell", holder_pid=None, holder_doc=True):
    entries = tuple(e for _, e, _ in suppliers)
    out = []
    if "contact" in household:
        out.append(fact("d-pf", "personnel_file", "household_contact", None, "Ivy M. Pell", entries, CULPRIT2,
                        value="partner", quote="Ivy M. Pell | partner | 12 Elm Row; Townley", locator="contacts row 1",
                        details={"Contact": "Ivy M. Pell", "Relationship": "partner", "Address": "12 Elm Row; Townley"}))
    if "address" in household:
        out.append(fact("d-pf", "personnel_file", "address", CULPRIT2, "Rufus A. Kettle", entries, CULPRIT2,
                        value="12 Elm Row; Townley", quote="Home address: 12 Elm Row; Townley", locator="home"))
        out.append(fact("d-ah", "account_holder", "address", None, None, entries, HH_ACCT, value="12 Elm Row; Townley",
                        quote="Holder address: 12 Elm Row; Townley"))
    if holder_doc:
        out.append(fact("d-ah", "account_holder", "account_holder", holder_pid, holder, entries, HH_ACCT,
                        quote=f"Account holder: {holder}", resolution="name"))
    for supplier, entry, doc in suppliers:
        out.append(change_row(changer, changer_name, supplier[1], HH_ACCT, entry, doc, cols, extra=extra))
        out += payment(entry, HH_ACCT, supplier)
    if msg:
        out.append(fact("d-mail2", "entry_correspondence", "sent_message", CULPRIT2, "Rufus A. Kettle", entries,
                        "Mara J. Quell (p-90011)", quote=msg, date="2025-05-03", locator="msg 1"))
    return out


def dup_lead(supplier, entries):
    return Lead(lead_id=f"duplicate_payment-{supplier[1]}", pattern="duplicate_payment", entry_ids=list(entries),
                counterparties=[f"{supplier[0]} ({supplier[1]})"], candidate_person_ids=[AP2, CULPRIT2],
                proving_document_kinds=[], strength=0.8, summary="re-numbered invoice paid twice", innocent_checks=[])


B_LEADS = [dup_lead(SUP_A, (E_ORIG, E_COPY)), dup_lead(SUP_B, (E_COPY2,))]


def b_cases(facts, leads=B_LEADS):
    return [c for c in run(facts, leads=leads) if c.person_id == CULPRIT2]


def assert_arrangement_ready(cases, scheme):
    assert cases and {c.status for c in cases} == {"ready"}, [c.reasons for c in cases]
    for case in cases:
        assert routes(case, "own_benefit") == {"arranged_routing"}
        assert routes(case, "knowledge") == {"self_dealing"}
        assert routes(case, "contradiction") == {"routed_account"}
    assert sorted(e for c in cases for e in c.scheme_entry_ids) == sorted(scheme)


@pytest.mark.parametrize("msg", [
    None, "The supplier has changed bank. The notice is on the supplier record; please use it for the reissued invoices.",
    "Bitte ab sofort die neue Bankverbindung des Lieferanten verwenden.",
])
def test_culprit_b_is_ready_by_self_dealing_in_any_wording(msg):
    assert_arrangement_ready(b_cases(bank_change(msg=msg)), [E_COPY, E_COPY2])


def test_culprit_b_single_routed_payment_is_ready():
    facts = bank_change(suppliers=((SUP_A, E_COPY, "d-bc-a"),))
    assert_arrangement_ready(b_cases(facts, [dup_lead(SUP_A, (E_ORIG, E_COPY))]), [E_COPY])


@pytest.mark.parametrize("cols", [("Previous", "Current"), ("Before", "After"), ("From", "To"),
                                  ("Alter Wert", "Neuer Wert")])
def test_culprit_b_change_log_column_names(cols):
    assert_arrangement_ready(b_cases(bank_change(cols=cols)), [E_COPY, E_COPY2])


def test_culprit_b_change_log_new_value_with_trailing_text():
    extra = lambda record, account: {"Changed by": "x", "Record": record, "Field": "bank",
                                     "Old value": "", "New value": f"{account} (per supplier notice)"}
    assert_arrangement_ready(b_cases(bank_change(extra=extra)), [E_COPY, E_COPY2])


@pytest.mark.parametrize("household", [("contact",), ("address",)])
def test_culprit_b_household_by_contact_or_by_address_alone(household):
    assert_arrangement_ready(b_cases(bank_change(household=household)), [E_COPY, E_COPY2])


def test_culprit_b_holder_name_written_differently_stays_unresolved():
    cases = b_cases(bank_change(household=("contact",), holder="Pell, Ivy M."))

    assert {c.status for c in cases} != {"ready"}
    assert all(any("holder name unresolved" in g for g in c.gaps) for c in cases)


def test_culprit_b_holder_document_naming_him_by_name_only_is_held_for_identity():
    facts = bank_change(household=(), holder="Rufus A. Kettle", holder_pid=CULPRIT2)
    cases = b_cases(facts)

    assert cases and {c.status for c in cases} == {"held"}
    assert all(any(k.kind == "same_name" for k in c.counter) for c in cases)


@pytest.mark.parametrize("own", ["holder", "personnel_file", "payslip"])
def test_culprit_b_routed_to_his_own_current_account(own):
    facts = bank_change(household=(), holder_doc=(own == "holder"), holder="Rufus A. Kettle", holder_pid=CULPRIT2)
    if own == "holder":  # a second attribute confirms the name-resolved holder: the same full home address
        facts += [fact("d-pf", "personnel_file", "address", CULPRIT2, "Rufus A. Kettle", (E_COPY,), CULPRIT2,
                       value="12 Elm Row; Townley", quote="Home address: 12 Elm Row; Townley", locator="home"),
                  fact("d-ah", "account_holder", "address", None, None, (E_COPY,), HH_ACCT, value="12 Elm Row; Townley",
                       quote="Holder address: 12 Elm Row; Townley")]
    if own == "personnel_file":
        facts.append(fact("d-pf", "personnel_file", "bank_account", CULPRIT2, "Rufus A. Kettle", (E_COPY,), CULPRIT2,
                          value=HH_ACCT, quote=f"Payroll account: {HH_ACCT}", locator="payroll account"))
    if own == "payslip":
        facts.append(fact("d-slip-own", "payslip", "payee_account", CULPRIT2, "Rufus A. Kettle", ("GJ-9-0999",),
                          "SLIP-1", value=HH_ACCT, quote=f"Paid to account: {HH_ACCT}"))
    assert_arrangement_ready(b_cases(facts), [E_COPY, E_COPY2])


def test_culprit_b_variant_change_entered_by_someone_else_is_not_ready():
    cases = b_cases(bank_change(changer=AP2, changer_name="Mara J. Quell"))

    assert cases and all(c.status != "ready" and missing(c, "own benefit") for c in cases)


def test_change_history_row_is_not_a_payment():
    facts = bank_change() + [fact("d-vch", "vendor_change_history", "payee_account", None, None, ("GJ-9-0403",),
                                  SUP_A[1], value=HH_ACCT, quote=f"remittance account {HH_ACCT}")]
    cases = b_cases(facts, [dup_lead(SUP_A, (E_ORIG, E_COPY, "GJ-9-0403")), dup_lead(SUP_B, (E_COPY2,))])

    assert "GJ-9-0403" not in {e for c in cases for e in c.scheme_entry_ids}
    assert "GJ-9-0403" in {e for c in cases for e in c.related_entry_ids}


# ---------------------------------------------------------------- culprit C: ghost employees he created

GHOST1, GHOST2 = "p-90050", "p-90051"
OWN_OLD = "ACCT-555000111999"


def ghost_facts(creator=HRAPP, creator_name="Talia S. Ferro", created="created", n_pay=6, ghosts=(GHOST1, GHOST2),
                details=None, own_slip=True):
    entries = [f"GJ-9-05{n:02d}" for n in range(n_pay)]
    out = [
        fact("d-pf3", "personnel_file", "household_contact", None, "Ivy M. Pell", ("GJ-9-0490",), HRAPP, value="partner",
             quote="Ivy M. Pell | partner | 4 Mill Lane; Townley", locator="contacts row 1",
             details={"Contact": "Ivy M. Pell", "Relationship": "partner", "Address": "4 Mill Lane; Townley"}),
        fact("d-ah3", "account_holder", "account_holder", None, "Ivy M. Pell", tuple(entries), HH_ACCT,
             quote="Account holder: Ivy M. Pell"),
    ]
    out.append(fact("d-pf3", "personnel_file", "address", HRAPP, "Talia S. Ferro", ("GJ-9-0490",), HRAPP,
                    value="4 Mill Lane; Townley", quote="Home address: 4 Mill Lane; Townley", locator="home"))
    for n, ghost in enumerate(ghosts):  # the ghosts' own personnel files (held; no household link)
        out.append(fact(f"d-pf-{ghost}", "personnel_file", "address", ghost, None, (entries[0],), ghost,
                        value=f"{20 + n} Quarry Road; Eastmere", quote=f"Home address: {20 + n} Quarry Road; Eastmere",
                        locator="home"))
    if own_slip:  # his own regular January pay went to OWN_OLD
        out.append(fact("d-own-slip", "payslip", "payee_account", HRAPP, "Talia S. Ferro", ("GJ-9-0490",), "SLIP-JAN",
                        value=OWN_OLD, quote=f"Paid to account: {OWN_OLD}"))
    for ghost, doc in zip(ghosts, ("d-hr-1", "d-hr-2")):
        d = details(ghost) if details else {"Changed by": f"{creator_name} ({creator})", "Record": ghost,
                                            "Field": "record", "Old value": "", "New value": created}
        out.append(fact(doc, "entry_change_history", "changed_by", creator, creator_name, tuple(entries), ghost,
                        value="record", quote=f"2025-05-07 | {creator_name} ({creator}) | {ghost} | record | {created}",
                        details=d))
    accounts = {GHOST1: HH_ACCT, GHOST2: OWN_OLD}  # one ghost paid to his partner's account, one to his own old one
    for i, entry in enumerate(entries):
        ghost = ghosts[i % len(ghosts)]
        account = accounts[ghost]
        out.append(fact(f"d-slip-{entry}", "payslip", "payee_account", ghost, None, (entry,), f"SLIP-{entry}",
                        value=account, quote=f"Paid to account: {account}"))
    return out, entries


def ghost_people():
    people = staff()
    return PeopleGraph(people.persons() + [Person(person_id=GHOST1, name="Kenji W. Evers", title="Technician"),
                                           Person(person_id=GHOST2, name="Wei T. Crom", title="Engineer")], [], [], [])


def ghost_cases(facts, entries):
    ld = Lead(lead_id="ghost_payroll-1", pattern="ghost_payroll", entry_ids=list(entries) + ["GJ-9-0490"],
              counterparties=[], candidate_person_ids=[HRAPP, PAYADMIN], proving_document_kinds=[], strength=0.7,
              summary="pay far above grade, identical timesheets", innocent_checks=[])
    return run(facts, leads=[ld], people=ghost_people())


@pytest.mark.parametrize("created", ["created", "record created", "added to payroll"])
def test_culprit_c_creator_is_ready_in_any_wording(created):
    facts, entries = ghost_facts(created=created)
    case = of(ghost_cases(facts, entries), HRAPP)

    assert case.status == "ready", case.reasons
    assert routes(case, "own_benefit") == {"arranged_routing"} and routes(case, "knowledge") == {"self_dealing"}
    assert sorted(case.scheme_entry_ids) == sorted(entries)
    assert "GJ-9-0490" not in case.scheme_entry_ids  # his own January salary is never a scheme entry


def test_culprit_c_action_column_marks_creation():
    facts, entries = ghost_facts(details=lambda g: {"Changed by": "Talia S. Ferro (p-90016)", "Record": g,
                                                     "Action": "created"})
    assert of(ghost_cases(facts, entries), HRAPP).status == "ready"


def test_culprit_c_single_ghost_single_payslip_is_ready():
    facts, entries = ghost_facts(n_pay=1, ghosts=(GHOST1,))
    case = of(ghost_cases(facts, entries), HRAPP)

    assert case.status == "ready" and case.scheme_entry_ids == entries
    assert routes(case, "knowledge") == {"self_dealing"}


def test_culprit_c_own_former_account_must_be_an_established_link():
    facts, entries = ghost_facts(ghosts=(GHOST2,), n_pay=2)
    facts = [f for f in facts if f.kind not in ("household_contact",)]
    facts.append(fact("d-pf3", "personnel_file", "address", HRAPP, "Talia S. Ferro", ("GJ-9-0490",), HRAPP,
                      value="4 Mill Lane; Townley", quote="Home address: 4 Mill Lane; Townley", locator="home"))
    ok = of(ghost_cases(facts, entries), HRAPP)
    bad_facts = [f.model_copy(update={"resolution": "id_name_mismatch"}) if f.document_id == "d-own-slip" else f
                 for f in facts]
    bad = of(ghost_cases(bad_facts, entries), HRAPP)

    assert ok.status == "ready"
    assert bad.status != "ready" and missing(bad, "own benefit")


def test_culprit_c_variant_records_created_by_someone_else():
    facts, entries = ghost_facts(creator=PAYADMIN, creator_name="Jory M. Calder")
    case = of(ghost_cases(facts, entries), HRAPP)

    assert case.status != "ready" and missing(case, "own benefit")


def test_at_request_of_never_makes_the_named_person_an_arranger_on_the_clerks_text_alone():
    facts, entries = ghost_facts(creator=PAYADMIN, creator_name="Jory M. Calder",
                                 created="created at request of Talia S. Ferro (p-90016)")
    cases = ghost_cases(facts, entries)

    assert of(cases, HRAPP).status in ("open", "strong_candidate")  # I5: at most a strong candidate
    assert of(cases, PAYADMIN).status != "ready"


def test_at_request_of_with_the_requesters_own_signed_request_is_ready():
    facts, entries = ghost_facts(creator=PAYADMIN, creator_name="Jory M. Calder",
                                 created="created at request of Talia S. Ferro (p-90016)")
    for ghost, doc in ((GHOST1, "d-req-1"), (GHOST2, "d-req-2")):
        facts.append(fact(doc, "hr_request", "requested_by", HRAPP, "Talia S. Ferro", tuple(entries), ghost,
                          quote=f"New starter {ghost} requested by: Talia S. Ferro (p-90016)"))
    case = of(ghost_cases(facts, entries), HRAPP)

    assert case.status == "ready", case.reasons
    assert routes(case, "knowledge") == {"self_dealing"}


# ---------------------------------------------------------------- reviewer probes: ordinary household banking

X, XN, Y, YN = HOLDER, "Petra L. Wynn", LEAVER, "Elias K. Dorne"
JOINT = "ACCT-630000000777"


def employee_docs(pid, name, other, rel, entries, changer=None):
    out = [
        fact(f"d-pf-{pid}", "personnel_file", "bank_account", pid, name, (entries[0],), pid, value=JOINT,
             quote=f"Payroll account: {JOINT}", locator="payroll account"),
        fact(f"d-pf-{pid}", "personnel_file", "address", pid, name, (entries[0],), pid, value="9 Weaver Road; Wexcombe",
             quote="Home address: 9 Weaver Road; Wexcombe", locator="home"),
        fact(f"d-pf-{pid}", "personnel_file", "household_contact", None, other, (entries[0],), pid, value=rel,
             quote=f"{other} | {rel} | 9 Weaver Road; Wexcombe", locator="contacts row 1",
             details={"Contact": other, "Relationship": rel, "Address": "9 Weaver Road; Wexcombe"}),
    ]
    who, wname = changer or (pid, name)
    out.append(change_row(who, wname, pid, JOINT, entries[0], f"d-ch-{pid}", field_name="payroll_bank_ref"))
    for i, e in enumerate(entries):
        out.append(fact(f"d-slip-{e}", "payslip", "payee_account", pid, name, (e,), f"PAYSLIP-{e}", value=JOINT,
                        quote=f"Paid to account: {JOINT}", locator="account"))
    return out


def holder_doc(name, pid=None, entries=("GJ-9-1100",)):
    return [fact("d-ah-joint", "account_holder", "account_holder", pid, name, entries, JOINT,
                 quote=f"Account holder: {name}", resolution="name"),
            fact("d-ah-joint", "account_holder", "address", None, None, entries, JOINT, value="9 Weaver Road; Wexcombe",
                 quote="Holder address: 9 Weaver Road; Wexcombe")]


XE, YE = [f"GJ-9-11{n:02d}" for n in range(3)], [f"GJ-9-12{n:02d}" for n in range(3)]


def household_end_to_end(facts, people=None):
    people = people or staff()
    leads = [Lead(lead_id="ghost_payroll-x", pattern="ghost_payroll", entry_ids=XE + YE, counterparties=[],
                  candidate_person_ids=[X, Y, PAYADMIN], proving_document_kinds=[], strength=0.5, summary="x",
                  innocent_checks=[])]
    return build_cases(leads, facts, people, mismatches=run_crosschecks(facts, None, people), received=received(facts))


def test_spouses_each_setting_their_own_pay_to_a_joint_account_are_not_ready():
    cases = household_end_to_end(employee_docs(X, XN, YN, "spouse", XE) + employee_docs(Y, YN, XN, "spouse", YE))

    assert all(c.status != "ready" for c in cases if c.person_id in (X, Y))
    assert all("own_benefit" not in c.component_names() for c in cases if c.person_id in (X, Y))


def test_own_pay_to_partners_account_is_not_own_benefit():
    facts = employee_docs(Y, YN, "Greta H. Dorne", "spouse", YE) + holder_doc("Greta H. Dorne", entries=(YE[0],))
    cases = household_end_to_end(facts)

    assert of(cases, Y).status != "ready" and "own_benefit" not in of(cases, Y).component_names()


def test_spouse_on_staff_named_as_holder_is_not_ready():
    facts = employee_docs(X, XN, YN, "spouse", XE) + employee_docs(Y, YN, XN, "spouse", YE) + holder_doc(XN, X, (YE[0],))

    assert all(c.status != "ready" for c in household_end_to_end(facts) if c.person_id in (X, Y))


# ---------------------------------------------------------------- the six decoys

SEV = "GJ-9-0600"
H_ACCT = "ACCT-630000000001"


def household_decoy_facts():
    e = (SEV,)
    return [
        fact("d-slip", "payslip", "payee_account", LEAVER, "Elias K. Dorne", e, "SLIP-1", value=H_ACCT,
             quote=f"Paid to account: {H_ACCT}"),
        fact("d-ah", "account_holder", "account_holder", HOLDER, "Petra L. Wynn", e, H_ACCT, resolution="name",
             quote="Account holder: Petra L. Wynn"),
        fact("d-ah", "account_holder", "address", None, None, e, H_ACCT, value="9 Weaver Road; Wexcombe",
             quote="Holder address: 9 Weaver Road; Wexcombe"),
        fact("d-pfl", "personnel_file", "address", LEAVER, "Elias K. Dorne", e, LEAVER, value="9 Weaver Road; Wexcombe",
             quote="Home address: 9 Weaver Road; Wexcombe", locator="home"),
        fact("d-pfl", "personnel_file", "household_contact", None, "Petra L. Wynn", e, LEAVER, value="spouse",
             quote="Petra L. Wynn | spouse | 9 Weaver Road; Wexcombe", locator="contacts row 1",
             details={"Contact": "Petra L. Wynn", "Relationship": "spouse", "Address": "9 Weaver Road; Wexcombe"}),
        fact("d-hist", "entry_change_history", "approved_by", HRAPP, "Talia S. Ferro", e, SEV,
             quote="severance_agreement | 2025-03-30 | 3412.37 | Talia S. Ferro (p-90016)", locator="hr row 1",
             details={"HR action": "severance_agreement", "Amount": "3412.37", "Approved by": "Talia S. Ferro (p-90016)"}),
    ]


def test_decoy_household_account_holder_is_cleared():
    facts = household_decoy_facts()
    held = mismatch("payee_account_held_by_other", facts[:2], [], {}, context=[LEAVER, HOLDER],
                    checks=[HOUSEHOLD, NOT_ARRANGED, MISSING])
    case = of(run(facts, [held], leads=[lead(pattern="ghost_payroll", entries=(SEV,), counterparties=[],
                                            candidates=(HOLDER,), checks=())]), HOLDER)

    assert case.status == "cleared", case.reasons
    assert missing(case, "own benefit")
    assert {c.kind for c in case.counter if c.clears} >= {"household", "hr_action"}


def buyer_facts(msg=None):
    e = ("GJ-9-0700",)
    out = [fact("d-po7", "purchase_order", "requested_by", BUYER, "Gideon F. Harl", e, "PO-7", quote="Requested by: G"),
           fact("d-gr7", "goods_receipt", "received_by", BUYER, "Gideon F. Harl", e, "PO-7", quote="Accepted by: G"),
           fact("d-ch7", "entry_change_history", "onboarded_by", BUYER, "Gideon F. Harl", e, quote="Onboarded by: G"),
           fact("d-reg7", "registry_extract", "owner_of", None, "Ansel Q. Morrow", e, "Fenmoor Legal LLP",
                value="100 percent", quote="Ansel Q. Morrow | 100 percent")]
    if msg:
        out.append(fact("d-cor7", "entry_correspondence", "sent_message", BUYER, "Gideon F. Harl", e, "AP", quote=msg))
    return out


@pytest.mark.parametrize("msg", [None, "It was a services order; I signed the completion sheet myself. Please pay today."])
def test_decoy_buyer_who_accepted_his_own_services_order_is_not_ready(msg):
    facts = buyer_facts(msg)
    m = mismatch("requester_accepted_no_stores", facts[:2], [BUYER], {BUYER: {"knowledge": bool(msg)}}, contradiction=0.0,
                 checks=[DELEGATION, MISSING, "non-stock purchase: services may have no stores log"])
    case = of(run(facts, [m]), BUYER)

    assert case.status in ("open", "cleared")
    assert missing(case, "contradiction") and missing(case, "own benefit")


@pytest.mark.parametrize("keyed", [False, True])
def test_decoy_ap_clerk_with_unexplained_overrides_is_not_ready(keyed):
    entries = [f"GJ-9-08{n:02d}" for n in range(6)]
    facts = []
    for entry in entries:
        facts += [fact(f"d-v-{entry}", "ap_voucher", "prepared_by", AP2, "Mara J. Quell", (entry,), quote="Prepared by: M"),
                  fact(f"d-v-{entry}", "ap_voucher", "overridden_by", AP2, "Mara J. Quell", (entry,), entry,
                       quote="Duplicate check overridden by: Mara J. Quell (p-90011)", details={"Override reason": ""})]
        if keyed:  # she keyed the supplier's own account by hand
            facts += [fact(f"d-ps-{entry}", "payee_setup", "entered_by", AP2, "Mara J. Quell", (entry,),
                           "ACCT-111222333444", quote="Account entered on that payment by: Mara"),
                      fact("d-ahs", "account_holder", "account_holder", None, "Some Other Holder", (entry,),
                           "ACCT-111222333444", quote="Account holder: Some Other Holder")]
    dup = Lead(lead_id="duplicate_payment-x", pattern="duplicate_payment", entry_ids=entries,
               counterparties=[f"{SUPPLIER} ({SUPPLIER_ID})"], candidate_person_ids=[AP2], proving_document_kinds=[],
               strength=0.86, innocent_checks=[], summary="re-keyed duplicates")
    case = of(run(facts, leads=[dup]), AP2)

    assert case.status == "open"
    assert missing(case, "own benefit") and missing(case, "contradiction")  # a keyed account alone is no contradiction
    assert "overrode a control" in case.not_to_blame


def test_decoy_self_approval_under_a_delegation_is_cleared():
    wires = ["GJ-9-0900", "GJ-9-0901"]
    facts = []
    for entry in wires:
        facts += [
            fact(f"d-w-{entry}", "wire_instruction", "prepared_by", FINMGR, "Cassius D. Rowe", (entry,), quote="Prep: C"),
            fact(f"d-w-{entry}", "wire_instruction", "approved_by", FINMGR, "Cassius D. Rowe", (entry,), quote="Appr: C"),
            fact(f"d-ps-{entry}", "payee_setup", "entered_by", FINMGR, "Cassius D. Rowe", (entry,), "ACCT-909090909090",
                 quote="Account entered on that payment by: Cassius D. Rowe"),
            fact("d-ah9", "account_holder", "account_holder", None, "Orwell Freight Partners", (entry,),
                 "ACCT-909090909090", quote="Account holder: Orwell Freight Partners"),
        ]
    lead_ = Lead(lead_id="self_or_over_limit-1", pattern="self_or_over_limit", entry_ids=wires, counterparties=[],
                 candidate_person_ids=[FINMGR], proving_document_kinds=[], strength=0.7, innocent_checks=[],
                 summary="self-approved wires, one above limit")
    delegation = {"from": f"Lena V. Ostrom ({CFO})", "to": f"Cassius D. Rowe ({FINMGR})", "valid_from": "2025-01-01",
                  "valid_to": "2025-12-31", "scope": "standing payment approval"}
    ledger = {w: EntryPeople(FINMGR, FINMGR, f"2025-06-0{i + 1}") for i, w in enumerate(wires)}
    case = of(run(facts, leads=[lead_], people=staff(delegations=[delegation]), entry_people=ledger), FINMGR)

    assert case.status == "cleared", case.reasons
    assert "contradiction" not in case.component_names()
    assert any(c.kind == "delegation" and c.clears for c in case.counter)


@pytest.mark.parametrize("own_account", [False, True])
def test_decoy_threshold_structuring_stays_open(own_account):
    entries = [f"GJ-9-10{n:02d}" for n in range(8)]
    facts = []
    for entry in entries:
        facts += [fact(f"d-c-{entry}", "claim_form", "claimed_by", ALLOW, "Nina P. Sorrel", (entry,), quote="Claimed by: N"),
                  fact(f"d-c-{entry}", "claim_form", "amount", None, None, (entry,), value="489.00", quote="Allowance 489.00"),
                  fact(f"d-c-{entry}", "claim_form", "payee_account", ALLOW, "Nina P. Sorrel", (entry,), "EC",
                       value="ACCT-123123123123", quote="Reimbursed to account: ACCT-123123123123"),
                  fact(f"d-c-{entry}", "claim_form", "approved_by", ALLOWMGR, "Hector B. Lanne", (entry,), quote="Appr")]
    if own_account:  # she set her own reimbursement account: ordinary
        facts += [change_row(ALLOW, "Nina P. Sorrel", ALLOW, "ACCT-123123123123", entries[0], "d-chA",
                             field_name="expense_bank_ref"),
                  fact("d-ahA", "account_holder", "account_holder", ALLOW, "Nina P. Sorrel", (entries[0],),
                       "ACCT-123123123123", quote="Account holder: Nina P. Sorrel", resolution="name")]
    split = Lead(lead_id="split_under_limit-allow", pattern="split_under_limit", entry_ids=entries, counterparties=[],
                 candidate_person_ids=[ALLOW, ALLOWMGR], proving_document_kinds=[], strength=0.9, innocent_checks=[],
                 summary="allowances just under the second-approval threshold")
    case = of(run(facts, leads=[split]), ALLOW)

    assert case.status == "open"
    assert missing(case, "contradiction") and missing(case, "own benefit")


@pytest.mark.parametrize("msg", [None, "The customer has asked us to bill the order this month."])
def test_decoy_sales_rep_with_a_motive_only_stays_open(msg):
    entries = [f"GJ-9-14{k:02d}" for k in range(4)]
    facts = [fact("d-inc", "incentive_statement", "field", ALLOW, "Nina P. Sorrel", (entries[0],), "INC-1",
                  value="100.14", quote="Attainment: 100.14% of target", locator="attainment")]
    facts += [fact(f"d-ci-{e}", "customer_invoice", "sales_rep", ALLOW, "Nina P. Sorrel", (e,), "INV-1",
                   quote="Account rep: Nina P. Sorrel (p-90021)") for e in entries]
    if msg:
        facts.append(fact("d-cs", "entry_correspondence", "sent_message", ALLOW, "Nina P. Sorrel", (entries[0],), "AP",
                          quote=msg))
    ld = Lead(lead_id="period_end_sales-1", pattern="period_end_sales", entry_ids=entries, counterparties=[],
              candidate_person_ids=[ALLOW], proving_document_kinds=[], strength=0.6, innocent_checks=[], summary="late")
    case = of(run(facts, leads=[ld], motive_fact_ids={facts[0].fact_id}), ALLOW)

    assert case.status == "open"
    assert "decision" not in case.component_names()


# ---------------------------------------------------------------- hypotheses, counters, LLM, points


def test_group_leads_by_counterparty_and_pattern():
    a, b = lead(entries=(INV, PAY), lead_id="a"), lead(entries=("GJ-9-0003",), lead_id="b")
    c, d = lead(pattern="duplicate_payment", lead_id="c"), lead(counterparties=[], lead_id="d")

    hyps = group_leads([a, b, c, d])

    assert len(hyps) == 3
    fast = next(h for h in hyps if h.lead_ids == ["a", "b"])
    assert fast.subject_id == SUPPLIER_ID and fast.subject_kind == "supplier" and fast.scheme == "fast_payment"
    assert next(h for h in hyps if h.lead_ids == ["c"]).scheme == "duplicate_payments"


@needs_pc
def test_mismatch_attaches_to_the_lead_sharing_its_entry_or_stands_alone():
    facts = claim_facts()
    m = claim_case(facts, knowledge=False)
    shared = run(facts, [m], leads=[lead(entries=(CLAIM,), candidates=())])

    assert len({c.hypothesis_id for c in shared}) == 1
    assert of(run(facts, [m]), CLAIMANT).hypothesis.scheme == "expense_claims"


def test_approver_only_with_violation_stays_open():
    split = lead(pattern="split_under_limit", candidates=(APPROVER, CLERK), checks=())
    case = field_guide(facts=[], leads=[split])[APPROVER]

    assert case.status == "open" and case.not_to_blame is None


def test_no_cash_motive_fact_and_instruction_without_a_contradiction_stay_open():
    # route B: a flagged motive fact plus an instruction is neither B1 nor B2; nothing is shown as a candidate
    period = lead(pattern="period_end_sales", candidates=(MANAGER,), checks=())
    instruction = fact("d-jv", "journal_voucher", "requested_by", MANAGER, "Wren P. Halvard", quote="Requested by: W")
    motive = fact("d-board", "board_papers", "statement", None, None, quote="Bonus depends on the year-end target.")
    case = field_guide(facts=[instruction, motive], leads=[period], motive_fact_ids={motive.fact_id})[MANAGER]

    assert case.status == "open" and missing(case, "contradiction") and not gate(case)[0]


class FakeLlm:
    def __init__(self, explanations):
        self.explanations = explanations
        self.calls = []

    def extract(self, parts, schema: type[BaseModel]):
        self.calls.append(parts)
        return schema(explanations=self.explanations)


def test_counter_check_holds_and_only_an_auditor_releases():
    case = assert_ready_b()
    llm = FakeLlm(["The supplier may have asked for payment into a factoring account."])

    assert counter_check(case, llm) == llm.explanations
    assert case.status == "held" and not gate(case)[0]
    answer_counter(case, next(c.counter_id for c in case.counter if c.kind == "llm_explanation"), "No factoring agreement.")
    assert case.status == "ready"
    assert counter_check(case, None) == []


def assert_ready_b():
    case = b_cases(bank_change())[0]
    assert case.status == "ready"
    return case


def test_counter_check_never_makes_a_case_ready():
    case = field_guide()[CLERK]
    counter_check(case, FakeLlm(["Clerk followed the standard process."]))

    assert case.status == "held"


def test_evidence_carries_routes_and_scheme_entries():
    case = assert_ready_b()
    items = case.evidence()

    assert items and all(isinstance(i, EvidenceItem) for i in items)
    assert any(i.level == 4 and "routed" in i.summary.lower() for i in items)
    assert case.evidence_points() > 0


def test_evidence_points_caps():
    def item(level):
        return EvidenceItem(kind="supporting", source="history", level=level, summary="x", ref={})

    assert evidence_points([item(1)] * 5) == 2
    assert evidence_points([item(2)] * 5) == 6
    assert evidence_points([item(1)] * 5 + [item(2)] * 5 + [item(3), item(4)]) == 2 + 6 + 9 + 27


def test_look_alike_ap_clerk_entering_a_suppliers_bank_change_is_not_ready():
    entries = ("GJ-9-1500", "GJ-9-1501", "GJ-9-1502")
    facts = [change_row(AP2, "Mara J. Quell", SUP_A[1], "ACCT-444555666777", entries[0], "d-bcx"),
             fact("d-ahx", "account_holder", "account_holder", None, "Marek D. Ostrom", entries, "ACCT-444555666777",
                  quote="Account holder: Marek D. Ostrom")]
    for e in entries:
        facts += payment(e, "ACCT-444555666777", SUP_A)
    case = of(run(facts, leads=[dup_lead(SUP_A, entries)]), AP2)

    assert case.status != "ready" and missing(case, "own benefit")


def test_look_alike_hr_creating_a_new_hire_paid_to_her_own_account_is_not_ready():
    new = "p-90060"
    people = PeopleGraph(staff().persons() + [Person(person_id=new, name="Dana Q. Reyes", title="Engineer")], [], [], [])
    entries = [f"GJ-9-16{k:02d}" for k in range(4)]
    facts = [fact("d-hrn", "entry_change_history", "changed_by", HRAPP, "Talia S. Ferro", tuple(entries), new,
                  value="record", quote="Talia created record",
                  details={"Record": new, "Field": "record", "Old value": "", "New value": "created"}),
             fact("d-ahn", "account_holder", "account_holder", new, "Dana Q. Reyes", tuple(entries), "ACCT-321321321321",
                  quote="Account holder: Dana Q. Reyes", resolution="name")]
    facts += [fact(f"d-slip-{e}", "payslip", "payee_account", new, "Dana Q. Reyes", (e,), f"SLIP-{e}",
                   value="ACCT-321321321321", quote="Paid to account: ACCT-321321321321") for e in entries]
    ld = Lead(lead_id="ghost_payroll-9", pattern="ghost_payroll", entry_ids=entries, counterparties=[],
              candidate_person_ids=[HRAPP, new], proving_document_kinds=[], strength=0.6, innocent_checks=[], summary="x")
    cases = run(facts, leads=[ld], people=people)

    assert of(cases, HRAPP).status != "ready" and of(cases, new).status != "ready"


def test_change_row_shaped_payee_fact_is_not_a_payment():
    row = fact("d-vch", "vendor_change_history", "payee_account", None, None, ("GJ-9-0403",), SUP_A[1], value=HH_ACCT,
               quote=f"2025-01-22 | ACCT-1 | {HH_ACCT}", details={"Changed on": "2025-01-22", "Old account": "ACCT-100200300400",
                                                                "New account": HH_ACCT})
    party = fact("d-vch", "vendor_change_history", "party", None, SUP_A[0], ("GJ-9-0403",), SUP_A[1], value=SUP_A[1],
                 quote=f"Supplier: {SUP_A[0]}")
    cases = b_cases(bank_change() + [row, party], [dup_lead(SUP_A, (E_ORIG, E_COPY, "GJ-9-0403")), dup_lead(SUP_B, (E_COPY2,))])

    assert "GJ-9-0403" not in {e for c in cases for e in c.scheme_entry_ids}


def test_own_pay_cited_by_a_mismatch_is_never_a_scheme_entry():
    facts, entries = ghost_facts()
    own = next(f for f in facts if f.document_id == "d-own-slip")
    ghost_slip = next(f for f in facts if f.document_id == f"d-slip-{entries[1]}")
    m = mismatch("payee_account_held_by_other", [own, ghost_slip], [HRAPP], {HRAPP: {"benefit": True}},
                 entries=[entries[1], "GJ-9-0490"])
    ld = Lead(lead_id="ghost_payroll-1", pattern="ghost_payroll", entry_ids=list(entries) + ["GJ-9-0490"],
              counterparties=[], candidate_person_ids=[HRAPP], proving_document_kinds=[], strength=0.7, summary="x",
              innocent_checks=[])
    case = of(run(facts, [m], leads=[ld], people=ghost_people()), HRAPP)

    assert case.status == "ready" and "GJ-9-0490" not in case.scheme_entry_ids
    assert all("GJ-9-0490" not in c.scheme_entry_ids for c in case.components)


def test_entry_that_pays_the_person_is_excluded_even_when_another_fact_on_it_is_ambiguous():
    facts, entries = ghost_facts()
    own = next(f for f in facts if f.document_id == "d-own-slip")
    junk = fact("d-ps-own", "payee_setup", "payee_name", None, "name as keyed on the payment", ("GJ-9-0490",), OWN_OLD,
                quote="Payee name as keyed: name as keyed on the payment")
    ghost_slip = next(f for f in facts if f.document_id == f"d-slip-{entries[1]}")
    m = mismatch("payee_account_held_by_other", [own, junk, ghost_slip], [HRAPP], {HRAPP: {"benefit": True}},
                 entries=[entries[1], "GJ-9-0490"])
    case = of(run(facts + [junk], [m], people=ghost_people()), HRAPP)

    assert "GJ-9-0490" not in case.scheme_entry_ids


# ---------------------------------------------------------------- review 2: a household member keyed the record (C1)

ADDR = "9 Weaver Road; Wexcombe"
OWNA = "ACCT-630000000888"


def employee(pid, name, account, entries, contact=None, rel="spouse", addr=ADDR, changer=None, creator=None):
    out = [fact(f"d-pf-{pid}", "personnel_file", "bank_account", pid, name, (entries[0],), pid, value=account,
                quote=f"Payroll account: {account}", locator="payroll account")]
    if addr:
        out.append(fact(f"d-pf-{pid}", "personnel_file", "address", pid, name, (entries[0],), pid, value=addr,
                        quote=f"Home address: {addr}", locator="home"))
    if contact:
        out.append(fact(f"d-pf-{pid}", "personnel_file", "household_contact", None, contact, (entries[0],), pid, value=rel,
                        quote=f"{contact} | {rel} | {addr}", locator="contacts row 1",
                        details={"Contact": contact, "Relationship": rel, "Address": addr or ""}))
    if changer:
        out.append(change_row(changer[0], changer[1], pid, account, entries[0], f"d-ch-{pid}", field_name="payroll_bank_ref"))
    if creator:
        out.append(fact(f"d-cr-{pid}", "entry_change_history", "changed_by", creator[0], creator[1], (entries[0],), pid,
                        value="record", quote=f"{creator[1]} ({creator[0]}) | {pid} | record | created",
                        details={"Changed by": f"{creator[1]} ({creator[0]})", "Record": pid, "Field": "record",
                                 "Old value": "", "New value": "created"}))
    out += [fact(f"d-slip-{e}", "payslip", "payee_account", pid, name, (e,), f"PAYSLIP-{e}", value=account,
                 quote=f"Paid to account: {account}", locator="account") for e in entries]
    return out


def holder(account, name, pid=None, entries=("GJ-9-1200",), addr=ADDR):
    out = [fact(f"d-ah-{account}", "account_holder", "account_holder", pid, name, entries, account,
                quote=f"Account holder: {name}", resolution="name")]
    if addr:
        out.append(fact(f"d-ah-{account}", "account_holder", "address", None, None, entries, account, value=addr,
                        quote=f"Holder address: {addr}"))
    return out


def payroll_lead(entries, candidates):
    return [Lead(lead_id="payroll_outliers-x", pattern="payroll_outliers", entry_ids=list(entries), counterparties=[],
                 candidate_person_ids=list(candidates), proving_document_kinds=[], strength=0.5, summary="x",
                 innocent_checks=[])]


@pytest.mark.parametrize("n", [3, 1])
def test_payroll_admin_keying_his_wifes_own_account_is_not_ready(n):
    facts = (employee(Y, YN, OWNA, YE[:n], changer=(PAYADMIN, "Jory M. Calder"))
             + employee(PAYADMIN, "Jory M. Calder", "ACCT-111000111000", ["GJ-9-1300"], contact=YN) + holder(OWNA, YN, Y))
    case = of(run(facts, leads=payroll_lead(YE, [PAYADMIN, Y])), PAYADMIN)

    assert case.status != "ready" and missing(case, "own benefit")
    assert any("conflict of interest" in g for g in case.gaps)


def test_spouse_in_payroll_keying_both_changes_to_a_joint_account_is_not_ready():
    facts = (employee(Y, YN, JOINT, YE, changer=(PAYADMIN, "Jory M. Calder"))
             + employee(PAYADMIN, "Jory M. Calder", JOINT, ["GJ-9-1300"], contact=YN, changer=(PAYADMIN, "Jory M. Calder")))
    case = of(run(facts, leads=payroll_lead(YE, [PAYADMIN, Y])), PAYADMIN)

    assert case.status != "ready" and missing(case, "own benefit")


@pytest.mark.parametrize("with_holder", [True, False])
def test_hr_parent_creating_her_adult_childs_record_is_not_ready(with_holder):
    facts = (employee(Y, YN, OWNA, YE, creator=(HRAPP, "Talia S. Ferro"))
             + employee(HRAPP, "Talia S. Ferro", "ACCT-222000222000", ["GJ-9-1300"], contact=YN, rel="child"))
    if with_holder:
        facts += holder(OWNA, YN, Y)
    case = of(run(facts, leads=payroll_lead(YE, [HRAPP, Y])), HRAPP)

    assert case.status != "ready" and missing(case, "own benefit")


def test_same_street_in_another_town_is_not_a_household():
    facts = (employee(Y, YN, OWNA, YE, changer=(PAYADMIN, "Jory M. Calder"), addr="12 Elm Row; Marston")
             + employee(PAYADMIN, "Jory M. Calder", "ACCT-111000111000", ["GJ-9-1300"], addr="12 Elm Row; Townley")
             + holder(OWNA, "Greta H. Moss", addr="12 Elm Row; Marston"))
    case = of(run(facts, leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status != "ready" and "own_benefit" not in case.component_names()


def test_clerk_keying_her_sole_trader_spouses_own_account_is_not_ready():
    sole = ("Ivy M. Pell", "supplier-90300")
    facts = [fact("d-pfc", "personnel_file", "household_contact", None, "Ivy M. Pell", (E_COPY,), AP2, value="spouse",
                  quote="Ivy M. Pell | spouse", details={"Contact": "Ivy M. Pell", "Relationship": "spouse",
                                                         "Address": "12 Elm Row; Townley"}),
             fact("d-ah", "account_holder", "account_holder", None, "Ivy M. Pell", (E_COPY,), HH_ACCT,
                  quote="Account holder: Ivy M. Pell"),
             change_row(AP2, "Mara J. Quell", sole[1], HH_ACCT, E_COPY, "d-bc-s")] + payment(E_COPY, HH_ACCT, sole)
    ld = Lead(lead_id="fast_payment-s", pattern="fast_payment", entry_ids=[E_COPY], counterparties=[f"{sole[0]} ({sole[1]})"],
              candidate_person_ids=[AP2], proving_document_kinds=[], strength=0.5, innocent_checks=[], summary="x")
    disclosure = {"filed_on": "2024-03-01", "employee": f"Mara J. Quell ({AP2})", "supplier": sole[0],
                  "supplier_id": sole[1], "nature": "spouse is the supplier"}
    declared = of(run(facts, leads=[ld], people=staff([disclosure]), entry_people={E_COPY: EntryPeople(AP2, APPROVER, "2025-02-13")}), AP2)
    undeclared = of(run(facts, leads=[ld]), AP2)

    assert declared.status == "cleared"
    assert undeclared.status != "ready" and missing(undeclared, "own benefit")


def test_holder_who_keyed_her_husbands_severance_account_is_not_ready():
    facts = household_decoy_facts() + [change_row(HOLDER, "Petra L. Wynn", LEAVER, H_ACCT, SEV, "d-hist2",
                                                  field_name="payroll_bank_ref")]
    case = of(run(facts, leads=payroll_lead([SEV], [HOLDER])), HOLDER)

    assert case.status != "ready"
    household = [c for c in case.counter if c.kind == "household"]
    assert household and not any(c.answered_by for c in household)  # never auto-answered


# ---------------------------------------------------------------- review 2: reversal, repayment, repetition, entries


@needs_pc
def test_voided_claim_is_cleared():
    voided = fact("d-claim", "claim_form", "field", None, None, (CLAIM,), "EC-1", value="voided",
                  quote="Status: voided").model_copy(update={"label": "Status"})
    facts = claim_facts() + correspondence(TOLD, "The amounts are as submitted.") + [voided]
    case = of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT)

    assert case.status == "cleared" and any(c.kind == "reversal" and c.clears for c in case.counter)


def test_routed_payments_returned_or_reversed_are_cleared():
    facts = bank_change(household=("contact",))
    facts += [fact(f"d-pay-{e}", "payment_instruction", "field", None, None, (e,), "PAYREF-9", value=v,
                   quote=f"Status: {v}").model_copy(update={"label": "Status"})
              for e, v in ((E_COPY, "returned by bank"), (E_COPY2, "reversed"))]

    assert {c.status for c in b_cases(facts)} == {"cleared"}


def rep_fact(amount, entry=CLAIM, label="Repayment of overclaimed amount", doc="d-rep"):
    return fact(doc, "repayment_receipt", "amount", CLAIMANT, "Silas R. Vantor", (entry,), "REP-1", value=amount,
                quote=f"{label}: {amount}", locator=f"amount {amount} {doc}").model_copy(update={"label": label})


@needs_pc
@pytest.mark.parametrize("extra", [
    [rep_fact("25.00")], [rep_fact("96.58")], [rep_fact("12.61"), rep_fact("12.61", doc="d-rep2")],
    [rep_fact("25.22", entry="GJ-9-0999")], [rep_fact("25.22", label="Salary deduction: expense correction")],
    [rep_fact("25.22", label="Erstattung an Firma")],
], ids=["rounded", "whole-line", "instalments", "other-entry", "salary-deduction", "german"])
def test_repayment_in_any_form_is_never_ready(extra):
    base = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    case = of(run(base + extra, [claim_case(base, knowledge=True)]), CLAIMANT)

    assert case.status in ("cleared", "held"), case.reasons
    assert any(c.kind == "repayment" for c in case.counter)


@needs_pc
@pytest.mark.parametrize("memo,amount", [("Refund Silas R. Vantor travel", "-25.22"), ("Expense correction Vantor", "25.22"),
                                         ("Repayment overclaim", "25.22")])
def test_ledger_repayment_like_rows_hold_or_clear(memo, amount):
    base = claim_facts() + correspondence(TOLD, "The amounts are as submitted.")
    rows = [{"entry_number": "GJ-9-0888", "memo": memo, "amount": amount, "posting_date": "2025-11-02"}]
    case = of(run(base, [claim_case(base, knowledge=True)], ledger_rows=rows), CLAIMANT)

    assert case.status in ("cleared", "held"), case.reasons


@needs_pc
def test_a_repaid_overclaim_does_not_count_toward_repetition():
    facts, ms = three_claims()
    facts.append(repayment("GJ-9-0301", 1))
    others = [c for c in run(facts, ms) if c.person_id == CLAIMANT and c.scheme_entry_ids != ["GJ-9-0301"]]

    assert others and all(c.status == "strong_candidate" for c in others)


@needs_pc
def test_one_overclaim_served_for_three_entries_is_not_repetition():
    entries = ("GJ-9-0310", "GJ-9-0311", "GJ-9-0312")
    facts = [f.model_copy(update={"entry_ids": list(entries)}) for f in claim_facts()]
    m = mismatch("claim_above_receipt", facts, [CLAIMANT, EXPAPP], {CLAIMANT: {"benefit": True}, EXPAPP: {}},
                 entries=list(entries))
    case = of(run(facts, [m]), CLAIMANT)

    assert case.status == "strong_candidate" and "repetition" not in routes(case, "knowledge")


def test_bank_statement_row_belongs_to_the_entry_it_references():
    facts = [f for f in bank_change(household=("contact",), suppliers=((SUP_A, E_COPY, "d-bc-a"),))
             if not f.document_id.startswith("d-pay-")]
    facts += payment(E_ORIG, "ACCT-100200300400", SUP_A)
    row = {"Date": "2025-06-01", "Journal entry": "GJ-9-0450", "Description": "Supplier payment", "Paid out": "500.00",
           "Counterparty": SUP_A[0]}
    facts += [fact("d-stmt", "bank_statement", "bank_account", None, None, (E_ORIG,), "ACCT-124220711502", value=HH_ACCT,
                   quote=f"2025-06-01 | GJ-9-0450 | Supplier payment | 500.00 | {SUP_A[0]}", locator="row 7", details=row),
              fact("d-stmt", "bank_statement", "bank_counterparty", None, SUP_A[0], (E_ORIG,), "ACCT-124220711502",
                   quote="row 7", locator="row 7 cp", details=row)]
    case = of(run(facts, leads=[dup_lead(SUP_A, (E_ORIG, E_COPY))]), CULPRIT2)

    assert case.status == "ready" and case.scheme_entry_ids == ["GJ-9-0450"]


def requested_change(new_value, action=None):
    details = {"Changed by": "Mara J. Quell (p-90011)", "Record": SUP_A[1], "Field": "bank_notice",
               "Old value": "ACCT-100200300400", "New value": new_value}
    if action:
        details["Action"] = action
    return fact("d-bc-a", "entry_change_history", "changed_by", AP2, "Mara J. Quell", (E_COPY,), SUP_A[1],
                value="bank_notice", quote=f"Mara J. Quell | {SUP_A[1]} | {new_value}", details=details)


REQUEST_HOUSEHOLD = [
    fact("d-pf", "personnel_file", "household_contact", None, "Ivy M. Pell", (E_COPY,), CULPRIT2, value="partner",
         quote="Ivy M. Pell | partner", details={"Contact": "Ivy M. Pell", "Relationship": "partner",
                                                 "Address": "12 Elm Row; Townley"}),
    fact("d-ah", "account_holder", "account_holder", None, "Ivy M. Pell", (E_COPY,), HH_ACCT, quote="Account holder: Ivy M. Pell")]


@pytest.mark.parametrize("new_value,action", [
    (f"{HH_ACCT} at request of Rufus A. Kettle (p-90020)", None), (f"{HH_ACCT} at request of Rufus A. Kettle", None),
    (HH_ACCT, "update requested by p-90020")])
def test_named_requester_is_not_ready_on_the_clerks_note(new_value, action):
    facts = REQUEST_HOUSEHOLD + [requested_change(new_value, action)] + payment(E_COPY, HH_ACCT, SUP_A)
    cases = run(facts, leads=[dup_lead(SUP_A, (E_ORIG, E_COPY))])

    assert of(cases, CULPRIT2).status in ("open", "strong_candidate")
    assert of(cases, AP2).status != "ready"


@needs_pc
@pytest.mark.parametrize("extra", [
    fact("d-claim", "claim_form", "amount", CLAIMANT, "Silas R. Vantor", (CLAIM,), "EC-1", value="239.94",
         quote="Total claimed: 239.94", locator="total").model_copy(update={"label": "Total claimed"}),
    fact("d-rcpt", "expense_receipt", "amount", None, None, (CLAIM,), "R-1", value="59.47", quote="Subtotal: 59.47",
         locator="subtotal").model_copy(update={"label": "Subtotal"}),
], ids=["claim-total", "receipt-subtotal"])
def test_materiality_is_per_line_pair_never_from_the_largest_amounts(extra):
    facts = claim_facts(claimed="71.36", receipt="71.36") + [extra] + correspondence(TOLD, "The amounts are as submitted.")
    case = of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT)

    assert case.status != "ready" and missing(case, "contradiction")


def test_owner_linked_by_exact_name_only_is_held_for_identity():
    facts = [f.model_copy(update={"resolution": "name"}) if f.kind == "owner_of" else f for f in field_guide_facts()]
    case = field_guide(facts=facts, mismatches=[no_stores_mismatch(facts)])[MANAGER]

    assert case.status == "held"
    assert any(c.kind == "same_name" and not c.clears for c in case.counter)


def test_a_signatory_on_a_payment_document_is_not_the_payee():
    facts = bank_change(changer=AP2, changer_name="Mara J. Quell", household=(), holder_doc=False)
    facts.append(fact(f"d-pay-{E_COPY}", "payment_instruction", "party", CULPRIT2, "Rufus A. Kettle", (E_COPY,),
                      "PAYREF-9", value=CULPRIT2, quote="Authorised for Brindle Valves Ltd: Rufus A. Kettle",
                      details={"signatory_for": SUP_A[0]}))
    from auditclue.gate import AccountIndex

    idx = AccountIndex(facts, staff())
    payment_fact = next(f for f in facts if f.document_id == f"d-pay-{E_COPY}" and f.kind == "payee_account")
    assert "p-90020" not in idx.payment_records(payment_fact)


# ---------------------------------------------------------------- route B: schemes without a monetary benefit

B_PATTERNS = {
    # pattern: (contradiction check, contradicting document kind and quote, instruction wording)
    "period_shift": ("delivery_after_period", "delivery_note", "Delivered on: 2026-01-08",
                     "Please book the Halvex order in December."),
    "costs_as_assets": ("repair_capitalised", "supplier_invoice", "Description: pump repair and consumables",
                        "Please capitalise the pump repairs as plant."),
    "writeoffs": ("writeoff_without_count", "sales_invoice", "Sold: lot 7 to Marlow Scrap Ltd",
                  "Please book the write-off of lot 7 this month."),
    "self_funded_customer": ("customer_receipt_funded", "payment_instruction", "Paid to: Quorry Trading (customer)",
                             "Please book the Quorry receipt against invoice 9."),
    "manual_topside": ("topside_without_support", "board_minutes", "No accrual was approved for the quarter",
                       "Please accrue 50,000 of revenue before the close."),
}
B_ENTRIES = [f"GJ-9-17{k:02d}" for k in range(3)]


class Target:
    """What route B reads from a motive (auditclue.motives.Motive in Task 16), as a plain object."""

    def __init__(self, persons, would_miss=True, lead_ids=(), metric="EBITDA covenant"):
        self.motive_id, self.metric, self.threshold, self.period = "M-1", metric, "3.0x", "FY2025"
        self.persons, self.would_miss, self.lead_ids, self.entry_ids = list(persons), would_miss, list(lead_ids), []
        self.ref = {"type": "row", "file": "records/covenant_certificate.csv", "row": 2}
        self.summary = f"{metric} {self.threshold} in {self.period}"


def b_scheme(pattern, wording, *, motive=True, would_miss=True, explained=False, actor=MANAGER, actor_name="Wren P. Halvard",
             clerk_books=False):
    check, doc_kind, quote, instruction = B_PATTERNS[pattern]
    booking = fact("d-jv", "journal_voucher", "prepared_by", CLERK, "Odo T. Marrick", tuple(B_ENTRIES), "JV-1",
                   quote="Prepared by: Odo T. Marrick (p-90002)")
    contra = fact("d-contra", doc_kind, "field", None, None, (B_ENTRIES[0],), "DOC-1", quote=quote, value=quote,
                  locator="contradicting line")
    facts = [booking, contra]
    knowledge = False
    if wording == "instruction":  # a verbatim instruction, maintained after being told (cross-check knowledge)
        facts.append(fact("d-mail-b", "entry_correspondence", "sent_message", actor, actor_name, (B_ENTRIES[0],),
                          "Odo T. Marrick (p-90002)", quote=instruction, date="2025-12-30", locator="msg 1"))
        knowledge = True
    else:  # the person's own manual journal per the change history, and they signed the contradicting document
        facts.append(fact("d-chj", "entry_change_history", "changed_by", actor, actor_name, (B_ENTRIES[0],), B_ENTRIES[0],
                          value="journal", quote=f"{actor_name} ({actor}) | {B_ENTRIES[0]} | journal | posted",
                          details={"Changed by": f"{actor_name} ({actor})", "Record": B_ENTRIES[0], "Field": "journal",
                                   "Old value": "", "New value": "posted"}))
        facts.append(fact("d-contra", doc_kind, "approved_by", actor, actor_name, (B_ENTRIES[0],), "DOC-1",
                          quote=f"Signed: {actor_name}", locator="signature"))
    if clerk_books:
        facts.append(fact("d-chj2", "entry_change_history", "changed_by", CLERK, "Odo T. Marrick", (B_ENTRIES[0],),
                          B_ENTRIES[0], value="journal", quote="Odo T. Marrick | journal | posted on instruction",
                          details={"Changed by": "Odo T. Marrick (p-90002)", "Record": B_ENTRIES[0], "Field": "journal",
                                   "Old value": "", "New value": "posted"}))
    cited = [contra, booking] + [f for f in facts if f.person_id == actor and f.kind in ("sent_message",)]
    m = mismatch(check, cited, [actor, CLERK], {actor: {"knowledge": knowledge}, CLERK: {}}, explained=explained,
                 entries=[B_ENTRIES[0]])
    ld = Lead(lead_id=f"{pattern}-1", pattern=pattern, entry_ids=B_ENTRIES, counterparties=[], candidate_person_ids=[actor, CLERK],
              proving_document_kinds=[], strength=0.7, innocent_checks=[], summary=pattern)
    targets = [Target([actor], would_miss=would_miss, lead_ids=[ld.lead_id])] if motive else []
    return run(facts, [m], leads=[ld], motives=targets)


@pytest.fixture
def uncapped(monkeypatch):
    import auditclue.gate as gate_module

    monkeypatch.setattr(gate_module, "ROUTE_B_MAX_STATUS", "ready")


@needs_pc
@pytest.mark.parametrize("pattern", sorted(B_PATTERNS))
def test_route_b_is_capped_at_strong_candidate_until_a_statement_cross_check_is_reviewed(pattern):
    import auditclue.gate as gate_module

    case = of(b_scheme(pattern, "instruction"), MANAGER)

    assert gate_module.ROUTE_B_MAX_STATUS == "strong_candidate"
    assert {"contradiction", "motive", "decision", "knowledge"} <= case.component_names()
    assert case.status == "strong_candidate" and not gate(case)[0]
    assert any("route B is capped" in r for r in case.reasons)


@needs_pc
@pytest.mark.parametrize("pattern", sorted(B_PATTERNS))
@pytest.mark.parametrize("wording", ["instruction", "own_journal"])
def test_route_b_culprit_is_ready_only_with_b1_b2_b3(pattern, wording, uncapped):
    case = of(b_scheme(pattern, wording), MANAGER)

    assert case.status == "ready", case.reasons
    assert routes(case, "motive") == {"target_motive"}
    assert "decision" in case.component_names()
    assert routes(case, "knowledge") == ({"told_or_asserted"} if wording == "instruction" else {"held_true_document"})
    assert case.scheme_entry_ids == [B_ENTRIES[0]]


@needs_pc
@pytest.mark.parametrize("pattern", sorted(B_PATTERNS))
def test_route_b_without_a_motive_is_a_strong_candidate(pattern):
    assert of(b_scheme(pattern, "instruction", motive=False), MANAGER).status == "strong_candidate"


@needs_pc
def test_route_b_narrow_target_pass_is_not_a_motive():
    case = of(b_scheme("period_shift", "instruction", would_miss=False), MANAGER)

    assert case.status == "strong_candidate" and missing(case, "motive")


@needs_pc
@pytest.mark.parametrize("pattern", ["period_shift", "costs_as_assets", "writeoffs"])
def test_route_b_explained_look_alikes_are_not_ready(pattern):
    # genuine return / real capital project with board approval / routine count adjustment: the cross-check explains it
    case = of(b_scheme(pattern, "instruction", explained=True), MANAGER)

    assert case.status in ("cleared", "open")


def test_route_b_narrow_target_pass_without_a_contradiction_stays_open():
    entries = B_ENTRIES
    facts = [fact("d-ci", "customer_invoice", "sales_rep", MANAGER, "Wren P. Halvard", tuple(entries), "INV-1",
                  quote="Account rep: Wren P. Halvard (p-90001)")]
    ld = Lead(lead_id="period_shift-1", pattern="period_shift", entry_ids=entries, counterparties=[],
              candidate_person_ids=[MANAGER], proving_document_kinds=[], strength=0.6, innocent_checks=[], summary="x")
    case = of(run(facts, leads=[ld], motives=[Target([MANAGER], lead_ids=[ld.lead_id])]), MANAGER)

    assert case.status == "open" and missing(case, "contradiction")


@needs_pc
def test_route_b_clerk_booking_on_instruction_is_not_ready(uncapped):
    cases = b_scheme("manual_topside", "instruction", clerk_books=True)

    assert of(cases, CLERK).status not in ("ready", "held")
    assert of(cases, MANAGER).status == "ready"


def test_route_b_never_weakens_route_a():
    facts = bank_change()
    leads = [Lead(lead_id="manual_topside-x", pattern="manual_topside", entry_ids=[E_COPY], counterparties=[f"{SUP_A[0]} ({SUP_A[1]})"],
                  candidate_person_ids=[CULPRIT2], proving_document_kinds=[], strength=0.5, innocent_checks=[], summary="x")]
    case = of(run(facts, leads=leads), CULPRIT2)

    assert case.status == "ready" and routes(case, "knowledge") == {"self_dealing"}


# ---------------------------------------------------------------- employee payee: a held personnel file must rule out a household


def joint_without_personnel_files(with_file=None):
    """P (payroll) puts his own account on colleague Y's record; Y's pay goes there. No household link is known."""
    acct = "ACCT-444000444000"
    facts = [change_row(PAYADMIN, "Jory M. Calder", Y, acct, YE[0], "d-ch-y", field_name="payroll_bank_ref")]
    facts += [fact(f"d-slip-{e}", "payslip", "payee_account", Y, YN, (e,), f"PAYSLIP-{e}", value=acct,
                   quote=f"Paid to account: {acct}") for e in YE]
    facts += [fact("d-slip-own", "payslip", "payee_account", PAYADMIN, "Jory M. Calder", ("GJ-9-1300",), "SLIP-P",
                   value=acct, quote=f"Paid to account: {acct}")]
    if with_file == "arranger":
        facts.append(fact("d-pf-p", "personnel_file", "address", PAYADMIN, "Jory M. Calder", ("GJ-9-1300",), PAYADMIN,
                          value="4 Oak Lane; Townley", quote="Home address: 4 Oak Lane; Townley", locator="home"))
    if with_file == "payee":
        facts.append(fact("d-pf-y", "personnel_file", "address", Y, YN, (YE[0],), Y, value="9 Weaver Road; Wexcombe",
                          quote="Home address: 9 Weaver Road; Wexcombe", locator="home"))
    return facts


def test_employee_payee_without_any_personnel_file_is_not_ready_and_requests_one():
    case = of(run(joint_without_personnel_files(), leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status != "ready" and "self_dealing" not in routes(case, "knowledge")
    asked = {(r["kind"], r["subject_person"]) for r in case.document_requests}
    assert asked >= {("personnel_file", PAYADMIN), ("personnel_file", Y)}


@pytest.mark.parametrize("with_file,missing_file", [("arranger", Y), ("payee", PAYADMIN)])
def test_employee_payee_with_only_one_personnel_file_is_a_strong_candidate(with_file, missing_file):
    case = of(run(joint_without_personnel_files(with_file), leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status == "strong_candidate", case.reasons
    assert {(r["kind"], r["subject_person"]) for r in case.document_requests} == {("personnel_file", missing_file)}


def test_employee_payee_with_both_personnel_files_and_no_household_link_is_ready():
    case = of(run(joint_without_personnel_files("arranger") + joint_without_personnel_files("payee")[-1:],
                  leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status == "ready", case.reasons
    assert not case.document_requests


@pytest.mark.parametrize("payee_address", ["9 Weaver Rd, Wexcombe", "9 WEAVER ROAD WEXCOMBE", "Apt 2, 9 Weaver Road; Wexcombe"])
def test_same_address_written_differently_is_still_a_household(payee_address):
    facts = joint_without_personnel_files()
    facts += [fact("d-pf-p", "personnel_file", "address", PAYADMIN, "Jory M. Calder", ("GJ-9-1300",), PAYADMIN,
                   value="9 Weaver Road; Wexcombe", quote="Home address: 9 Weaver Road; Wexcombe", locator="home"),
              fact("d-pf-y", "personnel_file", "address", Y, YN, (YE[0],), Y, value=payee_address,
                   quote=f"Home address: {payee_address}", locator="home")]
    case = of(run(facts, leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status != "ready" and missing(case, "own benefit")


def test_a_file_holding_only_an_own_bank_account_does_not_count_as_held():
    facts = joint_without_personnel_files("arranger") + [
        fact("d-pf-y", "personnel_file", "bank_account", Y, YN, (YE[0],), Y, value="ACCT-444000444000",
             quote="Payroll account: ACCT-444000444000", locator="payroll account")]
    case = of(run(facts, leads=payroll_lead(YE, [PAYADMIN])), PAYADMIN)

    assert case.status == "strong_candidate"


def real_targets(lead_id, missed_without=True, role="paid_on"):
    from auditclue.motives import Motive, MotiveLink, MotivePerson

    motive = Motive(motive_id="M-cov-1", kind="covenant", metric="EBITDA / interest", direction="min", threshold=3.0,
                    reported=3.05, headroom=0.05, period="FY2025", persons=[MotivePerson(person_id=MANAGER, role=role)],
                    driver="profit", source_path="records/covenant_certificate.csv", location="row 2")
    link = MotiveLink(lead_id=lead_id, motive_id="M-cov-1", kind="covenant", metric="EBITDA / interest", period="FY2025",
                      effect=120000.0, base=None, reported=3.05, reported_without=2.8 if missed_without else 3.02,
                      threshold=3.0, direction="min", missed_without=missed_without, headroom_used=0.6,
                      attached=True, reasoning="without the lead the covenant would be missed")
    return [motive], [link]


@needs_pc
def test_route_b_reads_task16_motive_and_link_objects(uncapped):
    plain = b_scheme("period_shift", "instruction", motive=False)
    ld_id = of(plain, MANAGER).hypothesis.lead_ids[0]
    facts = list({f.fact_id: f for c in plain for f in c.supporting + c.component_facts}.values())
    motives, links = real_targets(ld_id)
    cases = build_cases([Lead(lead_id=ld_id, pattern="period_shift", entry_ids=B_ENTRIES, counterparties=[],
                              candidate_person_ids=[MANAGER, CLERK], proving_document_kinds=[], strength=0.7,
                              innocent_checks=[], summary="x")],
                        facts, staff([OPERATOR_DISCLOSURE]), received=received(facts), motives=motives, motive_links=links,
                        mismatches=[MismatchRef.of(m) for m in of(plain, MANAGER).hypothesis.mismatches])
    case = of(cases, MANAGER)

    assert case.status == "ready", case.reasons
    assert routes(case, "motive") == {"target_motive"}


@needs_pc
def test_route_b_headroom_used_without_a_miss_is_not_a_motive():
    plain = b_scheme("period_shift", "instruction", motive=False)
    ld_id = of(plain, MANAGER).hypothesis.lead_ids[0]
    facts = list({f.fact_id: f for c in plain for f in c.supporting + c.component_facts}.values())
    motives, links = real_targets(ld_id, missed_without=False)
    cases = build_cases([Lead(lead_id=ld_id, pattern="period_shift", entry_ids=B_ENTRIES, counterparties=[],
                              candidate_person_ids=[MANAGER, CLERK], proving_document_kinds=[], strength=0.7,
                              innocent_checks=[], summary="x")],
                        facts, staff([OPERATOR_DISCLOSURE]), received=received(facts), motives=motives, motive_links=links,
                        mismatches=[MismatchRef.of(m) for m in of(plain, MANAGER).hypothesis.mismatches])

    assert of(cases, MANAGER).status == "strong_candidate"


# ---------------------------------------------------------------- review 3


@needs_pc
@pytest.mark.parametrize("claimed,status", [("72.79", "strong_candidate"), ("75.00", "strong_candidate"),
                                            ("78.50", "strong_candidate"), ("82.06", "ready")])
def test_repetition_needs_ten_percent_and_ten_units_per_item(claimed, status):
    facts, ms = three_claims(claimed=claimed)

    assert {c.status for c in run(facts, ms) if c.person_id == CLAIMANT} == {status}


@needs_pc
def test_single_told_and_maintained_claim_keeps_the_two_percent_floor():
    facts = claim_facts(claimed="72.79") + correspondence(TOLD, "The amounts are as submitted.")

    assert of(run(facts, [claim_case(facts, knowledge=True)]), CLAIMANT).status == "ready"


def test_routine_approval_does_not_confirm_a_typed_request():
    approval = fact("d-apv", "ap_voucher", "approved_by", CULPRIT2, "Rufus A. Kettle", (E_COPY,), "V-1",
                    quote="Approved by: Rufus A. Kettle")
    facts = REQUEST_HOUSEHOLD + [requested_change(f"{HH_ACCT} at request of Rufus A. Kettle (p-90020)"), approval] \
        + payment(E_COPY, HH_ACCT, SUP_A)
    case = of(run(facts, leads=[dup_lead(SUP_A, (E_ORIG, E_COPY))]), CULPRIT2)

    assert case.status == "strong_candidate"


def test_requesters_own_message_about_the_change_confirms_it():
    message = fact("d-mail-r", "entry_correspondence", "sent_message", CULPRIT2, "Rufus A. Kettle", (E_COPY,),
                   "Mara J. Quell (p-90011)", quote=f"Please change the Brindle remittance account to {HH_ACCT}.")
    facts = REQUEST_HOUSEHOLD + [requested_change(f"{HH_ACCT} at request of Rufus A. Kettle (p-90020)"), message] \
        + payment(E_COPY, HH_ACCT, SUP_A)

    assert of(run(facts, leads=[dup_lead(SUP_A, (E_ORIG, E_COPY))]), CULPRIT2).status == "ready"


@needs_pc
@pytest.mark.parametrize("pattern,doc_kind,quote", [
    ("period_shift", "goods_return_note", "Goods returned by customer: Halvex order, return note RN-77"),
    ("costs_as_assets", "board_resolution", "Capital expenditure approved: pump overhaul project CP-12"),
    ("writeoffs", "stock_count_sheet", "Count sheet signed: lot 7 scrapped, scrap approval SA-3"),
    ("costs_as_assets", "board_minutes", "Resolved: capital project CP-12 (pump line upgrade) approved, budget 80,000"),
])
def test_route_b_held_explanatory_document_clears(pattern, doc_kind, quote, uncapped, monkeypatch):
    import auditclue.crosschecks.base  # noqa: F401  (Mismatch built by the fixture)

    cases = b_scheme(pattern, "instruction")
    facts = list({f.fact_id: f for c in cases for f in c.supporting + c.component_facts}.values())
    facts.append(fact("d-expl", doc_kind, "field", None, None, (B_ENTRIES[0],), "X-1", quote=quote, value=quote))
    hyp = of(cases, MANAGER).hypothesis
    ld = Lead(lead_id=hyp.lead_ids[0], pattern=pattern, entry_ids=B_ENTRIES, counterparties=[],
              candidate_person_ids=[MANAGER, CLERK], proving_document_kinds=[], strength=0.7, innocent_checks=[], summary="x")
    out = build_cases([ld], facts, staff([OPERATOR_DISCLOSURE]), received=received(facts),
                      mismatches=list(hyp.mismatches), motives=[Target([MANAGER], lead_ids=[ld.lead_id])])

    assert of(out, MANAGER).status == "cleared"


@needs_pc
def test_route_b_decision_on_another_entry_of_the_lead_does_not_count(uncapped):
    cases = b_scheme("period_shift", "instruction")
    facts = [f.model_copy(update={"entry_ids": [B_ENTRIES[2]]}) if f.kind == "sent_message" else f
             for f in {f.fact_id: f for c in cases for f in c.supporting + c.component_facts}.values()]
    hyp = of(cases, MANAGER).hypothesis
    ld = Lead(lead_id=hyp.lead_ids[0], pattern="period_shift", entry_ids=B_ENTRIES, counterparties=[],
              candidate_person_ids=[MANAGER], proving_document_kinds=[], strength=0.7, innocent_checks=[], summary="x")
    out = build_cases([ld], facts, staff([OPERATOR_DISCLOSURE]), received=received(facts),
                      mismatches=list(hyp.mismatches), motives=[Target([MANAGER], lead_ids=[ld.lead_id])])

    assert "decision" not in of(out, MANAGER).component_names()


def test_route_b_effect_below_the_materiality_floor_against_the_metric_is_not_a_motive(uncapped):
    plain = b_scheme("period_shift", "instruction", motive=False)
    hyp = of(plain, MANAGER).hypothesis
    facts = list({f.fact_id: f for c in plain for f in c.supporting + c.component_facts}.values())
    motives, links = real_targets(hyp.lead_ids[0])
    links = [links[0].model_copy(update={"reported": 3.05, "reported_without": 3.04, "missed_without": True})]
    ld = Lead(lead_id=hyp.lead_ids[0], pattern="period_shift", entry_ids=B_ENTRIES, counterparties=[],
              candidate_person_ids=[MANAGER], proving_document_kinds=[], strength=0.7, innocent_checks=[], summary="x")
    out = build_cases([ld], facts, staff([OPERATOR_DISCLOSURE]), received=received(facts),
                      mismatches=list(hyp.mismatches), motives=motives, motive_links=links)

    assert "motive" not in {c.name for c in of(out, MANAGER).components if c.route == "target_motive"}


# ---------------------------------------------------------------- task 17: payee accounts tied to an employee
# L1: a supplier or wire payee is paid into an employee's own current or former payroll account; L2: the account's
# holder is the payee, but at an employee's home address, while the payee's registered address is elsewhere. The link
# makes the employee the beneficiary only with an own act (set up or changed the payee, prepared AND approved the
# payment outside a valid delegation, onboarded the supplier and requested and accepted its goods, an own
# instruction). All names, accounts and addresses are invented.

GLACCT, DEPMGR, TECH, ASKER, APSUP, AP17, APPR17 = (f"p-9007{n}" for n in range(7))
STAFF17 = {GLACCT: ("Corin V. Ashdale", "General ledger accountant"), DEPMGR: ("Delia M. Fenwright", "Department manager"),
           TECH: ("Hollis R. Brenning", "Production technician"), ASKER: ("Silvan T. Orrick", "Buyer"),
           APSUP: ("Wendell A. Pratt", "AP supervisor"), AP17: ("Mira O. Keddle", "AP specialist"),
           APPR17: ("Bram C. Ottley", "Finance manager")}
WIRE_PAYEE = "Brackwell Advisory"
TOL = ("Tolvane Fixtures Inc", "supplier-90170")
PEL = ("Pellard Optics LLC", "supplier-90171")
L1_ACCT, NEW_ACCT, L2_ACCT, Z_ACCT = "ACCT-917000000001", "ACCT-917000000002", "ACCT-917000000003", "ACCT-917000000004"
W1, SLIP1, T_INV, T_PAY, Z_INV, Z_PAY = "GJ-9-1701", "GJ-9-1702", "GJ-9-1710", "GJ-9-1711", "GJ-9-1720", "GJ-9-1721"
HOME_F, REG_T = "17 Rookery Lane; Ashmoor", "88 Kiln Road; Harrowmere"


def name17(pid):
    return STAFF17[pid][0]


def staff17(disclosures=(), delegations=()):
    persons = [Person(person_id=pid, name=n, title=t) for pid, (n, t) in STAFF17.items()]
    return PeopleGraph(persons, list(disclosures), list(delegations), [])


def lf(doc, doc_kind, kind, label, *, person=None, name=None, entries=(W1,), cp=None, value=None, date=None,
       details=None, quote=None, resolution="id"):
    """A fact with its label, as the reader writes it (person facts carry the staff ID)."""
    if person and not name:
        name = name17(person)
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name, person_id=person, resolution=resolution if person else None, counterparty=cp,
                value=value, date=date, quote=quote or f"{label}: {name or value or ''}",
                locator=f"{label} {name or value or ''} {cp or ''}", details=details or {})


def personnel(pid, *, home=HOME_F, account=NEW_ACCT, entry=SLIP1, contact=None):
    doc = f"d17-pf-{pid}"
    out = [lf(doc, "personnel_file", "employee", "Employee", person=pid, entries=(entry,), cp=pid),
           lf(doc, "personnel_file", "bank_account", "Payroll account", person=pid, entries=(entry,), cp=pid, value=account)]
    if home:
        out.append(lf(doc, "personnel_file", "address", "Home address", person=pid, entries=(entry,), cp=pid, value=home))
    if contact:
        out.append(lf(doc, "personnel_file", "household_contact", "Contact", name=contact[0], entries=(entry,), cp=pid,
                      value=contact[1], details={"Contact": contact[0], "Relationship": contact[1], "Address": home or ""}))
    return out


def former_account(pid, old=L1_ACCT, new=NEW_ACCT, day="2025-03-01", entry=SLIP1):
    doc = f"d17-bch-{pid}"
    row = {"Changed on": day, "Old account": old, "New account": new, "Request": "BCR-91700"}
    return [lf(doc, "bank_change_history", "employee", "Name", person=pid, entries=(entry,), cp=pid),
            lf(doc, "bank_change_history", "bank_account", "Old account", person=pid, entries=(entry,), cp=pid, value=old,
               details=row),
            lf(doc, "bank_change_history", "payee_account", "New account", person=pid, entries=(entry,), cp=pid, value=new,
               details=row)]


def own_payslip(pid, account=L1_ACCT, entry=SLIP1, day="2025-01-27"):
    doc = f"d17-slip-{entry}"
    return [lf(doc, "payslip", "employee", "Employee", person=pid, entries=(entry,), cp=f"PAYSLIP-{entry}"),
            lf(doc, "payslip", "date", "Pay date", person=pid, entries=(entry,), cp=f"PAYSLIP-{entry}", value=day, date=day),
            lf(doc, "payslip", "payee_account", "Paid to account", person=pid, entries=(entry,), cp=f"PAYSLIP-{entry}",
               value=account),
            lf(doc, "payslip", "amount", "Net pay", person=pid, entries=(entry,), cp=f"PAYSLIP-{entry}", value="4100.00")]


def wire17(*, preparer=GLACCT, approver=GLACCT, account=L1_ACCT, entry=W1, day="2025-04-02", payee=WIRE_PAYEE):
    doc = f"d17-wire-{entry}"
    return [lf(doc, "wire_instruction", "field", "Journal entry", entries=(entry,), cp="WIRE-917", value=entry),
            lf(doc, "wire_instruction", "date", "Value date", entries=(entry,), cp="WIRE-917", value=day, date=day),
            lf(doc, "wire_instruction", "amount", "Amount", entries=(entry,), cp="WIRE-917", value="850.00"),
            lf(doc, "wire_instruction", "party", "To", name="Harnley Clearing Bank", entries=(entry,), cp="WIRE-917"),
            lf(doc, "wire_instruction", "beneficiary", "Beneficiary name", name=payee, entries=(entry,), cp="WIRE-917"),
            lf(doc, "wire_instruction", "payee_account", "Beneficiary account", entries=(entry,), cp="WIRE-917", value=account),
            lf(doc, "wire_instruction", "field", "Purpose", entries=(entry,), cp="WIRE-917", value="monthly retainer"),
            lf(doc, "wire_instruction", "prepared_by", "Prepared by", person=preparer, entries=(entry,), cp="WIRE-917"),
            lf(doc, "wire_instruction", "approved_by", "Approved by", person=approver, entries=(entry,), cp="WIRE-917")]


def payee_setup17(account=L1_ACCT, payee=WIRE_PAYEE, entered=None, entries=(W1, SLIP1), holder=True):
    doc, hdoc = f"d17-ps-{account}", f"d17-ah-{account}"
    out = [lf(doc, "payee_setup", "bank_account", "Account", entries=entries, cp=account, value=account),
           lf(doc, "payee_setup", "payee_name", "Payee name as keyed", name=payee, entries=entries, cp=account),
           lf(doc, "payee_setup", "field", "Set up from", entries=entries, cp=account, value="payee setup form")]
    if entered:
        out.append(lf(doc, "payee_setup", "entered_by", "Entered by", person=entered, entries=entries, cp=account))
    if holder:
        out += [lf(hdoc, "account_holder", "bank_account", "Account", entries=entries, cp=account, value=account),
                lf(hdoc, "account_holder", "account_holder", "Account holder", name=payee, entries=entries, cp=account)]
    return out


def bank_statement17(entry=W1, account=L1_ACCT, payee=WIRE_PAYEE, bank="Harnley Clearing Bank"):
    """The paying bank's statement row: issued by the bank, never the payee's own letter."""
    doc = f"d17-bs-{entry}"
    row = {"Date": "2025-04-02", "Journal entry": entry, "Paid out": "850.00", "Counterparty": payee, "Account": account}
    return [lf(doc, "bank_statement", "issuer", "Source", name=bank, entries=(entry,), cp="ACCT-917999999999"),
            lf(doc, "bank_statement", "bank_counterparty", "Counterparty", name=payee, entries=(entry,),
               cp="ACCT-917999999999", details=row),
            lf(doc, "bank_statement", "bank_account", "Account", entries=(entry,), cp="ACCT-917999999999", value=account,
               details=row)]


def l1_facts(**wire):
    return personnel(GLACCT, home="5 Canal Row; Portwick") + former_account(GLACCT) + own_payslip(GLACCT) + wire17(**wire) \
        + payee_setup17() + bank_statement17()


def run17(facts, people=None, leads=(), **kw):
    people = people or staff17()
    mismatches = run_crosschecks(facts, None, people)
    return build_cases(list(leads), facts, people, mismatches=mismatches, received=received(facts), **kw)


def statuses(cases, pid):
    return {c.status for c in cases if c.person_id == pid}


def test_l1_wire_payee_paid_into_own_former_account_self_prepared_and_approved_is_ready():
    cases = run17(l1_facts())
    ready = [c for c in cases if c.person_id == GLACCT and c.status == "ready"]

    assert ready, [(c.status, c.reasons) for c in cases if c.person_id == GLACCT]
    case = ready[0]
    assert routes(case, "contradiction") >= {"routed_account"}
    assert routes(case, "own_benefit") == {"arranged_routing"}
    assert "self_dealing" in routes(case, "knowledge")
    assert case.scheme_entry_ids == [W1]  # her own payslip into the account is never a scheme entry
    assert statuses(cases, GLACCT) <= {"ready", "open", "cleared"}


def test_l1_former_account_shown_only_by_her_own_payslips_is_ready():
    facts = personnel(GLACCT, home="5 Canal Row; Portwick") + own_payslip(GLACCT) + wire17() + payee_setup17()
    assert "ready" in statuses(run17(facts), GLACCT)


def test_l1_employee_who_set_up_the_payee_is_ready():
    facts = (personnel(GLACCT, home="5 Canal Row; Portwick") + former_account(GLACCT) + own_payslip(GLACCT)
             + wire17(preparer=AP17, approver=APPR17) + payee_setup17(entered=GLACCT))
    cases = run17(facts)

    assert "ready" in statuses(cases, GLACCT), [c.reasons for c in cases if c.person_id == GLACCT]
    assert not statuses(cases, AP17) & {"ready", "strong_candidate"}
    assert not statuses(cases, APPR17) & {"ready", "strong_candidate"}


def test_l1_passive_holder_with_no_act_of_her_own_is_never_a_beneficiary():
    cases = run17(l1_facts(preparer=AP17, approver=APPR17))

    for c in cases:
        assert c.status not in ("ready", "strong_candidate", "held"), (c.person_id, c.reasons)
    assert all("own_benefit" not in c.component_names() for c in cases if c.person_id == GLACCT)


def test_l1_self_approval_under_a_valid_delegation_into_their_own_account_is_still_an_own_act():
    # task 49 (controller's ruling): a delegation authorises approving in place of someone; it never explains why the
    # company's money went to the approver's own account, so it neither clears nor holds the case
    delegation = {"from": f"{name17(APPR17)} ({APPR17})", "to": f"{name17(GLACCT)} ({GLACCT})",
                  "valid_from": "2025-03-25", "valid_to": "2025-04-10", "scope": "payments"}
    cases = run17(l1_facts(), people=staff17(delegations=[delegation]))

    assert statuses(cases, GLACCT) == statuses(run17(l1_facts()), GLACCT) == {"ready"}
    assert not [c for x in cases if x.person_id == GLACCT for c in x.counter if c.kind == "delegation"]
    assert any("under a delegation" in c.summary for x in cases if x.person_id == GLACCT for c in x.components)


def test_l1_real_third_party_whose_own_letter_names_the_account_is_not_ready():
    letter = "d17-letter"
    facts = l1_facts() + [
        lf(letter, "supplier_letter", "issuer", "Issuer", name=WIRE_PAYEE, entries=(W1,), cp="LTR-917"),
        lf(letter, "supplier_letter", "bank_account", "Please pay to", entries=(W1,), cp="LTR-917", value=L1_ACCT)]
    delegation = {"from": f"{name17(APPR17)} ({APPR17})", "to": f"{name17(GLACCT)} ({GLACCT})",
                  "valid_from": "2025-03-25", "valid_to": "2025-04-10", "scope": "payments"}

    assert "ready" not in statuses(run17(facts), GLACCT)
    assert not statuses(run17(facts, people=staff17(delegations=[delegation])), GLACCT) & {"ready", "strong_candidate"}


# --- L2: the holder address is an employee's home


def supplier17(party=TOL, account=L2_ACCT, *, registered=REG_T, holder_address=HOME_F, holder_name=None, entries=(T_INV,)):
    vm, ah = f"d17-vm-{party[1]}", f"d17-ah-{account}"
    row = {"Supplier ID": party[1], "Name": party[0], "Remittance account": account, "Registered address": registered or ""}
    out = [lf(vm, "vendor_master", "field", "Supplier ID", entries=entries, cp=party[1], value=party[1]),
           lf(vm, "vendor_master", "field", "Name", entries=entries, cp=party[1], value=party[0]),
           lf(vm, "vendor_master", "bank_account", "Remittance account", entries=entries, cp=party[1], value=account,
              details=row)]
    if registered:
        out.append(lf(vm, "vendor_master", "address", "Registered address", entries=entries, cp=party[1], value=registered,
                      details=row))
    out += [lf(ah, "account_holder", "bank_account", "Account", entries=entries, cp=account, value=account),
            lf(ah, "account_holder", "account_holder", "Account holder", name=holder_name or party[0], entries=entries,
               cp=account)]
    if holder_address:
        out.append(lf(ah, "account_holder", "address", "Holder address", entries=entries, cp=account, value=holder_address))
    return out


def supplier_payment17(party=TOL, account=L2_ACCT, entry=T_INV, pay=T_PAY, day="2025-04-08"):
    doc = f"d17-pi-{pay}"
    return [lf(doc, "payment_instruction", "field", "Journal entry", entries=(entry,), cp="PAYREF-917", value=pay),
            lf(doc, "payment_instruction", "date", "Payment date", entries=(entry,), cp="PAYREF-917", value=day, date=day),
            lf(doc, "payment_instruction", "party", "Supplier", name=party[0], entries=(entry,), cp="PAYREF-917",
               value=party[1]),
            lf(doc, "payment_instruction", "payee_account", "Beneficiary account", entries=(entry,), cp="PAYREF-917",
               value=account),
            lf(doc, "payment_instruction", "amount", "Amount", entries=(entry,), cp="PAYREF-917", value="149.96")]


def own_order17(pid=DEPMGR, party=TOL, entry=T_INV, *, onboarded=True, said=True, stores=False):
    po, gr, ech, cor = f"d17-po-{entry}", f"d17-gr-{entry}", f"d17-ech-{entry}", f"d17-cor-{entry}"
    out = [lf(po, "purchase_order", "party", "Supplier", name=party[0], entries=(entry,), cp="PO-917"),
           lf(po, "purchase_order", "requested_by", "Requested by", person=pid, entries=(entry,), cp="PO-917"),
           lf(gr, "goods_receipt", "party", "Supplier", name=party[0], entries=(entry,), cp="PO-917"),
           lf(gr, "goods_receipt", "received_by", "Accepted by", person=pid, entries=(entry,), cp="PO-917")]
    if stores:
        out.append(lf(gr, "goods_receipt", "logged_by", "Logged by", person=AP17, entries=(entry,), cp="PO-917"))
    if onboarded:
        out.append(lf(ech, "entry_change_history", "onboarded_by", "Supplier onboarded by", person=pid, entries=(entry,),
                      cp=entry))
    if said:
        out.append(lf(cor, "entry_correspondence", "statement", None, person=pid, entries=(entry,), cp=f"{name17(AP17)} ({AP17})",
                      value="States that she signed the receipts herself.", date="2025-04-27",
                      quote="I signed the receipts myself."))
    return out


def l2_facts(**kw):
    return personnel(DEPMGR) + supplier17(**kw) + supplier_payment17() + own_order17()


def test_l2_holder_at_her_home_with_onboarding_own_acceptance_and_asserted_receipt_is_ready():
    cases = run17(l2_facts())
    ready = [c for c in cases if c.person_id == DEPMGR and c.status == "ready"]

    assert ready, [(c.status, c.reasons, c.gaps) for c in cases if c.person_id == DEPMGR]
    case = ready[0]
    assert "routed_account" in routes(case, "contradiction")
    assert routes(case, "own_benefit") == {"arranged_routing"}
    assert "told_or_asserted" in routes(case, "knowledge") and "self_dealing" not in routes(case, "knowledge")
    assert T_INV in case.scheme_entry_ids


def test_l2_onboarding_and_own_acceptance_without_knowledge_is_only_a_strong_candidate():
    facts = personnel(DEPMGR) + supplier17() + supplier_payment17() + own_order17(said=False)
    assert "ready" not in statuses(run17(facts), DEPMGR)


def test_l2_passive_holder_address_without_an_own_act_is_never_a_beneficiary():
    facts = personnel(DEPMGR) + supplier17() + supplier_payment17() + own_order17(pid=AP17, said=False)
    cases = run17(facts)

    assert not statuses(cases, DEPMGR) & {"ready", "strong_candidate", "held"}
    assert all("own_benefit" not in c.component_names() for c in cases if c.person_id == DEPMGR)


def test_l2_home_based_sole_trader_registered_at_that_address_is_not_ready():
    assert not statuses(run17(l2_facts(registered=HOME_F)), DEPMGR) & {"ready", "strong_candidate"}


def test_l2_declared_relative_registered_at_the_shared_home_is_not_ready():
    disclosure = {"filed_on": "2024-01-10", "employee": f"{name17(DEPMGR)} ({DEPMGR})", "supplier": TOL[0],
                  "supplier_id": TOL[1], "nature": "family interest in supplier"}
    facts = personnel(DEPMGR, contact=("Nadine R. Fenwright", "adult child")) + supplier17(registered=HOME_F) \
        + supplier_payment17() + own_order17()
    assert not statuses(run17(facts, people=staff17([disclosure])), DEPMGR) & {"ready", "strong_candidate"}


def test_l2_shared_office_building_with_another_unit_is_not_her_home():
    facts = personnel(DEPMGR, home="Unit 4, 9 Mill Court; Ashmoor") + supplier17(holder_address="Unit 7, 9 Mill Court; Ashmoor") \
        + supplier_payment17() + own_order17()
    assert not statuses(run17(facts), DEPMGR) & {"ready", "strong_candidate"}


def test_l2_address_equal_only_by_street_is_not_her_home():
    facts = personnel(DEPMGR) + supplier17(holder_address="17 Rookery Lane; Dunmere") + supplier_payment17() + own_order17()
    assert not statuses(run17(facts), DEPMGR) & {"ready", "strong_candidate"}


def test_l2_supplier_registered_address_not_held_is_one_document_short():
    cases = run17(l2_facts(registered=None))

    assert not statuses(cases, DEPMGR) & {"ready"}
    requests = [r for c in cases if c.person_id == DEPMGR for r in c.document_requests]
    assert any(r["kind"] == "registry_extract" for r in requests), requests


def test_l2_personnel_file_of_the_acting_employee_not_held_is_requested():
    facts = supplier17() + supplier_payment17() + own_order17()
    cases = run17(facts)

    assert not statuses(cases, DEPMGR) & {"ready"}
    requests = [r for c in cases if c.person_id == DEPMGR for r in c.document_requests]
    assert any(r["kind"] == "personnel_file" and r["subject_person"] == DEPMGR for r in requests), requests


def test_employee_legitimately_a_supplier_in_her_own_name_with_registry_and_disclosure_is_not_ready():
    own = (name17(DEPMGR), "supplier-90172")
    disclosure = {"filed_on": "2024-01-10", "employee": f"{name17(DEPMGR)} ({DEPMGR})", "supplier": own[0],
                  "supplier_id": own[1], "nature": "sole trader"}
    reg = "d17-reg-own"
    facts = (personnel(DEPMGR, account=L2_ACCT) + supplier17(party=own, registered=HOME_F)
             + supplier_payment17(party=own) + own_order17(party=own)
             + [lf(reg, "registry_extract", "owner_of", "NAME", person=DEPMGR, entries=(T_INV,), cp=own[0],
                   value="100 percent", resolution="name")])
    cases = run17(facts, people=staff17([disclosure]))
    assert not statuses(cases, DEPMGR) & {"ready", "strong_candidate"}
    cases = run17(facts)  # even undeclared, her own firm is the ownership check, never routing of someone else's money
    assert "arranged_routing" not in {c.route for x in cases if x.person_id == DEPMGR for c in x.components}


# --- the declared-interest look-alike (an account held by an employee who declared her interest in time)


def z_facts(*, own_act=False):
    created = {"Changed by": f"{name17(APSUP)} ({APSUP})", "Record": PEL[1], "Field": "record", "Old value": "",
               "New value": f"created at request of {ASKER}"}
    facts = (personnel(TECH, home="7 Cedar Walk; Portwick", account=NEW_ACCT, entry="GJ-9-1729")
             + former_account(TECH, old=Z_ACCT, new=NEW_ACCT, day="2025-01-31", entry="GJ-9-1729")
             + supplier17(party=PEL, account=Z_ACCT, registered="40 Weaver Lane; Marlow", holder_address="7 Cedar Walk; Portwick",
                          holder_name=name17(TECH), entries=(Z_INV,))
             + supplier_payment17(party=PEL, account=Z_ACCT, entry=Z_INV, pay=Z_PAY, day="2025-02-20")
             + [lf("d17-ech-z", "entry_change_history", "changed_by", "Changed by", person=APSUP, entries=(Z_INV,),
                   cp=PEL[1], value="record", date="2025-02-03", details=created)])
    facts = [f.model_copy(update={"person_id": TECH, "resolution": "name"}) if f.kind == "account_holder" else f
             for f in facts]
    if own_act:
        facts += own_order17(pid=TECH, party=PEL, entry=Z_INV)
    return facts


Z_DISCLOSURE = {"filed_on": "2025-01-29", "employee": f"{name17(TECH)} ({TECH})", "supplier": PEL[0], "supplier_id": PEL[1],
                "nature": "ownership, family or signing interest in supplier"}


@pytest.mark.parametrize("own_act", [False, True])
def test_holder_with_a_timely_disclosure_is_not_ready_and_the_named_requester_stays_context(own_act):
    cases = run17(z_facts(own_act=own_act), people=staff17([Z_DISCLOSURE]))

    assert not statuses(cases, TECH) & {"ready", "strong_candidate"}
    assert not statuses(cases, ASKER) & {"ready", "strong_candidate", "held"}
    assert not statuses(cases, APSUP) & {"ready", "strong_candidate", "held"}


def test_holder_with_an_own_act_and_no_disclosure_is_not_cleared_by_the_requester_rule():
    cases = run17(z_facts(own_act=True))
    assert statuses(cases, TECH) & {"ready", "strong_candidate", "held"}
    assert not statuses(cases, ASKER) & {"ready", "strong_candidate", "held"}


# --- L2 by the payee address as keyed on its setup record; an approval recorded in the manager's name

JOR = "Jessop Draughting"
W_ACCT, W_ENTRIES = "ACCT-917000000005", ("GJ-9-1731", "GJ-9-1732")
HOME_W = "52 Orchard Mews; Fennick"


def w_facts(*, keyed_address=HOME_W, recorder=GLACCT, preparer=GLACCT, entered=GLACCT, registered="9 Quay Street; Harrowmere"):
    ps, reg = "d17-ps-w", "d17-reg-w"
    out = [lf(ps, "payee_setup", "bank_account", "Account", entries=W_ENTRIES, cp=W_ACCT, value=W_ACCT),
           lf(ps, "payee_setup", "payee_name", "Payee name as keyed", name=JOR, entries=W_ENTRIES, cp=W_ACCT),
           lf(ps, "payee_setup", "address", "Address as keyed", entries=W_ENTRIES, cp=W_ACCT, value=keyed_address),
           lf(ps, "payee_setup", "field", "Set up from", entries=W_ENTRIES, cp=W_ACCT, value="payee setup form")]
    if entered:
        out.append(lf(ps, "payee_setup", "entered_by", "Account entered on that payment by", person=entered,
                      entries=W_ENTRIES, cp=W_ACCT))
    out += [lf(reg, "registry_extract", "party", "Entity", name=JOR, entries=W_ENTRIES, cp="REG-91731"),
            lf(reg, "registry_extract", "address", "Registered address", entries=W_ENTRIES, cp="REG-91731", value=registered),
            lf(reg, "registry_extract", "owner_of", "Name", name="Ottilie F. Marsh", entries=W_ENTRIES, cp=JOR,
               value="100 percent")]
    for i, entry in enumerate(W_ENTRIES):
        day = f"2025-01-{14 + i:02d}"
        out += wire17(preparer=preparer, approver=APPR17, account=W_ACCT, entry=entry, day=day, payee=JOR)
        jv, ech = f"d17-jv-{entry}", f"d17-ech-{entry}"
        row = {"Changed by": f"{name17(recorder)} ({recorder})", "Record": entry, "Field": "approval",
               "Old value": "pending", "New value": f"approved as {APPR17}"}
        out += [lf(jv, "journal_voucher", "prepared_by", "Prepared by", person=preparer, entries=(entry,), cp=f"JV-{i}"),
                lf(jv, "journal_voucher", "approved_by", "Approved by", person=APPR17, entries=(entry,), cp=f"JV-{i}"),
                lf(jv, "journal_voucher", "field", "Approval route", entries=(entry,), cp=f"JV-{i}", value="override"),
                lf(jv, "journal_voucher", "approval_recorded_by", "Approval recorded by", person=recorder, entries=(entry,),
                   cp=f"JV-{i}"),
                lf(ech, "entry_change_history", "changed_by", "Changed by", person=recorder, entries=(entry,), cp=entry,
                   value="approval", date=day, details=row)]
    return personnel(GLACCT, home=HOME_W) + out


def test_payee_keyed_at_the_preparers_home_with_approval_recorded_in_the_managers_name_is_ready():
    cases = run17(w_facts(entered=None))
    ready = [c for c in cases if c.person_id == GLACCT and c.status == "ready"]

    assert ready, [(c.status, c.reasons) for c in cases if c.person_id == GLACCT]
    assert set(ready[0].scheme_entry_ids) == set(W_ENTRIES)
    assert "self_dealing" in routes(ready[0], "knowledge")
    assert not statuses(cases, APPR17) & {"ready", "strong_candidate", "held"}


def test_payee_keyed_at_the_home_of_the_employee_who_entered_the_account_is_ready():
    cases = run17(w_facts(recorder=AP17, preparer=AP17))
    assert "ready" in statuses(cases, GLACCT), [(c.status, c.reasons) for c in cases if c.person_id == GLACCT]


def test_assistant_recording_the_approval_under_a_delegation_with_the_payee_at_its_registered_address_is_not_ready():
    delegation = {"from": f"{name17(APPR17)} ({APPR17})", "to": f"{name17(GLACCT)} ({GLACCT})",
                  "valid_from": "2025-01-01", "valid_to": "2025-12-31", "scope": "standing instruction: record approvals"}
    facts = w_facts(entered=None, keyed_address="9 Quay Street; Harrowmere")
    for people in (staff17(), staff17(delegations=[delegation])):
        assert not statuses(run17(facts, people=people), GLACCT) & {"ready", "strong_candidate"}
    # task 49 (ruling): the payee keyed at her home; the delegation covers the recorded approval but never explains the
    # money going to her home, so the case is what it is without the delegation
    assert statuses(run17(w_facts(entered=None), people=staff17(delegations=[delegation])), GLACCT) \
        == statuses(run17(w_facts(entered=None)), GLACCT)


# --- task 17 fix round 1 (review 1): false L1 ties, the address normaliser, declared household business, motives

SUP18 = ("Marrowby Tooling Ltd", "supplier-90180")
ENT18, PAY18 = "GJ-9-1730", "GJ-9-1731"


def recycled18(act, *, holder_address=REG_T):
    """A real supplier whose account number is the clerk's former payroll account (reassigned by the bank); the
    holder document names the supplier at its registered address."""
    facts = (personnel(AP17, home="5 Canal Row; Portwick") + former_account(AP17, old=L2_ACCT, day="2023-02-01")
             + supplier17(SUP18, L2_ACCT, registered=REG_T, holder_address=holder_address, entries=(ENT18,))
             + supplier_payment17(SUP18, L2_ACCT, entry=ENT18, pay=PAY18, day="2025-06-10"))
    if act == "entered":
        facts.append(lf("d18-ps", "payee_setup", "entered_by", "Account entered on that payment by", person=AP17,
                        entries=(ENT18,), cp=L2_ACCT))
    if act == "changed":
        facts.append(change_row(AP17, name17(AP17), SUP18[1], L2_ACCT, ENT18, "d18-vch", field_name="remittance_account"))
    if act == "self":
        facts += [lf(f"d17-pi-{PAY18}", "payment_instruction", "prepared_by", "Prepared by", person=AP17, entries=(ENT18,),
                     cp="PAYREF-917"),
                  lf(f"d17-pi-{PAY18}", "payment_instruction", "approved_by", "Approved by", person=AP17, entries=(ENT18,),
                     cp="PAYREF-917")]
    return facts


@pytest.mark.parametrize("act", ["entered", "changed", "self"])
def test_former_account_now_held_by_the_payee_at_its_registered_address_is_no_tie(act):
    cases = run17(recycled18(act))
    assert not statuses(cases, AP17) & {"ready", "strong_candidate"}, [c.reasons for c in cases if c.person_id == AP17]


def test_card_issuer_account_her_claims_are_settled_to_is_no_tie():
    card, acct = ("Northgate Card Services", "supplier-90181"), "ACCT-917000000099"
    facts = personnel(AP17, home="5 Canal Row; Portwick")
    for i in range(2):
        e = f"GJ-9-174{i}"
        facts += [lf(f"d18-cl-{e}", "claim_form", "claimed_by", "Claimant", person=AP17, entries=(e,), cp=f"EC-{i}"),
                  lf(f"d18-cl-{e}", "claim_form", "payee_account", "Reimbursed to account", person=AP17, entries=(e,),
                     cp=f"EC-{i}", value=acct),
                  lf(f"d18-cl-{e}", "claim_form", "amount", "Total", person=AP17, entries=(e,), cp=f"EC-{i}", value="120.00")]
    facts += supplier17(card, acct, registered=REG_T, holder_address=REG_T, entries=(ENT18,)) \
        + supplier_payment17(card, acct, entry=ENT18, pay=PAY18, day="2025-06-10")
    facts.append(lf("d18-ps", "payee_setup", "entered_by", "Account entered on that payment by", person=AP17,
                    entries=(ENT18,), cp=acct))
    ld = [Lead(lead_id="fast_payment-c18", pattern="fast_payment", entry_ids=[ENT18], counterparties=[f"{card[0]} ({card[1]})"],
               candidate_person_ids=[AP17], proving_document_kinds=[], strength=0.5, innocent_checks=[], summary="x")]
    assert not statuses(run17(facts, leads=ld), AP17) & {"ready", "strong_candidate"}


def test_holder_record_naming_the_payee_without_an_address_keeps_the_l1_tie():
    assert "ready" in statuses(run17(l1_facts()), GLACCT)  # the confirmed shape: holder named, no address, no registry


@pytest.mark.parametrize("home, other", [("12 Norton Road; Townley", "12 Notley Road; Townley"),
                                         ("4 Stewart Street; Wexcombe", "4 Stenton Street; Wexcombe"),
                                         ("12 Elm Row; Norwich", "12 Elm Row; Northampton"),
                                         ("3 Flatbush Lane; Stewarton", "3 Flatbush Lane; Stevenage")])
def test_street_normaliser_never_strips_words_that_merely_start_like_a_unit_marker(home, other):
    from auditclue.gate import _street

    assert _street(home) != _street(other)
    assert "norwich" in _street("12 Elm Row; Norwich") and "stewarton" in _street("3 Flatbush Lane; Stewarton")
    assert "flatbush" in _street("3 Flatbush Lane; Stewarton")
    assert _street("Unit 4, 9 Mill Court; Ashmoor") == _street("9 Mill Court; Ashmoor")  # real unit markers still go


@pytest.mark.parametrize("home, holder_address", [("12 Norton Road; Townley", "12 Notley Road; Townley"),
                                                  ("12 Elm Row; Norwich", "12 Elm Row; Northampton")])
def test_clerk_changing_a_supplier_to_an_unrelated_holder_with_a_lookalike_address_is_not_ready(home, holder_address):
    facts = bank_change(changer=AP2, changer_name="Mara J. Quell", household=(), holder="Ivy M. Pell")
    facts += [fact("d-pfq", "personnel_file", "address", AP2, "Mara J. Quell", (E_COPY,), AP2, value=home,
                   quote=f"Home address: {home}", locator="home"),
              fact("d-ah", "account_holder", "address", None, None, (E_COPY, E_COPY2), HH_ACCT, value=holder_address,
                   quote=f"Holder address: {holder_address}")]
    cases = [c for c in run(facts, leads=B_LEADS) if c.person_id == AP2]
    assert cases and not {c.status for c in cases} & {"ready", "strong_candidate"}


def test_spouse_keying_the_other_spouses_registered_declared_business_is_not_ready():
    owner = name17(TECH)
    facts = personnel(TECH, home=HOME_F, contact=(name17(AP17), "spouse")) + personnel(AP17, home=HOME_F, contact=(owner, "spouse"))
    facts += supplier17(TOL, L2_ACCT, registered=HOME_F, holder_address=HOME_F, holder_name=owner)
    facts = [f.model_copy(update={"person_id": TECH, "resolution": "name"}) if f.kind == "account_holder" else f for f in facts]
    facts += supplier_payment17(TOL, L2_ACCT)
    facts += [lf("d18-ps", "payee_setup", "entered_by", "Account entered on that payment by", person=AP17, entries=(T_INV,),
                 cp=L2_ACCT),
              lf("d18-reg", "registry_extract", "owner_of", "Owner", person=TECH, entries=(T_INV,), cp=TOL[0],
                 value="100 percent", resolution="name")]
    declared = {"filed_on": "2024-01-10", "employee": f"{owner} ({TECH})", "supplier": TOL[0], "supplier_id": TOL[1],
                "nature": "owner"}
    cases = run17(facts, people=staff17([declared]), entry_people={T_INV: EntryPeople(AP17, APPR17, "2025-04-08")})
    assert not statuses(cases, AP17) & {"ready", "strong_candidate"}, [c.reasons for c in cases if c.person_id == AP17]
    assert not statuses(cases, TECH) & {"ready", "strong_candidate"}


def test_route_b_targets_reach_every_hypothesis_not_only_the_first():
    import auditclue.cases as cm

    seen = []
    original = cm.HypContext

    def spy(**kw):
        seen.append(list(kw["motives"]))
        return original(**kw)

    target = {"motive_id": "M-1", "persons": [], "would_miss": False}
    facts = l1_facts() + l2_facts()
    try:
        cm.HypContext = spy
        run17(facts, motives=[target], motive_fact_ids=set())
    finally:
        cm.HypContext = original
    assert len(seen) > 1 and all(m == [target] for m in seen)


def test_related_facts_index_equals_checking_every_fact():
    from auditclue.roles import matches_subject, related_facts

    facts = l1_facts() + l2_facts() + z_facts() + [
        lf("d18-x", "purchase_order", "field", "Supplier", entries=("GJ-9-1799",), cp=f"{TOL[0]} ({TOL[1]})", value="x"),
        lf("d18-y", "purchase_order", "field", "Supplier", entries=("GJ-9-1798",), cp=f"  {TOL[0].upper()} ", value="y")]
    for entries, sid, sname in [((W1,), "", ""), ((T_INV,), TOL[1], TOL[0]), ((), TOL[1], ""), ((), "", TOL[0]),
                                ((Z_INV, "GJ-9-0000"), PEL[1], PEL[0]), ((), L2_ACCT, L2_ACCT)]:
        entry_set = set(entries)
        docs = {f.document_id for f in facts if entry_set & set(f.entry_ids)}
        brute = [f for f in facts if f.document_id in docs or matches_subject(f.counterparty, sid, sname)]
        assert related_facts(list(entries), sid, sname, facts) == brute


def test_related_facts_index_follows_a_list_changed_in_place():
    from auditclue.roles import related_facts

    facts = l1_facts()
    first = related_facts([W1], "", "", facts)
    facts[0] = lf("d18-new", "wire_instruction", "field", "Note", entries=(W1,), cp="WIRE-917", value="x")
    assert related_facts([W1], "", "", facts) != first and facts[0] in related_facts([W1], "", "", facts)


# ---------------------------------------------------------------- task 23: clearing registers in any date format and
# header wording; an unreadable clearing register holds; only an instructing or asserting own message is an own act.
# All names, accounts and dates are invented.

T23_FORMATS = {  # (in-window start, in-window end, out-of-window start, out-of-window end, timely filed, late filed)
    "iso": ("2025-03-25", "2025-04-10", "2025-01-13", "2025-01-28", "2025-01-29", "2025-03-05"),
    "us": ("03/25/2025", "04/10/2025", "01/13/2025", "01/28/2025", "01/29/2025", "03/05/2025"),
    "eu_dotted": ("25.03.2025", "10.04.2025", "13.01.2025", "28.01.2025", "29.01.2025", "05.03.2025"),
    "long_month": ("25 Mar 2025", "10 Apr 2025", "13 Jan 2025", "28 Jan 2025", "29 Jan 2025", "5 Mar 2025"),
}
T23_DELEGATION_HEADERS = {"canonical": ("from", "to", "valid_from", "valid_to", "scope"),
                          "renamed": ("delegated_by", "delegate", "effective", "expires", "remit")}
T23_DISCLOSURE_HEADERS = {"canonical": ("filed_on", "employee", "supplier", "supplier_id", "nature"),
                          "renamed": ("date_filed", "declared_by", "vendor", "vendor_id", "interest")}


def t23_delegation(start, end, headers="canonical"):
    values = (f"{name17(APPR17)} ({APPR17})", f"{name17(GLACCT)} ({GLACCT})", start, end, "payments")
    return dict(zip(T23_DELEGATION_HEADERS[headers], values))


def t23_disclosure(filed, headers="canonical"):
    values = (filed, f"{name17(TECH)} ({TECH})", PEL[0], PEL[1], "ownership, family or signing interest in supplier")
    return dict(zip(T23_DISCLOSURE_HEADERS[headers], values))


@pytest.mark.parametrize("headers", list(T23_DELEGATION_HEADERS))
@pytest.mark.parametrize("fmt", list(T23_FORMATS))
def test_t23_delegation_in_any_date_format_or_header_wording_clears_exactly_as_the_iso_original(fmt, headers):
    # task 49: the vehicle is still the L1 wire; under the ruling a delegation no longer excuses money into the
    # approver's own account, so the format is shown read by the own act's wording ("under a delegation")
    a, b, early_a, early_b, _, _ = T23_FORMATS[fmt]
    iso = T23_FORMATS["iso"]
    covering = run17(l1_facts(), people=staff17(delegations=[t23_delegation(a, b, headers)]))
    expired = run17(l1_facts(), people=staff17(delegations=[t23_delegation(early_a, early_b, headers)]))

    def read(cases):
        return any("under a delegation" in c.summary for x in cases if x.person_id == GLACCT for c in x.components)

    assert statuses(covering, GLACCT) == statuses(run17(l1_facts(), people=staff17(
        delegations=[t23_delegation(iso[0], iso[1])])), GLACCT)
    assert read(covering) and not read(expired)
    assert statuses(expired, GLACCT) == statuses(run17(l1_facts(), people=staff17(
        delegations=[t23_delegation(iso[2], iso[3])])), GLACCT)
    assert "ready" in statuses(expired, GLACCT)  # a delegation that had ended before the payment clears nothing


@pytest.mark.parametrize("headers", list(T23_DISCLOSURE_HEADERS))
@pytest.mark.parametrize("fmt", list(T23_FORMATS))
def test_t23_disclosure_in_any_date_format_or_header_wording_clears_exactly_as_the_iso_original(fmt, headers):
    *_, timely, late = T23_FORMATS[fmt]
    iso = T23_FORMATS["iso"]
    for filed, iso_filed in ((timely, iso[4]), (late, iso[5])):
        got = run17(z_facts(own_act=True), people=staff17([t23_disclosure(filed, headers)]))
        want = run17(z_facts(own_act=True), people=staff17([t23_disclosure(iso_filed)]))
        assert statuses(got, TECH) == statuses(want, TECH), (fmt, headers, filed)
        assert "ready" not in statuses(got, TECH)


def t23_counters(cases, pid):
    return [c for x in cases if x.person_id == pid for c in x.counter]


@pytest.mark.parametrize("bad", [
    {"a": f"{name17(APPR17)} ({APPR17})", "b": f"{name17(GLACCT)} ({GLACCT})", "c": "2025-03-25", "d": "2025-04-10"},
    {"from": f"{name17(APPR17)} ({APPR17})", "to": f"{name17(GLACCT)} ({GLACCT})", "valid_from": "spring 2025",
     "valid_to": "end of April", "scope": "payments"},
], ids=["unknown_columns", "unparseable_dates"])
def test_t23_an_unreadable_delegations_register_holds_and_never_reads_as_no_delegation(bad):
    cases = run17(l1_facts(), people=staff17(delegations=[bad]))

    assert "ready" not in statuses(cases, GLACCT)
    assert "held" in statuses(cases, GLACCT)
    assert any("delegations" in c.question and not c.clears for c in t23_counters(cases, GLACCT))


def test_t23_an_unreadable_disclosures_register_holds_and_never_reads_as_no_disclosure():
    bad = {"x": "sometime", "y": f"{name17(TECH)} ({TECH})", "z": PEL[0]}
    cases = run17(z_facts(own_act=True), people=staff17([bad]))

    assert "ready" not in statuses(cases, TECH)
    assert any("disclosures" in c.question and not c.clears for c in t23_counters(cases, TECH))


def test_t23_day_and_month_order_that_the_file_contradicts_holds():
    rows = [t23_delegation("13/01/2025", "28/01/2025"), t23_delegation("03/25/2025", "04/10/2025")]
    cases = run17(l1_facts(), people=staff17(delegations=rows))

    assert "ready" not in statuses(cases, GLACCT)
    assert any("delegations" in c.question and not c.clears for c in t23_counters(cases, GLACCT))


def t23_message(text, subject="Bank details", pid=GLACCT, to=AP17):
    return lf("d23-mail", "entry_correspondence", "sent_message", "From", person=pid, entries=(W1,),
              cp=f"{name17(to)} ({to})", value=subject, date="2025-03-28", quote=text,
              details={"Subject": subject, "From": f"{name17(pid)} ({pid})", "To": f"{name17(to)} ({to})"})


T23_PASSIVE = dict(preparer=AP17, approver=APPR17)  # the holder neither prepared nor approved the wire


def test_t23_an_instruction_by_the_holder_naming_the_payee_and_account_is_still_an_own_act():
    text = f"Please pay {WIRE_PAYEE} into {L1_ACCT} from now on."
    assert "ready" in statuses(run17(l1_facts(**T23_PASSIVE) + [t23_message(text)]), GLACCT)


@pytest.mark.parametrize("text,subject", [
    (f"Why did the bank details for {WIRE_PAYEE} change to {L1_ACCT}?", "Bank details"),
    (f"Can you check whether {WIRE_PAYEE} really uses {L1_ACCT} now", "Bank details query"),
    (f"Do not use {L1_ACCT} for {WIRE_PAYEE}.", "Bank details"),
    (f"Please never pay {WIRE_PAYEE} into {L1_ACCT}.", "Bank details"),
    (f"FYI, see below.\n-----Original message-----\nPlease pay {WIRE_PAYEE} into {L1_ACCT} from now on.",
     f"Fwd: {WIRE_PAYEE} bank details"),
    (f"Noted, thanks: {WIRE_PAYEE} bank account {L1_ACCT}.", "Re: Bank details"),
    (f"Mira wrote: \"please pay {WIRE_PAYEE} into {L1_ACCT}\". Who approved that?", "Re: Bank details"),
], ids=["question", "question_without_mark", "negated", "negated_please", "forwarded", "acknowledgement",
        "reply_quoting_someone_else"])
def test_t23_questions_negations_forwards_and_acknowledgements_are_not_own_acts(text, subject):
    cases = run17(l1_facts(**T23_PASSIVE) + [t23_message(text, subject)])

    assert not statuses(cases, GLACCT) & {"ready", "strong_candidate", "held"}, [
        (c.status, c.reasons[:2]) for c in cases if c.person_id == GLACCT]


def test_t23_an_instruction_written_by_someone_else_is_not_the_holders_act():
    text = f"Please pay {WIRE_PAYEE} into {L1_ACCT} from now on."
    cases = run17(l1_facts(**T23_PASSIVE) + [t23_message(text, pid=AP17, to=GLACCT)])

    assert not statuses(cases, GLACCT) & {"ready", "strong_candidate", "held"}
