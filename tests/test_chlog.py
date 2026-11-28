"""The ClickHouse query journal (auditclue.chlog): transparent, never breaking a query, readable by CLI and API."""

import json

import pytest
from chdb import session as chs

from auditclue import chlog


@pytest.fixture(scope="module")
def raw():
    db = chs.Session()
    db.query("CREATE TABLE t (a UInt32, b String) ENGINE = MergeTree ORDER BY a")
    db.query("INSERT INTO t SELECT number, toString(number) FROM numbers(100)")
    yield db
    db.close()


def labelled_query(db):
    return db.query("SELECT a FROM t WHERE a < 5 ORDER BY a", "JSONEachRow")


def test_same_result_and_journal_row(raw, tmp_path):
    db = chlog.JournaledSession(raw, tmp_path / chlog.JOURNAL)
    got = labelled_query(db)
    want = raw.query("SELECT a FROM t WHERE a < 5 ORDER BY a", "JSONEachRow")
    assert type(got) is type(want)
    assert got.data() == want.data()
    rows = chlog.read_journal(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["label"].endswith("test_chlog:labelled_query")
    assert row["sql"] == "SELECT a FROM t WHERE a < 5 ORDER BY a"
    assert row["rows"] == 5 and row["ms"] >= 0 and row["error"] is None
    assert row["rows_read"] is not None and row["bytes_read"] is not None


def test_explicit_label_whitespace_and_truncation(raw, tmp_path):
    db = chlog.JournaledSession(raw, tmp_path / chlog.JOURNAL)
    db.query("SELECT\n   1\n\tAS x", "CSV", label="mine")
    long_sql = "SELECT length('" + "x" * 3000 + "')"
    db.query(long_sql, "CSV")
    first, second = chlog.read_journal(tmp_path)
    assert first["label"] == "mine" and first["sql"] == "SELECT 1 AS x"
    assert len(second["sql"]) == chlog.SQL_MAX and second["sql"].endswith("...")


def test_errors_reraised_and_recorded(raw, tmp_path):
    db = chlog.JournaledSession(raw, tmp_path / chlog.JOURNAL)
    with pytest.raises(Exception) as info:
        db.query("SELECT * FROM no_such_table")
    with pytest.raises(type(info.value)):
        raw.query("SELECT * FROM no_such_table")
    (row,) = chlog.read_journal(tmp_path)
    assert row["error"] and row["rows"] is None


def test_unwritable_journal_never_breaks_a_query(raw, tmp_path):
    db = chlog.JournaledSession(raw, tmp_path / "missing" / "dir" / chlog.JOURNAL)
    assert db.query("SELECT 41 + 1", "CSV").data().strip() == "42"
    blocked = tmp_path / "isdir"
    blocked.mkdir()
    db = chlog.JournaledSession(raw, blocked)  # a directory where the file should be
    assert db.query("SELECT 7", "CSV").data().strip() == "7"


def test_turned_off(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_QUERY_LOG", "0")
    assert chlog.wrap(raw, tmp_path) is raw


def test_helpers_skipped_in_label(raw, tmp_path):
    from auditclue.leads import query_rows

    db = chlog.JournaledSession(raw, tmp_path / chlog.JOURNAL)
    assert len(query_rows(db, "SELECT a FROM t")) == 100
    assert chlog.read_journal(tmp_path)[0]["label"].endswith("test_chlog:test_helpers_skipped_in_label")


def test_summary_and_torn_lines(tmp_path):
    lines = [json.dumps({"label": f"l{i}", "sql": f"q{i}", "ms": float(i), "rows": i}) for i in range(15)]
    (tmp_path / chlog.JOURNAL).write_text("\n".join(lines) + "\n{torn", encoding="utf-8")
    rows = chlog.read_journal(tmp_path)
    summary = chlog.summarise(rows)
    assert summary["count"] == 15 and summary["total_ms"] == 105.0
    assert [s["label"] for s in summary["slowest"]] == [f"l{i}" for i in range(14, 4, -1)]
    assert chlog.by_label(rows)[0] == ("l14", 1, 14.0)


def test_stats_and_engine_view(raw, tmp_path):
    db = chlog.JournaledSession(raw, tmp_path / chlog.JOURNAL)
    stats = chlog.write_stats(db, tmp_path)
    assert stats["version"] and stats["engine"] == chlog.ENGINE
    assert {"name": "t", "rows": 100} == {k: v for k, v in
                                          next(t for t in stats["tables"] if t["name"] == "t").items()
                                          if k in ("name", "rows")}
    assert chlog.read_journal(tmp_path) == []  # stats queries are not journaled
    db.query("SELECT 1", "CSV")
    view = chlog.engine_view(tmp_path)
    assert view["engine"] == "ClickHouse (chDB embedded)" and view["version"] == stats["version"]
    assert view["queries"]["count"] == 1 and view["tables"][0].keys() == {"name", "rows", "bytes"}


def test_engine_view_without_files(tmp_path):
    assert chlog.engine_view(tmp_path) == {"engine": chlog.ENGINE, "version": None, "tables": [],
                                           "queries": {"count": 0, "total_ms": 0, "slowest": []},
                                           "ledger_lines": None}


# ---------------------------------------------------------------- GET /engine (auditclue.api)

def _engine_client(tmp_path, monkeypatch, *, state_dir=None):
    import shutil
    from pathlib import Path

    from fastapi.testclient import TestClient

    from auditclue.api import create_app
    from auditclue.config import Settings

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
    run_dir = tmp_path / "run"
    golden = Path(__file__).parent / "golden"
    shutil.copytree(golden, run_dir, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    token = "ui-token-for-tests-0123456789"
    app = create_app(run_dir, run_dir / "records", run_dir / "documents",
                     Settings(token="tok-secret", gemini_keys=[], ui_token=token))
    if state_dir is not None:
        app.state.engine_state_dir = state_dir
    client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    return client, {"Authorization": f"Bearer {token}"}


def test_engine_route_needs_auth_and_serves_journal(raw, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    db = chlog.JournaledSession(raw, state / chlog.JOURNAL)
    chlog.write_stats(db, state)
    db.query("SELECT count() FROM t", "CSV")
    client, auth = _engine_client(tmp_path, monkeypatch, state_dir=state)
    assert client.get("/engine").status_code == 401
    body = client.get("/engine", headers=auth).json()
    assert body["engine"] == "ClickHouse (chDB embedded)" and body["version"]
    assert {"name": "t", "rows": 100} in [{"name": t["name"], "rows": t["rows"]} for t in body["tables"]]
    assert body["queries"]["count"] == 1
    assert body["queries"]["slowest"][0]["sql"] == "SELECT count() FROM t"
    assert set(body) == {"engine", "version", "tables", "queries", "ledger_lines"}


def test_engine_route_defaults_to_snapshot_dataset(tmp_path, monkeypatch):
    client, auth = _engine_client(tmp_path, monkeypatch)
    response = client.get("/engine", headers=auth)
    assert response.status_code == 200  # golden snapshot names a dataset; its state dir is empty here
    assert response.json()["queries"]["count"] == 0
