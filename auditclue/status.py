"""Task 64: what the running loop is doing, from files only (never the database), and the loop's heartbeat.

`collect(dataset)` reads the state files the pipeline writes (loop.json, steps.jsonl, pbc.jsonl, serve.jsonl,
accusations.jsonl, the approvals file, the inbox, ingest_summary.json / ingest_stop.json, the reader's document
cache) and the exported run directory (snapshot.json, payloads.json, cases.txt, plan.txt). It works while the loop
holds the embedded database, so an operator (or the agent operating the tool) can poll it at any time:

    uv run python -m auditclue.run status <dataset> [--json]

`Heartbeat` is started by `run` (and `run --serve`): a daemon thread rewrites state/loop.json every
HEARTBEAT_SECONDS with the process id, the command line, the current phase (preparing, buying batch N, reading,
rebuilding, exporting, sending, idle, stopped) and since when. `loop.alive` is true only when that process exists and
its last tick is younger than STALE_SECONDS. Task 71: between STALE_SECONDS and LOST_SECONDS with the process still
there the phase reads `busy` (a long rebuild can starve the ticking thread; a phase change also writes the tick from
the loop's own thread); `lost` only when the process is gone or the tick is older than LOST_SECONDS.

Task 71, cost: the board polls GET /operator every 5 s. The expensive inputs (the reader's document cache, the
snapshot, the jsonl logs) are kept per process and keyed on the (inode, size, mtime_ns) of the files and directories
they are read from; a key whose mtime is under a second old is never stored (a second write in the same filesystem
timestamp tick could keep the same key), so a status is never older than its files. An unchanged call costs a few
stat() calls for these parts.
"""

import copy
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from auditclue.config import case_dir

LOOP_FILE = "loop.json"
HEARTBEAT_SECONDS = 10.0
STALE_SECONDS = 60.0  # a later tick with the process alive: `busy` (task 71)
LOST_SECONDS = 300.0  # a later tick, or no process: `lost` (urgent alert)
MAIN_SECONDS = 120.0  # the main thread's last write (`main_at`) older than this, the ticker alive: `busy` (task 71)
NOTE_MAX = 500


def _now_iso(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, UTC).isoformat(timespec="seconds")


def _epoch(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- the per-process cache (task 71)

_CACHE: dict[tuple, tuple] = {}
_CACHE_LOCK = threading.Lock()
RACY_NS = 1_000_000_000  # an input changed within the last second is never trusted as a key


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _stamp(path: Path) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _memo(name: tuple, paths: list[Path], compute):
    """compute() once per change of the stamps of `paths` (files or directories)."""
    stamps = tuple(_stamp(p) for p in paths)
    with _CACHE_LOCK:
        hit = _CACHE.get(name)
    if hit is not None and hit[0] == stamps:
        return hit[1]
    value = compute()
    now_ns = time.time_ns()
    if all(s is None or now_ns - s[2] > RACY_NS for s in stamps):
        with _CACHE_LOCK:
            _CACHE[name] = (stamps, value)
    else:
        with _CACHE_LOCK:
            _CACHE.pop(name, None)
    return value


def _jsonl_cached(path: Path) -> list[dict]:
    return _memo(("jsonl", str(path)), [path], lambda: _jsonl(path))


def _json_cached(path: Path):
    return _memo(("json", str(path)), [path], lambda: _json(path))


def _later_iso(a: str, b: str) -> bool:
    """`a` is a later moment than `b` (as accuse._later; False when either does not parse)."""
    x, y = _epoch(a), _epoch(b)
    return x is not None and y is not None and x > y


def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ---------------------------------------------------------------- the heartbeat (written by the loop)


class Heartbeat:
    """state/loop.json, rewritten every `interval` seconds by a daemon thread and on every phase change."""

    def __init__(self, inv, *, argv: list[str] | None = None, interval: float = HEARTBEAT_SECONDS, clock=time.time):
        state_dir = getattr(inv, "state_dir", None)  # a stand-in investigation without one writes nothing
        self.path = Path(state_dir) / LOOP_FILE if state_dir is not None else None
        self.inv, self.interval, self.clock = inv, interval, clock
        self.lock = threading.Lock()
        now = clock()
        self.data = {"pid": os.getpid(), "dataset": getattr(inv, "dataset", None), "started": _now_iso(now),
                     "argv": [a for a in (argv if argv is not None else sys.argv[1:])],
                     "export_dir": str(inv.export_dir) if getattr(inv, "export_dir", None) else None,
                     "approvals": str(inv.approvals_path) if getattr(inv, "approvals_path", None) else None,
                     "phase": "preparing", "phase_since": _now_iso(now), "reason": "", "buying": True,
                     "serving": False, "batch": getattr(inv, "batch", None), "main_at": _now_iso(now)}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def set(self, phase: str | None = None, **fields) -> None:
        with self.lock:
            if phase is not None and phase != self.data.get("phase"):
                self.data["phase"], self.data["phase_since"] = phase, _now_iso(self.clock())
            self.data.update(fields)
            self.data["main_at"] = _now_iso(self.clock())  # task 71: only the loop's own thread calls set()
        self.beat()

    def beat(self) -> None:
        with self.lock:
            inv = self.inv
            gateway = getattr(inv, "gateway", None)
            self.data.update({"tick_at": _now_iso(self.clock()), "at": _now_iso(self.clock()),
                              "unit_cap": getattr(gateway, "unit_cap", None),
                              "stop_reason": getattr(inv, "stop_reason", "") or "",
                              "approvals": str(inv.approvals_path) if getattr(inv, "approvals_path", None)
                              else self.data.get("approvals")})
            text = json.dumps(self.data, ensure_ascii=False) + "\n"
            if self.path is None:
                return
            try:
                _atomic_write(self.path, text)
            except OSError:
                pass

    def start(self) -> "Heartbeat":
        self.beat()

        def run():
            while not self._stop.wait(self.interval):
                self.beat()

        self._thread = threading.Thread(target=run, name="auditclue-heartbeat", daemon=True)
        self._thread.start()
        return self

    def stop(self, reason: str = "") -> None:
        self._stop.set()
        self.set("stopped", reason=reason, buying=False)


# ---------------------------------------------------------------- reading the state


def _tier_of(step: dict) -> dict[str, str]:
    return {c.get("entry_id"): c.get("tier") or "-" for c in step.get("choices") or [] if c.get("entry_id")}


def _units(state_dir: Path, steps: list[dict], loop: dict, snapshot: dict | None) -> dict:
    rows = _jsonl_cached(state_dir / "pbc.jsonl")
    local = sum(int(r.get("units") or 0) for r in rows)
    server = None
    running = 0
    for r in rows:
        running += int(r.get("units") or 0)
        usage = r.get("server_usage") if isinstance(r.get("server_usage"), dict) else None
        if usage and usage.get("transaction_units") is not None:
            server = {"transaction_units": int(usage["transaction_units"]), "local_at_that_time": running,
                      "at": r.get("at"), "matches": int(usage["transaction_units"]) == running}
    per_tier: Counter = Counter()
    for s in steps:
        if s.get("type", "step") != "step":
            continue
        tiers = _tier_of(s)
        for e in s.get("requested") or []:
            per_tier[tiers.get(e) or "-"] += 1
    cap = loop.get("unit_cap")
    if cap is None:
        cap = next((s.get("unit_cap") for s in reversed(steps) if s.get("unit_cap") is not None), None)
    if cap is None and snapshot:
        cap = (snapshot.get("budget") or {}).get("cap")
    floor = (snapshot or {}).get("budget", {}).get("floor") if snapshot else None
    return {"local": local, "cap": cap, "left": (cap - local) if isinstance(cap, int) else None,
            "per_tier": dict(sorted(per_tier.items())), "server": server, "to_find": floor}


def _efficiency(steps: list[dict], state_dir: Path, dataset: str) -> dict:
    tiers: dict[str, dict] = {}
    seconds = []

    def row(t):
        return tiers.setdefault(t or "-", {"units": 0, "productive": 0, "dry": 0, "pending": 0, "ready": 0,
                                           "strong": 0, "cleared": 0, "contradictions": 0})

    for s in steps:
        if s.get("type", "step") != "step" or not s.get("requested"):
            continue
        tier = _tier_of(s)
        for e in s.get("requested") or []:
            row(tier.get(e))["units"] += 1
        for u in s.get("unit_outcomes") or []:
            key = {True: "productive", False: "dry", None: "pending"}[u.get("productive")]
            row(tier.get(u.get("entry_id")))[key] += 1
        hyp_tier = {h: c.get("tier") for c in s.get("choices") or [] for h in c.get("hypothesis_ids") or
                    [c.get("hypothesis_id")] if c.get("entry_id") in (s.get("requested") or [])}
        first = next(iter(hyp_tier.values()), None)
        for ch in s.get("status_changes") or []:
            to = {"ready": "ready", "strong_candidate": "strong", "cleared": "cleared"}.get(ch.get("to"))
            if to:
                row(hyp_tier.get(ch.get("hypothesis_id"), first))[to] += 1
        for m in s.get("mismatches_added") or []:
            hit = next((tier[e] for e in m.get("entry_ids") or [] if e in tier), first)
            row(hit)["contradictions"] += 1
        t = s.get("timing") or {}
        if t:
            seconds.append(round(sum(float(v) for v in t.values() if isinstance(v, (int, float))), 1))
    docs = copy.deepcopy(_memo(("documents", str(state_dir)), [state_dir / "pbc.jsonl", state_dir / "pbc.pending.jsonl",
                                                              state_dir / "facts", state_dir.parent / "documents"],
                               lambda: _documents(dataset)))
    total = sum(v["units"] for v in tiers.values())
    ready = sum(v["ready"] for v in tiers.values())
    return {"tiers": dict(sorted(tiers.items())), "units": total, "ready": ready,
            "units_per_ready": round(total / ready, 1) if ready else None,
            "batches": len(seconds), "seconds_per_batch": round(sum(seconds) / len(seconds), 1) if seconds else None,
            "last_batch_seconds": seconds[-1] if seconds else None, "documents": docs}


def _documents(dataset: str) -> dict:
    """The reader's document cache by state (every cache file read: the expensive part of a status)."""
    docs = {"read": 0, "pending": 0, "unreadable": 0, "unread": 0, "llm_calls": 0, "llm_failures": 0,
            "without_parser": {}, "unreadable_list": []}
    try:
        from auditclue.reader import document_states, doc_kind

        states = document_states(dataset)
        for name, items in states.items():
            key = {"parsed": "read", "reconciled": "read", "llm_pending": "pending"}.get(name, name)
            docs[key] = docs.get(key, 0) + len(items)
            for doc, cached in items:
                docs["llm_calls"] += len(cached.get("llm_steps") or [])
                docs["llm_failures"] += 1 if cached.get("llm_error") else 0
                if cached.get("read_without_parser"):
                    kind = doc_kind(doc.filename)
                    docs["without_parser"][kind] = docs["without_parser"].get(kind, 0) + 1
                if name == "unreadable":
                    docs["unreadable_list"].append({"filename": doc.filename,
                                                    "reason": str(cached.get("llm_unreadable"))[:200]})
    except Exception as exc:  # noqa: BLE001 - the reader's cache is optional for a status
        docs["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return docs


CASE_LINE = re.compile(r"^(?P<name>.+?) \((?P<pid>[^,()]+), (?P<title>[^)]*)\) \| (?P<scheme>\S+) (?P<subject>.*?) "
                       r"(?P<hyp>H-\S+) \| (?P<status>\S+)$")


def _cases_view(path: Path) -> list[dict]:
    """The case headers of out/<dataset>/cases.txt (written by the running loop) with their open counters and gaps."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = CASE_LINE.match(line)
        if m:
            out.append({"person": m["name"], "person_id": m["pid"], "title": m["title"], "scheme": m["scheme"],
                        "subject": m["subject"], "hypothesis_id": m["hyp"], "status": m["status"], "notes": []})
        elif out and line.startswith("    ") and ("(open)" in line or line.strip().startswith(("gap:", "review:"))):
            out[-1]["notes"].append(line.strip()[:240])
    return out


def _approvals(path: Path | None, run_id: str | None) -> tuple[object | None, str | None]:
    if path is None or not Path(path).exists() or not run_id:
        return None, None
    try:
        from auditclue import api

        rows, bad = api.ApprovalStore(Path(path)).read()
        if bad is not None:
            return None, f"approvals file damaged at line {bad}"
        return api._State(rows, run_id), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {str(exc)[:160]}"


def _scale(sev: dict | None) -> str:
    if not sev:
        return ""
    return str(sev.get("sentence") or "")[:200]


def collect(dataset: str, *, export_dir: Path | None = None, snapshot: dict | None = None, now: float | None = None,
            sync_alerts: bool = True) -> dict:
    """The status of the dataset's run from files only (module docstring). `snapshot`: use this snapshot dict instead
    of reading snapshot.json (the export passes the one it is writing). `sync_alerts`: raise and resolve alerts."""
    now = time.time() if now is None else now
    state_dir = case_dir(dataset) / "state"
    loop = _json(state_dir / LOOP_FILE) or {}
    out_dir = Path(export_dir or loop.get("export_dir") or Path("out") / dataset)
    if snapshot is None:
        snapshot = _json_cached(out_dir / "snapshot.json")
    steps = _jsonl_cached(state_dir / "steps.jsonl")
    tick = _epoch(loop.get("tick_at") or loop.get("at"))
    age = now - tick if tick is not None else None
    alive = (bool(loop) and loop.get("phase") != "stopped" and pid_alive(loop.get("pid")) and age is not None
             and age < LOST_SECONDS)
    main = _epoch(loop.get("main_at"))
    main_age = now - main if main is not None else None
    last_step = next((s for s in reversed(steps) if s.get("type", "step") == "step"), None)
    last_stop = next((s for s in reversed(steps) if s.get("type") == "stop"), None)
    phase = loop.get("phase") if loop else "not started"
    last_phase = phase
    if loop and not alive and phase != "stopped":
        phase = "lost"
    elif loop and phase != "stopped" and (age >= STALE_SECONDS or (main_age is not None and main_age > MAIN_SECONDS)):
        phase = "busy"  # the process is there, its ticking thread late or its main thread silent: no alert
    since = _epoch(loop.get("phase_since"))
    status = {"dataset": dataset, "at": _now_iso(now), "export_dir": str(out_dir),
              "loop": {"alive": alive, "pid": loop.get("pid"), "phase": phase, "since": loop.get("phase_since"),
                       "started": loop.get("started"), "last_tick": loop.get("tick_at") or loop.get("at"),
                       "tick_age_seconds": round(now - tick, 1) if tick is not None else None,
                       "stale_after_seconds": STALE_SECONDS, "lost_after_seconds": LOST_SECONDS,
                       "last_phase": last_phase,
                       "last_phase_age_seconds": round(now - since, 1) if since is not None else None,
                       "main_age_seconds": round(main_age, 1) if main_age is not None else None,
                       "main_after_seconds": MAIN_SECONDS,
                       "serving": bool(loop.get("serving")),
                       "argv": loop.get("argv") or [], "batch": loop.get("batch"),
                       "step": last_step.get("step") if last_step else None,
                       "last_batch_timing": (last_step or {}).get("timing") or {},
                       "reason": loop.get("reason") or ""}}
    status["units"] = _units(state_dir, steps, loop, snapshot)
    stop_reason = loop.get("stop_reason") or ""
    buying_on = bool(alive and loop.get("buying"))
    if not stop_reason and not buying_on:  # task 71: after `tell resume-buying` the old stop line is history
        stop_reason = (last_stop or {}).get("reason") or ""
    status["buying"] = {"on": buying_on, "stop_reason": stop_reason, "paused": loop.get("paused") or {}}

    # cases: the snapshot (findings, candidates) and the loop's cases.txt view (every status, held reasons)
    view = _memo(("cases", str(out_dir)), [out_dir / "cases.txt"], lambda: _cases_view(out_dir / "cases.txt"))
    nodes = {n.get("person_id"): n for n in (snapshot or {}).get("nodes") or [] if n.get("kind") == "person"}
    hyps = {h.get("hypothesis_id"): h for h in (snapshot or {}).get("hypotheses") or []}

    def who(pid, hid, sev=None, **extra):
        node = nodes.get(pid) or {}
        return {"person": node.get("label") or pid, "person_id": pid, "employee_no": node.get("employee_no"),
                "title": node.get("title"), "hypothesis_id": hid, "scheme": (hyps.get(hid) or {}).get("scheme"),
                "amount": (sev or {}).get("documented_amount"), "entries": len((sev or {}).get("documented_entries")
                                                                                or []),
                "scale": _scale(sev), **extra}

    findings = (snapshot or {}).get("findings") or []
    candidates = (snapshot or {}).get("candidates") or []
    run_id = (snapshot or {}).get("run_id")
    approvals_path = Path(loop["approvals"]) if loop.get("approvals") else out_dir / "approvals.jsonl"
    state, approvals_error = _approvals(approvals_path, run_id)
    payloads = (_json_cached(out_dir / "payloads.json") or {}).get("payloads") or []
    current = {f"F-{p.get('person_id')}": p.get("fingerprint") for p in payloads if p.get("person_id")}
    try:
        from auditclue import accuse

        standing = accuse.accusations(dataset)
        withdrawn = accuse.withdrawn_accusations(dataset)
        unknown = accuse.unresolved_unknowns(dataset)
    except Exception:  # noqa: BLE001
        standing, withdrawn, unknown = [], [], []
    sent_people = {r.get("person_id") for r in standing}
    withdrawn_at: dict = {}  # task 71: per person, the latest withdrawal (rows before it no longer count)
    for r in withdrawn:
        pid_, at_ = r.get("person_id"), str(r.get("withdrawn_at") or "")
        if pid_ not in sent_people and (pid_ not in withdrawn_at or _later_iso(at_, withdrawn_at[pid_])):
            withdrawn_at[pid_] = at_
    unknown_people = {r.get("person_id") for r in unknown}
    review = {k: [] for k in ("to_review", "approved_not_authorised", "authorised_waiting", "stale", "send_blocked",
                              "sent", "withdrawn", "withdrawal_requested", "rejected")}
    requested = set(getattr(state, "withdrawals", {}) or {}) if state is not None else set()
    for f in findings:
        fid, pid = f.get("finding_id"), f.get("person_id")
        item = who(pid, f.get("hypothesis_id"), f.get("severity"), finding_id=fid, promoted=bool(f.get("promoted")))
        acc = next((r for r in standing if r.get("person_id") == pid), None)
        if acc is not None and (acc.get("response") or {}).get("accusation_id") in requested:
            review["withdrawal_requested"].append(item)
        elif acc is not None:
            review["sent"].append({**item, "accusation_id": (acc.get("response") or {}).get("accusation_id"),
                                   "sent_at": acc.get("at")})
        elif pid in unknown_people or f.get("send_blocked"):
            review["send_blocked"].append({**item, "why": (f.get("send_blocked") or {}).get("reason")
                                           or "an earlier send's outcome is unknown"})
        else:
            # the accusations log first (sent / unknown above, withdrawn here), then the approvals file: after a
            # withdrawal only a review or authorisation recorded later counts (the sender's rule, accuse.check_send)
            auth = state.auth.get(fid) if state is not None else None
            rev = state.reviews.get(fid) if state is not None else None
            if pid in withdrawn_at:
                since = withdrawn_at[pid]
                auth = auth if auth is not None and _later_iso(str(auth.at), since) else None
                rev = rev if rev is not None and _later_iso(str(rev.at), since) else None
            fp = current.get(fid)
            if pid in withdrawn_at and auth is None and rev is None:
                review["withdrawn"].append(item)
            elif auth is not None:
                key = "authorised_waiting" if fp is None or auth.fingerprints.get(fid) == fp else "stale"
                review[key].append({**item, "why": "authorised for an earlier text" if key == "stale" else ""})
            elif f.get("authorization_stale"):
                review["stale"].append({**item, "why": f["authorization_stale"].get("reason")})
            elif rev is not None and rev.decision == "approved":
                key = "approved_not_authorised" if fp is None or rev.fingerprint == fp else "stale"
                review[key].append({**item, "why": "approved an earlier text" if key == "stale" else ""})
            elif rev is not None and rev.decision == "rejected":
                review["rejected"].append(item)
            else:
                review["to_review"].append(item)
    status["review"] = {**review, "approvals_error": approvals_error}
    strong = [who(c.get("person_id"), c.get("hypothesis_id"), c.get("severity"), promotable=c.get("promotable"),
                  promoted=bool(c.get("promoted")) or bool(state and (c.get("hypothesis_id"), c.get("person_id"))
                                                           in state.promotions),
                  missing=c.get("missing_elements") or [], accomplice_of=(c.get("accomplice_of") or {}).get(
                      "person_id")) for c in candidates]
    held = [{"person": v["person"], "person_id": v["person_id"], "hypothesis_id": v["hypothesis_id"],
             "scheme": v["scheme"], "why": (v["notes"] or ["held"])[0]} for v in view if v["status"] == "held"]
    status["cases"] = {"counts": dict(sorted(Counter(v["status"] for v in view).items())),
                       "ready": [i for k in ("to_review", "approved_not_authorised", "authorised_waiting", "stale",
                                             "send_blocked", "rejected") for i in review[k]],
                       "strong": [c for c in strong if not c["accomplice_of"]],
                       "accomplices": [c for c in strong if c["accomplice_of"]],
                       "held": held}
    status["holds"] = [{**h, "setting": "AUDIT_CLUE_REGISTER_COLUMNS",
                        "resolve": f"put AUDIT_CLUE_REGISTER_COLUMNS in .env, `uv run python -m auditclue.run "
                                   f"accept-setting {dataset} AUDIT_CLUE_REGISTER_COLUMNS`, restart the loop"}
                       for h in held if "AUDIT_CLUE_REGISTER_COLUMNS" in h["why"]]

    eff = _efficiency(steps, state_dir, dataset)
    docs = eff["documents"]
    status["reader"] = {"read": docs["read"], "pending": docs["pending"], "unreadable": docs["unreadable_list"],
                        "without_parser": docs["without_parser"], "llm_calls": docs["llm_calls"],
                        "llm_failures": docs["llm_failures"]}
    status["efficiency"] = eff

    # the inbox: pending lines and the last acknowledgements; the operator's notes
    from auditclue import serve

    acked = {r.get("inbox_id"): r for r in steps if r.get("type") == "inbox" and r.get("inbox_id")}
    inbox_rows = _jsonl(state_dir / serve.INBOX)
    status["inbox"] = {"pending": [{"id": r.get("id"), "command": r.get("command"), "at": r.get("at")}
                                   for r in inbox_rows if r.get("id") not in acked],
                       "last": [{"command": r.get("command"), "result": str(r.get("result"))[:200], "at": r.get("at")}
                                for r in [r for r in steps if r.get("type") == "inbox"][-5:]]}
    status["notes"] = [{"id": r.get("id"), "at": r.get("at"), "by": r.get("by") or "agent", "text": r.get("text")}
                       for r in inbox_rows if r.get("command") == "note"][-20:]
    status["ingest"] = {"stop": _json(state_dir / "ingest_stop.json"),
                        "settings": ((_json(state_dir / "ingest_summary.json") or {}).get("settings") or {})}
    status["plan"] = copy.deepcopy(_memo(("plan", str(out_dir)), [out_dir / "plan.txt"],
                                         lambda: read_plan(out_dir / "plan.txt")))
    status["actions"] = recent_actions(steps, state_dir, limit=15)
    if sync_alerts:
        from auditclue import alerts

        status["alerts"] = alerts.sync(dataset, alerts.evaluate(status), now=now)
    else:
        from auditclue import alerts

        status["alerts"] = alerts.open_alerts(dataset)
    return status


PLAN_LINE = re.compile(r"^\s*(?P<n>\d+)\. (?:(?P<tier>T\S+|MANUAL) )?(?P<entry>\S+) score (?P<score>[\d.]+): (?P<why>.*)$")


def read_plan(path: Path) -> list[dict]:
    """The next planned batch from out/<dataset>/plan.txt (written by the running loop after every export)."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = PLAN_LINE.match(line)
        if m:
            out.append({"entry_id": m["entry"], "tier": m["tier"] or "", "score": float(m["score"]),
                        "why": m["why"][:300]})
    return out


def recent_actions(steps: list[dict], state_dir: Path, *, limit: int = 15) -> list[dict]:
    """The last things the loop did: requests (tier and one-line reason), sends, withdrawals, inbox commands."""
    out = []
    for s in steps:
        kind = s.get("type", "step")
        if kind == "step" and s.get("requested"):
            for c in s.get("choices") or []:
                if c.get("entry_id") in s["requested"]:
                    out.append({"at": s.get("at"), "kind": "request", "tier": c.get("tier") or "",
                                "text": f"bought {c['entry_id']}: {str(c.get('reason') or '')[:160]}"})
        elif kind == "stop":
            out.append({"at": s.get("at"), "kind": "stop", "text": f"stopped buying: {s.get('reason')}"})
        elif kind == "inbox" and s.get("command") not in ("note", "ack"):
            out.append({"at": s.get("at"), "kind": "inbox", "text": f"{s.get('command')}: {str(s.get('result'))[:160]}"})
        elif kind == "unpause":
            out.append({"at": s.get("at"), "kind": "unpause", "text": f"unpaused {s.get('key')}"})
    for r in _jsonl_cached(state_dir / "serve.jsonl"):
        if r.get("type") == "send_intent":
            out.append({"at": r.get("at"), "kind": "send", "text": f"sending {r.get('name')} ({r.get('person_id')})"})
    try:
        from auditclue import accuse

        for r in accuse.read_records(state_dir / accuse.LOG_NAME):
            if r.get("withdrawn_at"):
                out.append({"at": r.get("withdrawn_at"), "kind": "withdrawal",
                            "text": f"withdrew {r.get('accusation_id')}"})
            elif isinstance(r.get("response"), dict) and r["response"].get("accusation_id"):
                out.append({"at": r.get("at"), "kind": "sent",
                            "text": f"sent {(r.get('payload') or {}).get('name') or r.get('person_id')}: "
                                    f"{r['response'].get('accusation_id')}"})
    except Exception:  # noqa: BLE001
        pass
    out.sort(key=lambda a: str(a.get("at") or ""))
    return out[-limit:][::-1]


# ---------------------------------------------------------------- the plain-text form (25 lines)


def _names(items: list[dict], n: int = 4) -> str:
    text = ", ".join(f"{i['person']} ({i.get('employee_no') or i['person_id']})" for i in items[:n])
    return text + (f" +{len(items) - n}" if len(items) > n else "")


def render(s: dict) -> str:
    loop, units, buying, review, cases = s["loop"], s["units"], s["buying"], s["review"], s["cases"]
    tiers = " ".join(f"{k} {v}" for k, v in units["per_tier"].items()) or "-"
    server = units.get("server")
    lines = [
        f"status {s['dataset']} at {s['at']}",
        f"loop: {'ALIVE' if loop['alive'] else 'NOT RUNNING'} phase {loop['phase']} since {loop['since'] or '-'}; "
        f"last tick {loop['last_tick'] or '-'} ({loop['tick_age_seconds']} s ago); pid {loop['pid'] or '-'}; "
        f"step {loop['step'] or '-'}",
        f"last batch: " + (" ".join(f"{k}={v:.0f}s" for k, v in loop["last_batch_timing"].items()) or "-"),
        f"units: {units['local']} of cap {units['cap']} (left {units['left']}); per tier {tiers}",
        f"server units: " + (f"{server['transaction_units']} at {server['at']} (local then {server['local_at_that_time']}"
                             f": {'match' if server['matches'] else 'MISMATCH'})" if server else "no /usage figure logged"),
        f"buying: {'on' if buying['on'] else 'off'}" + (f"; stopped: {buying['stop_reason']}" if buying["stop_reason"]
                                                        else "") + (f"; paused: {', '.join(buying['paused'])}"
                                                                    if buying["paused"] else ""),
        f"cases: {' '.join(f'{k} {v}' for k, v in cases['counts'].items()) or '-'}",
        f"ready to review ({len(review['to_review'])}): {_names(review['to_review'])}",
        f"approved, not authorised ({len(review['approved_not_authorised'])}): {_names(review['approved_not_authorised'])}",
        f"authorised, waiting to send ({len(review['authorised_waiting'])}): {_names(review['authorised_waiting'])}",
        f"stale approvals ({len(review['stale'])}): {_names(review['stale'])}; send blocked "
        f"({len(review['send_blocked'])}): {_names(review['send_blocked'])}",
        f"sent ({len(review['sent'])}): {_names(review['sent'])}; withdrawn {len(review['withdrawn'])}; withdrawal "
        f"requested {len(review['withdrawal_requested'])}",
        f"strong candidates ({len(cases['strong'])}): {_names(cases['strong'])}; accomplices "
        f"({len(cases['accomplices'])}): {_names(cases['accomplices'])}",
        f"held ({len(cases['held'])}): " + ("; ".join(f"{h['person']}: {h['why'][:80]}" for h in cases["held"][:3])
                                           or "-"),
        f"reader: read {s['reader']['read']}, pending {s['reader']['pending']}, unreadable "
        f"{len(s['reader']['unreadable'])}; without a parser "
        f"{' '.join(f'{k} {v}' for k, v in s['reader']['without_parser'].items()) or '-'}; gemini calls "
        f"{s['reader']['llm_calls']}, failures {s['reader']['llm_failures']}",
        f"ingest: " + (f"STOPPED on {s['ingest']['stop']['setting']} (recommended: "
                       f"{s['ingest']['stop'].get('recommended')})" if s["ingest"]["stop"] else "ok"),
        f"inbox: {len(s['inbox']['pending'])} pending; last: "
        + ("; ".join(f"{a['command']}: {a['result'][:50]}" for a in s["inbox"]["last"][-2:]) or "-"),
        f"next batch: " + (", ".join(f"{p['tier']} {p['entry_id']}" for p in s["plan"][:6]) or "-"),
    ]
    open_ = [a for a in s["alerts"] if not a.get("acked_at")]
    lines.append(f"alerts open: {len(s['alerts'])} ({sum(1 for a in s['alerts'] if a['who'] == 'human')} for a human, "
                 f"{len(open_)} not acknowledged)")
    for a in sorted(s["alerts"], key=lambda a: ({"urgent": 0, "action": 1, "info": 2}[a["level"]], a["id"]))[:5]:
        lines.append(f"  [{a['level']}] {a['id']} {a['who']}: {a['message'][:110]} -> {a['resolve'][:90]}")
    return "\n".join(lines[:25]) + "\n"


def sync_quietly(dataset: str, export_dir=None) -> None:
    """Raise and resolve the alerts after an export (the loop); a failure is printed, never raised."""
    try:
        collect(dataset, export_dir=export_dir)
    except Exception as exc:  # noqa: BLE001 - alerts are never a reason to lose a batch
        print(f"alerts not updated: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
