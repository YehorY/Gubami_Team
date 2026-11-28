"""Document cross-checks: one planted mismatch and innocent look-alikes per check, plus regression tests
rebuilt from the review probes (task-13-review-1.md).

Facts are written by hand in the shape the reader produces (see auditclue/facts.py); the ledger and the
access-rights records, where a check needs them, are a tiny in-memory chDB session.
"""

import itertools

import pytest
from chdb import session as chs

from auditclue.crosschecks import (
    REGISTRY,
    Mismatch,
    mismatches_to_leads,
    run_crosschecks,
    run_crosschecks_report,
)
from auditclue.crosschecks.base import to_amount
from auditclue.crosschecks.context import Context
from auditclue.facts import Fact
from auditclue.models import Person
from auditclue.people import PeopleGraph

STAFF = [
    Person(person_id="p-1", name="Ann Q. Payee", title="Machine operator", department="Production"),
    Person(person_id="p-2", name="Bea R. Holder", title="Production technician", department="Production"),
    Person(person_id="p-3", name="Cal S. Payroll", title="Payroll administrator", department="People"),
    Person(person_id="p-4", name="Dan T. Buyer", title="Buyer", department="Procurement"),
    Person(person_id="p-5", name="Eli U. Stores", title="Stores clerk", department="Stores"),
    Person(person_id="p-6", name="Zara K. Pemwood", title="Department manager", department="Quality"),
    Person(person_id="p-7", name="Gus V. Clerk", title="AP specialist", department="Finance"),
    Person(person_id="p-8", name="Hal W. Approver", title="Finance manager", department="Finance"),
    Person(person_id="p-9", name="Ivy X. Payroll", title="Payroll administrator", department="People"),
]
TWINS = [Person(person_id="p-10", name="Omar J. Twin", title="Buyer", department="Procurement"),
         Person(person_id="p-11", name="Omar J. Twin", title="Machine operator", department="Production")]

_counter = itertools.count()


def people(disclosures=None, delegations=None, extra=()) -> PeopleGraph:
    return PeopleGraph(STAFF + list(extra), disclosures or [], delegations or [], [])


def F(doc: str, doc_kind: str, kind: str, label: str | None = None, *, entries=("E1",), name=None, pid=None,
      cp=None, value=None, date=None, details=None, locator=None, resolution=None) -> Fact:
    if pid and resolution is None:
        resolution = "id"
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name, person_id=pid, resolution=resolution, counterparty=cp, value=value, date=date,
                quote=f"{label}: {name or value}", locator=locator or f"loc {next(_counter)}",
                details=details or {})


def checks_of(mismatches: list[Mismatch], check: str) -> list[Mismatch]:
    return [m for m in mismatches if m.check == check]


def one(facts, check, db=None, graph=None) -> Mismatch:
    found = checks_of(run_crosschecks(facts, db, graph or people()), check)
    assert len(found) == 1, found
    return found[0]


def none_of(facts, check, db=None, graph=None) -> None:
    found = checks_of(run_crosschecks(facts, db, graph or people()), check)
    assert not found, [m.description for m in found]


# --- shared fact builders -------------------------------------------------------------------


def supplier_payment(account: str, *, entries=("E1", "E2"), amount="1000.00", date="2025-02-04", doc="d-pi"):
    return [
        F(doc, "payment_instruction", "party", "Supplier", entries=entries, name="Acme Tools Co", cp="PAY-1",
          value="supplier-9"),
        F(doc, "payment_instruction", "field", "Journal entry", entries=entries, cp="PAY-1", value="E2"),
        F(doc, "payment_instruction", "date", "Payment date", entries=entries, cp="PAY-1", value=date, date=date),
        F(doc, "payment_instruction", "payee_account", "Beneficiary account", entries=entries, cp="PAY-1",
          value=account),
        F(doc, "payment_instruction", "amount", "Amount", entries=entries, cp="PAY-1", value=amount),
    ]


def vendor_master(account: str, *, entries=("E1", "E2")):
    return [
        F("d-vm", "vendor_master", "field", "Supplier ID", entries=entries, cp="supplier-9", value="supplier-9"),
        F("d-vm", "vendor_master", "field", "Name", entries=entries, cp="supplier-9", value="Acme Tools Co"),
        F("d-vm", "vendor_master", "bank_account", "Remittance account", entries=entries, cp="supplier-9",
          value=account),
    ]


def payslip(account: str, *, pid="p-1", name="Ann Q. Payee", entry="E5", date="2025-04-25", net="2875.40",
            doc="d-ps"):
    return [
        F(doc, "payslip", "employee", "Employee", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc),
        F(doc, "payslip", "date", "Pay date", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc,
          value=date, date=date),
        F(doc, "payslip", "payee_account", "Paid to account", entries=(entry,), name=name, pid=pid,
          cp="PAYSLIP-" + doc, value=account),
        F(doc, "payslip", "amount", "Gross pay", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc,
          value="3690.15"),
        F(doc, "payslip", "amount", "Net pay", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc,
          value=net),
    ]


def personnel_file(account: str, *, pid="p-1", name="Ann Q. Payee", entry="E5", home="9 Weaver Road; Town",
                   doc="d-pf", leave=None):
    facts = [
        F(doc, "personnel_file", "employee", "Employee", entries=(entry,), name=name, pid=pid, cp=pid),
        F(doc, "personnel_file", "bank_account", "Payroll account", entries=(entry,), name=name, pid=pid, cp=pid,
          value=account),
        F(doc, "personnel_file", "address", "Home address", entries=(entry,), name=name, pid=pid, cp=pid,
          value=home),
        F(doc, "personnel_file", "manager", "Manager", entries=(entry,), name="Hal W. Approver", pid="p-8",
          cp=pid),
    ]
    if leave:
        facts.append(F(doc, "personnel_file", "date", "Leave date", entries=(entry,), name=name, pid=pid, cp=pid,
                       value=leave, date=leave))
    return facts


def account_holder(account: str, holder: str, holder_pid: str | None, *, entry="E5", address="9 Weaver Road; Town",
                   resolution=None, first_paid=None, first_entry=None):
    facts = [
        F("d-ah", "account_holder", "bank_account", "Account", entries=(entry,), cp=account, value=account),
        F("d-ah", "account_holder", "account_holder", "Account holder", entries=(entry,), name=holder,
          pid=holder_pid, resolution=resolution or ("name" if holder_pid else None), cp=account),
        F("d-ah", "account_holder", "address", "Holder address", entries=(entry,), cp=account, value=address),
    ]
    if first_paid:
        facts += [
            F("d-su", "payee_setup", "bank_account", "Account", entries=(entry,), cp=account, value=account),
            F("d-su", "payee_setup", "date", "First paid on", entries=(entry,), cp=account, value=first_paid,
              date=first_paid),
            F("d-su", "payee_setup", "field", "First payment", entries=(entry,), cp=account, value=first_entry),
        ]
    return facts


def bank_row(entry: str, account: str, paid_out: str, *, counterparty="Acme Tools Co", cp_pid=None,
             date="2025-02-04", doc="d-bs", row=1):
    details = {"Date": date, "Journal entry": entry, "Description": "payment", "Paid out": paid_out, "Paid in": "",
               "Counterparty": counterparty if not cp_pid else f"{counterparty} ({cp_pid})", "Account": account}
    loc = f"table 1 row {row} col "
    facts = [
        F(doc, "bank_statement", "date", "Date", entries=(entry,), cp="ACCT-OURS", value=date, date=date,
          locator=loc + '"Date"'),
        F(doc, "bank_statement", "field", "Journal entry", entries=(entry,), cp="ACCT-OURS", value=entry,
          locator=loc + '"Journal entry"'),
        F(doc, "bank_statement", "field", "Description", entries=(entry,), cp="ACCT-OURS", value="payment",
          locator=loc + '"Description"'),
        F(doc, "bank_statement", "amount", "Paid out", entries=(entry,), cp="ACCT-OURS", value=paid_out,
          locator=loc + '"Paid out"'),
        F(doc, "bank_statement", "bank_counterparty", "Counterparty", entries=(entry,), name=counterparty,
          pid=cp_pid, cp="ACCT-OURS", date=date, details=details, locator=loc + '"Counterparty"'),
        F(doc, "bank_statement", "bank_account", "Account", entries=(entry,), cp="ACCT-OURS", value=account,
          details=details, locator=loc + '"Account"'),
    ]
    if row == 1:
        facts.insert(0, F(doc, "bank_statement", "bank_account", "Account", entries=(entry,), cp="ACCT-OURS",
                          value="ACCT-OURS", locator='header "Account"'))
    return facts


def wire(amount: str, *, entry="E7", account="ACCT-W"):
    return [
        F("d-wi", "wire_instruction", "date", "Value date", entries=(entry,), cp="WIRE-1", value="2025-03-19",
          date="2025-03-19"),
        F("d-wi", "wire_instruction", "amount", "Amount", entries=(entry,), cp="WIRE-1", value=amount),
        F("d-wi", "wire_instruction", "field", "Journal entry", entries=(entry,), cp="WIRE-1", value=entry),
        F("d-wi", "wire_instruction", "beneficiary", "Beneficiary name", entries=(entry,), name="Holm Estates LLC",
          cp="WIRE-1"),
        F("d-wi", "wire_instruction", "payee_account", "Beneficiary account", entries=(entry,), cp="WIRE-1",
          value=account),
        F("d-wi", "wire_instruction", "prepared_by", "Prepared by", entries=(entry,), name="Gus V. Clerk",
          pid="p-7", cp="WIRE-1"),
        F("d-wi", "wire_instruction", "approved_by", "Approved by", entries=(entry,), name="Hal W. Approver",
          pid="p-8", cp="WIRE-1"),
    ]


def bank_change(*, by_name, by_pid, record, at, new, old="ACCT-OLD", doc="d-ch", entry="E5",
                field="expense_bank_ref"):
    return F(doc, "entry_change_history", "changed_by", "Changed by", entries=(entry,), name=by_name, pid=by_pid,
             cp=record, value=field, date=at[:10],
             details={"Changed at": at, "Changed by": f"{by_name} ({by_pid})", "Record": record,
                      "Record type": "people", "Field": field, "Old value": old, "New value": new})


def status_change(*, by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-03-31T16:32", old="leaver",
                  new="active", doc="d-ch2", entry="E5"):
    return F(doc, "entry_change_history", "changed_by", "Changed by", entries=(entry,), name=by_name, pid=by_pid,
             cp=record, value="payroll_status", date=at[:10],
             details={"Changed at": at, "Changed by": f"{by_name} ({by_pid})", "Record": record,
                      "Record type": "people", "Field": "payroll_status", "Old value": old, "New value": new})


def hr_action(action: str, amount: str, *, approver=("Hal W. Approver", "p-8"), effective="2025-03-30",
              record="p-1", doc="d-ch2", entry="E5", ref="HR-1"):
    """An HR action row in a change history about `record` (the change log names the record)."""
    row = {"HR action": action, "Effective on": effective, "Amount": amount,
           "Approved by": f"{approver[0]} ({approver[1]})", "Reference": ref}
    return [
        F(doc, "entry_change_history", "field", "Records", entries=(entry,), cp=entry, value=f"{entry}, {record}"),
        F(doc, "entry_change_history", "approved_by", "Approved by", entries=(entry,), name=approver[0],
          pid=approver[1], cp=entry, date=effective, details=row, locator=f"hr row {ref}"),
    ]


def monthly_payments(account: str, days: list[str], pid="p-1", name="Ann Q. Payee"):
    facts = []
    for i, day in enumerate(days):
        facts += bank_row(f"EP{i}", account, "100.00", counterparty=name, cp_pid=pid, date=day, doc=f"d-bs{i}")
    return facts


@pytest.fixture
def ledger():
    """A tiny in-memory ledger (E7 303,750 over three lines; E8 400.00, reversed by E9) and access rights."""
    db = chs.Session()
    db.query("CREATE TABLE entries (entry_number String, posting_date Date, source String, document_number String, "
             "memo String, amount Decimal(18, 2), preparer_id String, approver_id String, accounts Array(String)) "
             "ENGINE = Memory")
    db.query("CREATE TABLE ledger_lines (entry_number String, line UInt32, posting_date Date, account String, "
             "debit Decimal(18, 2), credit Decimal(18, 2), memo String, document_number String) ENGINE = Memory")
    db.query("CREATE TABLE access_rights (role String, title String, right String) ENGINE = Memory")
    db.query("INSERT INTO entries VALUES "
             "('E7', '2025-03-19', 'Property', 'WIRE-1', 'Wire payment', 231250, 'p-7', 'p-8', []), "
             "('E8', '2025-05-02', 'General', 'WIRE-2', 'Wire payment', 400, 'p-7', 'p-8', []), "
             "('E9', '2025-05-20', 'General', 'n/a', 'Reversal of E8 wire', 400, 'p-7', 'p-8', []), "
             "('E4', '2025-01-14', 'Expense Claims', 'EC-1', 'Expense claim EC-1 employee 2002', 50, '', '', [])")
    db.query("INSERT INTO ledger_lines VALUES "
             "('E7', 1, '2025-03-19', 'LAND', 80000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 2, '2025-03-19', 'BUILDINGS', 150000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 3, '2025-03-19', 'FEES', 1250, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 4, '2025-03-19', 'CASH', 0, 231250, 'Wire payment', 'WIRE-1'), "
             "('E8', 1, '2025-05-02', 'RENT', 400, 0, 'Wire payment', 'WIRE-2'), "
             "('E8', 2, '2025-05-02', 'CASH', 0, 400, 'Wire payment', 'WIRE-2')")
    db.query("INSERT INTO access_rights VALUES "
             "('payroll', 'Payroll administrator', 'edit payroll bank details'), "
             "('payroll', 'Payroll administrator', 'change payroll status'), "
             "('mgr', 'Department manager', 'register own expense account'), "
             "('buyer', 'Buyer', 'accept goods and services')")
    yield db
    db.close()


# --- small helpers ----------------------------------------------------------------------------


def test_to_amount_accepts_only_plain_decimals():
    assert to_amount("2875.40") == to_amount("2875.400")
    assert to_amount("-5") is not None
    assert to_amount("1,234.56") is None
    assert to_amount("USD 12.00") is None
    assert to_amount("12.3x") is None


def test_payment_date_is_the_labelled_payment_date():
    facts = supplier_payment("ACCT-2", date="2025-02-04") + [
        F("d-pi", "payment_instruction", "date", "Printed on", entries=("E1", "E2"), cp="PAY-1",
          value="2025-02-10", date="2025-02-10")]
    ctx = Context(facts, None, people())
    [payment] = [p for p in ctx.payments() if p.source == "document"]
    assert payment.day.isoformat() == "2025-02-04"


# --- check: payee account vs master record ------------------------------------------------------


def test_payee_account_differs_from_master_record():
    facts = supplier_payment("ACCT-2") + vendor_master("ACCT-1")
    m = one(facts, "payee_account_vs_master")

    assert "ACCT-2" in m.description and "ACCT-1" in m.description
    assert set(m.document_ids) == {"d-pi", "d-vm"}
    assert set(m.entry_ids) == {"E1", "E2"}
    assert {f.fact_id for f in facts if f.kind in ("payee_account", "bank_account")} <= set(m.fact_ids)
    assert m.innocent_checks


def test_payee_account_equal_to_master_is_not_a_mismatch():
    none_of(supplier_payment("ACCT-1") + vendor_master("ACCT-1"), "payee_account_vs_master")


def test_payment_to_the_old_account_before_a_recorded_change_is_not_a_mismatch():
    change = bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-06-01T10:00",
                         old="ACCT-OLD", new="ACCT-NEW", field="payroll_bank_ref")
    none_of(payslip("ACCT-OLD", date="2025-04-25") + personnel_file("ACCT-NEW") + [change],
            "payee_account_vs_master")


def test_payment_into_an_account_before_the_change_that_put_it_on_record():
    # Important 11: paid into X on 04-25, the record was changed to X only on 06-01
    change = bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-06-01T10:00",
                         old="ACCT-OLD", new="ACCT-X", field="payroll_bank_ref")
    m = one(payslip("ACCT-X", date="2025-04-25") + personnel_file("ACCT-X") + [change], "payee_account_vs_master")

    assert "2025-04-25" in m.description and "2025-06-01" in m.description
    assert m.persons == ["p-3"]
    assert "changed_by" in m.person_roles["p-3"]


# --- check: payee account held by someone else -----------------------------------------------


def test_employee_paid_into_account_held_by_another_employee_names_no_holder_as_candidate():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5", home="1 Other Street; Town") + account_holder(
        "ACCT-5", "Bea R. Holder", "p-2", address="5 Holder Lane; Town")
    m = one(facts, "payee_account_held_by_other")

    assert "p-2" not in m.persons
    assert "account_holder" in m.context_roles["p-2"]
    assert "p-8" not in m.persons  # the payee's manager merely appears in the personnel file
    assert "Bea R. Holder" in m.description and "Ann Q. Payee" in m.description
    assert "not shown by the documents held" in m.description
    assert any("arranged" in c for c in m.innocent_checks)
    assert "by name only" in m.description  # the holder is linked to the staff list by exact name only


def test_holder_mismatch_names_who_changed_the_payees_bank_details():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Bea R. Holder", "p-2") + [
        bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-02-01T10:00", old="ACCT-1",
                    new="ACCT-5", field="payroll_bank_ref")]
    m = one(facts, "payee_account_held_by_other")

    assert m.persons == ["p-3"]
    assert m.person_roles["p-3"] == ["changed_by"]
    assert "Cal S. Payroll" in m.description and "2025-02-01" in m.description


def test_shared_household_account_lowers_severity_and_is_not_reported_for_the_holder():
    # probe: two employees at one address, both paid into the account one of them holds
    home = "9 Weaver Road; Town"
    facts = (payslip("ACCT-5", doc="d-ps1") + payslip("ACCT-5", pid="p-2", name="Bea R. Holder", doc="d-ps2")
             + personnel_file("ACCT-5", home=home)
             + personnel_file("ACCT-5", pid="p-2", name="Bea R. Holder", home=home, doc="d-pf2")
             + account_holder("ACCT-5", "Bea R. Holder", "p-2", address=home))
    found = checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")

    assert len(found) == 1  # never "paid into own account" for the holder, and no second "shared" mismatch
    m = found[0]
    assert "p-2" not in m.persons
    assert any("household or joint account" in c for c in m.innocent_checks)
    separate = one(payslip("ACCT-5") + personnel_file("ACCT-5", home="1 Other Street; Town")
                   + account_holder("ACCT-5", "Bea R. Holder", "p-2", address="5 Holder Lane; Town"),
                   "payee_account_held_by_other")
    assert m.severity_hint < separate.severity_hint


def test_account_held_by_the_payee_is_not_a_mismatch():
    none_of(payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Ann Q. Payee", "p-1"),
            "payee_account_held_by_other")


def test_supplier_account_held_by_an_outsider_reports_the_unresolved_name():
    m = one(supplier_payment("ACCT-2") + account_holder("ACCT-2", "Quentin Z. Outsider", None, entry="E1"),
            "payee_account_held_by_other")
    assert m.names == ["Quentin Z. Outsider"]
    assert m.severity_hint < 0.6


def test_supplier_account_held_by_the_supplier_is_not_a_mismatch():
    none_of(supplier_payment("ACCT-2") + account_holder("ACCT-2", "ACME TOOLS  CO", None, entry="E1"),
            "payee_account_held_by_other")


def test_holder_mismatch_cites_only_the_disagreeing_facts():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Bea R. Holder", "p-2") + \
        bank_row("E5", "ACCT-5", "2875.40", counterparty="Ann Q. Payee", cp_pid="p-1", date="2025-04-25")
    m = one(facts, "payee_account_held_by_other")
    row_extras = {f.fact_id for f in facts if f.doc_kind == "bank_statement" and f.label in ("Journal entry",
                                                                                            "Description")}
    assert not row_extras & set(m.fact_ids)


def test_holder_whose_written_id_does_not_match_the_staff_list_is_not_identified():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder(
        "ACCT-5", "Somebody Else", "p-2", resolution="id_name_mismatch")
    m = one(facts, "payee_account_held_by_other")
    assert "p-2" not in m.persons and "p-2" not in m.context_persons
    assert m.names == ["Somebody Else"]


def test_holder_name_matching_two_employees_is_reported_as_ambiguous():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Omar J. Twin", None)
    m = one(facts, "payee_account_held_by_other", graph=people(extra=TWINS))
    assert "several employees" in m.description and "p-10" in m.description and "p-11" in m.description
    assert "not on the staff list" not in m.description


def test_holder_own_long_standing_account_is_noted_from_the_ledger(ledger):
    # the account's first payment (ledger entry E4) was the holder's own expense claim (employee no 2002)
    graph = PeopleGraph([p if p.person_id != "p-2" else p.model_copy(update={"employee_no": "2002"})
                         for p in STAFF], [], [], [])
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder(
        "ACCT-5", "Bea R. Holder", "p-2", first_paid="2025-01-14", first_entry="E4")
    m = one(facts, "payee_account_held_by_other", db=ledger, graph=graph)
    plain = one(facts, "payee_account_held_by_other", graph=graph)
    assert "E4" in m.description and "2002" in m.description
    assert m.severity_hint < plain.severity_hint


# --- check: amounts on instruction vs bank statement / ledger ---------------------------------


def test_wire_amount_differs_from_bank_statement():
    facts = wire("150000.00") + bank_row("E7", "ACCT-W", "231250.00", counterparty="Holm Estates LLC",
                                         date="2025-03-19")
    m = one(facts, "amount_vs_bank_or_ledger")
    assert "150,000.00" in m.description and "231,250.00" in m.description
    assert set(m.document_ids) == {"d-wi", "d-bs"}
    assert m.persons == ["p-7", "p-8"]
    assert m.person_roles["p-7"] == ["prepared_by"]


def test_wire_amount_equal_to_bank_statement_is_not_a_mismatch():
    none_of(wire("231250.00") + bank_row("E7", "ACCT-W", "231250.00", date="2025-03-19"), "amount_vs_bank_or_ledger")


def test_payslip_net_pay_equal_to_bank_is_not_a_mismatch():
    none_of(payslip("ACCT-5") + bank_row("E5", "ACCT-5", "2875.40", counterparty="Ann Q. Payee", cp_pid="p-1",
                                         date="2025-04-25"), "amount_vs_bank_or_ledger")


def test_bank_paying_gross_instead_of_net_is_a_mismatch():
    # Important 9 probe: any document amount equal to the bank amount used to clear it
    m = one(payslip("ACCT-5") + bank_row("E5", "ACCT-5", "3690.15", counterparty="Ann Q. Payee", cp_pid="p-1",
                                         date="2025-04-25"), "amount_vs_bank_or_ledger")
    assert "2,875.40" in m.description and "3,690.15" in m.description


def test_two_bank_rows_summing_to_the_instruction_are_not_a_mismatch():
    facts = supplier_payment("ACCT-2", amount="1000.00") + bank_row("E2", "ACCT-2", "600.00") + bank_row(
        "E2", "ACCT-2", "400.00", row=2)
    none_of(facts, "amount_vs_bank_or_ledger")


def test_wire_amount_differs_from_ledger_total(ledger):
    m = one(wire("150000.00"), "amount_vs_bank_or_ledger", db=ledger)
    assert "ledger" in m.description and "231,250.00" in m.description
    assert "BUILDINGS" in m.description


def test_amount_equal_to_one_ledger_line_of_a_larger_entry_is_weaker(ledger):
    bank = bank_row("E7", "ACCT-W", "231250.00", counterparty="Holm Estates LLC", date="2025-03-19")
    with_line = one(wire("150000.00") + bank, "amount_vs_bank_or_ledger", db=ledger)
    other = one(wire("170000.00") + bank, "amount_vs_bank_or_ledger", db=ledger)
    assert "BUILDINGS" in with_line.description
    assert with_line.severity_hint < other.severity_hint


def test_wire_amount_equal_to_ledger_total_is_not_a_mismatch(ledger):
    none_of(wire("231250.00"), "amount_vs_bank_or_ledger", db=ledger)


def test_a_later_reversal_is_noted_and_lowers_severity(ledger):
    plain = one(wire("150000.00"), "amount_vs_bank_or_ledger", db=ledger)
    reversed_ = one(wire("350.00", entry="E8"), "amount_vs_bank_or_ledger", db=ledger)
    assert "E9" in reversed_.description
    assert reversed_.severity_hint < plain.severity_hint


def test_instruction_account_differs_from_bank_row_account():
    m = one(supplier_payment("ACCT-2") + bank_row("E2", "ACCT-3", "1000.00"), "payment_account_vs_bank")
    assert "ACCT-2" in m.description and "ACCT-3" in m.description


def test_instruction_account_equal_to_bank_row_account_is_not_a_mismatch():
    none_of(supplier_payment("ACCT-2") + bank_row("E2", "ACCT-2", "1000.00"), "payment_account_vs_bank")


def test_ledger_preparer_is_never_added_as_a_person(ledger):
    facts = [f for f in wire("150000.00") if f.kind not in ("prepared_by", "approved_by")]
    m = one(facts, "amount_vs_bank_or_ledger", db=ledger)
    assert m.persons == []  # the ledger names p-7/p-8 as preparer/approver; the documents name no one


# --- check: claim line above its receipt -----------------------------------------------------


def claim(claimed_line2: str, *, extra_column=None, receipt_extra=None):
    lines = [("1", "Inkwell Paper", "2025-04-14", "41.10"), ("2", "Roadmile Rentals", "2025-04-05", claimed_line2)]
    facts = [
        F("d-cf", "claim_form", "claimed_by", "Claimant", entries=("E3",), name="Ann Q. Payee", pid="p-1",
          cp="EC-1"),
        F("d-cf", "claim_form", "approved_by", "Approved by", entries=("E3",), name="Hal W. Approver", pid="p-8",
          cp="EC-1"),
    ]
    for number, merchant, day, amount in lines:
        row = {"Line": number, "Category": "Travel", "Merchant": merchant, "Expense date": day, "Claimed": amount,
               "Note": ""}
        if extra_column:
            row[extra_column[0]] = extra_column[1]
        facts += [
            F("d-cf", "claim_form", "line", "Line", entries=("E3",), name="Ann Q. Payee", pid="p-1", cp="EC-1",
              value=number, date=day, details=row, locator=f"lines 1 row {number}"),
            F("d-cf", "claim_form", "amount", "Claimed", entries=("E3",), name="Ann Q. Payee", pid="p-1",
              cp=merchant, value=amount, date=day, details=row, locator=f'lines 1 row {number} col "Claimed"'),
        ]
        if extra_column:
            facts.append(F("d-cf", "claim_form", "amount", extra_column[0], entries=("E3",), name="Ann Q. Payee",
                           pid="p-1", cp=merchant, value=extra_column[1], details=row,
                           locator=f'lines 1 row {number} col "{extra_column[0]}"'))
    receipts = [("d-r1", "R1", "Inkwell Paper", "2025-04-14", "38.80", "2.30", "41.10"),
                ("d-r2", "R2", "Roadmile Rentals", "2025-04-05", "59.60", "3.65", "63.25")]
    for doc, number, merchant, day, net, tax, total in receipts:
        facts += [
            F(doc, "expense_receipt", "issuer", "Issuer", entries=("E3",), name=merchant, cp=number),
            F(doc, "expense_receipt", "date", "Date", entries=("E3",), cp=number, value=day, date=day),
            F(doc, "expense_receipt", "amount", "Travel", entries=("E3",), cp=number, value=net),
            F(doc, "expense_receipt", "amount", "Tax", entries=("E3",), cp=number, value=tax),
            F(doc, "expense_receipt", "amount", "Total", entries=("E3",), cp=number, value=total),
        ]
        if receipt_extra:
            facts.append(F(doc, "expense_receipt", "amount", receipt_extra[0], entries=("E3",), cp=number,
                           value=receipt_extra[1]))
    return facts


def test_claim_line_above_its_receipt():
    m = one(claim("88.40"), "claim_above_receipt")
    assert "88.40" in m.description and "63.25" in m.description and "Roadmile Rentals" in m.description
    assert "more than this receipt shows" in m.description
    assert set(m.document_ids) == {"d-cf", "d-r2"}
    assert m.person_roles["p-1"] == ["claimed_by"]
    assert m.person_roles["p-8"] == ["approved_by"]


def test_claim_equal_to_receipt_is_not_a_mismatch():
    none_of(claim("63.25"), "claim_above_receipt")


def test_extra_decimal_column_is_not_taken_as_the_claimed_amount():
    # Important 10 probe: a claim equal to its receipt with an extra decimal column (larger than the claim)
    none_of(claim("63.25", extra_column=("Mileage allowance", "120.00")), "claim_above_receipt")


def test_larger_non_total_receipt_amount_does_not_hide_an_overclaim():
    m = one(claim("88.40", receipt_extra=("Deposit held", "200.00")), "claim_above_receipt")
    assert "63.25" in m.description


def test_receipt_without_a_labelled_total_is_skipped_and_reported():
    facts = [f for f in claim("88.40") if not (f.doc_kind == "expense_receipt" and f.label == "Total")]
    run = run_crosschecks_report(facts, None, people())
    assert not checks_of(run.mismatches, "claim_above_receipt")
    assert any("total" in note for note in run.notes.get("claim_above_receipt", []))


def test_claim_repaid_later_is_noted_and_weaker():
    repaid = claim("88.40") + [
        F("d-adj", "claim_adjustment_note", "field", "Expense claim", entries=("E4",), cp="EC-1", value="EC-1"),
        F("d-adj", "claim_adjustment_note", "amount", "Amount", entries=("E4",), cp="EC-1", value="25.15"),
    ]
    plain = one(claim("88.40"), "claim_above_receipt")
    found = one(repaid, "claim_above_receipt")
    assert "d-adj" in found.document_ids
    assert found.severity_hint < plain.severity_hint


# --- check: bank details changed before a payment ---------------------------------------------


def test_self_made_bank_change_before_payment():
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14", "2025-03-14"])
    m = one(facts, "bank_change_before_payment")
    assert m.person_roles["p-1"] == ["changed_by"]
    assert "own record" in m.description
    assert "2025-01-14" in m.description
    assert "d-ch" in m.document_ids and "d-bs0" in m.document_ids
    assert "EP0" in m.entry_ids  # the entry of the payment the description refers to


def test_self_change_to_an_account_held_by_that_person_is_weaker():
    base = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9")]
    base += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14", "2025-03-14"])
    plain = one(base, "bank_change_before_payment")
    own = one(base + account_holder("ACCT-9", "Ann Q. Payee", "p-1"), "bank_change_before_payment")
    assert own.severity_hint < plain.severity_hint
    assert "held by" in own.description


def test_self_change_allowed_by_access_rights_into_own_account_is_not_a_mismatch(ledger):
    graph = PeopleGraph([p if p.person_id != "p-1" else p.model_copy(update={"title": "Department manager"})
                         for p in STAFF], [], [], [])
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14", "2025-03-14"])
    facts += account_holder("ACCT-9", "Ann Q. Payee", "p-1")
    none_of(facts, "bank_change_before_payment", db=ledger, graph=graph)


def test_monthly_pay_after_a_payroll_change_is_not_short(ledger):
    # Important 2 probe: payroll administrator changes the account on 01-05; monthly pay on the 25th
    facts = [bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-01-05T09:00",
                         new="ACCT-9", field="payroll_bank_ref")]
    facts += monthly_payments("ACCT-9", ["2025-01-25", "2025-02-25", "2025-03-25", "2025-04-25"])
    none_of(facts, "bank_change_before_payment", db=ledger)


def test_bank_change_by_payroll_months_earlier_is_not_a_mismatch():
    baseline = bank_change(by_name="Ivy X. Payroll", by_pid="p-9", record="p-2", at="2024-11-05T09:00",
                           new="ACCT-7", field="payroll_bank_ref", doc="d-chb")
    facts = [bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-01-05T09:00",
                         new="ACCT-9", field="payroll_bank_ref"), baseline]
    facts += monthly_payments("ACCT-9", ["2025-05-14", "2025-06-14", "2025-07-14"])
    none_of(facts, "bank_change_before_payment")


def test_usual_department_is_never_defined_by_the_change_itself():
    # Important 3 probe: the only change in the facts is a buyer's, on another employee's record
    facts = [bank_change(by_name="Dan T. Buyer", by_pid="p-4", record="p-1", at="2025-01-05T09:00", new="ACCT-9",
                         field="payroll_bank_ref")]
    facts += monthly_payments("ACCT-9", ["2025-01-25", "2025-02-25"])
    m = one(facts, "bank_change_before_payment")
    assert "usually" not in m.description
    assert "no other" in m.description
    assert "typically" not in m.description  # fewer than three payment dates: no typical gap claimed
    assert m.persons == ["p-4"]


def test_change_by_a_title_without_the_access_right_is_a_mismatch(ledger):
    facts = [bank_change(by_name="Dan T. Buyer", by_pid="p-4", record="p-1", at="2025-01-05T09:00", new="ACCT-9",
                         field="payroll_bank_ref")]
    facts += monthly_payments("ACCT-9", ["2025-05-25", "2025-06-25", "2025-07-25"])
    m = one(facts, "bank_change_before_payment", db=ledger)
    assert "access rights" in m.description


def test_first_set_up_is_described_as_a_set_up():
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9",
                         old="")]
    facts += monthly_payments("ACCT-9", ["2025-01-14"])
    m = one(facts, "bank_change_before_payment")
    assert "set up" in m.description and "changed to" not in m.description


def test_change_with_no_later_payment_is_not_a_mismatch():
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-09-05T14:10", new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14"])
    none_of(facts, "bank_change_before_payment")


# --- check: requester accepted the goods, no stores entry -------------------------------------


def order_chain(*, acceptor=("Dan T. Buyer", "p-4"), stores=None, onboarded=None):
    facts = [
        F("d-po", "purchase_order", "requested_by", "Requested by", entries=("E6",), name="Dan T. Buyer", pid="p-4",
          cp="PO-1"),
        F("d-gr", "goods_receipt", "field", "Purchase order", entries=("E6",), cp="PO-1", value="PO-1"),
        F("d-gr", "goods_receipt", "field", "Category", entries=("E6",), cp="PO-1", value="goods"),
        F("d-gr", "goods_receipt", "received_by", "Accepted by", entries=("E6",), name=acceptor[0], pid=acceptor[1],
          cp="PO-1"),
    ]
    if stores:
        facts.append(F("d-gr", "goods_receipt", "logged_by", "Logged by", entries=("E6",), name=stores[0],
                       pid=stores[1], cp="BAY-1"))
    if onboarded:
        facts.append(F("d-eh", "entry_change_history", "onboarded_by", "Supplier onboarded by", entries=("E6",),
                       name=onboarded[0], pid=onboarded[1], cp="E6"))
    return facts


def test_requester_accepted_goods_with_no_stores_entry():
    m = one(order_chain(), "requester_accepted_no_stores")
    assert m.persons == ["p-4"]
    assert set(m.person_roles["p-4"]) == {"requested_by", "received_by"}
    assert set(m.document_ids) == {"d-po", "d-gr"}


def test_onboarding_by_the_same_person_raises_severity():
    plain = one(order_chain(), "requester_accepted_no_stores")
    more = one(order_chain(onboarded=("Dan T. Buyer", "p-4")), "requester_accepted_no_stores")
    assert more.severity_hint > plain.severity_hint
    assert "onboarded_by" in more.person_roles["p-4"]


def test_requester_accepted_but_stores_logged_it_is_not_a_mismatch():
    none_of(order_chain(stores=("Eli U. Stores", "p-5")), "requester_accepted_no_stores")


def test_different_acceptor_is_not_a_mismatch():
    none_of(order_chain(acceptor=("Eli U. Stores", "p-5")), "requester_accepted_no_stores")


# --- check: registry owner or director is an employee -----------------------------------------


def registry(owner: str, *, role_kind="owner_of", pid=None, resolution=None, extra=()):
    return [
        F("d-re", "registry_extract", "party", "Entity", entries=("E6",), name="Dorway Bearings LLC", cp="REG-1"),
        F("d-re", "registry_extract", "field", "Registration number", entries=("E6",), cp="REG-1", value="REG-1"),
        F("d-re", "registry_extract", "field", "Status", entries=("E6",), cp="REG-1", value="active"),
        F("d-re", "registry_extract", role_kind, "Name", entries=("E6",), name=owner, pid=pid, resolution=resolution,
          cp="Dorway Bearings LLC", value="100 percent", details={"Name": owner, "Holding": "100 percent"}),
        *extra,
    ]


def dorway_master_and_payment(day="2025-02-04"):
    return [
        F("d-dm", "vendor_master", "field", "Supplier ID", entries=("E6",), cp="supplier-30", value="supplier-30"),
        F("d-dm", "vendor_master", "field", "Registry no", entries=("E6",), cp="supplier-30", value="REG-1"),
        F("d-dm", "vendor_master", "bank_account", "Remittance account", entries=("E6",), cp="supplier-30",
          value="ACCT-D"),
        F("d-dp", "payment_instruction", "party", "Supplier", entries=("E6",), name="Dorway Bearings LLC",
          cp="PAY-D", value="supplier-30"),
        F("d-dp", "payment_instruction", "date", "Payment date", entries=("E6",), cp="PAY-D", value=day, date=day),
        F("d-dp", "payment_instruction", "payee_account", "Beneficiary account", entries=("E6",), cp="PAY-D",
          value="ACCT-D"),
        F("d-dp", "payment_instruction", "amount", "Amount", entries=("E6",), cp="PAY-D", value="500.00"),
    ]


def test_registry_owner_matching_an_employee_without_disclosure():
    m = one(registry("zara k.  PEMWOOD"), "registry_owner_is_employee")
    assert m.persons == ["p-6"]
    assert m.person_roles["p-6"] == ["owner_of"]
    assert "Dorway Bearings LLC" in m.description
    assert m.severity_hint > 0.45  # an undisclosed interest is more than conduct
    assert m.severity_components["benefit"] is True


def test_declared_interest_in_the_register_is_not_a_mismatch():
    disclosure = {"filed_on": "2023-01-04", "employee": "Zara K. Pemwood (p-6)", "supplier": "Dorway Bearings LLC",
                  "supplier_id": "-", "nature": "ownership"}
    none_of(registry("Zara K. Pemwood") + dorway_master_and_payment(), "registry_owner_is_employee",
            graph=people(disclosures=[disclosure]))


def test_disclosure_filed_after_the_first_payment_does_not_excuse():
    # Important 4: a late disclosure produces the mismatch with the filing date and "declared late"
    disclosure = {"filed_on": "2025-06-01", "employee": "Zara K. Pemwood (p-6)", "supplier": "Dorway Bearings LLC",
                  "supplier_id": "supplier-30", "nature": "ownership"}
    m = one(registry("Zara K. Pemwood") + dorway_master_and_payment("2025-02-04"), "registry_owner_is_employee",
            graph=people(disclosures=[disclosure]))
    assert "2025-06-01" in m.description and "2025-02-04" in m.description
    assert any("declared late" in c for c in m.innocent_checks)


def test_declared_interest_fact_is_a_counter_fact():
    declared = F("d-dc", "disclosure", "declared_interest", "Employee", entries=("E6",), name="Zara K. Pemwood",
                 pid="p-6", cp="Dorway Bearings LLC")
    none_of(registry("Zara K. Pemwood") + [declared], "registry_owner_is_employee")


def test_disclosure_about_another_supplier_does_not_excuse():
    disclosure = {"filed_on": "2023-01-04", "employee": "Zara K. Pemwood (p-6)", "supplier": "Other Co",
                  "supplier_id": "supplier-77", "nature": "ownership"}
    one(registry("Zara K. Pemwood"), "registry_owner_is_employee", graph=people(disclosures=[disclosure]))


def test_disclosure_of_a_supplier_sharing_only_a_status_value_does_not_excuse():
    # Important 5 probe: another supplier's master shares "active" with the registry extract
    other = [F("d-om", "vendor_master", "field", "Supplier ID", entries=("E8",), cp="supplier-77", value="supplier-77"),
             F("d-om", "vendor_master", "field", "Status", entries=("E8",), cp="supplier-77", value="active")]
    disclosure = {"filed_on": "2023-01-04", "employee": "Zara K. Pemwood (p-6)", "supplier": "Other Co",
                  "supplier_id": "supplier-77", "nature": "ownership"}
    one(registry("Zara K. Pemwood") + other, "registry_owner_is_employee", graph=people(disclosures=[disclosure]))


def test_owner_with_a_written_id_that_mismatches_the_staff_list_is_not_identified():
    # Important 7 probe: "Somebody Else" with p-6 written next to it and resolution id_name_mismatch
    found = run_crosschecks(registry("Somebody Else", pid="p-6", resolution="id_name_mismatch"), None, people())
    assert not checks_of(found, "registry_owner_is_employee")


@pytest.mark.skipif("needs_review" not in Fact.model_fields, reason="reader without needs_review")
def test_fact_needing_review_does_not_identify_anyone():
    facts = registry("Zara K. Pemwood")
    facts[-1] = facts[-1].model_copy(update={"needs_review": True})
    none_of(facts, "registry_owner_is_employee")


def test_owner_name_matching_several_employees_is_ambiguous_not_a_near_match():
    # Important 6: an exact name shared by two employees
    found = run_crosschecks(registry("Omar J. Twin"), None, people(extra=TWINS))
    m = one(registry("Omar J. Twin"), "registry_owner_is_employee", graph=people(extra=TWINS))
    assert "several employees" in m.description
    assert set(m.persons) == {"p-10", "p-11"}
    assert set(m.person_roles["p-10"]) == {"same_name_unconfirmed"}
    assert not checks_of(found, "possible_relative_or_alias")


def test_near_name_match_is_only_a_weak_possible_relative():
    found = run_crosschecks(registry("Zara Pemwood"), None, people())
    assert not checks_of(found, "registry_owner_is_employee")
    weak = checks_of(found, "possible_relative_or_alias")
    assert len(weak) == 1
    assert weak[0].names == ["Zara Pemwood"]
    assert weak[0].persons == ["p-6"]
    assert weak[0].severity_hint <= 0.3


def test_same_surname_other_given_name_is_weaker_still():
    found = one(registry("Omar J. Pemwood"), "possible_relative_or_alias")
    near = one(registry("Zara Pemwood"), "possible_relative_or_alias")
    assert found.severity_hint < near.severity_hint


def household(contact: str, *, pid="p-2", name="Bea R. Holder", home="12 Mill Lane; Town"):
    return [
        F("d-hh", "personnel_file", "employee", "Employee", entries=("E9",), name=name, pid=pid, cp=pid),
        F("d-hh", "personnel_file", "manager", "Manager", entries=("E9",), name="Hal W. Approver", pid="p-8", cp=pid),
        F("d-hh", "personnel_file", "address", "Home address", entries=("E9",), name=name, pid=pid, cp=pid,
          value=home),
        F("d-hh", "personnel_file", "household_contact", "Contact", entries=("E9",), name=contact, cp=pid,
          value="spouse", details={"Contact": contact, "Relationship": "spouse"}),
    ]


def test_registry_owner_listed_in_an_employees_household():
    m = one(registry("Oren V. Stallwood") + household("Oren V. Stallwood"), "registry_owner_household_or_address")
    assert m.persons == ["p-2"]
    assert m.names == ["Oren V. Stallwood"]
    assert "spouse" in m.description


def test_entity_registered_at_an_employees_home_address():
    facts = registry("Oren V. Stallwood") + [
        F("d-re", "registry_extract", "address", "Registered address", entries=("E6",), cp="REG-1",
          value="12  Mill Lane; town")] + household("Leslie G. Other")
    m = one(facts, "registry_owner_household_or_address")
    assert m.persons == ["p-2"]


def test_household_link_with_a_declared_interest_is_not_a_mismatch():
    disclosure = {"employee": "Bea R. Holder (p-2)", "supplier": "Dorway Bearings LLC", "supplier_id": "-"}
    none_of(registry("Oren V. Stallwood") + household("Oren V. Stallwood"), "registry_owner_household_or_address",
            graph=people(disclosures=[disclosure]))


def test_unrelated_owner_is_not_a_mismatch():
    found = run_crosschecks(registry("Oren V. Stallwood"), None, people())
    assert not checks_of(found, "registry_owner_is_employee")
    assert not checks_of(found, "possible_relative_or_alias")


# --- check: leaver paid or reactivated --------------------------------------------------------


def test_leaver_reactivated_and_paid_names_who_changed_the_status():
    facts = (personnel_file("ACCT-5", leave="2025-03-30") + [status_change()]
             + payslip("ACCT-5", date="2025-04-25", net="900.00"))
    m = one(facts, "leaver_paid_or_reactivated")
    assert m.persons == ["p-3"]
    assert m.person_roles["p-3"] == ["changed_by"]
    assert "2025-03-30" in m.description and "2025-03-31" in m.description and "Cal S. Payroll" in m.description
    assert "p-1" not in m.persons


def test_single_severance_matching_an_approved_hr_action_is_not_a_mismatch():
    facts = (personnel_file("ACCT-5", leave="2025-03-30") + hr_action("severance_agreement", "2875.40")
             + payslip("ACCT-5", date="2025-04-25", net="2875.40"))
    none_of(facts, "leaver_paid_or_reactivated")


def test_documented_rehire_is_not_a_mismatch():
    facts = (personnel_file("ACCT-5", leave="2025-03-30") + [status_change(at="2025-05-02T09:00")]
             + hr_action("rehire", "0.00", effective="2025-05-01", ref="HR-2")
             + payslip("ACCT-5", date="2025-05-25", net="900.00"))
    none_of(facts, "leaver_paid_or_reactivated")


def test_activity_after_leaving_is_reported():
    timesheet = F("d-ts", "timesheet", "line", None, entries=("E5",), name="Ann Q. Payee", pid="p-1", cp="p-1",
                  value="2025-04", details={"Period": "2025-04", "Regular hours": "160", "Overtime hours": "0"})
    m = one(personnel_file("ACCT-5", leave="2025-03-30") + [timesheet], "leaver_paid_or_reactivated")
    assert "2025-04" in m.description
    assert "not shown by the documents held" in m.description  # nobody is shown entering the hours


# --- the practice severance pattern, with invented names ----------------------------------------


def test_severance_replica_holder_is_not_the_primary_candidate():
    home = "9 Weaver Road; Town"
    facts = (payslip("ACCT-5", date="2025-04-25", net="2875.40")
             + personnel_file("ACCT-5", home=home, leave="2025-03-30")
             + account_holder("ACCT-5", "Bea R. Holder", "p-2", address=home, first_paid="2025-01-27",
                              first_entry="E4")
             + [status_change()] + hr_action("severance_agreement", "2875.40")
             + bank_row("E5", "ACCT-5", "2875.40", counterparty="Ann Q. Payee", cp_pid="p-1", date="2025-04-25"))
    found = run_crosschecks(facts + order_chain(onboarded=("Dan T. Buyer", "p-4")), None, people())
    holder = one(facts, "payee_account_held_by_other")
    requester = checks_of(found, "requester_accepted_no_stores")[0]

    assert "p-2" not in holder.persons
    assert holder.persons == []  # round 2: status changers are context, not candidates, in the holder mismatch
    assert "p-3" in holder.context_persons
    assert any("household or joint account" in c for c in holder.innocent_checks)
    assert holder.severity_hint < requester.severity_hint
    leaver = checks_of(found, "leaver_paid_or_reactivated")[0]
    assert "p-3" in leaver.persons and "p-2" not in leaver.persons


# --- plumbing ---------------------------------------------------------------------------------


def test_checks_without_their_fact_kinds_are_skipped_and_reported():
    run = run_crosschecks_report(registry("Oren V. Stallwood"), None, people())
    assert "registry_owner_is_employee" in run.ran
    assert "claim_above_receipt" in run.skipped
    assert "claimed_by" in run.skipped["claim_above_receipt"]
    assert set(run.ran) | set(run.skipped) == set(REGISTRY)


def test_mismatches_to_leads():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Bea R. Holder", "p-2") + [
        bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-02-01T10:00", old="ACCT-1",
                    new="ACCT-5", field="payroll_bank_ref")]
    mismatches = checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")
    leads = mismatches_to_leads(mismatches)

    assert len(leads) == 1
    lead, m = leads[0], mismatches[0]
    assert lead.pattern == "crosscheck:payee_account_held_by_other"
    assert lead.candidate_person_ids == m.persons == ["p-3"]
    assert lead.strength == m.severity_hint
    assert lead.summary == m.description
    assert lead.innocent_checks == m.innocent_checks
    assert lead.entry_ids == ["E5"]
    assert {"payslip", "personnel_file", "account_holder"} <= set(lead.proving_document_kinds)
    assert lead.lead_id.startswith("crosscheck:payee_account_held_by_other")
    assert mismatches_to_leads(mismatches)[0].lead_id == lead.lead_id


# =============================================================================================
# Round 2 (task-13-review-2.md): probes ported from the reviewer's scripts, severity components,
# and the practice-like ordering with invented names.
# =============================================================================================

PSTAFF = STAFF + TWINS + [Person(person_id="p-12", name="Hana R. Partner", title="HR business partner",
                                 department="People")]
PSTAFF = [p.model_copy(update={"employee_no": {"p-1": "1001", "p-2": "2002"}.get(p.person_id, "")}) for p in PSTAFF]
GE = "XJ-2031-0000005"


def PG(disclosures=None) -> PeopleGraph:
    return PeopleGraph(PSTAFF, disclosures or [], [], [])


def P(doc, dk, kind, label=None, *, e=(GE,), name=None, pid=None, cp=None, value=None, date=None, details=None,
      loc=None, res=None):
    if pid and res is None:
        res = "id"
    return Fact(document_id=doc, doc_kind=dk, entry_ids=list(e), kind=kind, label=label, subject_name=name,
                person_id=pid, resolution=res, counterparty=cp, value=value, date=date, quote=value or label or "-",
                locator=loc or f"loc {next(_counter)}", details=details or {})


def p_payslip(acct, pid="p-1", name="Ann Q. Payee", entry=GE, day="2025-04-25", net="2875.40", gross="3690.15",
              doc="ps"):
    k = dict(e=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc)
    return [P(doc, "payslip", "employee", "Employee", **k), P(doc, "payslip", "date", "Pay date", value=day, date=day, **k),
            P(doc, "payslip", "payee_account", "Paid to account", value=acct, **k),
            P(doc, "payslip", "amount", "Gross pay", value=gross, **k),
            P(doc, "payslip", "amount", "Total deductions", value="814.75", **k),
            P(doc, "payslip", "amount", "Net pay", value=net, **k)]


def p_file(acct, pid="p-1", name="Ann Q. Payee", home="9 Weaver Road; Town", leave=None, doc="pf", contact=None):
    k = dict(name=name, pid=pid, cp=pid)
    fs = [P(doc, "personnel_file", "employee", "Employee", **k),
          P(doc, "personnel_file", "bank_account", "Payroll account", value=acct, **k),
          P(doc, "personnel_file", "address", "Home address", value=home, **k),
          P(doc, "personnel_file", "manager", "Manager", name="Hal W. Approver", pid="p-8", cp=pid)]
    if leave:
        fs.append(P(doc, "personnel_file", "date", "Leave date", value=leave, date=leave, **k))
    if contact:
        fs.append(P(doc, "personnel_file", "household_contact", "Contact", name=contact[0], cp=pid, value=contact[1],
                    details={"Contact": contact[0], "Relationship": contact[1]}))
    return fs


def p_holder(acct, who, pid=None, res=None, addr="9 Weaver Road; Town", first=None, first_entry=None, entered=None):
    r = res or ("name" if pid else None)
    fs = [P("ah", "account_holder", "bank_account", "Account", cp=acct, value=acct),
          P("ah", "account_holder", "account_holder", "Account holder", name=who, pid=pid, res=r, cp=acct),
          P("ah", "account_holder", "address", "Holder address", cp=acct, value=addr),
          P("su", "payee_setup", "bank_account", "Account", cp=acct, value=acct),
          P("su", "payee_setup", "payee_name", "Payee name as keyed", name=who, pid=pid, res=r, cp=acct)]
    if first:
        fs += [P("su", "payee_setup", "date", "First paid on", cp=acct, value=first, date=first),
               P("su", "payee_setup", "field", "First payment", cp=acct, value=first_entry)]
    if entered:
        fs.append(P("su", "payee_setup", "entered_by", "Account entered on that payment by", name=entered[0],
                    pid=entered[1], cp=acct))
    return fs


def p_bankrow(entry, acct, out, cpname="Acme Tools Co", cppid=None, day="2025-02-04", doc="bs", row=1):
    d = {"Date": day, "Journal entry": entry, "Description": "payment", "Paid out": out, "Paid in": "", "Balance": "",
         "Counterparty": cpname if not cppid else f"{cpname} ({cppid})", "Account": acct}
    loc = f"table 1 row {row} col "
    own = "ACCT-900000000001"
    return [P(doc, "bank_statement", "bank_account", "Account", e=(entry,), cp=own, value=own,
              loc='header "Account"' + doc + str(row)),
            P(doc, "bank_statement", "date", "Date", e=(entry,), cp=own, value=day, date=day, loc=loc + '"Date"'),
            P(doc, "bank_statement", "field", "Journal entry", e=(entry,), cp=own, value=entry,
              loc=loc + '"Journal entry"'),
            P(doc, "bank_statement", "amount", "Paid out", e=(entry,), cp=own, value=out, loc=loc + '"Paid out"'),
            P(doc, "bank_statement", "bank_counterparty", "Counterparty", e=(entry,), name=cpname, pid=cppid, cp=own,
              date=day, details=d, loc=loc + '"Counterparty"'),
            P(doc, "bank_statement", "bank_account", "Account", e=(entry,), cp=own, value=acct, details=d,
              loc=loc + '"Account"')]


def p_change(by, pid, record, at, new, old="", field="payroll_bank_ref", doc="ch", entry=GE):
    return P(doc, "entry_change_history", "changed_by", "Changed by", e=(entry,), name=by, pid=pid, cp=record,
             value=field, date=at[:10],
             details={"Changed at": at, "Changed by": f"{by} ({pid})", "Record": record, "Record type": "people",
                      "Field": field, "Old value": old, "New value": new})


def p_records(doc, entry, *recs):
    return P(doc, "entry_change_history", "field", "Records", e=(entry,), cp=entry, value=", ".join((entry,) + recs))


def p_hr(action, amount, approver=("Hal W. Approver", "p-8"), eff="2025-03-30", doc="ch", entry=GE, ref="HR-1"):
    row = {"HR action": action, "Effective on": eff, "Amount": amount,
           "Approved by": f"{approver[0]} ({approver[1]})", "Reference": ref}
    return P(doc, "entry_change_history", "approved_by", "Approved by", e=(entry,), name=approver[0], pid=approver[1],
             cp=entry, date=eff, details=row, loc=f'table "HR actions on the employee record" row {ref} col "Approved by"')


def p_monthly(acct, days, pid="p-1", name="Ann Q. Payee"):
    out = []
    for i, d in enumerate(days):
        out += p_bankrow(f"XJ-2031-00001{i:02d}", acct, "100.00", cpname=name, cppid=pid, day=d, doc=f"bsm{i}")
    return out


def p_wire(amount, entry="XJ-2031-0000007", acct="ACCT-777777W"):
    k = dict(e=(entry,), cp="WIRE-1")
    return [P("wi", "wire_instruction", "date", "Value date", value="2025-03-19", date="2025-03-19", **k),
            P("wi", "wire_instruction", "amount", "Amount", value=amount, **k),
            P("wi", "wire_instruction", "field", "Journal entry", value=entry, **k),
            P("wi", "wire_instruction", "beneficiary", "Beneficiary name", name="Holm Estates LLC", **k),
            P("wi", "wire_instruction", "payee_account", "Beneficiary account", value=acct, **k),
            P("wi", "wire_instruction", "prepared_by", "Prepared by", name="Gus V. Clerk", pid="p-7", **k),
            P("wi", "wire_instruction", "approved_by", "Approved by", name="Hal W. Approver", pid="p-8", **k)]


def p_registry(owner, pid=None, res=None, kind="owner_of"):
    e = ("XJ-2031-0000006",)
    return [P("re", "registry_extract", "field", "Registration number", e=e, cp="REG-111", value="REG-111"),
            P("re", "registry_extract", "party", "Entity", e=e, name="Dorway Bearings LLC", cp="REG-111"),
            P("re", "registry_extract", "field", "Status", e=e, cp="REG-111", value="active"),
            P("re", "registry_extract", kind, "Name", e=e, name=owner, pid=pid, res=res, cp="Dorway Bearings LLC",
              value="100 percent", details={"Name": owner, "Holding": "100 percent"})]


def p_master(sid="supplier-30", reg="REG-111", acct="ACCT-303030D", onboard="2021-07-07", doc="vm",
             name="Dorway Bearings LLC"):
    e = ("XJ-2031-0000006",)
    return [P(doc, "vendor_master", "field", "Supplier ID", e=e, cp=sid, value=sid),
            P(doc, "vendor_master", "field", "Name", e=e, cp=sid, value=name),
            P(doc, "vendor_master", "bank_account", "Remittance account", e=e, cp=sid, value=acct),
            P(doc, "vendor_master", "field", "Registry no", e=e, cp=sid, value=reg),
            P(doc, "vendor_master", "date", "Onboarded on", e=e, cp=sid, value=onboard, date=onboard)]


def p_pinstr(sid="supplier-30", acct="ACCT-303030D", day="2025-02-04", name="Dorway Bearings LLC",
             entry="XJ-2031-0000006", amount="500.00"):
    k = dict(e=(entry,), cp="PAYREF-1")
    return [P("pi", "payment_instruction", "party", "Supplier", name=name, value=sid, **k),
            P("pi", "payment_instruction", "date", "Payment date", value=day, date=day, **k),
            P("pi", "payment_instruction", "field", "Journal entry", value=entry, **k),
            P("pi", "payment_instruction", "payee_account", "Beneficiary account", value=acct, **k),
            P("pi", "payment_instruction", "amount", "Amount", value=amount, **k)]


def p_claim(lines, receipts, entry="XJ-2031-0000003", claimant=("Ann Q. Payee", "p-1"), ref="EC-1"):
    e = (entry,)
    fs = [P("cf", "claim_form", "claimed_by", "Claimant", e=e, name=claimant[0], pid=claimant[1], cp=ref),
          P("cf", "claim_form", "approved_by", "Approved by", e=e, name="Hal W. Approver", pid="p-8", cp=ref)]
    for n, merch, day, cols in lines:
        row = {"Line": n, "Category": "Travel", "Merchant": merch, "Expense date": day, **cols, "Note": ""}
        fs.append(P("cf", "claim_form", "line", "Line", e=e, name=claimant[0], pid=claimant[1], cp=ref, value=n,
                    date=day, details=row, loc=f"lines 1 row {n}"))
        for lab, v in cols.items():
            fs.append(P("cf", "claim_form", "amount", lab, e=e, name=claimant[0], pid=claimant[1], cp=merch, value=v,
                        date=day, details=row, loc=f'lines 1 row {n} col "{lab}"'))
    for doc, merch, day, amts in receipts:
        fs += [P(doc, "expense_receipt", "issuer", "Issuer", e=e, name=merch, cp="R-" + doc),
               P(doc, "expense_receipt", "date", "Date", e=e, cp="R-" + doc, value=day, date=day)]
        fs += [P(doc, "expense_receipt", "amount", lab, e=e, cp="R-" + doc, value=v) for lab, v in amts]
    return fs


def p_messages(teller, told, text, reply, *, entry="XJ-2031-0000003", day="2025-10-11", reply_day="2025-10-12"):
    """A message exchange: `teller` tells `told` something; `told` replies."""
    e = (entry,)
    return [P("co", "entry_correspondence", "statement", None, e=e, name=teller[0], pid=teller[1],
              cp=f"{told[0]} ({told[1]})", value=text, date=day, loc="msg 1 body"),
            P("co", "entry_correspondence", "statement", None, e=e, name=told[0], pid=told[1],
              cp=f"{teller[0]} ({teller[1]})", value=reply, date=reply_day, loc="msg 2 body")]


def p_ledger(entries=(), rights=True):
    db = chs.Session()
    db.query("CREATE TABLE entries (entry_number String, posting_date Date, source String, document_number String, "
             "memo String, amount Decimal(18, 2), preparer_id String, approver_id String, accounts Array(String)) "
             "ENGINE = Memory")
    db.query("CREATE TABLE ledger_lines (entry_number String, line UInt32, posting_date Date, account String, "
             "debit Decimal(18, 2), credit Decimal(18, 2), memo String, document_number String) ENGINE = Memory")
    db.query("CREATE TABLE access_rights (role String, title String, right String) ENGINE = Memory")
    rows = [("XJ-2031-0000007", "2025-03-19", "Property", "WIRE-1", "Wire payment", "231250"),
            ("XJ-2031-0000004", "2025-01-14", "Expense Claims", "EC-1", "Expense claim EC-1 employee 2002", "50"),
            *entries]
    db.query("INSERT INTO entries VALUES " + ", ".join(
        f"('{e}', '{d}', '{s}', '{n}', '{m}', {a}, '', '', [])" for e, d, s, n, m, a in rows))
    db.query("INSERT INTO ledger_lines VALUES ('XJ-2031-0000007', 1, '2025-03-19', 'LAND', 80000, 0, 'w', 'WIRE-1'), "
             "('XJ-2031-0000007', 2, '2025-03-19', 'BUILDINGS', 150000, 0, 'w', 'WIRE-1'), "
             "('XJ-2031-0000007', 3, '2025-03-19', 'FEES', 1250, 0, 'w', 'WIRE-1'), "
             "('XJ-2031-0000007', 4, '2025-03-19', 'CASH', 0, 231250, 'w', 'WIRE-1')")
    if rights:
        db.query("INSERT INTO access_rights VALUES ('pay', 'Payroll administrator', 'edit payroll bank details'), "
                 "('pay', 'Payroll administrator', 'change payroll status'), "
                 "('pay', 'Payroll administrator', 'register own expense account'), "
                 "('buyer', 'Buyer', 'register own expense account'), ('buyer', 'Buyer', 'file supplier bank notice'), "
                 "('hr', 'HR business partner', 'edit payroll bank details'), "
                 "('hr', 'HR business partner', 'change payroll status')")
    return db


@pytest.fixture
def pdb():
    db = p_ledger()
    yield db
    db.close()


def p_run(facts, check, db=None, graph=None):
    found = run_crosschecks(facts, db, graph or PG())
    return [m for m in found if m.check == check]


LEAVER = "leaver_paid_or_reactivated"
HOLDER = "payee_account_held_by_other"
PF_LEFT = p_file("ACCT-555555A", leave="2025-03-30")
SEVERANCE = [p_records("ch", GE, "p-1"), p_hr("severance_agreement", "2875.40"),
             p_hr("termination", "0.00", approver=("Hana R. Partner", "p-12"), ref="HR-2")]
PAY = p_payslip("ACCT-555555A", day="2025-04-25", net="2875.40")
REACT = p_change("Cal S. Payroll", "p-3", "p-1", "2025-03-31T16:32", "active", old="leaver", field="payroll_status")


def p_timesheet(period, hours="160", journal=GE):
    return P("ts", "timesheet", "line", "Period", name="Ann Q. Payee", pid="p-1", cp="p-1", value=period,
             loc=f"table 1 row {period}",
             details={"Period": period, "Regular hours": hours, "Overtime hours": "5", "Days absent": "0",
                      "Payslip journal": journal})


# --- severity components ------------------------------------------------------------------------


def test_every_mismatch_carries_its_severity_components():
    m = one(claim("88.40"), "claim_above_receipt")
    assert set(m.severity_components) >= {"contradiction", "benefit", "knowledge", "explained", "conduct_only"}
    assert m.severity_components["contradiction"] > 0 and m.severity_components["benefit"] is True


def test_claim_with_knowledge_scores_highest():
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Travel", "59.60"), ("Tax", "3.65"), ("Total", "63.25")])]
    plain = p_run(p_claim(lines, receipts), "claim_above_receipt")[0]
    told = p_messages(("Gus V. Clerk", "p-7"), ("Ann Q. Payee", "p-1"),
                      "Asks which figure is right because the receipt for this line shows less than the amount "
                      "claimed.", "Maintains that the amounts stand.")
    knowing = p_run(p_claim(lines, receipts) + told, "claim_above_receipt")[0]
    assert 0.6 <= plain.severity_hint < 0.8
    assert knowing.severity_hint >= 0.8
    assert knowing.severity_components["knowledge"] is True
    assert "shows less than the amount" in knowing.description and "amounts stand" in knowing.description
    assert set(f.document_id for f in told) <= set(knowing.document_ids)


def test_message_to_someone_else_is_not_the_claimants_knowledge():
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    told = p_messages(("Gus V. Clerk", "p-7"), ("Bea R. Holder", "p-2"), "The receipt shows a lower total than the claim.",
                      "I stand by the amounts I entered.")
    m = p_run(p_claim(lines, receipts) + told, "claim_above_receipt")[0]
    assert m.severity_components["knowledge"] is False


def test_requester_acceptor_is_conduct_only_and_capped_even_with_a_statement():
    statement = P("co", "entry_correspondence", "statement", None, e=("E6",), name="Dan T. Buyer", pid="p-4",
                  cp="Eli U. Stores (p-5)", value="States that he signed for the deliveries himself.", date="2025-02-01",
                  loc="msg 1 body")
    m = one(order_chain(onboarded=("Dan T. Buyer", "p-4")) + [statement], "requester_accepted_no_stores")
    assert m.severity_components["knowledge"] is True
    assert m.severity_components["conduct_only"] is True
    assert m.severity_hint <= 0.45
    assert "signed for the deliveries himself" in m.description


def test_requester_who_owns_the_supplier_is_not_capped():
    facts = order_chain(onboarded=("Dan T. Buyer", "p-4")) + [
        F("d-po", "purchase_order", "party", "Supplier", entries=("E6",), name="Dorway Bearings LLC", cp="PO-1"),
        F("d-re", "registry_extract", "owner_of", "Name", entries=("E6",), name="Dan T. Buyer",
          cp="Dorway Bearings LLC", value="100 percent", details={"Name": "Dan T. Buyer"})]
    m = one(facts, "requester_accepted_no_stores")
    assert m.severity_components["benefit"] is True
    assert m.severity_hint > 0.45


# --- Important A: leaver statuses and labels ------------------------------------------------------


def test_deactivation_after_leaving_is_not_a_reactivation():
    facts = PF_LEFT + SEVERANCE + PAY + [p_change("Cal S. Payroll", "p-3", "p-1", "2025-04-02T09:00", "inactive",
                                                  old="active", field="payroll_status")]
    assert not p_run(facts, LEAVER)


def test_return_from_leave_years_earlier_is_not_a_reactivation():
    facts = PF_LEFT + SEVERANCE + PAY + [p_change("Hana R. Partner", "p-12", "p-1", "2023-09-01T09:00", "active",
                                                  old="on_leave", field="payroll_status")]
    assert not p_run(facts, LEAVER)


def test_reactivation_dated_before_the_leave_date_does_not_count():
    facts = PF_LEFT + SEVERANCE + PAY + [p_change("Hana R. Partner", "p-12", "p-1", "2024-02-01T09:00", "active",
                                                  old="leaver", field="payroll_status")]
    assert not p_run(facts, LEAVER)


def test_parental_leave_date_does_not_define_leaving():
    facts = p_file("ACCT-555555A") + [P("pf", "personnel_file", "date", "Parental leave from", name="Ann Q. Payee",
                                        pid="p-1", cp="p-1", value="2025-02-01", date="2025-02-01")]
    assert not p_run(facts + p_payslip("ACCT-555555A", day="2025-02-25", net="900.00"), LEAVER)


# --- Important E: only HR-action tables are HR actions ---------------------------------------------


def _claim_line(merchant, day):
    row = {"Line": "1", "Category": "Travel", "Merchant": merchant, "Expense date": day, "Claimed": "88.40", "Note": ""}
    return P("cf", "claim_form", "line", "Line", name="Ann Q. Payee", pid="p-1", cp="EC-1", value="1", date=day,
             details=row, loc="lines 1 row 1")


def test_a_claim_line_at_exit_parking_does_not_make_anyone_a_leaver():
    facts = p_file("ACCT-555555A") + p_payslip("ACCT-555555A", day="2025-04-25", net="900.00") + [
        _claim_line("Exit Parking Ltd", "2024-06-01")]
    assert not p_run(facts, LEAVER)


def test_a_claim_line_at_city_car_hire_is_not_a_rehire():
    planted = PF_LEFT + [p_records("ch", GE, "p-1"), REACT] + p_payslip("ACCT-555555A", day="2025-04-25",
                                                                         net="900.00") \
        + p_payslip("ACCT-555555A", day="2025-05-25", net="900.00", doc="ps2", entry="XJ-2031-0000011")
    assert p_run(planted + [_claim_line("City Car Hire", "2025-04-05")], LEAVER)


# --- Important F: the explained severance ------------------------------------------------------------


def test_reactivation_to_run_an_approved_settlement_is_explained(pdb):
    facts = PF_LEFT + SEVERANCE + [REACT, p_timesheet("2025-04")] + PAY
    [m] = p_run(facts, LEAVER, db=pdb)
    assert m.severity_hint <= 0.35
    assert m.severity_components["explained"] is True
    assert any("process an approved final settlement" in c for c in m.innocent_checks)
    assert "no later" in m.description and "ledger" in m.description
    assert "change payroll status" in m.description  # what the access rights allow, said plainly


def test_reactivation_with_later_unexplained_pay_stays_high(pdb):
    facts = PF_LEFT + SEVERANCE + [REACT] + PAY + p_payslip("ACCT-555555A", day="2025-05-25", net="900.00",
                                                             doc="ps2", entry="XJ-2031-0000011")
    [m] = p_run(facts, LEAVER, db=pdb)
    assert m.severity_hint > 0.35
    assert m.severity_components["explained"] is False


def test_full_month_hours_after_the_settlement_month_stay_high(pdb):
    facts = PF_LEFT + SEVERANCE + [REACT, p_timesheet("2025-04"), p_timesheet("2025-05", journal="XJ-2031-0000099")] + PAY
    [m] = p_run(facts, LEAVER, db=pdb)
    assert m.severity_hint > 0.35 and "2025-05" in m.description


def test_ledger_payroll_entry_after_the_settlement_stays_high():
    db = p_ledger([(GE, "2025-04-25", "Payroll", "PAYSLIP-1", "Pay run April employee 1001 severance", "2875.40"),
                   ("XJ-2031-0000020", "2025-05-26", "Payroll", "PAYSLIP-X", "Pay run May employee 1001", "900")])
    try:
        [m] = p_run(PF_LEFT + SEVERANCE + [REACT] + PAY, LEAVER, db=db)
    finally:
        db.close()
    assert m.severity_hint > 0.35 and "XJ-2031-0000020" in m.description


# --- Important B: holder mismatch names only who put the account there ------------------------------


def test_holder_mismatch_does_not_make_an_old_status_changer_a_candidate():
    facts = p_payslip("ACCT-555555A") + p_file("ACCT-555555A", home="1 Other St; Town") + p_holder(
        "ACCT-555555A", "Bea R. Holder", "p-2", res="id", addr="5 Holder Lane; Town") + [
        p_change("Hana R. Partner", "p-12", "p-1", "2022-06-01T10:00", "married", old="single", field="marital_status")]
    [m] = p_run(facts, HOLDER)
    assert m.persons == []
    assert "not shown by the documents held" in m.description


def test_holder_mismatch_does_not_make_an_hr_approver_a_candidate():
    facts = p_payslip("ACCT-555555A") + p_file("ACCT-555555A", home="1 Other St; Town") + p_holder(
        "ACCT-555555A", "Bea R. Holder", "p-2", res="id", addr="5 Holder Lane; Town") + [
        p_records("ch", GE, "p-1"), p_hr("retention_bonus", "500.00", eff="2023-01-15")]
    [m] = p_run(facts, HOLDER)
    assert m.persons == []
    assert "not shown by the documents held" in m.description


def test_severance_replica_holder_has_no_candidates_and_cites_the_first_payment_entry(pdb):
    home = "9 Weaver Road; Town"
    facts = (p_payslip("ACCT-555555A") + p_file("ACCT-555555A", home=home, leave="2025-03-30")
             + p_holder("ACCT-555555A", "Bea R. Holder", "p-2", addr=home, first="2025-01-14",
                        first_entry="XJ-2031-0000004") + SEVERANCE + [REACT]
             + p_bankrow(GE, "ACCT-555555A", "2875.40", cpname="Ann Q. Payee", cppid="p-1", day="2025-04-25"))
    [m] = p_run(facts, HOLDER, db=pdb)
    assert m.persons == []
    assert "p-3" in m.context_persons
    assert "2025-03-31" in m.description  # the status change is mentioned, with its date, as context
    assert "XJ-2031-0000004" in m.entry_ids + m.context_entry_ids  # round 4: cited for context, not the scheme
    assert "not shown by the documents held" in m.description


def test_holder_who_keyed_the_account_is_a_candidate_with_benefit():
    facts = p_payslip("ACCT-555555A") + p_file("ACCT-555555A", home="1 Other St; Town") + p_holder(
        "ACCT-555555A", "Bea R. Holder", "p-2", res="id", addr="5 Holder Lane; Town", entered=("Bea R. Holder", "p-2"))
    [m] = p_run(facts, HOLDER)
    assert m.persons == ["p-2"]
    assert m.severity_components["benefit"] is True


def test_holder_who_is_the_payees_listed_spouse_is_described_as_such():
    facts = p_payslip("ACCT-555555A") + p_file("ACCT-555555A", contact=("Rhea M. Quillon", "spouse")) + p_holder(
        "ACCT-555555A", "Rhea M. Quillon", addr="7 Granary Street; Other")
    [m] = p_run(facts, HOLDER)
    assert "household contact" in m.description and "spouse" in m.description
    assert "not on the staff list" not in m.description
    assert any("household or joint account" in c for c in m.innocent_checks)


# --- Important C: no lexical match is not a violation -------------------------------------------------


def test_entitled_changer_of_a_generically_named_field_is_not_a_violation(pdb):
    base = p_file("ACCT-888888N") + p_monthly("ACCT-888888N", ["2025-01-25", "2025-02-25", "2025-03-25", "2025-04-25"])
    change = p_change("Cal S. Payroll", "p-3", "p-1", "2025-01-05T10:00", "ACCT-888888N", old="ACCT-111111O",
                      field="bank_account")
    found = p_run(base + [change], "bank_change_before_payment", db=pdb)
    for m in found:
        assert "no right naming" in m.description and "rights held" in m.description
        assert m.severity_hint < 0.45
        assert "no right to change" not in m.description


# --- Important D: disclosures before any payment are not late ----------------------------------------


def _disc(filed, sid="supplier-30"):
    return {"filed_on": filed, "employee": "Zara K. Pemwood (p-6)", "supplier": "Dorway Bearings LLC",
            "supplier_id": sid, "nature": "ownership"}


def test_disclosure_after_onboarding_but_before_any_payment_is_not_late():
    facts = p_registry("Zara K. Pemwood", pid="p-6", res="name") + p_master() + p_pinstr(day="2025-02-04")
    found = p_run(facts, "registry_owner_is_employee", graph=PG([_disc("2023-01-04")]))
    assert all(m.severity_hint <= 0.15 for m in found)
    for m in found:
        assert "before any payment" in m.description and "late" not in m.innocent_checks[0]


def test_late_disclosure_names_which_date_it_was_compared_with():
    facts = p_registry("Zara K. Pemwood", pid="p-6", res="name") + p_master() + p_pinstr(day="2025-02-04")
    [m] = p_run(facts, "registry_owner_is_employee", graph=PG([_disc("2025-06-01")]))
    assert "first payment" in m.description and "2025-02-04" in m.description
    assert any("declared late" in c for c in m.innocent_checks)


def test_the_ledger_is_asked_for_the_first_payment():
    db = p_ledger([("XJ-2031-0000030", "2022-03-01", "Cash Disbursements", "PAYREF-9",
                    "AP pymt - Dorway Bearings LLC inv INV-1", "500")])
    try:
        facts = p_registry("Zara K. Pemwood", pid="p-6", res="name") + p_master() + p_pinstr(day="2025-02-04")
        [m] = p_run(facts, "registry_owner_is_employee", db=db, graph=PG([_disc("2023-01-04")]))
    finally:
        db.close()
    assert "2022-03-01" in m.description and any("declared late" in c for c in m.innocent_checks)


# --- Minor items ----------------------------------------------------------------------------------------


def test_payment_before_the_change_is_found_without_a_master_record():
    d = {"Changed on": "2025-06-01", "Old account": "ACCT-111111O", "New account": "ACCT-888888N", "Request": "BCR-1"}
    bch = [P("bch", "bank_change_history", "employee", "Name", name="Ann Q. Payee", pid="p-1", cp="p-1"),
           P("bch", "bank_change_history", "bank_account", "Old account", name="Ann Q. Payee", pid="p-1", cp="p-1",
             value="ACCT-111111O", details=d, loc='table 1 row 1 col "Old account"'),
           P("bch", "bank_change_history", "payee_account", "New account", name="Ann Q. Payee", pid="p-1", cp="p-1",
             value="ACCT-888888N", details=d, loc='table 1 row 1 col "New account"')]
    facts = bch + p_bankrow(GE, "ACCT-888888N", "2875.40", cpname="Ann Q. Payee", cppid="p-1", day="2025-04-25")
    [m] = p_run(facts, "payee_account_vs_master")
    assert "2025-04-25" in m.description and "2025-06-01" in m.description


def test_unparseable_claim_amount_is_reported():
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "1,088.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    run = run_crosschecks_report(p_claim(lines, receipts), None, PG())
    assert any("1,088.40" in n for n in run.notes.get("claim_above_receipt", []))


def test_a_payment_made_twice_is_not_cleared():
    facts = p_wire("1000.00") + p_bankrow("XJ-2031-0000007", "ACCT-777777W", "1000.00") + p_bankrow(
        "XJ-2031-0000007", "ACCT-777777W", "1000.00", row=2, day="2025-02-05")
    [m] = p_run(facts, "amount_vs_bank_or_ledger")
    assert "twice" in m.description


def test_the_same_rows_in_two_statement_extracts_are_counted_once():
    rows = (p_bankrow("XJ-2031-0000007", "ACCT-777777W", "600.00")
            + p_bankrow("XJ-2031-0000007", "ACCT-777777W", "400.00", row=2)
            + p_bankrow("XJ-2031-0000007", "ACCT-777777W", "600.00", doc="bsB")
            + p_bankrow("XJ-2031-0000007", "ACCT-777777W", "400.00", row=2, doc="bsB"))
    assert not p_run(p_wire("1000.00") + rows, "amount_vs_bank_or_ledger")


# --- the practice-like ordering, invented names ------------------------------------------------------


def test_ordering_culprit_claim_above_buyer_decoy_above_explained_severance_above_household_holder(pdb):
    home = "9 Weaver Road; Town"
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    culprit = p_claim(lines, receipts, claimant=("Zara K. Pemwood", "p-6")) + p_messages(
        ("Gus V. Clerk", "p-7"), ("Zara K. Pemwood", "p-6"),
        "Asks which figure is right; the receipt shows less than the amount claimed.",
        "Maintains that the amounts stand.")
    buyer = order_chain(onboarded=("Dan T. Buyer", "p-4"))
    severance = (PF_LEFT + SEVERANCE + [REACT, p_timesheet("2025-04")] + PAY
                 + p_holder("ACCT-555555A", "Bea R. Holder", "p-2", addr=home, first="2025-01-14",
                            first_entry="XJ-2031-0000004")
                 + p_bankrow(GE, "ACCT-555555A", "2875.40", cpname="Ann Q. Payee", cppid="p-1", day="2025-04-25"))
    found = run_crosschecks(culprit + buyer + severance, pdb, PG())
    score = {m.check: m.severity_hint for m in found}
    assert found[0].check == "claim_above_receipt"
    assert score["claim_above_receipt"] > score["requester_accepted_no_stores"] > score[LEAVER] > score[HOLDER]


# --- round 2, found on the regenerated practice cache ----------------------------------------------


def test_withdrawn_resignation_is_not_leaving():
    facts = p_file("ACCT-555555A") + [p_records("ch", GE, "p-1"),
                                      p_hr("resignation_cancelled", "0.00", eff="2025-08-03")] + [
        p_timesheet("2025-09", journal="XJ-2031-0000099")]
    assert not p_run(facts, LEAVER)


def test_placeholder_holder_text_is_not_a_name_and_two_payees_on_one_account_are_reported():
    acct = "ACCT-246813579024"
    facts = (p_payslip(acct) + p_payslip(acct, pid="p-2", name="Bea R. Holder", doc="ps2", entry="XJ-2031-0000009")
             + p_holder(acct, "see payment file"))
    [m] = p_run(facts, HOLDER)
    assert m.names == ["see payment file"]  # kept as an unresolved name (round 3), flagged as not a name
    assert "not a name" in m.description
    assert "Ann Q. Payee" in m.description and "Bea R. Holder" in m.description


def test_one_mismatch_per_party_on_a_shared_supplier_account():
    acct = "ACCT-135792468013"
    facts = (p_pinstr(sid="supplier-21", acct=acct, name="Yar Consulting Ltd", entry="XJ-2031-0000021")
             + p_bankrow("XJ-2031-0000021", acct, "500.00", cpname="Yar Consulting Ltd", doc="bsy")
             + [P("pj", "payment_instruction", f.kind, f.label, e=("XJ-2031-0000023",), name=(
                 "Vex Security LLC" if f.kind == "party" else f.subject_name), cp="PAYREF-2",
                  value=("supplier-23" if f.kind == "party" else f.value)) for f in p_pinstr(acct=acct)]
             + p_holder(acct, "Pat L. Outside", addr="1 Elsewhere"))
    found = p_run(facts, HOLDER)
    assert len(found) == 2  # Yar once (by ID and by name), Vex once
    assert all("also" in m.description for m in found)


def test_a_transaction_documents_own_reference_is_not_a_party_record():
    facts = [P("ra", "receipt_advice", "field", "Reference", cp="RCPT-1", value="RCPT-1"),
             P("ra", "receipt_advice", "date", "Value date", cp="RCPT-1", value="2025-10-15", date="2025-10-15"),
             P("ra", "receipt_advice", "payer", "Payer", name="Selby Mines Inc", cp="RCPT-1", value="customer-5"),
             P("ra", "receipt_advice", "bank_account", "Payer account", cp="RCPT-1", value="ACCT-112233445566")]
    ctx = Context(facts, None, PG())
    assert not ctx.master_accounts()


def test_a_claimant_named_twice_gives_one_mismatch():
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    facts = p_claim(lines, receipts) + [P("cf", "claim_form", "claimed_by", "Claimant", e=("XJ-2031-0000003",),
                                          name="Ann Q. Payee", pid="p-1", cp="EC-1", loc="second claimant row")]
    assert len(p_run(facts, "claim_above_receipt")) == 1


def test_change_putting_an_outsiders_account_on_a_supplier_record_names_the_changer():
    acct = "ACCT-135792468013"
    facts = (p_pinstr(sid="supplier-21", acct=acct, name="Yar Consulting Ltd", entry="XJ-2031-0000021")
             + p_holder(acct, "Pat L. Outside", addr="1 Elsewhere")
             + [p_change("Dan T. Buyer", "p-4", "supplier-21", "2025-02-04T10:00", acct, old="ACCT-1",
                         field="remittance_account")])
    [m] = p_run(facts, HOLDER)
    assert m.persons == ["p-4"]
    assert "Dan T. Buyer" in m.description


def test_identical_mismatches_are_merged():
    facts = order_chain() + [F("d-gr", "goods_receipt", "received_by", "Accepted by", entries=("E6",),
                               name="Dan T. Buyer", pid="p-4", cp="PO-1", locator="second acceptance row")]
    found = checks_of(run_crosschecks(facts, None, people()), "requester_accepted_no_stores")
    assert len(found) == 1


def test_a_receipt_matching_one_line_exactly_is_not_reused_for_another_line():
    # two lines at the same merchant on the same day; only one receipt is readable, and it matches line 3
    lines = [("1", "Seaview Inn", "2025-06-30", {"Claimed": "1234.50"}),
             ("3", "Seaview Inn", "2025-06-30", {"Claimed": "123.45"})]
    receipts = [("r3", "Seaview Inn", "2025-06-30", [("Travel", "116.46"), ("Tax", "6.99"), ("Total", "123.45")])]
    run = run_crosschecks_report(p_claim(lines, receipts), None, PG())
    assert not checks_of(run.mismatches, "claim_above_receipt")
    assert any("receipt" in n for n in run.notes.get("claim_above_receipt", []))


def test_creator_of_a_record_carrying_their_own_former_account_is_a_candidate_with_benefit():
    acct = "ACCT-246813579024"
    created = p_change("Bea R. Holder", "p-2", "p-1", "2025-05-07T16:50", "created", old="", field="record",
                       doc="ch5")
    facts = (p_payslip(acct, day="2025-12-26") + p_file(acct)
             + p_payslip(acct, pid="p-2", name="Bea R. Holder", day="2025-01-27", doc="ps2", entry="XJ-2031-0000009")
             + [created])
    [m] = p_run(facts, HOLDER)
    assert m.persons == ["p-2"]
    assert m.severity_components["benefit"] is True
    assert m.severity_hint >= 0.6
    assert "created the record" in m.description


# =============================================================================================
# Round 3 (task-13-review-3.md): household routing as benefit, record creation as inference,
# verbatim quotes, tight knowledge, leaver tests. Invented names and accounts only.
# =============================================================================================

R3STAFF = PSTAFF + [
    Person(person_id="p-20", name="Kit B. Manager", title="Department manager", department="Production",
           employee_no="2020"),
    Person(person_id="p-21", name="Sam D. Super", title="Accounts payable supervisor", department="Finance",
           employee_no="2121"),
    Person(person_id="p-22", name="Lou H. Partner", title="HR business partner", department="People",
           employee_no="2222"),
    Person(person_id="p-23", name="Ned G. Newhire", title="Maintenance engineer", department="Maintenance",
           employee_no="2323"),
]
SHARED = "ACCT-787878P"  # an outside-held account put on supplier records
OUT_HOME = "7 Quarry Lane; East"


def RG(disclosures=None) -> PeopleGraph:
    return PeopleGraph(R3STAFF, disclosures or [], [], [])


def r_run(facts, check, db=None):
    return [m for m in run_crosschecks(facts, db, RG()) if m.check == check]


def r_supplier_pay(sid, name, acct, entry, day, n):
    k = dict(e=(entry,), cp=f"PAYREF-{n}")
    return [P(f"pi{n}", "payment_instruction", "party", "Supplier", name=name, value=sid, **k),
            P(f"pi{n}", "payment_instruction", "date", "Payment date", value=day, date=day, **k),
            P(f"pi{n}", "payment_instruction", "field", "Journal entry", value=entry, **k),
            P(f"pi{n}", "payment_instruction", "payee_account", "Beneficiary account", value=acct, **k),
            P(f"pi{n}", "payment_instruction", "amount", "Amount", value="2950.16", **k)]


def r_holder_doc(acct, who, addr):
    return [P("ah" + acct, "account_holder", "bank_account", "Account", cp=acct, value=acct),
            P("ah" + acct, "account_holder", "account_holder", "Account holder", name=who, cp=acct),
            P("ah" + acct, "account_holder", "address", "Holder address", cp=acct, value=addr)]


def r_notice(by, pid, sid, at, acct, doc, entry):
    return [p_records(doc, entry, sid),
            p_change(by, pid, sid, at, acct, old="", field="bank_notice", doc=doc, entry=entry)]


def r_mgr_file(pid="p-20", name="Kit B. Manager", partner="Pat L. Outside", home=OUT_HOME, doc="pfm",
               entry="XJ-2031-0000031", payroll="ACCT-121212M"):
    k = dict(e=(entry,), name=name, pid=pid, cp=pid)
    return [P(doc, "personnel_file", "employee", "Employee", **k),
            P(doc, "personnel_file", "address", "Home address", value=home, **k),
            P(doc, "personnel_file", "bank_account", "Payroll account", value=payroll, **k),
            P(doc, "personnel_file", "household_contact", "Contact", e=(entry,), name=partner, cp=pid, value="partner",
              details={"Contact": partner, "Relationship": "partner", "Address": home})]


def r_message(by, pid, to, day, subject, body, *, entry="XJ-2031-0000031", doc="co", n=1):
    return [Fact(document_id=doc, doc_kind="entry_correspondence", entry_ids=[entry], kind="sent_message", label="From",
                 subject_name=by, person_id=pid, resolution="id", counterparty=to, value=subject, date=day, quote=body,
                 locator=f"msg {n}", details={"Subject": subject, "From": f"{by} ({pid})", "To": to}),
            Fact(document_id=doc, doc_kind="entry_correspondence", entry_ids=[entry], kind="statement",
                 subject_name=by, person_id=pid, resolution="id", counterparty=to, value="States: " + body,
                 date=day, quote=body, locator=f"msg {n} body", source="llm")]


ONE_SUPPLIER = (r_supplier_pay("supplier-21", "Yar Consulting Ltd", SHARED, "XJ-2031-0000031", "2025-11-04", 1)
                + r_holder_doc(SHARED, "Pat L. Outside", OUT_HOME)
                + r_notice("Kit B. Manager", "p-20", "supplier-21", "2025-02-04T09:55", SHARED, "ch21", "XJ-2031-0000031"))
TWO_SUPPLIERS = (ONE_SUPPLIER
                 + r_supplier_pay("supplier-23", "Vex Security LLC", SHARED, "XJ-2031-0000032", "2025-09-30", 2)
                 + r_notice("Kit B. Manager", "p-20", "supplier-23", "2025-01-22T10:40", SHARED, "ch23",
                            "XJ-2031-0000032"))


# --- Important 1: routing an account to one's own household is own benefit ------------------------


def test_household_routing_on_one_supplier_is_benefit_with_cited_facts():
    facts = ONE_SUPPLIER + r_mgr_file()
    [m] = r_run(facts, HOLDER)
    assert m.persons == ["p-20"]
    assert m.severity_components["benefit"] is True and m.severity_hint >= 0.6
    assert m.person_components["p-20"]["benefit"] is True
    assert "partner" in m.description and "personnel file" in m.description and "home address" in m.description
    cited = {f.fact_id for f in facts if f.document_id == "pfm" and f.kind in ("household_contact", "address")}
    assert cited <= set(m.fact_ids)


def test_without_the_arrangers_personnel_file_no_benefit_is_asserted():
    [m] = r_run(ONE_SUPPLIER, HOLDER)
    assert m.persons == ["p-20"]
    assert m.severity_components["benefit"] is False
    assert m.severity_hint < 0.6


def test_message_about_the_suppliers_bank_details_and_repetition_are_knowledge():
    said = r_message("Kit B. Manager", "p-20", "Gus V. Clerk (p-7)", "2025-02-09", "Banking change Vex Security LLC",
                     "Our vendor moved to a new bank; use the account in the new notice for its invoices.",
                     entry="XJ-2031-0000032", doc="co23")
    found = r_run(TWO_SUPPLIERS + r_mgr_file() + said, HOLDER)
    assert len(found) == 2
    for m in found:
        assert m.severity_components["knowledge"] is True and m.severity_hint >= 0.8
        assert m.person_components["p-20"]["knowledge"] is True
    vex = next(m for m in found if "Vex Security LLC (supplier-23)" in m.description.split(", but")[0])
    assert '"Our vendor moved to a new bank;' in vex.description


def test_record_creator_routing_pay_to_his_former_account_is_benefit():
    acct = "ACCT-246813579024"
    moved = p_change("Taylor N. Clerk", "p-9", "p-22", "2025-01-31T14:07", "ACCT-999888777A", old=acct, doc="chf")
    created = p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T16:50", "created", old="", field="record",
                       doc="chn")
    facts = (p_payslip(acct, pid="p-22", name="Lou H. Partner", day="2025-01-27", doc="psf", entry="XJ-2031-0000061")
             + p_payslip(acct, pid="p-23", name="Ned G. Newhire", day="2025-12-26", doc="psn", entry="XJ-2031-0000062")
             + p_file(acct, pid="p-23", name="Ned G. Newhire", doc="pfn") + [moved, created])
    [m] = r_run(facts, HOLDER)
    assert m.persons == ["p-22"]
    assert m.severity_components["benefit"] is True and m.severity_hint >= 0.6
    assert "former payroll account" in m.description and "inferred" in m.description
    assert "p-9" not in m.persons  # the clerk who moved his pay off the account is context


def test_record_creator_whose_partner_holds_the_account_is_benefit():
    acct = "ACCT-951951951E"
    created = p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T17:07", "created", old="", field="record",
                       doc="chn")
    facts = (p_payslip(acct, pid="p-23", name="Ned G. Newhire", doc="psn", entry="XJ-2031-0000062")
             + p_file(acct, pid="p-23", name="Ned G. Newhire", home="1 Tannery Ave; Town", doc="pfn")
             + r_holder_doc(acct, "Mo V. Elmtree", "4 Quarry Avenue; Bright") + [created]
             + r_mgr_file(pid="p-22", name="Lou H. Partner", partner="Mo V. Elmtree", home="4 Quarry Avenue; Bright",
                          doc="pfl", payroll="ACCT-707070L"))
    [m] = r_run(facts, HOLDER)
    assert m.persons == ["p-22"]
    assert m.severity_components["benefit"] is True and m.severity_hint >= 0.6
    assert "inferred" in m.description


# --- Important 2: the creator only when no change row put the account there ------------------------


def _creator_base():
    return (p_payslip("ACCT-555555A") + p_file("ACCT-555555A", home="1 Other St; Town")
            + p_holder("ACCT-555555A", "Pat L. Outside", addr="5 Holder Lane; Town"))


def test_a_later_change_row_supersedes_the_record_creator():
    created = p_change("Hana R. Partner", "p-12", "p-1", "2024-02-01T09:00", "created", old="", field="record", doc="chc")
    later = p_change("Cal S. Payroll", "p-3", "p-1", "2025-03-01T10:00", "ACCT-555555A", old="ACCT-111111O", doc="chl")
    [m] = r_run(_creator_base() + [created, later], HOLDER)
    assert m.persons == ["p-3"]


def test_record_creator_alone_is_an_inferred_candidate():
    created = p_change("Hana R. Partner", "p-12", "p-1", "2024-02-01T09:00", "created", old="", field="record", doc="chc")
    [m] = r_run(_creator_base() + [created], HOLDER)
    assert m.persons == ["p-12"]
    assert "inferred" in m.description


def test_a_record_created_at_someones_request_does_not_make_the_clerk_a_candidate():
    vm = [P("vm21", "vendor_master", "field", "Supplier ID", e=("XJ-2031-0000031",), cp="supplier-21", value="supplier-21"),
          P("vm21", "vendor_master", "field", "Name", e=("XJ-2031-0000031",), cp="supplier-21", value="Yar Consulting Ltd"),
          P("vm21", "vendor_master", "bank_account", "Remittance account", e=("XJ-2031-0000031",), cp="supplier-21",
            value=SHARED)]
    created = p_change("Sam D. Super", "p-21", "supplier-21", "2024-03-05T12:00", "created at request of p-20", old="",
                       field="record", doc="chv", entry="XJ-2031-0000031")
    [m] = r_run(ONE_SUPPLIER + vm + [created], HOLDER)
    assert m.persons == ["p-20"]
    alone = [f for f in ONE_SUPPLIER if f.kind != "changed_by"] + vm + [created]
    [m2] = r_run(alone, HOLDER)
    assert m2.persons == ["p-21"]  # round 5: the creator is the (inferred) candidate
    assert m2.context_roles["p-20"] == ["named_as_requester"]


# --- Important 3: verbatim quotes, never the summary -----------------------------------------------


def _claim_with(statements):
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    return p_claim(lines, receipts) + statements


def _st(who, pid, to, day, summary, quote, n, doc="co", entry="XJ-2031-0000003"):
    return Fact(document_id=doc, doc_kind="entry_correspondence", entry_ids=[entry], kind="statement",
                subject_name=who, person_id=pid, resolution="id", counterparty=to, value=summary, date=day,
                quote=quote, locator=f"msg {n} body", source="llm")


def test_descriptions_quote_the_document_not_the_summary():
    facts = _claim_with([
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01",
            "Asks which figure is right; the receipt shows less than the amount claimed.",
            "The receipt for line 2 shows a lower total than the amount you claimed. Which figure is right?", 1),
        _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Maintains that the amounts stand.",
            "I stand by the amounts I entered.", 2)])
    [m] = p_run(facts, "claim_above_receipt")
    assert '"I stand by the amounts I entered."' in m.description
    assert "Confirms that" not in m.description


# --- Important 4: claim knowledge is tied and tight --------------------------------------------------


def test_unrelated_messages_are_not_knowledge():
    facts = _claim_with([
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2023-02-01",
            "Asks for one more receipt for claim EC-0007 and notes the cost centre is different.",
            "Please send one more receipt for EC-0007; the cost centre is different.", 1),
        _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2024-08-02", "Asks where visitors should park.",
            "Where should visitors park?", 2)])
    [m] = p_run(facts, "claim_above_receipt")
    assert m.severity_components["knowledge"] is False


def test_discrepancy_wording_in_the_verbatim_quote_is_knowledge():
    facts = _claim_with([
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks a question about the claim.",
            "There is a discrepancy: the receipt total does not match the amount claimed.", 1),
        _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)])
    [m] = p_run(facts, "claim_above_receipt")
    assert m.severity_components["knowledge"] is True


def test_a_late_unrelated_reply_is_not_cited():
    parking = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2026-03-02", "Asks where visitors should park.",
                  "Where should visitors park?", 9)
    facts = _claim_with([
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks about the claim.",
            "The receipt shows a lower total than the amount claimed.", 1),
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-06-01", "Sends the travel policy.",
            "Here is the travel policy.", 3), parking])
    [m] = p_run(facts, "claim_above_receipt")
    assert m.severity_components["knowledge"] is False  # round 4: told but never maintained it
    assert parking.fact_id not in m.fact_ids


def test_addressee_falls_back_to_the_received_message():
    tell = _st("Gus V. Clerk", "p-7", "Roadmile Rentals", "2025-05-01", "Asks about the claim.",
               "The receipt shows a lower total than the amount claimed.", 1)
    received = P("co", "entry_correspondence", "received_message", "To", e=("XJ-2031-0000003",), name="Ann Q. Payee",
                 pid="p-1", cp="Gus V. Clerk (p-7)", value="Claim query", date="2025-05-01", loc="msg 1")
    reply = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)
    [m] = p_run(_claim_with([tell, received, reply]), "claim_above_receipt")
    assert m.severity_components["knowledge"] is True


def test_person_components_separate_claimant_from_approver():
    facts = _claim_with([
        _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks.", "The receipt shows a lower total than the claim.", 1),
        _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)])
    [m] = p_run(facts, "claim_above_receipt")
    assert m.person_components["p-1"]["benefit"] is True and m.person_components["p-1"]["knowledge"] is True
    assert m.person_components["p-8"]["benefit"] is False and m.person_components["p-8"]["knowledge"] is False


# --- Important 5 and 6, leaver minors ----------------------------------------------------------------


def test_a_later_non_payroll_ledger_entry_does_not_unexplain_the_settlement():
    db = p_ledger([("XJ-2031-0000005", "2025-04-25", "Payroll", "PAYSLIP-1", "Pay run April employee 1001 severance",
                    "2875.40"),
                   ("XJ-2031-0000900", "2025-06-10", "Expense Claims", "EC-9", "Expense claim EC-9 employee 1001", "40")])
    try:
        [m] = p_run(PF_LEFT + SEVERANCE + [REACT] + PAY, LEAVER, db=db)
    finally:
        db.close()
    assert m.severity_hint <= 0.35 and m.severity_components["explained"] is True
    assert "XJ-2031-0000900" in m.description


def test_hr_actions_that_only_mention_a_leaving_word_do_not_define_leaving():
    pays = (p_payslip("ACCT-555555A", day="2025-01-25", net="900.00", doc="psa", entry="XJ-2031-0000051")
            + p_payslip("ACCT-555555A", day="2025-02-25", net="900.00", doc="psb", entry="XJ-2031-0000052"))
    for action in ("retirement_plan_enrolment", "end_of_probation_no_termination"):
        facts = p_file("ACCT-555555A") + [p_records("ch", GE, "p-1"), p_hr(action, "150.00", eff="2024-06-01")] + pays
        assert not p_run(facts, LEAVER), action


def test_non_active_and_benefit_statuses_are_not_reactivations(pdb):
    for change in (p_change("Cal S. Payroll", "p-3", "p-1", "2025-04-02T09:00", "non-active", old="terminated",
                            field="payroll_status"),
                   p_change("Hana R. Partner", "p-12", "p-1", "2025-04-02T09:00", "active (continuation cover)",
                            old="leaver", field="benefits_status")):
        assert not p_run(PF_LEFT + SEVERANCE + PAY + [change], LEAVER, db=pdb), change.details


# --- minors: disclosures, requester statement, wording, payees ---------------------------------------


def test_first_payment_from_the_ledger_ignores_other_parties_and_sales_entries():
    db = p_ledger([("GJ-2022-0000002", "2022-05-01", "Accounts Payable", "INV-1",
                    "Dorway Bearings LLC Holdings inv INV-7", "100"),
                   ("GJ-2021-0000003", "2021-02-01", "Sales", "S-1", "Credit note re Dorway Bearings LLC dispute", "5")])
    try:
        facts = p_registry("Zara K. Pemwood", pid="p-6", res="name") + p_master() + p_pinstr(day="2025-02-04")
        found = p_run(facts, "registry_owner_is_employee", db=db, graph=PG([_disc("2023-01-04")]))
    finally:
        db.close()
    assert all(m.severity_hint <= 0.15 for m in found)


def test_a_signing_statement_about_another_order_is_not_knowledge():
    statement = P("co9", "entry_correspondence", "statement", None, e=("E99",), name="Dan T. Buyer", pid="p-4",
                  cp="Eli U. Stores (p-5)", value="States that he signed for the deliveries himself.",
                  date="2025-02-01", loc="msg 1 body")
    m = one(order_chain() + [statement], "requester_accepted_no_stores")
    assert m.severity_components["knowledge"] is False


def test_rights_listed_without_claiming_there_are_no_rights_records(pdb):
    base = p_file("ACCT-888888N") + p_monthly("ACCT-888888N", ["2025-01-25", "2025-02-25", "2025-03-25", "2025-04-25"])
    change = p_change("Dan T. Buyer", "p-4", "p-1", "2025-01-05T10:00", "ACCT-888888N", old="ACCT-111111O")
    for m in p_run(base + [change], "bank_change_before_payment", db=pdb):
        assert "no access-rights records" not in m.description


def test_the_next_payment_named_is_to_the_record_whose_details_changed():
    facts = (r_supplier_pay("supplier-23", "Vex Security LLC", SHARED, "XJ-2031-0000032", "2025-01-30", 2)
             + r_supplier_pay("supplier-21", "Yar Consulting Ltd", SHARED, "XJ-2031-0000031", "2025-11-04", 1)
             + r_notice("Kit B. Manager", "p-20", "supplier-21", "2025-01-22T10:40", SHARED, "ch21", "XJ-2031-0000031"))
    for m in r_run(facts, "bank_change_before_payment"):
        assert "2025-11-04" in m.description and "2025-01-30" not in m.description


def test_a_household_contact_is_named_as_such_not_as_a_surname_bystander():
    facts = p_registry("Pat L. Outside") + r_mgr_file()
    graph = PeopleGraph(R3STAFF + [Person(person_id="p-30", name="Bo C. Outside", title="Clerk")], [], [], [])
    found = [m for m in run_crosschecks(facts, None, graph) if m.check == "possible_relative_or_alias"]
    assert len(found) == 1
    assert "household contact" in found[0].description and "p-30" not in found[0].persons


# --- full ground truth ordering, invented names -------------------------------------------------------


def test_ordering_for_the_full_ground_truth(pdb):
    lines = [("2", "Roadmile Rentals", "2025-04-05", {"Claimed": "88.40"})]
    receipts = [("r2", "Roadmile Rentals", "2025-04-05", [("Total", "63.25")])]
    culprit_a = p_claim(lines, receipts, claimant=("Zara K. Pemwood", "p-6")) + [
        _st("Gus V. Clerk", "p-7", "Zara K. Pemwood (p-6)", "2025-05-01", "Asks.",
            "The receipt shows a lower total than the amount claimed.", 1),
        _st("Zara K. Pemwood", "p-6", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)]
    culprit_b = ONE_SUPPLIER + r_mgr_file()
    acct = "ACCT-246813579024"
    culprit_c = (p_payslip(acct, pid="p-22", name="Lou H. Partner", day="2025-01-27", doc="psf", entry="XJ-2031-0000061")
                 + p_payslip(acct, pid="p-23", name="Ned G. Newhire", day="2025-12-26", doc="psn",
                             entry="XJ-2031-0000062")
                 + p_file(acct, pid="p-23", name="Ned G. Newhire", doc="pfn")
                 + [p_change("Taylor N. Clerk", "p-9", "p-22", "2025-01-31T14:07", "ACCT-999888777A", old=acct, doc="chf"),
                    p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T16:50", "created", old="", field="record",
                             doc="chn")])
    buyer = order_chain(onboarded=("Dan T. Buyer", "p-4"))
    home = "9 Weaver Road; Town"
    severance = (PF_LEFT + SEVERANCE + [REACT, p_timesheet("2025-04")] + PAY
                 + p_holder("ACCT-555555A", "Bea R. Holder", "p-2", addr=home, first="2025-01-14",
                            first_entry="XJ-2031-0000004")
                 + p_bankrow(GE, "ACCT-555555A", "2875.40", cpname="Ann Q. Payee", cppid="p-1", day="2025-04-25"))
    found = run_crosschecks(culprit_a + culprit_b + culprit_c + buyer + severance, pdb, RG())
    by = lambda check, pred=lambda m: True: max(m.severity_hint for m in found if m.check == check and pred(m))
    a = by("claim_above_receipt")
    b = by(HOLDER, lambda m: "p-20" in m.persons)
    c = by(HOLDER, lambda m: "p-22" in m.persons)
    buy = by("requester_accepted_no_stores")
    sev = by(LEAVER)
    passive = by(HOLDER, lambda m: "Bea R. Holder" in m.description)
    assert a >= 0.8 and b >= 0.6 and c >= 0.6
    assert min(b, c) > buy and buy <= 0.45 and buy > sev and sev <= 0.35 and sev > passive


def test_person_components_follow_the_actor_in_every_check():
    statement = P("co", "entry_correspondence", "statement", None, e=("E6",), name="Dan T. Buyer", pid="p-4",
                  cp="Eli U. Stores (p-5)", value="States that he signed for the deliveries himself.", date="2025-02-01",
                  loc="msg 1 body")
    m = one(order_chain() + [statement], "requester_accepted_no_stores")
    assert m.person_components["p-4"]["knowledge"] is True
    owner = one(registry("Zara K. Pemwood"), "registry_owner_is_employee")
    assert owner.person_components["p-6"]["benefit"] is True


# =============================================================================================
# Round 4 (task-13-review-4.md): ordinary household banking is not routing; explained per person;
# materiality; tight claim knowledge; requesters; scheme entries; former accounts. Invented values only.
# =============================================================================================

R4STAFF = R3STAFF + [
    Person(person_id="p-40", name="Rob E. Tarlow", title="Machine operator", department="Production", employee_no="4040"),
    Person(person_id="p-41", name="Ida F. Tarlow", title="Buyer", department="Procurement", employee_no="4141"),
    Person(person_id="p-44", name="Zed I. Morrow", title="Maintenance engineer", department="Maintenance",
           employee_no="4444"),
    Person(person_id="p-45", name="Quin J. Ledger", title="AP specialist", department="Finance", employee_no="4545"),
]
HOME4 = "3 Orchard Row; Milltown"
JOINT = "ACCT-404040404J"
MONTHS4 = ["2025-01-27", "2025-02-25", "2025-03-25", "2025-04-25"]


def r4_run(facts, check=HOLDER, db=None):
    return [m for m in run_crosschecks(facts, db, PeopleGraph(R4STAFF, [], [], [])) if m.check == check]


def r4_contact(doc, pid, contact, rel, addr=HOME4, entry=GE):
    return P(doc, "personnel_file", "household_contact", "Contact", e=(entry,), name=contact, cp=pid, value=rel,
             details={"Contact": contact, "Relationship": rel, "Address": addr})


def r4_file(pid, name, acct, doc, contact=None, home=HOME4):
    fs = p_file(acct, pid=pid, name=name, home=home, doc=doc)
    return fs + ([r4_contact(doc, pid, contact[0], contact[1], home)] if contact else [])


def r4_slips(acct, pid, name, days):
    out = []
    for i, day in enumerate(days):
        out += p_payslip(acct, pid=pid, name=name, day=day, doc=f"ps{pid}{i}", entry=f"XJ-2031-000{pid[2:]}{i:02d}")
    return out


def r4_holder(acct, who, addr, pid=None):
    return [P("ah" + acct, "account_holder", "bank_account", "Account", cp=acct, value=acct),
            P("ah" + acct, "account_holder", "account_holder", "Account holder", name=who, pid=pid,
              res=("name" if pid else None), cp=acct),
            P("ah" + acct, "account_holder", "address", "Holder address", cp=acct, value=addr)]


COUPLE = (r4_file("p-40", "Rob E. Tarlow", JOINT, "pf40", ("Ida F. Tarlow", "spouse"))
          + r4_file("p-41", "Ida F. Tarlow", JOINT, "pf41", ("Rob E. Tarlow", "spouse"))
          + r4_slips(JOINT, "p-40", "Rob E. Tarlow", MONTHS4) + r4_slips(JOINT, "p-41", "Ida F. Tarlow", MONTHS4)
          + [p_change("Rob E. Tarlow", "p-40", "p-40", "2024-06-01T09:00", JOINT, old="ACCT-111111OLD", doc="ch40"),
             p_change("Ida F. Tarlow", "p-41", "p-41", "2024-06-02T09:00", JOINT, old="ACCT-222222OLD", doc="ch41")])


def _household_ok(found):
    for m in found:
        assert m.severity_hint <= 0.45, m.description
        for pid, comp in m.person_components.items():
            assert comp["benefit"] is False and comp["knowledge"] is False, (pid, m.description)


# --- C1: own pay or reimbursements to one's own, joint or partner's account is not routing ---------------


def test_married_couple_on_a_joint_account_is_not_routing():
    _household_ok(r4_run(COUPLE))
    _household_ok(r4_run(COUPLE + r4_holder(JOINT, "Rob E. Tarlow and Ida F. Tarlow", HOME4)))
    _household_ok(r4_run(COUPLE + r4_holder(JOINT, "Ida F. Tarlow", HOME4, pid="p-41")))


def test_own_pay_to_a_partners_account_is_not_routing():
    partner_acct = "ACCT-515151515P"
    base = (r4_file("p-44", "Zed I. Morrow", partner_acct, "pf44", ("Olga N. Morrow", "partner"))
            + r4_holder(partner_acct, "Olga N. Morrow", HOME4)
            + [p_change("Zed I. Morrow", "p-44", "p-44", "2024-06-01T09:00", partner_acct, old="ACCT-333333OLD",
                        doc="ch44")])
    _household_ok(r4_run(base + r4_slips(partner_acct, "p-44", "Zed I. Morrow", MONTHS4)))
    # HR entering it at the employee's written request is routine too
    hr_entered = [f for f in base if f.kind != "changed_by"] + [
        p_change("Hana R. Partner", "p-12", "p-44", "2024-06-01T09:00", partner_acct, old="ACCT-333333OLD",
                 doc="ch44")] + r_message("Zed I. Morrow", "p-44", "Hana R. Partner (p-12)", "2024-05-30",
                                          "Banking change", "Please pay my salary into my partner's account.",
                                          entry=GE, doc="co44")
    _household_ok(r4_run(hr_entered + r4_slips(partner_acct, "p-44", "Zed I. Morrow", MONTHS4)))


def test_reimbursements_to_a_joint_account_are_not_routing():
    acct = "ACCT-626262626X"
    facts = (r4_file("p-40", "Rob E. Tarlow", "ACCT-909090909T", "pf40", ("Ida F. Tarlow", "spouse"))
             + [P("pf40", "personnel_file", "bank_account", "Expense reimbursement account", name="Rob E. Tarlow",
                  pid="p-40", cp="p-40", value=acct)]
             + [f for i, d in enumerate(["2025-02-10", "2025-03-12", "2025-04-11"])
                for f in p_bankrow(f"XJ-2031-00007{i:02d}", acct, "88.10", cpname="Rob E. Tarlow", cppid="p-40", day=d,
                                   doc=f"bsr{i}")]
             + [p_change("Rob E. Tarlow", "p-40", "p-40", "2025-01-05T09:00", acct, old="", field="expense_bank_ref",
                         doc="ch40")]
             + r4_holder(acct, "Ida F. Tarlow", HOME4, pid="p-41"))
    _household_ok(r4_run(facts))


# --- I3: a clerk doing the job gets no knowledge --------------------------------------------------------


def test_routine_entry_by_payroll_gives_no_knowledge():
    facts = [f for f in COUPLE if f.kind != "changed_by"] + [
        p_change("Cal S. Payroll", "p-3", "p-40", "2024-06-01T09:00", JOINT, old="ACCT-111111OLD", doc="ch40"),
        p_change("Cal S. Payroll", "p-3", "p-41", "2024-06-02T09:00", JOINT, old="ACCT-222222OLD", doc="ch41")]
    _household_ok(r4_run(facts))


def test_clerk_with_a_routine_message_and_no_link_gets_no_knowledge():
    facts = (r_supplier_pay("supplier-21", "Yar Consulting Ltd", SHARED, "XJ-2031-0000031", "2025-11-04", 1)
             + r_holder_doc(SHARED, "Pat L. Outside", OUT_HOME)
             + r_notice("Quin J. Ledger", "p-45", "supplier-21", "2025-02-04T09:55", SHARED, "ch21", "XJ-2031-0000031")
             + r_message("Quin J. Ledger", "p-45", "Gus V. Clerk (p-7)", "2025-02-05", "Banking change Yar Consulting Ltd",
                         "Please use the new account for Yar Consulting Ltd from now on.", doc="co21c", n=3))
    [m] = r4_run(facts)
    assert m.persons == ["p-45"]
    assert m.person_components["p-45"]["knowledge"] is False and m.severity_components["knowledge"] is False


# --- I4 / R-f: the requester is looked up too ----------------------------------------------------------


def _clerk_notice(extra=None):
    f = p_change("Quin J. Ledger", "p-45", "supplier-21", "2025-02-04T09:55", SHARED, old="", field="bank_notice",
                 doc="ch21", entry="XJ-2031-0000031")
    if extra:
        f = f.model_copy(update={"details": {**f.details, **extra}})
    return [p_records("ch21", "XJ-2031-0000031", "supplier-21"), f]


CLERK_BASE = [f for f in ONE_SUPPLIER if f.kind != "changed_by" and f.document_id != "ch21"]


def test_requester_named_in_the_change_reason_is_context_only():
    # round 5 (N1/N2): a name typed by the clerk never replaces the clerk and never carries benefit or knowledge
    [m] = r4_run(CLERK_BASE + _clerk_notice({"Reason": "at request of Kit B. Manager (p-20)"}) + r_mgr_file())
    assert m.persons == ["p-45"]
    assert m.context_roles["p-20"] == ["named_as_requester"]
    assert all(not c["benefit"] and not c["knowledge"] for c in m.person_components.values())
    assert "named by Quin J. Ledger as requester, not confirmed by any document of their own" in m.description


def test_requester_who_asked_the_clerk_by_message_is_the_candidate():
    ask = r_message("Kit B. Manager", "p-20", "Quin J. Ledger (p-45)", "2025-02-03", "Banking change Yar Consulting Ltd",
                    "Please enter the new account from the attached notice for Yar Consulting Ltd.", doc="co21")
    [m] = r4_run(CLERK_BASE + _clerk_notice() + r_mgr_file() + ask)
    assert set(m.persons) == {"p-20", "p-45"}  # the enterer stays a candidate (N1)
    assert m.person_roles["p-20"] == ["requested_change"] and m.person_components["p-20"]["benefit"] is True
    assert m.person_components["p-45"]["benefit"] is False


def test_record_created_at_request_by_name_or_on_behalf_names_the_requester_as_context():
    vm = [P("vm21", "vendor_master", "field", "Supplier ID", e=("XJ-2031-0000031",), cp="supplier-21",
            value="supplier-21"),
          P("vm21", "vendor_master", "bank_account", "Remittance account", e=("XJ-2031-0000031",), cp="supplier-21",
            value=SHARED)]
    for text in ("created at request of Kit B. Manager", "created on behalf of Kit B. Manager (p-20)"):
        created = p_change("Sam D. Super", "p-21", "supplier-21", "2024-03-05T12:00", text, old="", field="record",
                           doc="chv", entry="XJ-2031-0000031")
        [m] = r4_run(CLERK_BASE + vm + [created] + r_mgr_file())
        assert m.persons == ["p-21"], text  # the creator stays the (inferred) candidate
        assert m.context_roles["p-20"] == ["named_as_requester"]
        assert m.person_components["p-21"]["benefit"] is False


# --- R-h: a payee paid into someone's former account ----------------------------------------------------


def test_payee_record_on_the_creators_former_account_is_a_mismatch_on_its_own():
    acct = "ACCT-246813579024"
    facts = (p_payslip(acct, pid="p-23", name="Ned G. Newhire", day="2025-12-26", doc="psn", entry="XJ-2031-0000062")
             + p_file(acct, pid="p-23", name="Ned G. Newhire", doc="pfn")
             + [p_change("Ivy X. Payroll", "p-9", "p-22", "2025-01-31T14:07", "ACCT-999888777A", old=acct, doc="chf"),
                p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T16:50", "created", old="", field="record",
                         doc="chn")])
    [m] = r4_run(facts)
    assert m.persons == ["p-22"] and m.person_components["p-22"]["benefit"] is True
    assert "former payroll account" in m.description


# --- R-g: scheme entries only ----------------------------------------------------------------------------


def test_entry_ids_are_scheme_entries_and_context_entries_are_separate():
    facts = ONE_SUPPLIER + r_mgr_file(entry="XJ-2031-0000777")
    [m] = r4_run(facts)
    assert "XJ-2031-0000777" not in m.entry_ids
    assert "XJ-2031-0000777" in m.context_entry_ids
    assert "XJ-2031-0000031" in m.entry_ids


# --- C2, I5, I6: claims ------------------------------------------------------------------------------------


def _told_and_maintained():
    return [_st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks.",
                "The receipt shows a lower total than the amount claimed.", 1),
            _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)]


def test_repaid_overclaim_is_explained_per_person():
    repay = [P("adj", "claim_adjustment", "field", "Claim", e=("XJ-2031-0000004",), cp="ADJ-1", value="EC-1"),
             P("adj", "claim_adjustment", "amount", "Repaid", e=("XJ-2031-0000004",), cp="ADJ-1", value="25.15")]
    [m] = p_run(_claim_with(_told_and_maintained()) + repay, "claim_above_receipt")
    assert m.severity_hint <= 0.35
    comp = m.person_components["p-1"]
    assert comp["benefit"] is False and comp["knowledge"] is False and comp["explained"] is True
    assert m.severity_components["benefit"] is False and m.severity_components["knowledge"] is False


def test_cent_level_difference_is_immaterial():
    lines = [("2", "Seaview Inn", "2025-04-05", {"Claimed": "63.26"})]
    receipts = [("r2", "Seaview Inn", "2025-04-05", [("Total", "63.25")])]
    for m in p_run(p_claim(lines, receipts), "claim_above_receipt"):
        assert m.severity_components["benefit"] is False and m.severity_components["contradiction"] <= 0.1
        assert m.person_components["p-1"]["benefit"] is False


def test_limit_notices_and_negated_sentences_are_not_knowledge():
    for text in ("Your claim total is more than the monthly limit, so it needs a second approval.",
                 "We checked claim EC-1: no difference between the receipts and the amounts claimed."):
        facts = _claim_with([_st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Notes.", text, 1),
                             _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "Thanks.", 2)])
        [m] = p_run(facts, "claim_above_receipt")
        assert m.severity_components["knowledge"] is False, text


def test_stating_both_figures_is_a_tell_and_a_concession_is_not_maintaining():
    figures = _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks.",
                  "The receipt shows 63.25 but you claimed 88.40. Please explain.", 1)
    keep = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)
    concede = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.",
                  "You are right, I will repay the difference.", 2)
    assert p_run(_claim_with([figures, keep]), "claim_above_receipt")[0].severity_components["knowledge"] is True
    assert p_run(_claim_with([figures, concede]), "claim_above_receipt")[0].severity_components["knowledge"] is False


def test_a_reply_long_after_or_off_topic_is_not_maintaining():
    tell = _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks.",
               "The receipt shows a lower total than the amount claimed.", 1)
    late = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-11-20", "Replies.", "I stand by the amounts I entered.", 2)
    parking = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Asks.", "Where should visitors park?", 2)
    for reply in (late, parking):
        [m] = p_run(_claim_with([tell, reply]), "claim_above_receipt")
        assert m.severity_components["knowledge"] is False
        assert reply.fact_id not in m.fact_ids


def test_a_statement_without_a_verbatim_quote_is_marked_as_a_summary():
    statement = P("co", "entry_correspondence", "statement", None, e=("E6",), name="Dan T. Buyer", pid="p-4",
                  cp="Eli U. Stores (p-5)", value="States that he signed for the deliveries himself.", date="2025-02-01",
                  loc="msg 1 body").model_copy(update={"quote": ""})
    m = one(order_chain() + [statement], "requester_accepted_no_stores")
    assert "(summary)" in m.description


# --- minors --------------------------------------------------------------------------------------------------


def test_no_benefit_description_names_the_document_that_would_show_the_link():
    [m] = r_run(ONE_SUPPLIER, HOLDER)
    assert "personnel file of Kit B. Manager" in m.description and "not held" in m.description


def test_compound_hr_actions_and_non_employment_status_fields_do_not_count(pdb):
    pays = (p_payslip("ACCT-555555A", day="2025-01-25", net="900.00", doc="psa", entry="XJ-2031-0000051")
            + p_payslip("ACCT-555555A", day="2025-02-25", net="900.00", doc="psb", entry="XJ-2031-0000052"))
    for action in ("secondment_termination", "phased_retirement"):
        facts = p_file("ACCT-555555A") + [p_records("ch", GE, "p-1"), p_hr(action, "150.00", eff="2024-06-01")] + pays
        assert not p_run(facts, LEAVER), action
    parking = p_change("Cal S. Payroll", "p-3", "p-1", "2025-04-02T09:00", "active", old="leaver",
                       field="employee_parking_status")
    assert not p_run(PF_LEFT + SEVERANCE + PAY + [parking], LEAVER, db=pdb)


def test_unknown_pay_source_does_not_turn_a_later_expense_claim_into_pay():
    db = p_ledger([("XJ-2031-0000801", "2025-01-10", "Expense Claims", "EC-5", "Expense claim EC-5 employee 1001", "40"),
                   ("XJ-2031-0000802", "2025-02-10", "Expense Claims", "EC-6", "Expense claim EC-6 employee 1001", "40"),
                   ("XJ-2031-0000900", "2025-06-10", "Expense Claims", "EC-9", "Expense claim EC-9 employee 1001", "40")])
    try:
        [m] = p_run(PF_LEFT + SEVERANCE + [REACT] + PAY, LEAVER, db=db)
    finally:
        db.close()
    assert "later Expense Claims entries" not in m.description


def test_mismatch_level_benefit_agrees_with_the_people():
    for facts, check in ((COUPLE, HOLDER), (ONE_SUPPLIER + r_mgr_file(), HOLDER)):
        for m in r4_run(facts, check):
            people = m.person_components.values()
            assert m.severity_components["benefit"] == any(c["benefit"] for c in people)
            assert m.severity_components["knowledge"] == any(c["knowledge"] for c in people)


def test_former_account_lead_does_not_count_records():
    acct = "ACCT-246813579024"
    facts = (p_payslip(acct, pid="p-22", name="Lou H. Partner", day="2025-01-27", doc="psf", entry="XJ-2031-0000061")
             + p_payslip(acct, pid="p-23", name="Ned G. Newhire", day="2025-12-26", doc="psn", entry="XJ-2031-0000062")
             + p_file(acct, pid="p-23", name="Ned G. Newhire", doc="pfn")
             + [p_change("Ivy X. Payroll", "p-9", "p-22", "2025-01-31T14:07", "ACCT-999888777A", old=acct, doc="chf"),
                p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T16:50", "created", old="", field="record",
                         doc="chn")])
    [m] = r4_run(facts)
    assert "records" not in m.description.split("inferred")[-1] or "on 2 records" not in m.description
    assert "on 2 records" not in m.description
    assert "XJ-2031-0000061" not in m.entry_ids  # his own January pay is context, not the scheme


# =============================================================================================
# Round 5 (task-13-review-5.md): requesters join, never replace; named-only requesters are context;
# household by contact or address; employee-owned suppliers; maintaining means reasserting.
# =============================================================================================

CLERK_FILE = r_mgr_file(pid="p-45", name="Quin J. Ledger", partner="Pat L. Outside", home=OUT_HOME, doc="pfq",
                        payroll="ACCT-454545Q")


def test_an_earlier_unrelated_message_does_not_hide_the_clerk():
    recon = r_message("Gus V. Clerk", "p-7", "Quin J. Ledger (p-45)", "2024-11-20", "Month end",
                      "Please reconcile the Yar Consulting Ltd account before month end.", doc="comr")
    [m] = r4_run(CLERK_BASE + _clerk_notice() + CLERK_FILE + recon)
    assert m.persons == ["p-45"] and m.person_components["p-45"]["benefit"] is True


def test_a_clerk_who_types_someone_else_as_requester_stays_the_candidate():
    [m] = r4_run(CLERK_BASE + _clerk_notice({"Reason": "at request of Kit B. Manager (p-20)"}) + CLERK_FILE)
    assert m.persons == ["p-45"] and m.person_components["p-45"]["benefit"] is True
    assert m.context_roles["p-20"] == ["named_as_requester"]


def test_requested_by_supplier_approved_by_someone_names_no_requester():
    facts = CLERK_BASE + _clerk_notice({"Reason": "requested by supplier; approved by Hal W. Approver (p-8)"})
    [m] = r4_run(facts)
    assert "p-8" not in m.persons and "named_as_requester" not in m.context_roles.get("p-8", [])
    assert m.persons == ["p-45"]


def test_hr_keying_their_childs_pay_to_the_other_parent_is_household():
    child_acct = "ACCT-929292929C"
    home = "4 Quarry Avenue; Bright"
    created = p_change("Lou H. Partner", "p-22", "p-23", "2025-05-07T17:07", "created", old="", field="record",
                       doc="chn")
    facts = (p_payslip(child_acct, pid="p-23", name="Ned G. Newhire", doc="psn", entry="XJ-2031-0000062")
             + p_file(child_acct, pid="p-23", name="Ned G. Newhire", home=home, doc="pfn")
             + r4_holder(child_acct, "Mo V. Elmtree", home) + [created]
             + r_mgr_file(pid="p-22", name="Lou H. Partner", partner="Mo V. Elmtree", home=home, doc="pfl",
                          payroll="ACCT-707070L"))
    [m] = r4_run(facts)
    assert all(not c["benefit"] and not c["knowledge"] for c in m.person_components.values())
    assert "same address" in m.description


def test_one_spouse_entering_the_joint_account_on_both_records_is_household():
    facts = (r4_slips(JOINT, "p-40", "Rob E. Tarlow", MONTHS4[:2]) + r4_slips(JOINT, "p-41", "Ida F. Tarlow", MONTHS4[:2])
             + p_file(JOINT, pid="p-40", name="Rob E. Tarlow", home=HOME4, doc="pf40")
             + p_file(JOINT, pid="p-41", name="Ida F. Tarlow", home=HOME4, doc="pf41")
             + [p_change("Rob E. Tarlow", "p-40", "p-40", "2024-06-01T09:00", JOINT, old="ACCT-111111OLD", doc="ch40"),
                p_change("Rob E. Tarlow", "p-40", "p-41", "2024-06-02T09:00", JOINT, old="ACCT-222222OLD", doc="ch41")])
    _household_ok(r4_run(facts))


def test_an_employee_owned_supplier_is_not_another_party_for_routing():
    own = "ACCT-303030303Z"
    e = ("XJ-2031-0000031",)
    facts = ([P("vm44", "vendor_master", "field", "Supplier ID", e=e, cp="supplier-44", value="supplier-44"),
              P("vm44", "vendor_master", "field", "Name", e=e, cp="supplier-44", value="Morrow Fixings"),
              P("vm44", "vendor_master", "bank_account", "Remittance account", e=e, cp="supplier-44", value=own),
              P("vm44", "vendor_master", "field", "Registry no", e=e, cp="supplier-44", value="REG-744")]
             + r_supplier_pay("supplier-44", "Morrow Fixings", own, "XJ-2031-0000042", "2025-03-04", 44)
             + r4_holder(own, "Zed I. Morrow", HOME4, pid="p-44")
             + p_file(own, pid="p-44", name="Zed I. Morrow", home=HOME4, doc="pf44")
             + [p_records("ch44", "XJ-2031-0000031", "supplier-44"),
                p_change("Zed I. Morrow", "p-44", "supplier-44", "2025-01-10T09:00", own, old="", field="bank_notice",
                         doc="ch44", entry="XJ-2031-0000031")]
             + [P("re44", "registry_extract", "field", "Registration number", e=e, cp="REG-744", value="REG-744"),
                P("re44", "registry_extract", "party", "Entity", e=e, name="Morrow Fixings", cp="REG-744"),
                P("re44", "registry_extract", "owner_of", "Name", e=e, name="Zed I. Morrow", pid="p-44", res="name",
                  cp="Morrow Fixings", value="100 percent", details={"Name": "Zed I. Morrow"})])
    for m in r4_run(facts):
        assert all(not c["benefit"] for c in m.person_components.values())
        assert "ownership" in m.description


def test_maintaining_means_reasserting_the_amount():
    tell = _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Asks.",
               "The receipt shows a lower total than the amount claimed.", 1)
    for text in ("I attach the second receipt for the remaining amount.", "Which receipt do you mean?",
                 "Thanks for letting me know about the claim."):
        reply = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", text, 2)
        [m] = p_run(_claim_with([tell, reply]), "claim_above_receipt")
        assert m.severity_components["knowledge"] is False, text


def test_approval_notes_and_not_less_than_are_not_tells():
    keep = _st("Ann Q. Payee", "p-1", "Gus V. Clerk (p-7)", "2025-05-02", "Replies.", "I stand by the amounts I entered.", 2)
    for text in ("Line 2 approved: 88.40 claimed; receipt 63.25 plus the 25.15 fuel slip on file.",
                 "The receipt total is not less than the amount claimed, all fine."):
        tell = _st("Gus V. Clerk", "p-7", "Ann Q. Payee (p-1)", "2025-05-01", "Notes.", text, 1)
        [m] = p_run(_claim_with([tell, keep]), "claim_above_receipt")
        assert m.severity_components["knowledge"] is False, text


def test_contract_termination_counts_as_leaving():
    facts = (p_file("ACCT-555555A") + [p_records("ch", GE, "p-1"), p_hr("contract_termination", "0.00", eff="2025-03-30")]
             + p_payslip("ACCT-555555A", day="2025-04-25", net="900.00", doc="psa", entry="XJ-2031-0000051")
             + p_payslip("ACCT-555555A", day="2025-05-25", net="900.00", doc="psb", entry="XJ-2031-0000052"))
    assert p_run(facts, LEAVER)


# --- task 17: a supplier or wire payee whose account is tied to an employee ---------------------------
# L1: the account is the employee's own current or former payroll account; L2: the holder is the payee, but at the
# employee's home address while the payee's registered address is elsewhere. Invented names throughout.

T17 = [Person(person_id="p-71", name="Rhea N. Coltham", title="General ledger accountant", department="Finance"),
       Person(person_id="p-72", name="Tobin E. Varley", title="Department manager", department="Quality")]
TIED = "payee_account_tied_to_employee"


def p17(disclosures=None, delegations=None):
    return people(disclosures, delegations, extra=T17)


def rhea_l1(*, preparer=("Rhea N. Coltham", "p-71"), approver=("Rhea N. Coltham", "p-71")):
    acct = "ACCT-710000000001"
    row = {"Changed on": "2025-03-01", "Old account": acct, "New account": "ACCT-710000000002"}
    return [
        F("d71-pf", "personnel_file", "address", "Home address", entries=("E71",), name="Rhea N. Coltham", pid="p-71",
          cp="p-71", value="3 Tern Quay; Lowfield"),
        F("d71-bch", "bank_change_history", "bank_account", "Old account", entries=("E71",), name="Rhea N. Coltham",
          pid="p-71", cp="p-71", value=acct, details=row),
        F("d71-bch", "bank_change_history", "payee_account", "New account", entries=("E71",), name="Rhea N. Coltham",
          pid="p-71", cp="p-71", value="ACCT-710000000002", details=row),
        *payslip(acct, pid="p-71", name="Rhea N. Coltham", entry="E71", date="2025-01-27", doc="d71-ps"),
        F("d71-w", "wire_instruction", "date", "Value date", entries=("E72",), cp="WIRE-71", value="2025-04-02",
          date="2025-04-02"),
        F("d71-w", "wire_instruction", "amount", "Amount", entries=("E72",), cp="WIRE-71", value="640.00"),
        F("d71-w", "wire_instruction", "beneficiary", "Beneficiary name", entries=("E72",), name="Quillon Partners",
          cp="WIRE-71"),
        F("d71-w", "wire_instruction", "payee_account", "Beneficiary account", entries=("E72",), cp="WIRE-71", value=acct),
        F("d71-w", "wire_instruction", "prepared_by", "Prepared by", entries=("E72",), name=preparer[0], pid=preparer[1],
          cp="WIRE-71"),
        F("d71-w", "wire_instruction", "approved_by", "Approved by", entries=("E72",), name=approver[0], pid=approver[1],
          cp="WIRE-71"),
    ]


def test_l1_wire_into_own_former_account_self_prepared_and_approved_gives_benefit_and_knowledge():
    m = one(rhea_l1(), TIED, graph=p17())

    assert m.persons == ["p-71"]
    assert m.person_components["p-71"]["benefit"] is True and m.person_components["p-71"]["knowledge"] is True
    assert m.entry_ids == ["E72"] and "E71" not in m.entry_ids  # her own pay is context, never the scheme
    assert "former" in m.description and "Quillon Partners" in m.description


def test_l1_passive_holder_is_context_only():
    m = one(rhea_l1(preparer=("Gus V. Clerk", "p-7"), approver=("Hal W. Approver", "p-8")), TIED, graph=p17())

    assert "p-71" not in m.persons and "p-71" in m.context_persons
    assert not any(v["benefit"] for v in m.person_components.values())


def test_l1_self_approval_under_a_valid_delegation_is_not_an_own_act():
    delegation = {"from": "Hal W. Approver (p-8)", "to": "Rhea N. Coltham (p-71)", "valid_from": "2025-03-30",
                  "valid_to": "2025-04-05", "scope": "payments"}
    m = one(rhea_l1(), TIED, graph=p17(delegations=[delegation]))

    assert "p-71" not in m.persons and "delegation" in m.description


def test_l1_third_party_letter_naming_the_account_explains_it():
    facts = rhea_l1() + [F("d71-l", "supplier_letter", "issuer", "Issuer", entries=("E72",), name="Quillon Partners",
                           cp="LTR-71"),
                         F("d71-l", "supplier_letter", "bank_account", "Please pay to", entries=("E72",), cp="LTR-71",
                           value="ACCT-710000000001")]
    m = one(facts, TIED, graph=p17())

    assert m.severity_components["explained"] is True
    assert not any(v["benefit"] for v in m.person_components.values())


def tobin_l2(*, registered="61 Flint Row; Carrow", holder_address="22 Larch Close; Lowfield", home="22 Larch Close; Lowfield",
             stores=False, onboarded=True):
    acct = "ACCT-720000000001"
    facts = [
        F("d72-pf", "personnel_file", "address", "Home address", entries=("E79",), name="Tobin E. Varley", pid="p-72",
          cp="p-72", value=home),
        F("d72-vm", "vendor_master", "field", "Supplier ID", entries=("E73",), cp="supplier-72", value="supplier-72"),
        F("d72-vm", "vendor_master", "field", "Name", entries=("E73",), cp="supplier-72", value="Harnby Gauges Ltd"),
        F("d72-vm", "vendor_master", "bank_account", "Remittance account", entries=("E73",), cp="supplier-72", value=acct),
        F("d72-ah", "account_holder", "bank_account", "Account", entries=("E73",), cp=acct, value=acct),
        F("d72-ah", "account_holder", "account_holder", "Account holder", entries=("E73",), name="Harnby Gauges Ltd", cp=acct),
        F("d72-ah", "account_holder", "address", "Holder address", entries=("E73",), cp=acct, value=holder_address),
        F("d72-pi", "payment_instruction", "party", "Supplier", entries=("E73",), name="Harnby Gauges Ltd", cp="PAY-72",
          value="supplier-72"),
        F("d72-pi", "payment_instruction", "date", "Payment date", entries=("E73",), cp="PAY-72", value="2025-04-08",
          date="2025-04-08"),
        F("d72-pi", "payment_instruction", "payee_account", "Beneficiary account", entries=("E73",), cp="PAY-72", value=acct),
        F("d72-pi", "payment_instruction", "amount", "Amount", entries=("E73",), cp="PAY-72", value="310.00"),
        F("d72-po", "purchase_order", "party", "Supplier", entries=("E73",), name="Harnby Gauges Ltd", cp="PO-72"),
        F("d72-po", "purchase_order", "requested_by", "Requested by", entries=("E73",), name="Tobin E. Varley", pid="p-72",
          cp="PO-72"),
        F("d72-gr", "goods_receipt", "party", "Supplier", entries=("E73",), name="Harnby Gauges Ltd", cp="PO-72"),
        F("d72-gr", "goods_receipt", "received_by", "Accepted by", entries=("E73",), name="Tobin E. Varley", pid="p-72",
          cp="PO-72"),
    ]
    if registered:
        facts.append(F("d72-vm", "vendor_master", "address", "Registered address", entries=("E73",), cp="supplier-72",
                       value=registered))
    if onboarded:
        facts.append(F("d72-ech", "entry_change_history", "onboarded_by", "Supplier onboarded by", entries=("E73",),
                       name="Tobin E. Varley", pid="p-72", cp="E73"))
    if stores:
        facts.append(F("d72-gr", "goods_receipt", "logged_by", "Logged by", entries=("E73",), name="Eli U. Stores", pid="p-5",
                       cp="PO-72"))
    return facts


def test_l2_holder_at_the_employees_home_with_onboarding_and_own_acceptance_gives_benefit():
    m = one(tobin_l2(), TIED, graph=p17())

    assert m.persons == ["p-72"]
    assert m.person_components["p-72"]["benefit"] is True
    assert m.person_components["p-72"]["knowledge"] is False  # not inherent: needs told-and-maintained or asserted
    assert "home address" in m.description and m.entry_ids == ["E73"]


@pytest.mark.parametrize("variant", [
    {"registered": "22 Larch Close; Lowfield"},  # a home-based business registered there
    {"holder_address": "Unit 7, 9 Mill Court; Lowfield", "home": "Unit 4, 9 Mill Court; Lowfield"},  # shared building
    {"holder_address": "22 Larch Close; Carrow"},  # same street, other town
])
def test_l2_look_alikes_give_no_link(variant):
    found = [m for m in run_crosschecks(tobin_l2(**variant), None, p17()) if m.check == TIED]
    assert not any(v["benefit"] for m in found for v in m.person_components.values()), [m.description for m in found]
    assert not any("p-72" in m.context_persons for m in found if "home address" in m.description)


def test_l2_without_the_registered_address_is_one_document_short():
    found = [m for m in run_crosschecks(tobin_l2(registered=None), None, p17()) if m.check == TIED]

    assert not any(v["benefit"] for m in found for v in m.person_components.values())
    assert any(r["kind"] == "registry_extract" for m in found for r in m.document_requests)


def test_l2_acting_employee_whose_personnel_file_is_not_held_is_requested():
    facts = [f for f in tobin_l2() if f.document_id != "d72-pf"]
    found = [m for m in run_crosschecks(facts, None, p17()) if m.check == TIED]

    assert any(r["kind"] == "personnel_file" and r["subject_person"] == "p-72" for m in found for r in m.document_requests)
    assert not any(v["benefit"] for m in found for v in m.person_components.values())


def test_l2_onboarding_with_a_stores_entry_is_not_an_own_act():
    found = [m for m in run_crosschecks(tobin_l2(stores=True), None, p17()) if m.check == TIED]
    assert not any(v["benefit"] for m in found for v in m.person_components.values())


def test_tied_account_with_a_timely_disclosure_is_explained():
    disclosure = {"filed_on": "2025-01-10", "employee": "Tobin E. Varley (p-72)", "supplier": "Harnby Gauges Ltd",
                  "supplier_id": "supplier-72", "nature": "family interest"}
    m = one(tobin_l2(), TIED, graph=p17(disclosures=[disclosure]))

    assert m.person_components["p-72"]["explained"] is True and m.person_components["p-72"]["benefit"] is False


def test_supplier_in_the_employees_own_name_is_not_routing():
    facts = [f.model_copy(update={"subject_name": "Tobin E. Varley", "value": "Tobin E. Varley" if f.label == "Name" else f.value})
             if f.subject_name == "Harnby Gauges Ltd" or (f.label == "Name" and f.document_id == "d72-vm") else f
             for f in tobin_l2(registered="22 Larch Close; Lowfield")]
    found = [m for m in run_crosschecks(facts, None, p17()) if m.check == TIED]
    assert not any(v["benefit"] for m in found for v in m.person_components.values())


def rhea_keyed_payee(*, keyed="3 Tern Quay; Lowfield", delegated=False):
    acct = "ACCT-710000000009"
    facts = [
        F("d71-pf", "personnel_file", "address", "Home address", entries=("E79",), name="Rhea N. Coltham", pid="p-71",
          cp="p-71", value="3 Tern Quay; Lowfield"),
        F("d71-ps", "payee_setup", "bank_account", "Account", entries=("E75",), cp=acct, value=acct),
        F("d71-ps", "payee_setup", "payee_name", "Payee name as keyed", entries=("E75",), name="Ormond Survey", cp=acct),
        F("d71-ps", "payee_setup", "address", "Address as keyed", entries=("E75",), cp=acct, value=keyed),
        F("d71-reg", "registry_extract", "party", "Entity", entries=("E75",), name="Ormond Survey", cp="REG-7101"),
        F("d71-reg", "registry_extract", "address", "Registered address", entries=("E75",), cp="REG-7101",
          value="40 Dock Road; Carrow"),
        F("d71-w2", "wire_instruction", "date", "Value date", entries=("E75",), cp="WIRE-75", value="2025-01-14",
          date="2025-01-14"),
        F("d71-w2", "wire_instruction", "amount", "Amount", entries=("E75",), cp="WIRE-75", value="900.00"),
        F("d71-w2", "wire_instruction", "beneficiary", "Beneficiary name", entries=("E75",), name="Ormond Survey", cp="WIRE-75"),
        F("d71-w2", "wire_instruction", "payee_account", "Beneficiary account", entries=("E75",), cp="WIRE-75", value=acct),
        F("d71-w2", "wire_instruction", "prepared_by", "Prepared by", entries=("E75",), name="Rhea N. Coltham", pid="p-71",
          cp="WIRE-75"),
        F("d71-w2", "wire_instruction", "approved_by", "Approved by", entries=("E75",), name="Hal W. Approver", pid="p-8",
          cp="WIRE-75"),
        F("d71-jv", "journal_voucher", "approval_recorded_by", "Approval recorded by", entries=("E75",),
          name="Rhea N. Coltham", pid="p-71", cp="JV-75"),
        F("d71-ech", "entry_change_history", "changed_by", "Changed by", entries=("E75",), name="Rhea N. Coltham",
          pid="p-71", cp="E75", value="approval", date="2025-01-14",
          details={"Changed by": "Rhea N. Coltham (p-71)", "Record": "E75", "Field": "approval", "Old value": "pending",
                   "New value": "approved as p-8"}),
    ]
    return facts


def test_payee_keyed_at_the_preparers_home_with_approval_recorded_in_anothers_name_gives_benefit():
    m = one(rhea_keyed_payee(), TIED, graph=p17())
    assert m.persons == ["p-71"] and m.person_components["p-71"]["benefit"] is True
    assert "another approver's name" in m.description


def test_recorded_approval_under_a_delegation_or_payee_at_its_registered_address_gives_no_benefit():
    delegation = {"from": "Hal W. Approver (p-8)", "to": "Rhea N. Coltham (p-71)", "valid_from": "2025-01-01",
                  "valid_to": "2025-12-31", "scope": "standing instruction"}
    for facts, graph in ((rhea_keyed_payee(), p17(delegations=[delegation])),
                         (rhea_keyed_payee(keyed="40 Dock Road; Carrow"), p17())):
        found = [m for m in run_crosschecks(facts, None, graph) if m.check == TIED]
        assert not any(v["benefit"] for m in found for v in m.person_components.values())


@pytest.mark.parametrize("filed", ["", "2025-04-20"])  # undated, or after the first payment (2025-04-08)
def test_undated_or_late_disclosure_never_explains_a_tied_account(filed):
    disclosure = {"filed_on": filed, "employee": "Tobin E. Varley (p-72)", "supplier": "Harnby Gauges Ltd",
                  "supplier_id": "supplier-72", "nature": "family interest"}
    m = one(tobin_l2(), TIED, graph=p17(disclosures=[disclosure]))
    assert m.severity_components["explained"] is False and m.person_components["p-72"].get("explained") is False


def test_ledger_answers_are_reused_only_for_the_same_data(tmp_path):
    """Task 45: a cross-check question is answered from the cache only while the database's tables and parts are the
    ones it was asked on; an insert (new part) or another database gives a new key and the question is asked again."""
    from auditclue.crosschecks.base import Ledger

    class Counting:
        def __init__(self, db):
            self.db, self.asked = db, []

        def query(self, sql, *args, **kwargs):
            if not sql.startswith("SELECT name, engine") and "system." not in sql:
                self.asked.append(sql)
            return self.db.query(sql, *args, **kwargs)

    db = chs.Session(str(tmp_path / "db"))
    db.query("CREATE DATABASE IF NOT EXISTS t45 ENGINE = Atomic")
    db.query("USE t45")
    db.query("CREATE TABLE entries (entry_number String, posting_date Date, source String, document_number String, "
             "memo String, amount Decimal(18, 2)) ENGINE = MergeTree ORDER BY entry_number")
    db.query("CREATE TABLE ledger_lines (entry_number String, line UInt32, account String, debit Decimal(18, 2), "
             "credit Decimal(18, 2)) ENGINE = MergeTree ORDER BY (entry_number, line)")
    db.query("INSERT INTO entries VALUES ('E1', '2025-01-02', 'AP', 'INV-1', 'Invoice', 10)")
    first = Counting(db)
    assert Ledger(first).later_references("E1") == []
    again = Counting(db)
    assert Ledger(again).later_references("E1") == [] and again.asked == []  # same data: no question asked
    db.query("INSERT INTO entries VALUES ('E2', '2025-01-05', 'AP', 'n/a', 'Reversal of E1', 10)")
    after = Counting(db)
    assert Ledger(after).later_references("E1") == ["E2"] and len(after.asked) == len(first.asked)
    rows = Ledger(Counting(db)).entry("E1")
    rows["memo"] = "edited by a caller"
    assert Ledger(Counting(db)).entry("E1")["memo"] == "Invoice"  # every caller gets its own parsed rows
    db.close()
