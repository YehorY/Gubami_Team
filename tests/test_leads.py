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
    assert [lead.pattern for lead in leads] == ["split_under_limit"]


def test_unmatched_counterparty_stays_out_of_leads(tmp_path_factory):
    leads, _, _ = run(tmp_path_factory,
                      "ALTER TABLE suppliers DELETE WHERE supplier_id = 'supplier-003' SETTINGS mutations_sync = 1")
    assert [lead for lead in leads if lead.pattern == "duplicate_payment"] == []


def test_missing_column_skips_finder(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, "ALTER TABLE entries DROP COLUMN approver_id")

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} == {"fast_payment", "duplicate_payment"}


def test_missing_table_skips_finder(tmp_path_factory):
    leads, skipped, _ = run(tmp_path_factory, "DROP TABLE authority_matrix")

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} == {"fast_payment", "duplicate_payment"}


def test_failing_finder_is_isolated(tmp_path_factory, monkeypatch):
    def boom(db, people):
        raise RuntimeError("kaboom")

    monkeypatch.setitem(FINDERS, "boom", Finder("boom", [], boom))
    leads, skipped, _ = run(tmp_path_factory)

    assert "boom: failed — RuntimeError: kaboom" in skipped
    assert {lead.pattern for lead in leads} == {"fast_payment", "duplicate_payment", "split_under_limit"}
