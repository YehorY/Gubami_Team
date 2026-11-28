"""scripts/preflight.py: the pure functions, with every socket blocked."""

import base64
import importlib.util
import json
import socket
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preflight.py"
spec = importlib.util.spec_from_file_location("preflight", SCRIPT)
preflight = importlib.util.module_from_spec(spec)
sys.modules["preflight"] = preflight  # dataclasses look the module up while the class is built
spec.loader.exec_module(preflight)

NOW = datetime(2026, 11, 29, 8, 45, tzinfo=UTC)
SECRET = "fake-value-0123456789abcdefXYzz"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("network blocked in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _jwt(payload: dict) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(payload)}.signature-not-checked"


def _full_env(**overrides) -> dict:
    values = {name: f"{name.lower()}-value-{SECRET}" for name, _, _ in preflight.ENV_NAMES}
    values["VONAGE_VERIFY_TO"] = "+491701234567"
    values.update(overrides)
    return values


def _text(results) -> str:
    return preflight.render(results)


def test_mask_never_shows_more_than_length_and_two_characters():
    assert preflight.mask(SECRET) == f"len {len(SECRET)}, ..zz"
    assert preflight.mask("short") == "len 5"
    assert preflight.mask("") == "empty"
    assert preflight.mask_phone("+491701234567") == "+**********67"


def test_env_check_masks_every_value():
    values = _full_env()
    results = preflight.check_env(values, standby=False, env_file_present=True)
    text = _text(results)
    for name, value in values.items():
        assert value not in text
        assert value[:-2] not in text
    assert all(r.status == preflight.PASS for r in results)
    assert preflight.exit_code(results) == 0


def test_env_check_missing_names_and_severity():
    values = _full_env()
    del values["GEMINI_API_KEY_FALLBACK"]
    del values["VONAGE_API_SECRET"]
    by_check = {r.check: r for r in preflight.check_env(values, standby=False, env_file_present=True)}
    assert by_check["env GEMINI_API_KEY_FALLBACK"].status == preflight.WARN
    assert by_check["env VONAGE_API_SECRET"].status == preflight.FAIL
    assert "add VONAGE_API_SECRET" in by_check["env VONAGE_API_SECRET"].fix


def test_env_check_missing_env_file_fails():
    results = preflight.check_env(_full_env(), standby=False, env_file_present=False)
    assert results[0].status == preflight.FAIL and results[0].check == ".env file"


def test_ui_token_rules():
    short = preflight.check_env(_full_env(AUDITCLUE_UI_TOKEN="abc"), standby=False, env_file_present=True)
    assert any(r.check == "UI token length" and r.status == preflight.FAIL for r in short)
    same = preflight.check_env(_full_env(AUDITCLUE_UI_TOKEN=SECRET, AUDIT_CLUE_TOKEN=SECRET), standby=False,
                               env_file_present=True)
    assert any(r.check == "UI token != organiser token" and r.status == preflight.FAIL for r in same)
    assert SECRET not in _text(same)


def test_standby_must_not_hold_the_organiser_token():
    with_token = preflight.check_env(_full_env(), standby=True, env_file_present=True)
    row = next(r for r in with_token if r.check == "env AUDIT_CLUE_TOKEN")
    assert row.status == preflight.FAIL and "PRESENT" in row.detail
    values = _full_env()
    del values["AUDIT_CLUE_TOKEN"]
    without = preflight.check_env(values, standby=True, env_file_present=True)
    assert next(r for r in without if r.check == "env AUDIT_CLUE_TOKEN").status == preflight.PASS


def test_jwt_expiry_parsing():
    exp = int((NOW + timedelta(hours=27)).timestamp())
    assert preflight.jwt_expiry(_jwt({"sub": "team", "exp": exp})) == datetime.fromtimestamp(exp, UTC)
    assert preflight.jwt_expiry(_jwt({"sub": "team"})) is None
    assert preflight.jwt_expiry(_jwt({"exp": True})) is None
    assert preflight.jwt_expiry("not-a-jwt") is None
    assert preflight.jwt_expiry("a.%%%.c") is None


@pytest.mark.parametrize(("hours", "status"), [(-1, "FAIL"), (3, "FAIL"), (8, "WARN"), (27, "PASS")])
def test_token_expiry_thresholds(hours, status):
    token = _jwt({"exp": int((NOW + timedelta(hours=hours)).timestamp())})
    result = preflight.token_expiry_result(token, NOW)
    assert result.status == status
    assert token not in result.detail


def test_token_expiry_unknown_and_absent():
    assert preflight.token_expiry_result("opaque-token", NOW).status == preflight.WARN
    assert preflight.token_expiry_result("", NOW).status == preflight.SKIP


def test_resource_and_clock_thresholds():
    assert preflight.memory_result(2.0).status == preflight.FAIL
    assert preflight.memory_result(4.0).status == preflight.WARN
    assert preflight.memory_result(8.0).status == preflight.PASS
    assert preflight.disk_result(1.0, "/x").status == preflight.FAIL
    assert preflight.disk_result(50.0, "/x").status == preflight.PASS
    assert preflight.clock_result(5.0).status == preflight.PASS
    assert preflight.clock_result(-45.0).status == preflight.WARN


def test_usage_result_compares_server_and_local_units():
    assert preflight.usage_result(12, 12, "final").status == preflight.PASS
    behind = preflight.usage_result(15, 12, "final")
    assert behind.status == preflight.FAIL and "3 unit(s)" in behind.fix
    assert preflight.usage_result(10, 12, "final").status == preflight.WARN


def test_local_state_counts_units_intents_and_torn_tail(tmp_path):
    case, out = tmp_path / "final", tmp_path / "out"
    (case / "state").mkdir(parents=True)
    (case / "documents").mkdir()
    (case / "documents" / "d1__a.pdf").write_bytes(b"x")
    out.mkdir()
    log = [{"idempotency_key": "k1", "entry_ids": ["E1"], "units": 1},
           {"idempotency_key": "k2", "entry_ids": ["E2", "E3"], "units": 2}]
    (case / "state" / "pbc.jsonl").write_text("".join(json.dumps(r) + "\n" for r in log) + '{"idempotency_key": "k3"')
    pending = [{"op": "intent", "key": "k1", "entry_ids": ["E1"]}, {"op": "intent", "key": "k2", "entry_ids": ["E2"]},
               {"op": "intent", "key": "k3", "entry_ids": ["E4"]}, {"op": "intent", "key": "k4", "entry_ids": ["E5"]},
               {"op": "resolved", "key": "k4"}]
    (case / "state" / "pbc.pending.jsonl").write_text("".join(json.dumps(r) + "\n" for r in pending))
    (out / "approvals.jsonl").write_text('{"a": 1}\n')
    state = preflight.local_state(case, out)
    assert state["units"] == 3 and state["requests"] == 2 and state["entries"] == 3
    assert state["open_intents"] == 1  # k3: intent, not logged (torn), not resolved
    assert state["bad_log_lines"] == 1 and state["torn_log_tail"] is True
    assert state["documents"] == 1 and state["approval_rows"] == 1


def test_render_and_exit_code():
    ok = [preflight.Result("PASS", "a", "fine"), preflight.Result("WARN", "b", "meh", "do x")]
    assert preflight.exit_code(ok) == 0
    assert "GO if a named person accepts each WARN" in preflight.render(ok)
    bad = ok + [preflight.Result("FAIL", "c", "broken", "fix y")]
    assert preflight.exit_code(bad) == 1
    text = preflight.render(bad)
    assert "NO-GO" in text and "PASS=1 WARN=1 FAIL=1" in text
    assert text.splitlines()[0].split() == ["STATUS", "CHECK", "FOUND", "FIX"]


def test_describe_cmdline_shows_only_the_command():
    words = ["/bin/bash", "-c", f"AUDITCLUE_UI_TOKEN={SECRET} uv run python -m auditclue.api --run-dir out/final"]
    assert preflight.describe_cmdline(words) == "auditclue.api"
    words = ["python", "-m", "auditclue.run", "run", "final", "--unit-cap", "60"]
    assert preflight.describe_cmdline(words) == "auditclue.run run final"
