"""HTTP API over one run directory (frontend contract §5 plus 0.3's `GET /records/{path}`).

The server only reads what a run wrote and records the auditor's decisions. It never calls Audit
Clue, Gemini or Tavily, never computes findings, and never sends or withdraws an accusation:

| Route | What it does |
|---|---|
| `GET /snapshot` | `snapshot.json`, re-read when it changes; the last good version if the file is torn or invalid. Review decisions recorded here are overlaid on `findings[].review`. |
| `GET /runlog?after_seq=N` | `run.jsonl` lines with `seq > N` (JSONL); torn or invalid lines are skipped. |
| `GET /documents/{document_id}` | A document the snapshot lists, from the documents directory, with its `content_type`. |
| `GET /records/{path}` | A records file listed in the records `index.csv` (or `index.csv` itself), matched exactly. |
| `POST /findings/{id}/review` | Records the auditor's decision in `approvals.jsonl`; returns the finding with it. |
| `POST /accusations/otp` | Starts the second factor for a batch (offline code or Vonage Verify SMS). |
| `POST /accusations` | Checks the code and records the batch as **authorized** (202). Nothing is sent. |
| `DELETE /accusations/{id}` | Final only: records a withdrawal **request** (202). Nothing is sent. |

Sending authorized batches and withdrawals is the pipeline's job: it reads `approvals.jsonl`
(`accusation_authorized` / `withdrawal_requested` rows, each finding with the `fingerprint` of
the accusation text the auditor approved) and reflects the outcome in the next snapshot.

Errors are `{"error": {"code": "...", "message": "..."}}`, never a stack trace or file path.

Second factor: `offline` (default) writes the code to the server log and returns it in the OTP
response, clearly marked; it is not a second factor. `vonage` uses Vonage Verify v2 (one real SMS
per code) and must be chosen explicitly. Codes expire, attempts are limited, resends have a
cooldown, a code is single-use and may be bound to a batch; offline codes are compared
constant-time against a salted scrypt hash, and all OTP state is in `approvals.jsonl`, so a restart
neither forgets a code nor resets its attempts.

Run: `uv run python -m auditclue.api --run-dir tests/golden`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Protocol
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from auditclue.config import REPO_ROOT, Settings, case_dir, load_settings
from auditclue.contract import (
    DEFAULT_OUT_DIR,
    EVENT_ADAPTER,
    Finding,
    Review,
    Snapshot,
    check_record_path,
    dump_event,
    dump_snapshot,
    read_records_csv,
)

log = logging.getLogger("auditclue.api")

DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")  # `next dev` in web/
VONAGE_BASE_URL = "https://api.nexmo.com"
OTP_TTL_S = 300
OTP_MAX_ATTEMPTS = 5
OTP_COOLDOWN_S = 30
OTP_CODE_LENGTH = 6

RECORD_TYPES = {".csv": "text/csv; charset=utf-8", ".html": "text/html; charset=utf-8",
                ".htm": "text/html; charset=utf-8", ".pdf": "application/pdf"}
DOCUMENT_TYPES = {**RECORD_TYPES, ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                  ".json": "application/json", ".txt": "text/plain; charset=utf-8"}
# Documents and records come from outside (the organisers' API, the records zip): HTML is served
# sandboxed so it cannot run script on our origin.
HTML_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mask_phone(number: str) -> str:
    """A phone number for display and logs: only its last two digits (none for a short number)."""
    digits = re.sub(r"\D", "", number)
    return "•••" + (digits[-2:] if len(digits) > 4 else "")


# --- errors -----------------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers


def _error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers=headers)


_HTTP_CODES = {404: ("not_found", "Not found."), 405: ("method_not_allowed", "Method not allowed.")}


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _HTTP_CODES.get(exc.status_code, ("http_error", "Request failed."))
        return _error(exc.status_code, code, message, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        # loc + msg only: pydantic's "input" would echo the request (an OTP code, for one).
        parts = []
        for e in exc.errors():
            loc = ".".join(str(x) for x in e.get("loc", ()) if x not in ("body", "query", "path"))
            parts.append(f"{loc}: {e.get('msg', 'invalid')}" if loc else str(e.get("msg", "invalid")))
        return _error(422, "invalid_request", "; ".join(parts) or "Invalid request.")

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception) -> JSONResponse:
        log.exception("internal error on %s %s", request.method, request.url.path)
        return _error(500, "internal_error", "Internal server error.")


# --- watched files ----------------------------------------------------------------------------


class _Watched:
    """A file parsed again whenever its (mtime, size, inode) changes. A parse that fails with
    ValueError (torn write, invalid JSON, contract violation) keeps the last good value and is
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
            except (ValueError, OSError) as exc:
                log.warning("%s is not readable yet (%s); serving the last good version",
                            self._what, type(exc).__name__)
                return self._value
            self._key, self._value = key, value
            return value


def _parse_snapshot(raw: bytes) -> Snapshot:
    return Snapshot.model_validate(json.loads(raw.decode("utf-8")))


def _parse_runlog(raw: bytes) -> list[dict[str, Any]]:
    events: dict[int, dict[str, Any]] = {}
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            event = dump_event(EVENT_ADAPTER.validate_python(json.loads(line)))
        except ValueError:
            continue  # torn last line, or a line that breaks the contract
        ordered = {k: event[k] for k in ("seq", "ts", "run_id", "type")}
        ordered.update(event)
        events.setdefault(ordered["seq"], ordered)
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


def _file_response(path: Path, content_type: str, filename: str) -> Response:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-cache",
        "Referrer-Policy": "no-referrer",
        "Content-Disposition": f"inline; filename=\"{re.sub(r'[^A-Za-z0-9._-]', '_', filename)}\"",
    }
    if content_type.split(";")[0].strip() in ("text/html", "image/svg+xml"):
        headers["Content-Security-Policy"] = HTML_CSP
    return Response(content=path.read_bytes(), media_type=content_type, headers=headers)


# --- approvals file ---------------------------------------------------------------------------


class ApprovalStore:
    """Append-only `approvals.jsonl`: one JSON object per line, flushed and fsynced. A torn last line
    is skipped when read and terminated before the next append."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def read(self) -> list[dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return []
        out = []
        for line in text.split("\n"):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and isinstance(row.get("type"), str):
                out.append(row)
        return out

    def append(self, row: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock, open(self.path, "a+b") as f:
            try:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            except ImportError:  # pragma: no cover - non-POSIX
                pass
            f.seek(0, os.SEEK_END)
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    text = "\n" + text
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())


class _State:
    """What `approvals.jsonl` says, replayed in order."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.reviews: dict[str, dict[str, Any]] = {}
        self.authorized: dict[str, str] = {}  # finding_id -> fingerprint authorized
        self.withdrawals: set[str] = set()
        self.challenge: dict[str, Any] | None = None
        self.attempts = 0
        self.consumed = False
        for row in rows:
            kind = row.get("type")
            if kind == "review":
                self.reviews[row["finding_id"]] = row
            elif kind == "accusation_authorized":
                self.authorized.update(row.get("fingerprints", {}))
            elif kind == "withdrawal_requested":
                self.withdrawals.add(row["accusation_id"])
            elif kind == "otp_issued":
                self.challenge, self.attempts, self.consumed = row, 0, False
            elif self.challenge and row.get("challenge_id") == self.challenge.get("challenge_id"):
                if kind == "otp_attempt":
                    self.attempts += 1
                elif kind == "otp_consumed":
                    self.consumed = True


def fingerprint(finding: Finding) -> str:
    """Hash of what the auditor approves: the hypothesis, the person and the accusation text. A
    decision recorded against another fingerprint no longer applies."""
    data = {"hypothesis_id": finding.hypothesis_id, "person_id": finding.person_id,
            "accusation": finding.accusation.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# --- second factor providers ------------------------------------------------------------------


class OtpProviderError(Exception):
    """The 2FA provider failed. The message is safe to show: no secret, no phone number."""


CheckResult = Literal["ok", "wrong", "expired"]


class OtpProvider(Protocol):
    mode: str

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        """Start a challenge: (state to persist, extra keys for the OTP response)."""

    def check(self, state: dict[str, Any], code: str) -> CheckResult:
        """Check a well-formed code against a started challenge."""


def _scrypt(code: str, salt: bytes) -> bytes:
    return hashlib.scrypt(code.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


class OfflineProvider:
    """No SMS: the code is logged and returned to the caller, so it proves nothing about who is at
    the keyboard. Only a salted scrypt hash is persisted; comparison is constant-time."""

    mode = "offline"

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        code = "".join(str(secrets.randbelow(10)) for _ in range(code_length))
        salt = secrets.token_bytes(16)
        return {"salt": salt.hex(), "code_hash": _scrypt(code, salt).hex()}, {"offline_code": code}

    def check(self, state: dict[str, Any], code: str) -> CheckResult:
        expected = bytes.fromhex(state["code_hash"])
        return "ok" if hmac.compare_digest(_scrypt(code, bytes.fromhex(state["salt"])), expected) else "wrong"


class VonageProvider:
    """Vonage Verify v2 (SMS workflow), Basic auth with the API key and secret. Vonage generates and
    checks the code; this side adds expiry, an attempt limit and a resend cooldown."""

    mode = "vonage"
    _START_HINTS = {
        401: "check VONAGE_API_KEY / VONAGE_API_SECRET",
        402: "the Vonage account has no credit",
        409: "a code is already pending for this number; use it or wait for it to expire",
        422: "Vonage rejected the parameters; check VONAGE_VERIFY_TO",
        429: "rate limited by Vonage; wait and retry",
    }

    def __init__(self, api_key: str, api_secret: str, to: str, brand: str = "Audit Clue",
                 client: httpx.Client | None = None, base_url: str = VONAGE_BASE_URL) -> None:
        if not (api_key and api_secret and to):
            raise ValueError("Vonage needs VONAGE_API_KEY, VONAGE_API_SECRET and VONAGE_VERIFY_TO")
        self._auth = (api_key, api_secret)
        self._to = re.sub(r"\D", "", to).removeprefix("00")
        self._brand = brand
        self._client = client if client is not None else httpx.Client(timeout=10.0)
        self._base = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"VonageProvider(to={mask_phone(self._to)!r})"

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        try:
            return self._client.post(self._base + path, json=body, auth=self._auth)
        except httpx.HTTPError as exc:
            raise OtpProviderError(f"Vonage Verify is unreachable ({type(exc).__name__})") from None

    def start(self, ttl_s: int, code_length: int) -> tuple[dict[str, Any], dict[str, Any]]:
        body = {"brand": self._brand, "workflow": [{"channel": "sms", "to": self._to}],
                "code_length": code_length, "channel_timeout": max(60, min(900, ttl_s))}
        r = self._post("/v2/verify", body)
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
        r = self._post(f"/v2/verify/{quote(str(state['vonage_request_id']), safe='')}", {"code": code})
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


# --- request bodies ---------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _unique(ids: list[str]) -> list[str]:
    if len(set(ids)) != len(ids):
        raise ValueError("finding_ids must not repeat")
    return ids


class ReviewBody(_Body):
    decision: Literal["approved", "rejected"]
    reason: str | None = None


class OtpBody(_Body):
    finding_ids: list[str] | None = Field(default=None, min_length=1)

    @field_validator("finding_ids")
    @classmethod
    def _check(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _unique(v)


class AccuseBody(_Body):
    finding_ids: list[str] = Field(min_length=1)
    otp_code: str | None

    @field_validator("finding_ids")
    @classmethod
    def _check(cls, v: list[str]) -> list[str]:
        return _unique(v)


# --- app --------------------------------------------------------------------------------------


def create_app(
    run_dir: Path | str,
    records_dir: Path | str | None = None,
    documents_dir: Path | str | None = None,
    settings: Settings | None = None,
    *,
    twofa_mode: Literal["offline", "vonage"] | None = None,
    otp_provider: OtpProvider | None = None,
    approvals_path: Path | str | None = None,
    cors_origins: tuple[str, ...] | list[str] = DEFAULT_CORS_ORIGINS,
    clock: Callable[[], float] = time.time,
    otp_ttl_s: int = OTP_TTL_S,
    otp_max_attempts: int = OTP_MAX_ATTEMPTS,
    otp_cooldown_s: int = OTP_COOLDOWN_S,
    otp_code_length: int = OTP_CODE_LENGTH,
) -> FastAPI:
    """The API over `run_dir` (snapshot.json, run.jsonl, approvals.jsonl). `records_dir` and
    `documents_dir` default to `run_dir/records` and `run_dir/documents`. The 2FA mode is
    `twofa_mode`, else `settings.twofa_mode` (default offline); vonage without credentials fails
    here, at startup, rather than falling back to offline."""
    run_dir = Path(run_dir)
    records_dir = Path(records_dir) if records_dir is not None else run_dir / "records"
    documents_dir = Path(documents_dir) if documents_dir is not None else run_dir / "documents"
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
    if "*" in cors_origins:
        raise ValueError("CORS origin '*' is not allowed; list the frontend origins")

    snapshot_file = _Watched(run_dir / "snapshot.json", _parse_snapshot, "snapshot.json")
    runlog_file = _Watched(run_dir / "run.jsonl", _parse_runlog, "run.jsonl", empty=[])
    index_file = _Watched(records_dir / "index.csv", _parse_index, "records index.csv", empty=frozenset())
    store = ApprovalStore(Path(approvals_path) if approvals_path is not None else run_dir / "approvals.jsonl")
    lock = threading.RLock()

    app = FastAPI(title="Audit Clue API", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=list(cors_origins), allow_credentials=False,
                       allow_methods=["GET", "POST", "DELETE"], allow_headers=["content-type"])
    _install_error_handlers(app)
    log.info("serving run dir %s, 2FA mode %s", run_dir.name, mode)

    def snapshot() -> Snapshot:
        snap = snapshot_file.get()
        if snap is None:
            raise ApiError(503, "snapshot_unavailable", "No valid snapshot has been written yet.")
        return snap

    def effective_review(f: Finding, state: _State) -> Review:
        if f.review.decision is not None or f.verification_status != "passed" or f.external_status != "not_accused":
            return f.review
        row = state.reviews.get(f.finding_id)
        if row is None or row.get("fingerprint") != fingerprint(f):
            return f.review
        return Review(decision=row["decision"], reason=row["reason"], at=row["at"])

    def is_authorized(f: Finding, state: _State) -> bool:
        return state.authorized.get(f.finding_id) == fingerprint(f)

    def find(snap: Snapshot, finding_id: str) -> Finding:
        for f in snap.findings:
            if f.finding_id == finding_id:
                return f
        raise ApiError(404, "not_found", f"No finding {finding_id}.")

    def check_eligible(snap: Snapshot, state: _State, finding_id: str) -> Finding:
        f = find(snap, finding_id)
        if f.external_status != "not_accused":
            raise ApiError(409, "already_accused", f"Finding {finding_id} has already been accused.")
        if is_authorized(f, state):
            raise ApiError(409, "already_authorized", f"Finding {finding_id} is already authorized for accusation.")
        if effective_review(f, state).decision != "approved":
            raise ApiError(409, "not_approved", f"Finding {finding_id} is not approved.")
        return f

    # -- read routes --

    @app.get("/snapshot")
    def get_snapshot() -> JSONResponse:
        snap = snapshot()
        data = dump_snapshot(snap)
        state = _State(store.read())
        for f, out in zip(snap.findings, data["findings"]):
            out["review"] = effective_review(f, state).model_dump(mode="json")
        return JSONResponse(data)

    @app.get("/runlog")
    def get_runlog(after_seq: int = Query(0, ge=0)) -> Response:
        events = [e for e in runlog_file.get() if e["seq"] > after_seq]
        body = "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in events)
        return Response(body, media_type="application/x-ndjson; charset=utf-8",
                        headers={"Cache-Control": "no-store"})

    @app.get("/documents/{document_id}")
    def get_document(document_id: str) -> Response:
        doc = next((d for d in snapshot().documents if d.document_id == document_id), None)
        path = _safe_file(documents_dir, doc.filename) if doc is not None and doc.filename else None
        if doc is None or path is None or "/" in (doc.filename or ""):
            raise ApiError(404, "not_found", "No such document.")
        if doc.sha256 is not None and hashlib.sha256(path.read_bytes()).hexdigest() != doc.sha256:
            log.error("document %s does not match its sha256 in the snapshot", document_id)
            raise ApiError(409, "document_changed", "The cached document does not match the snapshot's sha256.")
        content_type = doc.content_type or DOCUMENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        return _file_response(path, content_type, path.name)

    @app.get("/records/{path:path}")
    def get_record(path: str) -> Response:
        listed = index_file.get()
        target = _safe_file(records_dir, path) if path == "index.csv" or path in listed else None
        if target is None:
            raise ApiError(404, "not_found", "No such record.")
        return _file_response(target, RECORD_TYPES.get(target.suffix.lower(), "application/octet-stream"),
                              target.name)

    # -- review --

    @app.post("/findings/{finding_id}/review")
    def post_review(finding_id: str, body: ReviewBody) -> JSONResponse:
        with lock:
            snap = snapshot()
            state = _State(store.read())
            f = find(snap, finding_id)
            if f.verification_status != "passed":
                raise ApiError(409, "not_verified", f"Finding {finding_id} has not passed verification.")
            if f.review.decision is not None or f.external_status != "not_accused":
                raise ApiError(409, "already_decided", f"Finding {finding_id} was already decided in this run.")
            if is_authorized(f, state):
                raise ApiError(409, "already_authorized", f"Finding {finding_id} is already authorized for accusation.")
            reason = (body.reason or "").strip() or None
            if body.decision == "rejected" and reason is None:
                raise ApiError(400, "reason_required", "A reason is required to reject a finding.")
            review = Review(decision=body.decision, reason=reason, at=_iso(clock()))
            store.append({"type": "review", "finding_id": finding_id, "decision": review.decision,
                          "reason": review.reason, "at": review.at, "fingerprint": fingerprint(f)})
            log.info("review recorded: %s %s", finding_id, review.decision)
            return JSONResponse(f.model_copy(update={"review": review}).model_dump(mode="json"))

    # -- second factor and accusation authorization --

    @app.post("/accusations/otp")
    def post_otp(body: OtpBody | None = None) -> JSONResponse:
        with lock:
            snap = snapshot()
            state = _State(store.read())
            bound = body.finding_ids if body is not None else None
            if bound is not None:
                for fid in bound:
                    check_eligible(snap, state, fid)
            else:
                eligible = []
                for f in snap.findings:
                    try:
                        eligible.append(check_eligible(snap, state, f.finding_id))
                    except ApiError:
                        pass
                if not eligible:
                    raise ApiError(409, "nothing_to_accuse", "No approved finding is waiting for accusation.")
            now = clock()
            if state.challenge is not None:
                wait = state.challenge.get("issued_epoch", 0) + otp_cooldown_s - now
                if wait > 0:
                    raise ApiError(429, "otp_cooldown", f"A code was just issued; wait {int(wait) + 1} s.",
                                   {"Retry-After": str(int(wait) + 1)})
            try:
                persisted, public = otp_provider.start(otp_ttl_s, otp_code_length)
            except OtpProviderError as exc:
                log.error("2FA provider failed: %s", exc)
                raise ApiError(502, "twofa_provider_error", str(exc)) from None
            challenge_id = secrets.token_hex(8)
            store.append({"type": "otp_issued", "challenge_id": challenge_id, "mode": mode,
                          "issued_at": _iso(now), "issued_epoch": now, "expires_epoch": now + otp_ttl_s,
                          "finding_ids": bound, **persisted})
            out: dict[str, Any] = {"twofa_mode": mode, "expires_at": _iso(now + otp_ttl_s), **public}
            if mode == "offline":
                out["notice"] = ("OFFLINE MODE: no SMS was sent and this code is not a second factor. "
                                 "It is shown here and in the server log only for development.")
                log.warning("OFFLINE 2FA code %s (offline mode: no SMS sent, not a second factor)",
                            public["offline_code"])
            else:
                log.info("2FA code sent via %s to %s", mode, public.get("sent_to", "the auditor"))
            return JSONResponse(out)

    def verify_code(state: _State, code: str, finding_ids: list[str]) -> None:
        ch = state.challenge
        if ch is None or state.consumed or ch.get("mode") != mode:
            raise ApiError(403, "otp_missing", "No active code; request a new one.")
        if clock() >= ch["expires_epoch"]:
            raise ApiError(403, "otp_expired", "The code has expired; request a new one.")
        if state.attempts >= otp_max_attempts:
            raise ApiError(403, "otp_attempts_exhausted", "Too many wrong codes; request a new one.")
        if ch.get("finding_ids") is not None and sorted(ch["finding_ids"]) != sorted(finding_ids):
            raise ApiError(403, "otp_batch_mismatch", "This code was issued for a different batch of findings.")
        cid = ch["challenge_id"]
        store.append({"type": "otp_attempt", "challenge_id": cid, "at": _iso(clock())})
        if re.fullmatch(rf"\d{{{otp_code_length}}}", code):
            try:
                result = otp_provider.check(ch, code)
            except OtpProviderError as exc:
                log.error("2FA provider failed: %s", exc)
                raise ApiError(502, "twofa_provider_error", str(exc)) from None
        else:
            result = "wrong"
        if result == "ok":
            store.append({"type": "otp_consumed", "challenge_id": cid, "at": _iso(clock())})
            return
        if result == "expired":
            store.append({"type": "otp_consumed", "challenge_id": cid, "at": _iso(clock())})
            raise ApiError(403, "otp_expired", "The code has expired; request a new one.")
        left = otp_max_attempts - state.attempts - 1
        raise ApiError(403, "otp_wrong", f"Wrong code; {left} attempt{'s' if left != 1 else ''} left."
                       if left > 0 else "Wrong code; no attempts left, request a new one.")

    @app.post("/accusations", status_code=202)
    def post_accusations(body: AccuseBody) -> JSONResponse:
        with lock:
            snap = snapshot()
            state = _State(store.read())
            batch = [check_eligible(snap, state, fid) for fid in body.finding_ids]
            if body.otp_code is None:
                if mode != "offline":
                    raise ApiError(403, "otp_required", "A one-time code is required.")
                verified = False
            else:
                verify_code(state, body.otp_code, body.finding_ids)
                verified = True
            batch_id = "B-" + secrets.token_hex(6)
            store.append({"type": "accusation_authorized", "batch_id": batch_id,
                          "finding_ids": body.finding_ids,
                          "fingerprints": {f.finding_id: fingerprint(f) for f in batch},
                          "profile": snap.profile, "twofa_mode": mode, "twofa_verified": verified,
                          "challenge_id": state.challenge["challenge_id"] if verified and state.challenge else None,
                          "at": _iso(clock())})
            log.info("batch %s authorized (not sent): %s", batch_id, ", ".join(body.finding_ids))
            return JSONResponse({
                "batch_id": batch_id, "status": "authorized", "twofa_mode": mode, "twofa_verified": verified,
                "accusations": [{"finding_id": f.finding_id, "status": "authorized", "accusation_id": None,
                                 "http_status": None, "practice_result": None} for f in batch],
            }, status_code=202)

    @app.delete("/accusations/{accusation_id}", status_code=202)
    def delete_accusation(accusation_id: str) -> JSONResponse:
        with lock:
            snap = snapshot()
            if snap.profile != "final":
                raise ApiError(409, "practice_no_withdrawal", "Practice accusations cannot be withdrawn.")
            acc = next((a for a in snap.accusations if a.accusation_id == accusation_id), None)
            if acc is None:
                raise ApiError(404, "not_found", f"No accusation {accusation_id}.")
            if acc.status != "sent":
                raise ApiError(409, "not_sent", f"Accusation {accusation_id} is {acc.status}, not sent.")
            if accusation_id in _State(store.read()).withdrawals:
                raise ApiError(409, "already_requested", f"Withdrawal of {accusation_id} was already requested.")
            store.append({"type": "withdrawal_requested", "accusation_id": accusation_id,
                          "finding_id": acc.finding_id, "at": _iso(clock())})
            log.info("withdrawal requested (not sent): %s", accusation_id)
            return JSONResponse({"accusation_id": accusation_id, "finding_id": acc.finding_id,
                                 "status": "withdrawal_requested"}, status_code=202)

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m auditclue.api", description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_OUT_DIR,
                        help="directory with snapshot.json and run.jsonl (default: out/)")
    parser.add_argument("--records-dir", type=Path, help="records root with index.csv (default: RUN_DIR/records)")
    parser.add_argument("--documents-dir", type=Path, help="cached documents (default: RUN_DIR/documents)")
    parser.add_argument("--dataset", choices=("practice", "final"),
                        help="take records and documents from data/<dataset>/ unless given explicitly")
    parser.add_argument("--approvals-file", type=Path, help="default: RUN_DIR/approvals.jsonl")
    parser.add_argument("--twofa", choices=("offline", "vonage"),
                        help="2FA mode (default: AUDIT_CLUE_TWOFA, else offline); vonage sends real SMS")
    parser.add_argument("--cors-origin", action="append", help="allowed frontend origin (repeatable; "
                        f"default: {', '.join(DEFAULT_CORS_ORIGINS)})")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    records, documents = args.records_dir, args.documents_dir
    if args.dataset:
        base = case_dir(args.dataset)
        records = records or base / "records"
        documents = documents or base / "documents"
    run_dir = args.run_dir if args.run_dir.is_absolute() else Path.cwd() / args.run_dir
    app = create_app(run_dir, records, documents, load_settings(REPO_ROOT / ".env"), twofa_mode=args.twofa,
                     approvals_path=args.approvals_file,
                     cors_origins=tuple(args.cors_origin) if args.cors_origin else DEFAULT_CORS_ORIGINS)

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
