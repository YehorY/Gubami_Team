"""Finders for schemes in which nobody takes money: the books are made to look better.

Every company, person and number here is invented (tests/statement_case.py).
"""

from datetime import date, timedelta

import pytest

import minicase
import statement_case as sc
from auditclue.leads import FINDERS
from auditclue.leads import books
from auditclue.leads import costs_as_assets, manual_topside, period_shift, self_funded_customer, writeoffs
from auditclue.people import PeopleGraph


def run_finder(tmp_path_factory, module, sql):
    with minicase.session(tmp_path_factory, *sql) as db:
        leads, notes = module.find(db, PeopleGraph.load(db))
        return leads, notes


def with_party(leads, name):
    return [lead for lead in leads if any(name in c for c in lead.counterparties)]


# ---------------------------------------------------------------- period_shift


def quarter_ends(d0: date) -> list[date]:
    ends = []
    for k in (3, 6, 9, 12):
        m = d0.month - 1 + k
        first_next = date(d0.year + m // 12, m % 12 + 1, 1)
        ends.append(first_next - timedelta(days=1))
    return ends


def period_book(d0: date, *, planted=True, year_end_pair=False, month_end=False, push_all=False, bunch=False):
    """Background sales for five customers, genuine returns at one customer, in-period corrections at
    another; optionally a quarter-end shift at Tamber Rigs (rep 9104), a fiscal-year-end shift at two
    customers of rep 9105, a month-end shift at Yelland (rep 9103), an end-of-quarter bunching of rep
    9102's invoices, or a company-wide end-of-year push."""
    book = sc.Book(d0)
    book.opening()
    book.background_sales(["Tamber Rigs Co", "Ulvane Drilling Ltd", "Varrow Mining Inc", "Wexmoor Quarry LLC",
                           "Zorrel Metals Ltd"], ["9104", "9101", "9102", "9105", "9105"], returns=0.0)
    # genuine returns at Ulvane all year round, 5-25 days after the sale
    book.background_sales(["Ulvane Drilling Ltd"], ["9101"], per_week=1, returns=0.35, lo=3000, hi=9000)
    # in-period corrections at Varrow: billed on the 10th, credited on the 12th of the same month
    for k in range(5):
        d = date(d0.year + (d0.month - 1 + k) // 12, (d0.month - 1 + k) % 12 + 1, 10)
        s = book.sale(d, "Varrow Mining Inc", "9102", 45000.0)
        book.credit(d + timedelta(days=2), "Varrow Mining Inc", 45000.0, ref=s)
    planted_ids = []
    if planted:
        for end in quarter_ends(d0)[:3]:
            s = book.sale(end - timedelta(days=1), "Tamber Rigs Co", "9104", 61000.0 + end.month)
            c = book.credit(end + timedelta(days=3), "Tamber Rigs Co", 61000.0 + end.month)
            planted_ids += [s, c]
    year_ids = []
    if year_end_pair:
        end = quarter_ends(d0)[3]
        for cust in ("Wexmoor Quarry LLC", "Zorrel Metals Ltd"):
            s = book.sale(end - timedelta(days=1), cust, "9105", 52000.0)
            c = book.credit(end + timedelta(days=2), cust, 52000.0)
            year_ids += [s, c]
    month_ids = []
    if month_end:
        for k in (1, 4, 7, 10):  # month-ends that are not quarter-ends
            m = d0.month - 1 + k + 1
            end = date(d0.year + m // 12, m % 12 + 1, 1) - timedelta(days=1)
            s = book.sale(end, "Yelland Ores Co", "9103", 33000.0 + k)
            c = book.credit(end + timedelta(days=2), "Yelland Ores Co", 33000.0 + k)
            month_ids += [s, c]
    bunch_ids = []
    if bunch:
        end = quarter_ends(d0)[2]
        for k in range(16):
            bunch_ids.append(book.sale(end - timedelta(days=k % 4), ("Varrow Mining Inc", "Yelland Ores Co")[k % 2],
                                       "9102", 15000.0 + 10 * k))
    if push_all:
        end = quarter_ends(d0)[1]
        for rep, cust in (("9101", "Ulvane Drilling Ltd"), ("9102", "Varrow Mining Inc"),
                          ("9104", "Tamber Rigs Co"), ("9105", "Wexmoor Quarry LLC")):
            for k in range(16):
                book.sale(end - timedelta(days=k % 4), cust, rep, 15000.0 + 10 * k)
    return book, planted_ids, year_ids, month_ids, bunch_ids


@pytest.fixture(scope="module")
def december(tmp_path_factory):
    book, planted, *_ = period_book(date(2025, 1, 1))
    leads, notes = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    return leads, notes, planted


def test_registered():
    assert {"period_shift", "costs_as_assets"} <= set(FINDERS)


def test_quarter_end_shift_is_found(december):
    leads, _, planted = december
    (lead,) = with_party([lead for lead in leads if "cutoff_reversal" in lead.tags], "Tamber Rigs Co")
    assert sorted(lead.entry_ids) == sorted(planted)
    assert lead.request_entry_id in planted[0::2]  # a sale entry, not the credit
    assert lead.strength > 0.5
    assert lead.candidate_person_ids == ["p-204"]  # tied by the rep number in the memo
    assert "2025-Q1" in lead.summary
    assert lead.proving_document_kinds and lead.innocent_checks


def test_genuine_returns_and_in_period_corrections_are_not_leads(december):
    leads, _, _ = december
    assert all(lead.strength <= 0.3 for lead in with_party(leads, "Ulvane Drilling Ltd"))
    assert with_party(leads, "Varrow Mining Inc") == []


def test_no_lead_without_planted_shift(tmp_path_factory):
    book, *_ = period_book(date(2025, 1, 1), planted=False)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if lead.strength > 0.3] == []


def test_fiscal_year_ending_june(tmp_path_factory):
    """Fiscal year July-June (from the opening entry): quarters and the year end follow it."""
    book, planted, year_ids, _, _ = period_book(date(2024, 7, 1), year_end_pair=True)
    sql = sc.setup_sql() + book.sql()
    leads, _ = run_finder(tmp_path_factory, period_shift, sql)
    (tamber,) = with_party([lead for lead in leads if "cutoff_reversal" in lead.tags], "Tamber Rigs Co")
    assert sorted(tamber.entry_ids) == sorted(planted)
    assert "FY2025-Q1" in tamber.summary
    owner = [lead for lead in leads if "p-205" in lead.candidate_person_ids and "cutoff_reversal" in lead.tags
             and not lead.counterparties]
    assert owner and set(year_ids) <= set(owner[0].entry_ids)
    assert "FY2025" in owner[0].summary
    with minicase.session(tmp_path_factory, *sql) as db:
        cal = books.fiscal_calendar(db)
        assert cal.fy_start_month == 7
        assert [p.label for p in cal.periods("quarter")][:2] == ["FY2025-Q1", "FY2025-Q2"]


def test_month_end_shift(tmp_path_factory):
    book, _, _, month_ids, _ = period_book(date(2025, 1, 1), planted=False, month_end=True)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    (lead,) = with_party([lead for lead in leads if "cutoff_reversal" in lead.tags], "Yelland Ores Co")
    assert sorted(lead.entry_ids) == sorted(month_ids)
    assert lead.strength > 0.5


def test_end_of_period_bunching_by_one_owner(tmp_path_factory):
    book, _, _, _, bunch_ids = period_book(date(2025, 1, 1), planted=False, bunch=True)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    share = [lead for lead in leads if "end_of_period_share" in lead.tags and lead.strength > 0.3]
    assert len(share) == 1 and share[0].candidate_person_ids == ["p-202"]
    assert set(bunch_ids) <= set(share[0].entry_ids)


def test_company_wide_push_is_not_one_owner(tmp_path_factory):
    book, *_ = period_book(date(2025, 1, 1), planted=False, push_all=True)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if "end_of_period_share" in lead.tags and lead.strength > 0.3] == []


def test_missing_customers_and_chart_types_still_work_with_notes(tmp_path_factory):
    book, planted, *_ = period_book(date(2025, 1, 1))
    leads, notes = run_finder(tmp_path_factory, period_shift, sc.setup_sql(chart="none", customers=None) + book.sql())
    (lead,) = [lead for lead in leads if set(planted) <= set(lead.entry_ids)]
    assert lead.strength > 0.5
    assert any("opening entry" in n for n in notes)
    assert any("customer" in n for n in notes)


def test_missing_ledger_lines_column_is_a_note_not_a_crash(tmp_path_factory):
    book, *_ = period_book(date(2025, 1, 1))
    sql = sc.setup_sql() + book.sql() + ["ALTER TABLE ledger_lines DROP COLUMN credit"]
    leads, notes = run_finder(tmp_path_factory, period_shift, sql)
    assert leads == [] and any("credit" in n for n in notes)


# ---------------------------------------------------------------- costs_as_assets


def cost_book(d0=date(2025, 1, 1), *, planted=True, reclass=True):
    book = sc.Book(d0)
    book.opening()
    book.background_costs()
    # a goods supplier whose purchases are split between stock and consumables all year: normal
    for k in range(12):
        book.invoice(d0 + timedelta(days=15 + 30 * k), "Farrow Holdings Inc", 2500.0 + 37 * k,
                     ("stock", "upkeep")[k % 2])
    ids = []
    if planted:
        for end in quarter_ends(d0)[1:3]:
            ids.append(book.invoice(end - timedelta(days=1), "Brightmop Cleaning Co", 1234.5 + end.month, "equip"))
    rc = None
    if reclass:
        end = quarter_ends(d0)[3]
        rc = book.multi(end, "General", "JV-77", "Reclassification per review",
                        [("equip", 9100.0, 0), ("upkeep", 0, 9100.0)], preparer="p-210", approver="p-220")
    return book, ids, rc


@pytest.fixture(scope="module")
def costs(tmp_path_factory):
    book, ids, rc = cost_book()
    leads, notes = run_finder(tmp_path_factory, costs_as_assets, sc.setup_sql() + book.sql())
    return leads, notes, ids, rc


def test_expense_supplier_booked_to_asset_is_found(costs):
    leads, _, ids, _ = costs
    (lead,) = with_party(leads, "Brightmop Cleaning Co")
    assert sorted(lead.entry_ids) == sorted(ids)
    assert lead.strength > 0.5
    assert "C400" in lead.summary


def test_reclass_from_expense_to_asset_at_period_end_is_found(costs):
    leads, _, _, rc = costs
    found = [lead for lead in leads if rc in lead.entry_ids]
    assert len(found) == 1 and found[0].strength > 0.3
    assert "reclass" in found[0].tags


def test_capital_supplier_and_mixed_goods_supplier_are_not_leads(costs):
    leads, _, _, _ = costs
    assert with_party(leads, "Corvane Machine Works") == []
    assert all(lead.strength <= 0.3 for lead in with_party(leads, "Farrow Holdings Inc"))
    assert with_party(leads, "Dellow Parts Ltd") == []


def test_costs_clean_book_has_no_strong_lead(tmp_path_factory):
    book, _, _ = cost_book(planted=False, reclass=False)
    leads, _ = run_finder(tmp_path_factory, costs_as_assets, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if lead.strength > 0.3] == []


def test_costs_without_suppliers_table_uses_memo_family(tmp_path_factory):
    book, ids, _ = cost_book()
    leads, notes = run_finder(tmp_path_factory, costs_as_assets, sc.setup_sql(suppliers=[]) + book.sql())
    found = [lead for lead in leads if set(ids) <= set(lead.entry_ids)]
    assert found and found[0].strength > 0.5
    assert any("supplier" in n for n in notes)


def test_account_types_from_chart_column_and_opening_entry(tmp_path_factory):
    book, _, _ = cost_book()
    for chart, method in (("types", "chart_type"), ("plain", "opening_entry"), ("none", "opening_entry")):
        with minicase.session(tmp_path_factory, *(sc.setup_sql(chart=chart) + book.sql())) as db:
            types = books.account_types(db)
            assert types.method == method
            assert types.types[sc.ACC["equip"]] == "asset"
            assert types.types[sc.ACC["ap"]] in ("liability", "equity")
            assert types.types[sc.ACC["upkeep"]] == "expense"
            assert sc.ACC["cash"] not in types.of("revenue")


# ---------------------------------------------------------------- writeoffs


def writeoff_book(d0=date(2025, 1, 1), *, planted=True):
    """Sales with cost-of-sales relief, quarterly count adjustments at four sites spread evenly (routine);
    optionally a receivable written off and then paid by the customer, and one site scrapped monthly."""
    book = sc.Book(d0)
    book.opening()
    for k in range(120):
        d = d0 + timedelta(days=3 * k + 1)
        cust = ("Ulvane Drilling Ltd", "Varrow Mining Inc", "Zorrel Metals Ltd")[k % 3]
        amount = round(3000 + book.r() * 4000, 2)
        book.sale(d, cust, "9101", amount)
        book.multi(d, "Stock", f"DN-{k}", f"Cost of sales for delivery DN-{k}",
                   [("cogs", round(amount * 0.6, 2), 0), ("stock", 0, round(amount * 0.6, 2))], preparer="")
        if k % 4 == 0:
            book.multi(d + timedelta(days=20), "Receipts", f"RC-{k}", f"Deposit - {cust}",
                       [("cash", amount, 0), ("ar", 0, amount)])
    routine = []
    for q, end in enumerate(quarter_ends(d0)):
        for site in range(1, 5):
            v = round((book.r() - 0.5) * 400, 2)
            lines = [("loss", v, 0), ("stock", 0, v)] if v > 0 else [("stock", -v, 0), ("loss", 0, -v)]
            routine.append(book.multi(end, "Stock", f"SC-Q{q + 1}-S{site}",
                                      f"Stock count adjustment SC-Q{q + 1}-SITE-0{site}", lines,
                                      preparer=("p-212", "p-213")[site % 2]))
    ar_ids, site_ids = [], []
    if planted:
        w = book.multi(d0 + timedelta(days=200), "General", "WO-1", "Balance written off - Zorrel Metals Ltd",
                       [("baddebt", 18500.0, 0), ("ar", 0, 18500.0)], preparer="p-210", approver="p-220")
        r = book.multi(d0 + timedelta(days=235), "Receipts", "RC-X", "Deposit - Zorrel Metals Ltd",
                       [("cash", 18500.0, 0), ("ar", 0, 18500.0)])
        ar_ids = [w, r]
        for m in range(10):
            site_ids.append(book.multi(d0 + timedelta(days=20 + 30 * m), "Stock", f"SCR-{m}",
                                       f"Scrapped damaged stock SITE-09 lot {m}",
                                       [("loss", 2800.0 + 31 * m, 0), ("stock", 0, 2800.0 + 31 * m)],
                                       preparer="p-213"))
    return book, routine, ar_ids, site_ids


@pytest.fixture(scope="module")
def writeoffs_result(tmp_path_factory):
    book, routine, ar_ids, site_ids = writeoff_book()
    leads, notes = run_finder(tmp_path_factory, writeoffs, sc.setup_sql() + book.sql())
    return leads, notes, routine, ar_ids, site_ids


def test_receivable_written_off_then_paid_is_found(writeoffs_result):
    leads, _, _, ar_ids, _ = writeoffs_result
    found = [lead for lead in leads if ar_ids[0] in lead.entry_ids]
    assert len(found) == 1
    assert found[0].request_entry_id == ar_ids[0] and ar_ids[1] in found[0].entry_ids
    assert found[0].strength > 0.5
    assert "Zorrel Metals Ltd" in found[0].summary


def test_one_site_scrapped_far_more_than_its_peers_is_found(writeoffs_result):
    leads, _, _, _, site_ids = writeoffs_result
    found = [lead for lead in leads if set(site_ids) <= set(lead.entry_ids)]
    assert found and found[0].strength > 0.4
    assert "SITE-09" in found[0].summary


def test_routine_count_adjustments_are_not_leads(tmp_path_factory, writeoffs_result):
    leads, _, routine, _, _ = writeoffs_result
    assert all(lead.strength <= 0.3 for lead in leads if set(lead.entry_ids) <= set(routine))
    book, *_ = writeoff_book(planted=False)
    clean, _ = run_finder(tmp_path_factory, writeoffs, sc.setup_sql() + book.sql())
    assert [lead for lead in clean if lead.strength > 0.3] == []


# ---------------------------------------------------------------- self_funded_customer


def funded_book(d0=date(2025, 1, 1), *, planted=True):
    """Ordinary sales, receipts and supplier payments; optionally three cycles in which a payment to a
    supplier sharing the customer's bank account comes back days later as that customer's receipt."""
    book = sc.Book(d0)
    book.opening()
    for k in range(90):
        d = d0 + timedelta(days=4 * k + 1)
        cust = ("Ulvane Drilling Ltd", "Varrow Mining Inc", "Yelland Ores Co")[k % 3]
        amount = round(2000 + book.r() * 9000, 2)
        book.sale(d, cust, "9101", amount)
        book.multi(d + timedelta(days=25), "Receipts", f"RC-{k}", f"Deposit - {cust}",
                   [("cash", amount, 0), ("ar", 0, amount)])
        sup = ("Elsby Facilities LLC", "Dellow Parts Ltd", "Farrow Holdings Inc")[k % 3]
        pay = round(1000 + book.r() * 9000, 2)
        book.invoice(d, sup, pay, "upkeep")
        book.multi(d + timedelta(days=30), "Payments", f"PY-{k}", f"Payment to {sup}",
                   [("ap", pay, 0), ("cash", 0, pay)], preparer="p-211")
    ids = []
    if planted:
        for k, day in enumerate((60, 150, 240)):
            amount = 30000.0 + 17 * k
            p = book.multi(d0 + timedelta(days=day), "Payments", f"PX-{k}", "Payment to Farrow Holdings Inc advance",
                           [("upkeep", amount, 0), ("cash", 0, amount)], preparer="p-211")
            s = book.sale(d0 + timedelta(days=day - 10), "Yelland Ores Co", "9103", amount)
            r = book.multi(d0 + timedelta(days=day + 5), "Receipts", f"RX-{k}", "Deposit - Yelland Ores Co",
                           [("cash", amount, 0), ("ar", 0, amount)])
            ids += [p, r]
    return book, ids


BANK = [
    "ALTER TABLE customers ADD COLUMN bank_account String",
    "ALTER TABLE suppliers ADD COLUMN bank_account String",
    minicase.update("customers", "bank_account = concat('BK-C-', customer_id)"),
    minicase.update("suppliers", "bank_account = concat('BK-S-', supplier_id)"),
    minicase.update("suppliers", "bank_account = 'BK-C-cust-05'", "supplier_id = 'sup-05'"),
]


def test_customer_funded_by_a_linked_supplier_payment_is_found(tmp_path_factory):
    book, ids = funded_book()
    leads, notes = run_finder(tmp_path_factory, self_funded_customer, sc.setup_sql() + book.sql() + BANK)
    found = [lead for lead in leads if set(ids) <= set(lead.entry_ids)]
    assert len(found) == 1 and found[0].strength > 0.5
    assert "bank_account" in found[0].summary
    assert any("Yelland Ores Co" in c for c in found[0].counterparties)
    assert found[0].request_entry_id in ids[1::2]  # the customer's receipt
    assert [lead for lead in leads if lead is not found[0] and lead.strength > 0.3] == []


def test_no_link_no_lead_and_a_note(tmp_path_factory):
    book, ids = funded_book()
    leads, notes = run_finder(tmp_path_factory, self_funded_customer, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if lead.strength > 0.3 and not set(ids) <= set(lead.entry_ids)] == []
    assert any("shared" in n for n in notes)


def test_clean_book_has_no_funded_customer(tmp_path_factory):
    book, _ = funded_book(planted=False)
    leads, _ = run_finder(tmp_path_factory, self_funded_customer, sc.setup_sql() + book.sql() + BANK)
    assert [lead for lead in leads if lead.strength > 0.3] == []


# ---------------------------------------------------------------- manual_topside


def topside_book(d0=date(2025, 1, 1), *, planted=True):
    """Sub-ledger sales and purchases; a monthly accrual and its reversal by one accountant (routine,
    the same every month); optionally a cost accrual released at three quarter-ends by a colleague who
    never posts such journals otherwise."""
    book = sc.Book(d0)
    book.opening()
    book.background_sales(["Ulvane Drilling Ltd", "Varrow Mining Inc"], ["9101", "9102"], per_week=1)
    book.background_costs()
    for k in range(12):
        m = d0.month - 1 + k + 1
        end = date(d0.year + m // 12, m % 12 + 1, 1) - timedelta(days=1)
        a = book.multi(end, "General", f"JV-A{k}", f"Accrual - upkeep {end:%Y-%m}",
                       [("upkeep", 4000.0 + 10 * k, 0), ("accr", 0, 4000.0 + 10 * k)], preparer="p-210",
                       approver="p-220")
        book.multi(end + timedelta(days=1), "General", f"JV-R{k}", f"Reversal of {a} accrual - upkeep",
                   [("accr", 4000.0 + 10 * k, 0), ("upkeep", 0, 4000.0 + 10 * k)], preparer="p-210",
                   approver="p-220")
        # a routine month-end release the accountant posts every month
        book.multi(end, "General", f"JV-S{k}", "Release of unused accrual",
                   [("accr", 300.0 + k, 0), ("upkeep", 0, 300.0 + k)], preparer="p-210", approver="p-220")
    ids = []
    if planted:
        for end in quarter_ends(d0)[:3]:
            ids.append(book.multi(end - timedelta(days=1), "General", "JV-X", "Adjustment per review",
                                  [("accr", 26000.0 + end.month, 0), ("upkeep", 0, 26000.0 + end.month)],
                                  preparer="p-211", approver="p-220"))
    return book, ids


def test_manual_profit_raising_journals_by_an_unusual_preparer_are_found(tmp_path_factory):
    book, ids = topside_book()
    leads, notes = run_finder(tmp_path_factory, manual_topside, sc.setup_sql() + book.sql())
    found = [lead for lead in leads if set(ids) <= set(lead.entry_ids)]
    assert len(found) == 1 and found[0].strength > 0.5
    assert found[0].candidate_person_ids == []        # the preparer field alone is no candidate
    assert "p-211" in found[0].summary and "preparer: p-211" in found[0].tags
    assert [lead for lead in leads if lead is not found[0] and lead.strength > 0.3] == []


def test_routine_accruals_and_releases_are_not_topside(tmp_path_factory):
    book, _ = topside_book(planted=False)
    leads, _ = run_finder(tmp_path_factory, manual_topside, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if lead.strength > 0.3] == []


def test_stock_count_gains_are_not_reclassifications(tmp_path_factory):
    book, routine, _, _ = writeoff_book(planted=False)
    leads, _ = run_finder(tmp_path_factory, costs_as_assets, sc.setup_sql() + book.sql())
    assert [lead for lead in leads if set(lead.entry_ids) & set(routine)] == []


def test_ratio_not_recomputed_when_period_profit_is_too_small(tmp_path_factory, tmp_path):
    import test_motives as tm
    from auditclue import motives
    tm.write_records(tmp_path, quarter="2025-Q3", cover="6.00", lev="1.50")
    found, _ = motives.load_motives(tmp_path)
    book, _, q4, _ = tm.link_book()
    s = book.sale(date(2025, 9, 29), "Tamber Rigs Co", "9104", 5000.0)  # Q3 profit is this sale alone
    lead = tm.lead_of([s])
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        links, _ = motives.link_leads([lead], found, db)
    assert [k for k in links if k.period == "2025-Q3" and k.kind == "covenant"] == []
    assert "too small" in lead.summary


def test_output_is_capped_with_a_note():
    from auditclue.leads import make_lead
    leads = [make_lead("x", [f"E-{i}"], counterparties=[], candidate_person_ids=[], proving_document_kinds=["k"],
                       strength=i / 100, innocent_checks=["c"], summary="s") for i in range(60)]
    notes: list[str] = []
    kept = books.cap_leads(leads, notes, "x", limit=40)
    assert len(kept) == 40 and kept[0].strength == 0.59
    assert notes and "20 weaker" in notes[0]


# ---------------------------------------------------------------- fix round 1: lags from the data, many customers


def test_shift_with_a_realistic_credit_lag_is_found(tmp_path_factory):
    """Sales 2-14 days before the quarter end, credited 5-19 days after it: the window is not fixed."""
    book, *_ = period_book(date(2025, 1, 1), planted=False)
    ids = []
    for q, end in enumerate(quarter_ends(date(2025, 1, 1))[:3]):
        for k, (before, after) in enumerate(((2, 5), (9, 13), (14, 19))):
            cust = ("Tamber Rigs Co", "Yelland Ores Co")[(q + k) % 2]
            s = book.sale(end - timedelta(days=before), cust, "9104", 30000.0 + 100 * q + k)
            c = book.credit(end + timedelta(days=after), cust, 30000.0 + 100 * q + k)
            ids += [s, c]
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    owner = [lead for lead in leads if lead.candidate_person_ids == ["p-204"] and not lead.counterparties]
    assert owner and owner[0].strength > 0.5
    assert len(set(ids) & set(owner[0].entry_ids)) >= 12


def test_many_customers_with_ordinary_returns_give_no_strong_lead(tmp_path_factory):
    customers = [(f"cust-{i:03d}", f"Quarry Number {i} Co") for i in range(300)]
    book = sc.Book(date(2025, 1, 1))
    book.opening()
    for i, (_, name) in enumerate(customers):
        for k in range(8):
            d = date(2025, 1, 3) + timedelta(days=int(book.r() * 350))
            amount = round(1000 + book.r() * 9000, 2)
            book.sale(d, name, ("9101", "9102", "9103")[i % 3], amount)
            if book.r() < 0.06 * 8 / 2:
                book.credit(d + timedelta(days=4 + int(book.r() * 26)), name, amount)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql(customers=customers) + book.sql())
    assert [lead for lead in leads if lead.strength > 0.3] == []


def test_a_single_crossing_pair_is_weak_however_large(tmp_path_factory):
    book, *_ = period_book(date(2025, 1, 1), planted=False)
    end = quarter_ends(date(2025, 1, 1))[1]
    s = book.sale(end - timedelta(days=1), "Tamber Rigs Co", "9104", 900000.0)
    book.credit(end + timedelta(days=2), "Tamber Rigs Co", 900000.0)
    leads, _ = run_finder(tmp_path_factory, period_shift, sc.setup_sql() + book.sql())
    assert all(lead.strength <= 0.3 for lead in leads if s in lead.entry_ids)


def test_calendar_report_names_the_detected_fiscal_start_and_its_evidence(tmp_path_factory):
    book, *_ = period_book(date(2025, 1, 1))
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        report = books.calendar_report(db)

    assert report["method"] in ("opening_entry", "first_month")
    assert report["evidence"].startswith("fiscal year start")
    assert 1 <= report["fy_start_month"] <= 12 and report["first"] <= report["last"]
