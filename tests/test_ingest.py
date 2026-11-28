import gzip
import re
import shutil
from pathlib import Path

import pytest

from auditclue.ingest import ingest, open_db, read_record_csv

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("relpath", "preamble", "first_row"),
    [
        (
            "company/staff-directory.csv",
            {"Record": "Staff directory", "Source": "Example Co, Inc.", "Number": "Staff directory"},
            {"Person ID": "p-001", "Name": "Ann Preparer", "Manager": "p-002"},
        ),
        (
            "disclosures/all.csv",
            {"Record": "Register of disclosed outside interests", "Filter": "all", "Further pages": "no"},
            {"Filed on": "2023-01-04", "Nature": "ownership, family or signing interest in supplier"},
        ),
        ("index.csv", {}, {"path": "company/staff-directory.csv", "subject ids": ""}),
    ],
)
def test_read_record_csv_finds_header_after_preamble(relpath, preamble, first_row):
    got_preamble, rows = read_record_csv(FIXTURES / "records" / relpath)

    assert preamble.items() <= got_preamble.items()
    if not preamble:
        assert got_preamble == {}
    assert first_row.items() <= rows[0].items()


@pytest.fixture
def practice_case(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    with open(FIXTURES / "mini_ledger.csv", "rb") as src, gzip.open(case / "raw" / "ledger.csv.gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    shutil.copytree(FIXTURES / "records", case / "records")
    return case


def query_rows(sql):
    db = open_db("practice")
    try:
        return [line.split("\t") for line in db.query(sql, "TSV").data().splitlines()]
    finally:
        db.close()


def test_ingest_builds_entries(practice_case):
    counts = ingest("practice")

    assert counts["ledger_lines"] == 5
    assert counts["entries"] == 2
    assert counts["staff"] == 2
    assert counts["records_index"] == 2
    rows = query_rows(
        "SELECT entry_number, posting_date, amount, preparer_id, accounts FROM entries ORDER BY entry_number"
    )
    assert rows == [
        ["JE-0001", "2025-01-31", "120.5", "p-001",
         "['EXP 001 Expenses','EXP 002 Other expenses','ACCRUED 001 Accrued expenses']"],
        ["JE-0002", "2025-02-01", "5.25", "", "['BANK FEES 001 Bank charges','CASH 001 Cash']"],
    ]
    assert query_rows("SELECT sum(debit), sum(credit) FROM ledger_lines") == [["125.75", "125.75"]]
    assert query_rows("SELECT person_id, manager FROM staff ORDER BY person_id") == [
        ["p-001", "p-002"], ["p-002", ""],
    ]


def test_ingest_skips_missing_records(practice_case):
    shutil.rmtree(practice_case / "records" / "disclosures")

    counts = ingest("practice")

    assert "disclosures" not in counts
    assert query_rows("EXISTS TABLE disclosures") == [["0"]]


def test_ingest_unzips_records_when_missing(practice_case):
    shutil.make_archive(str(practice_case / "raw" / "records"), "zip", practice_case / "records")
    shutil.rmtree(practice_case / "records")

    counts = ingest("practice")

    assert counts["disclosures"] == 1
    assert (practice_case / "records" / "index.csv").is_file()


def write_ledger(case, text):
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt") as f:
        f.write(text)


MINI_LEDGER = (FIXTURES / "mini_ledger.csv").read_text()


@pytest.mark.parametrize(
    ("old", "new", "column", "sample"),
    [
        ("EXP 001 Expenses,100.50,", 'EXP 001 Expenses,"1,234.56",', "Debit", "1,234.56"),
        ("EXP 001 Expenses,100.50,", "EXP 001 Expenses,100.505,", "Debit", "100.505"),
        ("Cash,,5.25,", "Cash,,(5.25),", "Credit", "(5.25)"),
        ("JE-0002,2,L-005", "JE-0002,x,L-005", "Line", "x"),
    ],
)
def test_ingest_rejects_malformed_ledger_values(practice_case, old, new, column, sample):
    write_ledger(practice_case, MINI_LEDGER.replace(old, new))

    with pytest.raises(ValueError, match=rf"'{column}'.*{re.escape(sample)}"):
        ingest("practice")


def test_ingest_requires_ledger_and_keeps_existing_tables(practice_case):
    ingest("practice")
    (practice_case / "raw" / "ledger.csv.gz").unlink()

    with pytest.raises(FileNotFoundError, match="ledger.csv.gz"):
        ingest("practice")
    assert query_rows("SELECT count() FROM entries") == [["2"]]


def test_ingest_drops_stale_tables(practice_case):
    db = open_db("practice")
    try:
        db.query("CREATE TABLE stale (x String) ENGINE = MergeTree ORDER BY tuple()")
    finally:
        db.close()

    ingest("practice")

    assert query_rows("EXISTS TABLE stale") == [["0"]]


def write_csv(tmp_path, text):
    path = tmp_path / "records.csv"
    path.write_text(text)
    return path


def test_read_record_csv_trailing_blank_line_is_not_a_preamble(tmp_path):
    assert read_record_csv(write_csv(tmp_path, "a,b\n1,2\n\n")) == ({}, [{"a": "1", "b": "2"}])


def test_read_record_csv_blank_line_in_wide_data_keeps_all_rows(tmp_path):
    _, rows = read_record_csv(write_csv(tmp_path, "a,b,c\n1,2,3\n\n4,5,6\n"))

    assert rows == [{"a": "1", "b": "2", "c": "3"}, {"a": "4", "b": "5", "c": "6"}]


def test_read_record_csv_rejects_ambiguous_blank_line(tmp_path):
    with pytest.raises(ValueError, match="ambiguous"):
        read_record_csv(write_csv(tmp_path, "a,b\n1,2\n3,4\n\n5,6\n"))


def test_read_record_csv_allows_long_preamble(tmp_path):
    preamble = "".join(f"Key {i},Value {i}\n" for i in range(14))
    got_preamble, rows = read_record_csv(write_csv(tmp_path, preamble + "\nx,y,z\n1,2,3\n"))

    assert len(got_preamble) == 14
    assert rows == [{"x": "1", "y": "2", "z": "3"}]


def test_read_record_csv_rejects_row_wider_than_header(tmp_path):
    with pytest.raises(ValueError, match="line 3"):
        read_record_csv(write_csv(tmp_path, "a,b\n1,2\n3,4,5\n"))


def test_ingest_rejects_empty_records_file(practice_case):
    (practice_case / "records" / "disclosures" / "all.csv").write_text("")

    with pytest.raises(ValueError, match="all.csv"):
        ingest("practice")
