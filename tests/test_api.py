"""Tests for the API server (auditclue/api.py) against the golden run directory.

No test touches the network: an autouse fixture makes every real httpx transport raise, and the
Vonage provider is only ever driven through `httpx.MockTransport`.
"""

import base64
import hashlib
import json
import logging
import os
import shutil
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


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, request):  # noqa: ANN001
        raise AssertionError(f"network call attempted: {request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def run_dir(tmp_path):
    target = tmp_path / "run"
    shutil.copytree(GOLDEN, target, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    return target


def settings(**kw) -> Settings:
    return Settings(token="tok-secret", gemini_keys=[], **kw)


@pytest.fixture
def clock():
    return Clock()


def make_client(run_dir, clock, **kw) -> TestClient:
    kw.setdefault("settings", settings())
    app = create_app(run_dir, run_dir / "records", run_dir / "documents", clock=clock, **kw)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(run_dir, clock):
    return make_client(run_dir, clock)


def assert_error(response, status: int, code: str | None = None) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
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
    assert r.json() == golden_snapshot()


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
             "headers": [], "server": ("testserver", 80), "client": ("testclient", 1), "root_path": ""}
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
    r = client.post("/accusations/otp", json=body) if body is not None else client.post("/accusations/otp")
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
    r = client.post("/accusations", json={"finding_ids": ["F-004", "F-007"], "otp_code": code})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "authorized" and body["twofa_mode"] == "offline" and body["twofa_verified"] is True
    assert [a["finding_id"] for a in body["accusations"]] == ["F-004", "F-007"]
    for a in body["accusations"]:
        assert a["accusation_id"] is None and a["http_status"] is None and a["practice_result"] is None
        assert a["status"] == "authorized"
    rows = [x for x in approvals(run_dir) if x["type"] == "accusation_authorized"]
    assert len(rows) == 1 and rows[0]["finding_ids"] == ["F-004", "F-007"]
    assert all(code not in json.dumps(x) for x in approvals(run_dir))  # only a hash is stored
    snap = client.get("/snapshot").json()
    assert snap["accusations"] == golden_snapshot()["accusations"]
    # the same findings cannot be authorized twice
    assert_error(client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": None}),
                 409, "already_authorized")
    assert_error(client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "late"}),
                 409, "already_authorized")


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
    assert "4" in err["message"]  # attempts left
    assert client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202


def test_otp_is_single_use(client):
    approve(client)
    code = request_code(client)["offline_code"]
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
    for _ in range(5):
        assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong}), 403)
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}),
                 403, "otp_attempts_exhausted")


def test_otp_malformed_code_counts_as_attempt(client):
    request_code(client)
    for bad in ("12345", "abcdef", "1234567", ""):
        assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": bad}), 403)
    err = assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "x"}), 403)
    assert err["code"] == "otp_wrong"
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": "999999"}),
                 403, "otp_attempts_exhausted")


def test_otp_state_persists_across_restart(run_dir, clock):
    first = make_client(run_dir, clock)
    code = request_code(first)["offline_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(3):
        first.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong})
    second = make_client(run_dir, clock)
    for _ in range(2):
        assert_error(second.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": wrong}), 403)
    assert_error(second.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}),
                 403, "otp_attempts_exhausted")

    clock.t += 60
    code = request_code(second)["offline_code"]
    third = make_client(run_dir, clock)
    assert third.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": code}).status_code == 202
    fourth = make_client(run_dir, clock)
    assert_error(fourth.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}),
                 409, "already_authorized")


def test_new_code_replaces_old_and_resend_has_cooldown(client, clock):
    old = request_code(client)["offline_code"]
    assert_error(client.post("/accusations/otp"), 429, "otp_cooldown")
    clock.t += 31
    new = request_code(client)["offline_code"]
    if old != new:
        assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": old}),
                     403, "otp_wrong")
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
    assert_error(client.post("/accusations", json={"finding_ids": ["F-999"], "otp_code": None}), 404, "not_found")
    assert_error(client.post("/accusations", json={"finding_ids": [], "otp_code": None}), 422, "invalid_request")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007", "F-007"], "otp_code": None}),
                 422, "invalid_request")
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"]}), 422, "invalid_request")


def test_otp_refused_when_nothing_to_accuse(client):
    assert_error(client.post("/accusations/otp", json={"finding_ids": ["F-004"]}), 409, "not_approved")
    client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None})
    assert_error(client.post("/accusations/otp"), 409, "nothing_to_accuse")


def test_validation_errors_never_echo_the_code(client):
    request_code(client)
    r = client.post("/accusations", json={"finding_ids": "F-007", "otp_code": "424242"})
    assert_error(r, 422, "invalid_request")
    assert "424242" not in r.text


# --- withdrawal -----------------------------------------------------------------------------


def test_withdraw_is_409_on_practice(client):
    assert_error(client.delete("/accusations/acc_9999a002"), 409, "practice_no_withdrawal")


def test_withdraw_on_final_records_request_only(client, run_dir):
    data = golden_snapshot()
    data["profile"] = "final"
    write_snapshot_dict(run_dir, data)
    assert_error(client.delete("/accusations/acc_unknown"), 404, "not_found")
    r = client.delete("/accusations/acc_9999a002")
    assert r.status_code == 202, r.text
    assert r.json() == {"accusation_id": "acc_9999a002", "finding_id": "F-002", "status": "withdrawal_requested"}
    assert [x["accusation_id"] for x in approvals(run_dir) if x["type"] == "withdrawal_requested"] == ["acc_9999a002"]
    assert_error(client.delete("/accusations/acc_9999a002"), 409, "already_requested")
    assert client.get("/snapshot").json()["accusations"] == data["accusations"]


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
    assert str(status) in message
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


def test_app_in_vonage_mode_end_to_end_with_mock(run_dir, clock, caplog):
    caplog.set_level(logging.DEBUG)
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
    fake = FakeVonage(start_status=401)
    client = make_client(run_dir, clock, settings=vonage_settings(), twofa_mode="vonage",
                         otp_provider=provider(fake))
    r = client.post("/accusations/otp")
    err = assert_error(r, 502, "twofa_provider_error")
    assert "offline_code" not in r.text and "401" in err["message"]
    assert_error(client.post("/accusations", json={"finding_ids": ["F-007"], "otp_code": None}),
                 403, "otp_required")
    fake.start_status = 202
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
    assert_error(client.put("/snapshot"), 405, "method_not_allowed")


def test_internal_error_has_no_stack_trace_or_path(client, monkeypatch):
    def explode(*a, **k):
        raise RuntimeError(f"boom at {GOLDEN}")

    monkeypatch.setattr(api_module, "dump_snapshot", explode)
    r = client.get("/snapshot")
    err = assert_error(r, 500, "internal_error")
    assert "boom" not in err["message"] and str(GOLDEN) not in r.text


def test_exactly_eight_routes(client):
    routes = {(m, r.path) for r in client.app.routes if hasattr(r, "methods") for m in r.methods
              if m not in ("HEAD", "OPTIONS")}
    assert routes == {
        ("GET", "/snapshot"), ("GET", "/runlog"), ("GET", "/documents/{document_id}"),
        ("GET", "/records/{path:path}"), ("POST", "/findings/{finding_id}/review"),
        ("POST", "/accusations/otp"), ("POST", "/accusations"), ("DELETE", "/accusations/{accusation_id}"),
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
