import pytest

import minicase
from minicase import update
from auditclue.leads import FINDERS, Finder, counterparty_matches, coverage, run_all
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PROVING_KINDS = {
    "purchase_order", "supplier_invoice", "goods_receipt", "ap_voucher", "payment_instruction",
    "payment_confirmation", "bank_statement", "vendor_master", "vendor_change_history", "registry_extract",
    "account_holder", "payee_setup", "supplier_contract_file", "entry_correspondence", "entry_change_history",
}
PAYMENTS = "source = 'Cash Disbursements'"
ORIGINAL = {"fast_payment", "duplicate_payment", "split_under_limit"}


def run(tmp_path_factory, *mutations):
    """(leads, skipped, coverage) on the mini case, optionally after mutations in a scratch database."""
    with minicase.session(tmp_path_factory, *mutations) as db:
        leads, skipped = run_all(db, PeopleGraph.load(db))
        return leads, skipped, coverage(db)


def both_tables(assignment, where="1"):
    return [update("entries", assignment, where), update("ledger_lines", assignment, where)]


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    with minicase.session(tmp_path_factory) as db:
        leads, skipped = run_all(db, PeopleGraph.load(db))
        return (leads, skipped), counterparty_matches(db), coverage(db)


@pytest.fixture(scope="module")
def result(mini):
    return mini[0]


def leads_of(result, pattern):
    return [lead for lead in result[0] if lead.pattern == pattern]


def test_registry_has_the_three_finders():
    assert {"fast_payment", "duplicate_payment", "split_under_limit"} <= set(FINDERS)


def test_nothing_skipped_on_complete_data(result):
    assert result[1] == []


@pytest.mark.parametrize("pattern", ["fast_payment", "duplicate_payment", "split_under_limit"])
def test_planted_case_yields_exactly_one_lead(result, pattern):
    """Each finder flags its planted case and none of the innocent look-alikes."""
    leads = leads_of(result, pattern)

    assert len(leads) == 1
    lead = leads[0]
    assert sorted(lead.entry_ids) == sorted(minicase.PLANTED[pattern])
    assert lead.request_entry_id == minicase.REQUEST_FIRST[pattern] == lead.entry_ids[0]
    assert 0 < lead.strength <= 1
    assert lead.summary
    assert lead.innocent_checks
    assert lead.proving_document_kinds and set(lead.proving_document_kinds) <= PROVING_KINDS


@pytest.mark.parametrize(("pattern", "supplier_id"), minicase.LOOK_ALIKES)
def test_look_alike_yields_no_lead(result, pattern, supplier_id):
    assert [lead for lead in leads_of(result, pattern) if supplier_id in lead.counterparties[0]] == []


def test_fast_payment_names_supplier_and_people(result):
    (lead,) = leads_of(result, "fast_payment")

    assert lead.counterparties == ["Alder Freight Co (supplier-001)"]
    assert {"p-001", "p-002", "p-004"} <= set(lead.candidate_person_ids)


def test_single_fast_payment_without_other_signal_is_weak(result):
    (lead,) = leads_of(result, "fast_payment")
    assert lead.strength <= 0.3


def test_single_fast_payment_with_disclosure_is_not_capped(tmp_path_factory):
    leads, _, _ = run(tmp_path_factory, "INSERT INTO disclosures VALUES "
                      "('2024-02-02', 'Cara S. Super (p-003)', 'Alder Freight Co', 'supplier-001', 'family interest')")
    (lead,) = [lead for lead in leads if lead.pattern == "fast_payment"]
    assert lead.strength > 0.3
    assert "p-003" in lead.candidate_person_ids


def test_duplicate_payment_lists_disclosed_interest_but_only_known_staff(result):
    (lead,) = leads_of(result, "duplicate_payment")

    assert lead.counterparties == ["Cedar Tools Ltd (supplier-003)"]
    assert "p-005" in lead.candidate_person_ids
    assert "p-005" in lead.summary
    assert "p-999" not in lead.candidate_person_ids


def test_split_under_limit_names_approver(result):
    (lead,) = leads_of(result, "split_under_limit")

    assert lead.counterparties == ["Elm Consulting Co (supplier-005)"]
    assert "p-003" in lead.candidate_person_ids
    assert "10,000" in lead.summary


def test_leads_are_sorted_by_strength_and_have_unique_ids(result):
    leads = result[0]
    assert [lead.strength for lead in leads] == sorted((lead.strength for lead in leads), reverse=True)
    assert len({lead.lead_id for lead in leads}) == len(leads)
    assert all(isinstance(lead, Lead) for lead in leads)


def test_counterparty_matching_prefers_longest_name_and_never_guesses(mini):
    matches = mini[1]

    assert matches["GJ-0701"] == ("supplier-008", "Oak Partners Ltd Holdings")
    assert matches["GJ-0702"] == ("supplier-007", "Oak Partners Ltd")
    assert "GJ-0703" not in matches  # supplier not in the supplier list
    assert "GJ-0704" not in matches  # "Ltdx" is not the word "Ltd"
    assert matches["CR-0401"] == ("supplier-004", "Dun Optics Inc")  # name followed by free text
    assert matches["CD-0302"] == ("supplier-003", "Cedar Tools Ltd")


# Differently worded ledgers: the planted leads must still be found (or the finder reported degraded).
WORDINGS = {
    "renamed_sources": both_tables("source = 'AP Subledger'", "source = 'Accounts Payable'")
    + both_tables("source = 'Payments'", PAYMENTS),
    "payment_to_name_invoice": both_tables(
        r"memo = replaceRegexpOne(memo, '^AP pymt - (.*) inv (.*)$', 'Payment to \\1 invoice \\2')", PAYMENTS),
    "inv_with_dot": both_tables("memo = replaceAll(memo, ' inv ', ' Inv. ')"),
}


@pytest.mark.parametrize("wording", sorted(WORDINGS))
def test_differently_worded_ledger_still_finds_planted_leads(tmp_path_factory, wording):
    leads, skipped, _ = run(tmp_path_factory, *WORDINGS[wording])

    assert skipped == []
    for pattern in ("fast_payment", "duplicate_payment", "split_under_limit"):
        found = [lead for lead in leads if lead.pattern == pattern]
        assert [sorted(lead.entry_ids) for lead in found] == [sorted(minicase.PLANTED[pattern])], pattern


def test_coverage_reports_parse_rates_and_inferred_roles(mini):
    report = mini[2]

    assert report["roles"] == {"invoice_sources": ["Accounts Payable"], "payment_sources": ["Cash Disbursements"],
                               "method": "inferred"}
    ap, cd, payroll = (report["sources"][s] for s in ("Accounts Payable", "Cash Disbursements", "Payroll"))
    assert ap["supplier_matched"] == 1.0 and ap["invoice_number"] == 1.0
    assert cd["payments_linked"] > 0.9
    assert ap["payments_linked"] is None
    assert payroll["employee_no_matched"] == 1.0 and payroll["supplier_matched"] == 0.0
    assert payroll["customer_matched"] is None  # no customers table in the mini case


def test_coverage_infers_renamed_sources(tmp_path_factory):
    _, _, report = run(tmp_path_factory, *WORDINGS["renamed_sources"])
    assert report["roles"] == {"invoice_sources": ["AP Subledger"], "payment_sources": ["Payments"],
                               "method": "inferred"}


def test_unlinkable_payments_are_reported_degraded(tmp_path_factory):
    leads, skipped, report = run(tmp_path_factory,
                                 *both_tables("memo = replaceRegexpOne(memo, ' inv .*$', '')", PAYMENTS))

    assert any(s.startswith("fast_payment: degraded") for s in skipped)
    assert any(s.startswith("duplicate_payment: degraded") for s in skipped)
    assert not any(s.startswith("split_under_limit") for s in skipped)
    assert [lead.pattern for lead in leads if lead.pattern in ORIGINAL] == ["split_under_limit"]


def test_unmatched_counterparty_stays_out_of_leads(tmp_path_factory):
    leads, _, _ = run(tmp_path_factory,
                      "ALTER TABLE suppliers DELETE WHERE supplier_id = 'supplier-003' SETTINGS mutations_sync = 1")
    assert [lead for lead in leads if lead.pattern == "duplicate_payment"] == []


def test_missing_column_skips_finder(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, "ALTER TABLE entries DROP COLUMN approver_id")

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} & ORIGINAL == {"fast_payment", "duplicate_payment"}


def test_missing_table_skips_finder(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, "DROP TABLE authority_matrix")

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} & ORIGINAL == {"fast_payment", "duplicate_payment"}


def test_failing_finder_is_isolated(tmp_path_factory, monkeypatch):
    def boom(db, people):
        raise RuntimeError("kaboom")

    monkeypatch.setitem(FINDERS, "boom", Finder("boom", [], boom))
    leads, skipped, _ = run(tmp_path_factory)

    assert "boom: failed — RuntimeError: kaboom" in skipped
    assert {lead.pattern for lead in leads} >= ORIGINAL


# ---------------------------------------------------------------- round 2: same_invoice

SAME_INVOICE = [
    # (a, b, same?)
    ("INV-1001", "INV-1001", True),
    ("INV-1001", "INV-1001-1", True),
    ("INV-1001", "INV-1001/2", True),
    ("INV-1001", "R-INV-1001", True),
    ("INV-1001", "INV-1001R", True),
    ("INV-5001", "RINV-5001", True),
    ("A704715", "RA704715", True),
    ("IN459301", "AIN459301", True),
    ("IN915557", "IN915557R", True),
    ("INV-4001", "INV-4001-001", True),
    ("A697258", "CR-A697258", True),
    ("2025-680250", "A-2025-680250", True),
    ("2025-351741", "2025-351741/2", True),
    ("INV-926068", "INV-926068-A", True),
    ("inv-1001", "INV-1001", True),
    ("RENT-JAN", "rent jan", True),
    ("2025-0001", "2025-0002", False),
    ("2025-0003", "2025-0004", False),
    ("2025-0001", "2025", False),
    ("RET-1001/1", "RET-1001/2", False),
    ("RET-1001/3", "RET-1001/4", False),
    ("INV-1", "INV-2", False),
    ("INV-1", "INV-10", False),
    ("INV-10", "INV-11", False),
    ("INV-11", "INV-12", False),
    ("INV-1001", "INV-10012", False),
    ("RENT-JAN", "RENT-FEB", False),
    ("", "INV-1", False),
    # round 3: substituted letters are different invoices, added letters are re-keys
    ("RENT-JAN-2025", "RENT-FEB-2025", False),
    ("RENT-JAN-2025", "RENT-JUN-2025", False),
    ("RET-NOV-2025", "RET-DEC-2025", False),
    ("DN-1001A", "DN-1001B", False),
    ("INV-1001", "INV-1001A", True),
    ("A720787", "A720787-1", True),
    ("A720787R", "A720787-1", True),
    ("INV-5", "INV-5-1", True),
    ("INV-5", "INV-50", False),
]


@pytest.mark.parametrize(("a", "b", "same"), SAME_INVOICE)
def test_same_invoice(a, b, same):
    from auditclue.leads.duplicate_payment import same_invoice
    assert same_invoice(a, b) is same
    assert same_invoice(b, a) is same


# ---------------------------------------------------------------- round 2: scenarios

MOSS = ("supplier-101", "Moss Works Ltd")
XYLO = ("supplier-102", "Xylo Parts Co")
YEW = ("supplier-103", "Yew & Sons, Inc.")


def scenario(build):
    return [minicase.insert_suppliers(MOSS, XYLO, YEW), *minicase.insert_entries(build)]


def leads_for(leads, pattern, supplier):
    return [lead for lead in leads if lead.pattern == pattern and supplier[0] in lead.counterparties[0]]


def test_split_four_consecutive_days_is_a_lead(tmp_path_factory):
    def build(led):
        for i in range(4):
            led.invoice(f"AP-995{i}", 200 + i, MOSS[1], f"Z-{i}", f"9{i}50.00", approver="p-003")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (lead,) = leads_for(leads, "split_under_limit", MOSS)
    assert sorted(lead.entry_ids) == ["AP-9950", "AP-9951", "AP-9952", "AP-9953"]


def test_split_five_every_other_day_is_a_lead(tmp_path_factory):
    def build(led):
        for i in range(5):
            led.invoice(f"AP-995{i}", 200 + 2 * i, MOSS[1], f"Z-{i}", f"9{i}50.00", approver="p-003")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    found = leads_for(leads, "split_under_limit", MOSS)
    assert found and len(found[0].entry_ids) >= 4


def test_rekeyed_and_exact_duplicates_are_found(tmp_path_factory):
    def build(led):
        led.invoice("AP-9901", 10, MOSS[1], "INV-3001", "3000.00")
        led.payment("CD-9901", 40, MOSS[1], "INV-3001", "3000.00")
        led.payment("CD-9902", 47, MOSS[1], "INV-3001", "3000.00")
        led.invoice("AP-9911", 10, XYLO[1], "INV-4001", "3100.00")
        led.payment("CD-9911", 40, XYLO[1], "INV-4001", "3100.00")
        led.payment("CD-9912", 47, XYLO[1], "INV-4001-001", "3100.00")
        led.invoice("AP-9921", 10, YEW[1], "INV-5001", "3200.00")
        led.payment("CD-9921", 40, YEW[1], "INV-5001", "3200.00")
        led.payment("CD-9922", 47, YEW[1], "RINV-5001", "3200.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    for supplier, entries in ((MOSS, ["AP-9901", "CD-9901", "CD-9902"]), (XYLO, ["AP-9911", "CD-9911", "CD-9912"]),
                              (YEW, ["AP-9921", "CD-9921", "CD-9922"])):
        (lead,) = leads_for(leads, "duplicate_payment", supplier)
        assert sorted(lead.entry_ids) == entries


def test_distinct_numbered_series_are_not_duplicates(tmp_path_factory):
    def build(led):
        for i in range(1, 5):
            led.invoice(f"AP-98{i:02d}", 10 + 30 * i, MOSS[1], f"RET-1001/{i}", "2500.00")
            led.payment(f"CD-98{i:02d}", 40 + 30 * i, MOSS[1], f"RET-1001/{i}", "2500.00")
        for i in (1, 2, 10, 11, 12):
            led.invoice(f"AP-97{i:02d}", 10 + 20 * i, XYLO[1], f"INV-{i}", "800.00")
            led.payment(f"CD-97{i:02d}", 40 + 20 * i, XYLO[1], f"INV-{i}", "800.00")
        for i, n in enumerate(["C-7001", "C-7001-2", "C-7001-3", "C-7001-4"]):
            led.invoice(f"AP-96{i:02d}", 10 + 30 * i, YEW[1], n, "2700.00")
            led.payment(f"CD-96{i:02d}", 40 + 30 * i, YEW[1], n, "2700.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    assert [lead for lead in leads if lead.pattern == "duplicate_payment"
            and any(s[0] in lead.counterparties[0] for s in (MOSS, XYLO, YEW))] == []


def test_void_and_reissue_beside_true_duplicate(tmp_path_factory):
    def build(led):
        led.invoice("AP-9901", 10, MOSS[1], "INV-3001", "3000.00")
        led.payment("CD-9901", 40, MOSS[1], "INV-3001", "3000.00")
        led.entry("CD-9902", 42, "Cash Disbursements", "VOID-1", f"AP pymt void - {MOSS[1]}", "3000.00",
                  "CASH 001 Cash", "AP 001 Accounts payable")
        led.payment("CD-9903", 45, MOSS[1], "INV-3001", "3000.00")
        led.invoice("AP-9911", 100, MOSS[1], "INV-3050", "3000.00")
        led.payment("CD-9911", 130, MOSS[1], "INV-3050", "3000.00")
        led.payment("CD-9912", 137, MOSS[1], "INV-3050", "3000.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (lead,) = leads_for(leads, "duplicate_payment", MOSS)
    assert sorted(lead.entry_ids) == ["AP-9911", "CD-9911", "CD-9912"]


KEYWORDLESS = {
    "bare_token": "if(match(memo, '^AP pymt'), concat('PMT ', upper(extract(memo, ' - (.*) inv ')), ' / ', "
                  "extract(memo, ' inv (.*)$')), memo)",
    "ref_colon": "if(match(memo, '^AP pymt'), concat('Supplier payment; ', extract(memo, ' - (.*) inv '), "
                 "'.; ref: ', extract(memo, ' inv (.*)$')), memo)",
}


@pytest.mark.parametrize("wording", sorted(KEYWORDLESS))
def test_keywordless_payment_memos_keep_rekeyed_duplicates(tmp_path_factory, wording):
    leads, skipped, _ = run(tmp_path_factory, *both_tables(f"memo = {KEYWORDLESS[wording]}", PAYMENTS),
                            *WORDINGS["renamed_sources"])
    assert skipped == []
    for pattern in ("fast_payment", "duplicate_payment"):
        found = [lead for lead in leads if lead.pattern == pattern]
        assert [sorted(lead.entry_ids) for lead in found] == [sorted(minicase.PLANTED[pattern])], pattern


def test_few_referenced_payments_are_reported_degraded(tmp_path_factory):
    keep = "memo LIKE '%Alder Freight%' OR memo LIKE '%Cedar Tools%'"
    leads, skipped, report = run(tmp_path_factory, *both_tables(
        "memo = replaceRegexpOne(memo, ' inv .*$', '')", f"{PAYMENTS} AND NOT ({keep})"))
    assert any(s.startswith("duplicate_payment: degraded") and "reference" in s for s in skipped)
    assert report["sources"]["Cash Disbursements"]["payments_referenced"] < 0.5
    assert [sorted(lead.entry_ids) for lead in leads if lead.pattern == "duplicate_payment"] == [
        sorted(minicase.PLANTED["duplicate_payment"])]


def test_roles_inferred_in_a_mixed_cash_book(tmp_path_factory):
    _, skipped, report = run(
        tmp_path_factory, *both_tables("source = 'Cash Book'", PAYMENTS),
        "INSERT INTO entries (entry_number, posting_date, source, memo, amount) SELECT concat('CB-', "
        "toString(number)), toDate('2025-03-01'), 'Cash Book', 'Customer receipt', 50 FROM numbers(300)")
    assert report["roles"]["payment_sources"] == ["Cash Book"]
    assert report["roles"]["method"] == "inferred"
    assert skipped == []  # unrelated receipts in the cash book are not "payments without a reference"


def test_split_degraded_without_roles(tmp_path_factory):
    leads, skipped, _ = run(
        tmp_path_factory, *both_tables("memo = replaceRegexpOne(memo, ' inv .*$', '')", PAYMENTS),
        *both_tables("source = 'Book A'", "source = 'Accounts Payable'"),
        *both_tables("source = 'Book B'", PAYMENTS))
    assert any(s.startswith("split_under_limit: degraded") for s in skipped)
    assert [lead for lead in leads if lead.pattern == "split_under_limit"] == []


def test_missing_cash_account_is_noted(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, update(
        "ledger_lines", "account = 'CASH 001 Cash'", "entry_number LIKE 'CD-%'"))
    assert any(s.startswith("duplicate_payment: degraded") and "cash" in s for s in skipped)


def test_coverage_survives_missing_supplier_names(tmp_path_factory):
    leads, skipped, report = run(tmp_path_factory, "ALTER TABLE suppliers DROP COLUMN name")
    assert {"fast_payment", "duplicate_payment", "split_under_limit"} <= set(skipped)
    assert report["roles"]["method"] == "none"
    assert report["sources"]["Accounts Payable"]["supplier_matched"] is None


def test_preparation_failure_is_isolated(tmp_path_factory, monkeypatch):
    import auditclue.leads as leads_module

    def broken(db):
        raise RuntimeError("roles exploded")

    def independent(db, people):
        return [leads_module.make_lead("independent", ["X-1"], counterparties=[], candidate_person_ids=[],
                                       proving_document_kinds=[], strength=0.1, innocent_checks=["x"],
                                       summary="x")]

    monkeypatch.setattr(leads_module, "source_roles", broken)
    monkeypatch.setitem(FINDERS, "independent", Finder("independent", [], independent, needs_prepared=False))
    leads, skipped, _ = run_safely(tmp_path_factory)
    assert "independent" in [lead.pattern for lead in leads]
    assert not {lead.pattern for lead in leads} & ORIGINAL
    for name in ("fast_payment", "duplicate_payment", "split_under_limit"):
        assert f"{name}: failed — preparation: RuntimeError: roles exploded" in skipped


def run_safely(tmp_path_factory):
    with minicase.session(tmp_path_factory) as db:
        leads, skipped = run_all(db, PeopleGraph.load(db))
        return leads, skipped, None


def test_fast_chance_term_multiplies_strength():
    from auditclue.leads.fast_payment import _lead
    people = PeopleGraph([], [], [], [])
    row = {"supplier_id": "s", "supplier_name": "S", "threshold": 7.5, "supplier_median": 30,
           "company_median": 30, "typical_amount": 1000, "new_supplier": False,
           "hits": [["I1", "P1", 1, 5000, "2025-01-02"], ["I2", "P2", 1, 5000, "2025-02-02"]],
           "invoice_preparers": [], "invoice_approvers": [], "payment_preparers": [], "payment_approvers": []}
    rare = _lead({**row, "supplier_payments": 4}, people, 0.1)
    common = _lead({**row, "supplier_payments": 40}, people, 0.1)
    assert rare.strength > 0.4
    assert common.strength < 0.15


def test_cli_prints_coverage_first(tmp_path_factory, monkeypatch, capsys):
    from auditclue.leads.__main__ import main
    with minicase.session(tmp_path_factory):
        pass
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(minicase._ROOT))
    assert main(["practice"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Coverage")
    assert "== duplicate_payment: 1 leads" in out


def test_invoice_reposted_under_rekeyed_number_and_paid_twice_is_a_duplicate(tmp_path_factory):
    def build(led):
        led.invoice("AP-9901", 10, MOSS[1], "A720787", "3000.00")
        led.invoice("AP-9902", 18, MOSS[1], "A720787R", "3000.00")
        led.payment("CD-9901", 40, MOSS[1], "A720787", "3000.00")
        led.payment("CD-9902", 54, MOSS[1], "A720787R", "3000.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (lead,) = leads_for(leads, "duplicate_payment", MOSS)
    assert sorted(lead.entry_ids) == ["AP-9901", "AP-9902", "CD-9901", "CD-9902"]
    assert lead.request_entry_id == "AP-9902"
    assert "posted twice" in lead.summary


# ---------------------------------------------------------------- round 3

def test_month_named_references_are_not_duplicates(tmp_path_factory):
    months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN"]

    def build(led):
        for i, m in enumerate(months):  # paid without an invoice entry
            led.payment(f"CD-98{i:02d}", 40 + 30 * i, MOSS[1], f"RENT-{m}-2025", "2500.00")
        for i, m in enumerate(months):  # keyword-less memos, invoice posted after the payment
            led.entry(f"CD-97{i:02d}", 40 + 30 * i, "Cash Disbursements", f"PAYREF-97{i}",
                      f"PMT {XYLO[1].upper()} / RENT-{m}-2025", "2600.00", "AP 001 Accounts payable", "CASH 001 Cash")
            led.invoice(f"AP-97{i:02d}", 45 + 30 * i, XYLO[1], f"RENT-{m}-2025", "2600.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    assert leads_for(leads, "duplicate_payment", MOSS) == []
    assert leads_for(leads, "duplicate_payment", XYLO) == []


def test_letter_substituted_pairs_with_own_invoices_are_not_duplicates(tmp_path_factory):
    def build(led):
        for i, n in enumerate(["RET-NOV-2025", "RET-DEC-2025"]):
            led.invoice(f"AP-98{i:02d}", 10 + 30 * i, MOSS[1], n, "2500.00")
            led.payment(f"CD-98{i:02d}", 40 + 30 * i, MOSS[1], n, "2500.00")
        for i, n in enumerate(["DN-1001A", "DN-1001B"]):
            led.invoice(f"AP-97{i:02d}", 10 + 30 * i, XYLO[1], n, "2600.00")
            led.payment(f"CD-97{i:02d}", 40 + 30 * i, XYLO[1], n, "2600.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    assert leads_for(leads, "duplicate_payment", MOSS) == []
    assert leads_for(leads, "duplicate_payment", XYLO) == []


def test_triple_repost_is_a_duplicate(tmp_path_factory):
    def build(led):
        for i, n in enumerate(["A720787", "A720787R", "A720787-1"]):
            led.invoice(f"AP-990{i}", 10 + 8 * i, MOSS[1], n, "3000.00")
            led.payment(f"CD-990{i}", 40 + 10 * i, MOSS[1], n, "3000.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (lead,) = leads_for(leads, "duplicate_payment", MOSS)
    assert sorted(lead.entry_ids) == ["AP-9900", "AP-9901", "AP-9902", "CD-9900", "CD-9901", "CD-9902"]
    assert lead.summary.startswith(f"{MOSS[1]} ({MOSS[0]}): 2 unreversed")


def test_slash_joined_payment_memos_still_link(tmp_path_factory):
    memo = ("if(match(memo, '^AP pymt'), concat('AP pymt - ', extract(memo, ' - (.*) inv '), '/', "
            "extract(memo, ' inv (.*)$')), memo)")
    leads, skipped, _ = run(tmp_path_factory, *both_tables(f"memo = {memo}", PAYMENTS))
    assert skipped == []
    for pattern in ("fast_payment", "duplicate_payment"):
        found = [lead for lead in leads if lead.pattern == pattern]
        assert [sorted(lead.entry_ids) for lead in found] == [sorted(minicase.PLANTED[pattern])], pattern


# ---------------------------------------------------------------- Task 12a: expense claims, payroll, transposed

def leads_of_employee(leads, pattern, employee_no):
    return [lead for lead in leads if lead.pattern == pattern and f"employee {employee_no}" in lead.summary]


def test_registry_has_the_new_finders():
    assert {"expense_claims", "payroll_outliers"} <= set(FINDERS)


def test_expense_structuring_profile_ranks_above_round_allowances(result):
    (planted,) = leads_of_employee(result[0], "expense_claims", minicase.EXPENSE_PLANTED)
    assert planted.candidate_person_ids == ["p-113"]
    assert planted.strength >= 0.6
    assert "non-round" in planted.summary and "not a policy text" in planted.summary
    assert planted.request_entry_id == planted.entry_ids[0]
    allowance = leads_of_employee(result[0], "expense_claims", minicase.EXPENSE_ALLOWANCE)
    assert all(lead.strength <= 0.3 for lead in allowance)
    heavy = leads_of_employee(result[0], "expense_claims", minicase.EXPENSE_HEAVY)
    assert all(lead.strength < planted.strength - 0.2 for lead in heavy)
    others = [lead for lead in leads_of(result, "expense_claims") if lead is not planted]
    assert all(lead.strength < planted.strength for lead in others)


def test_expense_request_is_largest_non_round_band_claim(tmp_path_factory):
    with minicase.session(tmp_path_factory) as db:
        rows = db.query("SELECT entry_number FROM entries WHERE memo LIKE '%employee 2113' AND amount < 500 "
                        "AND amount != round(amount) ORDER BY amount DESC, posting_date DESC LIMIT 1", "CSV").data()
    (planted,) = leads_of_employee(run(tmp_path_factory)[0], "expense_claims", minicase.EXPENSE_PLANTED)
    assert planted.request_entry_id == rows.strip().strip('"')


def test_payroll_ghosts_lead_and_decoys_do_not(result):
    for no in minicase.PAYROLL_PLANTED:
        (lead,) = leads_of_employee(result[0], "payroll_outliers", no)
        assert lead.candidate_person_ids == []
        assert lead.strength >= 0.5
        assert "entry change history" in lead.summary
        assert lead.request_entry_id == f"PR-{no}-4"
    rehire = leads_of_employee(result[0], "payroll_outliers", minicase.PAYROLL_REHIRE)
    assert all(lead.strength <= 0.3 for lead in rehire)
    assert any("re-hire" in check for lead in rehire for check in lead.innocent_checks)
    assert leads_of_employee(result[0], "payroll_outliers", minicase.PAYROLL_SEVERANCE) == []
    assert {lead.summary.split(",")[0] for lead in leads_of(result, "payroll_outliers")} <= {
        f"Payroll payee employee {no}" for no in [*minicase.PAYROLL_PLANTED, minicase.PAYROLL_REHIRE]}


def test_payee_not_in_staff_is_a_lead(tmp_path_factory):
    def build(led):
        for month in range(5, 8):
            led.payslip(f"PR-9999-{month}", month, "9999", 3100.0)
    leads, _, _ = run(tmp_path_factory, *minicase.insert_entries(build))
    (lead,) = leads_of_employee(leads, "payroll_outliers", "9999")
    assert "not in the staff directory" in lead.summary


@pytest.mark.parametrize("finder_name", ["expense_claims", "payroll_outliers"])
def test_employee_finders_skip_without_staff_numbers(tmp_path_factory, finder_name):
    _, skipped, _ = run(tmp_path_factory, "ALTER TABLE staff DROP COLUMN employee_no")
    assert finder_name in skipped
    _, skipped, _ = run(tmp_path_factory, "DROP TABLE staff")
    assert finder_name in skipped


def test_employee_finders_degrade_without_employee_sources(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, *both_tables(
        "memo = replaceRegexpAll(memo, 'employee [0-9]+', 'employee')", "source IN ('Payroll', 'Expense Claims')"))
    assert any(s.startswith("expense_claims: degraded") for s in skipped)
    assert any(s.startswith("payroll_outliers: degraded") for s in skipped)


NEAR_VARIANTS = [
    ("IN131063", "IN131036", "transposed"),
    ("A473073", "A473037", "transposed"),
    ("A767662", "A767626", "transposed"),
    ("IN848623", "IN846823", "transposed"),
    ("INV-2015", "INV-2051", "transposed"),
    ("INV-1063", "INV-1064", None),      # consecutive numbering
    ("INV-1063", "INV-1069", None),      # nearby numbering, last digit only
    ("INV-1063", "INV-1093", "digit"),
    ("2025-0001", "2025-0002", None),
    ("RENT-JAN-2025", "RENT-FEB-2025", None),
    ("IN131063", "IN136013", None),      # not adjacent
    ("IN131063", "IN131063", None),      # identical: same_invoice decides
    ("IN131063", "IN1310636", None),     # different length
    ("A131063", "B131036", None),        # letters differ
]


@pytest.mark.parametrize(("a", "b", "kind"), NEAR_VARIANTS)
def test_near_variant(a, b, kind):
    from auditclue.leads.duplicate_payment import near_variant
    assert near_variant(a, b) == kind
    assert near_variant(b, a) == kind


def test_transposed_copy_is_a_duplicate(tmp_path_factory):
    def build(led):
        led.invoice("AP-9901", 10, MOSS[1], "IN131063", "6280.82")
        led.invoice("AP-9902", 17, MOSS[1], "IN131036", "6280.82")
        led.payment("CD-9901", 40, MOSS[1], "IN131063", "6280.82")
        led.payment("CD-9902", 47, MOSS[1], "IN131036", "6280.82")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (lead,) = leads_for(leads, "duplicate_payment", MOSS)
    assert sorted(lead.entry_ids) == ["AP-9901", "AP-9902", "CD-9901", "CD-9902"]
    assert "rekey: transposed" in lead.tags
    assert lead.request_entry_id == "AP-9902"
    assert "the payee account on the payment documents decides" in lead.summary
    assert "duplicate pair(s) sit at" in lead.summary


def test_sequential_and_monthly_numbers_are_not_transposed_duplicates(tmp_path_factory):
    def build(led):
        led.invoice("AP-9911", 10, XYLO[1], "INV-1063", "900.00")
        led.invoice("AP-9912", 12, XYLO[1], "INV-1064", "900.00")
        led.payment("CD-9911", 40, XYLO[1], "INV-1063", "900.00")
        led.payment("CD-9912", 42, XYLO[1], "INV-1064", "900.00")
        for i, n in enumerate(["2025-0012", "2025-0021", "2025-0030", "2025-0039", "2025-0048"]):
            led.invoice(f"AP-992{i}", 10 + 30 * i, YEW[1], n, "2500.00")
            led.payment(f"CD-992{i}", 40 + 30 * i, YEW[1], n, "2500.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    assert leads_for(leads, "duplicate_payment", XYLO) == []
    assert leads_for(leads, "duplicate_payment", YEW) == []


def test_transposed_ranks_above_suffix_rekey_of_same_size(tmp_path_factory):
    def build(led):
        led.invoice("AP-9901", 10, MOSS[1], "IN131063", "3000.00")
        led.invoice("AP-9902", 17, MOSS[1], "IN131036", "3000.00")
        led.payment("CD-9901", 40, MOSS[1], "IN131063", "3000.00")
        led.payment("CD-9902", 47, MOSS[1], "IN131036", "3000.00")
        led.invoice("AP-9911", 10, XYLO[1], "IN555001", "3000.00")
        led.payment("CD-9911", 40, XYLO[1], "IN555001", "3000.00")
        led.payment("CD-9912", 47, XYLO[1], "IN555001-1", "3000.00")
    leads, _, _ = run(tmp_path_factory, *scenario(build))
    (transposed,) = leads_for(leads, "duplicate_payment", MOSS)
    (suffix,) = leads_for(leads, "duplicate_payment", XYLO)
    assert transposed.strength > suffix.strength
    assert suffix.tags == ["rekey: suffix"]
