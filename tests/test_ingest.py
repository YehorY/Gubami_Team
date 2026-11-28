import csv
import gzip
import io
import json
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
        ("EXP 001 Expenses,100.50,", "EXP 001 Expenses,100.505,", "Debit", "100.505"),
        ("EXP 001 Expenses,100.50,", "EXP 001 Expenses,12a.50,", "Debit", "12a.50"),
        ("EXP 001 Expenses,100.50,", 'EXP 001 Expenses,"1,23,4.50",', "Debit", "1,23,4.50"),
        ("Cash,,5.25,", "Cash,,(5.25,", "Credit", "(5.25"),
        ("Cash,,5.25,", "Cash,,-5.25-,", "Credit", "-5.25-"),
        ("JE-0002,2,L-005", "JE-0002,x,L-005", "Line", "x"),
        ("L-005,02/01/2025", "L-005,02/30/2025", "Posting date", "02/30/2025"),
        ("L-005,02/01/2025", "L-005,yesterday", "Posting date", "yesterday"),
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


# ---------------------------------------------------------------- an unseen company's export (task 28)

PRACTICE_TABLES = (
    "SELECT entry_number, line, line_id, posting_date, source, document_number, memo, account, debit, credit, "
    "preparer, approver, status, preparer_id, approver_id FROM ledger_lines ORDER BY entry_number, line"
)
RENAMED_HEADER = ("Journal No;Line No;Line Id;Parent Line Id;Entry Date;Journal Source;Reference;Description;"
                  "GL Account;Debit Amount;Credit Amount;Created By;Approved By;Posting Status;Entity;Entity Code;"
                  "Created By ID;Approved By ID")


def _eu_ledger() -> str:
    """The mini ledger as a European export: other header names, ';' delimiter, dd.mm.yyyy, 1.234,56."""
    rows = list(csv.reader(io.StringIO(MINI_LEDGER)))[1:]
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    out.write(RENAMED_HEADER + "\n")
    for row in rows:
        m, d, y = row[4].split("/")
        row[4] = f"{d}.{m}.{y}"
        row[9], row[10] = (v.replace(".", ",") for v in (row[9], row[10]))
        writer.writerow(row)
    return out.getvalue()


def test_ingest_reads_renamed_headers_eu_dates_and_decimal_comma_like_the_practice_layout(practice_case):
    ingest("practice")
    expected = query_rows(PRACTICE_TABLES)
    write_ledger(practice_case, _eu_ledger())
    summary = {}

    ingest("practice", summary=summary)

    assert query_rows(PRACTICE_TABLES) == expected
    ledger = summary["ledger"]
    assert ledger["delimiter"] == ";"
    assert ledger["columns"]["entry_number"] == "Journal No"
    assert ledger["columns"]["posting_date"] == "Entry Date"
    assert ledger["columns"]["memo"] == "Description"
    assert ledger["date_format"] == "dmy" and "first part above 12" in ledger["date_evidence"]
    assert ledger["decimal"] == ","
    written = json.loads((practice_case / "state" / "ingest_summary.json").read_text())
    assert written["ledger"]["columns"] == ledger["columns"]


def test_ingest_reads_thousands_separators_parentheses_and_currency(practice_case):
    text = (MINI_LEDGER.replace("EXP 001 Expenses,100.50,", 'EXP 001 Expenses,"$1,100.50",')
            .replace("ACCRUED 001 Accrued expenses,,120.50", 'ACCRUED 001 Accrued expenses,,"1,120.50 USD"')
            .replace("Cash,,5.25,", "Cash,,(5.25),"))
    write_ledger(practice_case, text)

    ingest("practice")

    assert query_rows("SELECT line_id, debit, credit FROM ledger_lines WHERE line_id IN ('L-001', 'L-003', 'L-005') "
                      "ORDER BY line_id") == [["L-001", "1100.5", "0"], ["L-003", "0", "1120.5"],
                                              ["L-005", "0", "-5.25"]]


def test_ingest_reads_one_signed_amount_column_and_iso_dates(practice_case):
    rows = list(csv.reader(io.StringIO(MINI_LEDGER)))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(rows[0][:9] + ["Amount"] + rows[0][11:])
    for row in rows[1:]:
        m, d, y = row[4].split("/")
        row[4] = f"{y}-{m}-{d}"
        amount = row[9] or "-" + row[10]
        writer.writerow(row[:9] + [amount] + row[11:])
    ingest("practice")
    expected = query_rows(PRACTICE_TABLES)
    write_ledger(practice_case, out.getvalue())

    ingest("practice")

    assert query_rows(PRACTICE_TABLES) == expected


def test_ingest_numbers_lines_in_file_order_when_the_ledger_has_no_line_column(practice_case):
    rows = list(csv.reader(io.StringIO(MINI_LEDGER)))
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows([r[:1] + r[2:] for r in rows])
    write_ledger(practice_case, out.getvalue())

    summary = {}
    ingest("practice", summary=summary)

    assert "line" in summary["ledger"]["absent"]
    assert query_rows("SELECT entry_number, line, line_id FROM ledger_lines ORDER BY line_id") == [
        ["JE-0001", "1", "L-001"], ["JE-0001", "2", "L-002"], ["JE-0001", "3", "L-003"],
        ["JE-0002", "1", "L-004"], ["JE-0002", "2", "L-005"]]


def test_ingest_stops_naming_a_required_column_no_header_means(practice_case):
    write_ledger(practice_case, MINI_LEDGER.replace("Posting date", "Wann"))

    with pytest.raises(ValueError, match=r"no column found for posting_date.*AUDIT_CLUE_LEDGER_COLUMNS"):
        ingest("practice")


def test_ingest_takes_a_column_named_by_the_operator(practice_case, monkeypatch):
    ingest("practice")
    expected = query_rows(PRACTICE_TABLES)
    write_ledger(practice_case, MINI_LEDGER.replace("Posting date", "Wann"))
    monkeypatch.setenv("AUDIT_CLUE_LEDGER_COLUMNS", '{"posting_date": "Wann"}')

    ingest("practice")

    assert query_rows(PRACTICE_TABLES) == expected


def test_ingest_stops_when_no_date_shows_the_day_month_order_and_takes_the_answer(practice_case, monkeypatch):
    write_ledger(practice_case, MINI_LEDGER.replace("01/31/2025", "01/02/2025").replace("02/01/2025", "03/02/2025"))

    with pytest.raises(ValueError, match=r"'Posting date'.*AUDIT_CLUE_DATE_ORDER"):
        ingest("practice")
    monkeypatch.setenv("AUDIT_CLUE_DATE_ORDER", "dmy")
    ingest("practice")
    assert query_rows("SELECT DISTINCT posting_date FROM ledger_lines ORDER BY 1") == [["2025-02-01"], ["2025-02-03"]]


def test_ingest_takes_the_day_month_order_from_another_date_column(practice_case):
    rows = list(csv.reader(io.StringIO(MINI_LEDGER.replace("01/31/2025", "01/02/2025").replace("02/01/2025",
                                                                                               "03/02/2025"))))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(rows[0] + ["Document date"])
    for row in rows[1:]:
        writer.writerow(row + ["25.01.2025"])
    write_ledger(practice_case, out.getvalue())
    summary = {}

    ingest("practice", summary=summary)

    assert summary["ledger"]["date_format"] == "dmy"
    assert "'Document date'" in summary["ledger"]["date_evidence"]


def test_ingest_rejects_dates_that_contradict_each_other(practice_case):
    write_ledger(practice_case, MINI_LEDGER.replace("02/01/2025", "13/02/2025"))

    with pytest.raises(ValueError, match="contradict"):
        ingest("practice")


def test_ingest_stops_when_no_amount_shows_the_decimal_separator(practice_case, monkeypatch):
    text = MINI_LEDGER
    for value in ("100.50", "20.00", "120.50", "5.25"):
        text = text.replace(value, '"1,' + value.split(".")[0].zfill(3) + '"')
    write_ledger(practice_case, text)

    with pytest.raises(ValueError, match="AUDIT_CLUE_DECIMAL"):
        ingest("practice")
    monkeypatch.setenv("AUDIT_CLUE_DECIMAL", ".")
    ingest("practice")
    assert query_rows("SELECT sum(debit) FROM ledger_lines") == [["3125"]]


def test_ingest_finds_staff_columns_and_file_by_meaning(practice_case):
    company = practice_case / "records" / "company"
    text = (company / "staff-directory.csv").read_text().replace("Person ID,Employee no,Name",
                                                                 "Staff ID,Employee number,Full name")
    (company / "staff-directory.csv").unlink()
    (company / "employees.csv").write_text(text)
    summary = {}

    ingest("practice", summary=summary)

    assert query_rows("SELECT person_id, employee_no, name FROM staff ORDER BY person_id") == [
        ["p-001", "1001", "Ann Preparer"], ["p-002", "1002", "Bob Approver"]]
    assert summary["records"]["staff"]["renamed"] == {"person_id": "Staff ID", "employee_no": "Employee number",
                                                      "name": "Full name"}
    assert "employees.csv" in summary["records"]["staff"]["found_by"]
