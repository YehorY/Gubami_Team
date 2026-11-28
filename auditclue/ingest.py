"""Load a dataset's ledger and records CSVs into its persistent chDB database."""

import csv
import gc
import json
import re
import time
import zipfile
from pathlib import Path

from chdb import session as chs

from auditclue.config import case_dir

# Ledger header -> (column name, ClickHouse type, expression over the raw String column,
# regex a non-blank raw value must match, or None).
AMOUNT = r"^-?[0-9]{1,16}(\.[0-9]{1,2})?$"
LEDGER_COLUMNS = [
    ("Entry number", "entry_number", "String", "{c}", None),
    ("Line", "line", "UInt32", "toUInt32OrZero({c})", r"^[0-9]{1,9}$"),
    ("Line ID", "line_id", "String", "{c}", None),
    ("Parent line ID", "parent_line_id", "String", "{c}", None),
    ("Posting date", "posting_date", "Date", "toDate(parseDateTimeBestEffortUS({c}))", None),
    ("Source", "source", "LowCardinality(String)", "{c}", None),
    ("Document number", "document_number", "String", "{c}", None),
    ("Memo", "memo", "String", "{c}", None),
    ("Account", "account", "LowCardinality(String)", "{c}", None),
    ("Debit", "debit", "Decimal(18, 2)", "toDecimal64OrZero({c}, 2)", AMOUNT),
    ("Credit", "credit", "Decimal(18, 2)", "toDecimal64OrZero({c}, 2)", AMOUNT),
    ("Preparer", "preparer", "String", "{c}", None),
    ("Approver", "approver", "String", "{c}", None),
    ("Status", "status", "LowCardinality(String)", "{c}", None),
    ("Company", "company", "LowCardinality(String)", "{c}", None),
    ("Company code", "company_code", "LowCardinality(String)", "{c}", None),
    ("Preparer ID", "preparer_id", "String", "{c}", None),
    ("Approver ID", "approver_id", "String", "{c}", None),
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


def _split_header(rows: list[list[str]], path: Path) -> tuple[dict[str, str], int]:
    """Return the preamble key/values and the index of the header row in rows.

    A blank row ends a preamble only if every row before it is a key,value pair
    (at most two fields) and a header follows it; otherwise row 0 is the header.
    """
    blank = next((i for i, row in enumerate(rows) if not row), None)
    if blank is None or any(len(row) > 2 for row in rows[:blank]):
        return {}, 0
    header = next((i for i in range(blank + 1, len(rows)) if rows[i]), None)
    if header is None:
        return {}, 0
    has_data = any(rows[header + 1 :])
    if not has_data and all(len(row) == len(rows[header]) for row in rows[:blank]):
        raise ValueError(f"{path}: ambiguous header: rows before the blank line may be a preamble or data")
    preamble = {row[0]: row[1] if len(row) > 1 else "" for row in rows[:blank]}
    return preamble, header


def _parse_record_csv(path: Path) -> tuple[dict[str, str], list[str], list[list[str]]]:
    """Parse a records CSV into (preamble, header, data rows padded to the header width)."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    if not any(rows):
        raise ValueError(f"{path}: records file is empty")
    preamble, header_index = _split_header(rows, path)
    header = rows[header_index]
    if len(set(header)) != len(header):
        raise ValueError(f"{path}: duplicate column names in header {header}")
    data = []
    for line_no, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not any(row):
            continue
        if len(row) > len(header):
            raise ValueError(f"{path}: line {line_no} has {len(row)} fields, header has {len(header)}")
        data.append(row + [""] * (len(header) - len(row)))
    return preamble, header, data


def read_record_csv(path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Read a records CSV: (preamble key/values, data rows keyed by header)."""
    preamble, header, data = _parse_record_csv(path)
    return preamble, [dict(zip(header, row)) for row in data]


def open_db(dataset: str) -> chs.Session:
    """Open the dataset's persistent chDB session (caller closes it)."""
    path = str(case_dir(dataset) / "db")
    gc.collect()
    for attempt in range(3):
        try:
            return chs.Session(path)
        except RuntimeError:
            if attempt == 2:
                raise
            gc.collect()
            time.sleep(0.05 * (attempt + 1))
    raise AssertionError("unreachable")


def _record_files(records: Path) -> dict[str, Path]:
    """Map table name -> records CSV for the files present."""
    found = {table: records / rel for table, rel in NAMED_RECORD_FILES.items()}
    for folder in sorted(p for p in records.iterdir() if p.is_dir()):
        source = next((folder / n for n in FOLDER_RECORD_FILES if (folder / n).is_file()), None)
        if source is not None:
            found.setdefault(snake_case(folder.name), source)
    return {table: path for table, path in found.items() if path.is_file()}


def _ledger_source(ledger: Path) -> str:
    raw_structure = ", ".join(f"{_ident(header)} String" for header, *_ in LEDGER_COLUMNS)
    return f"file({_quote(str(ledger))}, 'CSVWithNames', {_quote(raw_structure)})"


def _check_ledger(db: chs.Session, ledger: Path) -> None:
    """Raise ValueError if a non-blank numeric ledger value would not parse exactly."""
    if not ledger.is_file():
        raise FileNotFoundError(f"ledger file not found: {ledger}")
    checked = [(header, pattern) for header, *_, pattern in LEDGER_COLUMNS if pattern]
    selects = []
    for i, (header, pattern) in enumerate(checked):
        bad = f"({_ident(header)} != '' AND NOT match({_ident(header)}, {_quote(pattern)}))"
        selects += [
            f"countIf({bad}) AS bad_{i}",
            f"groupUniqArrayIf(5)({_ident(header)}, {bad}) AS sample_{i}",
        ]
    query = f"SELECT {', '.join(selects)} FROM {_ledger_source(ledger)}"
    result = json.loads(db.query(query, "JSONEachRow").data())
    errors = [
        f"column {header!r}: {result[f'bad_{i}']} malformed values, e.g. {sorted(result[f'sample_{i}'])}"
        for i, (header, _) in enumerate(checked)
        if int(result[f"bad_{i}"])
    ]
    if errors:
        raise ValueError(f"{ledger}: " + "; ".join(errors))


def _load_ledger(db: chs.Session, ledger: Path) -> None:
    columns = ", ".join(f"{name} {ch_type}" for _, name, ch_type, _, _ in LEDGER_COLUMNS)
    selects = ", ".join(expr.format(c=_ident(header)) for header, _, _, expr, _ in LEDGER_COLUMNS)
    db.query(f"CREATE TABLE ledger_lines ({columns}) ENGINE = MergeTree ORDER BY (entry_number, line)")
    db.query(f"INSERT INTO ledger_lines SELECT {selects} FROM {_ledger_source(ledger)}")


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


def _column_names(headers: list[str]) -> list[str]:
    names: list[str] = []
    for header in headers:
        base = name = snake_case(header)
        suffix = 2
        while name in names:
            name, suffix = f"{base}_{suffix}", suffix + 1
        names.append(name)
    return names


def _load_record_table(db: chs.Session, table: str, header: list[str], data: list[list[str]]) -> None:
    structure = ", ".join(f"{_ident(name)} String" for name in _column_names(header))
    db.query(f"CREATE TABLE {_ident(table)} ({structure}) ENGINE = MergeTree ORDER BY tuple()")
    if data:
        values = ", ".join("(" + ", ".join(_quote(value) for value in row) + ")" for row in data)
        db.query(f"INSERT INTO {_ident(table)} VALUES {values}")


def _unzip_records_if_missing(case: Path) -> None:
    records, archive = case / "records", case / "raw" / "records.zip"
    if archive.is_file() and not any(records.iterdir()):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(records)


def _drop_all_tables(db: chs.Session) -> None:
    tables = db.query("SELECT name FROM system.tables WHERE database = currentDatabase()", "CSV")
    for name in csv.reader(tables.data().splitlines()):
        db.query(f"DROP TABLE IF EXISTS {_ident(name[0])}")


def ingest(dataset: str, db: chs.Session | None = None) -> dict[str, int]:
    """Rebuild the dataset's database from raw/ledger.csv.gz and records/; return row counts.

    Inputs are validated before anything is dropped, so a bad input leaves the old tables intact.
    When an existing `db` session is supplied, it is reused and left open for the caller.
    """
    case = case_dir(dataset)
    ledger = case / "raw" / "ledger.csv.gz"
    _unzip_records_if_missing(case)
    records = {table: _parse_record_csv(path) for table, path in _record_files(case / "records").items()}
    owns_db = db is None
    if db is None:
        db = open_db(dataset)
    try:
        _check_ledger(db, ledger)
        _drop_all_tables(db)
        _load_ledger(db, ledger)
        _build_entries(db)
        for table, (_, header, data) in records.items():
            _load_record_table(db, table, header, data)
        return {
            table: int(db.query(f"SELECT count() FROM {_ident(table)}", "CSV").data().strip())
            for table in ["ledger_lines", "entries", *records]
        }
    finally:
        if owns_db:
            db.close()
