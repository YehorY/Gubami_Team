"""Small helpers for building and reading chDB queries."""

import json

from chdb import session as chs

# 64-bit integers and decimals come back as JSON numbers, not strings.
_JSON_SETTINGS = " SETTINGS output_format_json_quote_64bit_integers = 0, output_format_json_quote_decimals = 0"


def quote(text: str) -> str:
    """A ClickHouse string literal."""
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def ident(name: str) -> str:
    """A ClickHouse identifier."""
    return "`" + name.replace("`", "``") + "`"


def rows(db: chs.Session, sql: str) -> list[dict]:
    """Run a SELECT and return its rows as dicts."""
    data = db.query(sql + _JSON_SETTINGS, "JSONEachRow").data()
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def scalar(db: chs.Session, sql: str):
    """Run a SELECT that returns one row with one column and return that value."""
    result = rows(db, sql)
    if len(result) != 1 or len(result[0]) != 1:
        raise ValueError(f"expected one value, got {result!r}")
    return next(iter(result[0].values()))


def table_exists(db: chs.Session, table: str) -> bool:
    return bool(scalar(db, f"SELECT count() FROM system.tables WHERE database = currentDatabase() AND name = {quote(table)}"))


def columns(db: chs.Session, table: str) -> list[str]:
    found = rows(
        db,
        f"SELECT name FROM system.columns WHERE database = currentDatabase() AND table = {quote(table)} ORDER BY position",
    )
    return [row["name"] for row in found]


def count(db: chs.Session, table: str) -> int:
    return int(scalar(db, f"SELECT count() FROM {ident(table)}"))
