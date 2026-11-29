"""Task 64: one append-only alerts file per dataset, `data/<dataset>/state/alerts.jsonl` (the run directory's
snapshot mirrors the open ones as `alerts[]` and the run log as `alert` events).

An alert is everything that needs a decision or attention: who must act (`agent` or `human`), a one-line message
and the exact command or UI action that resolves it. Alerts are derived from the status (`auditclue.status.collect`)
by `evaluate`: each open condition has a stable key; `sync` raises an alert for a key that has none open and
resolves (`resolved_at`) every open alert whose condition has ended. The file only grows:

    {"type": "raise", "id", "key", "at", "level", "who", "message", "resolve", "case"}
    {"type": "resolve", "id", "at"}

`tell <dataset> ack <alert-id>` marks one as seen (an inbox line; the alert stays open while its condition holds).
Writers: the loop at every export, `status` (also the lost heartbeat), the API server's GET /operator, and ingest.
"""

import fcntl
import hashlib
import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from auditclue.config import case_dir

ALERTS = "alerts.jsonl"
LEVELS = ("urgent", "action", "info")
GEMINI_FAILURES = 3  # documents whose Gemini reading failed (or became unreadable) before an alert


def path_for(dataset: str) -> Path:
    return case_dir(dataset) / "state" / ALERTS


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")


def _rows(path: Path) -> list[dict]:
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


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / f".{path.name}.lock").open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _acks(dataset: str) -> dict[str, str]:
    from auditclue import serve

    return {str(r.get("alert_id")): str(r.get("at")) for r in _rows(case_dir(dataset) / "state" / serve.INBOX)
            if r.get("command") == "ack" and r.get("alert_id")}


def _reduce(rows: list[dict]) -> dict[str, dict]:
    alerts: dict[str, dict] = {}
    for r in rows:
        if r.get("type") == "raise" and r.get("id"):
            alerts[r["id"]] = {k: r.get(k) for k in ("id", "key", "level", "who", "message", "resolve", "case")} | {
                "raised_at": r.get("at"), "resolved_at": None}
        elif r.get("type") == "resolve" and r.get("id") in alerts:
            alerts[r["id"]]["resolved_at"] = r.get("at")
    return alerts


def all_alerts(dataset: str) -> list[dict]:
    """Every alert ever raised (open and resolved), with `acked_at` from the inbox, sorted for display."""
    acks = _acks(dataset)
    out = [a | {"acked_at": acks.get(a["id"])} for a in _reduce(_rows(path_for(dataset))).values()]
    return sorted(out, key=sort_key)


def open_alerts(dataset: str) -> list[dict]:
    return [a for a in all_alerts(dataset) if a["resolved_at"] is None]


def sort_key(a: dict):
    """Humans first, then urgent before action before info, then larger amounts, then the id (deterministic)."""
    amount = ((a.get("case") or {}).get("amount")) or 0
    return (a.get("who") != "human", LEVELS.index(a.get("level")) if a.get("level") in LEVELS else 9,
            -float(amount), str(a.get("id")))


def _alert_id(key: str, n: int) -> str:
    return "A-" + hashlib.sha256(f"{key}#{n}".encode()).hexdigest()[:10]


def sync(dataset: str, conditions: list[dict], *, now: float | None = None) -> list[dict]:
    """Raise an alert for every condition whose key has no open alert; resolve every open alert whose key is not in
    `conditions`. Returns the open alerts (sorted)."""
    now = time.time() if now is None else now
    path = path_for(dataset)
    wanted = {c["key"]: c for c in conditions}
    with _locked(path):
        rows = _rows(path)
        alerts = _reduce(rows)
        open_by_key = {a["key"]: a for a in alerts.values() if a["resolved_at"] is None}
        raised_count: dict[str, int] = {}
        for a in alerts.values():
            raised_count[a["key"]] = raised_count.get(a["key"], 0) + 1
        new = []
        for key, a in sorted(open_by_key.items()):
            if key not in wanted:
                new.append({"type": "resolve", "id": a["id"], "at": _iso(now)})
        for key, c in sorted(wanted.items()):
            if key in open_by_key:
                continue
            new.append({"type": "raise", "id": _alert_id(key, raised_count.get(key, 0) + 1), "key": key,
                        "at": _iso(now), "level": c["level"], "who": c["who"], "message": c["message"],
                        "resolve": c["resolve"], "case": c.get("case")})
        if new:
            with path.open("a", encoding="utf-8") as handle:
                for row in new:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return open_alerts(dataset)


def raise_now(dataset: str, condition: dict, *, now: float | None = None) -> None:
    """Raise one condition without resolving the others (ingest: it has no full status to compare with)."""
    now = time.time() if now is None else now
    path = path_for(dataset)
    with _locked(path):
        alerts = _reduce(_rows(path))
        if any(a["key"] == condition["key"] and a["resolved_at"] is None for a in alerts.values()):
            return
        n = sum(1 for a in alerts.values() if a["key"] == condition["key"]) + 1
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "raise", "id": _alert_id(condition["key"], n), "key": condition["key"],
                                     "at": _iso(now), **{k: condition.get(k) for k in ("level", "who", "message",
                                                                                         "resolve", "case")}},
                                    ensure_ascii=False) + "\n")


def _case(item: dict) -> dict:
    return {k: item.get(k) for k in ("finding_id", "hypothesis_id", "person_id", "person", "employee_no", "amount",
                                     "entries", "scale", "title", "scheme") if item.get(k) is not None}


def ingest_condition(dataset: str, stop: dict) -> dict:
    rec = stop.get("recommended")
    values = ", ".join(str(c.get("value")) for c in stop.get("candidates") or [])
    return {"key": f"ingest_stop:{stop.get('setting')}", "level": "urgent", "who": "agent" if rec is not None else "human",
            "message": f"ingest stopped: {stop.get('setting')} is needed ({str(stop.get('evidence'))[:160]}); "
                       f"candidates {values or '-'}" + (f"; the data recommend {rec}" if rec is not None else
                                                        "; no value is recommended"),
            "resolve": (f"put {stop.get('setting')}={rec} in .env and run `uv run python -m auditclue.run ingest "
                        f"{dataset}`" if rec is not None else
                        f"a human says which value; put {stop.get('setting')}=<value> in .env and ingest again "
                        f"(the agent quotes the answer in `tell {dataset} note`)"), "case": None}


APPROVALS_REMEDY = ("no hand edits (RUNBOOK approvals_corrupt): restart the server with `--approvals-file "
                    "out/<ds>/approvals-2.jsonl`, re-approve, restart the loop with `--approvals "
                    "out/<ds>/approvals-2.jsonl`")


def evaluate(status: dict) -> list[dict]:
    """The open conditions of a status (`auditclue.status.collect`), each {key, level, who, message, resolve, case}."""
    ds = status["dataset"]
    run = f"uv run python -m auditclue.run"
    out: list[dict] = []
    stop = (status.get("ingest") or {}).get("stop")
    if stop:
        out.append(ingest_condition(ds, stop))
    for h in status.get("holds") or []:
        out.append({"key": f"register_hold:{h['person_id']}:{h['hypothesis_id']}", "level": "action", "who": "human",
                    "message": f"{h['person']} is held on an unreadable register: {h['why'][:140]}",
                    "resolve": h["resolve"], "case": _case(h)})
    server = (status.get("units") or {}).get("server")
    if server and not server.get("matches"):
        out.append({"key": f"units_mismatch:{server['transaction_units']}:{server['local_at_that_time']}",
                    "level": "urgent", "who": "agent",
                    "message": f"server counted {server['transaction_units']} units, our log {server['local_at_that_time']}"
                               f" at {server['at']}",
                    "resolve": f"`{run} tell {ds} stop-buying`, tell the humans, STANDBY.md step 3", "case": None})
    reader = status.get("reader") or {}
    failed = max(len(reader.get("unreadable") or []), int(reader.get("llm_failures") or 0))
    if failed >= GEMINI_FAILURES:
        out.append({"key": "gemini_failures", "level": "action", "who": "agent",
                    "message": f"Gemini failed on {failed} documents ({len(reader.get('unreadable') or [])} unreadable)",
                    "resolve": "check the loop log for 429/5xx; if it lasts, restart the loop with --no-llm (RUNBOOK 4)",
                    "case": None})
    for key, why in sorted(((status.get("buying") or {}).get("paused") or {}).items()):
        out.append({"key": f"paused:{key}", "level": "action", "who": "agent", "message": str(why)[:200],
                    "resolve": f"only with a reason: `{run} tell {ds} unpause {key}` then `tell {ds} resume-buying`",
                    "case": None})
    loop, units = status.get("loop") or {}, status.get("units") or {}
    reason = (status.get("buying") or {}).get("stop_reason") or ""
    resumed = bool((status.get("buying") or {}).get("on"))  # task 71: `tell resume-buying` ends a stop
    if loop.get("alive") and not resumed and reason.removeprefix("stopped: ").startswith(
            ("no progress", "unit cap", "all refused", "downloads pending", "no entry has a reason")):
        out.append({"key": f"stopped:{reason.removeprefix('stopped: ').split(':')[0].split(' - ')[0][:40]}", "level": "action", "who": "human",
                    "message": f"the loop stopped buying ({reason[:120]}); units {units.get('local')} of cap "
                               f"{units.get('cap')} ({units.get('left')} left)",
                    "resolve": f"a human decides: keep it, or `{run} tell {ds} resume-buying [--unit-cap N]`",
                    "case": None})
    if loop.get("phase") == "lost":
        out.append({"key": f"heartbeat_lost:{loop.get('pid')}", "level": "urgent", "who": "agent",
                    "message": f"the loop (pid {loop.get('pid')}) has not ticked for {loop.get('tick_age_seconds')} s "
                               f"(phase before: {loop.get('since')})",
                    "resolve": "if the process is gone: start the loop again with the same command (loop.argv in "
                               "`status --json`); if it is alive but stuck: tell the humans", "case": None})
    review = status.get("review") or {}
    if review.get("approvals_error"):  # task 71: the review states below would be read without the file: none
        out.append({"key": "approvals_damaged", "level": "urgent", "who": "human",
                    "message": f"the approvals file cannot be read ({str(review['approvals_error'])[:160]}): nothing "
                               "is sent and the review states are unknown",
                    "resolve": APPROVALS_REMEDY.replace("<ds>", ds), "case": None})
        review = {k: v for k, v in review.items() if k not in ("to_review", "approved_not_authorised", "stale")}
    for item in review.get("to_review") or []:
        out.append({"key": f"ready:{item['finding_id']}", "level": "action", "who": "human",
                    "message": f"{item['person']} is ready: review it ({item.get('scale') or item.get('scheme')})"[:220],
                    "resolve": "board: open the finding, read it, Approve... then authorise with the SMS code",
                    "case": _case(item)})
    for item in review.get("approved_not_authorised") or []:
        out.append({"key": f"authorise:{item['finding_id']}", "level": "action", "who": "human",
                    "message": f"{item['person']} is approved but not authorised",
                    "resolve": "board: Authorize N approved... with the SMS code", "case": _case(item)})
    for item in review.get("stale") or []:
        out.append({"key": f"stale:{item['finding_id']}", "level": "action", "who": "human",
                    "message": f"{item['person']}: {item.get('why') or 'the approval is for an earlier text'}",
                    "resolve": "board: approve the current text again and authorise it", "case": _case(item)})
    for item in review.get("send_blocked") or []:
        out.append({"key": f"unknown_send:{item['person_id']}", "level": "urgent", "who": "human",
                    "message": f"the send to {item['person']} has an unknown outcome: {item.get('why')}"[:220],
                    "resolve": "the loop asks GET /accuse every 30 s; if it is not listed after checking by hand, the "
                               f"human orders `{run} accuse {ds} --mark-not-sent {item['person_id']} --allow-final "
                               f"--confirm --employee-no N` then `tell {ds} resend {item['person_id']}`",
                    "case": _case(item)})
    for item in review.get("sent") or []:
        out.append({"key": f"sent:{item['finding_id']}:{item.get('accusation_id')}", "level": "info", "who": "human",
                    "message": f"sent: {item['person']} ({item.get('accusation_id')})",
                    "resolve": "nothing; read the response aloud", "case": _case(item)})
    for item in review.get("withdrawn") or []:
        out.append({"key": f"withdrawn:{item['finding_id']}", "level": "info", "who": "human",
                    "message": f"withdrawn: {item['person']}", "resolve": "nothing", "case": _case(item)})
    cases = status.get("cases") or {}
    for item in [*(cases.get("strong") or []), *(cases.get("accomplices") or [])]:
        if item.get("promoted") or not item.get("promotable", True):
            continue
        kind = "accomplice candidate" if item.get("accomplice_of") else "strong candidate"
        out.append({"key": f"candidate:{item['hypothesis_id']}:{item['person_id']}", "level": "action",
                    "who": "human", "message": f"{item['person']} is a {kind}: decide on promotion (missing: "
                                               f"{', '.join(item.get('missing') or []) or '-'})"[:220],
                    "resolve": "board: Candidates, read it; two people agree before Promote to a finding (rule 6)",
                    "case": _case(item)})
    return out
