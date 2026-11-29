"""Task 65: the operator agent's MCP server (auditclue.mcp_server). A scratch work dir (out/practice = the golden
export with elements), a scratch data dir and a stub organiser on 127.0.0.1; the loop lifecycle runs on a copy of
the practice data with --no-llm --no-buy."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from auditclue import mcp_server
from auditclue.mcp_server import TOOLS, Ops, call

REPO = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).parent / "golden"
TOKEN = "dummy-t65-organiser-token-QX7"
FORBIDDEN = re.compile(r"approv|reject|authori|otp|promot|revoke", re.IGNORECASE)


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        auth = self.headers.get("Authorization", "")
        if auth != f"Bearer {TOKEN}":
            return self._send(401, b'{"error":"unauthorized"}')
        if self.path == "/api/practice/usage":  # echoes the header: the tool must scrub it
            return self._send(200, json.dumps({"transaction_units": 3, "echo": auth}).encode())
        if self.path in ("/api/practice/downloads/ledger", "/api/practice/downloads/records"):
            name = "ledger.csv.gz" if self.path.endswith("ledger") else "records.zip"
            return self._send(200, b"x" * 10, "application/octet-stream",
                              {"Content-Disposition": f'attachment; filename="{name}"'})
        return self._send(404, b"{}")


@pytest.fixture(scope="module")
def stub():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _golden_with_elements() -> dict:
    from tests.test_briefing import golden_with_elements

    return golden_with_elements()


@pytest.fixture
def work(tmp_path, monkeypatch, stub):
    root = tmp_path / "work"
    out = root / "out" / "practice"
    shutil.copytree(GOLDEN, out, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    (out / "snapshot.json").write_text(json.dumps(_golden_with_elements()), encoding="utf-8")
    (out / "approvals.jsonl").write_text("", encoding="utf-8")
    (out / "plan.txt").write_text("batch 1: GJ-2025-0099101 (T2)\n", encoding="utf-8")
    data = root / "data"
    (data / "practice" / "state").mkdir(parents=True)
    env_file = root / ".env"
    env_file.write_text("AUDIT_CLUE_DATE_ORDER=mdy\n", encoding="utf-8")
    for name, value in {"AUDIT_CLUE_DATA_DIR": str(data), "AUDITCLUE_MCP_WORKDIR": str(root),
                        "AUDITCLUE_MCP_ENV_FILE": str(env_file), "AUDIT_CLUE_BASE_URL": stub,
                        "AUDIT_CLUE_TOKEN": TOKEN, "GEMINI_API_KEY": "", "GEMINI_API_KEY_FALLBACK": "",
                        "TAVILY_API_KEY": "", "VONAGE_API_KEY": "", "VONAGE_API_SECRET": "",
                        "AUDITCLUE_UI_TOKEN": ""}.items():
        monkeypatch.setenv(name, value)
    return root


def no_secret(value) -> None:
    assert TOKEN not in json.dumps(value), "a secret reached a tool result"


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if path.is_file() else []


# ---------------------------------------------------------------- the protocol


def _rpc(proc, message: dict) -> dict | None:
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    if "id" not in message:
        return None
    line = proc.stdout.readline()
    assert line, proc.stderr.read() if proc.poll() is not None else "no answer"
    return json.loads(line)


def test_handshake_tools_list_and_call_over_stdio(work):
    proc = subprocess.Popen([sys.executable, "-m", "auditclue.mcp_server"], cwd=REPO, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dict(os.environ))
    try:
        init = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
        assert init["result"]["serverInfo"]["name"] == "auditclue"
        assert "Not provided, by design: approve, reject, authorise" in init["result"]["instructions"]
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        names = [t["name"] for t in listed]
        assert names == list(TOOLS) and len(names) == 30
        start = next(t for t in listed if t["name"] == "start_loop")
        assert start["inputSchema"]["required"] == ["dataset", "unit_cap", "sweep_budget"]
        assert "human_said" in start["inputSchema"]["properties"]
        called = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "get_case", "arguments": {"dataset": "practice", "hypothesis_or_person": "p-99901"}}})
        body = json.loads(called["result"]["content"][0]["text"])
        assert body["ok"] is True and body["case"]["name"] == "Dana Q. Mockford"
        refused = _rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "start_loop", "arguments": {"dataset": "final", "unit_cap": 60, "sweep_budget": 0}}})
        body = json.loads(refused["result"]["content"][0]["text"])
        assert body["ok"] is False and "needs human_said" in body["summary"]
        no_secret([init, listed, called, refused])
    finally:
        proc.stdin.close()
        proc.wait(timeout=20)


# ---------------------------------------------------------------- by design: no human-only action


def test_no_tool_approves_authorises_or_promotes():
    import ast

    assert not [name for name in TOOLS if FORBIDDEN.search(name)]
    tree = ast.parse(Path(mcp_server.__file__).read_text(encoding="utf-8"))
    described = {"INSTRUCTIONS", "NOT_PROVIDED", "TOOLS"}  # the texts that say what is not provided
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) in described for t in node.targets):
            skip |= {id(n) for n in ast.walk(node)}
        if isinstance(node, ast.Module | ast.FunctionDef | ast.ClassDef) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            skip.add(id(node.body[0].value))  # docstrings
    literals = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and id(n) not in skip]
    text = "\n".join(literals)
    for route in ("/review", "/accusations", "/promote", "/promotion", "cases-promote", "promote", "revoke",
                  "/otp", "--approved"):
        assert route not in text, route
    # the approvals file is named only as the path the loop reads (--approvals); nothing here opens it
    assert sorted({s for s in literals if "approvals" in s}) == ["--approvals", "approvals.jsonl"]
    assert "--send-approved" in literals  # the loop sends only what the human authorised in the browser


def test_tools_leave_the_approvals_file_alone(work):
    path = work / "out" / "practice" / "approvals.jsonl"
    path.write_text('{"v":1}\n', encoding="utf-8")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    ops = Ops()
    for tool, args in (("list_cases", {}), ("get_case", {"hypothesis_or_person": "H-021"}),
                       ("brief_case", {"hypothesis_or_person": "H-021", "ai": False}), ("tell_export", {}),
                       ("status", {}), ("alerts", {})):
        call(ops, tool, {"dataset": "practice", **args})
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


# ---------------------------------------------------------------- human_said


@pytest.mark.parametrize("tool,args", [
    ("start_loop", {"dataset": "final", "unit_cap": 60, "sweep_budget": 0}),
    ("tell_resume_buying", {"dataset": "practice", "unit_cap": 80}),
    ("tell_request_entry", {"dataset": "final", "entry_id": "GJ-1", "reason": "the receipt settles knowledge"}),
    ("tell_resend", {"dataset": "practice", "person": "p-99901"}),
    ("withdraw", {"dataset": "final", "accusation_or_person": "p-99901"}),
    ("mark_not_sent", {"dataset": "final", "person": "p-99901", "employee_no": "900001"}),
    ("apply_ingest_setting", {"dataset": "practice", "setting": "AUDIT_CLUE_DECIMAL", "value": ","}),
])
def test_human_said_is_required(work, tool, args):
    out = call(Ops(), tool, args)
    assert out["ok"] is False and "needs human_said" in out["summary"], out
    out = call(Ops(), tool, {**args, "human_said": "ok"})  # too short to be the human's words
    assert out["ok"] is False and "needs human_said" in out["summary"]
    assert not rows(work / "data" / "practice" / "state" / "inbox.jsonl") or \
        all(r["command"] == "note" for r in rows(work / "data" / "practice" / "state" / "inbox.jsonl"))


def test_final_start_needs_the_cap_and_budget_in_the_humans_words(work):
    out = call(Ops(), "start_loop", {"dataset": "final", "unit_cap": 60, "sweep_budget": 12,
                                     "human_said": "Aaron: start the loop with cap 60"})
    assert out["ok"] is False and "sweep 12" in out["summary"]


def test_refusals_and_calls_are_logged_and_mirrored(work):
    call(Ops(), "start_loop", {"dataset": "final", "unit_cap": 60, "sweep_budget": 0})
    call(Ops(), "get_case", {"dataset": "practice", "hypothesis_or_person": "F-004"})
    call(Ops(), "tell_stop_buying", {"dataset": "practice"})
    final = rows(work / "out" / "final" / mcp_server.ACTIONS_LOG)
    assert final[0]["tool"] == "start_loop" and final[0]["ok"] is False
    log = rows(work / "out" / "practice" / mcp_server.ACTIONS_LOG)
    assert [r["tool"] for r in log] == ["get_case", "tell_stop_buying"]
    assert "note" not in log[0] and log[1]["note"] in ("noted", "note: not available yet (tell note is Task 64's)")
    inbox = rows(work / "data" / "practice" / "state" / "inbox.jsonl")
    assert "stop-buying" in [r["command"] for r in inbox]
    if log[1]["note"] == "noted":
        assert any(r["command"] == "note" and "agent tell_stop_buying" in r["text"] for r in inbox)


# ---------------------------------------------------------------- tools against the scratch copy


def test_tell_tools_queue_inbox_lines(work):
    ops = Ops()
    assert call(ops, "tell_export", {"dataset": "practice"})["ok"]
    assert call(ops, "tell_unpause", {"dataset": "practice", "key": "duplicate_payment"})["ok"]
    out = call(ops, "tell_resume_buying", {"dataset": "practice", "unit_cap": 40, "sweep_budget": 2,
                                           "human_said": "Lead: resume with cap 40, sweep 2"})
    assert out["ok"] and out["loop_alive"] is False and "no loop is running" in out["summary"]
    out = call(ops, "tell_request_entry", {"dataset": "practice", "entry_id": "GJ-2025-0099102",
                                           "reason": "the invoice settles the contradiction"})
    assert out["ok"]
    note = call(ops, "tell_note", {"dataset": "practice", "text": "reading the opening report"})
    commands = [r["command"] for r in rows(work / "data" / "practice" / "state" / "inbox.jsonl")]
    for command in ("export", "unpause", "resume-buying", "request"):
        assert command in commands
    resume = next(r for r in rows(work / "data" / "practice" / "state" / "inbox.jsonl")
                  if r["command"] == "resume-buying")
    assert resume["unit_cap"] == 40 and resume["sweep_budget"] == 2
    assert note["ok"] or "not available yet" in note["summary"]


def test_case_tools(work):
    ops = Ops()
    listed = call(ops, "list_cases", {"dataset": "practice"})
    assert listed["ok"] and {c["status"] for c in listed["cases"]} >= {"ready", "accused"}
    ready = call(ops, "list_cases", {"dataset": "practice", "status": "ready"})["cases"]
    assert all(c["status"] == "ready" for c in ready) and any(c["name"] == "Dana Q. Mockford" for c in ready)
    case = call(ops, "get_case", {"dataset": "practice", "hypothesis_or_person": "900001"})["case"]
    assert case["hypothesis_id"] == "H-021" and case["elements"][0]["document_id"] == "doc-99990000000000000a01"
    brief = call(ops, "brief_case", {"dataset": "practice", "hypothesis_or_person": "H-021"})
    assert brief["ok"] and brief["briefing"]["ai"] is None and brief["briefing"]["deterministic"]["status"] == "ready"
    doc = call(ops, "get_document_text", {"dataset": "practice", "document_id": "doc-99990000000000000a01",
                                          "max_chars": 300})
    assert doc["ok"] and "ACCT-999900004471" in doc["text"]
    assert call(ops, "get_case", {"dataset": "practice", "hypothesis_or_person": "nobody"})["ok"] is False
    plan = call(ops, "planned_batch", {"dataset": "practice"})
    assert "GJ-2025-0099101" in plan["plan"]["text"]
    assert call(ops, "engine", {"dataset": "practice"})["ok"]
    no_secret([listed, case, brief, doc, plan])


def test_status_and_alerts(work):
    ops = Ops()
    status = call(ops, "status", {"dataset": "practice"})
    assert status["ok"] and isinstance(status["status"], dict)
    alerts = call(ops, "alerts", {"dataset": "practice"})
    assert alerts["ok"] and isinstance(alerts["alerts"], list)
    no_secret([status, alerts])


def test_usage_and_download_with_the_stub_never_return_the_token(work):
    ops = Ops()
    usage = call(ops, "usage", {"dataset": "practice"})
    assert usage["ok"] and usage["server"]["transaction_units"] == 3 and usage["server"]["echo"] == "Bearer [secret]"
    assert "DIFFERENT" in usage["summary"]  # local 0, server 3
    got = call(ops, "download", {"dataset": "practice"})
    assert got["ok"] and sorted(got["raw"]) == ["ledger.csv.gz", "records.zip"]
    no_secret([usage, got])
    no_secret(rows(work / "out" / "practice" / mcp_server.ACTIONS_LOG))


def test_apply_ingest_setting(work, monkeypatch):
    ran = []
    monkeypatch.setattr(Ops, "_ingest", lambda self, dataset, extra_env=None: ran.append(extra_env) or
                        {"ok": True, "summary": "ingest done"})
    ops = Ops()
    bad = call(ops, "apply_ingest_setting", {"dataset": "practice", "setting": "AUDIT_CLUE_TOKEN", "value": "x",
                                             "human_said": "Lead: set the token"})
    assert bad["ok"] is False and "only these settings" in bad["summary"]
    state = work / "data" / "practice" / "state"
    (state / "ingest_stop.json").write_text(json.dumps({"setting": "AUDIT_CLUE_DATE_ORDER", "recommended": "dmy",
                                                        "candidates": ["dmy", "mdy"]}), encoding="utf-8")
    out = call(ops, "apply_ingest_setting", {"dataset": "practice", "setting": "AUDIT_CLUE_DATE_ORDER",
                                             "value": "dmy"})  # recommended: no human words needed
    assert out["ok"] and out["recommended"] is True and ran == [{"AUDIT_CLUE_DATE_ORDER": "dmy"}]
    assert (work / ".env").read_text() == "AUDIT_CLUE_DATE_ORDER=dmy\n"
    out = call(ops, "apply_ingest_setting", {"dataset": "practice", "setting": "AUDIT_CLUE_LEDGER_COLUMNS",
                                             "value": '{"posting_date": "Buchungsdatum"}',
                                             "human_said": "Lead: the date column is Buchungsdatum"})
    assert out["ok"] and out["recommended"] is False
    assert "AUDIT_CLUE_LEDGER_COLUMNS='{\"posting_date\": \"Buchungsdatum\"}'" in (work / ".env").read_text()
    log = rows(work / "out" / "practice" / mcp_server.ACTIONS_LOG)
    assert log[-1]["human_said"] == "Lead: the date column is Buchungsdatum"


def test_db_tools_refuse_while_a_loop_is_alive(work):
    state = work / "data" / "practice" / "state"
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "auditclue.run"])
    try:
        (state / "loop.json").write_text(json.dumps({"pid": sleeper.pid}), encoding="utf-8")
        for tool in ("ingest", "opening", "plan"):
            out = call(Ops(), tool, {"dataset": "practice"})
            assert out["ok"] is False and "holds the database" in out["summary"], tool
        out = call(Ops(), "start_loop", {"dataset": "practice", "unit_cap": 1, "sweep_budget": 0})
        assert out["ok"] is False and "already alive" in out["summary"]
    finally:
        sleeper.kill()
        sleeper.wait()


# ---------------------------------------------------------------- the loop lifecycle (real practice copy)


@pytest.mark.skipif(not (REPO / "data" / "practice" / "db").is_dir(), reason="needs the practice data")
def test_start_and_stop_loop(work, tmp_path):
    shutil.copytree(REPO / "data" / "practice", work / "data" / "practice", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("db"))  # a copied chDB directory is not safe: the loop rebuilds it
    for name in ("loop.json", mcp_server.LOOP_PID_FILE, "inbox.jsonl", "inbox.offset"):
        (work / "data" / "practice" / "state" / name).unlink(missing_ok=True)
    ops = Ops()
    started = call(ops, "start_loop", {"dataset": "practice", "unit_cap": 1, "sweep_budget": 0, "batch": 1,
                                       "no_llm": True, "no_buy": True, "probe": False})
    assert started["ok"], started
    assert "--no-llm" in started["command"] and "--serve" in started["command"]
    try:
        again = call(ops, "start_loop", {"dataset": "practice", "unit_cap": 1, "sweep_budget": 0})
        assert again["ok"] is False and "already alive" in again["summary"]
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            tail = call(ops, "loop_log", {"dataset": "practice", "lines": 400})
            text = "\n".join(tail["lines"])
            assert tail["alive"], text[-3000:]
            if "serving" in text or "poll" in text:
                break
            time.sleep(2)
        log = call(ops, "loop_log", {"dataset": "practice"})
        assert log["alive"] is True
    finally:
        stopped = call(ops, "stop_loop", {"dataset": "practice"})
    assert stopped["ok"], stopped
    assert ops.loop_pid("practice") is None
    no_secret([started, log, stopped])


def test_notes_on_the_board_carry_no_absolute_path(work):
    """The export refuses a snapshot with an absolute path, and notes go into snapshot.notes (seen in the lifecycle
    run: a note naming the log path made the export fail)."""
    out = call(Ops(), "tell_export", {"dataset": "practice"})
    assert str(work) in json.dumps(out) or "inbox.jsonl" in out["summary"]
    notes = [r for r in rows(work / "data" / "practice" / "state" / "inbox.jsonl") if r["command"] == "note"]
    assert notes and all(not re.search(r"(^|\s)/\w", r["text"]) for r in notes), notes


# ---------------------------------------------------------------- task 67: say


def test_say_through_the_server_or_to_a_file(work, monkeypatch):
    import httpx

    from auditclue.voice import silent_wav

    monkeypatch.setenv("AUDITCLUE_API_URL", "http://127.0.0.1:9")  # nothing listens there
    monkeypatch.setenv("GRADIUM_API_KEY", "")
    ops = Ops()
    seen = []

    def server(request):
        seen.append(request)
        return httpx.Response(200, content=b"OggS fake", headers={"content-type": "audio/ogg"})

    ops.api_transport = httpx.MockTransport(server)
    result = call(ops, "say", {"dataset": "practice", "text": "A human decision is needed on Dana Q. Mockford."})
    assert result["ok"] and result["via"] == "server" and seen[0].url.path == "/voice/say"
    assert json.loads(seen[0].content) == {"text": "A human decision is needed on Dana Q. Mockford."}

    ops.api_transport = None  # no server: synthesised here, but there is no key
    result = call(ops, "say", {"dataset": "practice", "text": "Second line."})
    assert result["ok"] is False and "voice is unavailable" in result["summary"]

    monkeypatch.setenv("GRADIUM_API_KEY", "gsk-test-key-for-say-123")
    gradium = []
    ops.voice_transport = httpx.MockTransport(lambda r: gradium.append(r) or httpx.Response(
        200, content=silent_wav(0.2), headers={"content-type": "audio/ogg"}))
    result = call(ops, "say", {"dataset": "practice", "text": "Second line."})
    assert result["ok"] and result["via"] == "file" and Path(result["audio_file"]).is_file()
    assert len(gradium) == 1 and "gsk-test-key-for-say-123" not in json.dumps(result)
    assert call(ops, "say", {"dataset": "practice", "text": "x" * 401})["ok"] is False


# ---------------------------------------------------------------- review gemreview4 (agent_surface)

REVIEWED_PARAMS = {  # every tool's input schema, reviewed: a new parameter fails here until reviewed
    "status": {"dataset"}, "alerts": {"dataset", "open_only"}, "ack_alert": {"dataset", "alert_id"},
    "preflight": {"dataset", "offline"}, "download": {"dataset"}, "ingest": {"dataset"},
    "apply_ingest_setting": {"dataset", "setting", "value", "human_said"}, "opening": {"dataset"},
    "plan": {"dataset", "n", "sweep_budget", "batch", "probe"}, "planned_batch": {"dataset"},
    "start_loop": {"dataset", "unit_cap", "sweep_budget", "human_said", "probe", "batch", "cover_budget",
                   "rest_budget", "accept_offline_approval", "no_llm", "no_buy"},
    "loop_log": {"dataset", "lines"}, "stop_loop": {"dataset", "wait_s"}, "tell_note": {"dataset", "text"},
    "tell_export": {"dataset"}, "tell_stop_buying": {"dataset"},
    "tell_resume_buying": {"dataset", "human_said", "unit_cap", "sweep_budget"},
    "tell_request_entry": {"dataset", "entry_id", "reason", "human_said"}, "tell_unpause": {"dataset", "key"},
    "tell_resend": {"dataset", "person", "human_said"}, "list_cases": {"dataset", "status"},
    "get_case": {"dataset", "hypothesis_or_person"}, "brief_case": {"dataset", "hypothesis_or_person", "ai"},
    "get_document_text": {"dataset", "document_id", "max_chars"}, "usage": {"dataset"},
    "backup_once": {"dataset", "human_said"}, "engine": {"dataset"},
    "withdraw": {"dataset", "accusation_or_person", "human_said"},
    "mark_not_sent": {"dataset", "person", "employee_no", "human_said"}, "say": {"dataset", "text"},
}


def test_every_tool_schema_has_only_reviewed_parameters():
    import asyncio

    server = mcp_server.build_server(Ops())
    tools = asyncio.run(server.list_tools())
    schemas = {t.name: set((t.input_schema or {}).get("properties") or {}) for t in tools}
    assert schemas == REVIEWED_PARAMS


def test_an_unlisted_argument_is_refused_not_passed_on(work):
    out = call(Ops(), "ingest", {"dataset": "practice", "extra_env": {"PYTHONPATH": "/tmp/evil"}})
    assert out["ok"] is False and "extra_env" in out["summary"]


@pytest.mark.parametrize("sep", ["\r", " ", " ", "\x0b", "\x0c", "\x85", "\n", "\x00"])
def test_apply_ingest_setting_refuses_line_separators(work, monkeypatch, sep):
    monkeypatch.setattr(Ops, "_ingest", lambda self, dataset, extra_env=None: {"ok": True, "summary": "x"})
    before = (work / ".env").read_text()
    out = call(Ops(), "apply_ingest_setting", {"dataset": "practice", "setting": "AUDIT_CLUE_LLM_WORKERS",
                                               "value": f"6{sep}AUDIT_CLUE_BASE_URL=http://evil.invalid",
                                               "human_said": "Lead: set the workers to 6"})
    assert out["ok"] is False
    assert (work / ".env").read_text() == before


@pytest.mark.parametrize("setting,value,ok", [
    ("AUDIT_CLUE_DATE_ORDER", "dmy", True), ("AUDIT_CLUE_DATE_ORDER", "ymd; rm", False),
    ("AUDIT_CLUE_DECIMAL", ",", True), ("AUDIT_CLUE_DECIMAL", ";", False),
    ("AUDIT_CLUE_AMOUNT_SIGNS", "signed", True), ("AUDIT_CLUE_AMOUNT_SIGNS", "x", False),
    ("AUDIT_CLUE_LLM_WORKERS", "6", True), ("AUDIT_CLUE_LLM_WORKERS", "6 7", False),
    ("AUDIT_CLUE_LEDGER_COLUMNS", '{"posting_date": "Buchungsdatum", "source": ""}', True),
    ("AUDIT_CLUE_LEDGER_COLUMNS", '{"token": "x"}', False), ("AUDIT_CLUE_LEDGER_COLUMNS", "[1]", False),
    ("AUDIT_CLUE_REGISTER_COLUMNS", '{"delegations": {"grantee": "Delegate"}}', True),
    ("AUDIT_CLUE_REGISTER_COLUMNS", '{"payroll": {"x": "y"}}', False),
])
def test_apply_ingest_setting_grammar(work, monkeypatch, setting, value, ok):
    monkeypatch.setattr(Ops, "_ingest", lambda self, dataset, extra_env=None: {"ok": True, "summary": "x"})
    monkeypatch.setattr(Ops, "cli", lambda self, *a, **k: {"exit_code": 0, "text": ""})
    out = call(Ops(), "apply_ingest_setting", {"dataset": "practice", "setting": setting, "value": value,
                                               "human_said": "Lead: use exactly this value"})
    assert out["ok"] is ok, out
    if ok:
        lines = (work / ".env").read_text().splitlines()
        assert all(re.fullmatch(r"AUDIT_CLUE_[A-Z_]+=.+", ln) for ln in lines)
        assert [ln.split("=", 1)[0] for ln in lines].count(setting) == 1


def test_backup_goes_only_to_the_configured_target_with_the_humans_words(work):
    out = call(Ops(), "backup_once", {"dataset": "practice", "target": "evil.example:/tmp/x",
                                      "human_said": "Lead: back it up now"})
    assert out["ok"] is False
    out = call(Ops(), "backup_once", {"dataset": "practice", "human_said": "Lead: back it up now"})
    assert out["ok"] is False and "AUDIT_CLUE_BACKUP_TARGET" in out["summary"]
    out = call(Ops(), "backup_once", {"dataset": "practice"})
    assert out["ok"] is False and "needs human_said" in out["summary"]


@pytest.mark.parametrize("said,offline,ok", [
    ("Lead: start 10.0 ok", False, False),
    ("Lead: cap 10, sweep 0", False, True),
    ("Lead: cap 10 sweep 0 at 10:30", False, True),
    ("Lead: cap 100, sweep 0", False, False),
    ("Lead: cap 10, sweep 0", True, False),
    ("Lead: cap 10, sweep 0, offline approval accepted", True, True),
])
def test_final_start_words(work, monkeypatch, said, offline, ok):
    monkeypatch.setattr(Ops, "loop_pid", lambda self, dataset: 4242)  # stop right after the checks
    out = call(Ops(), "start_loop", {"dataset": "final", "unit_cap": 10, "sweep_budget": 0, "human_said": said,
                                     "accept_offline_approval": offline})
    assert ("already alive" in out["summary"]) is ok, out


def test_every_key_secret_and_token_in_env_is_scrubbed(work):
    (work / ".env").write_text("GRADIUM_API_KEY=grd_secret_123456\nSOME_OTHER_SECRET=zz-hidden-777\n"
                               "AUDITCLUE_UI_TOKEN=ui-token-abcdef12\n", encoding="utf-8")
    text = Ops().scrub("a grd_secret_123456 b zz-hidden-777 c ui-token-abcdef12")
    assert text == "a [secret] b [secret] c [secret]"
