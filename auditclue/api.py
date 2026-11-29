"""HTTP API over one run directory (frontend contract §5 plus 0.3's `GET /records/{path}`).

The server only reads what a run wrote and records the auditor's decisions in an approvals file.
It never calls Audit Clue, never computes findings, and never sends or withdraws an accusation.
The only outside calls are the auditor's research lookups (one Tavily search behind the case-name
firewall, and a Gemini summary of its results), the Vonage second factor, and Gradium voice (task 67:
the spoken briefing, alert and agent lines, and a spoken question's transcript; see auditclue/voice.py):

| Route | What it does |
|---|---|
| `GET /health` | Unauthenticated: `{"status", "contract_version", "profile", "auth"}`, no case data. |
| `GET /snapshot` | `snapshot.json`, re-read when it changes; the last good version if the file is torn or invalid. The approvals file is overlaid (review, `fingerprint`, `authorization`, `withdrawal_requested_at`). |
| `GET /runlog?after_seq=N` | `run.jsonl` lines with `seq > N` (JSONL); torn or invalid lines are skipped. |
| `GET /documents/{document_id}` | A document the snapshot lists, from the documents directory. |
| `GET /records/{path}` | A records file listed in the records `index.csv` (or `index.csv` itself), matched exactly. |
| `POST /findings/{id}/review` | Records the auditor's decision; a rejection also revokes a pending authorisation. |
| `POST /accusations/otp` | Starts the second factor for a batch (offline code or Vonage Verify SMS), bound to it. |
| `POST /accusations` | Checks the code (Final + vonage) and records the batch as **authorized** (202). Nothing is sent. |
| `DELETE /accusations/{id}` | Final only: records a withdrawal **request** (202). Nothing is sent. |
| `POST /candidates/{hypothesis_id}/promote` | Records an auditor's promotion of a strong candidate (task 19a). Nothing is sent or authorised. |
| `POST /candidates/{hypothesis_id}/promotion/revoke` | Revokes a standing promotion (and a pending authorisation of its finding). |
| `GET /research/schemes/{scheme}` | The researched brief for a hypothesis' scheme (research/catalog.json). Background only. |
| `POST /research/lookup` | "What else could this be?": a generic description, checked against the case's names (fail closed), then one Tavily search. Changes no case. |
| `GET /cases/{id}/briefing/audio`, `GET /voice/alert/{id}`, `POST /voice/say`, `GET /voice/said`, `POST /cases/{id}/ask/audio` | Task 67: Gradium voice (auditclue/voice.py); 503 `voice_unavailable` without a key. |

The pipeline's sender reads the approvals file (record format and the `fingerprint` definition are
in API_CONTRACT.md) and reflects what it sent in the next snapshot. The file fails closed: one
damaged line and every state-changing route answers `503 approvals_corrupt` until it is repaired.

Errors are `{"error": {"code": "...", "message": "..."}}`, never a stack trace or file path.
State-changing routes need `Content-Type: application/json`; every route needs an allowed `Host`
(DNS rebinding) and, if an `Origin` is sent on a state-changing route, an allowed origin. Every
route but `GET /health` and CORS preflight needs `Authorization: Bearer <AUDITCLUE_UI_TOKEN>`
(header only, never the query string; 401 `unauthorized` otherwise). The server refuses to start
without that token unless `--no-auth`, and always refuses it if it equals the organisers' token.

Run: `AUDITCLUE_UI_TOKEN=... uv run python -m auditclue.api --run-dir tests/golden`
(or `--no-auth` for local work).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Iterator, Literal, Protocol, Union
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from auditclue.config import REPO_ROOT, Settings, case_dir, load_settings
from auditclue.contract import (
    CONTRACT_VERSION,
    DEFAULT_OUT_DIR,
    EVENT_ADAPTER,
    Finding,
    FindingAuthorization,
    Review,
    Snapshot,
    Timestamp,
    check_record_path,
    dump_event,
    dump_snapshot,
    read_records_csv,
)

log = logging.getLogger("auditclue.api")

# `next dev` in web/ (3000, 3111) and the deployed frontend; AUDITCLUE_CORS_ORIGINS replaces them.
DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://localhost:3111", "https://auditclue-two.vercel.app")
UI_TOKEN_MIN_LENGTH = 16
OPEN_ROUTES = {("GET", "/health")}  # plus every CORS preflight (OPTIONS)
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")
LOOPBACK_BINDS = ("127.0.0.1", "::1", "localhost")
VONAGE_BASE_URL = "https://api.nexmo.com"
VONAGE_BRAND_MAX = 16
OTP_TTL_S = 300
OTP_MAX_ATTEMPTS = 3  # Vonage ends a request after 3 wrong codes; match it
OTP_COOLDOWN_S = 30
OTP_MAX_SMS_PER_RUN = 30  # task 31: a cap on real SMS per run (cost), on top of the cooldown
OTP_CODE_LENGTH = 6
TESTS_DIR = REPO_ROOT / "tests"

# Served types. Anything else goes out as application/octet-stream. Every type but PDF also gets
# a sandbox CSP: documents come from outside and must never run script on the API origin.
SERVED_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/gif", "text/csv", "text/plain",
                "text/html", "application/json"}
EXT_TYPES = {".csv": "text/csv", ".html": "text/html", ".htm": "text/html", ".pdf": "application/pdf",
             ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
             ".json": "application/json", ".txt": "text/plain"}
SANDBOX_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _acknowledged(f: Any, row: Any) -> bool:
    """Task 46: an approval counts for a finding with review notes only if its review row acknowledged each of them."""
    notes = set(getattr(f, "review_notes", None) or [])
    return not notes or (row is not None and notes <= set(getattr(row, "acknowledged_review_notes", None) or []))


def _after_withdrawal(at: str, f: Any) -> bool:
    """Task 46: a review or authorisation row counts for a withdrawn finding only when recorded after the withdrawal
    (`withdrawn_at`), the same rule as the sender's (`accuse.check_send`); always True for any other finding."""
    since = getattr(f, "withdrawn_at", None)
    if f.external_status != "withdrawn" or not since:
        return f.external_status != "withdrawn"  # withdrawn with no time: nothing recorded can be shown to follow it
    try:
        a, b = (datetime.fromisoformat(str(t).replace("Z", "+00:00")) for t in (at, since))
        a, b = (t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in (a, b))
        return a > b
    except (TypeError, ValueError):
        return False


def mask_phone(number: str) -> str:
    """A phone number for display and logs: only its last two digits (none for a short number)."""
    digits = re.sub(r"\D", "", number)
    return "•••" + (digits[-2:] if len(digits) > 4 else "")


def fingerprint(finding: Finding) -> str:
    """The approval hash: what the auditor approves and what the sender verifies before sending.

    SHA-256 (lowercase hex) of the UTF-8 bytes of
    `json.dumps({"hypothesis_id": ..., "person_id": ..., "accusation": {"name", "employee_id",
    "transaction_ids", "document_ids", "reasoning"}}, sort_keys=True, ensure_ascii=False)`
    (Python's default separators `", "` and `": "`; lists in snapshot order). Same definition as
    `auditclue.accuse.approval_fingerprint`."""
    a = finding.accusation
    data = {"hypothesis_id": finding.hypothesis_id, "person_id": finding.person_id,
            "accusation": {"name": a.name, "employee_id": a.employee_id,
                           "transaction_ids": list(a.transaction_ids), "document_ids": list(a.document_ids),
                           "reasoning": a.reasoning}}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


# --- errors -----------------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.headers, self.details = status, code, message, headers, details


def _error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        err["details"] = details
    return {"error": err}


_HTTP_CODES = {404: ("not_found", "Not found."), 405: ("method_not_allowed", "Method not allowed.")}


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(_error_body(exc.code, exc.message, exc.details), status_code=exc.status,
                            headers=exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _HTTP_CODES.get(exc.status_code, ("http_error", "Request failed."))
        return JSONResponse(_error_body(code, message), status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        # loc + msg only: pydantic's "input" would echo the request (an OTP code, for one).
        parts = []
        for e in exc.errors():
            loc = ".".join(str(x) for x in e.get("loc", ()) if x not in ("body", "query", "path"))
            parts.append(f"{loc}: {e.get('msg', 'invalid')}" if loc else str(e.get("msg", "invalid")))
        return JSONResponse(_error_body("invalid_request", "; ".join(parts) or "Invalid request."), status_code=422)


_HOST_HEADER = re.compile(r"\[([0-9a-f:.]+)\](?::\d{1,5})?|([a-z0-9.-]+)(?::\d{1,5})?|([0-9a-f:]+)")


def _host_name(host: str) -> str:
    """The name in a Host header, or "" when the header is malformed (`[::1]evil.com` is not ::1)."""
    m = _HOST_HEADER.fullmatch(host.strip().lower())
    return next((g for g in m.groups() if g), "") if m else ""


# Task 31: every response gets these unless the route set its own (documents set a sandbox CSP; PDFs none).
BASE_HEADERS = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "x-frame-options": "DENY",
                "cache-control": "no-store"}
JSON_CSP = "default-src 'none'; frame-ancestors 'none'"  # API answers are data, never a page
MAX_BODY_BYTES = 1 << 20  # request bodies are small JSON; anything larger is refused before it is parsed
LOG_UNSAFE = re.compile(r"[\x00-\x1f\x7f]")


def _with_base_headers(message: dict) -> dict:
    present = {k.decode("latin-1").lower() for k, _ in message.get("headers", [])}
    extra = [(k.encode(), v.encode()) for k, v in BASE_HEADERS.items() if k not in present]
    ctype = next((v.decode("latin-1") for k, v in message.get("headers", []) if k.lower() == b"content-type"), "")
    if "content-security-policy" not in present and ctype.startswith(("application/json", "application/x-ndjson")):
        extra.append((b"content-security-policy", JSON_CSP.encode()))
    return {**message, "headers": [*message.get("headers", []), *extra]} if extra else message


def _bearer_ok(header: str, token: bytes) -> bool:
    """`Authorization: Bearer <token>` (scheme in any case), compared in constant time."""
    scheme, _, value = header.strip().partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value:
        return False
    return hmac.compare_digest(value.encode("latin-1"), token)  # the header's raw bytes


class _Guard:
    """Outermost middleware: Host allowlist (DNS rebinding), Origin on state-changing routes, the
    bearer token (every route but OPEN_ROUTES and CORS preflight; header only), JSON content type
    on state-changing routes, and a last-resort 500 that logs no traceback or file path."""

    STATE_CHANGING = ("POST", "PUT", "PATCH", "DELETE")

    def __init__(self, app: Any, hosts: set[str], origins: set[str], token: bytes | None = None) -> None:
        self.app, self.hosts, self.origins, self.token = app, hosts, origins, token

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        origin = headers.get("origin")
        method = scope.get("method", "GET")
        cors = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"} if origin in self.origins else {}
        outer_send = send

        async def send(message: dict) -> None:  # noqa: F811 - every response, rejections included
            await outer_send(_with_base_headers(message) if message["type"] == "http.response.start" else message)

        async def reject(status: int, code: str, message: str, extra: dict[str, str] | None = None) -> None:
            await JSONResponse(_error_body(code, message), status_code=status,
                               headers={**cors, **(extra or {})})(scope, receive, send)

        if _host_name(headers.get("host", "")) not in self.hosts:
            await reject(403, "host_not_allowed", "This Host is not allowed.")
            return
        if origin is not None and origin not in self.origins and (method in self.STATE_CHANGING or method == "OPTIONS"):
            await reject(403, "origin_not_allowed", "This Origin is not allowed.")
            return
        if self.token is not None and method != "OPTIONS" and (method, scope.get("path", "")) not in OPEN_ROUTES \
                and not _bearer_ok(headers.get("authorization", ""), self.token):
            await reject(401, "unauthorized", "Missing or wrong bearer token: send Authorization: Bearer <token>.",
                         {"WWW-Authenticate": "Bearer"})
            return
        if method in self.STATE_CHANGING:
            ctype = headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                await reject(403, "json_required", "State-changing requests need Content-Type: application/json.")
                return
        too_large = (413, "body_too_large", f"Request bodies are limited to {MAX_BODY_BYTES} bytes.")
        try:
            declared = int(headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_BODY_BYTES:
            await reject(*too_large)
            return
        if method in self.STATE_CHANGING or headers.get("transfer-encoding") or declared:
            # read the body here (it is small JSON), so a body without Content-Length cannot exceed the cap either
            body, more = b"", True
            while more:
                message = await receive()
                if message["type"] != "http.request":
                    return  # the client went away
                body += message.get("body", b"")
                more = message.get("more_body", False)
                if len(body) > MAX_BODY_BYTES:
                    await reject(*too_large)
                    return
            replayed = False

            async def receive() -> dict:  # noqa: F811 - the app reads the body read above
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

        started = False

        async def tracked_send(message: dict) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:  # noqa: BLE001 - last resort, no traceback (it carries absolute paths)
            log.error("internal error on %s %s: %s", LOG_UNSAFE.sub("?", method),
                      LOG_UNSAFE.sub("?", str(scope.get("path", "?")))[:200], type(exc).__name__)
            if not started:
                await reject(500, "internal_error", "Internal server error.")


# --- watched files ----------------------------------------------------------------------------


class _Watched:
    """A file parsed again whenever its (mtime, size, inode) changes. A parse that fails (torn
    write, invalid JSON, contract violation, absurd nesting) keeps the last good value and is
    retried on the next call. A missing file also keeps the last good value (or `empty`)."""

    def __init__(self, path: Path, parse: Callable[[bytes], Any], what: str, empty: Any = None) -> None:
        self.path, self._parse, self._what = path, parse, what
        self._key: tuple[int, int, int] | None = None
        self._value = empty
        self._lock = threading.Lock()

    def get(self) -> Any:
        with self._lock:
            try:
                st = self.path.stat()
            except OSError:
                return self._value
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
            if key == self._key:
                return self._value
            try:
                value = self._parse(self.path.read_bytes())
            except (ValueError, OSError, RecursionError) as exc:
                log.warning("%s is not readable yet (%s); serving the last good version",
                            self._what, type(exc).__name__)
                return self._value
            self._key, self._value = key, value
            return value


def _parse_snapshot(raw: bytes) -> Snapshot:
    return Snapshot.model_validate(json.loads(raw.decode("utf-8")))


def _parse_runlog(raw: bytes) -> list[dict[str, Any]]:
    events: dict[int, dict[str, Any]] = {}
    skipped: list[int] = []
    lines = raw.decode("utf-8", errors="replace").split("\n")
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            event = dump_event(EVENT_ADAPTER.validate_python(json.loads(line)))
        except (ValueError, RecursionError):
            if number < len(lines):  # a torn last line is normal while the run writes
                skipped.append(number)
            continue
        ordered = {k: event[k] for k in ("seq", "ts", "run_id", "type")}
        ordered.update(event)
        events.setdefault(ordered["seq"], ordered)
    if skipped:
        log.warning("run.jsonl: skipped %d invalid line(s), first at line %d", len(skipped), skipped[0])
    return [events[s] for s in sorted(events)]


def _parse_index(raw: bytes) -> frozenset[str]:
    _, _, rows = read_records_csv(raw.decode("utf-8"))
    return frozenset(r[0] for r in rows if r and r[0])


def _safe_file(base: Path, relative: str) -> Path | None:
    """`base/relative` if it is a regular file whose real path stays inside `base`, else None."""
    try:
        check_record_path(relative)
        root = base.resolve(strict=True)
        target = (base / relative).resolve(strict=True)
    except (ValueError, OSError):
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def _served_type(declared: str | None, path: Path) -> str:
    main = (declared or "").split(";")[0].strip().lower() or EXT_TYPES.get(path.suffix.lower(), "")
    return main if main in SERVED_TYPES else "application/octet-stream"


def _file_response(path: Path, declared_type: str | None, inline: bool, content: bytes | None = None) -> Response:
    main = _served_type(declared_type, path)
    if inline and main == "text/csv":
        main = "text/plain"  # browsers download text/csv; ?inline=1 lets an iframe show it
    media = f"{main}; charset=utf-8" if main.startswith("text/") or main == "application/json" else main
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",  # case documents: never kept in a browser or proxy cache
        "Referrer-Policy": "no-referrer",
        "Content-Disposition": f"inline; filename=\"{re.sub(r'[^A-Za-z0-9._-]', '_', path.name)}\"",
    }
    if main != "application/pdf":
        headers["Content-Security-Policy"] = SANDBOX_CSP
    return Response(content=path.read_bytes() if content is None else content, media_type=media, headers=headers)


# --- approvals file ---------------------------------------------------------------------------

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    v: Literal[1]
    run_id: str
    at: Timestamp


class ReviewRow(_Row):
    type: Literal["review"]
    finding_id: str
    hypothesis_id: str
    person_id: str
    decision: Literal["approved", "rejected"]
    reason: str | None
    fingerprint: Sha256
    # task 46: on an approval of a finding with `review_notes`: the notes the auditor acknowledged (absent otherwise)
    acknowledged_review_notes: list[str] | None = None


class OtpIssuedRow(_Row):
    type: Literal["otp_issued"]
    challenge_id: str
    mode: Literal["offline", "vonage"]
    issued_epoch: float
    expires_epoch: float
    fingerprints: dict[str, Sha256] = Field(min_length=1)  # the batch the code is bound to
    salt: str | None = None
    code_hash: str | None = None
    vonage_request_id: str | None = None

    @model_validator(mode="after")
    def _mode_keys(self) -> OtpIssuedRow:
        if self.mode == "offline" and not (self.salt and self.code_hash):
            raise ValueError("offline otp_issued needs salt and code_hash")
        if self.mode == "vonage" and not self.vonage_request_id:
            raise ValueError("vonage otp_issued needs vonage_request_id")
        return self


class OtpAttemptRow(_Row):
    type: Literal["otp_attempt"]
    challenge_id: str


class OtpConsumedRow(_Row):
    type: Literal["otp_consumed"]
    challenge_id: str
    reason: Literal["verified", "expired", "replaced"]


class AccusationAuthorizedRow(_Row):
    type: Literal["accusation_authorized"]
    batch_id: str
    profile: Literal["practice", "final"]
    twofa_mode: Literal["offline", "vonage"]
    twofa_verified: bool
    challenge_id: str | None
    finding_ids: list[str] = Field(min_length=1)
    fingerprints: dict[str, Sha256]

    @model_validator(mode="after")
    def _consistent(self) -> AccusationAuthorizedRow:
        if set(self.fingerprints) != set(self.finding_ids) or len(set(self.finding_ids)) != len(self.finding_ids):
            raise ValueError("fingerprints must have exactly the finding_ids as keys")
        if self.twofa_verified and (self.twofa_mode != "vonage" or self.challenge_id is None):
            raise ValueError("twofa_verified is true only for a code checked by Vonage")
        return self


class AuthorizationRevokedRow(_Row):
    type: Literal["authorization_revoked"]
    finding_id: str
    fingerprint: Sha256
    batch_id: str
    reason: str


class WithdrawalRequestedRow(_Row):
    type: Literal["withdrawal_requested"]
    accusation_id: str
    finding_id: str


NonBlankStr = Annotated[str, Field(min_length=1, pattern=r"\S")]


class CandidatePromotedRow(_Row):
    """Task 19a: an auditor promoted a strong candidate (never an approval; see API_CONTRACT.md)."""

    type: Literal["candidate_promoted"]
    hypothesis_id: NonBlankStr
    person_id: NonBlankStr
    case_fingerprint: Sha256
    promoted_by: NonBlankStr
    reason: NonBlankStr
    acknowledged_checks: list[str]


class CandidatePromotionRevokedRow(_Row):
    type: Literal["candidate_promotion_revoked"]
    hypothesis_id: NonBlankStr
    person_id: NonBlankStr
    revoked_by: NonBlankStr
    reason: NonBlankStr


ApprovalRow = Annotated[
    Union[ReviewRow, OtpIssuedRow, OtpAttemptRow, OtpConsumedRow, AccusationAuthorizedRow,
          AuthorizationRevokedRow, WithdrawalRequestedRow, CandidatePromotedRow, CandidatePromotionRevokedRow],
    Field(discriminator="type"),
]
ROW_ADAPTER: TypeAdapter[Any] = TypeAdapter(ApprovalRow)


def parse_approvals(raw: bytes) -> tuple[list[Any], int | None]:
    """(rows, number of the first damaged line or None). Every line must be one complete JSON
    record of a known type, newline-terminated; anything else is damage and stops the parse."""
    if not raw:
        return [], None
    lines = raw.split(b"\n")
    rows = []
    for number, line in enumerate(lines[:-1], 1):
        try:
            rows.append(ROW_ADAPTER.validate_json(line.decode("utf-8")))
        except (ValueError, RecursionError):
            return rows, number
    if lines[-1] != b"":
        return rows, len(lines)  # torn: the last record has no newline
    return rows, None


class _Session:
    def __init__(self, store: ApprovalStore, f: Any, rows: list[Any], bad_line: int | None) -> None:
        self._store, self._f, self.rows, self.bad_line = store, f, rows, bad_line

    def require_intact(self) -> None:
        if self.bad_line is not None:
            raise ApiError(503, "approvals_corrupt",
                           f"The approvals file is damaged at line {self.bad_line}; no decision can be recorded "
                           "until it is repaired.")

    def append(self, row: _Row) -> None:
        self.require_intact()
        data = row.model_dump(mode="json")
        if data.get("type") == "review" and data.get("acknowledged_review_notes") is None:
            data.pop("acknowledged_review_notes", None)  # task 46: written only when there were notes
        ROW_ADAPTER.validate_python(data)
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
        self._f.seek(0, os.SEEK_END)
        self._f.write(text.encode("utf-8"))  # one write, then flush + fsync
        self._f.flush()
        os.fsync(self._f.fileno())
        self.rows.append(row)


class ApprovalStore:
    """Append-only approvals JSONL. `session()` holds a thread lock and an exclusive `flock` for
    the whole read-check-append sequence, so two servers on one file cannot interleave."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def read(self) -> tuple[list[Any], int | None]:
        try:
            return parse_approvals(self.path.read_bytes())
        except FileNotFoundError:
            return [], None

    @contextlib.contextmanager
    def session(self) -> Iterator[_Session]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path, "a+b") as f:
            try:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            except ImportError:  # pragma: no cover - non-POSIX
                pass
            f.seek(0)
            rows, bad = parse_approvals(f.read())
            if bad is not None:
                log.error("approvals file damaged at line %d; state-changing routes refuse until repaired", bad)
            yield _Session(self, f, rows, bad)


class _State:
    """What the approvals file says for one run (rows of other runs are ignored), replayed in order."""

    def __init__(self, rows: list[Any], run_id: str) -> None:
        self.reviews: dict[str, ReviewRow] = {}
        self.auth: dict[str, AccusationAuthorizedRow] = {}
        self.auth_review: dict[str, ReviewRow | None] = {}  # task 52: per finding, the last review before its auth row
        self.withdrawals: dict[str, WithdrawalRequestedRow] = {}
        self.promotions: dict[tuple[str, str], CandidatePromotedRow] = {}  # standing, by (hypothesis, person)
        self.challenge: OtpIssuedRow | None = None
        self.attempts = 0
        self.consumed = False
        self.position: dict[int, int] = {}  # id(row) -> line order, to bind decisions to the promotion they follow
        for index, row in enumerate(rows):
            if row.run_id != run_id:
                continue
            self.position[id(row)] = index
            if isinstance(row, ReviewRow):
                self.reviews[row.finding_id] = row
                if row.decision == "rejected":  # task 52: as the sender (task 50), a later rejection revokes
                    self.auth.pop(row.finding_id, None)
            elif isinstance(row, AccusationAuthorizedRow):
                for fid in row.finding_ids:
                    self.auth[fid] = row
                    self.auth_review[fid] = self.reviews.get(fid)
            elif isinstance(row, AuthorizationRevokedRow):
                self.auth.pop(row.finding_id, None)
            elif isinstance(row, WithdrawalRequestedRow):
                self.withdrawals[row.accusation_id] = row
            elif isinstance(row, CandidatePromotedRow):
                self.promotions[(row.hypothesis_id, row.person_id)] = row
            elif isinstance(row, CandidatePromotionRevokedRow):
                self.promotions.pop((row.hypothesis_id, row.person_id), None)
            elif isinstance(row, OtpIssuedRow):
                self.challenge, self.attempts, self.consumed = row, 0, False
            elif self.challenge is not None and row.challenge_id == self.challenge.challenge_id:
                if isinstance(row, OtpAttemptRow):
                    self.attempts += 1
                elif isinstance(row, OtpConsumedRow):
                    self.consumed = True

    def authorization(self, f: Finding) -> AccusationAuthorizedRow | None:
        row = self.auth.get(f.finding_id)
        if row is None or row.fingerprints.get(f.finding_id) != fingerprint(f) or not self.after_promotion(f, row) \
                or not _after_withdrawal(row.at, f) or not self.acknowledged_before(f):
            return None
        return row

    def acknowledged_before(self, f: Finding) -> bool:
        """Task 52, the one rule (API_CONTRACT.md, `accuse.load_approvals`): the last review of the finding recorded
        before its authorising row approved it and acknowledged each of its current review notes. A newer review
        never makes an older authorisation count."""
        review = self.auth_review.get(f.finding_id)
        return not (f.review_notes or []) or (review is not None and review.decision == "approved"
                                              and _acknowledged(f, review))

    def after_promotion(self, f: Finding, row: Any) -> bool:
        """For a promoted finding, a review or authorisation counts only when recorded after its standing promotion
        (fix round 1, I4): one made before it, or before a newer promotion, is void."""
        if not f.promoted:
            return True
        promoted = self.promotions.get((f.hypothesis_id, f.person_id))
        return promoted is not None and self.position.get(id(row), -1) > self.position.get(id(promoted), -1)

    def promotion_holds(self, f: Finding) -> bool:
        """A finding the gate made ready, or a promoted one whose promotion still stands as recorded."""
        if not f.promoted:
            return True
        row = self.promotions.get((f.hypothesis_id, f.person_id))
        return row is not None and f.promotion is not None and row.case_fingerprint == f.promotion.case_fingerprint \
            and row.reason == f.promotion.reason


# --- second factor providers ------------------------------------------------------------------


class OtpProviderError(Exception):
    """The 2FA provider failed. The message is safe to show: no secret, no phone number."""

    def __init__(self, message: str, status: int = 502, code: str = "twofa_provider_error") -> None:
        super().__init__(message)
        self.status, self.code = status, code


CheckResult = Literal["ok", "wrong", "expired"]


class OtpProvider(Protocol):
    mode: str

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """Start a challenge: (state to persist, extra keys for the OTP response)."""

    def check(self, state: dict[str, Any], code: str) -> CheckResult:
        """Check a well-formed code against a started challenge."""

    def cancel(self, state: dict[str, Any]) -> None:
        """Best effort: end a challenge that a new one replaces."""


def _scrypt(code: str, salt: bytes) -> bytes:
    return hashlib.scrypt(code.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


class OfflineProvider:
    """No SMS: the code is logged and returned to the caller, so it proves nothing about who is at
    the keyboard (authorisations made with it always record `twofa_verified: false`). Only a salted
    scrypt hash is persisted; comparison is constant-time."""

    mode = "offline"

    def __init__(self, make_code: Callable[[int], str] | None = None) -> None:
        self._make_code = make_code or (lambda n: "".join(str(secrets.randbelow(10)) for _ in range(n)))

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        code = self._make_code(code_length)
        salt = secrets.token_bytes(16)
        return {"salt": salt.hex(), "code_hash": _scrypt(code, salt).hex()}, {"offline_code": code}

    def check(self, state: dict[str, Any], code: str) -> CheckResult:
        expected = bytes.fromhex(state["code_hash"])
        return "ok" if hmac.compare_digest(_scrypt(code, bytes.fromhex(state["salt"])), expected) else "wrong"

    def cancel(self, state: dict[str, Any]) -> None:
        return None


class VonageProvider:
    """Vonage Verify v2 (SMS workflow), Basic auth with the API key and secret. Vonage generates and
    checks the code; this side adds expiry, an attempt limit, a resend cooldown and batch binding,
    and cancels a pending request before starting a new one."""

    mode = "vonage"
    _START_HINTS = {
        401: "check VONAGE_API_KEY / VONAGE_API_SECRET",
        402: "the Vonage account has no credit",
        422: "Vonage rejected the parameters; check VONAGE_VERIFY_TO and VONAGE_BRAND",
        429: "rate limited by Vonage; wait and retry",
    }

    def __init__(self, api_key: str, api_secret: str, to: str, brand: str = "Audit Clue",
                 client: httpx.Client | None = None, base_url: str = VONAGE_BASE_URL) -> None:
        if not (api_key and api_secret and to):
            raise ValueError("Vonage needs VONAGE_API_KEY, VONAGE_API_SECRET and VONAGE_VERIFY_TO")
        if not 1 <= len(brand) <= VONAGE_BRAND_MAX:
            raise ValueError(f"VONAGE_BRAND must be 1 to {VONAGE_BRAND_MAX} characters")
        self._auth = (api_key, api_secret)
        self._to = re.sub(r"\D", "", to).removeprefix("00")
        self._brand = brand
        self._client = client if client is not None else httpx.Client(timeout=10.0)
        self._base = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"VonageProvider(to={mask_phone(self._to)!r})"

    def _send(self, method: str, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        try:
            return self._client.request(method, self._base + path, json=body, auth=self._auth)
        except httpx.HTTPError as exc:
            raise OtpProviderError(f"Vonage Verify is unreachable ({type(exc).__name__})") from None

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        body = {"brand": self._brand, "workflow": [{"channel": "sms", "to": self._to}],
                "code_length": code_length, "channel_timeout": max(60, min(900, ttl_s))}
        r = self._send("POST", "/v2/verify", body)
        if r.status_code == 409:
            raise OtpProviderError("Vonage still has a code pending for this number; use the last code or wait "
                                   "until it expires.", status=409, code="otp_pending")
        if r.status_code != 202:
            hint = self._START_HINTS.get(r.status_code, "Vonage error")
            raise OtpProviderError(f"Vonage Verify refused to send the code (HTTP {r.status_code}: {hint})")
        try:
            request_id = r.json()["request_id"]
        except (ValueError, KeyError, TypeError):
            request_id = None
        if not isinstance(request_id, str) or not request_id:
            raise OtpProviderError("Vonage Verify answered without a request_id")
        return {"vonage_request_id": request_id}, {"sent_to": mask_phone(self._to)}

    def check(self, state: dict[str, Any], code: str) -> CheckResult:
        r = self._send("POST", f"/v2/verify/{quote(str(state['vonage_request_id']), safe='')}", {"code": code})
        if r.status_code == 200:
            try:
                status = r.json().get("status")
            except (ValueError, AttributeError):
                status = None
            return "ok" if status == "completed" else "wrong"
        if r.status_code == 400:
            return "wrong"
        if r.status_code in (404, 410):
            return "expired"
        raise OtpProviderError(f"Vonage Verify could not check the code (HTTP {r.status_code})")

    def cancel(self, state: dict[str, Any]) -> None:
        try:
            r = self._send("DELETE", f"/v2/verify/{quote(str(state['vonage_request_id']), safe='')}")
        except OtpProviderError as exc:
            log.warning("could not cancel the pending Vonage request: %s", exc)
            return
        if r.status_code not in (200, 204, 404, 409, 410):
            log.warning("could not cancel the pending Vonage request (HTTP %d)", r.status_code)


# --- request bodies ---------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


REVIEW_REASON_MAX = 2000  # task 31: bodies are appended to approvals.jsonl, which every request reads again
FINDING_IDS_MAX = 500


def _unique(ids: list[str]) -> list[str]:
    if len(set(ids)) != len(ids):
        raise ValueError("finding_ids must not repeat")
    return ids


class ReviewBody(_Body):
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(default=None, max_length=REVIEW_REASON_MAX)
    # The fingerprint of the finding as the auditor saw it (`findings[].fingerprint` in GET /snapshot).
    # `text_sha256` is accepted as another name for the same value.
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = Field(
        default=None, validation_alias=AliasChoices("fingerprint", "text_sha256"))
    # task 46: required to approve a finding with `review_notes`: exactly those notes, as shown
    acknowledged_review_notes: list[Annotated[str, Field(max_length=REVIEW_REASON_MAX)]] | None = Field(
        default=None, max_length=FINDING_IDS_MAX)


DESK_REASON_MIN, DESK_REASON_MAX = 15, 200  # task 69: the reason on a requisition slip
DESK_REQUEST_EVERY_S, DESK_REQUESTS_PER_RUN = 10.0, 10


class DeskRequestBody(_Body):
    """Task 69: one document requested from the desk: the entry and the human's reason (one line)."""
    entry_id: str = Field(max_length=80)
    reason: str = Field(max_length=2 * DESK_REASON_MAX)


class OtpBody(_Body):
    finding_ids: list[str] | None = Field(default=None, min_length=1, max_length=FINDING_IDS_MAX)

    @field_validator("finding_ids")
    @classmethod
    def _check(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _unique(v)


class AccuseBody(_Body):
    finding_ids: list[str] = Field(min_length=1, max_length=FINDING_IDS_MAX)
    otp_code: str | None = Field(max_length=32)

    @field_validator("finding_ids")
    @classmethod
    def _check(cls, v: list[str]) -> list[str]:
        return _unique(v)


CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
PROMOTED_BY_MAX = 80


class PromoteBody(_Body):
    """Task 19a: promote one strong candidate (`snapshot.candidates[]`). Every field is required."""

    person_id: str = Field(min_length=1)
    promoted_by: str = Field(min_length=1, max_length=PROMOTED_BY_MAX)
    reason: str
    acknowledged_checks: list[str]  # exactly the candidate's `checks`
    case_fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]  # the candidate's, as on screen
    employee_no: str  # typed by the auditor; must equal the candidate's `employee_no`


LOOKUP_MAX_CHARS = 300


class LookupBody(_Body):
    """Task 29: a generic description of something unusual; never names, IDs or amounts."""

    description: str = Field(min_length=1, max_length=LOOKUP_MAX_CHARS)

    @field_validator("description")
    @classmethod
    def _one_line(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("describe the finding in a few generic words")
        return v


class RevokePromotionBody(_Body):
    person_id: str = Field(min_length=1)
    revoked_by: str = Field(min_length=1, max_length=PROMOTED_BY_MAX)
    reason: str = Field(min_length=1, max_length=REVIEW_REASON_MAX)


# --- app --------------------------------------------------------------------------------------


RESEARCH_INTERVAL_S = 10  # at most one live Tavily search per 10 s
RESEARCH_MAX_SEARCHES = 20  # live Tavily searches per run directory, counted from its lookup log
RESEARCH_SNIPPET_CHARS = 400
SCHEME_PARAM = re.compile(r"^[A-Za-z0-9_:\-]{1,80}$")
RESEARCH_NOTICE = ("Background from a public web search; it changes no case and no one's status. Only the generic "
                   "description above was sent, after it passed the check against the case's names.")


def default_research_dir(run_dir: Path) -> Path:
    """Where the lookup log and the lookup cache go: `run_dir`, or `out/research-<name>` for a run
    directory inside the repo's `tests/` (like the approvals file)."""
    resolved = run_dir.resolve()
    if resolved.is_relative_to(TESTS_DIR.resolve()):
        return DEFAULT_OUT_DIR / f"research-{resolved.name}"
    return run_dir


def snapshot_terms(snap: Snapshot) -> Any:
    """The names the board shows (people, subjects, the company), as extra case terms for the firewall."""
    from auditclue.research import CaseTerms

    persons = [n.label for n in snap.nodes if n.kind == "person"]
    parties = [n.label for n in snap.nodes if n.kind != "person"]
    return CaseTerms.from_labels(persons, [snap.labels.company, *parties])


def default_approvals_path(run_dir: Path) -> Path:
    """`run_dir/approvals.jsonl`, except for a run directory inside the repo's `tests/` (the golden
    mocks): then `out/approvals-<run-dir-name>.jsonl`, which git ignores."""
    resolved = run_dir.resolve()
    if resolved.is_relative_to(TESTS_DIR.resolve()):
        return DEFAULT_OUT_DIR / f"approvals-{resolved.name}.jsonl"
    return run_dir / "approvals.jsonl"


def create_app(
    run_dir: Path | str,
    records_dir: Path | str | None = None,
    documents_dir: Path | str | None = None,
    settings: Settings | None = None,
    *,
    twofa_mode: Literal["offline", "vonage"] | None = None,
    otp_provider: OtpProvider | None = None,
    approvals_path: Path | str | None = None,
    cors_origins: tuple[str, ...] | list[str] | None = None,
    allowed_hosts: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_HOSTS,
    clock: Callable[[], float] = time.time,
    otp_ttl_s: int = OTP_TTL_S,
    otp_max_attempts: int = OTP_MAX_ATTEMPTS,
    otp_cooldown_s: int = OTP_COOLDOWN_S,
    otp_code_length: int = OTP_CODE_LENGTH,
    no_auth: bool = False,
    facts_dir: Path | str | None = None,
    research_dir: Path | str | None = None,
    research_transport: httpx.BaseTransport | None = None,
    research_llm: Any = None,
    research_interval_s: float = RESEARCH_INTERVAL_S,
    research_max_searches: int = RESEARCH_MAX_SEARCHES,
    briefing_llm: Any = None,
    voice: Any = None,
) -> FastAPI:
    """The API over `run_dir` (snapshot.json, run.jsonl). `records_dir` / `documents_dir` default to
    `run_dir/records` / `run_dir/documents`; the approvals file to `default_approvals_path`, and it
    may never be inside the repo's `tests/`. The 2FA mode is `twofa_mode`, else
    `settings.twofa_mode` (default offline); vonage without credentials fails here, at startup.
    Every route but `GET /health` needs the bearer `settings.ui_token` unless `no_auth`; a missing or
    short token, or one equal to the organisers' `settings.token`, fails here too. CORS origins are
    `cors_origins`, else `settings.cors_origins`, else DEFAULT_CORS_ORIGINS. Research lookups need
    `settings.tavily_key` and `facts_dir` (the dataset's document facts); without them the lookup
    route answers 503 and the server still starts."""
    run_dir = Path(run_dir)
    records_dir = Path(records_dir) if records_dir is not None else run_dir / "records"
    documents_dir = Path(documents_dir) if documents_dir is not None else run_dir / "documents"
    approvals = Path(approvals_path) if approvals_path is not None else default_approvals_path(run_dir)
    if approvals.resolve().is_relative_to(TESTS_DIR.resolve()):
        raise ValueError("the approvals file must not be inside the repository's tests/ directory")
    settings = settings if settings is not None else load_settings()
    mode = twofa_mode or settings.twofa_mode
    if mode not in ("offline", "vonage"):
        raise ValueError(f"unknown 2FA mode {mode!r}")
    if otp_provider is None:
        if mode == "vonage":
            otp_provider = VonageProvider(settings.vonage_api_key, settings.vonage_api_secret,
                                          settings.vonage_verify_to, settings.vonage_brand)
        else:
            otp_provider = OfflineProvider()
    if otp_provider.mode != mode:
        raise ValueError(f"2FA provider is {otp_provider.mode!r} but the mode is {mode!r}")
    ui_token = settings.ui_token
    if ui_token and settings.token and hmac.compare_digest(ui_token.encode(), settings.token.encode()):
        raise ValueError("AUDITCLUE_UI_TOKEN must not be the organisers' AUDIT_CLUE_TOKEN; choose another token")
    if no_auth:
        token = None
        log.warning("serving WITHOUT AUTHENTICATION (--no-auth): anyone who can reach this port can read the case "
                    "and record decisions")
    elif not ui_token:
        raise ValueError("no UI token: set AUDITCLUE_UI_TOKEN (or pass --no-auth for local work)")
    elif len(ui_token) < UI_TOKEN_MIN_LENGTH:
        raise ValueError(f"AUDITCLUE_UI_TOKEN must be at least {UI_TOKEN_MIN_LENGTH} characters")
    else:
        token = ui_token.encode("utf-8")
    cors_origins = tuple(cors_origins or settings.cors_origins or DEFAULT_CORS_ORIGINS)
    if "*" in cors_origins:
        raise ValueError("CORS origin '*' is not allowed; list the frontend origins")

    snapshot_file = _Watched(run_dir / "snapshot.json", _parse_snapshot, "snapshot.json")
    runlog_file = _Watched(run_dir / "run.jsonl", _parse_runlog, "run.jsonl", empty=[])
    index_file = _Watched(records_dir / "index.csv", _parse_index, "records index.csv", empty=frozenset())
    store = ApprovalStore(approvals)

    app = FastAPI(title="Audit Clue API", docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.state.approvals_path = approvals
    app.state.facts_dir = Path(facts_dir) if facts_dir is not None else None
    app.state.research_dir = Path(research_dir) if research_dir is not None else default_research_dir(run_dir)
    app.add_middleware(CORSMiddleware, allow_origins=list(cors_origins), allow_credentials=False,
                       allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
                       allow_headers=["authorization", "content-type"],
                       expose_headers=["Content-Type", "Content-Disposition"])
    app.add_middleware(_Guard, hosts={h.lower() for h in allowed_hosts}, origins=set(cors_origins), token=token)
    _install_error_handlers(app)
    log.info("serving run dir %s, 2FA mode %s", run_dir.name, mode)

    def snapshot() -> Snapshot:
        snap = snapshot_file.get()
        if snap is None:
            raise ApiError(503, "snapshot_unavailable", "No valid snapshot has been written yet.")
        return snap

    def effective_review(f: Finding, state: _State | None) -> Review:
        if state is None or f.review.decision is not None or f.verification_status != "passed" \
                or f.external_status == "accused":
            return f.review
        row = state.reviews.get(f.finding_id)
        if row is None or row.fingerprint != fingerprint(f) or not state.after_promotion(f, row) \
                or not _after_withdrawal(row.at, f) or (row.decision == "approved" and not _acknowledged(f, row)):
            return f.review
        return Review(decision=row.decision, reason=row.reason, at=row.at)

    def finding_view(f: Finding, state: _State | None, review: Review | None = None) -> dict[str, Any]:
        auth = state.authorization(f) if state is not None and f.external_status != "accused" else None
        update: dict[str, Any] = {"review": review or effective_review(f, state), "fingerprint": fingerprint(f)}
        if auth is not None:
            update["authorization"] = FindingAuthorization(status="authorized", batch_id=auth.batch_id, at=auth.at,
                                                           twofa_mode=auth.twofa_mode,
                                                           twofa_verified=auth.twofa_verified)
        return f.model_copy(update=update).model_dump(mode="json")

    def find(snap: Snapshot, finding_id: str) -> Finding:
        for f in snap.findings:
            if f.finding_id == finding_id:
                return f
        raise ApiError(404, "not_found", f"No finding {finding_id}.")

    def check_promotion(f: Finding, state: _State) -> None:
        if not state.promotion_holds(f):
            raise ApiError(409, "promotion_revoked", f"Finding {f.finding_id} rests on a promotion that was revoked "
                                                     "or replaced; it waits for the next export.")

    def check_approved(f: Finding, state: _State) -> None:
        if f.external_status == "accused":  # task 46: a withdrawn finding can be approved and authorised again
            raise ApiError(409, "already_accused", f"Finding {f.finding_id} has already been accused.")
        if f.verification_status != "passed":
            raise ApiError(409, "not_verified", f"Finding {f.finding_id} has not passed verification.")
        check_promotion(f, state)
        if effective_review(f, state).decision != "approved":
            raise ApiError(409, "not_approved", f"Finding {f.finding_id} is not approved.")

    def needs_authorization(f: Finding, state: _State, real_code: bool) -> bool:
        """Not authorised yet, or authorised without a real second factor while one is being given."""
        auth = state.authorization(f)
        return auth is None or (real_code and not auth.twofa_verified)

    def row_base() -> dict[str, Any]:
        return {"v": 1, "at": _iso(clock())}

    # -- read routes --

    @app.get("/health")
    def get_health() -> JSONResponse:
        snap = snapshot_file.get()
        return JSONResponse({"status": "ok", "contract_version": CONTRACT_VERSION,
                             "profile": snap.profile if snap is not None else None,
                             "auth": "disabled" if token is None else "required"},
                            headers={"Cache-Control": "no-store"})

    @app.get("/snapshot")
    def get_snapshot() -> JSONResponse:
        snap = snapshot()
        rows, bad = store.read()
        if bad is not None:
            log.warning("approvals file damaged at line %d; snapshot served without the auditor's decisions", bad)
        state = _State(rows, snap.run_id) if bad is None else None
        data = dump_snapshot(snap)
        data["findings"] = [finding_view(f, state) for f in snap.findings]
        if state is not None:
            for acc, out in zip(snap.accusations, data["accusations"]):
                row = state.withdrawals.get(acc.accusation_id or "")
                if row is not None and acc.status == "sent":
                    out["withdrawal_requested_at"] = row.at
            for cand, out in zip(snap.candidates or [], data.get("candidates") or []):
                row = state.promotions.get((cand.hypothesis_id, cand.person_id))
                if row is not None:
                    out["promotion"] = {"promoted_by": row.promoted_by, "reason": row.reason, "at": row.at,
                                        "case_fingerprint": row.case_fingerprint,
                                        "current": row.case_fingerprint == cand.case_fingerprint}
        return JSONResponse(data)

    @app.get("/engine")
    def get_engine() -> JSONResponse:
        """The embedded ClickHouse panel (task 33): version, tables, query journal. Read from the stats file
        written at ingest and the query journal; the database itself is never opened here (chDB allows one
        process per database path, and the loop may hold it)."""
        from auditclue.chlog import engine_view

        state_dir = getattr(app.state, "engine_state_dir", None)
        if state_dir is None:
            snap = snapshot_file.get()
            dataset = snap.dataset if snap is not None else None
            if dataset not in ("practice", "final"):
                raise ApiError(503, "engine_unavailable", "No dataset known yet: no snapshot has been written.")
            state_dir = case_dir(dataset) / "state"
        return JSONResponse(engine_view(Path(state_dir)), headers={"Cache-Control": "no-store"})

    @app.get("/operator")
    def get_operator() -> JSONResponse:
        """Task 64: what the loop (operated by an agent) is doing, from files only (`auditclue.status.collect`: the
        heartbeat, units, cases by review state, open alerts, notes, the next batch). Never opens the database."""
        from auditclue import status as status_module

        snap = snapshot_file.get()
        dataset = snap.dataset if snap is not None else None
        if dataset not in ("practice", "final"):
            raise ApiError(503, "operator_unavailable", "No dataset known yet: no snapshot has been written.")
        try:
            report = status_module.collect(dataset, export_dir=run_dir)
        except Exception as exc:  # noqa: BLE001 - a status is never a reason to fail the board
            raise ApiError(503, "operator_unavailable", f"status not readable: {type(exc).__name__}") from None
        return JSONResponse(json.loads(json.dumps(report, default=str)), headers={"Cache-Control": "no-store"})

    desk_requests: dict[str, list[float]] = {}  # task 69: run_id -> times of accepted requisition slips

    @app.post("/operator/request", status_code=202)
    def post_operator_request(body: DeskRequestBody) -> JSONResponse:
        """Task 69: a requisition slip from the desk. Writes the same inbox line as `tell <ds> request <entry>
        --reason ...` (serve.tell), marked `by: "human-desk"`; the running loop buys it between batches (tier MANUAL,
        within the unit cap). Only this authenticated route writes such a line for a human. Never opens the database."""
        from auditclue import serve as serve_module
        from auditclue import status as status_module

        snap = snapshot()
        dataset = snap.dataset
        if dataset not in ("practice", "final"):
            raise ApiError(503, "operator_unavailable", "No dataset known: no snapshot has been written.")
        entry = body.entry_id.strip()
        if not serve_module.ENTRY_ID.fullmatch(entry):
            raise ApiError(422, "invalid_entry_id", f"Not an entry id: {entry[:80]!r}.")
        reason = " ".join(body.reason.split())
        if not DESK_REASON_MIN <= len(reason) <= DESK_REASON_MAX:
            raise ApiError(422, "invalid_reason", f"The reason must be one line of {DESK_REASON_MIN}-{DESK_REASON_MAX} "
                                                  "characters: no reason, no document.")
        loop = status_module._json(status_module.case_dir(dataset) / "state" / status_module.LOOP_FILE) or {}
        tick = status_module._epoch(loop.get("tick_at") or loop.get("at"))
        alive = (bool(loop) and loop.get("phase") != "stopped" and status_module.pid_alive(loop.get("pid"))
                 and tick is not None and time.time() - tick < status_module.LOST_SECONDS)
        if not alive:
            raise ApiError(409, "loop_not_running", "No investigation loop is running for this dataset, so nobody "
                                                    "would buy this document. Start the loop (run --serve), then send "
                                                    "the slip again.")
        now = clock()
        times = desk_requests.setdefault(snap.run_id, [])
        if times and now - times[-1] < DESK_REQUEST_EVERY_S:
            wait = int(DESK_REQUEST_EVERY_S - (now - times[-1])) + 1
            raise ApiError(429, "request_rate_limited", f"One requisition slip per {int(DESK_REQUEST_EVERY_S)} s; "
                                                        f"wait {wait} s.", details={"retry_after_s": wait})
        if len(times) >= DESK_REQUESTS_PER_RUN:
            raise ApiError(429, "request_cap_reached", f"The {DESK_REQUESTS_PER_RUN} requisition slips for this run "
                                                       "are used.")
        row = serve_module.tell(dataset, "request", entry_id=entry, reason=reason, by="human-desk")
        times.append(now)
        log.info("desk requisition %s: %s (%s)", row["id"], entry, reason)
        return JSONResponse({"inbox_id": row["id"], "at": row["at"], "dataset": dataset, "entry_id": entry,
                             "reason": reason, "by": "human-desk", "units": 1}, status_code=202)

    @app.get("/runlog")
    def get_runlog(after_seq: int = Query(0, ge=0)) -> Response:
        events = [e for e in runlog_file.get() if e["seq"] > after_seq]
        body = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events)
        return Response(body, media_type="application/x-ndjson; charset=utf-8",
                        headers={"Cache-Control": "no-store"})

    @app.get("/documents/{document_id}")
    def get_document(document_id: str, inline: bool = False) -> Response:
        doc = next((d for d in snapshot().documents if d.document_id == document_id), None)
        name = doc.filename if doc is not None else None
        path = _safe_file(documents_dir, name) if name and "/" not in name else None
        if path is None:
            raise ApiError(404, "not_found", "No such document.")
        content = path.read_bytes()  # read once: the bytes checked are the bytes served
        if doc.sha256 is not None and hashlib.sha256(content).hexdigest() != doc.sha256:
            log.error("document %s does not match its sha256 in the snapshot", document_id)
            raise ApiError(409, "document_changed", "The cached document does not match the snapshot's sha256.")
        return _file_response(path, doc.content_type, inline, content)

    @app.get("/records/{path:path}")
    def get_record(path: str, inline: bool = False) -> Response:
        listed = index_file.get()
        target = _safe_file(records_dir, path) if path == "index.csv" or path in listed else None
        if target is None:
            raise ApiError(404, "not_found", "No such record.")
        return _file_response(target, None, inline)

    # -- review --

    @app.post("/findings/{finding_id}/review")
    def post_review(finding_id: str, body: ReviewBody) -> JSONResponse:
        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            state = _State(s.rows, snap.run_id)
            f = find(snap, finding_id)
            if f.verification_status != "passed":
                raise ApiError(409, "not_verified", f"Finding {finding_id} has not passed verification.")
            if f.review.decision is not None or f.external_status == "accused":
                raise ApiError(409, "already_decided", f"Finding {finding_id} was already decided in this run.")
            current = fingerprint(f)
            if body.fingerprint is not None and body.fingerprint != current:
                raise ApiError(409, "text_changed", "The accusation changed since you read it; review the current text.",
                               details={"fingerprint": current, "accusation": f.accusation.model_dump(mode="json")})
            reason = (body.reason or "").strip() or None
            if body.decision == "rejected" and reason is None:
                raise ApiError(400, "reason_required", "A reason is required to reject a finding.")
            if body.decision == "approved":
                check_promotion(f, state)
            notes = list(f.review_notes or [])
            if body.decision == "approved" and notes and set(body.acknowledged_review_notes or []) != set(notes):
                raise ApiError(409, "review_notes_unacknowledged", "Acknowledge each review note of this finding "
                               "(acknowledged_review_notes) to approve it.", details={"review_notes": notes})
            auth = state.authorization(f)
            if auth is not None:
                if body.decision == "approved":
                    raise ApiError(409, "already_authorized",
                                   f"Finding {finding_id} is already authorized for accusation.")
                s.append(AuthorizationRevokedRow(**row_base(), run_id=snap.run_id, type="authorization_revoked",
                                                 finding_id=finding_id, fingerprint=current,
                                                 batch_id=auth.batch_id, reason=reason or ""))
                log.info("authorization of %s revoked (batch %s)", finding_id, auth.batch_id)
            row = ReviewRow(**row_base(), run_id=snap.run_id, type="review", finding_id=finding_id,
                            hypothesis_id=f.hypothesis_id, person_id=f.person_id, decision=body.decision,
                            reason=reason, fingerprint=current,
                            acknowledged_review_notes=notes if body.decision == "approved" and notes else None)
            s.append(row)
            log.info("review recorded: %s %s", finding_id, row.decision)
            state = _State(s.rows, snap.run_id)
            return JSONResponse(finding_view(f, state))

    # -- second factor and accusation authorization --

    @app.post("/accusations/otp")
    def post_otp(body: OtpBody | None = None) -> JSONResponse:
        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            state = _State(s.rows, snap.run_id)
            real = mode == "vonage"
            if body is not None and body.finding_ids is not None:
                targets = []
                for fid in body.finding_ids:
                    f = find(snap, fid)
                    check_approved(f, state)
                    if not needs_authorization(f, state, real):
                        raise ApiError(409, "already_authorized", f"Finding {fid} is already authorized for accusation.")
                    targets.append(f)
            else:
                targets = []
                for f in snap.findings:
                    try:
                        check_approved(f, state)
                    except ApiError:
                        continue
                    if needs_authorization(f, state, real):
                        targets.append(f)
                if not targets:
                    raise ApiError(409, "nothing_to_accuse", "No approved finding is waiting for accusation.")
            now = clock()
            if state.challenge is not None:
                wait = state.challenge.issued_epoch + otp_cooldown_s - now
                if wait > 0:
                    raise ApiError(429, "otp_cooldown", f"A code was just issued; wait {int(wait) + 1} s.",
                                   {"Retry-After": str(int(wait) + 1)})
            if mode == "vonage" and sum(isinstance(r, OtpIssuedRow) and r.run_id == snap.run_id
                                        for r in s.rows) >= OTP_MAX_SMS_PER_RUN:
                raise ApiError(429, "otp_cap_reached", f"The {OTP_MAX_SMS_PER_RUN} SMS codes for this run are used "
                                                       "up; restart with a new run to send more.")
            old = state.challenge if state.challenge is not None and not state.consumed else None
            if old is not None and old.mode == mode:
                otp_provider.cancel(old.model_dump())
            try:
                persisted, public = otp_provider.start(otp_ttl_s, otp_code_length)
            except OtpProviderError as exc:
                log.error("2FA provider failed: %s", exc)
                raise ApiError(exc.status, exc.code, str(exc)) from None
            if old is not None:
                s.append(OtpConsumedRow(**row_base(), run_id=snap.run_id, type="otp_consumed",
                                        challenge_id=old.challenge_id, reason="replaced"))
            s.append(OtpIssuedRow(**row_base(), run_id=snap.run_id, type="otp_issued",
                                  challenge_id=secrets.token_hex(8), mode=mode, issued_epoch=now,
                                  expires_epoch=now + otp_ttl_s,
                                  fingerprints={f.finding_id: fingerprint(f) for f in targets}, **persisted))
            out: dict[str, Any] = {"twofa_mode": mode, "expires_at": _iso(now + otp_ttl_s),
                                   "finding_ids": [f.finding_id for f in targets], **public}
            if mode == "offline":
                out["notice"] = ("OFFLINE MODE: no SMS was sent and this code is not a second factor. "
                                 "It is shown here and in the server log only for development.")
                log.warning("OFFLINE 2FA code %s (offline mode: no SMS sent, not a second factor)",
                            public["offline_code"])
            else:
                log.info("2FA code sent via %s to %s", mode, public.get("sent_to", "the auditor"))
            return JSONResponse(out)

    def verify_code(s: _Session, state: _State, run_id: str, code: str, targets: list[Finding]) -> None:
        ch = state.challenge
        if ch is None or state.consumed or ch.mode != mode:
            raise ApiError(403, "otp_missing", "No active code; request a new one.")
        if clock() >= ch.expires_epoch:
            raise ApiError(403, "otp_expired", "The code has expired; request a new one.")
        if state.attempts >= otp_max_attempts:
            raise ApiError(403, "otp_attempts_exhausted", "Too many wrong codes; request a new one.")
        if ch.fingerprints != {f.finding_id: fingerprint(f) for f in targets}:
            raise ApiError(403, "otp_batch_mismatch",
                           "This code was issued for a different batch of findings (or their text changed).")
        s.append(OtpAttemptRow(**row_base(), run_id=run_id, type="otp_attempt", challenge_id=ch.challenge_id))
        if re.fullmatch(rf"\d{{{otp_code_length}}}", code):
            try:
                result = otp_provider.check(ch.model_dump(), code)
            except OtpProviderError as exc:
                log.error("2FA provider failed: %s", exc)
                raise ApiError(exc.status, exc.code, str(exc)) from None
        else:
            result = "wrong"
        if result == "ok":
            s.append(OtpConsumedRow(**row_base(), run_id=run_id, type="otp_consumed",
                                    challenge_id=ch.challenge_id, reason="verified"))
            return
        if result == "expired":
            s.append(OtpConsumedRow(**row_base(), run_id=run_id, type="otp_consumed",
                                    challenge_id=ch.challenge_id, reason="expired"))
            raise ApiError(403, "otp_expired", "The code has expired; request a new one.")
        left = otp_max_attempts - state.attempts - 1
        raise ApiError(403, "otp_wrong", f"Wrong code; {left} attempt{'s' if left != 1 else ''} left."
                       if left > 0 else "Wrong code; no attempts left, request a new one.")

    @app.post("/accusations", status_code=202)
    def post_accusations(body: AccuseBody) -> JSONResponse:
        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            state = _State(s.rows, snap.run_id)
            batch = [find(snap, fid) for fid in body.finding_ids]
            for f in batch:
                check_approved(f, state)
            real = mode == "vonage" and body.otp_code is not None
            targets = [f for f in batch if needs_authorization(f, state, real)]
            results = {f.finding_id: "authorized" if f in targets else "already_authorized" for f in batch}
            batch_id = None
            verified = False
            if targets:
                if body.otp_code is None:
                    if snap.profile == "final" and mode == "vonage":
                        raise ApiError(403, "otp_required", "A one-time code is required on the Final.")
                else:
                    verify_code(s, state, snap.run_id, body.otp_code, targets)
                    verified = mode == "vonage"  # an offline code is not a second factor
                batch_id = "B-" + secrets.token_hex(6)
                s.append(AccusationAuthorizedRow(
                    **row_base(), run_id=snap.run_id, type="accusation_authorized", batch_id=batch_id,
                    profile=snap.profile, twofa_mode=mode, twofa_verified=verified,
                    challenge_id=state.challenge.challenge_id if verified and state.challenge else None,
                    finding_ids=[f.finding_id for f in targets],
                    fingerprints={f.finding_id: fingerprint(f) for f in targets}))
                log.info("batch %s authorized (not sent): %s", batch_id, ", ".join(f.finding_id for f in targets))
            return JSONResponse({
                "batch_id": batch_id, "status": "authorized" if targets else "already_authorized",
                "twofa_mode": mode, "twofa_verified": verified,
                "accusations": [{"finding_id": f.finding_id, "status": results[f.finding_id], "accusation_id": None,
                                 "http_status": None, "practice_result": None} for f in batch],
            }, status_code=202)

    @app.delete("/accusations/{accusation_id}", status_code=202)
    def delete_accusation(accusation_id: str) -> JSONResponse:
        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            if snap.profile != "final":
                raise ApiError(409, "practice_no_withdrawal", "Practice accusations cannot be withdrawn.")
            acc = next((a for a in snap.accusations if a.accusation_id == accusation_id), None)
            if acc is None:
                raise ApiError(404, "not_found", f"No accusation {accusation_id}.")
            if acc.status != "sent":
                raise ApiError(409, "not_sent", f"Accusation {accusation_id} is {acc.status}, not sent.")
            if accusation_id in _State(s.rows, snap.run_id).withdrawals:
                raise ApiError(409, "already_requested", f"Withdrawal of {accusation_id} was already requested.")
            s.append(WithdrawalRequestedRow(**row_base(), run_id=snap.run_id, type="withdrawal_requested",
                                            accusation_id=accusation_id, finding_id=acc.finding_id))
            log.info("withdrawal requested (not sent): %s", accusation_id)
            return JSONResponse({"accusation_id": accusation_id, "finding_id": acc.finding_id,
                                 "status": "withdrawal_requested"}, status_code=202)

    # -- auditor promotion of a strong candidate (task 19a): records a decision, sends and authorises nothing --

    def candidate_of(snap: Snapshot, hypothesis_id: str, person_id: str) -> Any:
        hyp = next((h for h in snap.hypotheses if h.hypothesis_id == hypothesis_id), None)
        if hyp is None or person_id not in {p.person_id for p in hyp.persons}:
            raise ApiError(404, "not_found", f"No person {person_id} on hypothesis {hypothesis_id}.")
        cand = next((c for c in snap.candidates or [] if c.hypothesis_id == hypothesis_id
                     and c.person_id == person_id), None)
        if cand is None:
            raise ApiError(409, "not_promotable", f"{person_id} is not a strong candidate on {hypothesis_id}; only a "
                                                  "strong candidate can be promoted.", details={"refusals": []})
        return cand

    @app.post("/candidates/{hypothesis_id}/promote")
    def post_promote(hypothesis_id: str, body: PromoteBody) -> JSONResponse:
        from auditclue.accuse import reason_problem

        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            state = _State(s.rows, snap.run_id)
            cand = candidate_of(snap, hypothesis_id, body.person_id)
            if cand.refusals:
                raise ApiError(409, "not_promotable", "This case can never be promoted as it stands: "
                               + "; ".join(cand.refusals), details={"refusals": list(cand.refusals)})
            if any(f.person_id == body.person_id and not f.promoted for f in snap.findings):
                raise ApiError(409, "not_promotable", f"{body.person_id} already has a finding; no promotion is needed.",
                               details={"refusals": ["the person already has a finding"]})
            if body.case_fingerprint != cand.case_fingerprint:
                raise ApiError(409, "case_changed", "The case changed since you read it; read it again.",
                               details={"case_fingerprint": cand.case_fingerprint, "checks": list(cand.checks),
                                        "missing_elements": list(cand.missing_elements)})
            acked = list(body.acknowledged_checks)
            if len(set(acked)) != len(acked) or sorted(acked) != sorted(cand.checks):
                raise ApiError(409, "acknowledgement_incomplete", "Acknowledge exactly every open check of the case.",
                               details={"missing": [c for c in cand.checks if c not in acked],
                                        "unexpected": [c for c in dict.fromkeys(acked) if c not in cand.checks]})
            if not cand.employee_no or body.employee_no.strip() != cand.employee_no:
                raise ApiError(400, "employee_no_mismatch", "The employee number typed is not this person's.")
            by = body.promoted_by.strip()
            if not by or CONTROL_CHARS.search(by):
                raise ApiError(400, "promoted_by_required", "Name the auditor who promotes (one line).")
            staff = {n.person_id: n.label for n in snap.nodes if n.kind == "person" and n.person_id}
            problem = reason_problem(body.reason, staff=staff, person_id=body.person_id)
            if problem:
                raise ApiError(400, "reason_invalid", problem[0].upper() + problem[1:] + ".")
            standing = state.promotions.get((hypothesis_id, body.person_id))
            if standing is not None and standing.case_fingerprint == cand.case_fingerprint:
                raise ApiError(409, "already_promoted", "This case is already promoted for its current evidence.")
            if any(pid == body.person_id and hid != hypothesis_id for hid, pid in state.promotions):
                raise ApiError(409, "person_already_promoted",
                               f"{body.person_id} already has a standing promotion on another hypothesis.")
            row = CandidatePromotedRow(**row_base(), run_id=snap.run_id, type="candidate_promoted",
                                       hypothesis_id=hypothesis_id, person_id=body.person_id,
                                       case_fingerprint=cand.case_fingerprint, promoted_by=by,
                                       reason=body.reason.strip(), acknowledged_checks=acked)
            s.append(row)
            log.info("candidate promoted (nothing sent): %s on %s", body.person_id, hypothesis_id)
            return JSONResponse({
                "hypothesis_id": hypothesis_id, "person_id": body.person_id, "status": "promoted", "at": row.at,
                "case_fingerprint": row.case_fingerprint, "provisional": True,
                "notice": "Promotion recorded, provisionally: the server cannot re-check the case itself, so the next "
                          "export re-checks it against the live evidence. Nothing was sent or authorised. The finding "
                          "appears, flagged as promoted, after the next export; it then needs review, the second "
                          "factor and authorisation like any finding."})

    @app.post("/candidates/{hypothesis_id}/promotion/revoke")
    def post_revoke_promotion(hypothesis_id: str, body: RevokePromotionBody) -> JSONResponse:
        with store.session() as s:
            s.require_intact()
            snap = snapshot()
            state = _State(s.rows, snap.run_id)
            if (hypothesis_id, body.person_id) not in state.promotions:
                raise ApiError(409, "not_promoted", f"{body.person_id} has no standing promotion on {hypothesis_id}.")
            by, reason = body.revoked_by.strip(), body.reason.strip()
            if not by or not reason or CONTROL_CHARS.search(by + reason):
                raise ApiError(400, "reason_required", "Name who revokes and say why (one line each).")
            revoked = []
            for f in snap.findings:
                auth = state.authorization(f)
                if f.promoted and f.hypothesis_id == hypothesis_id and f.person_id == body.person_id \
                        and f.external_status != "accused" and auth is not None:
                    s.append(AuthorizationRevokedRow(**row_base(), run_id=snap.run_id, type="authorization_revoked",
                                                     finding_id=f.finding_id, fingerprint=fingerprint(f),
                                                     batch_id=auth.batch_id, reason=f"promotion revoked: {reason}"))
                    revoked.append(f.finding_id)
            s.append(CandidatePromotionRevokedRow(**row_base(), run_id=snap.run_id,
                                                  type="candidate_promotion_revoked", hypothesis_id=hypothesis_id,
                                                  person_id=body.person_id, revoked_by=by, reason=reason))
            log.info("promotion revoked: %s on %s", body.person_id, hypothesis_id)
            return JSONResponse({"hypothesis_id": hypothesis_id, "person_id": body.person_id,
                                 "status": "promotion_revoked", "authorizations_revoked": revoked})

    # -- research (task 29): background for the auditor, never a change to a case --

    @app.get("/research/schemes/{scheme}")
    def get_scheme_brief(scheme: str) -> JSONResponse:
        from auditclue.research import scheme_brief

        brief = scheme_brief(scheme) if SCHEME_PARAM.match(scheme) else None
        if brief is None:
            raise ApiError(404, "not_found", "No research brief for this scheme.")
        return JSONResponse(brief)

    research_lock = threading.Lock()
    research_state: dict[str, Any] = {"last_live": None, "llm": research_llm}

    def research_unavailable(why: str) -> ApiError:
        return ApiError(503, "research_unavailable", f"Research lookups are unavailable: {why}")

    def lookup_log_path() -> Path:
        return app.state.research_dir / "research_lookups.jsonl"

    def research_log(**entry: Any) -> None:
        """One line per lookup: time, the query (only a query that passed the check), result, rule, count."""
        path = lookup_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"at": _iso(clock()), **entry}, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)

    def live_searches() -> int:
        try:
            lines = lookup_log_path().read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return 0
        count = 0
        for line in lines:
            try:
                count += bool(json.loads(line).get("live"))
            except (ValueError, AttributeError):
                count += 1  # a damaged line counts as a search: the cap fails closed
        return count

    def summary_of(description: str, results: list[dict]) -> str | None:
        from auditclue.research import ResearchLLM, summarise_lookup

        if not settings.gemini_keys or not results:
            return None
        try:
            if research_state["llm"] is None:
                research_state["llm"] = ResearchLLM(settings)
            return summarise_lookup(description, results, research_state["llm"]) or None
        except Exception as exc:  # noqa: BLE001 - the results stand without a summary
            log.warning("research summary unavailable (%s)", type(exc).__name__)
            return None

    @app.post("/research/lookup")
    def post_research_lookup(body: LookupBody) -> JSONResponse:
        from auditclue.research import TavilySearch, UnsafeQuery, check_query, load_case_terms_from

        description = body.description
        if not settings.tavily_key:
            raise research_unavailable("no Tavily key is configured (TAVILY_API_KEY).")
        if app.state.facts_dir is None:
            raise research_unavailable("the server was started without the case's document facts, so the check "
                                       "against the case's names would be incomplete; start it with --dataset "
                                       "(or --facts-dir).")
        snap = snapshot_file.get()
        if snap is None:
            raise research_unavailable("no valid snapshot yet, so the names on the board cannot be checked.")
        try:  # fail closed: no term list, no search
            terms = load_case_terms_from(records_dir, app.state.facts_dir, label="the served run") \
                .merged(snapshot_terms(snap))
            tavily = TavilySearch(settings.tavily_key, app.state.research_dir / "research_cache", terms=terms,
                                  max_searches=1, transport=research_transport)
        except (RuntimeError, ValueError) as exc:
            log.warning("research lookups unavailable: %s", exc)
            raise research_unavailable(f"{exc}.") from None
        query = f"{description} fraud scheme red flags"
        try:
            check_query(description, terms)
            check_query(query, terms)
        except UnsafeQuery as exc:
            research_log(query=None, result="blocked", rule=exc.rule, results=0, live=False, cached=False)
            log.info("research lookup blocked by rule %s (query not logged)", exc.rule)
            raise ApiError(400, "unsafe_query", f"{exc}. Nothing was searched.", details={"rule": exc.rule}) from None
        with research_lock:
            cached = tavily.is_cached(query)
            if not cached:
                now = clock()
                last = research_state["last_live"]
                if last is not None and now - last < research_interval_s:
                    wait = max(1, math.ceil(research_interval_s - (now - last)))
                    raise ApiError(429, "research_rate_limited", f"One web search per {int(research_interval_s)} s; "
                                   f"wait {wait} s.", {"Retry-After": str(wait)})
                if live_searches() >= research_max_searches:
                    raise ApiError(429, "research_cap_reached",
                                   f"The {research_max_searches} web searches for this run are used up.")
                research_state["last_live"] = now
            try:
                raw = tavily.search(query)
            except (RuntimeError, httpx.HTTPError) as exc:
                message = str(exc) if isinstance(exc, RuntimeError) else f"Tavily is unreachable ({type(exc).__name__})"
                research_log(query=query, result="error", rule=None, results=0, live=not cached, cached=cached)
                log.error("research lookup failed: %s", message)
                raise ApiError(502, "research_provider_error", f"{message}.") from None
            results = [{"title": " ".join(str(r.get("title") or r["url"]).split())[:200], "url": r["url"],
                        "snippet": " ".join(str(r.get("content") or "").split())[:RESEARCH_SNIPPET_CHARS]}
                       for r in raw if isinstance(r.get("url"), str) and re.match(r"^https?://", r["url"])]
            # task 46: logged under the lock, so the next request's cap check (live_searches) already counts it
            research_log(query=query, result="passed", rule=None, results=len(results), live=not cached, cached=cached)
        log.info("research lookup: %d result(s)%s", len(results), " (cached)" if cached else "")
        return JSONResponse({"query": query, "check": {"result": "passed", "rule": None}, "cached": cached,
                             "results": results, "summary": summary_of(description, results),
                             "notice": RESEARCH_NOTICE})

    # -- task 65: "Brief me" (GET /cases/{id}/briefing, POST /cases/{id}/ask); reads only, records nothing
    def served_snapshot() -> dict[str, Any]:
        snap = snapshot()
        rows, bad = store.read()
        data = dump_snapshot(snap)
        data["findings"] = [finding_view(f, _State(rows, snap.run_id) if bad is None else None) for f in snap.findings]
        return data

    from auditclue.briefing import install_routes as install_briefing_routes

    install_briefing_routes(app, served_snapshot, run_dir, documents_dir, settings, briefing_llm, clock, ApiError)
    from auditclue.voice import install_routes as install_voice_routes  # task 67: Gradium voice

    install_voice_routes(app, served_snapshot, run_dir, documents_dir, voice, clock, ApiError)
    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m auditclue.api", description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_OUT_DIR,
                        help="directory with snapshot.json and run.jsonl (default: out/)")
    parser.add_argument("--records-dir", type=Path, help="records root with index.csv (default: RUN_DIR/records)")
    parser.add_argument("--documents-dir", type=Path, help="cached documents (default: RUN_DIR/documents)")
    parser.add_argument("--dataset", choices=("practice", "final"),
                        help="take records and documents from data/<dataset>/ unless given explicitly")
    parser.add_argument("--approvals-file", type=Path,
                        help="default: RUN_DIR/approvals.jsonl, or out/approvals-<name>.jsonl for a run dir in tests/")
    parser.add_argument("--twofa", choices=("offline", "vonage"),
                        help="2FA mode (default: AUDIT_CLUE_TWOFA, else offline); vonage sends real SMS")
    parser.add_argument("--cors-origin", action="append", help="allowed frontend origin (repeatable; "
                        f"default: AUDITCLUE_CORS_ORIGINS, else {', '.join(DEFAULT_CORS_ORIGINS)})")
    parser.add_argument("--allow-host", action="append", default=[],
                        help=f"extra allowed Host name (repeatable; always: {', '.join(DEFAULT_ALLOWED_HOSTS)})")
    parser.add_argument("--facts-dir", type=Path,
                        help="the case's document facts, for the research firewall (default with --dataset: "
                             "data/<dataset>/state/facts; without either, research lookups answer 503)")
    parser.add_argument("--no-auth", action="store_true",
                        help="serve without the bearer token (local work only; default: AUDITCLUE_UI_TOKEN required)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    from auditclue.config import load_env_file

    load_env_file()  # task 56: the AUDIT_CLUE_* overrides of .env, unless the shell sets them
    if args.host not in LOOPBACK_BINDS:  # task 31: loopback unless the operator names the public host
        if args.no_auth:
            parser.error("--no-auth serves only on loopback (--host 127.0.0.1, ::1 or localhost)")
        if not args.allow_host:
            parser.error(f"--host {args.host} is not loopback: also pass --allow-host <the name clients use>")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs Vonage request URLs at INFO
    records, documents, facts = args.records_dir, args.documents_dir, args.facts_dir
    if args.dataset:
        base = case_dir(args.dataset)
        records = records or base / "records"
        facts = facts or base / "state" / "facts"
        documents = documents or base / "documents"
    run_dir = args.run_dir if args.run_dir.is_absolute() else Path.cwd() / args.run_dir
    try:
        app = create_app(run_dir, records, documents, load_settings(REPO_ROOT / ".env"), twofa_mode=args.twofa,
                         approvals_path=args.approvals_file,
                         cors_origins=tuple(args.cors_origin) if args.cors_origin else None,
                         allowed_hosts=(*DEFAULT_ALLOWED_HOSTS, *args.allow_host), no_auth=args.no_auth,
                         facts_dir=facts)
    except ValueError as exc:  # the messages name settings, never their values
        parser.error(str(exc))
    log.info("approvals file: %s", app.state.approvals_path.name)
    if args.dataset:
        app.state.engine_state_dir = case_dir(args.dataset) / "state"  # GET /engine

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
