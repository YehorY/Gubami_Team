"""Task 46: review findings on the ledger layouts (BOM and spaced headers, checks on the column used, signed
amounts with a side column, empty overrides for required meanings)."""

import gzip
import shutil
from pathlib import Path

import pytest

from auditclue.ingest import ingest, map_ledger_columns, open_db

FIXTURES = Path(__file__).parent / "fixtures"
MINI_LEDGER = (FIXTURES / "mini_ledger.csv").read_text()


@pytest.fixture
def practice_case(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    shutil.copytree(FIXTURES / "records", case / "records")
    return case


def write_ledger(case, text):
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", encoding="utf-8") as f:
        f.write(text)


def query_rows(sql):
    db = open_db("practice")
    try:
        return [line.split("\t") for line in db.query(sql, "TSV").data().splitlines()]
    finally:
        db.close()


LINES = "SELECT line_id, debit, credit, memo FROM ledger_lines ORDER BY line_id"


def test_a_byte_order_mark_and_spaces_after_the_commas_read_like_the_plain_header(practice_case):
    write_ledger(practice_case, MINI_LEDGER)
    ingest("practice")
    expected = query_rows(LINES)
    header, rest = MINI_LEDGER.split("\n", 1)
    write_ledger(practice_case, "﻿" + header.replace(",", ", ") + "\n" + rest)

    counts = ingest("practice")

    assert counts["ledger_lines"] == 5
    assert query_rows(LINES) == expected


def test_the_amount_column_used_is_the_one_checked_when_a_debit_column_has_no_credit_partner(practice_case):
    write_ledger(practice_case, "Entry number,Posting date,Source,Account,Memo,Debit,Amount\n"
                                "JE-9001,2025-01-31,General,5000,Pens,10.00,not_a_number\n"
                                "JE-9001,2025-01-31,General,2000,Pens,,-10.00\n")

    with pytest.raises(ValueError, match=r"'Amount'.*not_a_number"):
        ingest("practice")


def test_an_empty_override_for_a_required_meaning_is_refused_by_name():
    header = ["Entry number", "Posting date", "Source", "Account", "Memo", "Amount"]
    assert map_ledger_columns(header, {"memo": ""})[0].get("memo") is None  # memo may be absent
    for meaning in ("entry_number", "posting_date"):
        with pytest.raises(ValueError, match=rf"{meaning} cannot be absent"):
            map_ledger_columns(header, {meaning: ""})


def test_a_negative_amount_with_a_side_column_keeps_its_sign_on_that_side(practice_case):
    # a reversal (storno) keyed on the side of the original with a negative amount cancels the original
    write_ledger(practice_case, "Entry number,Posting date,Source,Account,Memo,Amount,Side\n"
                                "JE-9101,2025-01-31,General,5000,Office chairs,500.00,D\n"
                                "JE-9101,2025-01-31,General,2000,Office chairs,500.00,C\n"
                                "JE-9102,2025-02-03,General,5000,Office chairs reversed,-500.00,D\n"
                                "JE-9102,2025-02-03,General,2000,Office chairs reversed,-500.00,C\n")

    ingest("practice")

    assert query_rows("SELECT sum(debit), sum(credit) FROM ledger_lines") == [["0", "0"]]
    assert query_rows("SELECT entry_number, debit, credit FROM ledger_lines WHERE entry_number = 'JE-9102' "
                      "ORDER BY account") == [["JE-9102", "0", "-500"], ["JE-9102", "-500", "0"]]


def test_credits_written_as_negative_amounts_next_to_a_side_column_are_read_as_credits(practice_case):
    # some exports repeat the side in the sign (S/H with negative credits): unchanged by the reversal rule
    write_ledger(practice_case, "Entry number,Posting date,Source,Account,Memo,Amount,Side\n"
                                "JE-9201,2025-01-31,General,5000,Desk lamps,80.00,S\n"
                                "JE-9201,2025-01-31,General,2000,Desk lamps,-80.00,H\n")

    summary = {}
    ingest("practice", summary=summary)

    assert query_rows("SELECT account, debit, credit FROM ledger_lines ORDER BY account") == [
        ["2000", "0", "80"], ["5000", "80", "0"]]
    assert summary["ledger"]["side_sign"] == "credits written as negative amounts"


# --- research case terms read the records the way ingest does (renamed files, aliased headers) -------------------

from auditclue.research import load_case_terms_from  # noqa: E402


def test_case_terms_come_from_renamed_record_files_and_aliased_headers(tmp_path):
    company = tmp_path / "records" / "company"
    company.mkdir(parents=True)
    (company / "employees.csv").write_text(
        'Record,Employees\nSource,"Harrowgate Kilns, Ltd."\n\nStaff ID,Employee number,Full name,Job title,City\n'
        "p-07711,812201,Odessa V. Quarrin,Buyer,Fenmarch\n", encoding="utf-8")
    (company / "vendor-list.csv").write_text(
        "Record,Vendors\n\nVendor ID,Vendor name,City\nsupplier-0311,Brackwell Tiles GmbH,Oxlow\n", encoding="utf-8")
    (company / "client-list.csv").write_text(
        "Record,Clients\n\nClient ID,Client name,Site\ncustomer-0412,Lunmere Hotels plc,Gorse Point\n",
        encoding="utf-8")

    terms = load_case_terms_from(tmp_path / "records", None, label="the served run")

    assert terms.persons == ["Odessa V. Quarrin"]
    assert terms.employee_numbers == ["812201"]
    assert terms.companies == ["Harrowgate Kilns, Ltd.", "Brackwell Tiles GmbH", "Lunmere Hotels plc"]
    assert sorted(terms.places) == ["Fenmarch", "Gorse Point", "Oxlow"]


def test_document_facts_are_parsed_once_per_version(tmp_path, monkeypatch):
    import json as _json

    from auditclue import research

    facts = tmp_path / "facts"
    facts.mkdir()
    doc = facts / "doc-0a1b2c3d4e5f60718293.json"
    doc.write_text(_json.dumps({"facts": [{"kind": "household_contact", "counterparty": "Wenna F. Holloway"}]}))
    calls = []
    real = research.json.loads
    monkeypatch.setattr(research.json, "loads", lambda text, *a, **k: calls.append(1) or real(text, *a, **k))
    assert research._document_terms(facts)["persons"] == ["Wenna F. Holloway"]
    assert research._document_terms(facts)["persons"] == ["Wenna F. Holloway"]
    assert len(calls) == 1
    doc.write_text(_json.dumps({"facts": [{"kind": "household_contact", "counterparty": "Orrin T. Vale"}]}))
    assert research._document_terms(facts)["persons"] == ["Orrin T. Vale"]
