"""PBC gateway: the only code allowed to call the metered document API.

Every served request costs one unit per transaction ID, and asking again is charged again, so
the gateway keeps an append-only log in `data/<dataset>/state/pbc.jsonl` (one line per served
request) and never sends an ID that the log already holds.

Crash safety: before each POST, the intent (IDs + Idempotency-Key) is appended and fsynced to
`state/pbc.pending.jsonl`. An intent stays open until its log line is durably written or the
API definitively rejected it (a free 4xx). Open intents count as spent against the cap and are
replayed with the same key and body before anything new is sent; the API answers a same-key,
same-body replay for free. A log line is written before its documents are downloaded;
downloads are free, so missing files are re-fetched lazily from their `download_path`.

`request()` holds an exclusive `flock` on the log and re-reads the state after acquiring it, so
two processes never send the same ID.
"""

import fcntl
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx

from auditclue.config import Settings, case_dir
from auditclue.models import Document

MAX_IDS_PER_REQUEST = 100
MAX_ATTEMPTS = 5
MAX_RETRY_SLEEP = 60.0
RETRY_STATUSES = {429, 500, 502, 503, 504}
DOWNLOAD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
KEY_IN_FRAGMENT = re.compile(r'"idempotency_key":\s*"([^"]+)"')


class PbcError(RuntimeError):
    """The API refused or failed a call, or the local state forbids sending."""


class UnitCapExceeded(PbcError):
    """Sending these IDs would take the dataset's total units over the cap."""


class FinalNotAllowed(PbcError):
    """A call to dataset `final` without `allow_final=True`."""


class UnknownTransaction(PbcError):
    """The API does not know one or more of the requested transaction IDs."""

    def __init__(self, entry_ids: list[str], message: str):
        super().__init__(f"unknown transaction ID(s) {', '.join(entry_ids)}: {message}")
        self.entry_ids = entry_ids


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[/\\\x00-\x1f]", "_", name).lstrip(".")
    return cleaned or "document"


def _read_jsonl(path: Path) -> tuple[list[tuple[int, dict]], list[tuple[int, str]], bool]:
    """Return (parsed lines, unparseable lines, whether the file ends in an unterminated line)."""
    if not path.exists():
        return [], [], False
    text = path.read_text(encoding="utf-8")
    good, bad = [], []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            good.append((number, json.loads(line)))
        except json.JSONDecodeError:
            bad.append((number, line))
    return good, bad, bool(text) and not text.endswith("\n")


def _server_total(usage: object) -> int | None:
    """`transaction_units` from a Usage object if it is a non-negative int (not bool), else None."""
    total = usage.get("transaction_units") if isinstance(usage, dict) else None
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        return total
    return None


def _append_line(path: Path, record: dict) -> None:
    """Append one JSON line and fsync it, first terminating any torn (unterminated) tail."""
    with path.open("a+", encoding="utf-8") as handle:
        handle.seek(0, os.SEEK_END)
        prefix = ""
        if handle.tell() > 0:
            handle.seek(handle.tell() - 1)
            if handle.read(1) != "\n":
                prefix = "\n"
        handle.write(prefix + json.dumps(record) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


class PbcGateway:
    """Cached, capped, crash-safe access to `/api/<dataset>/pbc`.

    `unit_cap` is a lifetime ceiling for the dataset: a request is refused when the units in the
    log, plus open intents (plus, in a dry run, the IDs this instance would send), plus the new
    IDs would exceed it.
    """

    def __init__(
        self,
        dataset: str,
        settings: Settings,
        *,
        unit_cap: int,
        dry_run: bool = False,
        allow_final: bool = False,
        transport: httpx.BaseTransport | None = None,
    ):
        self.dataset = dataset
        self.unit_cap = unit_cap
        self.dry_run = dry_run
        self.allow_final = allow_final
        self.would_send: list[str] = []  # IDs a dry run would have requested
        self.would_replay: list[str] = []  # IDs of open intents a real run would replay first
        self.would_block: dict[str, str] = {}  # dry run: new ID -> refused pending intent blocking it
        self._ambiguous: set[str] = set()  # keys with an attempt whose outcome is unknown
        self._settings = settings
        self._transport = transport
        self._client: httpx.Client | None = None
        root = case_dir(dataset)
        self._log_path = root / "state" / "pbc.jsonl"
        self._pending_path = root / "state" / "pbc.pending.jsonl"
        self._documents_dir = root / "documents"
        self._download_prefix = f"/api/{dataset}/documents/"
        self._load()

    # --- state -------------------------------------------------------------------------------

    def _load(self) -> None:
        """(Re-)read the log and pending intents; work out which intents are open and whether any
        unparseable log line makes it unsafe to send."""
        good, bad, torn_tail = _read_jsonl(self._log_path)
        self._log = [entry for _, entry in good]
        logged_keys = {entry.get("idempotency_key") for entry in self._log}

        intents: dict[str, list[str]] = {}
        resolved: set[str] = set()
        blocked: dict[str, str] = {}
        torn_lines: dict[int, str] = {}
        for _, record in _read_jsonl(self._pending_path)[0]:  # a torn pending line was never acted on
            op = record.get("op")
            if op == "intent":
                intents[record["key"]] = record["entry_ids"]
            elif op == "resolved":
                resolved.add(record["key"])
            elif op == "torn":
                torn_lines[record["line"]] = record["key"]
            elif op == "blocked":
                blocked[record["key"]] = record.get("reason", "")
        self._open = {k: ids for k, ids in intents.items() if k not in resolved and k not in logged_keys}
        self._blocked = {k: reason for k, reason in blocked.items() if k in self._open}
        self._ambiguous |= set(self._open)  # an intent found open on disk may have been served

        self._problem: str | None = None
        self._torn_tail: tuple[int, str] | None = None
        last_line = bad[-1][0] if bad else None
        for number, fragment in bad:
            if number in torn_lines:
                key = torn_lines[number]
                if key in logged_keys or key in self._open or key in resolved:
                    continue
            elif torn_tail and number == last_line:
                key = self._key_for_fragment(fragment)
                if key is not None:
                    self._torn_tail = (number, key)
                    continue
            self._problem = (
                f"{self._log_path} line {number} is not valid JSON and no pending intent explains it; "
                "refusing to send until it is inspected"
            )

    def _key_for_fragment(self, fragment: str) -> str | None:
        """The open intent a torn log line belongs to, or None if it cannot be reconciled."""
        match = KEY_IN_FRAGMENT.search(fragment)
        if match:
            return match.group(1) if match.group(1) in self._open else None
        return next(iter(self._open)) if len(self._open) == 1 else None

    def _repair_torn_tail(self) -> None:
        """Terminate a torn last log line (keeping the fragment) and record which intent it was."""
        if self._torn_tail is None:
            return
        number, key = self._torn_tail
        _append_line(self._pending_path, {"op": "torn", "line": number, "key": key})  # record first
        self._terminate_log_tail()
        self._torn_tail = None

    def _terminate_log_tail(self) -> None:
        with self._log_path.open("a", encoding="utf-8") as handle:
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                self._load()
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _append_log(self, entry: dict) -> None:
        _append_line(self._log_path, entry)
        self._log.append(entry)

    def _record_intent(self, key: str, entry_ids: list[str]) -> None:
        at = datetime.now(UTC).isoformat(timespec="seconds")
        _append_line(self._pending_path, {"op": "intent", "key": key, "entry_ids": list(entry_ids), "at": at})
        self._open[key] = list(entry_ids)

    def _resolve(self, key: str, outcome: str) -> None:
        _append_line(self._pending_path, {"op": "resolved", "key": key, "outcome": outcome})
        self._open.pop(key, None)

    def _stuck_hint(self, key: str, entry_ids: list[str]) -> str:
        return (
            f"pending intent {key} for {', '.join(entry_ids)} (in {self._pending_path}) stays open and blocks "
            "new requests for this dataset; it is replayed with the same key on the next run. If the API keeps "
            "refusing it, check whether it was charged and close it with: "
            f"uv run python -m auditclue.run pbc-resolve {self.dataset} {key}"
            + (" --allow-final" if self.dataset == "final" else "")
        )

    def log(self) -> list[dict]:
        return [json.loads(json.dumps(entry)) for entry in self._log]

    def units_used(self) -> int:
        return sum(entry["units"] for entry in self._log)

    def _entry_index(self) -> dict[str, list[int]] | None:
        """Task 45: entry ID -> positions (in log order) of the log lines that list it; None when some line's
        `entry_ids` is not a plain list of strings (then callers scan the log as before).

        Cache invalidation: the index covers `self._log` as it was at a given (list identity, length). `_load`
        (every re-read of the file, which `request` and `_locked` do under the flock before deciding anything)
        replaces the list, and `_append_log` appends to it; either changes the key, so the next call rebuilds. An
        append by another process is seen exactly when the list itself sees it: at the next `_load`, as before."""
        key = (id(self._log), len(self._log))
        if getattr(self, "_index_key", None) != key or getattr(self, "_index_log", None) is not self._log:
            index: dict[str, list[int]] | None = {}
            for position, entry in enumerate(self._log):
                ids = entry.get("entry_ids") if type(entry) is dict else None
                if type(ids) is not list or any(type(e) is not str for e in ids):
                    index = None
                    break
                for e in dict.fromkeys(ids):
                    index.setdefault(e, []).append(position)
            self._index, self._index_key, self._index_log = index, key, self._log
        return self._index

    def held(self, entry_id: str) -> bool:
        index = self._entry_index() if type(entry_id) is str else None
        if index is not None:
            return entry_id in index
        return any(entry_id in entry["entry_ids"] for entry in self._log)

    def documents_for(self, entry_id: str) -> list[Document]:
        """Documents held for `entry_id`, downloading (free) any file that is missing locally."""
        documents: dict[str, Document] = {}
        index = self._entry_index() if type(entry_id) is str else None
        lines = [self._log[i] for i in index.get(entry_id, [])] if index is not None else self._log
        for entry in lines:
            if entry_id not in entry["entry_ids"]:
                continue
            for raw in entry["documents"]:
                if raw["document_id"] not in documents:
                    documents[raw["document_id"]] = self._materialise(raw, entry["entry_ids"])
        return list(documents.values())

    def _materialise(self, raw: dict, entry_ids: list[str]) -> Document:
        path = self._documents_dir / f"{_safe_name(raw['document_id'])}__{_safe_name(raw['filename'])}"
        sha256 = raw.get("sha256")
        if not path.exists() and not self.dry_run:
            sha256 = self._download(raw["download_path"], path, sha256)
        elif sha256 is None and path.exists():
            sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        return Document(
            document_id=raw["document_id"],
            filename=raw["filename"],
            content_type=raw["content_type"],
            entry_ids=list(entry_ids),
            path=path,
            sha256=sha256,
        )

    # --- requests ----------------------------------------------------------------------------

    def request(self, entry_ids: list[str], *, batch: bool = False) -> list[Document]:
        """Documents for `entry_ids`. Held IDs come from the cache; new ones are sent one per call
        (or up to 100 per call with `batch=True`, which loses the per-entry document mapping)."""
        wanted = list(dict.fromkeys(entry_ids))
        if self.dry_run:
            self._load()
            self._plan(wanted)
        else:
            with self._locked():
                self._plan(wanted, batch=batch)
        documents: dict[str, Document] = {}
        for entry_id in wanted:
            for document in self.documents_for(entry_id):
                documents.setdefault(document.document_id, document)
        return list(documents.values())

    def pending_ids(self) -> list[str]:
        """IDs of open intents (sent, or about to be, with no logged answer yet)."""
        return list(dict.fromkeys(entry_id for ids in self._open.values() for entry_id in ids))

    def replay_pending(self) -> list[str]:
        """Replay every open intent with its own key and body and send nothing new (a restart, before the step log
        decides what a crashed step bought). Returns the replayed IDs now held; a dry run sends nothing."""
        if self.dry_run:
            return []
        with self._locked():
            wanted = self.pending_ids()
            if not wanted:
                return []
            self._check_final()
            if self._problem:
                raise PbcError(self._problem)
            self._repair_torn_tail()
            for key, ids in list(self._open.items()):
                self._send(key, ids)
        return [entry_id for entry_id in wanted if self.held(entry_id)]

    def _plan(self, wanted: list[str], *, batch: bool = False) -> None:
        if self.dry_run:
            self.would_replay = list(dict.fromkeys(entry_id for ids in self._open.values() for entry_id in ids))
        new = [entry_id for entry_id in wanted if not self.held(entry_id)]
        if not new:
            return
        self._check_final()
        pending_ids = {entry_id for ids in self._open.values() for entry_id in ids}
        planned = set(self.would_send) | set(self.would_block) if self.dry_run else set()
        fresh = [entry_id for entry_id in new if entry_id not in pending_ids and entry_id not in planned]
        committed = self.units_used() + len(pending_ids) + len(planned)
        if committed + len(fresh) > self.unit_cap:
            raise UnitCapExceeded(
                f"{len(fresh)} new ID(s) would bring {self.dataset} to {committed + len(fresh)} units "
                f"(log {self.units_used()}, pending {len(pending_ids)}), over the unit cap of {self.unit_cap}; "
                "nothing was sent"
            )
        if self._problem:
            raise PbcError(self._problem)
        if self.dry_run:
            if self._blocked:
                blocker = next(iter(self._blocked))
                self.would_block.update({entry_id: blocker for entry_id in fresh})
            else:
                self.would_send.extend(fresh)
            return
        self._repair_torn_tail()
        for key, ids in list(self._open.items()):  # replay before sending anything new
            self._send(key, ids)
        fresh = [entry_id for entry_id in fresh if not self.held(entry_id)]
        size = MAX_IDS_PER_REQUEST if batch else 1
        for start in range(0, len(fresh), size):
            self._fetch(fresh[start : start + size])

    def _fetch(self, entry_ids: list[str]) -> None:
        key = str(uuid.uuid4())
        self._record_intent(key, entry_ids)
        self._send(key, entry_ids)

    def _send(self, key: str, entry_ids: list[str]) -> None:
        """POST one intent. The intent stays open unless the answer is logged or a free rejection."""
        try:
            response, retried = self._http_with_retries(
                "POST",
                f"/api/{self.dataset}/pbc",
                json={"transaction_ids": entry_ids},
                headers={"Idempotency-Key": key},
            )
        except PbcError:
            self._ambiguous.add(key)
            raise
        if retried or self._retryable(response):
            self._ambiguous.add(key)
        if response.status_code == 200:
            body = self._error(response)
            if not isinstance(body.get("documents"), list) or not isinstance(body.get("unavailable"), list):
                self._ambiguous.add(key)
                raise PbcError(f"malformed 200 from POST /api/{self.dataset}/pbc; " + self._stuck_hint(key, entry_ids))
            units = self._units(body, entry_ids)
            self._append_log(
                self._log_entry(entry_ids, key, "ready", units, body, body["documents"], body["unavailable"])
            )
            self._resolve(key, "logged")
            for raw in body["documents"]:
                self._materialise(raw, entry_ids)
            return
        error = self._error(response)
        if response.status_code == 422 and error.get("code") == "CLARIFICATION_REQUIRED":
            if error.get("reason") == "too_broad":  # definitive and free, whatever came before
                self._resolve(key, "too_broad")
                if len(entry_ids) == 1:
                    raise PbcError(f"entry {entry_ids[0]} has more than 50 documents and cannot be requested")
                middle = len(entry_ids) // 2
                self._fetch(entry_ids[:middle])
                self._fetch(entry_ids[middle:])
                return
            if error.get("reason") == "no_evidence":
                self._append_log(self._log_entry(entry_ids, key, "no_evidence", 0, error, [], []))
                self._resolve(key, "logged")
                return
        if response.status_code == 422 and error.get("code") == "UNKNOWN_TRANSACTION":
            self._resolve(key, "rejected 422 UNKNOWN_TRANSACTION")  # the stored answer for this key
            raise UnknownTransaction(entry_ids, error.get("message", ""))
        if 400 <= response.status_code < 500 and not self._retryable(response):
            if key not in self._ambiguous:  # first answer for this key: a free, definitive rejection
                self._resolve(key, f"rejected {response.status_code}")
            else:
                description = self._describe(response, error)
                _append_line(self._pending_path, {"op": "blocked", "key": key, "reason": description})
                self._blocked[key] = description
                raise PbcError(
                    f"{description}; an earlier attempt with this Idempotency-Key may have been served, so the "
                    + self._stuck_hint(key, entry_ids)
                )
        raise PbcError(self._describe(response, error))

    @staticmethod
    def _units(body: dict, entry_ids: list[str]) -> int:
        """One unit per ID at least; trust a larger integer `metered.transaction_units`."""
        metered = body.get("metered") if isinstance(body.get("metered"), dict) else {}
        reported = metered.get("transaction_units")
        if isinstance(reported, int) and not isinstance(reported, bool) and reported >= len(entry_ids):
            return reported
        return len(entry_ids)

    def server_usage(self) -> dict:
        """The team's usage for this dataset (GET /api/<dataset>/usage, a free call)."""
        response = self._http("GET", f"/api/{self.dataset}/usage")
        body = self._error(response)
        if response.status_code != 200:
            raise PbcError(self._describe(response, body))
        if _server_total(body) is None:
            raise PbcError(
                f"GET /api/{self.dataset}/usage returned transaction_units={body.get('transaction_units')!r}; "
                "expected a non-negative integer"
            )
        return body

    def last_logged_server_total(self) -> int | None:
        """The server's running total recorded with the most recent log line that carries one."""
        for entry in reversed(self._log):
            total = _server_total(entry.get("server_usage"))
            if total is not None:
                return total
        return None

    def resolve_intent(self, key: str, *, charged: bool = False) -> dict:
        """Close a stuck pending intent by hand, deciding on whether the server total moved.

        Baseline: the server total stored with the last logged request, or (if no line carries one) the
        local units total. Server now == baseline: nothing unaccounted for, so the intent was not charged;
        it may be closed without `charged`, and `charged` is refused. Server now > baseline: something
        was charged that the log does not explain; closing as not charged is refused, and `charged` logs
        the IDs as held with unknown documents and counts their units, so they are never sent again.
        Server now < baseline: the totals disagree and both are refused. While other intents are open,
        a `charged` line carries the old baseline instead of the new total, so the movement stays
        unexplained for them (conservative: never re-send a possibly charged ID)."""
        self._check_final()
        if self.dry_run:
            raise PbcError("dry run: pbc-resolve writes state; run it without --dry-run")
        with self._locked():
            if self._problem:
                raise PbcError(self._problem)
            if key not in self._open:
                raise PbcError(f"no open pending intent with key {key} in {self._pending_path}")
            entry_ids = list(self._open[key])
            self._repair_torn_tail()
            usage = self.server_usage()
            logged_total = self.last_logged_server_total()
            report = {
                "key": key,
                "entry_ids": entry_ids,
                "server_units": usage["transaction_units"],
                "logged_server_units": logged_total,
                "local_units": self.units_used(),
                "other_open_intents": len(self._open) - 1,
            }
            baseline, basis = (
                (logged_total, "the server total at the last logged request")
                if logged_total is not None
                else (report["local_units"], "the local units total (no logged request carries a server total)")
            )
            now = report["server_units"]
            totals = f"server units now {now}, baseline {baseline} ({basis})"
            if now < baseline:
                raise PbcError(f"totals disagree: {totals}; the server reports fewer units, inspect before resolving")
            if charged:
                if now == baseline:
                    raise PbcError(
                        f"nothing unaccounted for: {totals}; intent {key} for {', '.join(entry_ids)} was not "
                        "charged, so --charged is refused. Re-run without --charged"
                    )
                entry = self._log_entry(entry_ids, key, "charged_unknown_documents", len(entry_ids), {}, [], [])
                if report["other_open_intents"]:
                    # The movement cannot be attributed to this intent alone: carry the old baseline so the
                    # other open intents still see it unexplained and can never be closed as not charged.
                    entry["server_usage"] = {
                        "transaction_units": baseline,
                        "baseline_carried": True,
                        "server_units_now": now,
                    }
                else:
                    entry["server_usage"] = usage  # the new baseline
                self._append_log(entry)
                self._resolve(key, "manual charged")
                report["outcome"] = "charged: held with unknown documents"
            elif now > baseline:
                others = report["other_open_intents"]
                raise PbcError(
                    f"{totals}: {now - baseline} unit(s) charged that the log does not explain; intent {key} for "
                    f"{', '.join(entry_ids)} may have been charged"
                    + (f" (or one of {others} other open intent(s))" if others else "")
                    + ". Re-run with --charged to mark its IDs held with unknown documents and count the units"
                )
            else:
                self._resolve(key, "manual")
                report["outcome"] = "resolved: not charged"
            return report

    def _log_entry(
        self, entry_ids: list[str], key: str, status: str, units: int, body: dict, documents: list, unavailable: list
    ) -> dict:
        return {
            "idempotency_key": key,
            "entry_ids": list(entry_ids),
            "status": status,
            "units": units,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "dataset": self.dataset,
            "dataset_version": body.get("dataset_version"),
            "request_id": body.get("request_id"),
            "server_usage": body.get("usage"),
            "unavailable": unavailable,
            "documents": documents,
        }

    def _download(self, download_path: str, path: Path, expected: str | None) -> str:
        name = download_path.removeprefix(self._download_prefix)
        if not download_path.startswith(self._download_prefix) or not DOWNLOAD_NAME.fullmatch(name) or ".." in name:
            raise PbcError(f"refusing download_path {download_path!r}: not under {self._download_prefix}")
        response = self._http("GET", download_path)
        if response.status_code != 200:
            raise PbcError(self._describe(response, self._error(response)))
        content = response.content
        actual = hashlib.sha256(content).hexdigest()
        for claimed in (response.headers.get("X-Content-SHA256"), expected):
            if claimed and claimed.lower() != actual:
                raise PbcError(f"checksum mismatch for {download_path}: expected {claimed}, got {actual}")
        partial = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
        partial.write_bytes(content)
        os.replace(partial, path)
        return actual

    # --- transport ---------------------------------------------------------------------------

    def _check_final(self) -> None:
        if self.dataset == "final" and not self.allow_final:
            raise FinalNotAllowed("calls to dataset 'final' require allow_final=True")

    def _http(self, method: str, path: str, **kwargs) -> httpx.Response:
        return self._http_with_retries(method, path, **kwargs)[0]

    def _http_with_retries(self, method: str, path: str, **kwargs) -> tuple[httpx.Response, bool]:
        """One logical call, retried (same headers, so same Idempotency-Key) on transport errors,
        timeouts, 5xx, 429 and retryable 409. Also returns whether any earlier attempt was retried."""
        self._check_final()
        if self.dry_run:
            raise PbcError("dry run: no HTTP calls are made")
        if self._client is None:
            self._client = httpx.Client(
                base_url=self._settings.base_url,
                transport=self._transport,
                headers={"Authorization": f"Bearer {self._settings.token}"},
                timeout=60.0,
            )
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.request(method, path, **kwargs)
            except httpx.TransportError as exc:
                if attempt == MAX_ATTEMPTS:
                    raise PbcError(f"{method} {path} failed after {attempt} attempts: {type(exc).__name__}") from None
                time.sleep(min(2**attempt, MAX_RETRY_SLEEP))
                continue
            if not self._retryable(response) or attempt == MAX_ATTEMPTS:
                return response, attempt > 1
            time.sleep(self._retry_after(response, attempt))
        raise AssertionError("unreachable")

    def _retryable(self, response: httpx.Response) -> bool:
        if response.status_code in RETRY_STATUSES:
            return True
        if response.status_code == 409:
            return "Retry-After" in response.headers or self._error(response).get("retryable") is True
        return False

    @staticmethod
    def _retry_after(response: httpx.Response, attempt: int) -> float:
        try:
            seconds = max(0.0, float(response.headers["Retry-After"]))
        except (KeyError, ValueError):
            seconds = float(2**attempt)
        return min(seconds, MAX_RETRY_SLEEP)

    @staticmethod
    def _error(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _describe(response: httpx.Response, error: dict) -> str:
        parts = [f"HTTP {response.status_code} from {response.request.method} {response.request.url.path}"]
        for field in ("code", "reason", "message", "request_id"):
            if error.get(field):
                parts.append(f"{field}={error[field]}")
        return " ".join(parts)
