"""Task 56: the running loop serves the day: sends, withdrawals, promotions and operator commands between batches.

The loop process holds the embedded database for its whole life, and every other pipeline command first rebuilds
for minutes at 1M lines. With `run --serve` the prepared investigation stays in memory after the loop stops buying
and, between batches and on every poll while idle (POLL_SECONDS), `Serve.tick()` processes in this order:

a. withdrawal requests the API server recorded (`accuse.execute_withdrawal_requests`, final only, existing rules);
b. with `--send-approved`: every ready (or standing-promoted) finding whose payload, rebuilt from memory by
   `run.ready_payloads` exactly as `accuse --send` builds it, has a server authorisation that `accuse.check_send`
   accepts is sent once with `accuse.send` (which re-reads the approvals under the file lock and checks again);
c. promotions and revocations in the approvals file: a change rebuilds the payloads and exports;
d. the operator inbox `data/<dataset>/state/inbox.jsonl` (`python -m auditclue.run tell ...`, which never opens the
   database): request ENTRY, stop-buying, resume-buying, export, unpause KEY. Each line is processed once (the byte
   offset after it is stored in inbox.offset after it is done) and acknowledged in steps.jsonl (type "inbox").

After anything changed state, the run directory is exported again (with the read-only views `write_views` writes:
out/<dataset>/cases.txt, payloads.json, plan.txt). A send is announced in state/serve.jsonl before the POST and closed
after it; an announcement left open by a crash becomes an unknown outcome in accusations.jsonl on the next start, so
the person stays blocked until GET /accuse settles it (or `accuse --mark-not-sent` after checking by hand).
"""

import contextlib
import io
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from auditclue.config import case_dir

INBOX = "inbox.jsonl"
INBOX_OFFSET = "inbox.offset"
SERVE_LOG = "serve.jsonl"
POLL_SECONDS = 5.0
RECONCILE_SECONDS = 30.0  # GET /accuse for an unknown outcome at most this often
WITHDRAW_RETRY_SECONDS = 60.0  # a failed withdrawal is tried again at most this often (or when the file changes)
COMMANDS = ("request", "stop-buying", "resume-buying", "export", "unpause", "resend", "note", "ack")
NOTE_MAX = 500  # task 64: an operator note is one line
LOOP_FILE = "loop.json"  # where the running loop exports (for the held-database message)
ENTRY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
DB_HELD = re.compile(r"EmbeddedServer|Failed to create connection|Cannot lock file|Another server instance",
                     re.IGNORECASE)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def db_held(exc: BaseException) -> bool:
    """The embedded database is held by another process (the running loop)."""
    return bool(DB_HELD.search(f"{type(exc).__name__}: {exc}"))


def held_message(dataset: str) -> str:
    out = f"out/{dataset}"
    try:  # the running loop records where it exports (`run --export-dir`)
        out = json.loads((case_dir(dataset) / "state" / LOOP_FILE).read_text(encoding="utf-8")).get("export_dir") or out
    except (OSError, ValueError, AttributeError):
        pass
    return (f"the loop holds the database; read {out}/cases.txt (payloads.json, plan.txt) or use "
            f"`uv run python -m auditclue.run tell {dataset} ...`")


def write_loop_file(inv) -> None:
    _atomic_write(Path(inv.state_dir) / LOOP_FILE, json.dumps(
        {"pid": os.getpid(), "export_dir": str(inv.export_dir) if inv.export_dir else None, "at": _now()}) + "\n")


# ---------------------------------------------------------------- the operator inbox


def inbox_path(dataset: str) -> Path:
    return case_dir(dataset) / "state" / INBOX


def tell(dataset: str, command: str, **fields) -> dict:
    """Append one operator command to the inbox (never opens the database). Returns the line written."""
    if command not in COMMANDS:
        raise ValueError(f"unknown command {command!r}; one of {', '.join(COMMANDS)}")
    if command == "request" and not ENTRY_ID.fullmatch(str(fields.get("entry_id") or "")):
        raise ValueError(f"not an entry id: {fields.get('entry_id')!r}")
    if command == "resend" and not str(fields.get("person") or "").strip():
        raise ValueError("resend needs the person id")
    if command == "unpause" and not str(fields.get("key") or "").strip():
        raise ValueError("unpause needs the finder or tier key the breaker named")
    if command == "note":  # task 64: what the operator (the agent) is doing and why, for the run log and the board
        text = " ".join(str(fields.get("text") or "").split())
        if not text or len(text) > NOTE_MAX:
            raise ValueError(f"a note is one line of 1-{NOTE_MAX} characters")
        fields["text"] = text
    if command == "ack" and not re.fullmatch(r"A-[0-9a-f]{10}", str(fields.get("alert_id") or "")):
        raise ValueError(f"not an alert id: {fields.get('alert_id')!r} (A- and 10 hex digits, from `status`)")
    for name in ("unit_cap", "sweep_budget"):
        if fields.get(name) is not None and int(fields[name]) < 0:
            raise ValueError(f"{name} must not be negative")
    row = {"id": uuid.uuid4().hex[:12], "at": _now(), "command": command,
           **{k: v for k, v in fields.items() if v is not None}}
    path = inbox_path(dataset)
    with path.open("ab") as handle:
        torn = handle.tell() > 0 and _last_byte(path) != b"\n"  # a torn line stays alone; this one starts fresh
        handle.write((b"\n" if torn else b"") + (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
    return row


def _last_byte(path: Path) -> bytes:
    with path.open("rb") as handle:
        handle.seek(-1, os.SEEK_END)
        return handle.read(1)


class Inbox:
    """Complete lines after the stored byte offset; `commit` stores the offset after a processed line."""

    def __init__(self, state_dir: Path):
        self.path, self.offset_path = Path(state_dir) / INBOX, Path(state_dir) / INBOX_OFFSET

    def offset(self) -> int:
        try:
            return max(0, int(self.offset_path.read_text(encoding="utf-8").strip() or 0))
        except (OSError, ValueError):
            return 0

    def pending(self) -> list[tuple[int, dict | None, str]]:
        """(offset after the line, parsed row or None, raw text) for every complete line not processed yet."""
        if not self.path.exists():
            return []
        start = self.offset()
        if start > self.path.stat().st_size:  # an offset from another copy of the file: read it all again
            start = 0  # (lines already done are skipped by their id, `Serve.process_inbox`)
        with self.path.open("rb") as handle:
            handle.seek(start)
            data = handle.read()
        out, pos = [], start
        for raw in data.split(b"\n")[:-1]:  # the last piece has no newline yet (or is empty)
            pos += len(raw) + 1
            text = raw.decode("utf-8", errors="replace")
            try:
                row = json.loads(text)
            except ValueError:
                row = None
            out.append((pos, row if isinstance(row, dict) else None, text))
        return out

    def commit(self, offset: int) -> None:
        _atomic_write(self.offset_path, f"{offset}\n")


# ---------------------------------------------------------------- read-only views for reviewers


def _promotions_for_views(inv) -> dict:
    from auditclue import accuse, api

    if inv.export_dir is None:
        return {}
    try:
        run_id = json.loads((Path(inv.export_dir) / "snapshot.json").read_text(encoding="utf-8")).get("run_id")
        from auditclue.adapter import approvals_file

        path = approvals_file(inv, Path(inv.export_dir)) if getattr(inv, "approvals_path", None) \
            else api.default_approvals_path(Path(inv.export_dir))
        return accuse.load_promotions(path, run_id) if run_id else {}
    except (OSError, ValueError, accuse.ApprovalsDamaged):
        return {}


def write_views(inv, out_dir: Path | None = None, *, promotions: dict | None = None, built=None,
                state: dict | None = None) -> None:
    """out/<dataset>/cases.txt (what `cases` prints), payloads.json (what `accuse` previews; not an approval file) and
    plan.txt (the next planned batch with its justifications), each written atomically. A failure is a note."""
    from auditclue import accuse
    from auditclue import run as cli
    from auditclue.selector import plan

    out_dir = Path(out_dir or inv.export_dir)
    try:
        cases = sorted(inv.cases, key=lambda c: (c.status != "ready", c.person_id, c.hypothesis_id))
        lines = [f"# {inv.dataset}: cases as `cases {inv.dataset}` prints them, written {_now()} by the running loop"]
        lines += [line for case in cases for line in cli._case_lines(case)]
        lines.append(f"{len(cases)} cases")
        _atomic_write(out_dir / "cases.txt", "\n".join(lines) + "\n")

        if built is None:
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                built = cli.ready_payloads(inv, promotions=promotions if promotions is not None
                                           else _promotions_for_views(inv))
            notes = [n for n in printed.getvalue().splitlines() if n.strip()]
        else:
            notes = []
        records = [accuse.preview_record(c[0], p, c[1:]) for c, p in built]
        view = {"note": "a view for reviewers, written by the running loop; not an approval file (approve in the UI)",
                "written_at": _now(), "dataset": inv.dataset, "notes": notes, "payloads": records}
        _atomic_write(out_dir / "payloads.json", json.dumps(view, indent=1, ensure_ascii=False) + "\n")

        signals = inv.signals()
        chosen = plan(inv.leads, inv.cases, inv._held(), inv.batch, strategy=inv.strategy, seed=inv.seed,
                      held_kinds=inv.held_kinds(), person_entries=inv.person_entries, parked=dict(inv.parked),
                      signals=signals, batch_size=inv.batch, probe=inv.probe and inv.probe_due())
        text = [f"# {inv.dataset}: the next planned batch ({inv.batch}), written {_now()} by the running loop",
                f"# units {inv.gateway.units_used()} of cap {inv.gateway.unit_cap}; sweep budget {inv.sweep_budget} "
                f"({inv.sweep_used} used)" + (f"; {state.get('buying')}" if state else "")]
        if inv.stop_reason:
            text.append(f"# stopped: {inv.stop_reason}")
        for why in sorted(signals.paused.values()):
            text.append(f"# {why}")
        for i, choice in enumerate(chosen, start=1):
            tier = f"{choice.tier} " if choice.tier else ""
            text.append(f"{i:2}. {tier}{choice.entry_id} score {choice.score:.3f}: {choice.reason}")
            text += cli._justification_lines(choice)
        if not chosen:
            text.append("(no entry has a reason to be bought)")
        _atomic_write(out_dir / "plan.txt", "\n".join(text) + "\n")
    except Exception as exc:  # noqa: BLE001 - a view is never a reason to lose a batch
        inv.notes.append(f"views not written: {type(exc).__name__}: {str(exc)[:200]}")
        print(f"views not written: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)


# ---------------------------------------------------------------- serving


class Serve:
    """The loop that does the day's other work itself (module docstring). `send_approved` is the operator's decision
    at start; every send still rests on a server authorisation of the exact payload (and the checks of
    `accuse.check_send`)."""

    def __init__(self, inv, *, approvals_path: Path | None = None, run_id: str | None = None,
                 send_approved: bool = False, allow_final: bool = False, confirm: bool = False,
                 accept_offline_approval: bool = False, buying: bool = True, max_steps: int | None = None,
                 poll: float = POLL_SECONDS, transport=None, clock=time.monotonic, sleep=time.sleep, out=print):
        self.inv, self.dataset = inv, inv.dataset
        self.approvals_path = Path(approvals_path) if approvals_path is not None else None
        self.run_id_given = run_id
        self.send_approved, self.allow_final, self.confirm = send_approved, allow_final, confirm
        self.accept_offline_approval = accept_offline_approval
        self.buying, self.max_steps, self.poll = buying, max_steps, poll
        self.transport, self.clock, self.sleep, self.out = transport, clock, sleep, out
        self.inbox = Inbox(inv.state_dir)
        self.log_path = Path(inv.state_dir) / SERVE_LOG
        self._approvals_sig = None
        self._authored_sig = "unread"  # task 78: the authored-findings file's (mtime, size) as last read
        self.promotions: dict = {}
        self._built = None
        self._built_for = None  # (inv.cases object, promotions key) the payloads were built for
        self._said: set = set()  # messages printed once
        self._attempted: set = set()  # (person, fingerprint, approval row) sent or refused at send time
        self._withdrawals_seen: set = set()
        self._withdraw_failed_at: float | None = None
        self._reconciled_at: float | None = None
        self._dirty = False
        self._posted: set[str] = set()  # fingerprints POSTed by this process: never a second time (last defence)
        self._posted_by: dict[str, str] = {}  # fingerprint -> person (only `tell resend` releases one)
        self._resume_pending = False
        self._settings_sig = None
        self.settings_error = ""
        self.on_state = None  # task 64: the heartbeat's set(phase, **fields)
        self._acked = {r.get("inbox_id") for r in inv._log_lines() if r.get("type") == "inbox" and r.get("inbox_id")}

    # ------------------------------------------------------------ helpers

    def _state(self, phase: str | None = None, **fields) -> None:
        if self.on_state is not None:
            try:
                self.on_state(phase, **fields)
            except Exception:  # noqa: BLE001 - a heartbeat is never a reason to stop serving
                pass

    def say(self, text: str, *, once: object = None) -> None:
        if once is not None:
            if once in self._said:
                return
            self._said.add(once)
        self.out(text)

    def run_id(self) -> str | None:
        if self.run_id_given:
            return self.run_id_given
        places = [Path(self.inv.export_dir) / "snapshot.json"] if getattr(self.inv, "export_dir", None) else []
        if self.approvals_path is not None:
            places.append(self.approvals_path.with_name("snapshot.json"))
        for place in places:
            try:
                value = json.loads(place.read_text(encoding="utf-8")).get("run_id")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(value, str) and value:
                return value
        return None

    def source(self):
        from auditclue import accuse

        return accuse.ApprovalSource(approvals_path=self.approvals_path, run_id=self.run_id())

    def _log(self, row: dict) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), **row}, ensure_ascii=False) + "\n")

    def _ack(self, row: dict) -> None:
        self.inv._append_line({"type": "inbox", "at": _now(), **row})

    def _approvals_signature(self):
        if self.approvals_path is None or not self.approvals_path.exists():
            return None
        stat = self.approvals_path.stat()
        return (stat.st_size, stat.st_mtime_ns, self.run_id())  # a run id appearing later is a change too

    def state_line(self) -> str:
        return "buying" if self.buying else "not buying (tell resume-buying)"

    # ------------------------------------------------------------ crash recovery

    def recover(self) -> list[dict]:
        """Task 56 review: every send logs a `pending` row in accusations.jsonl (fsynced) before its POST
        (`accuse._post`), so a kill during the POST leaves an unknown outcome that EVERY sender (this loop or
        `accuse --send`) refuses until GET /accuse settles it. Here: close the announcements in serve.jsonl and say
        which people are blocked."""
        from auditclue import accuse

        rows = accuse.read_records(self.log_path)
        closed = {r.get("intent") for r in rows if r.get("type") == "send_done"}
        for intent in (r for r in rows if r.get("type") == "send_intent" and r.get("id") not in closed):
            self._log({"type": "send_done", "intent": intent.get("id"), "recovered": True})
        open_ = accuse.unresolved_unknowns(self.dataset)
        for r in open_:
            self.say(f"# unknown outcome of an earlier send to {(r.get('payload') or {}).get('name')} "
                     f"({r.get('person_id')}, attempt {r.get('attempt_id')}): blocked until GET /accuse lists it or "
                     "`accuse --mark-not-sent` after checking by hand")
        return open_

    # ------------------------------------------------------------ a. withdrawals

    def withdrawals(self, approvals_changed: bool) -> bool:
        from auditclue import accuse

        if self.dataset != "final" or self.approvals_path is None or not self.approvals_path.exists() \
                or self.inv.dry_run:
            return False
        if not (self.allow_final and self.confirm):
            self.say("# withdrawal requests are not executed by this loop: it needs --allow-final --confirm",
                     once="withdraw-flags")
            return False
        due = approvals_changed or (self._withdraw_failed_at is not None
                                    and self.clock() - self._withdraw_failed_at >= WITHDRAW_RETRY_SECONDS)
        if not due:
            return False
        try:
            with self.source().locked():  # never a half-written row of the API server
                results = accuse.execute_withdrawal_requests(self.dataset, self.inv.settings, self.approvals_path,
                                                             allow_final=True, confirm=True, transport=self.transport)
        except accuse.ApprovalsDamaged as exc:
            self.say(f"# refusing every withdrawal and send: the approvals file is damaged ({exc})",
                     once=("damaged", str(exc)))
            return False
        changed = False
        self._withdraw_failed_at = None
        for r in results:
            key = (r["accusation_id"], r["requested_at"], r["status"])
            if r["status"] == "failed":
                self._withdraw_failed_at = self.clock()
            if key in self._withdrawals_seen:
                continue
            self._withdrawals_seen.add(key)
            changed |= r["status"] in ("withdrawn", "already_withdrawn")  # the export shows it withdrawn
            self.say(f"# withdrawal requested at {r['requested_at']} for {r['accusation_id']} ({r['finding_id']}): "
                     f"{r['status'].replace('_', ' ')}" + (f": {r['message']}" if r.get("message") else ""))
        return changed

    # ------------------------------------------------------------ b. sends

    def payloads(self) -> list:
        """The ready (and standing-promoted) payloads, rebuilt only when the cases or the promotions changed."""
        from auditclue import run as cli

        key = (self.inv.cases, tuple(sorted((k, v.row, v.case_fingerprint) for k, v in self.promotions.items())))
        if self._built is None or self._built_for is None or self._built_for[0] is not key[0] \
                or self._built_for[1] != key[1]:
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self._built = cli.ready_payloads(self.inv, promotions=self.promotions)
            for line in printed.getvalue().splitlines():
                if line.strip():
                    self.say(line, once=("payload-note", line))
            self._built_for = key
        return self._built

    def sends(self) -> bool:
        from auditclue import accuse

        if not self.send_approved or self.inv.dry_run:
            return False
        if self.settings_error:
            self.say(f"# refusing every send: {self.settings_error}", once=("settings", self.settings_error))
            return False
        run_id = self.run_id()
        if run_id is None or self.approvals_path is None:
            self.say("# sending waits for the run's snapshot.json next to the approvals file", once="no-run-id")
            return False
        source = self.source()
        try:
            with source.locked():  # the API server appends under an exclusive lock: never read half a row
                approvals = source.load()
        except accuse.ApprovalsDamaged as exc:
            self.say(f"# refusing every send: the approvals file is damaged ({exc})", once=("damaged", str(exc)))
            return False
        if not approvals:
            return False
        changed = False
        for cases, payload in self.payloads():
            case, also = cases[0], cases[1:]
            approval = accuse.approved_for(payload, case, also, approvals)
            if approval is None:
                stale = [a for a in approvals if a.finding_id == f"F-{case.person_id}"]
                standing = [r for r in accuse.accusations(self.dataset) if accuse._same_person(r, case, payload)]
                if stale and standing:  # already accused: a new approval alone never sends (review L7)
                    self.say(f"# {payload['name']} ({case.person_id}) is accused "
                             f"({standing[-1]['response'].get('accusation_id')}); the text changed since. Keep it, or "
                             "on final Withdraw in the UI and approve the new text", once=("accused-stale", case.person_id,
                                                                                         stale[-1].row))
                elif stale:
                    self.say(f"# not sent: {payload['name']} ({case.person_id}): the authorisation in the approvals "
                             "file is for an earlier text; the current one differs (approve it again in the UI)",
                             once=("stale", case.person_id, stale[-1].row, stale[-1].fingerprint))
                continue
            key = (case.person_id, approval.fingerprint, approval.row)
            if key in self._attempted:
                continue
            if approval.fingerprint in self._posted:
                self.say(f"# not sent: {payload['name']} ({case.person_id}): this exact text was already sent by this "
                         "loop; sending it again needs a restart", once=("posted", key))
                continue
            try:
                accuse.check_send(self.dataset, payload, case, also=also, approvals=approvals,
                                  allow_final=self.allow_final, confirm=self.confirm,
                                  accept_offline_approval=self.accept_offline_approval, promotions=self.promotions)
            except accuse.AccuseRefused as exc:
                self.say(f"# not sent: {exc}", once=("refused", key, str(exc)))
                continue
            changed |= self._send(cases, payload, approval, source, key)
        return changed

    def _send(self, cases, payload, approval, source, key) -> bool:
        from auditclue import accuse

        case, also = cases[0], cases[1:]
        intent = {"type": "send_intent", "id": uuid.uuid4().hex[:12], "person_id": case.person_id,
                  "name": payload["name"], "hypothesis_ids": [c.hypothesis_id for c in cases],
                  "fingerprint": approval.fingerprint, "approval_row": approval.row, "payload": payload}
        self.say(f"# SENDING {payload['name']} (employee {payload.get('employee_id')}, {case.person_id}): "
                 f"{len(payload['transaction_ids'])} entries, {len(payload['document_ids'])} documents, "
                 f"{len(payload.get('reasoning') or '')} characters, authorisation {approval.finding_id} "
                 f"({'offline' if approval.offline else 'second factor'}), fingerprint {approval.fingerprint[:12]}; "
                 f"waiting up to {accuse.ACCUSE_TIMEOUT:g} s for the organisers (nothing else runs meanwhile)")
        self._log(intent)
        self._state(f"sending {payload['name']}")
        self._attempted.add(key)
        self._posted.add(approval.fingerprint)
        self._posted_by[approval.fingerprint] = case.person_id
        outcome = "refused"
        try:
            response = accuse.send(self.dataset, payload, self.inv.settings, case=case, also=also, approvals=source,
                                   allow_final=self.allow_final, confirm=self.confirm,
                                   accept_offline_approval=self.accept_offline_approval, transport=self.transport)
            outcome = "recorded"
            self.say("# response: " + json.dumps(response, ensure_ascii=False))
        except accuse.AccuseRefused as exc:
            self.say(f"# not sent: {exc}")
            self._posted.discard(approval.fingerprint)  # refused before any POST
        except accuse.AccuseError as exc:
            outcome = "error"
            self.say(f"# not sent: {exc}")
            if any(accuse._same_person(r, case, payload) for r in accuse.unresolved_unknowns(self.dataset)):
                self._attempted.discard(key)  # blocked by check_send until GET /accuse or mark-not-sent settles it
        self._log({"type": "send_done", "intent": intent["id"], "outcome": outcome})
        return outcome != "refused"

    def reconcile(self) -> bool:
        """Unknown outcomes are settled against GET /accuse every RECONCILE_SECONDS, whether or not anything is
        approved (an export follows a settled one, so the UI shows the accusation and can withdraw it)."""
        from auditclue import accuse

        if self.inv.dry_run or not accuse.unresolved_unknowns(self.dataset):
            return False
        if self._reconciled_at is not None and self.clock() - self._reconciled_at < RECONCILE_SECONDS:
            return False
        self._reconciled_at = self.clock()
        settled = accuse.reconcile(self.dataset, self.inv.settings, transport=self.transport,
                                   allow_final=self.allow_final)
        for row in settled:
            if row.get("response"):
                self.say(f"# unknown outcome settled by GET /accuse: {row.get('person_id')} stands as "
                         f"{row['response'].get('accusation_id')}" + (f": {row['response'].get('message')}"
                                                                      if row.get("other_text") else ""))
            else:
                self.say(f"# unknown outcome settled by GET /accuse for {row.get('person_id')}: {row.get('message')}")
        return bool(settled)

    def check_settings(self) -> None:
        """The ingest summary changed (accept-setting, a re-ingest): the overrides of this process must still match;
        if not, every send stops (the payloads would differ from what reviewers approved elsewhere)."""
        from auditclue import ingest

        path = case_dir(self.dataset) / "state" / ingest.SUMMARY_FILE
        sig = path.stat().st_mtime_ns if path.exists() else None
        if sig == self._settings_sig:
            return
        self._settings_sig = sig
        try:
            ingest.check_settings(self.dataset)
            self.settings_error = ""
        except ingest.SettingsChanged as exc:
            self.settings_error = str(exc)
            self.say(f"# {exc}")

    # ------------------------------------------------------------ c. promotions

    def promotions_changed(self) -> bool:
        from auditclue import accuse

        if self.approvals_path is None:
            fresh = {}
        else:
            run_id = self.run_id()
            try:
                with self.source().locked():
                    fresh = accuse.load_promotions(self.approvals_path, run_id) if run_id else {}
            except accuse.ApprovalsDamaged:
                self._approvals_sig = None  # read again next tick, never latch a damaged state
                return False
        before = {k: (v.row, v.case_fingerprint) for k, v in self.promotions.items()}
        after = {k: (v.row, v.case_fingerprint) for k, v in fresh.items()}
        self.promotions = fresh
        if before == after:
            return False
        self.say(f"# promotions changed: {len(after)} standing; rebuilding payloads and exporting")
        return True

    def authored_changed(self) -> bool:
        """Task 78: a row appended to authored_findings.jsonl rebuilds the payloads and exports (no restart)."""
        from auditclue import authored

        sig = authored.signature(self.inv.state_dir)
        before, self._authored_sig = self._authored_sig, sig
        if before == "unread" or before == sig:  # the first read is the state the loop started with
            return False
        self._built = None
        try:
            n = len(authored.standing(Path(self.inv.state_dir) / authored.FILE_NAME))
        except (OSError, ValueError):
            n = "?"
        self.say(f"# authored findings changed: {n} standing; rebuilding payloads and exporting")
        return True

    # ------------------------------------------------------------ d. the inbox

    def process_inbox(self) -> bool:
        changed = False
        for offset, row, text in self.inbox.pending():
            if row is not None and row.get("id") and row.get("id") in self._acked:
                self.inbox.commit(offset)  # done before (an offset read from another copy of the file)
                continue
            try:
                result = self._command(row) if row is not None else "ignored: not one JSON object"
            except Exception as exc:  # noqa: BLE001 - a PBC 401/429/5xx or a bad field: report it, keep serving
                result = f"failed: {type(exc).__name__}: {str(exc)[:300]}"
            if row is not None and row.get("id"):
                self._acked.add(row["id"])
            changed |= result.startswith(("bought", "exported", "requested", "noted", "acknowledged"))
            self._ack({"line_end": offset, "command": (row or {}).get("command"), "inbox_id": (row or {}).get("id"),
                       "result": result})
            self.inbox.commit(offset)
            self.say(f"# inbox {(row or {}).get('command') or text[:60]!r}: {result}")
        return changed

    def _command(self, row: dict) -> str:
        command = row.get("command")
        inv = self.inv
        if command == "stop-buying":
            self.buying = False
            return "buying stops after the current batch; the loop keeps serving"
        if command == "resume-buying":
            if row.get("unit_cap") is not None:
                inv.gateway.unit_cap = int(row["unit_cap"])
                inv._auto_rest()
            if row.get("sweep_budget") is not None:
                inv.sweep_budget = max(0, int(row["sweep_budget"]))
            inv.stop_reason = ""  # a unit-cap or dry stop is over: the next run starts fresh
            self.buying = self._resume_pending = True
            return f"buying resumes (unit cap {inv.gateway.unit_cap}, sweep budget {inv.sweep_budget})"
        if command == "export":
            self._dirty = True
            return "exported"
        if command == "unpause":
            inv.unpause(str(row.get("key")))
            return f"unpaused {row.get('key')}"
        if command == "resend":
            return self._resend(str(row.get("person") or ""))
        if command == "note":  # task 64: in the run log and on the board after the export
            self._dirty = True
            return f"noted: {str(row.get('text') or '')[:120]}"
        if command == "ack":
            self._dirty = True
            return f"acknowledged {row.get('alert_id')}"
        if command == "request":
            return self._request(str(row.get("entry_id") or ""), str(row.get("reason") or "operator request"),
                                 row.get("unit_cap"))
        return f"ignored: unknown command {command!r}"

    def _resend(self, person: str) -> str:
        """After `accuse --mark-not-sent` (checked by hand: it never arrived), let this loop send the person's text
        again (it never posts one text twice on its own)."""
        from auditclue import accuse

        if any(r.get("person_id") == person for r in accuse.unresolved_unknowns(self.dataset)):
            return f"refused: {person} still has an unknown outcome (accuse --mark-not-sent first, after checking)"
        if any(r.get("person_id") == person for r in accuse.accusations(self.dataset)):
            return f"refused: {person} has a standing accusation"
        released = [fp for fp, pid in self._posted_by.items() if pid == person]
        for fp in released:
            self._posted.discard(fp)
            self._posted_by.pop(fp, None)
        self._attempted = {k for k in self._attempted if k[0] != person}
        return (f"{person} may be sent again on its current authorisation ({len(released)} text(s) released); the "
                "send is printed as # SENDING")

    def _request(self, entry: str, reason: str, unit_cap) -> str:
        inv = self.inv
        if not ENTRY_ID.fullmatch(entry):
            return f"refused: not an entry id {entry!r}"
        if entry in inv.refused:
            return f"refused: the API refused {entry} before ({inv.refused[entry]})"
        if inv.gateway.held(entry) and entry not in inv._missing:  # review L3: never a second step for it
            docs = len(inv.gateway.documents_for(entry))
            return f"already held: {entry} ({docs} documents on disk), answered from the PBC log; nothing requested"
        cap, stop = inv.gateway.unit_cap, inv.stop_reason
        if unit_cap is not None:
            inv.gateway.unit_cap = max(cap, int(unit_cap))
        used_cap = inv.gateway.unit_cap
        start = time.perf_counter()
        try:
            result = inv.manual_step(entry, reason)
        except Exception:
            inv.stop_reason = stop
            raise
        finally:
            inv.gateway.unit_cap = cap
        if result is None:
            why = inv.stop_reason
            inv.stop_reason = stop
            return f"refused: {why or 'not requested'}"
        inv.stop_reason = stop
        seconds = time.perf_counter() - start
        problem = result.problems.get(entry)
        docs = len(result.documents)
        if problem:
            return f"requested {entry}: {problem} ({docs} documents, units {result.units_used}, {seconds:.1f}s)"
        return (f"bought {entry}: {docs} documents, {result.new_facts} new facts, {len(result.status_changes)} status "
                f"changes, units {result.units_used} of cap {used_cap}" + (f" (raised from {cap} for this request)"
                                                                            if used_cap != cap else "")
                + f", {seconds:.1f}s")

    # ------------------------------------------------------------ the tick and the loop

    def tick(self) -> bool:
        """One pass of a-d, then an export when anything changed. True when it exported."""
        sig = self._approvals_signature()
        approvals_changed = sig != self._approvals_sig
        self._approvals_sig = sig
        self.check_settings()
        changed = self.withdrawals(approvals_changed)
        promoted = self.promotions_changed() if approvals_changed else False
        promoted |= self.authored_changed()
        changed |= self.reconcile()
        changed |= self.sends()
        changed |= promoted
        changed |= self.process_inbox()
        changed |= self._dirty
        self._dirty = False
        if changed:
            self.inv.export()
        return changed

    def serve(self, *, max_polls: int | None = None, on_step=None) -> None:
        """Buy while buying (`Investigation.run`, the inbox and the senders between batches), then poll until Ctrl-C
        (KeyboardInterrupt propagates: every finished step, inbox line and send is logged)."""
        self.recover()
        self.tick()
        if not self.buying:
            self.say(f"# serving, not buying (poll {self.poll:g}s): `tell {self.dataset} resume-buying` buys; Ctrl-C "
                     "ends it")
        polls = 0
        while True:
            if self.buying:
                def between(result):
                    if on_step is not None:
                        on_step(result)
                    self.tick()

                self._resume_pending = False
                self._state(None, buying=True, reason="")
                self.inv.run(max_steps=self.max_steps, on_step=between, should_stop=lambda: not self.buying)
                if self._resume_pending and self.buying:  # resume-buying arrived during that run: honour it
                    self.inv.stop_reason = ""
                    continue
                self.buying = False
                self._state("idle (not buying)", buying=False, reason=self.inv.stop_reason or "nothing to buy")
                self.say(f"# loop stopped buying: {self.inv.stop_reason or 'nothing to buy'}; serving (poll "
                         f"{self.poll:g}s). `tell {self.dataset} resume-buying` buys again; Ctrl-C ends it")
                if not self.tick() and self.inv.after_export is not None:
                    self.inv.after_export()  # plan.txt says the loop is not buying now
                continue
            if max_polls is not None and polls >= max_polls:
                return
            self._state("idle (not buying)", buying=False)
            self.sleep(self.poll)
            polls += 1
            self.tick()
