"""Load a dataset's ledger and records CSVs into its persistent chDB database."""

import csv
import re
import zipfile
from pathlib import Path

from chdb import session as chs

from auditclue.config import case_dir

PREAMBLE_SCAN_LINES = 12

# Ledger header -> (column name, ClickHouse type, expression over the raw String column).
LEDGER_COLUMNS = [
    ("Entry number", "entry_number", "String", "{c}"),
    ("Line", "line", "UInt32", "toUInt32OrZero({c})"),
    ("Line ID", "line_id", "String", "{c}"),
    ("Parent line ID", "parent_line_id", "String", "{c}"),
    ("Posting date", "posting_date", "Date", "toDate(parseDateTimeBestEffortUS({c}))"),
    ("Source", "source", "LowCardinality(String)", "{c}"),
    ("Document number", "document_number", "String", "{c}"),
    ("Memo", "memo", "String", "{c}"),
    ("Account", "account", "LowCardinality(String)", "{c}"),
    ("Debit", "debit", "Decimal(18, 2)", "toDecimal64OrZero({c}, 2)"),
    ("Credit", "credit", "Decimal(18, 2)", "toDecimal64OrZero({c}, 2)"),
    ("Preparer", "preparer", "String", "{c}"),
    ("Approver", "approver", "String", "{c}"),
    ("Status", "status", "LowCardinality(String)", "{c}"),
    ("Company", "company", "LowCardinality(String)", "{c}"),
    ("Company code", "company_code", "LowCardinality(String)", "{c}"),
    ("Preparer ID", "preparer_id", "String", "{c}"),
    ("Approver ID", "approver_id", "String", "{c}"),
]

# Tables whose source file is not a folder-level all.csv/list.csv.
NAMED_RECORD_FILES = {
    "staff": "company/staff-directory.csv",
    "suppliers": "company/supplier-list.csv",
    "customers": "company/customer-list.csv",
    "records_index": "index.csv",
}
FOLDER_RECORD_FILES = ("all.csv", "list.csv")


def snake_case(name: str) -> str:
    snake = re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_") or "column"
    return f"c_{snake}" if snake[0].isdigit() else snake


def _quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _locate_header(path: Path) -> tuple[dict[str, str], int]:
    """Return the preamble key/values and the 0-based line number of the header row.

    The header is the first line after a blank line, or line 1 if there is no blank
    line among the first PREAMBLE_SCAN_LINES lines.
    """
    with open(path, newline="", encoding="utf-8-sig") as f:
        head = [line for _, line in zip(range(PREAMBLE_SCAN_LINES), f)]
    blank = next((i for i, line in enumerate(head) if not line.strip()), None)
    if blank is None:
        return {}, 0
    preamble = {row[0]: row[1] if len(row) > 1 else "" for row in csv.reader(head[:blank]) if row}
    return preamble, blank + 1


def read_record_csv(path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Read a records CSV: (preamble key/values, data rows keyed by header)."""
    preamble, header_line = _locate_header(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        for _ in range(header_line):
            next(f)
        rows = [row for row in csv.DictReader(f) if any(row.values())]
    return preamble, rows


def open_db(dataset: str) -> chs.Session:
    """Open the dataset's persistent chDB session (caller closes it)."""
    return chs.Session(str(case_dir(dataset) / "db"))


def _record_files(records: Path) -> dict[str, Path]:
    """Map table name -> records CSV for the files present."""
    found = {table: records / rel for table, rel in NAMED_RECORD_FILES.items()}
    for folder in sorted(p for p in records.iterdir() if p.is_dir()):
        source = next((folder / n for n in FOLDER_RECORD_FILES if (folder / n).is_file()), None)
        if source is not None:
            found.setdefault(snake_case(folder.name), source)
    return {table: path for table, path in found.items() if path.is_file()}


def _load_ledger(db: chs.Session, ledger: Path) -> None:
    raw_structure = ", ".join(f"{_ident(header)} String" for header, *_ in LEDGER_COLUMNS)
    columns = ", ".join(f"{name} {ch_type}" for _, name, ch_type, _ in LEDGER_COLUMNS)
    selects = ", ".join(expr.format(c=_ident(header)) for header, _, _, expr in LEDGER_COLUMNS)
    db.query(f"CREATE TABLE ledger_lines ({columns}) ENGINE = MergeTree ORDER BY (entry_number, line)")
    db.query(
        f"INSERT INTO ledger_lines SELECT {selects} "
        f"FROM file({_quote(str(ledger))}, 'CSVWithNames', {_quote(raw_structure)})"
    )


def _build_entries(db: chs.Session) -> None:
    db.query(
        "CREATE TABLE entries (entry_number String, posting_date Date, source String, "
        "document_number String, memo String, amount Decimal(18, 2), preparer_id String, "
        "approver_id String, accounts Array(String)) ENGINE = MergeTree ORDER BY entry_number"
    )
    db.query(
        "INSERT INTO entries SELECT entry_number, min(posting_date), "
        "toString(argMin(source, line)), argMin(document_number, line), argMin(memo, line), "
        "toDecimal64(sum(debit), 2), argMin(preparer_id, line), argMin(approver_id, line), "
        "arrayDistinct(arrayMap(t -> t.2, arraySort(groupArray((line, toString(account)))))) "
        "FROM ledger_lines GROUP BY entry_number"
    )


def _load_record_table(db: chs.Session, table: str, path: Path) -> None:
    _, header_line = _locate_header(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        for _ in range(header_line):
            next(f)
        headers = next(csv.reader(f), [])
    names: list[str] = []
    for header in headers:
        base = name = snake_case(header)
        suffix = 2
        while name in names:
            name, suffix = f"{base}_{suffix}", suffix + 1
        names.append(name)
    if not names:
        return
    structure = ", ".join(f"{_ident(name)} String" for name in names)
    all_blank = " AND ".join(f"{_ident(name)} = ''" for name in names)
    db.query(f"CREATE TABLE {_ident(table)} ({structure}) ENGINE = MergeTree ORDER BY tuple()")
    db.query(
        f"INSERT INTO {_ident(table)} SELECT * FROM file({_quote(str(path))}, 'CSV', {_quote(structure)}) "
        f"WHERE NOT ({all_blank}) "
        f"SETTINGS input_format_csv_skip_first_lines = {header_line + 1}, "
        "input_format_csv_allow_variable_number_of_columns = 1"
    )


def _unzip_records_if_missing(case: Path) -> None:
    records, archive = case / "records", case / "raw" / "records.zip"
    if archive.is_file() and not any(records.iterdir()):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(records)


def ingest(dataset: str) -> dict[str, int]:
    """Rebuild the dataset's tables from raw/ledger.csv.gz and records/; return row counts."""
    case = case_dir(dataset)
    _unzip_records_if_missing(case)
    record_files = _record_files(case / "records")
    db = open_db(dataset)
    try:
        for table in ["ledger_lines", "entries", *NAMED_RECORD_FILES, *record_files]:
            db.query(f"DROP TABLE IF EXISTS {_ident(table)}")
        _load_ledger(db, case / "raw" / "ledger.csv.gz")
        _build_entries(db)
        for table, path in record_files.items():
            _load_record_table(db, table, path)
        tables = ["ledger_lines", "entries", *record_files]
        return {
            table: int(db.query(f"SELECT count() FROM {_ident(table)}", "CSV").data().strip())
            for table in tables
            if db.query(f"EXISTS TABLE {_ident(table)}", "CSV").data().strip() == "1"
        }
    finally:
        db.close()
