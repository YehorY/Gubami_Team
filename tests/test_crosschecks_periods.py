"""Cross-checks for statement schemes (auditclue/crosschecks/periods.py). Invented names and numbers only."""

import itertools
from datetime import date, timedelta

import pytest

import minicase
import statement_case as sc
from auditclue.crosschecks import REGISTRY, run_crosschecks_report
from auditclue.facts import Fact
from auditclue.people import PeopleGraph

_n = itertools.count()
CHECKS = ("revenue_before_delivery", "credit_after_period_no_return", "costs_booked_as_asset",
          "writeoff_without_count")


def F(doc, doc_kind, kind, label=None, *, entries=(), value=None, day=None, pid=None, name=None, cp=None,
      details=None):
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name, person_id=pid, resolution="id" if pid else None, counterparty=cp, value=value,
                date=day, quote=f"{label}: {name or value}", locator=f"loc {next(_n)}", details=details or {})


def scenario():
    book = sc.Book(date(2025, 1, 1))
    book.opening()
    e = {}
    for k in range(30):  # routine cost-of-sales relief: the stock account's everyday flow
        book.multi(date(2025, 1, 5) + timedelta(days=k), "Stock", f"DN-{k}", f"Cost of sales DN-{k}",
                   [("cogs", 1000.0 + k, 0), ("stock", 0, 1000.0 + k)])
    e["late"] = book.sale(date(2025, 3, 30), "Tamber Rigs Co", "9104", 40000.0)
    e["late_cogs"] = book.multi(date(2025, 3, 30), "Stock", "DN-71", "Cost of sales DN-71",
                                [("cogs", 24000.0, 0), ("stock", 0, 24000.0)])
    e["ontime"] = book.sale(date(2025, 3, 28), "Ulvane Drilling Ltd", "9101", 30000.0)
    e["reqdate"] = book.sale(date(2025, 3, 21), "Ulvane Drilling Ltd", "9101", 31000.0)
    e["pod"] = book.sale(date(2025, 3, 27), "Ulvane Drilling Ltd", "9101", 32000.0)
    e["partial"] = book.sale(date(2025, 3, 20), "Yelland Ores Co", "9103", 40000.0)
    e["valid"] = book.sale(date(2025, 6, 27), "Wexmoor Quarry LLC", "9105", 21000.0)
    e["expired"] = book.sale(date(2025, 6, 26), "Wexmoor Quarry LLC", "9105", 22000.0)
    e["midq"] = book.sale(date(2025, 2, 20), "Zorrel Metals Ltd", "9105", 23000.0)
    e["asked"] = book.sale(date(2025, 9, 29), "Tamber Rigs Co", "9104", 24000.0)
    e["cut"] = book.sale(date(2025, 3, 29), "Varrow Mining Inc", "9102", 20000.0)
    e["credit"] = book.credit(date(2025, 4, 2), "Varrow Mining Inc", 20000.0)
    e["rs_sale"] = book.sale(date(2025, 3, 26), "Varrow Mining Inc", "9102", 18000.0)
    e["rs_credit"] = book.multi(date(2025, 4, 4), "Sales", "CN-RS", "Varrow Mining Inc credit note CN-RS",
                                [("rev", 18000.0, 0), ("ar", 0, 18000.0), ("stock", 11000.0, 0), ("cogs", 0, 11000.0)])
    e["ret_sale"] = book.sale(date(2025, 3, 27), "Zorrel Metals Ltd", "9105", 15000.0)
    e["ret_credit"] = book.credit(date(2025, 4, 3), "Zorrel Metals Ltd", 15000.0)
    e["inq_sale"] = book.sale(date(2025, 2, 3), "Zorrel Metals Ltd", "9105", 50000.0)
    e["inq_credit"] = book.credit(date(2025, 2, 20), "Zorrel Metals Ltd", 50000.0)
    e["asset_bill"] = book.invoice(date(2025, 6, 28), "Brightmop Cleaning Co", 1800.0, "equip")
    e["machine"] = book.invoice(date(2025, 6, 20), "Corvane Machine Works", 52000.0, "equip")
    e["approved_bill"] = book.invoice(date(2025, 6, 27), "Elsby Facilities LLC", 2500.0, "equip")
    e["install"] = book.invoice(date(2025, 6, 26), "Elsby Facilities LLC", 4100.0, "equip")
    e["spares"] = book.invoice(date(2025, 6, 25), "Dellow Parts Ltd", 3300.0, "stock")
    e["wo"] = book.multi(date(2025, 9, 30), "Stock", "WO-1", "Scrapped stock BAY-4",
                         [("loss", 7000.0, 0), ("stock", 0, 7000.0)], preparer="p-212")
    e["wo_counted"] = book.multi(date(2025, 9, 30), "Stock", "WO-2", "Count adjustment BAY-5",
                                 [("loss", 900.0, 0), ("stock", 0, 900.0)], preparer="p-213")
    e["wo_approved"] = book.multi(date(2025, 9, 30), "Stock", "WO-3", "Scrapped stock BAY-6",
                                  [("loss", 650.0, 0), ("stock", 0, 650.0)], preparer="p-213")
    e["net_receipt"] = book.multi(date(2025, 5, 5), "Receipts", "RC-9", "Deposit - Tamber Rigs Co",
                                  [("cash", 9975.0, 0), ("upkeep", 25.0, 0), ("ar", 0, 10000.0)])
    e["far_sale"] = book.sale(date(2025, 1, 10), "Varrow Mining Inc", "9102", 17000.0)
    e["far_credit"] = book.credit(date(2025, 9, 1), "Varrow Mining Inc", 17000.0)
    e["ar_bill"] = book.invoice(date(2025, 6, 24), "Brightmop Cleaning Co", 1700.0, "ar")
    e["cash_bill"] = book.invoice(date(2025, 6, 23), "Brightmop Cleaning Co", 1600.0, "cash")
    e["mixed"] = book.invoice(date(2025, 6, 22), "Corvane Machine Works", 9000.0, "equip")
    return book, e


def ship(doc, entry, day, label="Shipped on", **kw):
    return F(doc, "dispatch_record", "date", label, entries=[entry], value=day, day=day, **kw)


def facts_for(e):
    contract = {"Reference": "CT-1", "Contract type": "advance_billing", "Term start": "2025-01-01",
                "Term end": "2025-12-31"}
    old = {"Reference": "CT-0", "Contract type": "advance_billing", "Term start": "2023-01-01",
           "Term end": "2024-01-01"}
    return [
        # late sale: its delivery note (requested for the cost entry) names the sale and ships after the quarter
        F("d1", "sales_order", "overridden_by", "Billing release overridden by", entries=[e["late"]], pid="p-210",
          name="Ned G. Ledger"),
        ship("d2", e["late_cogs"], "2025-04-04"),
        F("d2", "delivery_note", "field", "Journal entry", entries=[e["late_cogs"]], value=e["late"]),
        F("d3", "entry_change_history", "changed_by", "Changed by", entries=[e["late"]], pid="p-211",
          name="Ola H. Ledger", cp=e["late"], value="release_hold", day="2025-03-30"),
        F("d3b", "journal_voucher", "prepared_by", "Prepared by", entries=[e["late"]], pid="p-220",
          name="Sam K. Chief"),
        ship("d4", e["ontime"], "2025-03-28"),
        # a requested date and a delivered-to-customer date after the end do not count
        ship("d5", e["reqdate"], "2025-03-21"),
        F("d5", "sales_order", "date", "Requested delivery date", entries=[e["reqdate"]], value="2025-04-15",
          day="2025-04-15"),
        ship("d6", e["pod"], "2025-03-28"),
        F("d6", "delivery_note", "date", "Delivered on", entries=[e["pod"]], value="2025-04-02", day="2025-04-02"),
        # two dispatch rows, one inside and one after the quarter
        F("d7", "dispatch_record", "line", "Delivery note", entries=[e["partial"]], value="DN-1",
          details={"Delivery note": "DN-1", "Shipped on": "2025-03-21"}),
        F("d7", "dispatch_record", "line", "Delivery note", entries=[e["partial"]], value="DN-2",
          details={"Delivery note": "DN-2", "Shipped on": "2025-04-04"}),
        # advance billing: valid contract explains, expired one is reported
        ship("d8", e["valid"], "2025-07-10"),
        F("d8c", "contract_file", "line", "Reference", entries=[e["valid"]], value="CT-1", details=contract),
        ship("d9", e["expired"], "2025-07-11"),
        F("d9c", "contract_file", "line", "Reference", entries=[e["expired"]], value="CT-0", details=old),
        F("d9o", "sales_order", "overridden_by", "Billing release overridden by", entries=[e["expired"]],
          pid="p-211", name="Ola H. Ledger"),
        # month end inside a quarter
        ship("d10", e["midq"], "2025-03-03"),
        # the rep's own written request about this invoice
        ship("d11", e["asked"], "2025-10-06"),
        F("d11m", "entry_correspondence", "sent_message", "From", entries=[e["asked"]], pid="p-204",
          name="Lea E. Quell", value=f"Invoice {e['asked']}",
          details={"Body": f"Please release {e['asked']} today so it counts this quarter; it ships in October."}),
        # credits
        F("c1", "credit_note", "field", "Reason", entries=[e["credit"]], value="price correction"),
        F("c1", "credit_note", "field", "Customer invoice", entries=[e["credit"]], value=e["cut"]),
        F("c2", "credit_note", "field", "Customer invoice", entries=[e["rs_credit"]], value=e["rs_sale"]),
        F("c3", "credit_note", "field", "Customer invoice", entries=[e["ret_credit"]], value=e["ret_sale"]),
        F("c4", "goods_receipt", "date", "Returned goods received on", entries=[e["ret_credit"]], value="2025-04-03",
          day="2025-04-03"),
        F("c5", "credit_note", "field", "Customer invoice", entries=[e["inq_credit"]], value=e["inq_sale"]),
        # invoices on asset accounts
        F("i1", "supplier_invoice", "line", "Description", entries=[e["asset_bill"]], value="Cleaning hours",
          details={"Description": "Cleaning hours", "Quantity": "30 hour", "Amount": "1800.00"}),
        F("i2", "supplier_invoice", "line", "Description", entries=[e["machine"]], value="Vacuum test rig",
          details={"Description": "Vacuum test rig", "Quantity": "1 each", "Amount": "52000.00"}),
        F("i3", "supplier_invoice", "line", "Description", entries=[e["approved_bill"]], value="Repair labour",
          details={"Description": "Repair labour", "Amount": "2500.00"}),
        F("i4", "board_resolution", "field", "Subject", entries=[e["approved_bill"]],
          value="Capital expenditure approval for site refurbishment"),
        F("i5", "supplier_invoice", "line", "Description", entries=[e["install"]],
          value="Installation and commissioning service, press line 2",
          details={"Description": "Installation and commissioning service, press line 2"}),
        F("i6", "supplier_invoice", "line", "Description", entries=[e["spares"]], value="Maintenance spares kit",
          details={"Description": "Maintenance spares kit"}),
        # write-offs
        F("w1", "journal_voucher", "field", "Purpose", entries=[e["wo"]], value="Scrapped stock BAY-4"),
        F("w2", "journal_voucher", "field", "Purpose", entries=[e["wo_counted"]], value="Count adjustment"),
        F("w3", "stock_count_sheet", "counted_by", "Counted by", entries=[e["wo_counted"]], pid="p-213",
          name="Rex J. Count"),
        F("w4", "journal_voucher", "approved_by", "Approved by", entries=[e["wo_approved"]], pid="p-220",
          name="Sam K. Chief"),
        F("w5", "journal_voucher", "field", "Purpose", entries=[e["net_receipt"]], value="Customer receipt"),
        # mutation guards: a credit long after its sale, running costs on cash/receivables, one line of several
        F("c6", "credit_note", "field", "Customer invoice", entries=[e["far_credit"]], value=e["far_sale"]),
        F("i7", "supplier_invoice", "line", "Description", entries=[e["ar_bill"]], value="Cleaning hours",
          details={"Description": "Cleaning hours"}),
        F("i8", "supplier_invoice", "line", "Description", entries=[e["cash_bill"]], value="Cleaning hours",
          details={"Description": "Cleaning hours"}),
        F("i9", "supplier_invoice", "line", "Description", entries=[e["mixed"]], value="Cleaning hours",
          details={"Description": "Cleaning hours"}, ),
        F("i9", "supplier_invoice", "line", "Description", entries=[e["mixed"]], value="Vacuum test rig",
          details={"Description": "Vacuum test rig"}),
    ]


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    book, e = scenario()
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        run = run_crosschecks_report(facts_for(e), db, PeopleGraph.load(db))
    return run, e


def of(run, check):
    return [m for m in run.mismatches if m.check == check]


def flagged(run, check):
    return {e for m in of(run, check) for e in m.entry_ids[:1]}


def test_registered():
    assert set(CHECKS) <= set(REGISTRY)


def test_revenue_booked_before_shipment(result):
    run, e = result
    (m,) = [m for m in of(run, "revenue_before_delivery") if m.entry_ids == [e["late"]]]
    assert "2025-04-04" in m.description and "2025-03-31" in m.description
    assert m.severity_components["contradiction"] == pytest.approx(0.7)
    # task 26: nobody asked in writing, so the person who overrode the billing release is the candidate (own act);
    # the one who changed the hold flag and the voucher's preparer stay context
    assert m.persons == ["p-210"] and m.person_roles == {"p-210": ["overrode the release"]}
    assert "p-211" in m.context_persons and "p-210" not in m.context_persons
    assert "p-220" not in m.persons and "No written request" in m.description


def test_only_actual_shipment_dates_count(result):
    run, e = result
    assert {e["ontime"], e["reqdate"], e["pod"], e["valid"]}.isdisjoint(flagged(run, "revenue_before_delivery"))


def test_partial_shipment_is_weighted_by_the_late_share(result):
    run, e = result
    (m,) = [m for m in of(run, "revenue_before_delivery") if m.entry_ids == [e["partial"]]]
    assert m.severity_components["contradiction"] == pytest.approx(0.35)
    assert "partial" in m.description


def test_expired_advance_billing_contract_is_reported_with_the_releaser_as_context(result):
    run, e = result
    (m,) = [m for m in of(run, "revenue_before_delivery") if m.entry_ids == [e["expired"]]]
    assert "outside the contract term" in m.description
    assert m.persons == ["p-211"]  # task 26: they overrode the billing release and nobody asked in writing


def test_month_end_inside_a_quarter_weighs_less(result):
    run, e = result
    (m,) = [m for m in of(run, "revenue_before_delivery") if m.entry_ids == [e["midq"]]]
    assert 0 < m.severity_components["contradiction"] < 0.7


def test_the_person_who_asked_in_writing_is_the_candidate(result):
    run, e = result
    (m,) = [m for m in of(run, "revenue_before_delivery") if m.entry_ids == [e["asked"]]]
    assert m.person_roles == {"p-204": ["instructed"]}


def test_credit_after_period_is_unresolved_not_a_contradiction(result):
    run, e = result
    found = of(run, "credit_after_period_no_return")
    assert [m.entry_ids for m in found] == [[e["credit"], e["cut"]]]
    m = found[0]
    assert m.severity_components["contradiction"] == 0 and m.severity_hint <= 0.3
    assert "not held" in m.severity_components["unresolved"]
    assert m.severity_components["request_entry_id"] == e["credit"]
    assert m.persons == []


def test_restocked_credit_returned_goods_and_in_quarter_credit_are_not_reported(result):
    run, e = result
    assert {e["rs_credit"], e["ret_credit"], e["inq_credit"]}.isdisjoint(flagged(run, "credit_after_period_no_return"))


def test_costs_booked_as_asset_is_unresolved(result):
    run, e = result
    found = of(run, "costs_booked_as_asset")
    assert [m.entry_ids for m in found] == [[e["asset_bill"]]]
    m = found[0]
    assert "Cleaning hours" in m.description
    assert m.severity_components["contradiction"] == 0 and m.severity_hint <= 0.3
    assert m.severity_components["request_entry_id"] == e["asset_bill"]


def test_writeoff_without_count_is_unresolved_and_counts_the_expense_leg(result):
    run, e = result
    found = of(run, "writeoff_without_count")
    assert [m.entry_ids for m in found] == [[e["wo"]]]   # counted, approved and a receipt net of charges are not
    assert found[0].severity_hint <= 0.3 and "7,000.00" in found[0].description


def test_without_a_ledger_the_checks_are_skipped():
    run = run_crosschecks_report([F("d1", "credit_note", "date", "Date", entries=["X"], value="2025-01-01",
                                    day="2025-01-01")], None, None)
    assert all(name in run.skipped for name in CHECKS)


def test_guards_credit_horizon_cash_and_receivables_and_mixed_invoices(result):
    run, e = result
    assert e["far_credit"] not in flagged(run, "credit_after_period_no_return")
    assert {e["ar_bill"], e["cash_bill"], e["mixed"]}.isdisjoint(flagged(run, "costs_booked_as_asset"))
