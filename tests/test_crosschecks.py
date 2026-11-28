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


def payslip(account: str, *, pid="p-1", name="Ann Q. Payee", entry="E5", date="2025-04-25", net="3412.37",
            doc="d-ps"):
    return [
        F(doc, "payslip", "employee", "Employee", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc),
        F(doc, "payslip", "date", "Pay date", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc,
          value=date, date=date),
        F(doc, "payslip", "payee_account", "Paid to account", entries=(entry,), name=name, pid=pid,
          cp="PAYSLIP-" + doc, value=account),
        F(doc, "payslip", "amount", "Gross pay", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-" + doc,
          value="4374.83"),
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
             "('E7', '2025-03-19', 'Property', 'WIRE-1', 'Wire payment', 303750, 'p-7', 'p-8', []), "
             "('E8', '2025-05-02', 'General', 'WIRE-2', 'Wire payment', 400, 'p-7', 'p-8', []), "
             "('E9', '2025-05-20', 'General', 'n/a', 'Reversal of E8 wire', 400, 'p-7', 'p-8', []), "
             "('E4', '2025-01-14', 'Expense Claims', 'EC-1', 'Expense claim EC-1 employee 2002', 50, '', '', [])")
    db.query("INSERT INTO ledger_lines VALUES "
             "('E7', 1, '2025-03-19', 'LAND', 120000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 2, '2025-03-19', 'BUILDINGS', 180000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 3, '2025-03-19', 'FEES', 3750, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 4, '2025-03-19', 'CASH', 0, 303750, 'Wire payment', 'WIRE-1'), "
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
    assert to_amount("3412.37") == to_amount("3412.370")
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
        bank_row("E5", "ACCT-5", "3412.37", counterparty="Ann Q. Payee", cp_pid="p-1", date="2025-04-25")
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
    facts = wire("180000.00") + bank_row("E7", "ACCT-W", "303750.00", counterparty="Holm Estates LLC",
                                         date="2025-03-19")
    m = one(facts, "amount_vs_bank_or_ledger")
    assert "180,000.00" in m.description and "303,750.00" in m.description
    assert set(m.document_ids) == {"d-wi", "d-bs"}
    assert m.persons == ["p-7", "p-8"]
    assert m.person_roles["p-7"] == ["prepared_by"]


def test_wire_amount_equal_to_bank_statement_is_not_a_mismatch():
    none_of(wire("303750.00") + bank_row("E7", "ACCT-W", "303750.00", date="2025-03-19"), "amount_vs_bank_or_ledger")


def test_payslip_net_pay_equal_to_bank_is_not_a_mismatch():
    none_of(payslip("ACCT-5") + bank_row("E5", "ACCT-5", "3412.37", counterparty="Ann Q. Payee", cp_pid="p-1",
                                         date="2025-04-25"), "amount_vs_bank_or_ledger")


def test_bank_paying_gross_instead_of_net_is_a_mismatch():
    # Important 9 probe: any document amount equal to the bank amount used to clear it
    m = one(payslip("ACCT-5") + bank_row("E5", "ACCT-5", "4374.83", counterparty="Ann Q. Payee", cp_pid="p-1",
                                         date="2025-04-25"), "amount_vs_bank_or_ledger")
    assert "3,412.37" in m.description and "4,374.83" in m.description


def test_two_bank_rows_summing_to_the_instruction_are_not_a_mismatch():
    facts = supplier_payment("ACCT-2", amount="1000.00") + bank_row("E2", "ACCT-2", "600.00") + bank_row(
        "E2", "ACCT-2", "400.00", row=2)
    none_of(facts, "amount_vs_bank_or_ledger")


def test_wire_amount_differs_from_ledger_total(ledger):
    m = one(wire("180000.00"), "amount_vs_bank_or_ledger", db=ledger)
    assert "ledger" in m.description and "303,750.00" in m.description
    assert "BUILDINGS" in m.description


def test_amount_equal_to_one_ledger_line_of_a_larger_entry_is_weaker(ledger):
    bank = bank_row("E7", "ACCT-W", "303750.00", counterparty="Holm Estates LLC", date="2025-03-19")
    with_line = one(wire("180000.00") + bank, "amount_vs_bank_or_ledger", db=ledger)
    other = one(wire("170000.00") + bank, "amount_vs_bank_or_ledger", db=ledger)
    assert "BUILDINGS" in with_line.description
    assert with_line.severity_hint < other.severity_hint


def test_wire_amount_equal_to_ledger_total_is_not_a_mismatch(ledger):
    none_of(wire("303750.00"), "amount_vs_bank_or_ledger", db=ledger)


def test_a_later_reversal_is_noted_and_lowers_severity(ledger):
    plain = one(wire("180000.00"), "amount_vs_bank_or_ledger", db=ledger)
    reversed_ = one(wire("350.00", entry="E8"), "amount_vs_bank_or_ledger", db=ledger)
    assert "E9" in reversed_.description
    assert reversed_.severity_hint < plain.severity_hint


def test_instruction_account_differs_from_bank_row_account():
    m = one(supplier_payment("ACCT-2") + bank_row("E2", "ACCT-3", "1000.00"), "payment_account_vs_bank")
    assert "ACCT-2" in m.description and "ACCT-3" in m.description


def test_instruction_account_equal_to_bank_row_account_is_not_a_mismatch():
    none_of(supplier_payment("ACCT-2") + bank_row("E2", "ACCT-2", "1000.00"), "payment_account_vs_bank")


def test_ledger_preparer_is_never_added_as_a_person(ledger):
    facts = [f for f in wire("180000.00") if f.kind not in ("prepared_by", "approved_by")]
    m = one(facts, "amount_vs_bank_or_ledger", db=ledger)
    assert m.persons == []  # the ledger names p-7/p-8 as preparer/approver; the documents name no one


# --- check: claim line above its receipt -----------------------------------------------------


def claim(claimed_line2: str, *, extra_column=None, receipt_extra=None):
    lines = [("1", "Paper and Ink", "2025-04-14", "47.75"), ("2", "Drivewell Car Rental", "2025-04-05", claimed_line2)]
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
    receipts = [("d-r1", "R1", "Paper and Ink", "2025-04-14", "45.05", "2.70", "47.75"),
                ("d-r2", "R2", "Drivewell Car Rental", "2025-04-05", "67.33", "4.03", "71.36")]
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
    m = one(claim("96.58"), "claim_above_receipt")
    assert "96.58" in m.description and "71.36" in m.description and "Drivewell Car Rental" in m.description
    assert "more than this receipt shows" in m.description
    assert set(m.document_ids) == {"d-cf", "d-r2"}
    assert m.person_roles["p-1"] == ["claimed_by"]
    assert m.person_roles["p-8"] == ["approved_by"]


def test_claim_equal_to_receipt_is_not_a_mismatch():
    none_of(claim("71.36"), "claim_above_receipt")


def test_extra_decimal_column_is_not_taken_as_the_claimed_amount():
    # Important 10 probe: a claim equal to its receipt with an extra decimal column (larger than the claim)
    none_of(claim("71.36", extra_column=("Mileage allowance", "120.00")), "claim_above_receipt")


def test_larger_non_total_receipt_amount_does_not_hide_an_overclaim():
    m = one(claim("96.58", receipt_extra=("Deposit held", "200.00")), "claim_above_receipt")
    assert "71.36" in m.description


def test_receipt_without_a_labelled_total_is_skipped_and_reported():
    facts = [f for f in claim("96.58") if not (f.doc_kind == "expense_receipt" and f.label == "Total")]
    run = run_crosschecks_report(facts, None, people())
    assert not checks_of(run.mismatches, "claim_above_receipt")
    assert any("total" in note for note in run.notes.get("claim_above_receipt", []))


def test_claim_repaid_later_is_noted_and_weaker():
    repaid = claim("96.58") + [
        F("d-adj", "claim_adjustment_note", "field", "Expense claim", entries=("E4",), cp="EC-1", value="EC-1"),
        F("d-adj", "claim_adjustment_note", "amount", "Amount", entries=("E4",), cp="EC-1", value="25.22"),
    ]
    plain = one(claim("96.58"), "claim_above_receipt")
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
    assert m.severity_hint >= 0.7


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
    m = one(registry("Mateo R. Stanwood") + household("Mateo R. Stanwood"), "registry_owner_household_or_address")
    assert m.persons == ["p-2"]
    assert m.names == ["Mateo R. Stanwood"]
    assert "spouse" in m.description


def test_entity_registered_at_an_employees_home_address():
    facts = registry("Mateo R. Stanwood") + [
        F("d-re", "registry_extract", "address", "Registered address", entries=("E6",), cp="REG-1",
          value="12  Mill Lane; town")] + household("Leslie G. Other")
    m = one(facts, "registry_owner_household_or_address")
    assert m.persons == ["p-2"]


def test_household_link_with_a_declared_interest_is_not_a_mismatch():
    disclosure = {"employee": "Bea R. Holder (p-2)", "supplier": "Dorway Bearings LLC", "supplier_id": "-"}
    none_of(registry("Mateo R. Stanwood") + household("Mateo R. Stanwood"), "registry_owner_household_or_address",
            graph=people(disclosures=[disclosure]))


def test_unrelated_owner_is_not_a_mismatch():
    found = run_crosschecks(registry("Mateo R. Stanwood"), None, people())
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
    facts = (personnel_file("ACCT-5", leave="2025-03-30") + hr_action("severance_agreement", "3412.37")
             + payslip("ACCT-5", date="2025-04-25", net="3412.37"))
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
    facts = (payslip("ACCT-5", date="2025-04-25", net="3412.37")
             + personnel_file("ACCT-5", home=home, leave="2025-03-30")
             + account_holder("ACCT-5", "Bea R. Holder", "p-2", address=home, first_paid="2025-01-27",
                              first_entry="E4")
             + [status_change()] + hr_action("severance_agreement", "3412.37")
             + bank_row("E5", "ACCT-5", "3412.37", counterparty="Ann Q. Payee", cp_pid="p-1", date="2025-04-25"))
    found = run_crosschecks(facts + order_chain(onboarded=("Dan T. Buyer", "p-4")), None, people())
    holder = one(facts, "payee_account_held_by_other")
    requester = checks_of(found, "requester_accepted_no_stores")[0]

    assert "p-2" not in holder.persons
    assert "p-3" in holder.persons  # changed the payee's payroll status
    assert any("household or joint account" in c for c in holder.innocent_checks)
    assert holder.severity_hint < requester.severity_hint
    leaver = checks_of(found, "leaver_paid_or_reactivated")[0]
    assert "p-3" in leaver.persons and "p-2" not in leaver.persons


# --- plumbing ---------------------------------------------------------------------------------


def test_checks_without_their_fact_kinds_are_skipped_and_reported():
    run = run_crosschecks_report(registry("Mateo R. Stanwood"), None, people())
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
