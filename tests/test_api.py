"""Tests for the API server (auditclue/api.py) against the golden run directory.

No test touches the network: an autouse fixture makes every real httpx transport raise and refuses
non-loopback sockets, and the
Vonage provider is only ever driven through `httpx.MockTransport`.
"""

import base64
import hashlib
import json
import logging
import os
import shutil
import socket
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from auditclue import api as api_module
from auditclue.api import (
    OfflineProvider,
    OtpProviderError,
    VonageProvider,
    create_app,
    mask_phone,
)
from auditclue.config import Settings, load_settings
from auditclue.contract import EVENT_ADAPTER, Finding, Snapshot, read_records_csv

GOLDEN = Path(__file__).parent / "golden"
DEV_ORIGIN = "http://localhost:3000"
PHONE = "447700900123"
UI_TOKEN = "ui-token-for-tests-0123456789"
AUTH = {"Authorization": f"Bearer {UI_TOKEN}"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, request):  # noqa: ANN001
        raise AssertionError(f"network call attempted: {request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    real_connect = socket.socket.connect

    def loopback_only(self, address, *a, **k):  # noqa: ANN001
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"socket connect attempted: {address}")
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def run_dir(tmp_path):
    target = tmp_path / "run"
    shutil.copytree(GOLDEN, target, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    return target


def settings(**kw) -> Settings:
    kw.setdefault("ui_token", UI_TOKEN)
    return Settings(token="tok-secret", gemini_keys=[], **kw)


@pytest.fixture
def clock():
    return Clock()


def make_client(run_dir, clock, **kw) -> TestClient:
    kw.setdefault("settings", settings())
    app = create_app(run_dir, run_dir / "records", run_dir / "documents", clock=clock, **kw)
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False, headers=AUTH)


@pytest.fixture
def client(run_dir, clock):
    return make_client(run_dir, clock)


JSON = {"content-type": "application/json"}


def assert_error(response, status: int, code: str | None = None, details: bool = False) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == ({"code", "message", "details"} if details else {"code", "message"})
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    text = response.text
    assert "Traceback" not in text and "/home/" not in text and "/tmp/" not in text
    if code is not None:
        assert body["error"]["code"] == code
    return body["error"]


def golden_snapshot() -> dict:
    return json.loads((GOLDEN / "snapshot.json").read_text(encoding="utf-8"))


def bump_mtime(path: Path, step_ns: int = 10_000_000_000) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + step_ns))


def write_snapshot_dict(run_dir: Path, data: dict) -> None:
    path = run_dir / "snapshot.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    bump_mtime(path)


# --- snapshot -------------------------------------------------------------------------------


def test_snapshot_route_validates_and_matches_golden(client):
    r = client.get("/snapshot")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    Snapshot.model_validate(r.json())
    served = r.json()
    for f in served["findings"]:
        assert len(f.pop("fingerprint")) == 64
    assert served == golden_snapshot()


def test_snapshot_reloads_when_file_changes(client, run_dir):
    assert client.get("/snapshot").json()["step"] == golden_snapshot()["step"]
    data = golden_snapshot()
    data["step"] = 99
    write_snapshot_dict(run_dir, data)
    assert client.get("/snapshot").json()["step"] == 99


def test_half_written_snapshot_serves_last_good_version(client, run_dir):
    good = client.get("/snapshot").json()
    path = run_dir / "snapshot.json"
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: len(text) // 2], encoding="utf-8")
    bump_mtime(path)
    r = client.get("/snapshot")
    assert r.status_code == 200 and r.json() == good

    # valid JSON that breaks the contract is treated the same way
    bad = golden_snapshot()
    del bad["budget"]
    write_snapshot_dict(run_dir, bad)
    assert client.get("/snapshot").json() == good

    path.write_text("", encoding="utf-8")
    bump_mtime(path)
    assert client.get("/snapshot").json() == good


def test_snapshot_without_any_good_version_is_503(run_dir, clock):
    path = run_dir / "snapshot.json"
    path.write_text('{"contract_version": "0.3", "run_', encoding="utf-8")
    client = make_client(run_dir, clock)
    assert_error(client.get("/snapshot"), 503, "snapshot_unavailable")
    path.unlink()
    assert_error(client.get("/snapshot"), 503, "snapshot_unavailable")


# --- run log --------------------------------------------------------------------------------


def parse_jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_runlog_route_returns_all_events_as_jsonl(client):
    r = client.get("/runlog")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    events = parse_jsonl(r.text)
    golden = parse_jsonl((GOLDEN / "run.jsonl").read_text(encoding="utf-8"))
    assert events == golden and len(events) == 64
    for event in events:
        EVENT_ADAPTER.validate_python(event)
    assert parse_jsonl(client.get("/runlog?after_seq=0").text) == golden


def test_runlog_after_seq(client):
    events = parse_jsonl(client.get("/runlog?after_seq=60").text)
    assert [e["seq"] for e in events] == [61, 62, 63, 64]
    assert client.get("/runlog?after_seq=64").text == ""
    assert_error(client.get("/runlog?after_seq=-1"), 422, "invalid_request")
    assert_error(client.get("/runlog?after_seq=abc"), 422, "invalid_request")


def test_runlog_reloads_and_skips_torn_or_invalid_lines(client, run_dir):
    assert len(parse_jsonl(client.get("/runlog").text)) == 64
    path = run_dir / "run.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        f.write('{"seq":65,"ts":"2026-11-28T09:30:00Z","run_id":"2026-11-28T09-00-00Z","type":"rule_res')
    bump_mtime(path)
    events = parse_jsonl(client.get("/runlog?after_seq=60").text)
    assert [e["seq"] for e in events] == [61, 62, 63, 64]
    with open(path, "a", encoding="utf-8") as f:
        f.write('\n{"seq":66,"ts":"x","run_id":"r","type":"nope"}\n')
        f.write('{"seq":67,"ts":"2026-11-28T09:31:00Z","run_id":"2026-11-28T09-00-00Z",'
                '"type":"rule_result","rule_id":"fast_payment","flags":1,"hypotheses":1}\n')
    bump_mtime(path)
    events = parse_jsonl(client.get("/runlog?after_seq=64").text)
    assert [e["seq"] for e in events] == [67]


def test_runlog_missing_file_is_empty(client, run_dir):
    (run_dir / "run.jsonl").unlink()
    r = client.get("/runlog")
    assert r.status_code == 200 and r.text == ""


# --- documents ------------------------------------------------------------------------------


def served_documents() -> list[dict]:
    return [d for d in golden_snapshot()["documents"] if d["document_id"]]


def test_documents_served_by_id_with_content_type(client):
    docs = served_documents()
    assert len(docs) == 4
    for doc in docs:
        r = client.get(doc["view_url"])
        assert r.status_code == 200, doc
        assert r.headers["content-type"].split(";")[0] == doc["content_type"]
        assert r.content == (GOLDEN / "documents" / doc["filename"]).read_bytes()
        assert hashlib.sha256(r.content).hexdigest() == doc["sha256"]
        assert r.headers["x-content-type-options"] == "nosniff"
    html = client.get("/documents/doc-99990000000000000a01")
    assert "sandbox" in html.headers["content-security-policy"]


def test_documents_unknown_or_unlisted_ids_are_404(client, run_dir):
    assert_error(client.get("/documents/doc-unknown"), 404, "not_found")
    # a file in the documents directory that the snapshot does not list
    (run_dir / "documents" / "doc-00000000000000000000__secret.html").write_text("x")
    assert_error(client.get("/documents/doc-00000000000000000000"), 404, "not_found")
    # listed in the snapshot but missing on disk
    (run_dir / "documents" / "doc-99990000000000000b02__rent_invoice-99505.pdf").unlink()
    assert_error(client.get("/documents/doc-99990000000000000b02"), 404, "not_found")


@pytest.mark.parametrize("raw", [
    "/documents/..%2Fsnapshot.json",
    "/documents/%2e%2e%2fsnapshot.json",
    "/documents/..%5Csnapshot.json",
    "/documents/%2Fetc%2Fpasswd",
    "/documents/doc-99990000000000000a01%2F..%2F..%2Fsnapshot.json",
    "/documents/",
])
def test_documents_traversal_is_404(client, raw):
    r = client.get(raw)
    assert r.status_code == 404
    assert "contract_version" not in r.text


def test_documents_filename_traversal_or_symlink_escape_is_404(client, run_dir, tmp_path):
    outside = tmp_path / "outside.html"
    outside.write_text("<p>outside</p>")
    data = golden_snapshot()
    doc = next(d for d in data["documents"] if d["document_id"] == "doc-99990000000000000a01")
    name = doc["filename"]
    (run_dir / "documents" / name).unlink()
    (run_dir / "documents" / name).symlink_to(outside)
    assert_error(client.get("/documents/doc-99990000000000000a01"), 404, "not_found")

    doc["filename"] = "../snapshot.json"
    write_snapshot_dict(run_dir, data)
    r = client.get("/documents/doc-99990000000000000a01")
    assert r.status_code == 404 and "contract_version" not in r.text


def test_documents_sha256_mismatch_is_refused(client, run_dir):
    path = run_dir / "documents" / "doc-99990000000000000c01__payroll_register-2025-07.csv"
    path.write_bytes(path.read_bytes() + b"tampered\r\n")
    assert_error(client.get("/documents/doc-99990000000000000c01"), 409, "document_changed")


# --- records --------------------------------------------------------------------------------


def listed_records() -> list[str]:
    _, _, rows = read_records_csv((GOLDEN / "records" / "index.csv").read_bytes().decode("utf-8"))
    return [r[0] for r in rows if r]


def test_records_serves_index_and_listed_files(client):
    r = client.get("/records/index.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content == (GOLDEN / "records" / "index.csv").read_bytes()
    types = {".csv": "text/csv", ".html": "text/html", ".pdf": "application/pdf"}
    paths = listed_records()
    assert len(paths) == 6
    for path in paths:
        r = client.get(f"/records/{path}")
        assert r.status_code == 200, path
        assert r.headers["content-type"].split(";")[0] == types[Path(path).suffix]
        assert r.content == (GOLDEN / "records" / path).read_bytes()
    assert "sandbox" in client.get("/records/policy/POL-PAY.html").headers["content-security-policy"]


def test_records_view_urls_in_snapshot_resolve(client):
    urls = set()

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") in ("row", "passage") and "view_url" in node:
                urls.add(node["view_url"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(golden_snapshot())
    assert urls
    for url in urls:
        assert client.get(url).status_code == 200, url


def test_records_encoded_path_with_spaces_and_unicode(run_dir, clock):
    name = "dir with space/Zürich ñ.csv"
    target = run_dir / "records" / name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"Key,Value\r\n\r\nA,B\r\n1,2\r\n")
    with open(run_dir / "records" / "index.csv", "ab") as f:
        f.write(f"{name},x,,Spaced\r\n".encode("utf-8"))
    client = make_client(run_dir, clock)
    r = client.get("/records/dir%20with%20space/Z%C3%BCrich%20%C3%B1.csv")
    assert r.status_code == 200 and r.content == target.read_bytes()


def test_records_unlisted_existing_file_is_404(client, run_dir):
    (run_dir / "records" / "company" / "unlisted.csv").write_text("a,b\r\n")
    assert_error(client.get("/records/company/unlisted.csv"), 404, "not_found")


@pytest.mark.parametrize("raw", [
    "/records/..%2Fsnapshot.json",
    "/records/%2e%2e/snapshot.json",
    "/records/company/..%2F..%2Fsnapshot.json",
    "/records/%2Fetc%2Fpasswd",
    "/records//etc/passwd",
    "/records/company%5Csupplier-list.csv",
    "/records/C:%5Cwindows",
    "/records/",
    "/records/INDEX.CSV",
    "/records/company/supplier-list.csv%00",
])
def test_records_traversal_and_inexact_paths_are_404(client, raw):
    r = client.get(raw)
    assert r.status_code == 404, raw
    assert "contract_version" not in r.text


def raw_get(app, path: str) -> tuple[int, bytes]:
    """GET with the path exactly as given: httpx (TestClient) would normalise `.`/`..` segments
    client-side, uvicorn does not."""
    import asyncio

    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": [(b"host", b"127.0.0.1"), (b"authorization", AUTH["Authorization"].encode())], "server": ("testserver", 80), "client": ("testclient", 1), "root_path": ""}
    asyncio.run(app(scope, receive, send))
    return messages[0]["status"], b"".join(m.get("body", b"") for m in messages[1:])


@pytest.mark.parametrize("raw", [
    "/records/../snapshot.json",
    "/records/company/../index.csv",
    "/records/company/../../snapshot.json",
    "/records/./index.csv",
    "/records/company/./supplier-list.csv",
    "/records/company//supplier-list.csv",
    "/documents/../snapshot.json",
    "/documents/..",
    "/documents/.",
])
def test_unnormalised_dot_segments_are_404(client, raw):
    status, body = raw_get(client.app, raw)
    assert status == 404, raw
    assert b"contract_version" not in body


def test_records_unsafe_index_entries_and_symlink_escape_are_404(run_dir, clock, tmp_path):
    outside = tmp_path / "outside.csv"
    outside.write_text("secret")
    (run_dir / "records" / "evil.csv").symlink_to(outside)
    (run_dir / "records" / "linkdir").symlink_to(tmp_path, target_is_directory=True)
    with open(run_dir / "records" / "index.csv", "ab") as f:
        for entry in ("evil.csv", "linkdir/outside.csv", "../snapshot.json", "/etc/passwd"):
            f.write(f"{entry},x,,t\r\n".encode())
    client = make_client(run_dir, clock)
    for path in ("evil.csv", "linkdir/outside.csv", "../snapshot.json", "%2Fetc%2Fpasswd"):
        r = client.get(f"/records/{path}")
        assert r.status_code == 404, path
        assert "secret" not in r.text and "contract_version" not in r.text


# --- review ---------------------------------------------------------------------------------


def test_review_approve_returns_updated_finding_and_overlays_snapshot(client):
    r = client.post("/findings/F-004/review", json={"decision": "approved", "reason": None})
    assert r.status_code == 200, r.text
    finding = Finding.model_validate(r.json())
    assert finding.finding_id == "F-004"
    assert finding.review.decision == "approved" and finding.review.reason is None
    assert finding.review.at is not None
    assert finding.external_status == "not_accused" and finding.accusation_id is None
    snap = client.get("/snapshot").json()
    Snapshot.model_validate(snap)
    f4 = next(f for f in snap["findings"] if f["finding_id"] == "F-004")
    assert f4["review"]["decision"] == "approved"
    # the server never sends anything: accusations are unchanged
    assert snap["accusations"] == golden_snapshot()["accusations"]


def test_review_reject_needs_reason(client):
    assert_error(client.post("/findings/F-004/review", json={"decision": "rejected", "reason": None}),
                 400, "reason_required")
    assert_error(client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "  "}),
                 400, "reason_required")
    r = client.post("/findings/F-004/review", json={"decision": "rejected", "reason": " Refund on file. "})
    assert r.status_code == 200
    assert r.json()["review"]["decision"] == "rejected"
    assert r.json()["review"]["reason"] == "Refund on file."


def test_review_rules(client):
    assert_error(client.post("/findings/F-005/review", json={"decision": "approved"}), 409, "not_verified")
    assert_error(client.post("/findings/F-006/review", json={"decision": "approved"}), 409, "already_decided")
    assert_error(client.post("/findings/F-002/review", json={"decision": "approved"}), 409, "already_decided")
    assert_error(client.post("/findings/F-999/review", json={"decision": "approved"}), 404, "not_found")
    assert_error(client.post("/findings/F-004/review", json={"decision": "maybe"}), 422, "invalid_request")
    assert_error(client.post("/findings/F-004/review", json={"decision": "approved", "x": 1}),
                 422, "invalid_request")


def test_review_can_be_changed_until_authorized(client):
    client.post("/findings/F-004/review", json={"decision": "approved"})
    r = client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "Second look."})
    assert r.status_code == 200 and r.json()["review"]["decision"] == "rejected"


def test_review_persists_across_restart(run_dir, clock):
    make_client(run_dir, clock).post("/findings/F-004/review", json={"decision": "approved"})
    snap = make_client(run_dir, clock).get("/snapshot").json()
    assert next(f for f in snap["findings"] if f["finding_id"] == "F-004")["review"]["decision"] == "approved"


def test_review_is_dropped_when_the_accusation_text_changes(client, run_dir):
    client.post("/findings/F-004/review", json={"decision": "approved"})
    data = golden_snapshot()
    f4 = next(f for f in data["findings"] if f["finding_id"] == "F-004")
    f4["accusation"]["reasoning"] += " (rewritten)"
    write_snapshot_dict(run_dir, data)
    snap = client.get("/snapshot").json()
    assert next(f for f in snap["findings"] if f["finding_id"] == "F-004")["review"]["decision"] is None


# --- OTP and accusation authorization (offline) ---------------------------------------------


def approve(client, finding_id="F-004"):
    assert client.post(f"/findings/{finding_id}/review", json={"decision": "approved"}).status_code == 200


def request_code(client, body=None) -> dict:
    r = client.post("/accusations/otp", json=body) if body is not None else client.post("/accusations/otp", headers=JSON)
    assert r.status_code == 200, r.text
    return r.json()


def approvals(run_dir) -> list[dict]:
    path = run_dir / "approvals.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def test_offline_otp_happy_path_records_authorization_and_sends_nothing(client, run_dir, caplog):
    approve(client)
    caplog.set_level(logging.INFO, logger="auditclue.api")
    otp = request_code(client)
    assert otp["twofa_mode"] == "offline"
    code = otp["offline_code"]
    assert len(code) == 6 and code.isdigit()
    assert "offline" in otp["notice"].lower()
    assert code in caplog.text  # offline: the code goes to the server log
    assert otp["finding_ids"] == ["F-004", "F-007"]
    r = client.post("/accusations", json={"finding_ids": ["F-004", "F-007"], "otp_code": code})
    assert r.status_code == 202, r.text
    body = r.json()
    # an offline code is not a second factor: never twofa_verified true
    assert body["status"] == "authorized" and body["twofa_mode"] == "offline" and body["twofa_verified"] is False
    assert [a["finding_id"] for a in body["accusations"]] == ["F-004", "F-007"]
    for a in body["accusations"]:
        assert a["accusation_id"] is None and a["http_status"] is None and a["practice_result"] is None
        assert a["status"] == "authorized"
    rows = [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"]
    assert len(rows) == 1 and rows[0]["finding_ids"] == ["F-004", "F-007"]
    assert rows[0]["twofa_verified"] is False and rows[0]["challenge_id"] is None
    assert all(code not in json.dumps(x) for x in approvals(run_dir))  # only a hash is stored
    snap = client.get("/snapshot").json()
    assert snap["accusations"] == golden_snapshot()["accusations"]
    # authorising again records nothing new
    again = client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": None})
    assert again.status_code == 202 and again.json()["batch_id"] is None
    assert again.json()["accusations"][0]["status"] == "already_authorized"
    assert len([x for x in approvals(run_dir) if x["type"] == "accusation_authorized"]) == 1
    assert_error(client.post("/findings/F-004/review", json={"decision": "approved"}), 409, "already_authorized")


def test_offline_mode_allows_no_code_but_records_unverified(client, run_dir):
    r = client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert r.status_code == 202, r.text
    assert r.json()["twofa_verified"] is False
    row = [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"][0]
    assert row["twofa_verified"] is False and row["twofa_mode"] == "offline"


def test_otp_wrong_code_then_right_code(client):
    code = request_code(client)["offline_code"]
    wrong = "000000" if code != "000000" else "111111"
    err = assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong}),
                       403, "otp_wrong")
    assert "2 attempts left" in err["message"]
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202


def test_otp_is_single_use(client):
    approve(client)
    code = request_code(client, {"finding_ids": ["F-007"]})["offline_code"]
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": code}),
                 403, "otp_missing")


def test_otp_expiry(client, clock):
    code = request_code(client)["offline_code"]
    clock.t += 301
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}),
                 403, "otp_expired")


def test_otp_attempt_limit(client):
    code = request_code(client)["offline_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(3):
        assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong}), 403)
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}),
                 403, "otp_attempts_exhausted")


def test_otp_malformed_code_counts_as_attempt(client):
    request_code(client)
    for bad in ("12345", "abcdef"):
        assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": bad}), 403)
    err = assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "x"}), 403)
    assert err["code"] == "otp_wrong"
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "999999"}),
                 403, "otp_attempts_exhausted")


def test_otp_state_persists_across_restart(run_dir, clock):
    first = make_client(run_dir, clock)
    code = request_code(first)["offline_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(2):
        first.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong})
    second = make_client(run_dir, clock)
    for _ in range(1):
        assert_error(second.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong}), 403)
    assert_error(second.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}),
                 403, "otp_attempts_exhausted")

    clock.t += 60
    code = request_code(second)["offline_code"]
    third = make_client(run_dir, clock)
    assert third.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202
    fourth = make_client(run_dir, clock)
    r = fourth.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert r.status_code == 202 and r.json()["accusations"][0]["status"] == "already_authorized"


def test_new_code_replaces_old_and_resend_has_cooldown(run_dir, clock):
    codes = iter(["111111", "222222"])
    client = make_client(run_dir, clock, otp_provider=OfflineProvider(make_code=lambda n: next(codes)))
    old = request_code(client)["offline_code"]
    assert_error(client.post("/accusations/otp", headers=JSON), 429, "otp_cooldown")
    clock.t += 31
    new = request_code(client)["offline_code"]
    assert (old, new) == ("111111", "222222")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": old}), 403, "otp_wrong")
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": new}).status_code == 202


def test_code_bound_to_batch(client):
    approve(client)
    code = request_code(client, {"finding_ids": ["F-007"]})["offline_code"]
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004", "F-007"], "otp_code": code}),
                 403, "otp_batch_mismatch")
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202


def test_accusation_rules(client):
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": None}), 409, "not_approved")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-006"], "otp_code": None}), 409, "not_approved")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-002"], "otp_code": None}),
                 409, "already_accused")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007", "F-004"], "otp_code": None}),
                 409, "not_approved")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-999"], "otp_code": None}), 404, "not_found")
    assert_error(client.post("/accusations", json={"finding_ids": [], "otp_code": None}), 422, "invalid_request")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007", "F-007"], "otp_code": None}),
                 422, "invalid_request")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"]}), 422, "invalid_request")


def test_otp_refused_when_nothing_to_accuse(client):
    assert_error(client.post("/accusations/otp", json={"finding_ids": ["F-004"]}), 409, "not_approved")
    client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert_error(client.post("/accusations/otp", headers=JSON), 409, "nothing_to_accuse")


def test_validation_errors_never_echo_the_code(client):
    request_code(client)
    r = client.post("/accusations", json={"finding_ids": "F-007", "otp_code": "424242"})
    assert_error(r, 422, "invalid_request")
    assert "424242" not in r.text


# --- withdrawal -----------------------------------------------------------------------------


def test_withdraw_is_409_on_practice(client):
    assert_error(client.delete("/accusations/acc_9999a002", headers=JSON), 409, "practice_no_withdrawal")


def test_withdraw_on_final_records_request_only(client, run_dir):
    data = golden_snapshot()
    data["profile"] = "final"
    write_snapshot_dict(run_dir, data)
    assert_error(client.delete("/accusations/acc_unknown", headers=JSON), 404, "not_found")
    r = client.delete("/accusations/acc_9999a002", headers=JSON)
    assert r.status_code == 202, r.text
    assert r.json() == {"accusation_id": "acc_9999a002", "finding_id": "F-002", "status": "withdrawal_requested"}
    assert [x["accusation_id"] for x in approvals(run_dir) if x["type"] == "withdrawal_requested"] == ["acc_9999a002"]
    assert_error(client.delete("/accusations/acc_9999a002", headers=JSON), 409, "already_requested")
    accusations = client.get("/snapshot").json()["accusations"]
    sent = next(a for a in accusations if a["accusation_id"] == "acc_9999a002")
    assert sent.pop("withdrawal_requested_at") == "2027-01-15T08:00:00Z"
    assert accusations == data["accusations"]


# --- vonage provider (mocked HTTP only) -----------------------------------------------------


class FakeVonage:
    def __init__(self, start_status=202, check_status=200, check_body=None):
        self.calls: list[httpx.Request] = []
        self.start_status = start_status
        self.check_status = check_status
        self.check_body = check_body if check_body is not None else {"request_id": "rq-1", "status": "completed"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.url.path == "/v2/verify":
            if self.start_status == 202:
                return httpx.Response(202, json={"request_id": "rq-1", "check_url": "https://x/v2/verify/rq-1"})
            return httpx.Response(self.start_status, json={"title": "Unauthorized", "detail": "bad creds"})
        return httpx.Response(self.check_status, json=self.check_body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def provider(fake: FakeVonage) -> VonageProvider:
    return VonageProvider(api_key="vk-secret", api_secret="vs-secret", to="+44 7700 900123",
                          brand="Audit Clue", client=fake.client())


def test_vonage_start_request_shape():
    fake = FakeVonage()
    state, public = provider(fake).start(ttl_s=300, code_length=6)
    assert state == {"vonage_request_id": "rq-1"}
    assert public == {"sent_to": mask_phone(PHONE)}
    (req,) = fake.calls
    assert req.method == "POST" and str(req.url) == "https://api.nexmo.com/v2/verify"
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"vk-secret:vs-secret").decode()
    body = json.loads(req.content)
    assert body == {"brand": "Audit Clue", "workflow": [{"channel": "sms", "to": PHONE}],
                    "code_length": 6, "channel_timeout": 300}


def test_vonage_check_request_shape_and_results():
    fake = FakeVonage()
    p = provider(fake)
    assert p.check({"vonage_request_id": "rq-1"}, "123456") == "ok"
    req = fake.calls[-1]
    assert req.method == "POST" and str(req.url) == "https://api.nexmo.com/v2/verify/rq-1"
    assert json.loads(req.content) == {"code": "123456"}
    assert req.headers["authorization"].startswith("Basic ")
    fake.check_status, fake.check_body = 400, {"title": "Invalid Code"}
    assert p.check({"vonage_request_id": "rq-1"}, "123456") == "wrong"
    for status in (404, 410):
        fake.check_status = status
        assert p.check({"vonage_request_id": "rq-1"}, "123456") == "expired"
    fake.check_status, fake.check_body = 200, {"request_id": "rq-1", "status": "failed"}
    assert p.check({"vonage_request_id": "rq-1"}, "123456") == "wrong"


@pytest.mark.parametrize("status", [401, 409, 422, 429, 500])
def test_vonage_start_failure_is_clear_error(status):
    with pytest.raises(OtpProviderError) as exc:
        provider(FakeVonage(start_status=status)).start(ttl_s=300, code_length=6)
    message = str(exc.value)
    if status == 409:
        assert (exc.value.status, exc.value.code) == (409, "otp_pending")
    else:
        assert str(status) in message and exc.value.status == 502
    assert "vs-secret" not in message and "vk-secret" not in message and "900123" not in message


def test_vonage_check_failure_and_transport_error_are_clear_errors():
    fake = FakeVonage(check_status=500)
    with pytest.raises(OtpProviderError):
        provider(fake).check({"vonage_request_id": "rq-1"}, "123456")

    def boom(request):
        raise httpx.ConnectError("no route")

    p = VonageProvider(api_key="k", api_secret="s", to=PHONE, brand="B",
                       client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(OtpProviderError):
        p.start(ttl_s=300, code_length=6)


def test_mask_phone_never_shows_full_number():
    masked = mask_phone("+44 7700 900123")
    assert masked.endswith("23") and "900123" not in masked and "7700" not in masked
    assert "12" not in mask_phone("12")


def vonage_settings() -> Settings:
    return settings(vonage_api_key="vk-secret", vonage_api_secret="vs-secret", vonage_verify_to=PHONE)


def make_final(run_dir) -> dict:
    data = golden_snapshot()
    data["profile"] = "final"
    write_snapshot_dict(run_dir, data)
    return data


def test_app_in_vonage_mode_end_to_end_with_mock(run_dir, clock, caplog):
    caplog.set_level(logging.DEBUG)
    make_final(run_dir)
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    otp = request_code(client)
    assert otp["twofa_mode"] == "vonage" and "offline_code" not in otp
    assert otp["sent_to"] == mask_phone(PHONE)
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}),
                 403, "otp_required")
    r = client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"})
    assert r.status_code == 202 and r.json()["twofa_verified"] is True
    assert str(fake.calls[-1].url).endswith("/v2/verify/rq-1")
    everything = caplog.text + (run_dir / "approvals.jsonl").read_text() + json.dumps(otp)
    for secret in (PHONE, "900123", "vs-secret", "vk-secret", "tok-secret"):
        assert secret not in everything


def test_app_in_vonage_mode_wrong_code_from_provider(run_dir, clock):
    fake = FakeVonage(check_status=400, check_body={"title": "Invalid Code"})
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    request_code(client)
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"}),
                 403, "otp_wrong")
    assert not [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"]


def test_app_in_vonage_mode_provider_failure_does_not_fall_back(run_dir, clock):
    make_final(run_dir)
    fake = FakeVonage(start_status=401)
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    r = client.post("/accusations/otp", headers=JSON)
    err = assert_error(r, 502, "twofa_provider_error")
    assert "offline_code" not in r.text and "401" in err["message"]
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}),
                 403, "otp_required")
    fake.start_status = 202
    clock.t += 31
    request_code(client)
    fake.check_status = 503
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"}),
                 502, "twofa_provider_error")
    assert not [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"]


def test_vonage_mode_without_credentials_fails_at_startup(run_dir, clock):
    with pytest.raises(ValueError, match="VONAGE"):
        create_app(run_dir, run_dir / "records", run_dir / "documents", settings=settings(),
                   twofa_mode="vonage", clock=clock)


def test_default_provider_is_offline(run_dir, clock):
    client = make_client(run_dir, clock, settings=vonage_settings())
    assert request_code(client)["twofa_mode"] == "offline"


def test_offline_provider_hashes_code():
    state, public = OfflineProvider().start(ttl_s=300, code_length=6)
    assert public["offline_code"] not in json.dumps(state)
    assert OfflineProvider().check(state, public["offline_code"]) == "ok"
    assert OfflineProvider().check(state, "x" + public["offline_code"][1:]) == "wrong"


# --- errors, CORS, routes, settings ---------------------------------------------------------


def test_unknown_route_and_method_use_error_shape(client):
    assert_error(client.get("/nope"), 404, "not_found")
    assert_error(client.put("/snapshot", json={}), 405, "method_not_allowed")


def test_internal_error_has_no_stack_trace_or_path(client, monkeypatch, caplog):
    def explode(*a, **k):
        raise RuntimeError(f"boom at {GOLDEN}")

    monkeypatch.setattr(api_module, "dump_snapshot", explode)
    r = client.get("/snapshot")
    err = assert_error(r, 500, "internal_error")
    assert "boom" not in err["message"] and str(GOLDEN) not in r.text
    assert "Traceback" not in caplog.text and str(GOLDEN) not in caplog.text and "/home/" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_exactly_these_routes(client):
    routes = {(m, r.path) for r in client.app.routes if hasattr(r, "methods") for m in r.methods
              if m not in ("HEAD", "OPTIONS")}
    assert routes == {
        ("GET", "/health"), ("GET", "/snapshot"), ("GET", "/runlog"), ("GET", "/documents/{document_id}"),
        ("GET", "/records/{path:path}"), ("POST", "/findings/{finding_id}/review"),
        ("POST", "/accusations/otp"), ("POST", "/accusations"), ("DELETE", "/accusations/{accusation_id}"),
        ("POST", "/candidates/{hypothesis_id}/promote"), ("POST", "/candidates/{hypothesis_id}/promotion/revoke"),
        ("GET", "/research/schemes/{scheme}"), ("POST", "/research/lookup"), ("GET", "/engine"),
        ("GET", "/cases/{hypothesis_id}/briefing"), ("POST", "/cases/{hypothesis_id}/ask"),  # task 65, read-only
        ("GET", "/operator"),  # task 64, read-only (files only)
        ("POST", "/operator/request"),  # task 69: a requisition slip from the desk (inbox line, never the database)
        ("GET", "/cases/{hypothesis_id}/briefing/audio"), ("GET", "/voice/alert/{alert_id}"),  # task 67, Gradium
        ("POST", "/voice/say"), ("GET", "/voice/said"), ("POST", "/cases/{hypothesis_id}/ask/audio"),
    }


def test_cors_allows_dev_origin_only(client):
    ok = client.get("/snapshot", headers={"Origin": DEV_ORIGIN})
    assert ok.headers["access-control-allow-origin"] == DEV_ORIGIN
    pre = client.options("/accusations", headers={"Origin": DEV_ORIGIN, "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": "content-type"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == DEV_ORIGIN
    evil = client.get("/snapshot", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers
    assert ok.headers["access-control-allow-origin"] != "*"


def test_settings_vonage_fields(tmp_path, monkeypatch):
    for name in ("VONAGE_API_KEY", "VONAGE_API_SECRET", "VONAGE_VERIFY_TO", "AUDIT_CLUE_TWOFA"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(f"VONAGE_API_KEY=vk\nVONAGE_API_SECRET=vs-secret\nVONAGE_VERIFY_TO={PHONE}\n")
    s = load_settings(env)
    assert (s.vonage_api_key, s.vonage_api_secret, s.vonage_verify_to) == ("vk", "vs-secret", PHONE)
    assert s.twofa_mode == "offline"
    for text in (repr(s), str(s)):
        assert "vs-secret" not in text and PHONE not in text and "vk" not in text.replace("vonage", "")
    env.write_text("AUDIT_CLUE_TWOFA=vonage\n")
    assert load_settings(env).twofa_mode == "vonage"
    env.write_text("AUDIT_CLUE_TWOFA=sms\n")
    with pytest.raises(ValueError):
        load_settings(env)


# --- fix round 1 -----------------------------------------------------------------------------


def documented_fingerprint(finding: dict) -> str:
    """The approval hash exactly as API_CONTRACT.md defines it, written out independently."""
    a = finding["accusation"]
    data = {"hypothesis_id": finding["hypothesis_id"], "person_id": finding["person_id"],
            "accusation": {k: a[k] for k in ("name", "employee_id", "transaction_ids", "document_ids", "reasoning")}}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def finding_of(snap: dict, finding_id: str) -> dict:
    return next(f for f in snap["findings"] if f["finding_id"] == finding_id)


def rewrite_f004(run_dir) -> dict:
    data = golden_snapshot()
    finding_of(data, "F-004")["accusation"]["reasoning"] += " (rewritten by the pipeline)"
    write_snapshot_dict(run_dir, data)
    return data


# I1: the approval is bound to the text the auditor saw


def test_snapshot_exposes_fingerprint_with_documented_definition(client):
    snap = client.get("/snapshot").json()
    Snapshot.model_validate(snap)
    golden = golden_snapshot()
    for f, g in zip(snap["findings"], golden["findings"]):
        assert f.pop("fingerprint") == documented_fingerprint(g)
    assert snap == golden


def test_review_with_stale_fingerprint_is_409_text_changed(client, run_dir):
    seen = finding_of(client.get("/snapshot").json(), "F-004")["fingerprint"]
    data = rewrite_f004(run_dir)
    current = documented_fingerprint(finding_of(data, "F-004"))
    for key in ("fingerprint", "text_sha256"):
        r = client.post("/findings/F-004/review", json={"decision": "approved", key: seen})
        err = assert_error(r, 409, "text_changed", details=True)
        assert err["details"]["fingerprint"] == current
        assert err["details"]["accusation"]["reasoning"].endswith("(rewritten by the pipeline)")
    assert not approvals(run_dir)
    r = client.post("/findings/F-004/review", json={"decision": "approved", "fingerprint": current})
    assert r.status_code == 200 and r.json()["fingerprint"] == current
    assert approvals(run_dir)[-1]["fingerprint"] == current


def test_review_without_fingerprint_returns_approved_text_and_hash(client):
    r = client.post("/findings/F-004/review", json={"decision": "approved"})
    body = r.json()
    assert body["fingerprint"] == documented_fingerprint(finding_of(golden_snapshot(), "F-004"))
    assert body["accusation"] == finding_of(golden_snapshot(), "F-004")["accusation"]


def test_authorization_row_carries_documented_fingerprints(client, run_dir):
    client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    row = [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"][0]
    assert row["fingerprints"] == {"F-007": documented_fingerprint(finding_of(golden_snapshot(), "F-007"))}
    assert row["v"] == 1 and row["run_id"] == golden_snapshot()["run_id"] and row["profile"] == "practice"


# I2: a damaged approvals file fails closed


def damage_cases():
    return {
        "torn_last_line": lambda text: text[:-10],
        "garbage_line": lambda text: text.split("\n", 1)[0] + "\nnot json\n" + text.split("\n", 1)[1],
        "incomplete_record": lambda text: text + '{"type":"review"}\n',
        "bad_decision": lambda text: text + text.splitlines()[0].replace('"rejected"', '"maybe"').replace(
            '"approved"', '"maybe"') + "\n",
        "blank_line": lambda text: "\n" + text,
        "offline_marked_verified": lambda text: text + json.dumps({
            "v": 1, "type": "accusation_authorized", "run_id": "r", "at": "2027-01-15T08:00:00Z", "batch_id": "B",
            "profile": "practice", "twofa_mode": "offline", "twofa_verified": True, "challenge_id": "c",
            "finding_ids": ["F-007"], "fingerprints": {"F-007": "0" * 64}}) + "\n",
    }


@pytest.mark.parametrize("case", list(damage_cases()))
def test_damaged_approvals_file_fails_closed(run_dir, clock, case):
    client = make_client(run_dir, clock)
    approve(client)
    client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "Refund on file."})
    path = run_dir / "approvals.jsonl"
    path.write_text(damage_cases()[case](path.read_text()))
    client = make_client(run_dir, clock)  # restart
    r = client.get("/snapshot")
    assert r.status_code == 200
    Snapshot.model_validate(r.json())
    assert finding_of(r.json(), "F-004")["review"]["decision"] is None  # no overlay from a damaged file
    for call in (
        lambda: client.post("/findings/F-004/review", json={"decision": "approved"}),
        lambda: client.post("/accusations/otp", headers=JSON),
        lambda: client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}),
    ):
        err = assert_error(call(), 503, "approvals_corrupt")
        assert "line" in err["message"] and str(run_dir) not in err["message"]
    assert not [x for x in path.read_text().splitlines() if '"accusation_authorized"' in x and '"B-' in x]


# I3: revocation and supersession


def test_rejecting_an_authorized_finding_revokes_it(client, run_dir):
    client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert "authorization" in finding_of(client.get("/snapshot").json(), "F-007")
    r = client.post("/findings/F-007/review", json={"decision": "rejected", "reason": "Authorised by mistake."})
    # F-007 is approved in the snapshot itself, so its review cannot be changed: already_decided.
    assert_error(r, 409, "already_decided")
    approve(client)  # F-004: decided here, so it can be revoked here
    client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": None})
    r = client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "Authorised by mistake."})
    assert r.status_code == 200 and "authorization" not in r.json()
    snap = client.get("/snapshot").json()
    assert "authorization" not in finding_of(snap, "F-004")
    assert finding_of(snap, "F-004")["review"]["decision"] == "rejected"
    revoked = [x for x in approvals(run_dir) if x["type"] == "authorization_revoked"]
    assert len(revoked) == 1 and revoked[0]["finding_id"] == "F-004" and revoked[0]["reason"]
    approve(client)
    again = client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": None})
    assert again.json()["accusations"][0]["status"] == "authorized"


def test_offline_authorization_is_superseded_by_a_vonage_one(run_dir, clock):
    offline = make_client(run_dir, clock)
    offline.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    fake = FakeVonage()
    vonage = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    otp = request_code(vonage)
    assert otp["finding_ids"] == ["F-007"]
    r = vonage.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"})
    assert r.status_code == 202, r.text
    assert r.json()["twofa_verified"] is True and r.json()["accusations"][0]["status"] == "authorized"
    auth = finding_of(vonage.get("/snapshot").json(), "F-007")["authorization"]
    assert auth["twofa_mode"] == "vonage" and auth["twofa_verified"] is True
    # a verified authorisation is not replaced again
    assert_error(vonage.post("/accusations/otp", headers=JSON), 409, "nothing_to_accuse")


# I4


def test_offline_code_never_records_twofa_verified(client, run_dir):
    code = request_code(client)["offline_code"]
    r = client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code})
    assert r.json()["twofa_verified"] is False
    assert [x["twofa_verified"] for x in approvals(run_dir) if x["type"] == "accusation_authorized"] == [False]


# I5: the snapshot shows the pending state, a second batch works


def test_snapshot_overlays_authorization_and_second_batch_works(client):
    r = client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    snap = client.get("/snapshot").json()
    Snapshot.model_validate(snap)
    auth = finding_of(snap, "F-007")["authorization"]
    assert auth == {"status": "authorized", "batch_id": r.json()["batch_id"], "at": "2027-01-15T08:00:00Z",
                    "twofa_mode": "offline", "twofa_verified": False}
    approve(client)
    # the UI's batch: every approved, not-accused finding
    r = client.post("/accusations", json={"finding_ids": ["F-004", "F-007"], "otp_code": None})
    assert r.status_code == 202
    assert {a["finding_id"]: a["status"] for a in r.json()["accusations"]} == {
        "F-004": "authorized", "F-007": "already_authorized"}
    assert "authorization" in finding_of(client.get("/snapshot").json(), "F-004")


def test_overlay_ignores_rows_of_another_run(client, run_dir):
    approve(client)
    data = golden_snapshot()
    data["run_id"] = "2026-11-29T00-00-00Z"
    write_snapshot_dict(run_dir, data)
    assert finding_of(client.get("/snapshot").json(), "F-004")["review"]["decision"] is None


# I6: practice needs no code; codes are bound to a finding set


def test_practice_in_vonage_mode_needs_no_code(run_dir, clock):
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    r = client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert r.status_code == 202 and r.json()["twofa_verified"] is False
    assert fake.calls == []


def test_code_without_body_is_bound_to_findings_eligible_then(run_dir, clock):
    make_final(run_dir)
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    assert request_code(client)["finding_ids"] == ["F-007"]
    approve(client)  # F-004 becomes eligible after the code was issued
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004", "F-007"], "otp_code": "123456"}),
                 403, "otp_batch_mismatch")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": "123456"}),
                 403, "otp_batch_mismatch")
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"}).status_code == 202


def test_code_bound_to_text_fails_after_text_changes(run_dir, clock):
    make_final(run_dir)
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(FakeVonage()))
    request_code(client)
    data = golden_snapshot()
    data["profile"] = "final"
    finding_of(data, "F-007")["accusation"]["reasoning"] += " changed"
    write_snapshot_dict(run_dir, data)
    # the auditor's approval of F-007 is in the snapshot itself, so F-007 stays approved; the code does not fit
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "123456"}),
                 403, "otp_batch_mismatch")


# I7: Host allowlist, Origin and JSON content type on state-changing routes


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "127.0.0.1.evil.example", ""])
def test_unknown_host_is_403(client, host):
    assert_error(client.get("/snapshot", headers={"host": host}), 403, "host_not_allowed")
    assert_error(client.post("/accusations/otp", headers={**JSON, "host": host}), 403, "host_not_allowed")


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "LOCALHOST"])
def test_local_hosts_are_allowed(client, host):
    assert client.get("/snapshot", headers={"host": host}).status_code == 200


def test_allow_host_adds_a_name(run_dir, clock):
    client = make_client(run_dir, clock, allowed_hosts=("localhost", "127.0.0.1", "auditbox.lan"))
    assert client.get("/snapshot", headers={"host": "auditbox.lan:8000"}).status_code == 200


def test_cross_site_bodyless_otp_is_refused(client, run_dir):
    r = client.post("/accusations/otp", headers={**JSON, "origin": "https://evil.example"})
    assert_error(r, 403, "origin_not_allowed")
    assert not approvals(run_dir)


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_state_changing_routes_need_json_content_type(client, run_dir, ctype):
    headers = {"content-type": ctype} if ctype else {}
    body = json.dumps({"decision": "approved"}).encode()
    for method, url, content in (("POST", "/findings/F-004/review", body), ("POST", "/accusations/otp", None),
                                 ("POST", "/accusations", b'{"finding_ids":["F-007"],"otp_code":null}'),
                                 ("DELETE", "/accusations/acc_9999a002", None)):
        r = client.request(method, url, content=content, headers=headers)
        assert_error(r, 403, "json_required")
    assert not approvals(run_dir)


def test_refused_preflight_uses_error_shape(client):
    r = client.options("/accusations", headers={"Origin": "https://evil.example",
                                                "Access-Control-Request-Method": "POST"})
    assert_error(r, 403, "origin_not_allowed")


def test_errors_for_allowed_origin_carry_cors_header(client):
    r = client.post("/accusations/otp", headers={"origin": DEV_ORIGIN})  # no content type
    assert_error(r, 403, "json_required")
    assert r.headers["access-control-allow-origin"] == DEV_ORIGIN


# I8: the approvals file never lands in tests/


def test_default_approvals_path_for_a_run_dir_in_tests(clock):
    app = create_app(GOLDEN, settings=settings(), clock=clock)
    assert app.state.approvals_path == api_module.DEFAULT_OUT_DIR / "approvals-golden.jsonl"
    assert not (GOLDEN / "approvals.jsonl").exists()


def test_approvals_file_inside_tests_is_refused(clock, run_dir):
    with pytest.raises(ValueError, match="tests"):
        create_app(run_dir, settings=settings(), clock=clock, approvals_path=GOLDEN / "approvals.jsonl")


def test_default_approvals_path_elsewhere_is_in_the_run_dir(run_dir, clock):
    app = create_app(run_dir, settings=settings(), clock=clock)
    assert app.state.approvals_path == run_dir / "approvals.jsonl"


# Vonage: cancel before reissue, pending surfaced, brand length


def test_vonage_reissue_cancels_pending_request(run_dir, clock):
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    request_code(client)
    clock.t += 31
    request_code(client)
    methods = [(c.method, c.url.path) for c in fake.calls]
    assert methods == [("POST", "/v2/verify"), ("DELETE", "/v2/verify/rq-1"), ("POST", "/v2/verify")]


def test_vonage_pending_is_a_clear_409(run_dir, clock):
    fake = FakeVonage(start_status=409)
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    err = assert_error(client.post("/accusations/otp", headers=JSON), 409, "otp_pending")
    assert "pending" in err["message"]


def test_vonage_brand_length_is_validated():
    with pytest.raises(ValueError, match="BRAND"):
        VonageProvider(api_key="k", api_secret="s", to=PHONE, brand="A" * 17,
                       client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))


# Minors


def test_deeply_nested_snapshot_is_not_500(client, run_dir):
    good = client.get("/snapshot").json()
    path = run_dir / "snapshot.json"
    path.write_text("[" * 200_000)
    bump_mtime(path)
    r = client.get("/snapshot")
    assert r.status_code == 200 and r.json() == good


@pytest.mark.parametrize("declared", ["application/xhtml+xml", "text/xml", "Text/HTML", "image/svg+xml"])
def test_scriptable_document_types_are_sandboxed(client, run_dir, declared):
    data = golden_snapshot()
    doc = next(d for d in data["documents"] if d["document_id"] == "doc-99990000000000000a01")
    doc["content_type"] = declared
    write_snapshot_dict(run_dir, data)
    r = client.get("/documents/doc-99990000000000000a01")
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] in ("text/html", "application/octet-stream")
    assert "sandbox" in r.headers["content-security-policy"]


def test_csv_inline_is_served_as_text_plain(client):
    r = client.get("/documents/doc-99990000000000000c01?inline=1")
    assert r.status_code == 200 and r.headers["content-type"] == "text/plain; charset=utf-8"
    assert client.get("/records/disclosures/all.csv?inline=1").headers["content-type"] == "text/plain; charset=utf-8"
    assert client.get("/documents/doc-99990000000000000c01").headers["content-type"].startswith("text/csv")


@pytest.mark.parametrize("url", ["/records", "/documents/doc-99990000000000000a01/", "/snapshot/"])
def test_no_redirects_only_error_shape(client, url):
    assert_error(client.get(url, follow_redirects=False), 404, "not_found")


def test_snapshot_approval_on_unverified_finding_is_refused(client, run_dir):
    data = golden_snapshot()
    f = finding_of(data, "F-007")
    f["verification_status"] = "failed"
    write_snapshot_dict(run_dir, data)
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}), 409, "not_verified")


# --- task 19a: auditor promotion of a strong candidate ------------------------------------------------

CASE_FP = "c" * 64
PROMO_REASON = "The quarter-end customer confirmed in writing that no such order was ever placed with us."
CANDIDATE = {"hypothesis_id": "H-040", "person_id": "p-99906", "employee_no": "900006", "status": "strong_candidate",
             "case_fingerprint": CASE_FP, "missing_elements": ["a documented target that depended on these entries"],
             "checks": ["Was the quarter-end sale returned in January?", "Is the customer a related party?"],
             "refusals": [], "promotable": True, "promoted": False}


def with_candidates(run_dir, *extra, promoted_finding=False, profile="practice") -> dict:
    data = golden_snapshot()
    data["profile"] = profile
    data["candidates"] = [dict(CANDIDATE), *extra]
    if promoted_finding:
        f = json.loads(json.dumps(finding_of(data, "F-004")))
        f.update(finding_id="F-p-99906", hypothesis_id="H-040", person_id="p-99906", promoted=True,
                 missing_elements=["a documented target that depended on these entries"],
                 promotion={"promoted_by": "Avery Q. Ledgerwood", "reason": PROMO_REASON,
                            "at": "2026-11-29T09:00:00Z", "case_fingerprint": CASE_FP})
        f["accusation"]["reasoning"] += f' No document shows a target; the auditor concluded, because: "{PROMO_REASON}"'
        data["findings"].append(f)
        data["candidates"][0]["promoted"] = True
    Snapshot.model_validate(data)
    write_snapshot_dict(run_dir, data)
    return data


def promote(client, hypothesis_id="H-040", **kw):
    body = {"person_id": "p-99906", "promoted_by": "Avery Q. Ledgerwood", "reason": PROMO_REASON,
            "acknowledged_checks": list(CANDIDATE["checks"]), "case_fingerprint": CASE_FP, "employee_no": "900006"}
    body.update(kw)
    return client.post(f"/candidates/{hypothesis_id}/promote", json=body)


def test_promote_records_one_row_and_sends_or_authorises_nothing(client, run_dir):
    from auditclue import accuse

    data = with_candidates(run_dir)
    r = promote(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "promoted" and body["case_fingerprint"] == CASE_FP and "Nothing was sent" in body["notice"]
    rows = approvals(run_dir)
    assert [x["type"] for x in rows] == ["candidate_promoted"]
    assert rows[0]["reason"] == PROMO_REASON and rows[0]["acknowledged_checks"] == CANDIDATE["checks"]
    assert rows[0]["run_id"] == data["run_id"] and rows[0]["promoted_by"] == "Avery Q. Ledgerwood"
    # a promotion is never an approval, and the sender's reader accepts the row
    assert accuse.load_approvals(approvals_path=run_dir / "approvals.jsonl", run_id=data["run_id"]) == []
    assert ("H-040", "p-99906") in accuse.load_promotions(run_dir / "approvals.jsonl", data["run_id"])
    snap = client.get("/snapshot").json()
    Snapshot.model_validate(snap)
    cand = snap["candidates"][0]
    assert cand["promotion"]["current"] is True and cand["promotion"]["reason"] == PROMO_REASON
    assert snap["findings"] == [dict(f, fingerprint=f["fingerprint"]) for f in snap["findings"]]
    assert "p-99906" not in {f["person_id"] for f in snap["findings"]}  # the finding comes with the next export
    assert_error(promote(client), 409, "already_promoted")
    assert len(approvals(run_dir)) == 1


@pytest.mark.parametrize("change, status, code", [
    ({"hypothesis_id": "H-999"}, 404, "not_found"),
    ({"person_id": "p-99901"}, 404, "not_found"),  # not on H-040
    ({"person_id": "p-99905"}, 409, "not_promotable"),  # on H-040, but not a strong candidate
    ({"case_fingerprint": "d" * 64}, 409, "case_changed"),
    ({"acknowledged_checks": ["Was the quarter-end sale returned in January?"]}, 409, "acknowledgement_incomplete"),
    ({"acknowledged_checks": []}, 409, "acknowledgement_incomplete"),
    ({"acknowledged_checks": CANDIDATE["checks"] + ["something else"]}, 409, "acknowledgement_incomplete"),
    ({"acknowledged_checks": CANDIDATE["checks"] * 2}, 409, "acknowledgement_incomplete"),
    ({"employee_no": "900005"}, 400, "employee_no_mismatch"),
    ({"reason": "too short"}, 400, "reason_invalid"),
    ({"reason": "The interview makes it likely that the controller arranged the entries."}, 400, "reason_invalid"),
    ({"reason": 'The controller said "do it" in the meeting with the whole finance team.'}, 400, "reason_invalid"),
    ({"promoted_by": "   "}, 400, "promoted_by_required"),
    ({"reason": None}, 422, "invalid_request"),
    ({"extra": 1}, 422, "invalid_request"),
])
def test_promote_refusals_write_nothing(client, run_dir, change, status, code):
    with_candidates(run_dir)
    hypothesis_id = change.pop("hypothesis_id", "H-040")
    error = assert_error(promote(client, hypothesis_id, **change), status, code,
                         details=code in ("case_changed", "acknowledgement_incomplete", "not_promotable"))
    if code == "case_changed":
        assert error["details"]["case_fingerprint"] == CASE_FP
    assert approvals(run_dir) == []


def test_never_promotable_candidates_are_refused_with_their_reasons(client, run_dir):
    blocked = {**CANDIDATE, "hypothesis_id": "H-060", "person_id": "p-99905", "employee_no": "900005",
               "refusals": ["blocking counter-fact (reversal): the payment was reversed"], "promotable": False}
    with_candidates(run_dir, blocked)
    error = assert_error(promote(client, "H-060", person_id="p-99905", employee_no="900005"), 409, "not_promotable",
                         details=True)
    assert error["details"]["refusals"] == blocked["refusals"]
    # a person who already has a finding needs no promotion
    with_candidates(run_dir, {**CANDIDATE, "hypothesis_id": "H-021", "person_id": "p-99901", "employee_no": "900001"})
    assert_error(promote(client, "H-021", person_id="p-99901", employee_no="900001"), 409, "not_promotable",
                 details=True)
    # a cleared person on a cleared hypothesis is not a candidate
    assert_error(promote(client, "H-031", person_id="p-99904", employee_no="900004"), 409, "not_promotable",
                 details=True)
    assert approvals(run_dir) == []


def test_one_standing_promotion_per_person(client, run_dir):
    with_candidates(run_dir, {**CANDIDATE, "hypothesis_id": "H-070"})
    assert promote(client).status_code == 200
    assert_error(promote(client, "H-070"), 409, "person_already_promoted")
    assert len(approvals(run_dir)) == 1


def test_promote_after_the_evidence_changed_replaces_the_lapsed_promotion(client, run_dir):
    data = with_candidates(run_dir)
    assert promote(client).status_code == 200
    data["candidates"][0]["case_fingerprint"] = "e" * 64
    write_snapshot_dict(run_dir, data)
    snap = client.get("/snapshot").json()
    assert snap["candidates"][0]["promotion"]["current"] is False
    assert promote(client, case_fingerprint="e" * 64).status_code == 200
    assert client.get("/snapshot").json()["candidates"][0]["promotion"]["current"] is True


def test_revoke_promotion(client, run_dir):
    from auditclue import accuse

    data = with_candidates(run_dir)
    revoke = {"person_id": "p-99906", "revoked_by": "Avery Q. Ledgerwood", "reason": "the letter was withdrawn"}
    assert_error(client.post("/candidates/H-040/promotion/revoke", json=revoke), 409, "not_promoted")
    assert promote(client).status_code == 200
    assert_error(client.post("/candidates/H-040/promotion/revoke", json={**revoke, "reason": " "}), 400,
                 "reason_required")
    r = client.post("/candidates/H-040/promotion/revoke", json=revoke)
    assert r.status_code == 200 and r.json()["status"] == "promotion_revoked"
    assert [x["type"] for x in approvals(run_dir)] == ["candidate_promoted", "candidate_promotion_revoked"]
    assert accuse.load_promotions(run_dir / "approvals.jsonl", data["run_id"]) == {}
    assert "promotion" not in client.get("/snapshot").json()["candidates"][0]


def test_a_promoted_finding_follows_the_normal_path_and_a_revocation_stops_it(client, run_dir):
    with_candidates(run_dir, promoted_finding=True)
    assert promote(client).status_code == 200
    approve(client, "F-p-99906")
    r = client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None})
    assert r.status_code == 202, r.text
    assert client.get("/snapshot").json()["findings"][-1]["authorization"]["status"] == "authorized"
    r = client.post("/candidates/H-040/promotion/revoke",
                    json={"person_id": "p-99906", "revoked_by": "Avery Q. Ledgerwood", "reason": "withdrawn"})
    assert r.status_code == 200 and r.json()["authorizations_revoked"] == ["F-p-99906"]
    types = [x["type"] for x in approvals(run_dir)]
    assert types[-2:] == ["authorization_revoked", "candidate_promotion_revoked"]
    assert "authorization" not in client.get("/snapshot").json()["findings"][-1]
    assert_error(client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None}), 409,
                 "promotion_revoked")
    assert_error(client.post("/accusations/otp", json={"finding_ids": ["F-p-99906"]}), 409, "promotion_revoked")


def test_a_promoted_finding_without_its_promotion_cannot_be_approved(client, run_dir):
    with_candidates(run_dir, promoted_finding=True)  # the snapshot says promoted, the approvals file does not
    assert_error(client.post("/findings/F-p-99906/review", json={"decision": "approved"}), 409, "promotion_revoked")
    r = client.post("/findings/F-p-99906/review", json={"decision": "rejected", "reason": "not convinced"})
    assert r.status_code == 200
    assert_error(client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None}), 409,
                 "promotion_revoked")


def test_a_promoted_finding_on_the_final_needs_the_real_second_factor(run_dir, clock):
    with_candidates(run_dir, promoted_finding=True, profile="final")
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage", otp_provider=provider(fake))
    assert promote(client).status_code == 200
    assert fake.calls == []  # promoting sends no code and nothing else
    approve(client, "F-p-99906")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None}), 403,
                 "otp_required")
    request_code(client, {"finding_ids": ["F-p-99906"]})
    r = client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": "123456"})
    assert r.status_code == 202 and r.json()["twofa_verified"] is True


def test_promotion_routes_keep_the_guards(client, run_dir):
    with_candidates(run_dir)
    body = json.dumps({"person_id": "p-99906"}).encode()
    for url in ("/candidates/H-040/promote", "/candidates/H-040/promotion/revoke"):
        assert_error(client.post(url, content=body, headers={"content-type": "text/plain"}), 403, "json_required")
        assert_error(client.post(url, content=body, headers={**JSON, "origin": "https://evil.example"}), 403,
                     "origin_not_allowed")
        assert_error(client.post(url, content=body, headers={**JSON, "host": "evil.example"}), 403,
                     "host_not_allowed")
    (run_dir / "approvals.jsonl").write_text('{"v": 1\n')
    assert_error(promote(client), 503, "approvals_corrupt")
    assert (run_dir / "approvals.jsonl").read_text() == '{"v": 1\n'


# --- task 19a fix round 1 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [
    "Dana Q. Mockford arranged the quarter-end orders, the customer confirmed it.",
    "The customer confirmed it in writing “no such order” to the finance team.",
    "The customer confirmed it in writing and the finance team kept the letter.",
    "The customer letter doc-99990000000000000a01 says no such order was placed.",
    "The customer probably never placed such an order with the finance team.",
    "The customer con.fidently denied the order in writing to the finance team.",
    "x" * 401,
])
def test_promote_refuses_a_reason_that_could_imitate_a_documented_fact(client, run_dir, reason):
    with_candidates(run_dir)
    assert_error(promote(client, reason=reason), 400, "reason_invalid")
    assert approvals(run_dir) == []


def test_promote_says_it_is_provisional_until_the_next_export(client, run_dir):
    with_candidates(run_dir)
    body = promote(client).json()
    assert body["provisional"] is True and "next export" in body["notice"]


def test_a_review_or_authorisation_recorded_before_the_promotion_is_void(client, run_dir):
    data = with_candidates(run_dir, promoted_finding=True)
    f = finding_of(data, "F-p-99906")
    fp = documented_fingerprint(f)
    run_id = data["run_id"]
    rows = [{"v": 1, "type": "review", "run_id": run_id, "at": "2026-11-29T08:00:00Z", "finding_id": "F-p-99906",
             "hypothesis_id": "H-040", "person_id": "p-99906", "decision": "approved", "reason": None, "fingerprint": fp},
            {"v": 1, "type": "accusation_authorized", "run_id": run_id, "at": "2026-11-29T08:01:00Z", "batch_id": "B-0",
             "profile": "practice", "twofa_mode": "offline", "twofa_verified": False, "challenge_id": None,
             "finding_ids": ["F-p-99906"], "fingerprints": {"F-p-99906": fp}},
            {"v": 1, "type": "candidate_promoted", "run_id": run_id, "at": "2026-11-29T09:00:00Z",
             "hypothesis_id": "H-040", "person_id": "p-99906", "case_fingerprint": CASE_FP,
             "promoted_by": "Avery Q. Ledgerwood", "reason": PROMO_REASON, "acknowledged_checks": CANDIDATE["checks"]}]
    (run_dir / "approvals.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    served = finding_of(client.get("/snapshot").json(), "F-p-99906")
    assert served["review"]["decision"] is None and "authorization" not in served
    assert_error(client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None}), 409, "not_approved")
    approve(client, "F-p-99906")  # a review after the promotion counts, then a new authorisation
    assert client.post("/accusations", json={"finding_ids": ["F-p-99906"], "otp_code": None}).status_code == 202
    assert finding_of(client.get("/snapshot").json(), "F-p-99906")["authorization"]["batch_id"] != "B-0"


# --- task 29 part D: bearer token, CORS, /health (frontend BACKEND_TASKS 1-3) ---------------------

ALL_ROUTES = [
    ("GET", "/snapshot", None), ("GET", "/runlog?after_seq=0", None), ("GET", "/documents/doc-99990000000000000a01", None),
    ("GET", "/records/index.csv", None), ("POST", "/findings/F-004/review", {"decision": "approved"}),
    ("POST", "/accusations/otp", {}), ("POST", "/accusations", {"finding_ids": ["F-004"], "otp_code": None}),
    ("DELETE", "/accusations/acc_9999a002", None),
    ("POST", "/candidates/H-040/promote", {}), ("POST", "/candidates/H-040/promotion/revoke", {}),
    ("GET", "/nope", None),
]


def no_auth_client(client) -> TestClient:
    return TestClient(client.app, base_url="http://127.0.0.1", raise_server_exceptions=False)


def assert_unauthorized(r) -> None:
    assert_error(r, 401, "unauthorized")
    assert r.headers["www-authenticate"] == "Bearer"
    assert UI_TOKEN not in r.text


@pytest.mark.parametrize("method,url,body", ALL_ROUTES)
def test_every_route_needs_the_bearer_token(client, run_dir, method, url, body):
    anon = no_auth_client(client)
    for headers in ({}, {"Authorization": "Bearer wrong-token-wrong-token-1234"}, {"Authorization": "Bearer"},
                    {"Authorization": "Bearer "}, {"Authorization": f"Basic {UI_TOKEN}"},
                    {"Authorization": UI_TOKEN}, {"Authorization": f"Bearer {UI_TOKEN}x"},
                    {"Authorization": f"Bearer {UI_TOKEN[:-1]}"}):
        r = anon.request(method, url, headers={**JSON, **headers}, content=json.dumps(body) if body is not None else None)
        assert_unauthorized(r)
    assert not approvals(run_dir)


@pytest.mark.parametrize("name", ["token", "access_token", "auth", "authorization"])
def test_token_in_the_query_string_is_never_accepted(client, name):
    r = no_auth_client(client).get(f"/snapshot?{name}={UI_TOKEN}")
    assert_unauthorized(r)
    r = no_auth_client(client).get(f"/documents/doc-99990000000000000a01?{name}=Bearer%20{UI_TOKEN}")
    assert_unauthorized(r)


def test_bearer_scheme_is_case_insensitive_and_token_compared_in_constant_time(client, monkeypatch):
    calls = []
    real = api_module.hmac.compare_digest

    def spy(a, b):  # noqa: ANN001
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(api_module.hmac, "compare_digest", spy)
    r = no_auth_client(client).get("/snapshot", headers={"Authorization": f"bearer {UI_TOKEN}"})
    assert r.status_code == 200 and calls


def test_unauthorized_for_an_allowed_origin_is_readable_by_the_browser(client):
    r = no_auth_client(client).get("/snapshot", headers={"Origin": DEV_ORIGIN})
    assert_unauthorized(r)
    assert r.headers["access-control-allow-origin"] == DEV_ORIGIN


def test_guards_still_come_before_the_token(client):
    anon = no_auth_client(client)
    assert_error(anon.get("/snapshot", headers={"host": "evil.example"}), 403, "host_not_allowed")
    assert_error(client.post("/accusations/otp", headers={"origin": "https://evil.example", **JSON}), 403,
                 "origin_not_allowed")
    assert_error(client.post("/accusations/otp"), 403, "json_required")


def test_preflight_needs_no_token_and_allows_the_bearer_header(client):
    for origin in ("http://localhost:3000", "http://localhost:3111", "https://auditclue-two.vercel.app"):
        pre = no_auth_client(client).options("/accusations", headers={
            "Origin": origin, "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "authorization, content-type"})
        assert pre.status_code == 200, (origin, pre.text)
        assert pre.headers["access-control-allow-origin"] == origin
        allowed = pre.headers["access-control-allow-headers"].lower()
        assert "authorization" in allowed and "content-type" in allowed
        methods = pre.headers["access-control-allow-methods"]
        assert all(m in methods for m in ("GET", "POST", "DELETE", "OPTIONS"))
        assert "access-control-allow-credentials" not in pre.headers


def test_cors_exposes_content_type_and_disposition(client):
    r = client.get("/documents/doc-99990000000000000a01", headers={"Origin": "https://auditclue-two.vercel.app"})
    assert r.status_code == 200
    exposed = r.headers["access-control-expose-headers"].lower()
    assert "content-type" in exposed and "content-disposition" in exposed


def test_cors_origins_from_settings_replace_the_defaults(run_dir, clock):
    c = make_client(run_dir, clock, settings=settings(cors_origins=["https://ui.example.org"]))
    assert c.get("/snapshot", headers={"Origin": "https://ui.example.org"}).headers[
        "access-control-allow-origin"] == "https://ui.example.org"
    assert "access-control-allow-origin" not in c.get("/snapshot", headers={"Origin": DEV_ORIGIN}).headers


def test_tunnel_host_is_accepted_when_allowed(run_dir, clock):
    c = make_client(run_dir, clock, allowed_hosts=(*api_module.DEFAULT_ALLOWED_HOSTS, "audit-demo.trycloudflare.com"))
    assert c.get("/snapshot", headers={"host": "audit-demo.trycloudflare.com"}).status_code == 200
    assert_error(c.get("/snapshot", headers={"host": "other.trycloudflare.com"}), 403, "host_not_allowed")


def test_health_is_open_and_carries_no_case_data(client):
    r = no_auth_client(client).get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "contract_version": "0.3", "profile": golden_snapshot()["profile"],
                        "auth": "required"}
    snap = golden_snapshot()
    assert snap["run_id"] not in r.text
    assert_error(no_auth_client(client).get("/health", headers={"host": "evil.example"}), 403, "host_not_allowed")
    assert_unauthorized(no_auth_client(client).post("/health", headers=JSON, content=b"{}"))


def test_health_without_a_snapshot(run_dir, clock):
    (run_dir / "snapshot.json").unlink()
    r = make_client(run_dir, clock).get("/health")
    assert r.status_code == 200 and r.json()["profile"] is None and r.json()["status"] == "ok"


def test_no_auth_mode_serves_without_a_token(run_dir, clock):
    app = create_app(run_dir, run_dir / "records", run_dir / "documents", clock=clock,
                     settings=settings(ui_token=""), no_auth=True)
    anon = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    assert anon.get("/snapshot").status_code == 200
    assert anon.get("/health").json()["auth"] == "disabled"


def test_server_refuses_to_start_without_a_ui_token(run_dir, clock):
    with pytest.raises(ValueError, match="AUDITCLUE_UI_TOKEN"):
        create_app(run_dir, settings=settings(ui_token=""), clock=clock)


def test_server_refuses_a_short_ui_token(run_dir, clock):
    with pytest.raises(ValueError, match="at least"):
        create_app(run_dir, settings=settings(ui_token="short"), clock=clock)


def test_the_organisers_token_is_never_the_ui_token(run_dir, clock):
    same = Settings(token=UI_TOKEN, gemini_keys=[], ui_token=UI_TOKEN)
    with pytest.raises(ValueError) as exc:
        create_app(run_dir, settings=same, clock=clock)
    assert UI_TOKEN not in str(exc.value)
    with pytest.raises(ValueError):
        create_app(run_dir, settings=same, clock=clock, no_auth=True)


def test_settings_read_ui_token_and_cors_origins(tmp_path, monkeypatch):
    for name in ("AUDITCLUE_UI_TOKEN", "AUDITCLUE_CORS_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(f"AUDITCLUE_UI_TOKEN={UI_TOKEN}\nAUDITCLUE_CORS_ORIGINS= https://a.example , http://localhost:3111,\n")
    s = load_settings(env)
    assert s.ui_token == UI_TOKEN
    assert s.cors_origins == ["https://a.example", "http://localhost:3111"]
    assert UI_TOKEN not in repr(s) and UI_TOKEN not in str(s)
    env.write_text("")
    assert load_settings(env).ui_token == "" and load_settings(env).cors_origins == []


def test_default_cors_origins_are_the_three_frontend_origins():
    assert set(api_module.DEFAULT_CORS_ORIGINS) == {"http://localhost:3000", "http://localhost:3111",
                                                   "https://auditclue-two.vercel.app"}


class _FakeUvicorn:
    def __init__(self) -> None:
        self.ran = []

    def run(self, app, **kw):  # noqa: ANN001
        self.ran.append((app, kw))


@pytest.fixture
def fake_uvicorn(monkeypatch):
    import sys

    fake = _FakeUvicorn()
    monkeypatch.setitem(sys.modules, "uvicorn", fake)
    return fake


def test_main_refuses_to_start_without_token_unless_no_auth(run_dir, monkeypatch, fake_uvicorn, capsys, caplog):
    monkeypatch.setattr(api_module, "load_settings", lambda *a, **k: settings(ui_token=""))
    with pytest.raises(SystemExit) as exc:
        api_module.main(["--run-dir", str(run_dir)])
    assert exc.value.code == 2 and "AUDITCLUE_UI_TOKEN" in capsys.readouterr().err
    assert not fake_uvicorn.ran
    api_module.main(["--run-dir", str(run_dir), "--no-auth"])
    assert len(fake_uvicorn.ran) == 1
    assert "WITHOUT AUTHENTICATION" in caplog.text


def test_main_starts_with_token_and_never_logs_it(run_dir, monkeypatch, fake_uvicorn, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(api_module, "load_settings", lambda *a, **k: settings())
    api_module.main(["--run-dir", str(run_dir), "--allow-host", "audit-demo.trycloudflare.com"])
    app = fake_uvicorn.ran[0][0]
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    assert_unauthorized(c.get("/snapshot", headers={"host": "audit-demo.trycloudflare.com"}))
    assert c.get("/snapshot", headers={"host": "audit-demo.trycloudflare.com", **AUTH}).status_code == 200
    assert UI_TOKEN not in caplog.text and "tok-secret" not in caplog.text


def test_main_cors_origin_flag_overrides_settings(run_dir, monkeypatch, fake_uvicorn):
    monkeypatch.setattr(api_module, "load_settings", lambda *a, **k: settings(cors_origins=["https://a.example"]))
    api_module.main(["--run-dir", str(run_dir), "--cors-origin", "https://b.example"])
    c = TestClient(fake_uvicorn.ran[0][0], base_url="http://127.0.0.1", headers=AUTH)
    assert c.get("/snapshot", headers={"Origin": "https://b.example"}).headers.get(
        "access-control-allow-origin") == "https://b.example"
    assert "access-control-allow-origin" not in c.get("/snapshot", headers={"Origin": "https://a.example"}).headers


# --- task 29 parts A/C: research routes ---------------------------------------------------------

from auditclue import research as research_module  # noqa: E402

TAVILY_KEY = "tvly-test-secret-key"
GENERIC = "payments to a vendor with no registered address approved by the person who prepared them"


class FakeTavily:
    def __init__(self, status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "nope"})
        query = json.loads(request.content)["query"]
        return httpx.Response(200, json={"query": query, "results": [
            {"title": "Billing schemes explained", "url": "https://good.example.org/a", "content": "c" * 900,
             "score": 0.9},
            {"title": "Post", "url": "https://www.linkedin.com/pulse/x", "content": "y", "score": 0.5},
            {"title": "Vendor fraud red flags", "url": "https://other.example.net/b", "content": "short", "score": 0.4},
        ]})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class FakeSummaryLLM:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[list] = []
        self.fail = fail

    def extract(self, parts, schema):
        self.calls.append(parts)
        if self.fail:
            raise RuntimeError("gemini down")
        return research_module.LookupSummary(summary="One. Two. Three.")


CUSTOMERS = ("Record,Customer list\nSource,\"Mockridge Fabrication, Inc.\"\n\nCustomer ID,Name,City\n"
             "customer-99931,Fauxton Retail Group,Samplemouth\n")


@pytest.fixture
def research_run(run_dir, tmp_path):
    (run_dir / "records" / "company" / "customer-list.csv").write_text(CUSTOMERS, encoding="utf-8")
    facts = tmp_path / "facts"
    facts.mkdir()
    (facts / "doc-1.json").write_text(json.dumps({"document_id": "doc-1", "facts": [
        {"kind": "household_contact", "label": "Contact", "subject_name": "Quorra V. Dumbleton",
         "counterparty": None, "value": "spouse"}]}), encoding="utf-8")
    return run_dir, facts


def research_client(research_run, clock, *, tavily=None, llm=None, gemini=False, key=TAVILY_KEY, **kw):
    run_dir, facts = research_run
    s = Settings(token="tok-secret", ui_token=UI_TOKEN, tavily_key=key, gemini_keys=["g-secret"] if gemini else [])
    kw.setdefault("facts_dir", facts)
    return make_client(run_dir, clock, settings=s, research_transport=(tavily or FakeTavily()).transport,
                       research_llm=llm, **kw)


def lookup(client, description=GENERIC, **headers):
    return client.post("/research/lookup", json={"description": description}, headers=headers)


def lookup_log(run_dir) -> list[dict]:
    path = run_dir / "research_lookups.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_scheme_brief_route(client):
    r = client.get("/research/schemes/phantom_supplier")
    assert r.status_code == 200
    body = r.json()
    assert body["cluster_id"] == "shell_vendor" and body["title"] and body["description"]
    assert body["ledger_signals"] and body["documents"] and 1 <= len(body["sources"]) <= 5
    assert all(set(s) == {"title", "url"} for s in body["sources"])
    for scheme in [h["scheme"] for h in golden_snapshot()["hypotheses"]]:
        r = client.get(f"/research/schemes/{scheme}")
        assert r.status_code in (200, 404), scheme
        if r.status_code == 404:
            assert_error(r, 404, "not_found")


def test_scheme_brief_unknown_is_neutral_404(client):
    err = assert_error(client.get("/research/schemes/Mockford-secret-scheme"), 404, "not_found")
    assert "Mockford" not in err["message"]
    assert_unauthorized(no_auth_client(client).get("/research/schemes/phantom_supplier"))


def test_lookup_passes_calls_tavily_once_and_logs(research_run, clock):
    tavily, llm = FakeTavily(), FakeSummaryLLM()
    c = research_client(research_run, clock, tavily=tavily, llm=llm, gemini=True)
    r = lookup(c)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(tavily.requests) == 1
    sent = json.loads(tavily.requests[0].content)
    assert sent["query"].startswith(GENERIC) and "linkedin.com" in sent["exclude_domains"]
    assert tavily.requests[0].headers["authorization"] == f"Bearer {TAVILY_KEY}"
    assert body["check"] == {"result": "passed", "rule": None}
    assert body["query"] == sent["query"] and body["cached"] is False
    assert [x["url"] for x in body["results"]] == ["https://good.example.org/a", "https://other.example.net/b"]
    assert all(set(x) == {"title", "url", "snippet"} for x in body["results"])
    assert len(body["results"][0]["snippet"]) <= 400
    assert body["summary"] == "One. Two. Three." and len(llm.calls) == 1
    assert GENERIC in llm.calls[0][0]
    assert "notice" in body and TAVILY_KEY not in r.text and "g-secret" not in r.text
    log = lookup_log(research_run[0])
    assert len(log) == 1
    assert log[0]["query"] == sent["query"] and log[0]["result"] == "passed" and log[0]["rule"] is None
    assert log[0]["results"] == 2 and log[0]["live"] is True and log[0]["at"]
    assert TAVILY_KEY not in (research_run[0] / "research_lookups.jsonl").read_text()


def test_lookup_without_gemini_key_has_no_summary(research_run, clock):
    llm = FakeSummaryLLM()
    r = lookup(research_client(research_run, clock, llm=llm))
    assert r.status_code == 200 and r.json()["summary"] is None and llm.calls == []


def test_lookup_summary_failure_still_returns_results(research_run, clock):
    r = lookup(research_client(research_run, clock, llm=FakeSummaryLLM(fail=True), gemini=True))
    assert r.status_code == 200 and r.json()["summary"] is None and r.json()["results"]


@pytest.mark.parametrize("description,rule,term", [
    ("payments approved by Mockford", "case_name", "Mockford"),          # staff directory
    ("invoices from Plainmock paid fast", "case_name", "Plainmock"),     # supplier list
    ("supplier in Samplemouth paid twice", "case_name", "Samplemouth"),  # city
    ("refunds to Fauxton customers", "case_name", "Fauxton"),            # customer list
    ("household contact Dumbleton holds the account", "case_name", "Dumbleton"),  # document facts
    ("payee Phantomly set up by the clerk", "case_name", "Phantomly"),   # snapshot subject node
    ("invoice 99505 paid twice", "number", "99505"),
    ("account ACCT-999900004471 changed", "number", "999900004471"),
    ("платёж to a vendor", "non_latin", "плат"),
])
def test_lookup_blocked_by_each_rule_without_echo(research_run, clock, description, rule, term):
    tavily = FakeTavily()
    c = research_client(research_run, clock, tavily=tavily)
    r = lookup(c, description)
    err = assert_error(r, 400, "unsafe_query", details=True)
    assert err["details"] == {"rule": rule}
    assert term.casefold() not in r.text.casefold()
    assert tavily.requests == []
    log = lookup_log(research_run[0])
    assert log[-1]["result"] == "blocked" and log[-1]["rule"] == rule and log[-1]["query"] is None
    assert term.casefold() not in (research_run[0] / "research_lookups.jsonl").read_text().casefold()


def test_lookup_case_identifier_rule(research_run, clock):
    run_dir, facts = research_run
    staff = run_dir / "records" / "company" / "staff-directory.csv"
    staff.write_text(staff.read_text().replace("900001", "417"), encoding="utf-8")
    r = lookup(research_client(research_run, clock), "item 417 posted twice")
    assert assert_error(r, 400, "unsafe_query", details=True)["details"] == {"rule": "case_identifier"}


def test_lookup_without_tavily_key_is_503(research_run, clock):
    tavily = FakeTavily()
    r = lookup(research_client(research_run, clock, tavily=tavily, key=""))
    assert "Tavily" in assert_error(r, 503, "research_unavailable")["message"]
    assert tavily.requests == []


def test_lookup_with_unloadable_terms_is_503_and_says_why(research_run, clock):
    tavily = FakeTavily()
    run_dir, _ = research_run
    (run_dir / "records" / "company" / "customer-list.csv").unlink()
    r = lookup(research_client(research_run, clock, tavily=tavily))
    err = assert_error(r, 503, "research_unavailable")
    assert "customer-list.csv" in err["message"] and str(run_dir) not in r.text
    assert tavily.requests == []


def test_lookup_with_missing_city_column_is_503(research_run, clock):
    run_dir, _ = research_run
    for name in ("staff-directory.csv", "supplier-list.csv", "customer-list.csv"):
        path = run_dir / "records" / "company" / name
        path.write_text(path.read_text().replace(",Site,", ",Location,").replace(",City", ",Town"), encoding="utf-8")
    err = assert_error(lookup(research_client(research_run, clock)), 503, "research_unavailable")
    assert "City or Site" in err["message"]


def test_lookup_without_facts_dir_is_503(research_run, clock):
    tavily = FakeTavily()
    r = lookup(research_client(research_run, clock, tavily=tavily, facts_dir=None))
    assert "--dataset" in assert_error(r, 503, "research_unavailable")["message"]
    assert tavily.requests == []


def test_lookup_unreadable_facts_is_503(research_run, clock):
    (research_run[1] / "doc-2.json").write_text("{broken", encoding="utf-8")
    assert_error(lookup(research_client(research_run, clock)), 503, "research_unavailable")


def test_lookup_without_snapshot_is_503(research_run, clock):
    (research_run[0] / "snapshot.json").unlink()
    assert_error(lookup(research_client(research_run, clock)), 503, "research_unavailable")


def test_lookup_rate_limit_and_cap(research_run, clock):
    tavily = FakeTavily()
    c = research_client(research_run, clock, tavily=tavily, research_max_searches=2)
    assert lookup(c).status_code == 200
    r = lookup(c, "ghost employee paid above grade")
    assert_error(r, 429, "research_rate_limited")
    assert int(r.headers["retry-after"]) == 10
    clock.t += 4
    assert int(lookup(c, "ghost employee paid above grade").headers["retry-after"]) == 6
    assert lookup(c).json()["cached"] is True  # a cached query is free and not rate limited
    clock.t += 10
    assert lookup(c, "ghost employee paid above grade").status_code == 200
    clock.t += 10
    assert_error(lookup(c, "expense claim higher than its receipt"), 429, "research_cap_reached")
    assert len(tavily.requests) == 2
    # the cap is counted from the log, so a restart does not reset it
    c2 = research_client(research_run, clock, tavily=tavily, research_max_searches=2)
    clock.t += 60
    assert_error(lookup(c2, "expense claim higher than its receipt"), 429, "research_cap_reached")
    assert len(tavily.requests) == 2


def test_lookup_provider_error_is_502_and_logged(research_run, clock):
    r = lookup(research_client(research_run, clock, tavily=FakeTavily(status=500)))
    err = assert_error(r, 502, "research_provider_error")
    assert TAVILY_KEY not in r.text and "500" in err["message"]
    assert lookup_log(research_run[0])[-1]["result"] == "error"


def test_lookup_guards(research_run, clock):
    tavily = FakeTavily()
    c = research_client(research_run, clock, tavily=tavily)
    assert_unauthorized(no_auth_client(c).post("/research/lookup", json={"description": GENERIC}))
    assert_error(c.post("/research/lookup", content=json.dumps({"description": GENERIC})), 403, "json_required")
    assert_error(c.post("/research/lookup", json={"description": GENERIC},
                        headers={"origin": "https://evil.example"}), 403, "origin_not_allowed")
    assert_error(c.post("/research/lookup", json={"description": GENERIC, "force": True}), 422, "invalid_request")
    assert_error(c.post("/research/lookup", json={"description": ""}), 422, "invalid_request")
    long = c.post("/research/lookup", json={"description": "word " * 100})
    assert_error(long, 422, "invalid_request")
    assert "word word" not in long.text
    assert tavily.requests == []


def test_lookup_changes_no_case_state(research_run, clock):
    run_dir, _ = research_run
    c = research_client(research_run, clock)
    before = c.get("/snapshot").json()
    assert lookup(c).status_code == 200
    assert c.get("/snapshot").json() == before
    assert not approvals(run_dir)


def test_research_files_for_a_run_dir_in_tests_go_to_out(clock, tmp_path):
    app = create_app(GOLDEN, settings=settings(), clock=clock)
    assert not app.state.research_dir.resolve().is_relative_to(api_module.TESTS_DIR.resolve())


def test_main_passes_the_dataset_facts_dir(run_dir, monkeypatch, fake_uvicorn, tmp_path):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(api_module, "load_settings", lambda *a, **k: settings())
    api_module.main(["--run-dir", str(run_dir), "--dataset", "final"])
    assert fake_uvicorn.ran[0][0].state.facts_dir == tmp_path / "data" / "final" / "state" / "facts"
    api_module.main(["--run-dir", str(run_dir), "--facts-dir", str(tmp_path / "f")])
    assert fake_uvicorn.ran[1][0].state.facts_dir == tmp_path / "f"


# ---------------------------------------------------------------- GET /engine (task 33)

def test_engine_needs_the_token_and_serves_stats_and_journal(run_dir, clock, tmp_path):
    from auditclue import chlog

    state = tmp_path / "state"
    state.mkdir()
    (state / chlog.STATS).write_text(json.dumps({
        "engine": chlog.ENGINE, "version": "25.8.2.1", "ledger_lines": 107930,
        "tables": [{"name": "ledger_lines", "rows": 107930, "bytes": 3392198, "engine": "MergeTree"}]}))
    (state / chlog.JOURNAL).write_text(
        json.dumps({"label": "leads.fast_payment:find", "sql": "SELECT 1", "ms": 12.5, "rows": 3}) + "\n"
        + json.dumps({"label": "people:table_columns", "sql": "SELECT 2", "ms": 2.0, "rows": 9}) + "\n{torn")
    client = make_client(run_dir, clock)
    client.app.state.engine_state_dir = state
    assert_error(client.get("/engine", headers={"Authorization": ""}), 401, "unauthorized")
    response = client.get("/engine")
    assert response.status_code == 200
    assert response.json() == {
        "engine": "ClickHouse (chDB embedded)", "version": "25.8.2.1",
        "tables": [{"name": "ledger_lines", "rows": 107930, "bytes": 3392198}],
        "queries": {"count": 2, "total_ms": 14.5, "slowest": [
            {"label": "leads.fast_payment:find", "ms": 12.5, "rows": 3, "sql": "SELECT 1"},
            {"label": "people:table_columns", "ms": 2.0, "rows": 9, "sql": "SELECT 2"}]},
        "ledger_lines": 107930}


def test_engine_without_stats_or_journal_is_empty_not_an_error(run_dir, clock, tmp_path):
    client = make_client(run_dir, clock)
    client.app.state.engine_state_dir = tmp_path
    body = client.get("/engine").json()
    assert body["version"] is None and body["tables"] == [] and body["queries"]["count"] == 0


def test_engine_without_snapshot_or_dataset_is_503(run_dir, clock):
    (run_dir / "snapshot.json").unlink()
    assert_error(make_client(run_dir, clock).get("/engine"), 503, "engine_unavailable")


# --- task 31: security headers, body limits, OTP cap, bind address -------------------------


@pytest.mark.parametrize("path", ["/health", "/snapshot", "/no-such-route", "/documents/doc-unknown"])
def test_every_json_response_carries_the_security_headers(client, path):
    r = client.get(path)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"


def test_rejections_from_the_guard_carry_the_security_headers(client):
    r = client.get("/snapshot", headers={"Authorization": ""})
    assert r.status_code == 401
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    r = client.get("/snapshot", headers={"Host": "evil.example"})
    assert r.status_code == 403 and r.headers["referrer-policy"] == "no-referrer"


def test_documents_keep_their_own_csp_and_are_not_cached(client):
    html = client.get("/documents/doc-99990000000000000a01")
    assert html.headers["content-security-policy"] == api_module.SANDBOX_CSP  # not replaced by the JSON policy
    assert html.headers["cache-control"] == "no-store" and html.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("host", ["[::1]evil.example", "127.0.0.1@evil.example", "localhost:80:80", "evil.example",
                                  "127.0.0.1.evil.example"])
def test_malformed_or_foreign_host_header_is_refused(client, host):
    assert_error(client.get("/snapshot", headers={"Host": host}), 403, "host_not_allowed")


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8000", "localhost:3000", "[::1]:8000", "[::1]", "::1"])
def test_loopback_host_headers_are_allowed(client, host):
    assert client.get("/snapshot", headers={"Host": host}).status_code == 200


def test_oversized_body_is_refused_before_parsing(client, run_dir):
    big = json.dumps({"decision": "rejected", "reason": "x" * (api_module.MAX_BODY_BYTES + 10)})
    r = client.post("/findings/F-004/review", content=big, headers=JSON)
    assert_error(r, 413, "body_too_large")
    assert approvals(run_dir) == []


def test_oversized_body_without_content_length_is_refused(client, run_dir):
    def chunks():
        yield b'{"decision": "rejected", "reason": "'
        for _ in range(40):
            yield b"x" * 65536
        yield b'"}'

    r = client.post("/findings/F-004/review", content=chunks(), headers=JSON)
    assert_error(r, 413, "body_too_large")
    assert approvals(run_dir) == []


def test_review_reason_and_otp_code_lengths_are_bounded(client):
    r = client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "x" * 2001})
    assert_error(r, 422, "invalid_request")
    r = client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": "1" * 33})
    assert_error(r, 422, "invalid_request")
    assert client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "x" * 2000}).status_code == 200


def test_vonage_sms_codes_per_run_are_capped(run_dir, clock, monkeypatch):
    monkeypatch.setattr(api_module, "OTP_MAX_SMS_PER_RUN", 3)
    make_final(run_dir)
    fake = FakeVonage()
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage", otp_provider=provider(fake))
    for _ in range(3):
        request_code(client)
        clock.t += api_module.OTP_COOLDOWN_S + 1
    sent = len([c for c in fake.calls if c.method == "POST" and c.url.path == "/v2/verify"])
    assert_error(client.post("/accusations/otp", headers=JSON), 429, "otp_cap_reached")
    assert len([c for c in fake.calls if c.method == "POST" and c.url.path == "/v2/verify"]) == sent == 3


def test_offline_codes_are_not_capped(client, clock, monkeypatch):
    monkeypatch.setattr(api_module, "OTP_MAX_SMS_PER_RUN", 1)
    approve(client)
    for _ in range(3):
        request_code(client)
        clock.t += api_module.OTP_COOLDOWN_S + 1


@pytest.mark.parametrize("argv", [["--host", "0.0.0.0", "--no-auth"], ["--host", "0.0.0.0"],
                                  ["--host", "192.168.1.5", "--no-auth", "--allow-host", "box.lan"]])
def test_main_refuses_public_bind_without_allow_host_or_with_no_auth(argv, monkeypatch):
    monkeypatch.setattr(api_module, "create_app", lambda *a, **k: (_ for _ in ()).throw(AssertionError("started")))
    with pytest.raises(SystemExit) as exc:
        api_module.main(argv)
    assert exc.value.code == 2


# --- task 69: POST /operator/request (a requisition slip from the desk) -------------------------------------------


def _desk_loop(monkeypatch, tmp_path, alive: bool = True) -> Path:
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
    state = tmp_path / "data" / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    if alive:
        now = datetime.now(timezone.utc).isoformat()
        (state / "loop.json").write_text(json.dumps({"pid": os.getpid(), "phase": "buying", "tick_at": now, "at": now}))
    return state


DESK_REASON = "The payslip shows which account the pay went to before the change."


def test_desk_request_writes_one_inbox_line_marked_human_desk(client, monkeypatch, tmp_path):
    state = _desk_loop(monkeypatch, tmp_path)
    r = client.post("/operator/request", json={"entry_id": "GJ-2025-0001234", "reason": "  " + DESK_REASON + " "})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["entry_id"] == "GJ-2025-0001234" and body["by"] == "human-desk" and body["units"] == 1
    lines = [json.loads(x) for x in (state / "inbox.jsonl").read_text().splitlines()]
    assert len(lines) == 1
    assert lines[0] == {"id": body["inbox_id"], "at": lines[0]["at"], "command": "request",
                        "entry_id": "GJ-2025-0001234", "reason": DESK_REASON, "by": "human-desk"}


def test_desk_request_refusals(client, clock, monkeypatch, tmp_path):
    state = _desk_loop(monkeypatch, tmp_path)
    assert_error(client.post("/operator/request", json={"entry_id": "../etc", "reason": DESK_REASON}), 422,
                 "invalid_entry_id")
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": "too short"}), 422,
                 "invalid_reason")
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": "x" * 201}), 422,
                 "invalid_reason")
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON, "by": "x"}), 422)
    assert not (state / "inbox.jsonl").exists()
    assert client.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON}).status_code == 202
    # a double click: the second slip within 10 s is refused, nothing is written twice
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON}), 429,
                 "request_rate_limited", details=True)
    assert len((state / "inbox.jsonl").read_text().splitlines()) == 1
    for i in range(9):
        clock.t += 11
        assert client.post("/operator/request", json={"entry_id": f"GJ-{i + 2}", "reason": DESK_REASON}).status_code == 202
    clock.t += 11
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-99", "reason": DESK_REASON}), 429,
                 "request_cap_reached")
    assert len((state / "inbox.jsonl").read_text().splitlines()) == 10


def test_desk_request_without_a_running_loop_is_409(client, monkeypatch, tmp_path):
    state = _desk_loop(monkeypatch, tmp_path, alive=False)
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON}), 409,
                 "loop_not_running")
    (state / "loop.json").write_text(json.dumps({"pid": os.getpid(), "phase": "stopped", "tick_at": "2020-01-01T00:00:00Z"}))
    assert_error(client.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON}), 409,
                 "loop_not_running")
    assert not (state / "inbox.jsonl").exists()


def test_desk_request_needs_the_token(run_dir, clock, monkeypatch, tmp_path):
    _desk_loop(monkeypatch, tmp_path)
    anonymous = TestClient(create_app(run_dir, run_dir / "records", run_dir / "documents", clock=clock,
                                      settings=settings()), base_url="http://127.0.0.1", raise_server_exceptions=False)
    assert anonymous.post("/operator/request", json={"entry_id": "GJ-1", "reason": DESK_REASON}).status_code == 401
