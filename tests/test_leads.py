import pytest

import minicase
from auditclue.ingest import open_db
from auditclue.leads import FINDERS, counterparty_matches, run_all
from auditclue.models import Lead
from auditclue.people import PeopleGraph

PROVING_KINDS = {
    "purchase_order", "supplier_invoice", "goods_receipt", "ap_voucher", "payment_instruction",
    "payment_confirmation", "bank_statement", "vendor_master", "vendor_change_history", "registry_extract",
    "account_holder", "payee_setup", "supplier_contract_file", "entry_correspondence", "entry_change_history",
}


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    """Run everything once on the mini case; chDB allows one open database path at a time, so close it."""
    with pytest.MonkeyPatch.context() as mp:
        minicase.build(tmp_path_factory.mktemp("leads"), mp)
        db = open_db("practice")
        try:
            return run_all(db, PeopleGraph.load(db)), counterparty_matches(db)
        finally:
            db.close()


@pytest.fixture(scope="module")
def result(mini):
    return mini[0]


def leads_of(result, pattern):
    leads, _ = result
    return [lead for lead in leads if lead.pattern == pattern]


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
    assert 0 < lead.strength <= 1
    assert lead.summary
    assert lead.innocent_checks
    assert lead.proving_document_kinds and set(lead.proving_document_kinds) <= PROVING_KINDS


def test_fast_payment_names_supplier_and_people(result):
    (lead,) = leads_of(result, "fast_payment")

    assert lead.counterparties == ["Alder Freight Co (supplier-001)"]
    assert {"p-001", "p-002", "p-004"} <= set(lead.candidate_person_ids)


def test_duplicate_payment_lists_disclosed_interest(result):
    (lead,) = leads_of(result, "duplicate_payment")

    assert lead.counterparties == ["Cedar Tools Ltd (supplier-003)"]
    assert "p-005" in lead.candidate_person_ids
    assert "p-005" in lead.summary


def test_split_under_limit_names_approver(result):
    (lead,) = leads_of(result, "split_under_limit")

    assert lead.counterparties == ["Elm Consulting Co (supplier-005)"]
    assert "p-003" in lead.candidate_person_ids
    assert "10,000" in lead.summary


def test_leads_are_sorted_by_strength_and_have_unique_ids(result):
    leads, _ = result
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


def test_unmatched_counterparty_stays_out_of_leads(tmp_path, monkeypatch):
    minicase.build(tmp_path, monkeypatch)
    db = open_db("practice")
    try:
        db.query("ALTER TABLE suppliers DELETE WHERE supplier_id = 'supplier-003' SETTINGS mutations_sync = 1")
        leads, _ = run_all(db, PeopleGraph.load(db))
    finally:
        db.close()

    assert [lead for lead in leads if lead.pattern == "duplicate_payment"] == []


def test_missing_column_skips_finder(tmp_path, monkeypatch):
    minicase.build(tmp_path, monkeypatch)
    db = open_db("practice")
    try:
        db.query("ALTER TABLE entries DROP COLUMN approver_id")
        leads, skipped = run_all(db, PeopleGraph.load(db))
    finally:
        db.close()

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} == {"fast_payment", "duplicate_payment"}


def test_missing_table_skips_finder(tmp_path, monkeypatch):
    minicase.build(tmp_path, monkeypatch)
    db = open_db("practice")
    try:
        db.query("DROP TABLE authority_matrix")
        leads, skipped = run_all(db, PeopleGraph.load(db))
    finally:
        db.close()

    assert skipped == ["split_under_limit"]
    assert {lead.pattern for lead in leads} == {"fast_payment", "duplicate_payment"}
