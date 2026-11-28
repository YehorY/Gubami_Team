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
    e["cut"] = book.sale(date(2025, 3, 29), "Varrow Mining Inc", "9102", 20000.0)
    e["credit"] = book.credit(date(2025, 4, 2), "Varrow Mining Inc", 20000.0)
    e["ret_sale"] = book.sale(date(2025, 3, 27), "Zorrel Metals Ltd", "9105", 15000.0)
    e["ret_credit"] = book.credit(date(2025, 4, 3), "Zorrel Metals Ltd", 15000.0)
    e["asset_bill"] = book.invoice(date(2025, 6, 28), "Brightmop Cleaning Co", 1800.0, "equip")
    e["machine"] = book.invoice(date(2025, 6, 20), "Corvane Machine Works", 52000.0, "equip")
    e["approved_bill"] = book.invoice(date(2025, 6, 27), "Elsby Facilities LLC", 2500.0, "equip")
    e["wo"] = book.multi(date(2025, 9, 30), "Stock", "WO-1", "Scrapped stock SITE-04",
                         [("loss", 7000.0, 0), ("stock", 0, 7000.0)], preparer="p-212")
    e["wo_counted"] = book.multi(date(2025, 9, 30), "Stock", "WO-2", "Count adjustment SITE-05",
                                 [("loss", 900.0, 0), ("stock", 0, 900.0)], preparer="p-213")
    return book, e


def facts_for(e):
    out = [
        # late sale: dispatch after the quarter end; the change history shows who changed the entry
        F("d1", "sales_order", "field", "Customer invoice", entries=[e["late"]], value=e["late"] + "-INV"),
        F("d2", "delivery_note", "date", "Shipped on", entries=[e["late_cogs"]], value="2025-04-04", day="2025-04-04",
          cp="DN-71", details={}),
        F("d2", "delivery_note", "field", "Journal entry", entries=[e["late_cogs"]], value=e["late"]),
        F("d3", "entry_change_history", "changed_by", "Changed by", entries=[e["late"]], pid="p-204",
          name="Lea E. Quell", cp=e["late"], value="posting_date", day="2025-04-05"),
        F("d3b", "journal_voucher", "prepared_by", "Prepared by", entries=[e["late"]], pid="p-210",
          name="Ned G. Ledger"),
        # on-time sale: shipped in the period
        F("d4", "dispatch_record", "date", "Shipped on", entries=[e["ontime"]], value="2025-03-28", day="2025-03-28"),
        # credit after the period end with a reason but no return document
        F("d5", "credit_note", "field", "Reason", entries=[e["credit"]], value="price correction"),
        F("d5", "credit_note", "date", "Date", entries=[e["credit"]], value="2025-04-02", day="2025-04-02"),
        F("d5", "credit_note", "field", "Customer invoice", entries=[e["credit"]], value=e["cut"]),
        # credit after the period end with a return document: explained
        F("d6", "credit_note", "field", "Customer invoice", entries=[e["ret_credit"]], value=e["ret_sale"]),
        F("d7", "goods_receipt", "date", "Returned goods received on", entries=[e["ret_credit"]], value="2025-04-03",
          day="2025-04-03"),
        # consumables on an asset account, no capital approval
        F("d8", "supplier_invoice", "line", "Description", entries=[e["asset_bill"]], value="Cleaning hours",
          details={"Description": "Cleaning hours", "Quantity": "30 hour", "Amount": "1800.00"}),
        # a machine on an asset account: fine
        F("d9", "supplier_invoice", "line", "Description", entries=[e["machine"]], value="Vacuum test rig",
          details={"Description": "Vacuum test rig", "Quantity": "1 each", "Amount": "52000.00"}),
        # services on an asset account with a capital approval held: explained
        F("d10", "supplier_invoice", "line", "Description", entries=[e["approved_bill"]], value="Repair labour",
          details={"Description": "Repair labour", "Amount": "2500.00"}),
        F("d11", "board_resolution", "field", "Subject", entries=[e["approved_bill"]],
          value="Capital expenditure approval for site refurbishment"),
        # write-off with only a journal voucher; another with a count sheet
        F("d12", "journal_voucher", "field", "Purpose", entries=[e["wo"]], value="Scrapped stock SITE-04"),
        F("d13", "journal_voucher", "field", "Purpose", entries=[e["wo_counted"]], value="Count adjustment"),
        F("d14", "stock_count_sheet", "counted_by", "Counted by", entries=[e["wo_counted"]], pid="p-213",
          name="Rex J. Count"),
        F("d14", "stock_count_sheet", "date", "Counted on", entries=[e["wo_counted"]], value="2025-09-30",
          day="2025-09-30"),
    ]
    return out


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    book, e = scenario()
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        run = run_crosschecks_report(facts_for(e), db, PeopleGraph.load(db))
    return run, e


def of(run, check):
    return [m for m in run.mismatches if m.check == check]


def test_registered():
    assert set(CHECKS) <= set(REGISTRY)


def test_revenue_booked_before_delivery(result):
    run, e = result
    (m,) = of(run, "revenue_before_delivery")
    assert m.entry_ids == [e["late"]]
    assert m.persons == ["p-204"]               # changed the entry per the change history
    assert "p-210" not in m.persons             # the voucher's preparer is not a candidate by itself
    assert "2025-04-04" in m.description and "2025-03-31" in m.description
    assert m.severity_components["contradiction"] > 0


def test_credit_after_period_without_return_document(result):
    run, e = result
    found = of(run, "credit_after_period_no_return")
    assert [m.entry_ids for m in found] == [[e["credit"], e["cut"]]]
    assert found[0].persons == []


def test_costs_booked_as_asset_without_capital_approval(result):
    run, e = result
    found = of(run, "costs_booked_as_asset")
    assert [m.entry_ids for m in found] == [[e["asset_bill"]]]
    assert "Cleaning hours" in found[0].description


def test_writeoff_without_count_or_approval(result):
    run, e = result
    found = of(run, "writeoff_without_count")
    assert [m.entry_ids for m in found] == [[e["wo"]]]


def test_without_a_ledger_the_checks_are_skipped():
    run = run_crosschecks_report([F("d1", "credit_note", "date", "Date", entries=["X"], value="2025-01-01",
                                    day="2025-01-01")], None, None)
    assert all(name in run.skipped for name in CHECKS)
