"""Task 44: the outside review's findings (gemreview1: gate.neon, gate.carbon, crosschecks.neon, reader.neon), one
failing test per real finding, with the honest twin that must stay as it is. All names, accounts and ids invented."""

from datetime import date

import pytest

from auditclue.facts import Fact
from auditclue.gate import own_assertions
from auditclue.models import Person
from auditclue.people import PeopleGraph
from test_cases import (AP17, APPR17, ASKER, CULPRIT2, E_COPY, E_ORIG, GLACCT, HH_ACCT, L1_ACCT, PEL, REQUEST_HOUSEHOLD,
                        STAFF17, SUP_A, T23_PASSIVE, TECH, W1, WIRE_PAYEE, dup_lead, fact, l1_facts, lf, name17, of,
                        payment, requested_change, run, run17, staff17, statuses, t23_message, z_facts)

NOT_DECIDED = {"ready", "strong_candidate", "held"}


# ---------------------------------------------------------------- gate.own_assertions (neon 2, carbon 3 and 6)


def test_a_message_whose_from_names_someone_else_is_not_the_persons_act_even_without_a_subject_name():
    msg = t23_message(f"Please pay {WIRE_PAYEE} into {L1_ACCT} from now on.")
    msg = msg.model_copy(update={"subject_name": None,
                                 "details": {**msg.details, "From": f"{name17(AP17)} ({AP17})"}})

    assert own_assertions(msg) == []
    assert not statuses(run17(l1_facts(**T23_PASSIVE) + [msg]), GLACCT) & NOT_DECIDED


@pytest.mark.parametrize("text,subject", [
    (f"Please look into this. Do not pay {WIRE_PAYEE} into {L1_ACCT}.", f"{WIRE_PAYEE} bank details"),
    (f"Please check this one. Why would {WIRE_PAYEE} use {L1_ACCT}?", f"{WIRE_PAYEE} bank details"),
    (f"Please verify before anyone pays.", f"{WIRE_PAYEE} new bank details {L1_ACCT}"),
], ids=["polite_then_negated", "polite_then_question", "please_verify"])
def test_a_polite_sentence_does_not_turn_a_negated_or_questioning_mail_and_its_subject_into_an_instruction(text, subject):
    cases = run17(l1_facts(**T23_PASSIVE) + [t23_message(text, subject)])

    assert not statuses(cases, GLACCT) & NOT_DECIDED, [(c.status, c.reasons[:2]) for c in cases
                                                      if c.person_id == GLACCT]


@pytest.mark.parametrize("text,subject", [
    (f"Thanks, please pay {WIRE_PAYEE} into {L1_ACCT} instead of the old account.", "Bank details"),
    (f"Could you please update {WIRE_PAYEE} to {L1_ACCT}?", "Bank details"),
    (f"Please pay {WIRE_PAYEE} into {L1_ACCT} rather than the account on file.", "Bank details"),
    ("Please use the new account from now on.", f"{WIRE_PAYEE} new bank details {L1_ACCT}"),
], ids=["thanks_please", "could_you_please_update", "rather_than", "instruction_with_subject"])
def test_a_real_instruction_that_starts_politely_or_compares_accounts_is_still_an_own_act(text, subject):
    assert "ready" in statuses(run17(l1_facts(**T23_PASSIVE) + [t23_message(text, subject)]), GLACCT)


def test_instead_of_never_makes_the_rejected_account_the_instructed_one():
    text = f"Please pay {WIRE_PAYEE} into the account on file instead of {L1_ACCT}."
    assert not statuses(run17(l1_facts(**T23_PASSIVE) + [t23_message(text, "Bank details")]), GLACCT) & NOT_DECIDED


@pytest.mark.parametrize("quote", [
    f"Why was the Brindle remittance account changed to {HH_ACCT}? Do not pay that account!",
    f"Noted, thanks: Brindle remittance account {HH_ACCT}.",
    f"FYI, see below.\n-----Original message-----\nPlease change the Brindle remittance account to {HH_ACCT}.",
], ids=["question_and_negation", "acknowledgement", "forward"])
def test_a_question_negation_or_forward_never_confirms_a_typed_change_requester(quote):
    message = fact("d-mail-r", "entry_correspondence", "sent_message", CULPRIT2, "Rufus A. Kettle", (E_COPY,),
                   "Mara J. Quell (p-90011)", quote=quote)
    facts = REQUEST_HOUSEHOLD + [requested_change(f"{HH_ACCT} at request of Rufus A. Kettle (p-90020)"), message] \
        + payment(E_COPY, HH_ACCT, SUP_A)

    assert of(run(facts, leads=[dup_lead(SUP_A, (E_ORIG, E_COPY))]), CULPRIT2).status != "ready"


# ---------------------------------------------------------------- registers (neon 3 and 5, carbon 1, 4 and 5; note B)

R_STAFF = [Person(person_id="p-701", name="Orla V. Quint", title="Finance manager", employee_no="700701"),
           Person(person_id="p-702", name="Tam R. Bexley", title="AP supervisor", employee_no="700702")]


def r_graph(disclosures=(), delegations=()):
    return PeopleGraph(list(R_STAFF), list(disclosures), list(delegations), [])


def test_a_disclosure_id_column_is_not_read_as_the_supplier_id():
    row = {"disclosure_id": "DISC-001", "filed_on": "2024-01-01", "employee": "Tam R. Bexley (p-702)",
           "supplier": "Quillmere Castings Ltd", "nature": "owner"}
    people = r_graph(disclosures=[row])

    assert people.register_problems == {}
    assert people.disclosures[0]["supplier_id"] == ""
    assert people.disclosures_on_supplier("supplier-97001", "Quillmere Castings Ltd") == people.disclosures


def test_a_supplier_reference_column_without_a_party_word_is_still_the_supplier_id():
    row = {"filed_on": "2024-01-01", "employee": "Tam R. Bexley (p-702)", "vendor_name": "Quillmere Castings Ltd",
           "vendor_ref": "supplier-97001", "nature": "owner"}
    assert r_graph(disclosures=[row]).disclosures[0]["supplier_id"] == "supplier-97001"


@pytest.mark.parametrize("end_header", ["termination_date", "stop_date", "revoked_on", "ceases"])
def test_an_end_date_under_an_unknown_header_never_makes_a_delegation_permanent(end_header):
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "effective_date": "2025-01-01",
           end_header: "2025-01-15"}
    people = r_graph(delegations=[row])

    assert not people.delegations_to("p-702", date(2025, 3, 28)) or "delegations" in people.register_problems
    assert people.delegations_to("p-702", date(2025, 1, 10)) or "delegations" in people.register_problems


def test_an_unexplained_second_date_column_makes_the_delegations_register_a_problem():
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "effective_date": "2025-01-01",
           "zeitpunkt": "2025-01-15"}
    people = r_graph(delegations=[row])

    assert "delegations" in people.register_problems
    assert not people.delegations_to("p-702", date(2025, 3, 28))


def test_register_cells_naming_staff_by_bare_id_or_employee_number_are_read():
    rows = [{"filed_on": "2024-01-01", "employee": "p-702", "supplier": "Quillmere Castings Ltd", "nature": "owner"},
            {"filed_on": "2024-02-01", "employee": "700701", "supplier": "Harbin Fold LLC", "nature": "owner"}]
    people = r_graph(disclosures=rows)

    assert people.register_problems == {}
    assert len(people.disclosures_of("p-702")) == 1 and len(people.disclosures_of("p-701")) == 1


def test_two_digit_years_read_as_this_century():
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "25/03/25",
           "valid_to": "10/04/25"}
    people = r_graph(delegations=[row])

    assert people.register_problems == {}
    assert people.delegations_to("p-702", date(2025, 4, 1))


def test_a_grantor_column_with_a_former_employee_is_not_taken_for_the_start_date():
    rows = [{"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "2025-01-01",
             "valid_to": "2025-01-15"},
            {"from": "Pim A. Leaver", "to": "Tam R. Bexley (p-702)", "valid_from": "2025-02-01",
             "valid_to": "2025-02-15"}]
    people = r_graph(delegations=rows)

    assert people.register_problems == {}
    assert people.delegations_to("p-702", date(2025, 2, 10)) and not people.delegations_to("p-702", date(2025, 3, 1))


@pytest.fixture
def ledger_order():
    from auditclue import registers

    yield registers
    registers.use_ledger_order(None)


@pytest.mark.parametrize("fmt,day_first", [("dmy", True), ("mdy", False)])
def test_ambiguous_register_dates_follow_the_ledgers_detected_order(ledger_order, tmp_path, fmt, day_first):
    (tmp_path / "state").mkdir()
    (tmp_path / "db").mkdir()
    (tmp_path / "state" / "ingest_summary.json").write_text(
        '{"ledger": {"date_format": "%s"}}' % fmt, encoding="utf-8")

    class Db:  # what PeopleGraph.load and the cross-checks hold: a session on <case>/db
        _path = str(tmp_path / "db")

    assert ledger_order.adopt_ledger_order(Db()) is day_first
    row = {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "04/02/2025",
           "valid_to": "06/02/2025"}
    people = r_graph(delegations=[row])

    assert bool(people.delegations_to("p-702", date(2025, 2, 5))) is day_first  # 4-6 February when day first
    assert bool(people.delegations_to("p-702", date(2025, 4, 3))) is not day_first  # 2-6 April when month first
    assert ledger_order.to_day("04/02/2025") == (date(2025, 2, 4) if day_first else date(2025, 4, 2))


def test_without_an_ingest_summary_the_order_is_todays(ledger_order, tmp_path):
    class Db:
        _path = str(tmp_path / "db")

    assert ledger_order.adopt_ledger_order(Db()) is None
    assert ledger_order.to_day("04/02/2025") == date(2025, 4, 2)
    assert ledger_order.to_day("13.02.2025") == date(2025, 2, 13)


def test_a_day_first_ledger_still_holds_a_register_that_mixes_both_orders(ledger_order):
    ledger_order.use_ledger_order(True)
    rows = [{"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "13/01/2025",
             "valid_to": "20/01/2025"},
            {"from": "Orla V. Quint (p-701)", "to": "Tam R. Bexley (p-702)", "valid_from": "03/25/2025",
             "valid_to": "04/10/2025"}]
    assert "delegations" in r_graph(delegations=rows).register_problems


def test_an_operator_can_name_the_columns_of_a_register_the_reader_cannot_tell(monkeypatch):
    row = {"a": "Orla V. Quint (p-701)", "b": "Tam R. Bexley (p-702)", "c": "2025-03-25", "d": "2025-04-10"}
    assert "delegations" in r_graph(delegations=[row]).register_problems
    monkeypatch.setenv("AUDIT_CLUE_REGISTER_COLUMNS",
                       '{"delegations": {"grantor": "a", "grantee": "b", "start": "c", "end": "d"}}')
    people = r_graph(delegations=[row])

    assert people.register_problems == {}
    assert people.delegations_to("p-702", date(2025, 4, 1)) and not people.delegations_to("p-702", date(2025, 4, 11))


def test_an_operator_column_name_that_is_not_in_the_register_is_a_problem(monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_REGISTER_COLUMNS", '{"disclosures": {"filed": "nope"}}')
    row = {"filed_on": "2024-01-01", "employee": "Tam R. Bexley (p-702)", "supplier": "Quillmere Castings Ltd"}
    assert "AUDIT_CLUE_REGISTER_COLUMNS" in r_graph(disclosures=[row]).register_problems["disclosures"]


# ---------------------------------------------------------------- unreadable registers hold only what they could clear
# (carbon 1)

from test_cases import CLAIMANT, EXPAPP, TOLD, claim_case, claim_facts, correspondence, staff  # noqa: E402


@pytest.mark.parametrize("register", ["disclosures", "delegations"])
def test_an_unreadable_disclosures_or_delegations_register_does_not_hold_an_own_overclaim(register):
    facts = claim_facts(claimed="72.79") + correspondence(TOLD, "The amounts are as submitted.")
    bad = staff(**{register: [{"x": "bad"}]})
    cases = run(facts, [claim_case(facts, knowledge=True)], people=bad)

    assert bad.register_problems.get(register)
    assert of(cases, CLAIMANT).status == "ready"
    # the approver of the claim is a case a delegation could clear: it holds the register's question
    approver = of(cases, EXPAPP)
    assert (register == "delegations") == any(c.kind == "unreadable_register" for c in approver.counter)


def test_the_hold_names_the_register_and_the_operator_setting():
    cases = run17(l1_facts(), people=staff17(delegations=[{"a": "x", "b": "y"}]))
    questions = [c.question for x in cases if x.person_id == GLACCT for c in x.counter if c.kind == "unreadable_register"]

    assert questions and "delegations" in questions[0] and "AUDIT_CLUE_REGISTER_COLUMNS" in questions[0]


# ---------------------------------------------------------------- a disclosure naming the supplier by name and id
# (carbon 5)


@pytest.mark.parametrize("subject_id", ["", "Quillmere Castings Ltd"])
def test_a_disclosure_with_name_and_id_still_clears_a_hypothesis_keyed_by_the_name(subject_id):
    from auditclue.roles import derive_roles

    row = {"filed_on": "2023-01-04", "employee": "Tam R. Bexley (p-702)", "supplier": "Quillmere Castings Ltd",
           "supplier_id": "supplier-97001", "nature": "owner"}
    people = r_graph(disclosures=[row])
    result = derive_roles([], subject_id, "supplier", "Quillmere Castings Ltd", [], people)

    assert [r.role for r in result.roles.get("p-702", [])] == ["declared_interest"]
    assert people.disclosures_on_supplier(subject_id, "Quillmere Castings Ltd") == people.disclosures


def test_a_disclosure_of_another_supplier_id_with_the_same_name_does_not_clear():
    from auditclue.roles import derive_roles

    row = {"filed_on": "2023-01-04", "employee": "Tam R. Bexley (p-702)", "supplier": "Quillmere Castings Ltd",
           "supplier_id": "supplier-97002", "nature": "owner"}
    people = r_graph(disclosures=[row])

    assert "p-702" not in derive_roles([], "supplier-97001", "supplier", "Quillmere Castings Ltd", [], people).roles
    assert people.disclosures_on_supplier("supplier-97001", "Quillmere Castings Ltd") == []


# ---------------------------------------------------------------- case pruning and the selector's L1 follow-up
# (neon 1, carbon 2; three reviewers)


def _l1_followup(prune):
    from auditclue.cases import build_cases
    from auditclue.models import Lead
    from test_cases import payee_setup17, received, wire17

    lead = Lead(lead_id="sa-44", pattern="self_approval", entry_ids=[W1], counterparties=[WIRE_PAYEE],
                candidate_person_ids=[GLACCT], proving_document_kinds=[], strength=0.4, innocent_checks=[],
                summary="weak: self-approved wire")
    from auditclue.roles import EntryPeople

    facts = wire17() + payee_setup17()  # the wire and the payee's setup are held; GLACCT's own files are not
    ledger = {W1: EntryPeople(GLACCT, GLACCT, "2025-04-02")}  # the ledger: GLACCT keyed and approved the wire
    return lead, build_cases([lead], facts, staff17(), received=received(facts), prune=prune, entry_people=ledger)


def test_pruning_keeps_a_case_the_selectors_l1_link_request_waits_on():
    from auditclue import selector

    lead, cases = _l1_followup(prune=True)
    (case,) = [c for c in cases if c.person_id == GLACCT]

    class Held:
        def held(self, entry_id):
            return entry_id == W1

    kinds = {selector.subject_key(case.hypothesis, {lead.lead_id: lead}): {"payee_setup", "account_holder"}}
    gap = selector._link_gap(case, case.hypothesis, Held(), kinds, {lead.lead_id: lead})
    assert gap and gap["kind"] == "bank_change_history" and gap["subject_person"] == GLACCT


def test_pruning_still_drops_an_open_weak_case_with_no_document():
    from auditclue.cases import build_cases
    from auditclue.models import Lead

    lead = Lead(lead_id="fp-44", pattern="fast_payment", entry_ids=["GJ-9-4401"], counterparties=["Orwen Paper"],
                candidate_person_ids=[GLACCT], proving_document_kinds=[], strength=0.3, innocent_checks=[],
                summary="weak")
    assert build_cases([lead], [], staff17(), received=set(), prune=True) == []
    assert build_cases([lead], [], staff17(), received=set(), prune=False)


# ---------------------------------------------------------------- invoice lines tie a price finding to its entries
# (neon 4a)

from test_cases import BUYER, mismatch  # noqa: E402

B1_E = ("GJ-9-4411", "GJ-9-4412")


def b1_facts():
    out = []
    for n, e in enumerate(B1_E, start=1):
        doc = f"d44-inv-{n}"
        row = {"Item": "BRG-7", "Qty": "10", "Unit price": "48.00", "Line total": "480.00"}
        out += [fact(doc, "supplier_invoice", "line", None, None, (e,), f"INV-44{n}", value="BRG-7", details=row,
                     quote="BRG-7 | 10 | 48.00 | 480.00", locator="row 1"),
                fact(f"d44-po-{n}", "purchase_order", "requested_by", BUYER, "Gideon F. Harl", (e,), f"PO-44{n}",
                     quote="Requested by: Gideon F. Harl")]
    return out


@pytest.mark.parametrize("unresolved", [False, True])
def test_an_invoice_price_finding_ties_its_invoice_lines_to_the_scheme_entries(unresolved):
    facts = b1_facts()
    m = mismatch("invoice_price_above_standard", facts, [BUYER], {BUYER: {}}, entries=list(B1_E))
    m.severity_components["route"] = "judgement"
    if unresolved:  # the honest twin: no peer pays the standard, the excess is not established
        m.severity_components["unresolved"] = "invoices of the item by other requesters not held"
    case = of(run(facts, [m]), BUYER)

    assert any(c.name == "contradiction" and c.route == "invoice_price_above_standard" for c in case.components)
    assert case.status == ("open" if unresolved else "strong_candidate")
    assert case.status != "ready"


def test_a_money_route_price_finding_without_knowledge_is_never_ready():
    facts = b1_facts()
    m = mismatch("invoice_price_above_standard", facts, [BUYER], {BUYER: {"benefit": True}}, entries=list(B1_E))
    m.severity_components["route"] = "money"
    case = of(run(facts, [m]), BUYER)

    assert any(c.name == "contradiction" for c in case.components)
    assert case.status != "ready"


# ---------------------------------------------------------------- cross-checks (crosschecks.neon 1-4)


def _dispatch(doc, *days):
    return [Fact(document_id=doc, doc_kind="dispatch_record", entry_ids=["GJ-9-4421"], kind="line", label="Order",
                 value=f"SO-44{n}", details={"Order": f"SO-44{n}", "Shipped on": d}, quote=f"SO-44{n} | {d}",
                 locator=f"row {n}") for n, d in enumerate(days, start=1)]


def test_an_ambiguous_shipment_date_follows_the_order_its_own_document_shows():
    from auditclue.crosschecks.context import Context
    from auditclue.crosschecks.periods import _ship_dates

    dmy = _dispatch("d44-dmy", "04/03/2025", "28/03/2025")  # a day-first document: 4 March and 28 March
    mdy = _dispatch("d44-mdy", "04/03/2025", "03/28/2025")  # a month-first document: 3 April and 28 March
    ctx = Context(dmy + mdy, None, PeopleGraph([], [], [], []))

    assert sorted(d for d, _, _ in _ship_dates(ctx, ["d44-dmy"])) == [date(2025, 3, 4), date(2025, 3, 28)]
    assert sorted(d for d, _, _ in _ship_dates(ctx, ["d44-mdy"])) == [date(2025, 3, 28), date(2025, 4, 3)]


def test_a_document_that_shows_no_order_keeps_the_ledgers():
    from auditclue.crosschecks.base import to_date
    from auditclue.crosschecks.context import Context

    Context(_dispatch("d44-none", "04/03/2025"), None, PeopleGraph([], [], [], []))
    assert to_date("04/03/2025", "d44-none") == date(2025, 4, 3)


from types import SimpleNamespace  # noqa: E402

CC_STAFF = [Person(person_id="p-441", name="Rhea D. Clerk", title="Billing clerk"),
            Person(person_id="p-442", name="Otto V. Director", title="Sales director"),
            Person(person_id="p-443", name="Ned G. Booker", title="General ledger accountant")]
E_SALE, E_COGS, E_ASSET = "GJ-9-4431", "GJ-9-4432", "GJ-9-4433"


def cf(doc, doc_kind, kind, label, *, entries, pid=None, value=None, details=None, quote=None, day=None):
    name = {p.person_id: p.name for p in CC_STAFF}.get(pid)
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name, person_id=pid, resolution="id" if pid else None, value=value, date=day,
                details=details or {}, quote=quote or f"{label}: {name or value or ''}",
                locator=f"{label} {value or name or ''}")


def periods_ctx(facts, rows, docs_of):
    from auditclue.crosschecks.context import Context

    ctx = Context(facts, None, PeopleGraph(list(CC_STAFF), [], [], []))
    messages = [(" ".join([f.quote or "", f.value or ""]), ctx.resolve(f)) for f in facts
                if f.kind in ("sent_message", "statement") and ctx.resolve(f)]
    quarter = SimpleNamespace(label="Q1 2025", end=date(2025, 3, 31))
    ctx._cache["periods_index"] = SimpleNamespace(
        rows=rows, docs_of=docs_of, messages=messages, held={e for f in facts for e in f.entry_ids},
        exp={"6100 Repairs and maintenance", "Plant maintenance"}, fixed={"1500 Plant and Machinery"},
        cal=SimpleNamespace(period_of=lambda day, kind: quarter), period_end=lambda day, kind: date(2025, 3, 31),
        _flows=lambda: (set(), set()))
    return ctx


def sale_row():
    return {E_SALE: {"entry": E_SALE, "date": date(2025, 3, 28), "doc": "INV-4431", "revenue": 9000.0,
                     "debited": {"1200 Receivables"}, "credited": {"4000 Sales"}, "legs": []}}


def test_a_written_instruction_naming_the_sales_order_makes_the_director_the_candidate_not_the_clerk():
    from auditclue.crosschecks.periods import revenue_before_delivery

    facts = [cf("d44-so", "sales_order", "field", "Sales order", entries=[E_SALE], value="SO-4431"),
             cf("d44-so", "sales_order", "overridden_by", "Billing release overridden by", entries=[E_SALE], pid="p-441"),
             cf("d44-dn", "delivery_note", "date", "Shipped on", entries=[E_COGS], value="2025-04-04", day="2025-04-04"),
             cf("d44-co", "entry_correspondence", "sent_message", "From", entries=[E_SALE], pid="p-442",
                quote="Please release SO-4431 today so it counts this quarter.")]
    ctx = periods_ctx(facts, sale_row(), {E_SALE: ["d44-so", "d44-dn", "d44-co"]})
    (m,) = revenue_before_delivery(ctx)

    assert m.persons == ["p-442"] and "p-441" not in m.persons
    assert any(E_SALE in ctx.by_id[i].entry_ids for i in m.fact_ids)  # the gate can tie it to the sale entry


def test_with_no_instruction_the_clerk_who_overrode_stays_the_candidate():
    from auditclue.crosschecks.periods import revenue_before_delivery

    facts = [cf("d44-so", "sales_order", "field", "Sales order", entries=[E_SALE], value="SO-4431"),
             cf("d44-so", "sales_order", "overridden_by", "Billing release overridden by", entries=[E_SALE], pid="p-441"),
             cf("d44-dn", "delivery_note", "date", "Shipped on", entries=[E_COGS], value="2025-04-04", day="2025-04-04")]
    ctx = periods_ctx(facts, sale_row(), {E_SALE: ["d44-so", "d44-dn"]})
    (m,) = revenue_before_delivery(ctx)

    assert m.persons == ["p-441"]


def asset_case(coding, *, table=False, message="Please capitalise INV-4433 as plant and equipment."):
    row = {E_ASSET: {"entry": E_ASSET, "date": date(2025, 2, 10), "doc": "INV-4433", "revenue": 0.0,
                     "debited": {"1500 Plant and Machinery"}, "credited": {"2000 Payables"}, "legs": [
                         ("1500 Plant and Machinery", 6200.0, 0.0), ("2000 Payables", 0.0, 6200.0)]}}
    facts = [cf("d44-si", "supplier_invoice", "line", "Description", entries=[E_ASSET], value="Office cleaning hours",
                details={"Description": "Office cleaning hours", "Amount": "6200.00"})]
    if table:
        facts.append(cf("d44-av", "ap_voucher", "line", "Line", entries=[E_ASSET], value="1",
                        details={"Line": "1", "GL Account": coding, "Amount": "6200.00"}))
    else:
        facts.append(cf("d44-av", "ap_voucher", "field", "GL Account", entries=[E_ASSET], value=coding))
    if message:
        facts.append(cf("d44-co", "entry_correspondence", "sent_message", "From", entries=[E_ASSET], pid="p-443",
                        quote=message))
    return periods_ctx(facts, row, {E_ASSET: ["d44-si", "d44-av", "d44-co"]})


def _asset(ctx):
    from auditclue.crosschecks.periods import costs_booked_as_asset

    (m,) = costs_booked_as_asset(ctx)
    return m


@pytest.mark.parametrize("coding", ["1500 Plant and Machinery", "Plant and machinery (fixed assets)"])
def test_an_asset_coding_is_no_expense_coding_even_if_an_expense_account_starts_with_the_same_word(coding):
    assert "unresolved" in _asset(asset_case(coding)).severity_components


@pytest.mark.parametrize("table", [False, True])
def test_an_expense_coding_in_a_field_or_a_table_column_is_a_contradiction(table):
    m = _asset(asset_case("6100 Repairs and maintenance", table=table))
    assert m.severity_components["contradiction"] > 0 and "unresolved" not in m.severity_components


def test_a_capitalise_instruction_without_a_period_word_names_its_writer():
    assert _asset(asset_case("6100 Repairs and maintenance")).persons == ["p-443"]
    assert _asset(asset_case("6100 Repairs and maintenance", message="Code INV-4433 to fixed assets.")).persons == \
        ["p-443"]
    assert _asset(asset_case("6100 Repairs and maintenance", message="INV-4433 received, thanks.")).persons == []


# ---------------------------------------------------------------- reader: two readings of a text-less document
# (reader.neon 1-5)

from test_reader import STAFF as R_PEOPLE, TwoModelLlm, blank_pdf_doc, fake_pdf, image_doc, read_cached  # noqa: E402
from auditclue.reader import read_document  # noqa: E402


def settled(f):
    return not f.needs_review and not f.unverified_quote


def test_two_readings_agree_on_an_amount_only_under_the_same_label(tmp_path):
    m1 = [{"kind": "amount", "label": "Total", "value": "50.00", "quote": "50.00"}]
    m2 = [{"kind": "amount", "label": "Subtotal", "value": "50.00", "quote": "50.00"},
          {"kind": "amount", "label": "Total", "value": "60.00", "quote": "60.00"}]
    facts = read_document(image_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": m1, "fake-flash": m2}))

    assert not [f for f in facts if f.kind == "amount" and settled(f)]


def test_two_readings_agree_on_a_party_only_in_the_same_role(tmp_path):
    m1 = [{"kind": "party", "label": "Supplier", "subject_name": "Quillmere Tools Ltd", "quote": "Quillmere Tools Ltd"}]
    m2 = [{"kind": "party", "label": "Bill to", "subject_name": "Quillmere Tools Ltd", "quote": "Quillmere Tools Ltd"}]
    facts = read_document(image_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": m1, "fake-flash": m2}))

    assert not [f for f in facts if f.kind == "party" and settled(f)]


def test_two_amounts_that_differ_only_in_trailing_zeros_agree(tmp_path):
    m1 = [{"kind": "amount", "label": "Total", "value": "USD 100", "quote": "100"}]
    m2 = [{"kind": "amount", "label": "Total", "value": "USD 100.00", "quote": "100.00"}]
    facts = read_document(image_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": m1, "fake-flash": m2}))

    assert [f for f in facts if f.kind == "amount" and settled(f)]


def test_two_unreadable_amounts_never_agree_as_two_empty_values(tmp_path):
    m1 = [{"kind": "amount", "label": "Total", "value": "about sixty", "quote": "sixty"}]
    m2 = [{"kind": "amount", "label": "Total", "value": "roughly seventy", "quote": "seventy"}]
    facts = read_document(image_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": m1, "fake-flash": m2}))

    assert not [f for f in facts if f.kind == "amount" and settled(f)]


@pytest.mark.parametrize("second", [
    [{"kind": "owner_of", "subject_name": "Ann B. Example", "quote": "Ann"}],
    [{"kind": "owner_of", "subject_name": "Ann B. Example", "counterparty": "Other Co", "quote": "Ann"}],
], ids=["counterparty_missing", "counterparty_differs"])
def test_an_owner_link_two_readings_disagree_on_is_kept_for_review(tmp_path, second):
    first = [{"kind": "owner_of", "subject_name": "Ann B. Example", "counterparty": "Acme Ltd", "quote": "Ann"}]
    facts = read_document(blank_pdf_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": first, "fake-flash": second}))

    owners = [f for f in facts if f.kind == "owner_of"]
    assert owners and not [f for f in owners if settled(f)]


def test_an_owner_link_both_readings_tie_to_the_same_entity_is_established(tmp_path):
    reading = [{"kind": "party", "label": "Entity", "subject_name": "Acme Ltd", "value": "REG-4401", "quote": "Acme"},
               {"kind": "owner_of", "subject_name": "Ann B. Example", "counterparty": "Acme Ltd", "quote": "Ann"}]
    facts = read_document(blank_pdf_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": reading, "fake-flash": reading}))

    (owner,) = [f for f in facts if f.kind == "owner_of"]
    assert settled(owner) and owner.counterparty == "Acme Ltd"


def test_an_owner_link_with_no_entity_named_by_either_reading_is_kept_for_review(tmp_path):
    reading = [{"kind": "owner_of", "subject_name": "Ann B. Example", "quote": "Ann"}]
    facts = read_document(blank_pdf_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": reading, "fake-flash": reading}))

    assert not [f for f in facts if f.kind == "owner_of" and settled(f)]


def _receipt_reading():
    return [{"kind": "amount", "label": "Total", "value": "63.25", "quote": "Total 63.25"}]


def test_a_cached_first_reading_from_an_older_prompt_is_read_again_with_the_second(tmp_path):
    import json

    receipt = image_doc(tmp_path)
    read_document(receipt, R_PEOPLE, TwoModelLlm({"fake-pro": _receipt_reading()}, failing={
        "fake-flash": ValueError("400"), "fake-spare": ValueError("400")}), cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["document"].pop("prompt", None)  # a reading stored before prompts were versioned
    path.write_text(json.dumps(cached))
    llm = TwoModelLlm({"fake-pro": _receipt_reading(), "fake-flash": _receipt_reading()})
    facts = read_document(receipt, R_PEOPLE, llm, cache_dir=tmp_path / "facts")

    assert read_cached(tmp_path, receipt)["llm_pending"] is False
    assert any(settled(f) for f in facts if f.kind == "amount")


def test_two_stored_readings_by_the_same_model_are_not_two_readings(tmp_path):
    import json

    receipt = image_doc(tmp_path)
    read_document(receipt, R_PEOPLE, TwoModelLlm({"fake-pro": _receipt_reading(), "fake-flash": _receipt_reading()}),
                  cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["second_reading"]["model"] = cached["llm_reading"]["document"]["model"]
    cached["reader_version"] = -1  # re-reconcile from the stored readings, offline
    path.write_text(json.dumps(cached))
    facts = read_document(receipt, R_PEOPLE, None, cache_dir=tmp_path / "facts")

    assert not any(settled(f) for f in facts if f.kind == "amount")


def test_a_scan_with_stray_text_never_keeps_a_parser_issuer_the_readings_do_not_give(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "supplier_invoice-4401.pdf", "Acme Corp")  # 9 characters: a scan
    m = [{"kind": "issuer", "subject_name": "Real Vendor Ltd", "quote": "Real Vendor Ltd"}]
    facts = read_document(doc, R_PEOPLE, TwoModelLlm({"fake-pro": m, "fake-flash": m}))

    assert not [f for f in facts if f.kind == "issuer" and f.subject_name == "Acme Corp" and settled(f)]
    assert [f for f in facts if f.kind == "issuer" and f.subject_name == "Real Vendor Ltd" and settled(f)]


def test_a_scan_whose_second_reading_failed_establishes_nothing_from_the_first(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "supplier_invoice-4402.pdf", "Acme Corp")
    m = [{"kind": "issuer", "subject_name": "Acme Corp", "quote": "Acme Corp"}]
    facts = read_document(doc, R_PEOPLE, TwoModelLlm({"fake-pro": m}, failing={
        "fake-flash": ValueError("400"), "fake-spare": ValueError("400")}))

    assert not [f for f in facts if f.kind == "issuer" and settled(f)]


# ---------------------------------------------------------------- a dual-dated self-approved wire (carbon 6)

from test_cases import t23_delegation  # noqa: E402


def dual_dated(posting="2025-04-01"):
    facts = l1_facts()
    wire = next(f for f in facts if f.kind == "date" and f.label == "Value date")
    return facts + [wire.model_copy(update={"fact_id": "", "label": "Posting date", "value": posting, "date": posting,
                                            "quote": f"Posting date: {posting}", "locator": f"Posting date {posting}"})]


def test_a_self_approved_wire_with_a_posting_and_a_value_date_is_still_an_own_act():
    assert "ready" in statuses(run17(dual_dated()), GLACCT)


@pytest.mark.parametrize("window", [("2025-03-25", "2025-04-10"), ("2025-04-02", "2025-04-10")],
                         ids=["both_days", "value_day_only"])
def test_a_delegation_on_either_day_of_a_dual_dated_wire_is_read_but_never_excuses_their_own_account(window):
    # task 49 (controller's ruling): the delegation is read on either day, and it never explains the wire into the
    # approver's own account
    people = staff17(delegations=[t23_delegation(*window)])
    cases = run17(dual_dated(), people=people)
    assert "ready" in statuses(cases, GLACCT)
    assert any("under a delegation" in c.summary for x in cases if x.person_id == GLACCT for c in x.components)


# ---------------------------------------------------------------- a no-cash finding on an entry a cash lead also flags
# (neon 4b): cases.attach_mismatches gives it its own route-B hypothesis as well


def test_a_no_cash_finding_on_an_entry_a_cash_lead_flags_still_gets_its_own_no_cash_case():
    from auditclue.models import Lead

    facts = b1_facts()
    lead = Lead(lead_id="sa-45", pattern="self_approval", entry_ids=[B1_E[0]], counterparties=["Orwen Paper"],
                candidate_person_ids=[BUYER], proving_document_kinds=[], strength=0.6, innocent_checks=[], summary="x")
    m = mismatch("costs_booked_as_asset", facts[:2], [BUYER], {BUYER: {}}, entries=[B1_E[0]])
    cases = run(facts, [m], leads=[lead])

    assert any(c.hypothesis.no_cash and any(x.check == "costs_booked_as_asset" for x in c.hypothesis.mismatches)
               for c in cases)


# ---------------------------------------------------------------- training suite (Task 43): T10, T12, T07/T08


def _ghost_pay(holder_pid, *, holder_name=None):
    """A leaver's pay (TECH) into an account; AP17 changed the leaver's payroll bank reference to it; APPR17 approved
    a rehire of the leaver. `holder_pid`: who the bank names as the account's holder."""
    acct = "ACCT-917000004401"
    row = {"Changed by": f"{name17(AP17)} ({AP17})", "Record": TECH, "Field": "payroll_bank_ref",
           "Old value": "ACCT-917000004400", "New value": acct}
    hr = {"HR action": "rehire", "Effective on": "2025-05-01", "Approved by": f"{name17(APPR17)} ({APPR17})"}
    return [lf("d44-slip", "payslip", "employee", "Employee", person=TECH, cp="PAYSLIP-44"),
            lf("d44-slip", "payslip", "payee_account", "Paid to account", person=TECH, cp="PAYSLIP-44", value=acct),
            lf("d44-slip", "payslip", "amount", "Net pay", person=TECH, cp="PAYSLIP-44", value="2631.28"),
            lf("d44-ech", "entry_change_history", "changed_by", "Changed by", person=AP17, cp=TECH,
               value="payroll_bank_ref", details=row),
            lf("d44-ech", "entry_change_history", "approved_by", "Approved by", person=APPR17, details=hr),
            lf("d44-ah", "account_holder", "bank_account", "Account", cp=acct, value=acct),
            lf("d44-ah", "account_holder", "account_holder", "Account holder", person=holder_pid,
               name=holder_name or name17(holder_pid), cp=acct, resolution="name")]


def test_an_approved_rehire_never_explains_pay_into_an_account_someone_else_holds():
    cases = run17(_ghost_pay(AP17))
    assert "cleared" not in statuses(cases, AP17)
    assert statuses(cases, AP17) & {"strong_candidate", "held", "ready"}


def test_an_approved_rehire_still_explains_pay_into_the_employees_own_account():
    cases = run17(_ghost_pay(TECH))
    assert not statuses(cases, AP17) & NOT_DECIDED
    assert not statuses(cases, TECH) & NOT_DECIDED


def _own_card(holder_pid):
    """A wire owed to a card issuer into an account the bank names `holder_pid` as holder of; GLACCT keyed it."""
    acct = "ACCT-917000004410"
    row = {"Date": "2025-02-08", "Journal entry": W1, "Paid out": "31469.09"}
    return [lf("d44-wire", "wire_instruction", "amount", "Amount", cp="WIRE-44", value="31469.09"),
            lf("d44-wire", "wire_instruction", "beneficiary", "Beneficiary name", name="Lumera Card Services",
               cp="WIRE-44"),
            lf("d44-wire", "wire_instruction", "payee_account", "Beneficiary account", cp="WIRE-44", value=acct),
            lf("d44-bs", "bank_statement", "bank_counterparty", "Counterparty", person=holder_pid, cp="ACCT-917999",
               details=row, resolution="name"),
            lf("d44-bs", "bank_statement", "bank_account", "Account", cp="ACCT-917999", value=acct, details=row),
            lf("d44-ah", "account_holder", "bank_account", "Account", cp=acct, value=acct),
            lf("d44-ah", "account_holder", "account_holder", "Account holder", person=holder_pid, cp=acct,
               resolution="name"),
            lf("d44-ps", "payee_setup", "bank_account", "Account", cp=acct, value=acct),
            lf("d44-ps", "payee_setup", "entered_by", "Account entered on that payment by", person=GLACCT, cp=acct)]


def test_money_owed_to_a_card_issuer_wired_into_the_keyers_own_account_is_routed_even_where_the_bank_row_names_them():
    case_statuses = statuses(run17(_own_card(GLACCT)), GLACCT)
    assert case_statuses & {"strong_candidate", "held", "ready"}


def test_a_card_issuers_own_account_keyed_by_the_clerk_stays_down():
    assert not statuses(run17(_own_card(AP17)), GLACCT) & NOT_DECIDED  # the holder is someone else, not GLACCT


def test_household_ownership_of_the_counterparty_without_a_disclosure_is_own_benefit():
    from test_cases import personnel

    facts = personnel(GLACCT, home="5 Canal Row; Portwick", contact=("Ilka R. Brannigan", "spouse"))
    facts += [lf("d44-reg", "registry_extract", "owner_of", "Name", name="Ilka R. Brannigan", cp=WIRE_PAYEE,
                 value="40 percent", resolution="id")]
    facts = [f.model_copy(update={"person_id": None, "resolution": None}) if f.doc_kind == "registry_extract" else f
             for f in facts]
    from auditclue.cases import CaseFile, Hypothesis
    from auditclue.gate import AccountIndex, HypContext, components

    people = staff17()
    idx = AccountIndex(facts, people)
    hyp = Hypothesis(hypothesis_id="H-44", subject_id="", subject_kind="supplier", scheme="fast_payment",
                     subject_name=WIRE_PAYEE, lead_ids=[], entry_ids=[W1])
    case = CaseFile(person_id=GLACCT, hypothesis_id="H-44", lead_id="", hypothesis=hyp, person_name=name17(GLACCT))
    ctx = HypContext(related=facts, facts={f.fact_id: f for f in facts}, mismatches=[], all_mismatches=[],
                     people=people, entry_people={}, repetition={}, motive_ids=set(), index=idx, ledger_rows=[],
                     motives=[], motive_links=[])
    found, _, _ = components(case, ctx)
    assert [c.route for c in found if c.name == "own_benefit"] == ["household_ownership"]

    declared = staff17([{"filed_on": "2019-01-01", "employee": f"{name17(GLACCT)} ({GLACCT})", "supplier": WIRE_PAYEE,
                         "nature": "spouse is a member"}])
    from auditclue.roles import derive_roles

    case.roles = derive_roles([W1], "", "supplier", WIRE_PAYEE, facts, declared).roles.get(GLACCT, [])
    ctx.people, ctx.index = declared, AccountIndex(facts, declared)
    found, _, _ = components(case, ctx)
    assert not [c for c in found if c.route == "household_ownership"]  # the timely disclosure: no benefit


# ---------------------------------------------------------------- reader_common: dates and amounts (follow-up)


@pytest.mark.parametrize("text,want", [("02/13/2025", "2025-02-13"), ("13/02/2025", "2025-02-13"),
                                        ("2025-02-13", "2025-02-13"), ("13 Feb 2025", "2025-02-13"),
                                        ("04/03/2025", "2025-04-03"), ("31.03.2025", "2025-03-31")])
def test_a_date_alone_reads_as_today_unless_its_own_value_shows_the_order(text, want, ledger_order):
    from auditclue.reader_common import normalise_date

    assert normalise_date(text) == want


def test_a_documents_own_dates_decide_the_order_of_its_ambiguous_ones(ledger_order):
    from auditclue.reader_common import document_day_order, normalise_date, reading_order

    assert document_day_order("Shipped 28/03/2025\nOrdered 04/03/2025") is True
    assert document_day_order("Shipped 03/28/2025\nOrdered 04/03/2025") is False
    assert document_day_order("Dated 4 March 2025. Paid 04/03/2025") is True  # a written day-first date
    assert document_day_order("Dated March 4, 2025. Paid 04/03/2025") is False
    assert document_day_order("Paid 04/03/2025") is None
    with reading_order(True):
        assert normalise_date("04/03/2025") == "2025-03-04"
        assert normalise_date("03/28/2025") == "2025-03-28"  # its own value still wins
    assert normalise_date("04/03/2025") == "2025-04-03"


def test_a_documents_dates_follow_the_ledgers_order_when_the_document_shows_none(ledger_order):
    from auditclue.reader_common import normalise_date

    ledger_order.use_ledger_order(True)
    assert normalise_date("04/03/2025") == "2025-03-04"


@pytest.mark.parametrize("text,want", [("USD 3,229.20", "3229.20"), ("63.25", "63.25"), ("$63.25", "63.25"),
                                        ("€ 1.234,50", "1234.50"), ("(120.00)", "-120.00"), ("63.25 EUR", "63.25"),
                                        ("£1,200.00", "1200.00"), ("1.234", "1.234"), ("30", None), ("2025", None),
                                        ("USD 30", "30")])
def test_amounts_with_symbols_codes_separators_and_brackets(text, want):
    from auditclue.reader_common import normalise_amount

    assert normalise_amount(text) == want


def test_a_scanned_receipt_with_a_dollar_total_agrees_across_two_readings(tmp_path):
    m1 = [{"kind": "amount", "label": "Total", "value": "$63.25", "quote": "$63.25"}]
    m2 = [{"kind": "amount", "label": "Total", "value": "USD 63.25", "quote": "63.25"}]
    facts = read_document(image_doc(tmp_path), R_PEOPLE, TwoModelLlm({"fake-pro": m1, "fake-flash": m2}))

    assert [f.value for f in facts if f.kind == "amount" and settled(f)] == ["63.25"]


def test_a_day_first_document_reads_its_ambiguous_dates_day_first(tmp_path):
    from test_reader import make_doc

    html = ("<html><body><table class='kv'><tr><th>Dispatch</th><td>DN-4401</td></tr>"
            "<tr><th>Ordered on</th><td>28/02/2025</td></tr><tr><th>Shipped on</th><td>04/03/2025</td></tr>"
            "</table></body></html>")
    facts = read_document(make_doc(tmp_path, "dispatch_record-4401.html", html, "text/html"), R_PEOPLE, None)

    assert {f.label: f.value for f in facts if f.kind == "date"} == {"Ordered on": "2025-02-28",
                                                                     "Shipped on": "2025-03-04"}


# ---------------------------------------------------------------- a register hold at 09:30: shown, then resolved
# by the operator setting and a rebuild (carbon 1 follow-up)

from test_adapter import copy_records, investigation  # noqa: E402
from test_loop import FakePbc, _claim_entry  # noqa: E402
import minicase  # noqa: E402

# two columns that name staff, neither headed as the declaring employee: the reader cannot tell which one declares
RENAMED = ("ALTER TABLE disclosures ADD COLUMN w String DEFAULT employee", "ALTER TABLE disclosures UPDATE w = employee WHERE 1",
           "ALTER TABLE disclosures RENAME COLUMN employee TO x")


def test_a_renamed_disclosures_register_is_shown_with_its_file_and_reads_again_with_the_operator_setting(
        tmp_path_factory, tmp_path, monkeypatch):
    import json

    from auditclue import adapter

    with minicase.session(tmp_path_factory, *minicase.insert_entries(_claim_entry), *RENAMED) as db:
        monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
        copy_records(tmp_path / "data" / "practice" / "records")
        pbc = FakePbc()
        inv = investigation(db, pbc)
        inv.prepare()
        inv.run()
        assert "AUDIT_CLUE_REGISTER_COLUMNS" in inv.people.register_problems["disclosures"]
        held = [c for c in inv.cases if any(k.kind == "unreadable_register" for k in c.counter)]
        assert held
        adapter.export(inv, tmp_path / "out")
        snap = json.loads((tmp_path / "out" / "snapshot.json").read_text(encoding="utf-8"))
        refs = [e["ref"] for h in snap["hypotheses"] for e in h["counter_evidence"]
                if "disclosures register" in e.get("summary", "")]
        assert refs and refs[0]["type"] == "row" and refs[0]["file"].startswith("disclosures/"), (
            [h.get("evidence") for h in snap["hypotheses"]][:2], list(snap["hypotheses"][0]))
        inv.close()

        monkeypatch.setenv("AUDIT_CLUE_REGISTER_COLUMNS", '{"disclosures": {"employee": "x"}}')
        again = investigation(db, pbc)
        again.prepare()
        assert again.people.register_problems == {}
        assert not [c for c in again.cases if any(k.kind == "unreadable_register" for k in c.counter)]
        again.close()
