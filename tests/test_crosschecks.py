"""Document cross-checks: one planted mismatch and innocent look-alikes per check.

Facts are written by hand in the shape the reader produces (see auditclue/facts.py); the ledger,
where a check needs one, is a tiny in-memory chDB session with the `entries` / `ledger_lines`
columns the checks read.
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

_counter = itertools.count()


def people(disclosures=None, delegations=None) -> PeopleGraph:
    return PeopleGraph(STAFF, disclosures or [], delegations or [], [])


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


# --- shared fact builders -------------------------------------------------------------------


def supplier_payment(account: str, *, entries=("E1", "E2"), amount="1000.00", date="2025-02-04"):
    return [
        F("d-pi", "payment_instruction", "party", "Supplier", entries=entries, name="Acme Tools Co", cp="PAY-1",
          value="supplier-9"),
        F("d-pi", "payment_instruction", "field", "Journal entry", entries=entries, cp="PAY-1", value="E2"),
        F("d-pi", "payment_instruction", "date", "Payment date", entries=entries, cp="PAY-1", value=date, date=date),
        F("d-pi", "payment_instruction", "payee_account", "Beneficiary account", entries=entries, cp="PAY-1",
          value=account),
        F("d-pi", "payment_instruction", "amount", "Amount", entries=entries, cp="PAY-1", value=amount),
    ]


def vendor_master(account: str, *, entries=("E1", "E2")):
    return [
        F("d-vm", "vendor_master", "field", "Supplier ID", entries=entries, cp="supplier-9", value="supplier-9"),
        F("d-vm", "vendor_master", "field", "Name", entries=entries, cp="supplier-9", value="Acme Tools Co"),
        F("d-vm", "vendor_master", "bank_account", "Remittance account", entries=entries, cp="supplier-9",
          value=account),
    ]


def payslip(account: str, *, pid="p-1", name="Ann Q. Payee", entry="E5", date="2025-04-25", net="3412.37"):
    return [
        F("d-ps", "payslip", "employee", "Employee", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-1"),
        F("d-ps", "payslip", "date", "Pay date", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-1", value=date,
          date=date),
        F("d-ps", "payslip", "payee_account", "Paid to account", entries=(entry,), name=name, pid=pid,
          cp="PAYSLIP-1", value=account),
        F("d-ps", "payslip", "amount", "Gross pay", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-1",
          value="4374.83"),
        F("d-ps", "payslip", "amount", "Net pay", entries=(entry,), name=name, pid=pid, cp="PAYSLIP-1", value=net),
    ]


def personnel_file(account: str, *, pid="p-1", name="Ann Q. Payee", entry="E5", home="9 Weaver Road; Town"):
    return [
        F("d-pf", "personnel_file", "employee", "Employee", entries=(entry,), name=name, pid=pid, cp=pid),
        F("d-pf", "personnel_file", "bank_account", "Payroll account", entries=(entry,), name=name, pid=pid, cp=pid,
          value=account),
        F("d-pf", "personnel_file", "address", "Home address", entries=(entry,), name=name, pid=pid, cp=pid,
          value=home),
        F("d-pf", "personnel_file", "manager", "Manager", entries=(entry,), name="Hal W. Approver", pid="p-8",
          cp=pid),
    ]


def account_holder(account: str, holder: str, holder_pid: str | None, *, entry="E5", address="9 Weaver Road; Town"):
    return [
        F("d-ah", "account_holder", "bank_account", "Account", entries=(entry,), cp=account, value=account),
        F("d-ah", "account_holder", "account_holder", "Account holder", entries=(entry,), name=holder,
          pid=holder_pid, resolution="name" if holder_pid else None, cp=account),
        F("d-ah", "account_holder", "address", "Holder address", entries=(entry,), cp=account, value=address),
    ]


def bank_row(entry: str, account: str, paid_out: str, *, counterparty="Acme Tools Co", cp_pid=None,
             date="2025-02-04", doc="d-bs"):
    row = {"Date": date, "Journal entry": entry, "Description": "payment", "Paid out": paid_out, "Paid in": "",
           "Counterparty": counterparty if not cp_pid else f"{counterparty} ({cp_pid})", "Account": account}
    loc = "table 1 row 1 col "
    return [
        F(doc, "bank_statement", "bank_account", "Account", entries=(entry,), cp="ACCT-OURS", value="ACCT-OURS",
          locator='header "Account"'),
        F(doc, "bank_statement", "date", "Date", entries=(entry,), cp="ACCT-OURS", value=date, date=date,
          locator=loc + '"Date"'),
        F(doc, "bank_statement", "field", "Journal entry", entries=(entry,), cp="ACCT-OURS", value=entry,
          locator=loc + '"Journal entry"'),
        F(doc, "bank_statement", "amount", "Paid out", entries=(entry,), cp="ACCT-OURS", value=paid_out,
          locator=loc + '"Paid out"'),
        F(doc, "bank_statement", "bank_counterparty", "Counterparty", entries=(entry,), name=counterparty,
          pid=cp_pid, cp=entry, date=date, details=row, locator=loc + '"Counterparty"'),
        F(doc, "bank_statement", "bank_account", "Account", entries=(entry,), cp=entry, value=account, details=row,
          locator=loc + '"Account"'),
    ]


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


@pytest.fixture
def ledger():
    """A tiny in-memory ledger: entries E7 (303,750 over three lines) and E8 (400.00), E9 reverses E8."""
    db = chs.Session()
    db.query("CREATE TABLE entries (entry_number String, posting_date Date, source String, document_number String, "
             "memo String, amount Decimal(18, 2), preparer_id String, approver_id String, accounts Array(String)) "
             "ENGINE = Memory")
    db.query("CREATE TABLE ledger_lines (entry_number String, line UInt32, posting_date Date, account String, "
             "debit Decimal(18, 2), credit Decimal(18, 2), memo String, document_number String) ENGINE = Memory")
    db.query("INSERT INTO entries VALUES "
             "('E7', '2025-03-19', 'Property', 'WIRE-1', 'Wire payment', 303750, 'p-7', 'p-8', []), "
             "('E8', '2025-05-02', 'General', 'WIRE-2', 'Wire payment', 400, 'p-7', 'p-8', []), "
             "('E9', '2025-05-20', 'General', 'n/a', 'Reversal of E8 wire', 400, 'p-7', 'p-8', [])")
    db.query("INSERT INTO ledger_lines VALUES "
             "('E7', 1, '2025-03-19', 'LAND', 120000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 2, '2025-03-19', 'BUILDINGS', 180000, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 3, '2025-03-19', 'FEES', 3750, 0, 'Wire payment', 'WIRE-1'), "
             "('E7', 4, '2025-03-19', 'CASH', 0, 303750, 'Wire payment', 'WIRE-1'), "
             "('E8', 1, '2025-05-02', 'RENT', 400, 0, 'Wire payment', 'WIRE-2'), "
             "('E8', 2, '2025-05-02', 'CASH', 0, 400, 'Wire payment', 'WIRE-2')")
    yield db
    db.close()


# --- check 1: payee account vs master record ------------------------------------------------


def test_payee_account_differs_from_master_record():
    facts = supplier_payment("ACCT-2") + vendor_master("ACCT-1")
    found = checks_of(run_crosschecks(facts, None, people()), "payee_account_vs_master")

    assert len(found) == 1
    m = found[0]
    assert "ACCT-2" in m.description and "ACCT-1" in m.description
    assert set(m.document_ids) == {"d-pi", "d-vm"}
    assert set(m.entry_ids) == {"E1", "E2"}
    assert {f.fact_id for f in facts if f.kind in ("payee_account", "bank_account")} <= set(m.fact_ids)
    assert 0 < m.severity_hint <= 1
    assert m.innocent_checks


def test_payee_account_equal_to_master_is_not_a_mismatch():
    facts = supplier_payment("ACCT-1") + vendor_master("ACCT-1")
    assert not checks_of(run_crosschecks(facts, None, people()), "payee_account_vs_master")


def test_payment_to_the_old_account_before_a_recorded_change_is_not_a_mismatch():
    change = F("d-ch", "entry_change_history", "changed_by", "Changed by", entries=("E5",), name="Cal S. Payroll",
               pid="p-3", cp="p-1", value="payroll_bank_ref", date="2025-06-01",
               details={"Changed at": "2025-06-01T10:00", "Changed by": "Cal S. Payroll (p-3)", "Record": "p-1",
                        "Field": "payroll_bank_ref", "Old value": "ACCT-OLD", "New value": "ACCT-NEW"})
    facts = payslip("ACCT-OLD", date="2025-04-25") + personnel_file("ACCT-NEW") + [change]
    assert not checks_of(run_crosschecks(facts, None, people()), "payee_account_vs_master")


# --- check 2: payee account held by someone else --------------------------------------------


def test_employee_paid_into_account_held_by_another_employee():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Bea R. Holder", "p-2")
    found = checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")

    assert len(found) == 1
    m = found[0]
    assert m.persons[:2] == ["p-1", "p-2"] or {"p-1", "p-2"} <= set(m.persons)
    assert "account_holder" in m.person_roles["p-2"]
    assert "Bea R. Holder" in m.description and "Ann Q. Payee" in m.description
    assert "home address" in m.description  # holder address equals the payee's home address
    assert m.severity_hint >= 0.8
    assert "d-ah" in m.document_ids


def test_account_held_by_the_payee_is_not_a_mismatch():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Ann Q. Payee", "p-1")
    assert not checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")


def test_supplier_account_held_by_an_outsider_reports_the_unresolved_name():
    facts = supplier_payment("ACCT-2") + account_holder("ACCT-2", "Quentin Z. Outsider", None, entry="E1")
    found = checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")

    assert len(found) == 1
    assert found[0].names == ["Quentin Z. Outsider"]
    assert found[0].severity_hint < 0.8


def test_supplier_account_held_by_the_supplier_is_not_a_mismatch():
    facts = supplier_payment("ACCT-2") + account_holder("ACCT-2", "ACME TOOLS  CO", None, entry="E1")
    assert not checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")


# --- check 3: amounts on instruction vs bank statement / ledger -----------------------------


def test_wire_amount_differs_from_bank_statement():
    facts = wire("180000.00") + bank_row("E7", "ACCT-W", "303750.00", counterparty="Holm Estates LLC",
                                         date="2025-03-19")
    found = checks_of(run_crosschecks(facts, None, people()), "amount_vs_bank_or_ledger")

    assert len(found) == 1
    m = found[0]
    assert "180,000.00" in m.description and "303,750.00" in m.description
    assert set(m.document_ids) == {"d-wi", "d-bs"}
    assert {"p-7", "p-8"} <= set(m.persons)
    assert m.person_roles["p-7"] == ["prepared_by"]


def test_wire_amount_equal_to_bank_statement_is_not_a_mismatch():
    facts = wire("303750.00") + bank_row("E7", "ACCT-W", "303750.00", date="2025-03-19")
    assert not checks_of(run_crosschecks(facts, None, people()), "amount_vs_bank_or_ledger")


def test_payslip_net_pay_equal_to_bank_is_not_a_mismatch():
    facts = payslip("ACCT-5", entry="E5") + bank_row("E5", "ACCT-5", "3412.37", counterparty="Ann Q. Payee",
                                                     cp_pid="p-1", date="2025-04-25")
    assert not checks_of(run_crosschecks(facts, None, people()), "amount_vs_bank_or_ledger")


def test_wire_amount_differs_from_ledger_total(ledger):
    found = checks_of(run_crosschecks(wire("180000.00"), ledger, people()), "amount_vs_bank_or_ledger")

    assert len(found) == 1
    assert "ledger" in found[0].description
    assert "303,750.00" in found[0].description


def test_wire_amount_equal_to_ledger_total_is_not_a_mismatch(ledger):
    assert not checks_of(run_crosschecks(wire("303750.00"), ledger, people()), "amount_vs_bank_or_ledger")


def test_a_later_reversal_is_noted_and_lowers_severity(ledger):
    plain = checks_of(run_crosschecks(wire("180000.00"), ledger, people()), "amount_vs_bank_or_ledger")[0]
    reversed_ = checks_of(run_crosschecks(wire("350.00", entry="E8"), ledger, people()),
                          "amount_vs_bank_or_ledger")[0]

    assert "E9" in reversed_.description
    assert reversed_.severity_hint < plain.severity_hint


# --- check 4: claim line above its receipt --------------------------------------------------


def claim(claimed_line2: str):
    lines = [("1", "Paper and Ink", "2025-04-14", "47.75"), ("2", "Drivewell Car Rental", "2025-04-05", claimed_line2)]
    facts = [
        F("d-cf", "claim_form", "claimed_by", "Claimant", entries=("E3",), name="Ann Q. Payee", pid="p-1",
          cp="EC-1"),
        F("d-cf", "claim_form", "approved_by", "Approved by", entries=("E3",), name="Hal W. Approver", pid="p-8",
          cp="EC-1"),
    ]
    for number, merchant, day, amount in lines:
        facts.append(F("d-cf", "claim_form", "line", None, entries=("E3",), name="Ann Q. Payee", pid="p-1",
                       cp="EC-1", value=number, date=day,
                       details={"Line": number, "Category": "Travel", "Merchant": merchant, "Expense date": day,
                                "Claimed": amount, "Note": ""}))
    receipts = [("d-r1", "Paper and Ink", "2025-04-14", "45.05", "2.70", "47.75"),
                ("d-r2", "Drivewell Car Rental", "2025-04-05", "67.33", "4.03", "71.36")]
    for doc, merchant, day, net, tax, total in receipts:
        facts += [
            F(doc, "expense_receipt", "issuer", "Issuer", entries=("E3",), name=merchant, cp=doc),
            F(doc, "expense_receipt", "date", "Date", entries=("E3",), cp=doc, value=day, date=day),
            F(doc, "expense_receipt", "amount", "Travel", entries=("E3",), cp=doc, value=net),
            F(doc, "expense_receipt", "amount", "Tax", entries=("E3",), cp=doc, value=tax),
            F(doc, "expense_receipt", "amount", "Total", entries=("E3",), cp=doc, value=total),
        ]
    return facts


def test_claim_line_above_its_receipt():
    found = checks_of(run_crosschecks(claim("96.58"), None, people()), "claim_above_receipt")

    assert len(found) == 1
    m = found[0]
    assert "96.58" in m.description and "71.36" in m.description and "Drivewell Car Rental" in m.description
    assert set(m.document_ids) == {"d-cf", "d-r2"}
    assert "claimed_by" in m.person_roles["p-1"]
    assert "approved_by" in m.person_roles["p-8"]


def test_claim_equal_to_receipt_is_not_a_mismatch():
    assert not checks_of(run_crosschecks(claim("71.36"), None, people()), "claim_above_receipt")


def test_claim_repaid_later_is_noted_and_weaker():
    repaid = claim("96.58") + [
        F("d-adj", "claim_adjustment_note", "field", "Expense claim", entries=("E4",), cp="EC-1", value="EC-1"),
        F("d-adj", "claim_adjustment_note", "amount", "Amount", entries=("E4",), cp="EC-1", value="25.22"),
    ]
    plain = checks_of(run_crosschecks(claim("96.58"), None, people()), "claim_above_receipt")[0]
    found = checks_of(run_crosschecks(repaid, None, people()), "claim_above_receipt")[0]

    assert "d-adj" in found.document_ids
    assert found.severity_hint < plain.severity_hint


# --- check 5: bank details changed shortly before a payment ---------------------------------


def bank_change(*, by_name, by_pid, record, at, new, old="ACCT-OLD", doc="d-ch", entry="E5"):
    return F(doc, "entry_change_history", "changed_by", "Changed by", entries=(entry,), name=by_name, pid=by_pid,
             cp=record, value="expense_bank_ref", date=at[:10],
             details={"Changed at": at, "Changed by": f"{by_name} ({by_pid})", "Record": record,
                      "Record type": "people", "Field": "expense_bank_ref", "Old value": old, "New value": new})


def monthly_payments(account: str, days: list[str], pid="p-1", name="Ann Q. Payee"):
    facts = []
    for i, day in enumerate(days):
        facts += bank_row(f"EP{i}", account, "100.00", counterparty=name, cp_pid=pid, date=day, doc=f"d-bs{i}")
    return facts


def test_self_made_bank_change_shortly_before_payment():
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14", "2025-03-14"])
    found = checks_of(run_crosschecks(facts, None, people()), "bank_change_before_payment")

    assert len(found) == 1
    m = found[0]
    assert "changed_by" in m.person_roles["p-1"]
    assert "own record" in m.description
    assert "2025-01-14" in m.description
    assert "d-ch" in m.document_ids and "d-bs0" in m.document_ids


def test_self_change_to_an_account_held_by_that_person_is_weaker():
    base = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-01-05T14:10", new="ACCT-9")]
    base += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14", "2025-03-14"])
    plain = checks_of(run_crosschecks(base, None, people()), "bank_change_before_payment")[0]
    own = checks_of(run_crosschecks(base + account_holder("ACCT-9", "Ann Q. Payee", "p-1"), None, people()),
                    "bank_change_before_payment")[0]

    assert own.severity_hint < plain.severity_hint
    assert "held by" in own.description


def test_bank_change_by_payroll_months_earlier_is_not_a_mismatch():
    facts = [bank_change(by_name="Cal S. Payroll", by_pid="p-3", record="p-1", at="2025-01-05T09:00",
                         new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-05-14", "2025-06-14", "2025-07-14"])
    assert not checks_of(run_crosschecks(facts, None, people()), "bank_change_before_payment")


def test_change_with_no_later_payment_is_not_a_mismatch():
    facts = [bank_change(by_name="Ann Q. Payee", by_pid="p-1", record="p-1", at="2025-09-05T14:10", new="ACCT-9")]
    facts += monthly_payments("ACCT-9", ["2025-01-14", "2025-02-14"])
    assert not checks_of(run_crosschecks(facts, None, people()), "bank_change_before_payment")


# --- check 6: requester accepted the goods, no stores entry ---------------------------------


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
    found = checks_of(run_crosschecks(order_chain(), None, people()), "requester_accepted_no_stores")

    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-4"]
    assert set(m.person_roles["p-4"]) == {"requested_by", "received_by"}
    assert set(m.document_ids) == {"d-po", "d-gr"}


def test_onboarding_by_the_same_person_raises_severity():
    plain = checks_of(run_crosschecks(order_chain(), None, people()), "requester_accepted_no_stores")[0]
    more = checks_of(run_crosschecks(order_chain(onboarded=("Dan T. Buyer", "p-4")), None, people()),
                     "requester_accepted_no_stores")[0]
    assert more.severity_hint > plain.severity_hint
    assert "onboarded_by" in more.person_roles["p-4"]


def test_requester_accepted_but_stores_logged_it_is_not_a_mismatch():
    facts = order_chain(stores=("Eli U. Stores", "p-5"))
    assert not checks_of(run_crosschecks(facts, None, people()), "requester_accepted_no_stores")


def test_different_acceptor_is_not_a_mismatch():
    facts = order_chain(acceptor=("Eli U. Stores", "p-5"))
    assert not checks_of(run_crosschecks(facts, None, people()), "requester_accepted_no_stores")


# --- check 7: registry owner or director is an employee -------------------------------------


def registry(owner: str, *, role_kind="owner_of"):
    return [
        F("d-re", "registry_extract", "party", "Entity", entries=("E6",), name="Dorway Bearings LLC", cp="REG-1"),
        F("d-re", "registry_extract", "field", "Registration number", entries=("E6",), cp="REG-1", value="REG-1"),
        F("d-re", "registry_extract", role_kind, "Name", entries=("E6",), name=owner, cp="Dorway Bearings LLC",
          value="100 percent", details={"Name": owner, "Holding": "100 percent"}),
    ]


def test_registry_owner_matching_an_employee_without_disclosure():
    found = checks_of(run_crosschecks(registry("zara k.  PEMWOOD"), None, people()), "registry_owner_is_employee")

    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-6"]
    assert m.person_roles["p-6"] == ["owner_of"]
    assert "Dorway Bearings LLC" in m.description
    assert m.severity_hint >= 0.7


def test_declared_interest_in_the_register_is_not_a_mismatch():
    disclosure = {"filed_on": "2023-01-04", "employee": "Zara K. Pemwood (p-6)", "supplier": "Dorway Bearings LLC",
                  "supplier_id": "-", "nature": "ownership"}
    found = run_crosschecks(registry("Zara K. Pemwood"), None, people(disclosures=[disclosure]))
    assert not checks_of(found, "registry_owner_is_employee")


def test_declared_interest_fact_is_a_counter_fact():
    declared = F("d-dc", "disclosure", "declared_interest", "Employee", entries=("E6",), name="Zara K. Pemwood",
                 pid="p-6", cp="Dorway Bearings LLC")
    found = run_crosschecks(registry("Zara K. Pemwood") + [declared], None, people())
    assert not checks_of(found, "registry_owner_is_employee")


def test_disclosure_about_another_supplier_does_not_excuse():
    disclosure = {"filed_on": "2023-01-04", "employee": "Zara K. Pemwood (p-6)", "supplier": "Other Co",
                  "supplier_id": "supplier-77", "nature": "ownership"}
    found = run_crosschecks(registry("Zara K. Pemwood"), None, people(disclosures=[disclosure]))
    assert len(checks_of(found, "registry_owner_is_employee")) == 1


def test_near_name_match_is_only_a_weak_possible_relative():
    found = run_crosschecks(registry("Zara Pemwood"), None, people())

    assert not checks_of(found, "registry_owner_is_employee")
    weak = checks_of(found, "possible_relative_or_alias")
    assert len(weak) == 1
    assert weak[0].names == ["Zara Pemwood"]
    assert weak[0].persons == ["p-6"]
    assert weak[0].severity_hint <= 0.3


def test_same_surname_other_given_name_is_weaker_still():
    found = checks_of(run_crosschecks(registry("Omar J. Pemwood"), None, people()), "possible_relative_or_alias")
    near = checks_of(run_crosschecks(registry("Zara Pemwood"), None, people()), "possible_relative_or_alias")
    assert len(found) == 1 and found[0].severity_hint < near[0].severity_hint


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
    found = checks_of(run_crosschecks(registry("Mateo R. Stanwood") + household("Mateo R. Stanwood"), None,
                                      people()), "registry_owner_household_or_address")

    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-2"]  # the employee whose file lists the owner; not the file's manager
    assert m.names == ["Mateo R. Stanwood"]
    assert "spouse" in m.description


def test_entity_registered_at_an_employees_home_address():
    facts = registry("Mateo R. Stanwood") + [
        F("d-re", "registry_extract", "address", "Registered address", entries=("E6",), cp="REG-1",
          value="12  Mill Lane; town")] + household("Leslie G. Other")
    found = checks_of(run_crosschecks(facts, None, people()), "registry_owner_household_or_address")
    assert len(found) == 1 and found[0].persons == ["p-2"]


def test_household_link_with_a_declared_interest_is_not_a_mismatch():
    disclosure = {"employee": "Bea R. Holder (p-2)", "supplier": "Dorway Bearings LLC", "supplier_id": "-"}
    found = run_crosschecks(registry("Mateo R. Stanwood") + household("Mateo R. Stanwood"), None,
                            people(disclosures=[disclosure]))
    assert not checks_of(found, "registry_owner_household_or_address")


def test_bank_row_for_another_entry_than_requested_is_still_matched():
    # requested entry E1 (the invoice); the statement row and the instruction name the payment entry E2
    facts = supplier_payment("ACCT-2", entries=("E1",), amount="900.00") + [
        f.model_copy(update={"entry_ids": ["E1"]}) for f in bank_row("E2", "ACCT-2", "1000.00")]
    found = checks_of(run_crosschecks(facts, None, people()), "amount_vs_bank_or_ledger")
    assert len(found) == 1 and "E2" in found[0].description


def test_unrelated_owner_is_not_a_mismatch():
    found = run_crosschecks(registry("Mateo R. Stanwood"), None, people())
    assert not checks_of(found, "registry_owner_is_employee")
    assert not checks_of(found, "possible_relative_or_alias")


# --- plumbing -------------------------------------------------------------------------------


def test_checks_without_their_fact_kinds_are_skipped_and_reported():
    run = run_crosschecks_report(registry("Mateo R. Stanwood"), None, people())

    assert "registry_owner_is_employee" in run.ran
    assert "claim_above_receipt" in run.skipped
    assert "claimed_by" in run.skipped["claim_above_receipt"]
    assert set(run.ran) | set(run.skipped) == set(REGISTRY)


def test_ledger_preparer_is_never_added_as_a_person(ledger):
    facts = [f for f in wire("180000.00") if f.kind not in ("prepared_by", "approved_by")]
    found = checks_of(run_crosschecks(facts, ledger, people()), "amount_vs_bank_or_ledger")
    assert len(found) == 1
    assert found[0].persons == []  # the ledger names p-7/p-8 as preparer/approver; the documents name no one


def test_mismatches_to_leads():
    facts = payslip("ACCT-5") + personnel_file("ACCT-5") + account_holder("ACCT-5", "Bea R. Holder", "p-2")
    mismatches = checks_of(run_crosschecks(facts, None, people()), "payee_account_held_by_other")
    leads = mismatches_to_leads(mismatches)

    assert len(leads) == 1
    lead = leads[0]
    m = mismatches[0]
    assert lead.pattern == "crosscheck:payee_account_held_by_other"
    assert lead.candidate_person_ids == m.persons
    assert lead.strength == m.severity_hint
    assert lead.summary == m.description
    assert lead.innocent_checks == m.innocent_checks
    assert lead.entry_ids == ["E5"]
    assert set(lead.proving_document_kinds) == {"payslip", "personnel_file", "account_holder"}
    assert lead.lead_id.startswith("crosscheck:payee_account_held_by_other")
    assert mismatches_to_leads(mismatches)[0].lead_id == lead.lead_id
