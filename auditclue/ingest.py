"""Load a dataset's ledger and records CSVs into its persistent chDB database.

The ledger's columns are found by the meaning of their headers (`LEDGER_ALIASES`: "Journal No", "Entry Date",
"Description", "GL Account", ... as well as the practice names), its dates and amounts by the formats its own
values show (`auditclue.parsing`). A required column that no header means, a date column whose day/month order no
value shows, or an amount column whose decimal separator no value shows stops the ingest with a message naming it;
nothing is guessed. A human answers through the environment:

- AUDIT_CLUE_LEDGER_COLUMNS='{"memo": "Buchungstext", "source": ""}' maps a meaning to a header ("" = absent);
- AUDIT_CLUE_DATE_ORDER=dmy|mdy, AUDIT_CLUE_DECIMAL=.|, settle an order or separator the data does not show;
- AUDIT_CLUE_AMOUNT_SIGNS=as_written|credits_negative|signed settles how one amount column's signs read when the
  entries' balance does not show it (task 52).

What was mapped and detected (and the evidence) is printed and written to state/ingest_summary.json. Malformed
values (a non-date, a non-amount, a line number that is no number) fail loudly with samples.
"""

import csv
import gzip
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

from chdb import session as chs

from auditclue import chlog
from auditclue import parsing
from auditclue.config import case_dir

# Practice ledger header -> (column name, ClickHouse type, expression over the raw String column,
# regex a non-blank raw value must match, or None). Dates and amounts are parsed by auditclue.parsing.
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

# Meaning -> header aliases (normalised: lower case, punctuation as single spaces), most specific first.
LEDGER_ALIASES: dict[str, tuple[str, ...]] = {
    "entry_number": ("entry number", "entry no", "entry nr", "entry id", "journal entry number", "journal entry no",
                     "journal entry id", "journal number", "journal no", "journal nr", "journal id", "je number",
                     "je no", "je id", "jnl no", "voucher number", "voucher no", "transaction number",
                     "transaction no", "transaction id", "gl entry number", "entry"),
    "line": ("line", "line no", "line number", "line nr", "line num", "line item", "line item no", "posting line",
             "item no", "seq", "sequence"),
    "line_id": ("line id", "journal line id", "entry line id", "line item id", "line key"),
    "parent_line_id": ("parent line id", "parent line", "parent id", "original line id"),
    "posting_date": ("posting date", "post date", "posted date", "posted on", "date posted", "gl date",
                     "accounting date", "booking date", "entry date", "journal date", "transaction date",
                     "effective date", "date"),
    "source": ("source", "journal source", "source code", "source journal", "journal", "journal type", "journal name",
               "ledger", "subledger", "sub ledger", "module", "book"),
    "document_number": ("document number", "document no", "document nr", "doc number", "doc no", "document",
                        "reference", "reference number", "reference no", "ref", "ref no", "external reference",
                        "source document", "source document number"),
    "memo": ("memo", "description", "line description", "journal description", "text", "line text", "posting text",
             "narrative", "narration", "comment", "comments", "details", "explanation"),
    "account": ("account", "gl account", "ledger account", "account number", "account no", "account code",
                "gl account number", "gl code", "nominal", "nominal account"),
    "account_name": ("account name", "account description", "gl account name", "account title"),
    "debit": ("debit", "debit amount", "debits", "dr", "dr amount", "debit value", "amount debit", "debit lc"),
    "credit": ("credit", "credit amount", "credits", "cr", "cr amount", "credit value", "amount credit", "credit lc"),
    "amount": ("amount", "signed amount", "net amount", "amount lc", "local amount", "amount in local currency",
               "value", "posting amount"),
    "side": ("dr cr", "debit credit", "d c", "dc", "debit credit indicator", "dr cr indicator", "side", "sign"),
    "preparer": ("preparer", "prepared by", "created by", "entered by", "posted by", "preparer name", "creator",
                 "user", "user name"),
    "approver": ("approver", "approved by", "authorised by", "authorized by", "approver name", "released by"),
    "status": ("status", "posting status", "entry status", "journal status", "state"),
    "company": ("company", "company name", "entity", "entity name", "legal entity"),
    "company_code": ("company code", "entity code", "company id", "entity id", "company no"),
    "preparer_id": ("preparer id", "prepared by id", "created by id", "entered by id", "posted by id",
                    "preparer employee id", "preparer person id", "user id", "creator id"),
    "approver_id": ("approver id", "approved by id", "authorised by id", "authorized by id", "approver employee id",
                    "approver person id", "released by id"),
}
REQUIRED = ("entry_number", "posting_date", "account", "memo", "source")
OVERRIDE_COLUMNS = "AUDIT_CLUE_LEDGER_COLUMNS"
OVERRIDE_DATE_ORDER = "AUDIT_CLUE_DATE_ORDER"
OVERRIDE_DECIMAL = "AUDIT_CLUE_DECIMAL"
OVERRIDE_SIGNS = "AUDIT_CLUE_AMOUNT_SIGNS"  # task 52: as_written | credits_negative | signed
SIGN_CONVENTIONS = ("as_written", "credits_negative", "signed")
SIGN_BALANCE_SHARE = 0.95  # of the entries that tell the readings apart, the share that must balance
# task 71: a stop names a sign convention as `recommended` (which an agent may apply without a human) only when the
# favoured reading balances >= 99% of at least 200 telling entries and the other <= 5%; otherwise a human decides
SIGN_RECOMMEND_SHARE, SIGN_RECOMMEND_OTHER, SIGN_RECOMMEND_MIN = 0.99, 0.05, 200
SIGN_RECOMMEND_RULE = (f"a value is recommended only when one reading balances >= {SIGN_RECOMMEND_SHARE:.0%} of at "
                       f"least {SIGN_RECOMMEND_MIN} telling entries and the other <= {SIGN_RECOMMEND_OTHER:.0%}")
SUMMARY_FILE = "ingest_summary.json"
STOP_FILE = "ingest_stop.json"  # task 64: why the last ingest stopped, machine-readable (removed by a clean ingest)
# task 56: the operator overrides every process must read alike (a different value in the sender's terminal gives a
# different payload and fingerprint, so every send is skipped): written at ingest, checked at prepare
OVERRIDE_REGISTER_COLUMNS = "AUDIT_CLUE_REGISTER_COLUMNS"
CHECKED_SETTINGS = (OVERRIDE_COLUMNS, OVERRIDE_DATE_ORDER, OVERRIDE_DECIMAL, OVERRIDE_SIGNS, OVERRIDE_REGISTER_COLUMNS)
SETTINGS_KEY = "settings"
DELIMITERS = (",", ";", "\t", "|")
LEDGER_FILES = ("ledger.csv.gz", "ledger.csv")
LEDGER_HEADER_MAX_CHARS = 65_536  # task 31: a header line without a newline must not be read whole
RECORDS_ZIP_MAX_BYTES = 512 * 1024 * 1024  # task 31: uncompressed cap for raw/records.zip (decompression bomb)
RECORDS_ZIP_MAX_FILES = 20_000

# Tables whose source file is not a folder-level all.csv/list.csv.
NAMED_RECORD_FILES = {
    "staff": "company/staff-directory.csv",
    "suppliers": "company/supplier-list.csv",
    "customers": "company/customer-list.csv",
    "records_index": "index.csv",
}
FOLDER_RECORD_FILES = ("all.csv", "list.csv")
# When the named file is missing: a CSV whose file name says what it is (searched under records/company first).
RECORD_FILE_WORDS = {
    "staff": re.compile(r"staff|employee|personnel|people|headcount", re.I),
    "suppliers": re.compile(r"supplier|vendor|creditor", re.I),
    "customers": re.compile(r"customer|client|debtor", re.I),
}
# Record table -> canonical column -> header aliases (snake case), used only when the canonical column is absent.
RECORD_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "staff": {
        "person_id": ("person_id", "person", "staff_id", "user_id", "personnel_id", "id"),
        "employee_no": ("employee_no", "employee_number", "employee_nr", "employee_id", "personnel_number",
                        "personnel_no", "payroll_number", "payroll_no", "staff_number", "staff_no"),
        "name": ("name", "full_name", "employee_name", "staff_name", "person_name", "display_name"),
        "title": ("title", "job_title", "position", "job", "designation", "role_title"),
        "department": ("department", "dept", "function", "division"),
        "manager": ("manager", "manager_id", "reports_to", "line_manager", "supervisor", "manager_person_id"),
    },
    "suppliers": {
        "supplier_id": ("supplier_id", "vendor_id", "supplier_no", "supplier_number", "vendor_no", "vendor_number",
                        "supplier_code", "vendor_code", "id"),
        "name": ("name", "supplier_name", "vendor_name", "company_name", "legal_name"),
    },
    "customers": {
        "customer_id": ("customer_id", "client_id", "customer_no", "customer_number", "client_no", "client_number",
                        "customer_code", "debtor_id", "id"),
        "name": ("name", "customer_name", "client_name", "company_name", "legal_name"),
    },
}


def snake_case(name: str) -> str:
    snake = re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_") or "column"
    return f"c_{snake}" if snake[0].isdigit() else snake


def _quote(text: str) -> str:
    """A ClickHouse string literal for any text (company file values reach SQL only through here)."""
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _ident(name: str) -> str:
    """A ClickHouse quoted identifier for any name (ledger headers reach SQL only through here). ClickHouse reads
    backslash escapes inside backticks, so the backslash is escaped first: a header ending in `\\` must not close
    the quote early and turn the rest of the statement into SQL from the file (task 31)."""
    return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"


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
    """Open the dataset's persistent chDB session (caller closes it); its queries are journaled (auditclue.chlog)."""
    case = case_dir(dataset)
    return chlog.wrap(chs.Session(str(case / "db")), case / "state")


def _record_files(records: Path) -> tuple[dict[str, Path], dict[str, str]]:
    """(table name -> records CSV for the files present, table -> why a file other than the named one was used)."""
    found = {table: records / rel for table, rel in NAMED_RECORD_FILES.items()}
    why: dict[str, str] = {}
    for table, words in RECORD_FILE_WORDS.items():
        if found[table].is_file():
            continue
        pool = sorted((records / "company").glob("*.csv")) if (records / "company").is_dir() else []
        pool += sorted(p for p in records.rglob("*.csv") if p not in pool)
        taken = {p.resolve() for p in found.values() if p.is_file()}
        match = next((p for p in pool if words.search(p.stem) and p.resolve() not in taken), None)
        if match is not None:
            found[table] = match
            why[table] = f"{NAMED_RECORD_FILES[table]} not found; read {match.relative_to(records)} by its file name"
    for folder in sorted(p for p in records.iterdir() if p.is_dir()):
        source = next((folder / n for n in FOLDER_RECORD_FILES if (folder / n).is_file()), None)
        if source is not None:
            found.setdefault(snake_case(folder.name), source)
    return {table: path for table, path in found.items() if path.is_file()}, why


# ---------------------------------------------------------------- the ledger's layout


def _norm_header(text: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", text.lower().replace("#", " number ")).split())


def _ledger_path(case: Path) -> Path:
    for name in LEDGER_FILES:
        if (case / "raw" / name).is_file():
            return case / "raw" / name
    raise FileNotFoundError(f"ledger file not found: {case / 'raw' / LEDGER_FILES[0]}")


def _read_header(ledger: Path) -> tuple[list[str], str]:
    opener = gzip.open if ledger.suffix == ".gz" else open
    with opener(ledger, "rt", encoding="utf-8-sig", newline="") as f:
        first = f.readline(LEDGER_HEADER_MAX_CHARS + 1)
    if len(first) > LEDGER_HEADER_MAX_CHARS:
        raise ValueError(f"{ledger}: the ledger header line is longer than {LEDGER_HEADER_MAX_CHARS} characters")
    if not first.strip():
        raise ValueError(f"{ledger}: the ledger has no header line")
    unquoted = re.sub(r'"[^"]*"', "", first)
    delimiter = max(DELIMITERS, key=lambda d: (unquoted.count(d), d == ","))
    header = next(csv.reader(io.StringIO(first), delimiter=delimiter))
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise ValueError(f"{ledger}: duplicate column names in the ledger header {header}")
    return header, delimiter


def map_ledger_columns(header: list[str], override: dict[str, str] | None = None) -> tuple[dict[str, str], dict]:
    """(meaning -> header, report) for a ledger header. Raises ValueError naming each required meaning that no
    header has, or a header that two meanings would claim. `override` maps a meaning to a header ("" = absent)."""
    override = dict(override or {})
    unknown = [m for m in override if m not in LEDGER_ALIASES]
    if unknown:
        raise ValueError(f"{OVERRIDE_COLUMNS}: unknown meaning(s) {unknown}; known: {sorted(LEDGER_ALIASES)}")
    by_norm: dict[str, str] = {}
    for h in header:
        by_norm.setdefault(_norm_header(h), h)
    mapping: dict[str, str] = {}
    also: dict[str, list[str]] = {}
    for meaning, header_name in override.items():
        if header_name and header_name not in header:
            raise ValueError(f"{OVERRIDE_COLUMNS}: header {header_name!r} for {meaning} is not in the ledger header "
                             f"{header}")
        if header_name:
            mapping[meaning] = header_name
        elif meaning in ("entry_number", "posting_date"):  # task 46: every line needs both
            raise ValueError(f"{OVERRIDE_COLUMNS}: {meaning} cannot be absent; name its header in {header}")
    claimed = set(mapping.values())
    for meaning, aliases in LEDGER_ALIASES.items():
        if meaning in override:
            continue
        hits = [by_norm[a] for a in aliases if a in by_norm and by_norm[a] not in claimed]
        if hits:
            mapping[meaning] = hits[0]
            claimed.add(hits[0])
            if len(hits) > 1:
                also[meaning] = hits[1:]
    # a side indicator only means something next to a single amount column
    if "side" in mapping and "amount" not in mapping:
        mapping.pop("side")
    if "debit" in mapping and "credit" in mapping:
        for extra in ("amount", "side"):
            if extra in mapping and extra not in override:
                also.setdefault(extra, []).insert(0, mapping.pop(extra))
    missing = [m for m in REQUIRED if m not in mapping and m not in override]
    if not ({"debit", "credit"} <= set(mapping) or "amount" in mapping):
        missing.append("debit and credit (or one signed amount)")
    if missing:
        unused = [h for h in header if h not in claimed]
        raise IngestStop(
            "ledger: no column found for " + ", ".join(missing) + f". Ledger header: {header}. Name the column with "
            f"{OVERRIDE_COLUMNS}='{{\"<meaning>\": \"<header>\"}}' (\"\" if the ledger has none); meanings: "
            + ", ".join(sorted(LEDGER_ALIASES)), setting=OVERRIDE_COLUMNS,
            evidence=f"no header matched {', '.join(missing)}; headers not matched to any meaning: {unused}",
            candidates=[{"value": json.dumps({m: h}), "means": f"column {h!r} is the {m}",
                         "evidence": "an unmatched header (a human must look at its values)"}
                        for m in missing if m in LEDGER_ALIASES for h in unused]
            + [{"value": json.dumps({m: ""}), "means": f"the ledger has no {m} column",
                "evidence": "allowed only for an optional meaning"} for m in missing if m in LEDGER_ALIASES])
    ignored = [h for h in header if h not in set(mapping.values())]
    report = {"columns": {m: mapping[m] for m in LEDGER_ALIASES if m in mapping},
              "absent": [m for m in LEDGER_ALIASES if m not in mapping
                         and m not in ("amount", "side", "account_name", "debit", "credit")],
              "ignored": ignored,
              "also_matched": {m: hs for m, hs in also.items() if hs}}
    return mapping, report


class IngestStop(parsing.FormatUnclear):
    """Task 64: an ingest stop an operator (or the agent operating the tool) resolves with one setting. `stop` is
    {setting, evidence, candidates: [{value, means, evidence}], recommended}; `recommended` is a value only when the
    data clearly favour it (the agent may then apply it), else None (a human must say which)."""

    def __init__(self, message: str, *, setting: str, evidence: str, candidates: list[dict],
                 recommended: str | None = None):
        super().__init__(message)
        self.stop = {"setting": setting, "evidence": evidence, "candidates": candidates, "recommended": recommended}


def _ledger_source(ledger: Path, header: list[str]) -> str:
    raw_structure = ", ".join(f"{_ident(h)} String" for h in header)
    return f"file({_quote(str(ledger))}, 'CSVWithNames', {_quote(raw_structure)})"


def _csv_settings(delimiter: str) -> str:
    return f"SETTINGS format_csv_delimiter = {_quote(delimiter)}"


def _query_json(db: chs.Session, sql: str) -> dict:
    return json.loads(db.query(sql, "JSONEachRow").data())


def _detect(db: chs.Session, ledger: Path, header: list[str], delimiter: str, mapping: dict[str, str]) -> dict:
    """Date format of the posting date (evidence from other date columns when it shows none) and the decimal
    separator of the amount columns. Raises when the data contradict themselves or do not tell."""
    date_cols = [mapping["posting_date"]] + [h for h in header if "date" in _norm_header(h).split()
                                             and h not in mapping.values()]
    amount_cols = [mapping[m] for m in ("debit", "credit", "amount") if m in mapping]
    selects = []
    for i, h in enumerate(date_cols):
        selects += [f"{expr} AS d{i}_{j}" for j, expr in enumerate(parsing.date_stats_sql(_ident(h)))]
    for i, h in enumerate(amount_cols):
        selects += [f"{expr} AS a{i}_{j}" for j, expr in enumerate(parsing.amount_stats_sql(_ident(h)))]
    row = _query_json(db, f"SELECT {', '.join(selects)} FROM {_ledger_source(ledger, header)} "  # nosec B608 # headers via _ident, path/delimiter via _quote
                          f"{_csv_settings(delimiter)}")
    n_date = len(parsing.date_stats_sql("x"))
    stats = [[row[f"d{i}_{j}"] for j in range(n_date)] for i in range(len(date_cols))]
    fmt, evidence = parsing.date_format(stats[0], date_cols[0])
    if fmt is None:
        order = (os.environ.get(OVERRIDE_DATE_ORDER) or "").strip().lower()
        for other, other_stats in zip(date_cols[1:], stats[1:]):
            try:
                other_fmt, other_evidence = parsing.date_format(other_stats, other)
            except ValueError:
                continue
            if other_fmt in ("dmy", "mdy"):
                fmt, evidence = other_fmt, f"{evidence}; order taken from column {other!r} ({other_evidence})"
                break
        if fmt is None and order in ("dmy", "mdy"):
            fmt, evidence = order, f"{evidence}; order given by {OVERRIDE_DATE_ORDER}={order}"
        if fmt is None:
            raise IngestStop(
                f"ledger column {date_cols[0]!r}: {evidence}, and no other date column shows it. Ask which it is and "
                f"set {OVERRIDE_DATE_ORDER}=dmy (day first) or {OVERRIDE_DATE_ORDER}=mdy (month first)",
                setting=OVERRIDE_DATE_ORDER, evidence=f"column {date_cols[0]!r}: {evidence}; no other date column "
                                                      "shows the order",
                candidates=[{"value": "dmy", "means": "day first (03/04 = 3 April)",
                             "evidence": "no value has a day above 12 in either place"},
                            {"value": "mdy", "means": "month first (03/04 = 4 March)",
                             "evidence": "no value has a day above 12 in either place"}])
    n_amount = len(parsing.amount_stats_sql("x"))
    amount_stats = [[row[f"a{i}_{j}"] for j in range(n_amount)] for i in range(len(amount_cols))]
    try:
        decimal, decimal_evidence = parsing.decimal_separator(amount_stats, amount_cols)
    except parsing.FormatUnclear as exc:
        given = (os.environ.get(OVERRIDE_DECIMAL) or "").strip()
        if given not in (".", ","):
            raise IngestStop(f"ledger: {exc}. Ask which it is and set {OVERRIDE_DECIMAL}=. or "
                             f"{OVERRIDE_DECIMAL}=,", setting=OVERRIDE_DECIMAL, evidence=str(exc),
                             candidates=[{"value": ".", "means": "1,234 is one thousand two hundred thirty-four",
                                          "evidence": "the values do not tell"},
                                         {"value": ",", "means": "1,234 is one point two three four",
                                          "evidence": "the values do not tell"}]) from None
        decimal, decimal_evidence = given, f"{exc}; separator given by {OVERRIDE_DECIMAL}={given}"
    return {"date_column": date_cols[0], "date_format": fmt, "date_evidence": evidence,
            "decimal": decimal, "decimal_evidence": decimal_evidence}


class LedgerLayout:
    """How to read one ledger file: its header, delimiter, column meanings and value formats."""

    def __init__(self, db: chs.Session, ledger: Path):
        self.path = ledger
        self.header, self.delimiter = _read_header(ledger)
        override = os.environ.get(OVERRIDE_COLUMNS)
        try:
            override_map = json.loads(override) if override else {}
        except ValueError as exc:
            raise ValueError(f"{OVERRIDE_COLUMNS} is not JSON: {exc}") from None
        self.mapping, self.report = map_ledger_columns(self.header, override_map)
        self.formats = _detect(db, ledger, self.header, self.delimiter, self.mapping)
        self.credits_negated = False

    def decide_signs(self, db: chs.Session) -> None:
        """After _check_ledger (a malformed value is named first): settle the sign convention (task 52)."""
        self.formats.update(self._sign_convention(db))
        if "side" in self.mapping and "amount" in self.mapping and not {"debit", "credit"} <= set(self.mapping):
            self.formats["side_sign"] = ("credits written as negative amounts" if self.credits_negated
                                         else "amounts signed per line, on the side given")

    def _sign_convention(self, db: chs.Session) -> dict:
        """Task 52: how a single amount column's signs read, decided by the one evidence that cannot be confused:
        entries balance (per entry, debits = credits). With a side column, two readings exist — `as_written` (the
        amount on its side; a negative is a reversal on that side) and `credits_negative` (credits written as
        negative amounts) — and the one under which at least SIGN_BALANCE_SHARE of the entries that tell them apart
        balance is taken. Without a side column a signed amount (+ debit, - credit) must balance the same way.
        Otherwise ingest stops and names AUDIT_CLUE_AMOUNT_SIGNS. Debit/credit columns: the balance is reported."""
        entry = f"trimBoth({self.col('entry_number')})"
        given = (os.environ.get(OVERRIDE_SIGNS) or "").strip().lower()
        if given and given not in SIGN_CONVENTIONS:
            raise ValueError(f"{OVERRIDE_SIGNS}={given!r}: expected one of {', '.join(SIGN_CONVENTIONS)}")
        two_columns = {"debit", "credit"} <= set(self.mapping)
        if two_columns:
            d, c = (f"ifNull({self.amount(m)}, toDecimal64(0, 2))" for m in ("debit", "credit"))
        else:
            v = f"ifNull({self.amount('amount')}, toDecimal64(0, 2))"
            if self.col("side"):
                cs = self.credit_side()
                d, c = f"if({cs}, toDecimal64(0, 2), {v})", f"if({cs}, {v}, toDecimal64(0, 2))"
            else:
                d, c = f"if({v} > 0, {v}, toDecimal64(0, 2))", f"if({v} < 0, -{v}, toDecimal64(0, 2))"
        # a: debits = credits as written; b: debits = minus the credit-side amounts (credits written negative)
        row = _query_json(db, "SELECT count() AS n, countIf(d = c) AS a, countIf(d = -c) AS b, "  # nosec B608 # headers via _ident, values via _quote
                              "countIf(d = c AND d = -c) AS both, arraySlice(arraySort(groupArrayIf(e, d != c)), 1, 5) AS not_a, "
                              "arraySlice(arraySort(groupArrayIf(e, d != -c)), 1, 5) AS not_b FROM (SELECT e, "
                              f"sum(dl) AS d, sum(cl) AS c FROM (SELECT {entry} AS e, {d} AS dl, {c} AS cl FROM "
                              f"{self.source()} {self.settings()}) GROUP BY e)")
        n, a, b, both = (int(row[k]) for k in ("n", "a", "b", "both"))
        tell = n - both  # entries balanced under both readings (all zero) tell nothing
        a_only, b_only = a - both, b - both

        def share(k: int) -> str:
            return f"{k} of {tell} entries balance"

        if two_columns:
            unbalanced = "" if a_only == tell else ", not e.g. " + ", ".join(row["not_a"])
            return {"sign_convention": "debit_credit_columns", "sign_evidence": f"{share(a_only)}{unbalanced}"}
        if not self.col("side"):
            evidence = f"{share(a_only)} with + as debit and - as credit"
            if given == "signed":
                return {"sign_convention": "signed", "sign_evidence": f"{evidence}; given by {OVERRIDE_SIGNS}=signed"}
            if tell == 0 or a_only >= SIGN_BALANCE_SHARE * tell:
                return {"sign_convention": "signed", "sign_evidence": evidence}
            raise IngestStop(
                f"ledger column {self.mapping['amount']!r}: one amount column and no side column, but only {evidence} "
                f"(e.g. not {', '.join(row['not_a'])}); the amounts may be unsigned or the side column "
                f"unnamed. Name the side column with {OVERRIDE_COLUMNS}='{{\"side\": \"<header>\"}}', or, if + debit / "
                f"- credit is right, set {OVERRIDE_SIGNS}=signed", setting=OVERRIDE_SIGNS, evidence=evidence,
                candidates=[{"value": "signed", "means": "+ is a debit, - is a credit", "evidence": evidence}])
        evidence = (f"{share(a_only)} with amounts as written on their side, {share(b_only)} with credits written "
                    f"as negative amounts")
        if given in ("as_written", "credits_negative"):
            chosen, evidence = given, f"{evidence}; given by {OVERRIDE_SIGNS}={given}"
        elif tell == 0:
            chosen = "as_written"  # no credit-side amount: both readings load the same values
        elif a_only >= SIGN_BALANCE_SHARE * tell:
            chosen = "as_written"
        elif b_only >= SIGN_BALANCE_SHARE * tell:
            chosen = "credits_negative"
        else:
            clear = None  # task 64/71: overwhelming evidence only (SIGN_RECOMMEND_RULE): recommended, not taken
            if (tell >= SIGN_RECOMMEND_MIN and max(a_only, b_only) >= SIGN_RECOMMEND_SHARE * tell
                    and min(a_only, b_only) <= SIGN_RECOMMEND_OTHER * tell):
                clear = "as_written" if a_only > b_only else "credits_negative"
            evidence = f"{evidence} ({SIGN_RECOMMEND_RULE}{'' if clear else '; not met: a human decides'})"
            raise IngestStop(
                f"ledger columns {self.mapping['amount']!r}/{self.mapping['side']!r}: the signs do not say which "
                f"convention the export uses — {evidence} (not balanced as written e.g. "
                f"{', '.join(row['not_a'])}; with credits negative e.g. {', '.join(row['not_b'])}). "
                f"Look at a few entries and set {OVERRIDE_SIGNS}=as_written (each amount on its side, a negative is a "
                f"reversal) or {OVERRIDE_SIGNS}=credits_negative (credits written as negative amounts)",
                setting=OVERRIDE_SIGNS, evidence=evidence, recommended=clear,
                candidates=[{"value": "as_written", "means": "each amount on its side; a negative is a reversal",
                             "evidence": share(a_only)},
                            {"value": "credits_negative", "means": "credits written as negative amounts",
                             "evidence": share(b_only)}])
        self.credits_negated = chosen == "credits_negative"
        return {"sign_convention": chosen, "sign_evidence": evidence}

    def source(self) -> str:
        return _ledger_source(self.path, self.header)

    def settings(self) -> str:
        return _csv_settings(self.delimiter)

    def col(self, meaning: str) -> str | None:
        return _ident(self.mapping[meaning]) if meaning in self.mapping else None

    def amount(self, meaning: str) -> str:
        return parsing.amount_sql(self.col(meaning), self.formats["decimal"])

    def date(self) -> str:
        return parsing.date_sql(self.col("posting_date"), self.formats["date_format"])

    def debit_credit(self) -> tuple[str, str]:
        """Nullable Decimal expressions for debit and credit."""
        if "debit" in self.mapping and "credit" in self.mapping:
            return self.amount("debit"), self.amount("credit")
        value = self.amount("amount")
        if self.col("side"):
            credit_side = self.credit_side()
            credit = f"-{value}" if getattr(self, "credits_negated", False) else value
            return (f"if({credit_side}, toDecimal64(0, 2), {value})", f"if({credit_side}, {credit}, "
                                                                      f"toDecimal64(0, 2))")
        return (f"if({value} > 0, {value}, toDecimal64(0, 2))", f"if({value} < 0, -{value}, toDecimal64(0, 2))")

    def credit_side(self) -> str:
        return f"match(lowerUTF8(trimBoth({self.col('side')})), '^(c|cr|credit|h|haben|-1|-)$')"

    def text(self, meaning: str) -> str:
        if meaning == "account" and "account_name" in self.mapping:
            return (f"trimBoth(concat({self.col('account')}, ' ', {self.col('account_name')}))")
        return self.col(meaning) or "''"

    def summary(self) -> dict:
        return {"file": self.path.name, "delimiter": self.delimiter, **self.report, **self.formats}


def _check_ledger(db: chs.Session, layout: LedgerLayout) -> None:
    """Raise ValueError if a non-blank ledger value would not parse exactly (line, dates, amounts)."""
    checks = []  # (header, bad-condition)
    if "line" in layout.mapping:
        c = layout.col("line")
        checks.append((layout.mapping["line"], f"({c} != '' AND NOT match({c}, '^[0-9]{{1,9}}$'))"))
    c = layout.col("posting_date")
    checks.append((layout.mapping["posting_date"], f"(trimBoth({c}) != '' AND isNull({layout.date()}))"))
    checks.append((layout.mapping["posting_date"] + " (blank)", f"(trimBoth({c}) = '')"))
    for meaning in ("debit", "credit", "amount"):
        if meaning in layout.mapping and (meaning == "amount") != ({"debit", "credit"} <= set(layout.mapping)):
            checks.append((layout.mapping[meaning], f"isNull({layout.amount(meaning)})"))
    if "side" in layout.mapping:
        s = layout.col("side")
        checks.append((layout.mapping["side"], f"(NOT match(lowerUTF8(trimBoth({s})), "
                                               f"'^(d|dr|debit|s|soll|c|cr|credit|h|haben|1|\\\\+1|-1|\\\\+|-)$'))"))
    c = layout.col("entry_number")
    checks.append((layout.mapping["entry_number"] + " (blank)", f"(trimBoth({c}) = '')"))
    selects = []
    for i, (header, bad) in enumerate(checks):
        raw = _ident(header.removesuffix(" (blank)"))
        selects += [f"countIf({bad}) AS bad_{i}", f"groupUniqArrayIf(5)({raw}, {bad}) AS sample_{i}"]
    result = _query_json(db, f"SELECT {', '.join(selects)} FROM {layout.source()} {layout.settings()}")  # nosec B608 # headers via _ident, values via _quote
    errors = [
        f"column {header!r}: {result[f'bad_{i}']} malformed values, e.g. {sorted(result[f'sample_{i}'])}"
        for i, (header, _) in enumerate(checks)
        if int(result[f"bad_{i}"])
    ]
    if errors:
        raise ValueError(f"{layout.path}: " + "; ".join(errors))


def _load_ledger(db: chs.Session, layout: LedgerLayout) -> None:
    columns = ", ".join(f"{name} {ch_type}" for _, name, ch_type, _, _ in LEDGER_COLUMNS)
    debit, credit = layout.debit_credit()
    exprs = {
        "posting_date": f"assumeNotNull({layout.date()})",
        "debit": f"assumeNotNull({debit})",
        "credit": f"assumeNotNull({credit})",
    }
    for _, name, _, template, _ in LEDGER_COLUMNS:
        if name in exprs:
            continue
        if name == "line" and "line" in layout.mapping:
            exprs[name] = template.format(c=layout.col("line"))
        elif name != "line":
            exprs[name] = layout.text(name)
    order = [name for _, name, *_ in LEDGER_COLUMNS]
    db.query(f"CREATE TABLE ledger_lines ({columns}) ENGINE = MergeTree ORDER BY (entry_number, line)")
    if "line" in layout.mapping:
        selects = ", ".join(exprs[name] for name in order)
        db.query(f"INSERT INTO ledger_lines SELECT {selects} FROM {layout.source()} {layout.settings()}")  # nosec B608 # headers via _ident
        return
    # no line numbers: number each entry's lines in file order
    inner = ", ".join(f"{exprs[name]} AS {name}" for name in order if name != "line")
    outer = ", ".join("toUInt32(row_number() OVER (PARTITION BY entry_number ORDER BY _row))" if name == "line"
                      else name for name in order)
    db.query(f"INSERT INTO ledger_lines SELECT {outer} FROM (SELECT {inner}, rowNumberInAllBlocks() AS _row "  # nosec B608 # headers via _ident
             f"FROM {layout.source()}) {layout.settings()}, max_threads = 1, input_format_parallel_parsing = 0")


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


# ---------------------------------------------------------------- records


def _column_names(headers: list[str]) -> list[str]:
    names: list[str] = []
    for header in headers:
        base = name = snake_case(header)
        suffix = 2
        while name in names:
            name, suffix = f"{base}_{suffix}", suffix + 1
        names.append(name)
    return names


def record_columns(table: str, headers: list[str]) -> tuple[list[str], dict[str, str]]:
    """(column names, canonical -> header renamed) for a records table: snake-cased headers, with the columns the
    code reads by a fixed name (staff.person_id, suppliers.name, ...) found by meaning when absent."""
    names = _column_names(headers)
    renamed: dict[str, str] = {}
    for canonical, aliases in RECORD_ALIASES.get(table, {}).items():
        if canonical in names:
            continue
        hit = next((a for a in aliases if a in names and a not in RECORD_ALIASES[table]), None)
        if hit is not None:
            i = names.index(hit)
            renamed[canonical] = headers[i]
            names[i] = canonical
    return names, renamed


def _load_record_table(db: chs.Session, table: str, header: list[str], data: list[list[str]]) -> dict[str, str]:
    names, renamed = record_columns(table, header)
    structure = ", ".join(f"{_ident(name)} String" for name in names)
    db.query(f"CREATE TABLE {_ident(table)} ({structure}) ENGINE = MergeTree ORDER BY tuple()")
    if data:
        values = ", ".join("(" + ", ".join(_quote(value) for value in row) + ")" for row in data)
        db.query(f"INSERT INTO {_ident(table)} VALUES {values}")  # nosec B608 # table snake-cased, cells via _quote
    return renamed


def _zip_members(zf: zipfile.ZipFile, archive: Path) -> list[tuple[zipfile.ZipInfo, Path]]:
    """(member, relative target) for every file in the records zip; ValueError, before anything is written, for a
    member that would land outside records/ (absolute, `..`, backslash, drive), a symlink, or a total size or file
    count above the caps (task 31: zip slip and decompression bombs)."""
    out, total = [], 0
    infos = zf.infolist()
    if len(infos) > RECORDS_ZIP_MAX_FILES:
        raise ValueError(f"{archive.name}: {len(infos)} members, more than {RECORDS_ZIP_MAX_FILES}")
    for info in infos:
        name = info.filename
        parts = name.split("/")
        if (name.startswith("/") or "\\" in name or "\x00" in name or ".." in parts
                or (parts[0][1:2] == ":")):
            raise ValueError(f"{archive.name}: member {name!r} would be written outside records/")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError(f"{archive.name}: member {name!r} is a symbolic link")
        if info.is_dir():
            continue
        total += info.file_size
        if total > RECORDS_ZIP_MAX_BYTES:
            raise ValueError(f"{archive.name}: more than {RECORDS_ZIP_MAX_BYTES} bytes uncompressed")
        out.append((info, Path(*[p for p in parts if p not in ("", ".")])))
    return out


def _unzip_records_if_missing(case: Path) -> None:
    records, archive = case / "records", case / "raw" / "records.zip"
    if archive.is_file() and not any(records.iterdir()):
        root = records.resolve()
        with zipfile.ZipFile(archive) as zf:
            members = _zip_members(zf, archive)
            for info, rel in members:
                target = records / rel
                if not target.resolve().is_relative_to(root):
                    raise ValueError(f"{archive.name}: member {info.filename!r} would be written outside records/")
            written, done, made = 0, [], []
            try:
                for info, rel in members:
                    target = records / rel
                    for parent in reversed(target.relative_to(records).parents[:-1]):
                        if not (records / parent).exists():
                            (records / parent).mkdir()
                            made.append(records / parent)
                    done.append(target)
                    with zf.open(info) as src, open(target, "wb") as dst:
                        while chunk := src.read(1 << 20):  # a member's stated size can lie: count what inflates
                            written += len(chunk)
                            if written > RECORDS_ZIP_MAX_BYTES:
                                raise ValueError(f"{archive.name}: more than {RECORDS_ZIP_MAX_BYTES} bytes "
                                                 f"uncompressed")
                            dst.write(chunk)
            except BaseException:
                for target in done:  # no half-extracted records/: the next ingest would take it as complete
                    target.unlink(missing_ok=True)
                for folder in reversed(made):  # task 52: nor an empty folder it made (records/ is then not empty)
                    folder.rmdir()
                raise


def _drop_all_tables(db: chs.Session) -> None:
    tables = db.query("SELECT name FROM system.tables WHERE database = currentDatabase()", "CSV")
    for name in csv.reader(tables.data().splitlines()):
        db.query(f"DROP TABLE IF EXISTS {_ident(name[0])}")


def _record_report(table: str, header: list[str], renamed: dict[str, str]) -> dict:
    names, _ = record_columns(table, header)
    missing = [c for c in RECORD_ALIASES.get(table, {}) if c not in names]
    return {"renamed": renamed, "missing": missing}


def _print_summary(summary: dict) -> None:
    ledger = summary["ledger"]
    lines = [f"ingest: ledger {ledger['file']} (delimiter {ledger['delimiter']!r})",
             "  columns: " + ", ".join(f"{m}={h!r}" for m, h in ledger["columns"].items())]
    if ledger["absent"]:
        lines.append("  absent (left blank): " + ", ".join(ledger["absent"]))
    if ledger["ignored"]:
        lines.append("  ignored headers: " + ", ".join(repr(h) for h in ledger["ignored"]))
    for meaning, headers in ledger["also_matched"].items():
        lines.append(f"  also matched {meaning}, not used: " + ", ".join(repr(h) for h in headers))
    lines.append(f"  dates ({ledger['date_column']!r}): {ledger['date_format']} - {ledger['date_evidence']}")
    lines.append(f"  amounts: decimal {ledger['decimal']!r} - {ledger['decimal_evidence']}")
    if ledger.get("sign_convention"):
        lines.append(f"  signs: {ledger['sign_convention']} - {ledger['sign_evidence']}")
    for table, info in summary["records"].items():
        parts = [info["file"]]
        if info.get("found_by"):
            parts.append(info["found_by"])
        if info["renamed"]:
            parts.append("columns by meaning: " + ", ".join(f"{c}={h!r}" for c, h in info["renamed"].items()))
        if info["missing"]:
            parts.append("WARNING no column for " + ", ".join(info["missing"]))
        if len(parts) > 1:
            lines.append(f"  records {table}: " + "; ".join(parts))
    print("\n".join(lines), file=sys.stderr)


def ingest(dataset: str, *, summary: dict | None = None) -> dict[str, int]:
    """Rebuild the dataset's database from raw/ledger.csv.gz and records/; return row counts.

    Inputs are validated before anything is dropped, so a bad input leaves the old tables intact. What was mapped
    and detected is printed (stderr), written to state/ingest_summary.json and put into `summary` when given.
    """
    case = case_dir(dataset)
    ledger = _ledger_path(case)
    _unzip_records_if_missing(case)
    files, found_by = _record_files(case / "records")
    records = {table: _parse_record_csv(path) for table, path in files.items()}
    db = open_db(dataset)
    stop_path = case / "state" / STOP_FILE
    stop_path.unlink(missing_ok=True)
    try:
        try:
            layout = LedgerLayout(db, ledger)
            _check_ledger(db, layout)
            layout.decide_signs(db)
        except IngestStop as exc:  # task 64: the stop, machine-readable for `status` and the alerts
            stop_path.parent.mkdir(parents=True, exist_ok=True)
            stop_path.write_text(json.dumps({"dataset": dataset, "message": str(exc), **exc.stop}, indent=1,
                                            ensure_ascii=False) + "\n", encoding="utf-8")
            raise
        _drop_all_tables(db)
        _load_ledger(db, layout)
        _build_entries(db)
        report = {"ledger": layout.summary(), "records": {}}
        for table, (_, header, data) in records.items():
            renamed = _load_record_table(db, table, header, data)
            report["records"][table] = {"file": str(files[table].relative_to(case / "records")),
                                        "found_by": found_by.get(table, ""), **_record_report(table, header, renamed)}
        counts = {
            table: int(db.query(f"SELECT count() FROM {_ident(table)}", "CSV").data().strip())  # nosec B608 # table snake-cased or a constant
            for table in ["ledger_lines", "entries", *records]
        }
        report["counts"] = counts
        report[SETTINGS_KEY] = effective_settings()
        chlog.write_stats(db, case / "state")  # for GET /engine, which never opens the database
        (case / "state" / SUMMARY_FILE).write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        _print_summary(report)
        if summary is not None:
            summary.update(report)
        return counts
    finally:
        db.close()


# ---------------------------------------------------------------- task 56: one set of overrides for every process


class SettingsChanged(ValueError):
    """An operator override differs from the value the database was ingested with (or recorded with)."""


def effective_settings() -> dict[str, str | None]:
    """The five operator overrides as this process sees them (None: not set)."""
    return {name: (os.environ.get(name) if (os.environ.get(name) or "").strip() else None) for name in CHECKED_SETTINGS}


def _blank(value: str | None) -> str:
    text = (value or "").strip()
    try:
        return "" if json.loads(text) in ({}, [], "", None) else text
    except ValueError:
        return text


def _same_setting(a: str | None, b: str | None) -> bool:
    a, b = _blank(a), _blank(b)  # unset, "" and "{}" say the same: no override
    if a == b:
        return True
    try:
        return json.loads(a) == json.loads(b)
    except ValueError:
        return a.lower() == b.lower()


def check_settings(dataset: str) -> None:
    """Stop (SettingsChanged) when an override differs from the one state/ingest_summary.json recorded at ingest. A
    summary written before task 56 has no record: nothing to compare."""
    path = case_dir(dataset) / "state" / SUMMARY_FILE
    if not path.exists():
        return
    try:
        recorded = json.loads(path.read_text(encoding="utf-8")).get(SETTINGS_KEY)
    except (OSError, ValueError, AttributeError) as exc:
        raise SettingsChanged(f"{path} is unreadable ({type(exc).__name__}): the overrides ingest used are unknown; "
                              f"ingest {dataset} again (or restore the file from the backup)") from None
    if recorded is None:
        return  # written before task 56: nothing recorded
    if not isinstance(recorded, dict):
        raise SettingsChanged(f"{path}: '{SETTINGS_KEY}' is not an object; ingest {dataset} again")
    now = effective_settings()
    for name in CHECKED_SETTINGS:
        if name in recorded and not _same_setting(recorded.get(name), now[name]):
            fix = (f"if the register headers changed on purpose, record it: uv run python -m auditclue.run "
                   f"accept-setting {dataset} {name}" if name == OVERRIDE_REGISTER_COLUMNS else
                   f"set it back in .env / this shell, or ingest {dataset} again with the new value")
            raise SettingsChanged(f"{name} is {now[name]!r} in this process but {recorded.get(name)!r} at ingest "
                                  f"({path.name}): every process must read the same value (payload fingerprints "
                                  f"differ otherwise); {fix}")


def accept_setting(dataset: str, name: str) -> tuple[str | None, str | None]:
    """Record this process's value of AUDIT_CLUE_REGISTER_COLUMNS in the ingest summary (a register read after ingest
    may be named later; the four ledger overrides shape the database and need a new ingest). (old, new)."""
    if name != OVERRIDE_REGISTER_COLUMNS:
        raise SettingsChanged(f"only {OVERRIDE_REGISTER_COLUMNS} can be accepted; {name} shapes the database: ingest "
                              "again")
    path = case_dir(dataset) / "state" / SUMMARY_FILE
    summary = json.loads(path.read_text(encoding="utf-8"))
    recorded = summary.get(SETTINGS_KEY) if isinstance(summary.get(SETTINGS_KEY), dict) else effective_settings()
    old, new = recorded.get(name), effective_settings()[name]
    summary[SETTINGS_KEY] = {**recorded, name: new}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return old, new
