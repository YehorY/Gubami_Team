"""S0 checks on what `ingest()` loaded: nothing lost, keys unique, and the ledger's own integrity."""

import csv
import gzip
import io

from chdb import session as chs

from auditclue.checks import CheckList
from auditclue.config import case_dir
from auditclue.sql import count, rows

LEDGER_TABLES = ("ledger_lines", "entries")


def _raw_ledger_rows(dataset: str) -> int:
    """Data rows in raw/ledger.csv.gz, counted with a CSV reader (quoted newlines included)."""
    with gzip.open(case_dir(dataset) / "raw" / "ledger.csv.gz", "rb") as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        return sum(1 for row in reader if row) - 1  # minus the header


def check_ingest(db: chs.Session, dataset: str, loaded: dict[str, int]) -> dict:
    checks = CheckList("S0")
    lines = count(db, "ledger_lines")
    entries = count(db, "entries")
    summary: dict = {"status": "running", "tables": {}, "metrics": {}}

    raw_rows = _raw_ledger_rows(dataset)
    checks.error("raw_rows_loaded", raw_rows == lines, f"{raw_rows} rows in file, {lines} loaded")

    dup = rows(db, "SELECT line_id, count() AS n FROM ledger_lines GROUP BY line_id HAVING n > 1 ORDER BY n DESC LIMIT 10")
    checks.error("line_id_unique", not dup, f"{len(dup)}+ duplicated Line IDs" if dup else "", dup)

    distinct_entries = rows(db, "SELECT uniqExact(entry_number) AS n FROM ledger_lines")[0]["n"]
    checks.error(
        "entries_cover_lines", distinct_entries == entries, f"{distinct_entries} entry numbers in lines, {entries} entries"
    )

    unbalanced = rows(
        db,
        "SELECT entry_number, toFloat64(sum(debit)) AS total_debit, toFloat64(sum(credit)) AS total_credit "
        "FROM ledger_lines GROUP BY entry_number HAVING sum(debit) != sum(credit) ORDER BY entry_number",
    )
    checks.warn("entries_balanced", not unbalanced, f"{len(unbalanced)} entries with debits != credits", unbalanced)

    mixed = rows(
        db,
        "SELECT entry_number, groupUniqArray(preparer_id) AS preparers, groupUniqArray(approver_id) AS approvers "
        "FROM ledger_lines GROUP BY entry_number "
        "HAVING uniqExact(preparer_id) > 1 OR uniqExact(approver_id) > 1 ORDER BY entry_number",
    )
    checks.warn("one_preparer_and_approver_per_entry", not mixed, f"{len(mixed)} entries with mixed people", mixed)

    by_source = rows(
        db,
        "SELECT source, count() AS entries, toFloat64(sum(amount)) AS amount FROM entries GROUP BY source ORDER BY entries DESC",
    )
    span = rows(db, "SELECT toString(min(posting_date)) AS first, toString(max(posting_date)) AS last FROM entries")[0]
    summary["metrics"] = {
        "ledger_lines": lines,
        "entries": entries,
        "unbalanced_entries": len(unbalanced),
        "posting_dates": span,
        "entries_by_source": {row["source"]: row["entries"] for row in by_source},
        "amount_by_source": {row["source"]: round(row["amount"], 2) for row in by_source},
        "record_tables": {table: n for table, n in loaded.items() if table not in LEDGER_TABLES},
    }
    summary["tables"] = dict(loaded)
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary
