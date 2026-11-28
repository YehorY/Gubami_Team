"""Query journal for the embedded ClickHouse (chDB) database: what the pipeline asked and what it cost.

`ingest.open_db` returns a `JournaledSession`: the chDB session with every `query` timed and appended as one
JSON line to `data/<dataset>/state/clickhouse_queries.jsonl`:

    {"ts", "pid", "label", "sql", "ms", "rows", "rows_read", "bytes_read", "error"}

`label` is the calling module:function (generic helpers such as `query_rows` skipped) unless `label=` is given;
`sql` is whitespace-collapsed and cut at SQL_MAX characters; `rows` is the result's row count and
`rows_read`/`bytes_read` what ClickHouse read from storage. The wrapper returns chDB's own result object and
re-raises chDB's own exceptions; a journal that cannot be written is skipped silently. The journal is a side
file: the pipeline never reads it, it is in no export and in no fingerprint. Set AUDIT_CLUE_QUERY_LOG=0 to
turn it off.

`write_stats` stores table row counts and on-disk sizes (from system.parts) in `clickhouse_stats.json` next to
it, at ingest time, so `GET /engine` can answer without opening the database (chDB allows one process per
database path; a second one fails while the loop runs).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

JOURNAL = "clickhouse_queries.jsonl"
STATS = "clickhouse_stats.json"
SQL_MAX = 2000
ROTATE_BYTES = 64 * 1024 * 1024  # the journal moves to .1 beyond this (one old generation kept)
ENGINE = "ClickHouse (chDB embedded)"
# Generic helpers that run a caller's SQL: the label names their caller instead.
HELPERS = frozenset({"query", "sql", "_query", "_query_json", "_file_order", "file_order", "query_rows"})
_WS = re.compile(r"\s+")


def enabled() -> bool:
    return os.environ.get("AUDIT_CLUE_QUERY_LOG", "1").strip().lower() not in ("0", "false", "no", "off")


def normalise_sql(sql: str) -> str:
    sql = str(sql)
    text = _WS.sub(" ", sql[: SQL_MAX * 4]).strip()  # a bounded slice: an ingest INSERT ... VALUES can be megabytes
    return text if len(text) <= SQL_MAX and len(sql) <= SQL_MAX * 4 else text[: SQL_MAX - 3] + "..."


def caller_label(depth: int = 2) -> str:
    """module:function of the first frame outside this module and outside the generic helpers."""
    try:
        frame = sys._getframe(depth)
    except ValueError:
        return "?"
    while frame is not None:
        module = frame.f_globals.get("__name__", "?")
        func = frame.f_code.co_name
        if module != __name__ and func not in HELPERS:
            return f"{module.removeprefix('auditclue.')}:{func}"
        frame = frame.f_back
    return "?"


def _counter(result: Any, name: str) -> int | None:
    try:
        return int(getattr(result, name)())
    except Exception:  # noqa: BLE001 - an older chDB or a result without counters
        return None


class JournaledSession:
    """A chDB session that journals each query. Everything but `query`/`sql` is the session's own."""

    def __init__(self, session: Any, journal: Path | None):
        self._session = session
        self._journal = journal

    def query(self, sql, *args, label: str | None = None, **kwargs):
        if self._journal is None:
            return self._session.query(sql, *args, **kwargs)
        start = time.perf_counter()
        try:
            result = self._session.query(sql, *args, **kwargs)
        except BaseException as exc:
            self._record(sql, label, start, None, type(exc).__name__)
            raise
        self._record(sql, label, start, result, None)
        return result

    sql = query

    def _record(self, sql, label: str | None, start: float, result: Any, error: str | None) -> None:
        try:
            ms = (time.perf_counter() - start) * 1000.0
            row = {"ts": round(time.time(), 3), "pid": os.getpid(), "label": label or caller_label(3),
                   "sql": normalise_sql(sql), "ms": round(ms, 3),
                   "rows": _counter(result, "rows_read") if result is not None else None,
                   "rows_read": _counter(result, "storage_rows_read") if result is not None else None,
                   "bytes_read": _counter(result, "storage_bytes_read") if result is not None else None,
                   "error": error}
            line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            try:
                if self._journal.stat().st_size > ROTATE_BYTES:
                    os.replace(self._journal, self._journal.with_name(self._journal.name + ".1"))
            except OSError:
                pass
            with open(self._journal, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:  # noqa: BLE001 - the journal must never break a query  # nosec B110
            pass

    def close(self) -> None:
        self._session.close()

    def __getattr__(self, name: str):
        return getattr(self._session, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def wrap(session: Any, state_dir: Path) -> Any:
    """`session` journaled into `state_dir/JOURNAL`, or `session` itself when the journal is turned off."""
    return JournaledSession(session, state_dir / JOURNAL) if enabled() else session


# ---------------------------------------------------------------- reading (CLI, API)

_READ_CACHE: dict[str, tuple[tuple, list[dict]]] = {}  # path -> ((mtime_ns, size), rows): one per journal


def read_journal(state_dir: Path) -> list[dict]:
    """The journal's rows; torn or invalid lines are skipped. Re-parsed only when the file changed."""
    path = Path(state_dir) / JOURNAL
    try:
        st = path.stat()
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    cached = _READ_CACHE.get(str(path))
    if cached is not None and cached[0] == key:
        return list(cached[1])
    rows = _parse_journal(path)
    _READ_CACHE[str(path)] = (key, rows)
    return list(rows)


def _parse_journal(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("ms"), (int, float)):
                    rows.append(row)
    except OSError:
        pass
    return rows


def summarise(rows: list[dict], top: int = 10) -> dict:
    """{count, total_ms, slowest: [{label, ms, rows, sql}]} over journal rows."""
    slowest = sorted(rows, key=lambda r: -float(r["ms"]))[:top]
    return {"count": len(rows), "total_ms": round(sum(float(r["ms"]) for r in rows), 1),
            "slowest": [{"label": r.get("label"), "ms": round(float(r["ms"]), 1), "rows": r.get("rows"),
                         "sql": r.get("sql")} for r in slowest]}


def by_label(rows: list[dict]) -> list[tuple[str, int, float]]:
    """(label, count, total ms), most expensive first."""
    totals: dict[str, list] = {}
    for r in rows:
        t = totals.setdefault(str(r.get("label")), [0, 0.0])
        t[0] += 1
        t[1] += float(r["ms"])
    return sorted(((k, n, round(ms, 1)) for k, (n, ms) in totals.items()), key=lambda x: (-x[2], x[0]))


# ---------------------------------------------------------------- engine stats

def _raw(db: Any) -> Any:
    return db._session if isinstance(db, JournaledSession) else db


def collect_stats(db: Any) -> dict:
    """Version and per-table rows / on-disk bytes (system.tables) of the current database; not journaled."""
    db = _raw(db)
    version = db.query("SELECT version()", "CSV").data().strip().strip('"')
    data = db.query(
        "SELECT name, total_rows AS rows, total_bytes AS bytes, engine FROM system.tables "
        "WHERE database = currentDatabase() AND NOT is_temporary ORDER BY name", "JSONEachRow",
    ).data()
    tables = []
    for line in data.splitlines():
        if line.strip():
            t = json.loads(line)
            tables.append({"name": t["name"], "rows": int(t["rows"] or 0), "bytes": int(t["bytes"] or 0),
                           "engine": t["engine"]})
    ledger = next((t["rows"] for t in tables if t["name"] == "ledger_lines"), None)
    return {"engine": ENGINE, "version": version, "tables": tables, "ledger_lines": ledger,
            "written_at": round(time.time(), 3)}


def write_stats(db: Any, state_dir: Path) -> dict | None:
    """collect_stats into state_dir/STATS (atomically); None (and nothing written) if that fails."""
    try:
        stats = collect_stats(db)
        path = Path(state_dir) / STATS
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return stats
    except Exception:  # noqa: BLE001 - stats are for display only
        return None


def read_stats(state_dir: Path) -> dict | None:
    try:
        stats = json.loads((Path(state_dir) / STATS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return stats if isinstance(stats, dict) else None


def engine_view(state_dir: Path, top: int = 10) -> dict:
    """The `GET /engine` body, from the stats file and the journal only (the database is never opened)."""
    stats = read_stats(state_dir) or {}
    tables = [{"name": t.get("name"), "rows": t.get("rows"), "bytes": t.get("bytes")}
              for t in stats.get("tables") or [] if isinstance(t, dict)]
    return {"engine": ENGINE, "version": stats.get("version"), "tables": tables,
            "queries": summarise(read_journal(state_dir), top), "ledger_lines": stats.get("ledger_lines")}


# ---------------------------------------------------------------- `python -m auditclue.run clickhouse <dataset>`

def _size(n: int | None) -> str:
    if n is None:
        return "-"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def report(dataset: str, top: int = 10) -> list[str]:
    """Engine version, tables (rows, on-disk size) and the journal's totals and slowest queries, as lines.

    Opens the database to refresh the stats file; if another process holds it (the loop), the last stats
    file is shown instead."""
    from auditclue.config import case_dir
    from auditclue.ingest import open_db

    state = case_dir(dataset) / "state"
    lines: list[str] = []
    try:
        db = open_db(dataset)
    except Exception as exc:  # noqa: BLE001 - chDB allows one process per database path
        db = None
        lines.append(f"database busy or missing ({type(exc).__name__}); showing the stats written at ingest")
    if db is not None:
        try:
            write_stats(db, state)
        finally:
            db.close()
    stats = read_stats(state) or {}
    lines.append(f"engine   {ENGINE}, version {stats.get('version') or '?'}")
    lines.append(f"database {case_dir(dataset) / 'db'}")
    lines.append(f"{'table':<24}{'engine':<12}{'rows':>12}{'on disk':>12}")
    for t in stats.get("tables") or []:
        lines.append(f"{t['name']:<24}{t.get('engine') or '':<12}{t['rows']:>12,}{_size(t.get('bytes')):>12}")
    rows = read_journal(state)
    summary = summarise(rows, top)
    read = sum(int(r.get("rows_read") or 0) for r in rows)
    lines.append(f"journal  {state / JOURNAL}: {summary['count']} queries, {summary['total_ms'] / 1000:.2f} s, "
                 f"{read:,} rows read from storage, {sum(1 for r in rows if r.get('error'))} failed")
    if rows:
        lines.append(f"by caller (top {top}): count, total ms")
        for label, n, ms in by_label(rows)[:top]:
            lines.append(f"  {ms:>10.1f} ms {n:>6}x  {label}")
        lines.append(f"slowest {top} queries:")
        for s in summary["slowest"]:
            lines.append(f"  {s['ms']:>10.1f} ms {s['rows'] if s['rows'] is not None else '-':>8} rows  "
                         f"{s['label']}  {s['sql'][:110]}")
    return lines
