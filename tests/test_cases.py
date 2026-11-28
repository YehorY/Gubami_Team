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
        assert len(next(k for k in case.components if k.route == "repetition").scheme_entry_ids) == 3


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


@pytest.mark.parametrize("own", ["holder", "personnel_file", "payslip"])
def test_culprit_b_routed_to_his_own_current_account(own):
    facts = bank_change(household=(), holder_doc=(own == "holder"), holder="Rufus A. Kettle", holder_pid=CULPRIT2)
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


def test_record_created_at_request_attributes_only_to_the_requester():
    facts, entries = ghost_facts(creator=PAYADMIN, creator_name="Jory M. Calder",
                                 created="created at request of Talia S. Ferro (p-90016)")
    cases = ghost_cases(facts, entries)

    assert of(cases, HRAPP).status == "ready"
    assert of(cases, PAYADMIN).status != "ready"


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


def test_no_cash_scheme_reaches_strong_candidate_at_most():
    period = lead(pattern="period_end_sales", candidates=(MANAGER,), checks=())
    instruction = fact("d-jv", "journal_voucher", "requested_by", MANAGER, "Wren P. Halvard", quote="Requested by: W")
    motive = fact("d-board", "board_papers", "statement", None, None, quote="Bonus depends on the year-end target.")
    case = field_guide(facts=[instruction, motive], leads=[period], motive_fact_ids={motive.fact_id})[MANAGER]

    assert case.status == "strong_candidate" and not gate(case)[0]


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
