"""Task 64: what the export adds for the board about the operator: the open alerts, the operator's notes, the next
planned batch and the opening verdict (optional snapshot fields), and the `operator_note` / `alert` run-log events.

Everything is read from files (state/alerts.jsonl, state/inbox.jsonl, out/<dataset>/plan.txt, state/opening.json);
nothing here opens the database. Order is deterministic (alerts by `alerts.sort_key`, notes by inbox order).
"""

import json
from pathlib import Path

from auditclue.config import case_dir

NOTES_MAX = 50
CASE_KEYS = ("finding_id", "hypothesis_id", "person_id", "person", "employee_no", "amount", "entries", "scale",
             "title", "scheme")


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


def _notes(dataset: str) -> list[dict]:
    from auditclue import serve

    rows = [r for r in _jsonl(case_dir(dataset) / "state" / serve.INBOX)
            if r.get("command") == "note" and r.get("id") and str(r.get("text") or "").strip() and r.get("at")]
    return [{"note_id": str(r["id"]), "at": str(r["at"]), "by": r.get("by") if r.get("by") in ("agent", "operator")
             else "agent", "text": str(r["text"])[:500]} for r in rows]


def _alert(a: dict) -> dict:
    case = {k: v for k, v in (a.get("case") or {}).items() if k in CASE_KEYS and v is not None}
    if "amount" in case:
        case["amount"] = float(case["amount"])
    if "entries" in case:
        case["entries"] = int(case["entries"])
    for k in ("finding_id", "hypothesis_id", "person_id", "person", "employee_no", "scale", "title", "scheme"):
        if k in case:
            case[k] = str(case[k])
    out = {"alert_id": a["id"], "level": a["level"], "who": a["who"], "message": a["message"],
           "resolve": a["resolve"], "raised_at": a["raised_at"]}
    if case:
        out["case"] = case
    if a.get("acked_at"):
        out["acked_at"] = a["acked_at"]
    return out


def _opening(dataset: str) -> dict | None:
    try:
        report = json.loads((case_dir(dataset) / "state" / "opening.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    verdict = report.get("verdict") or {}
    try:
        from auditclue.opening import WORLDS
    except Exception:  # noqa: BLE001
        WORLDS = {}
    part9 = next((p for p in report.get("parts") or [] if p.get("section") == 9), {})
    worlds = []
    for w, v in sorted((verdict.get("worlds") or {}).items()):
        worlds.append({"world": str(w), "name": str(WORLDS.get(w, w)), "fired": int(v.get("fired") or 0),
                       "available": int(v.get("available") or 0), "of": int(v.get("of") or 0),
                       "signals": [{"signal_id": str(s.get("id")), "fired": s.get("fired") if isinstance(
                           s.get("fired"), bool) else None, "text": str(s.get("text") or ""),
                                    "why": str(s.get("why") or "")} for s in v.get("signals") or []]})
    if not worlds:
        return None
    return {"interpretation": str(part9.get("interpretation") or ""), "worlds": worlds,
            "split": {str(k): int(n) for k, n in (verdict.get("split") or {}).items()}}


def snapshot_fields(dataset: str, out_dir: Path) -> dict:
    """The optional task-64 snapshot fields that have content (absent ones are left out)."""
    from auditclue import alerts
    from auditclue.status import read_plan

    out = {}
    try:
        open_ = [_alert(a) for a in alerts.open_alerts(dataset)]
    except Exception:  # noqa: BLE001 - the board stands without alerts
        open_ = []
    if open_:
        out["alerts"] = open_
    notes = _notes(dataset)[-NOTES_MAX:]
    if notes:
        out["notes"] = notes
    plan = read_plan(Path(out_dir) / "plan.txt")
    if plan:
        out["plan"] = plan
    opening = _opening(dataset)
    if opening:
        out["opening"] = opening
    return out


def run_log_events(dataset: str, existing: list[dict]) -> list[tuple[dict, str]]:
    """`operator_note` events for notes not logged yet, `alert` events for raise/resolve rows not logged yet."""
    from auditclue import alerts

    noted = {e.get("note_id") for e in existing if e.get("type") == "operator_note"}
    logged = {(e.get("alert_id"), e.get("state")) for e in existing if e.get("type") == "alert"}
    out = []
    for n in _notes(dataset):
        if n["note_id"] not in noted:
            out.append(({"type": "operator_note", "note_id": n["note_id"], "by": n["by"], "text": n["text"]}, n["at"]))
    known = {}
    for r in _jsonl(alerts.path_for(dataset)):
        if r.get("type") == "raise" and r.get("id"):
            known[r["id"]] = r
            state = "raised"
        elif r.get("type") == "resolve" and r.get("id") in known:
            state = "resolved"
        else:
            continue
        a = known[r["id"]]
        if (r["id"], state) in logged or not r.get("at"):
            continue
        out.append(({"type": "alert", "alert_id": r["id"], "state": state, "level": a.get("level"),
                     "who": a.get("who"), "message": a.get("message"), "resolve": a.get("resolve")}, r["at"]))
    return out
