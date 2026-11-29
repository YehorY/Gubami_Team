"""Task 64: `status` reads files only (works while the loop holds the database), the heartbeat, the non-interactive
refusals (no terminal, no flag: exit 2 naming the flag), ingest_stop.json and `tell note` reaching the run log and the
snapshot. Subprocesses run with stdin=DEVNULL (no terminal), offline, with a scratch AUDIT_CLUE_DATA_DIR."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from auditclue import alerts, serve, status
from auditclue import run as cli

REPO = Path(__file__).resolve().parents[1]


def cli_proc(args, data_dir, cwd=None, timeout=120):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AUDIT_CLUE_", "GEMINI", "VONAGE", "TAVILY"))}
    env.update({"AUDIT_CLUE_DATA_DIR": str(data_dir), "PYTHONPATH": str(REPO)})
    return subprocess.run([sys.executable, "-m", "auditclue.run", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, cwd=cwd or data_dir, env=env, timeout=timeout)


def write_loop(state_dir: Path, *, tick_age: float, phase="buying batch 3", pid=None, **extra):
    state_dir.mkdir(parents=True, exist_ok=True)
    at = status._now_iso(time.time() - tick_age)
    (state_dir / status.LOOP_FILE).write_text(json.dumps({
        "pid": pid or os.getpid(), "dataset": "practice", "started": at, "argv": ["run", "practice"],
        "phase": phase, "phase_since": at, "tick_at": at, "buying": True, "serving": True, "unit_cap": 40,
        "export_dir": None, **extra}))


def test_status_reads_files_only_while_a_loop_holds_the_database(tmp_path):
    from chdb import session as chs

    state = tmp_path / "practice" / "state"
    (tmp_path / "practice" / "db").mkdir(parents=True)
    holder = chs.Session(str(tmp_path / "practice" / "db"))  # the "loop" holds the embedded database
    try:
        holder.query("CREATE TABLE IF NOT EXISTS t (x Int32) ENGINE = MergeTree ORDER BY x")
        write_loop(state, tick_age=2)
        (state / "pbc.jsonl").write_text(json.dumps({"entry_ids": ["E-1"], "units": 1, "status": "ready"}) + "\n")
        (state / "steps.jsonl").write_text(json.dumps({"type": "step", "step": 1, "requested": ["E-1"], "choices": [
            {"entry_id": "E-1", "tier": "T2", "reason": "why"}], "timing": {"request": 1.5, "read": 2.0}}) + "\n")
        done = cli_proc(["status", "practice", "--json"], tmp_path)
        assert done.returncode == 0, done.stderr
        report = json.loads(done.stdout)
        assert report["loop"]["alive"] is True and report["loop"]["phase"] == "buying batch 3"
        assert report["units"]["local"] == 1 and report["units"]["cap"] == 40 and report["units"]["per_tier"] == {"T2": 1}
        assert report["efficiency"]["last_batch_seconds"] == 3.5
        plain = cli_proc(["status", "practice"], tmp_path)
        assert plain.returncode == 0 and plain.stdout.startswith("status practice") and len(plain.stdout.splitlines()) <= 25
    finally:
        holder.close()


def test_a_stale_heartbeat_raises_heartbeat_lost_and_a_fresh_one_resolves_it(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    write_loop(state, tick_age=status.STALE_SECONDS + 30)
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert report["loop"]["alive"] is False and report["loop"]["phase"] == "lost"
    lost = [a for a in report["alerts"] if a["key"].startswith("heartbeat_lost")]
    assert len(lost) == 1 and lost[0]["level"] == "urgent" and lost[0]["who"] == "agent"
    write_loop(state, tick_age=1)
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert report["loop"]["alive"] is True
    assert not [a for a in report["alerts"] if a["key"].startswith("heartbeat_lost")]
    resolved = [a for a in alerts.all_alerts("practice") if a["id"] == lost[0]["id"]]
    assert resolved[0]["resolved_at"] is not None
    write_loop(state, tick_age=1, phase="stopped")  # a loop that ended normally is not lost
    write_loop(state, tick_age=500, phase="stopped")
    assert status.collect("practice", export_dir=tmp_path / "out")["loop"]["phase"] == "stopped"
    write_loop(state, tick_age=1, pid=2 ** 22 + 12345)  # no such process
    assert status.collect("practice", export_dir=tmp_path / "out")["loop"]["phase"] == "lost"


def test_the_heartbeat_thread_writes_the_phase_and_stops(tmp_path):
    class Inv:
        state_dir, dataset, export_dir, approvals_path, batch, stop_reason = tmp_path, "practice", None, None, 10, ""

        class gateway:
            unit_cap = 55

    beat = status.Heartbeat(Inv(), argv=["run", "practice"], interval=0.05).start()
    beat.set("reading batch 2")
    time.sleep(0.2)
    data = json.loads((tmp_path / status.LOOP_FILE).read_text())
    assert data["phase"] == "reading batch 2" and data["unit_cap"] == 55 and data["pid"] == os.getpid()
    beat.stop("interrupted (Ctrl-C)")
    data = json.loads((tmp_path / status.LOOP_FILE).read_text())
    assert data["phase"] == "stopped" and data["reason"] == "interrupted (Ctrl-C)"


def test_without_a_terminal_a_missing_confirmation_flag_exits_2_naming_it(tmp_path):
    done = cli_proc(["run", "final", "--unit-cap", "1", "--allow-final", "--confirm", "--serve", "--send-approved",
                     "--approvals", str(tmp_path / "approvals.jsonl")], tmp_path)
    assert done.returncode == 2 and "--confirm-dataset final" in done.stderr
    state = tmp_path / "final" / "state"
    state.mkdir(parents=True)
    (state / "accusations.jsonl").write_text(json.dumps({
        "attempt_id": "a-1", "outcome": "pending", "person_id": "p-1", "at": "2026-11-29T10:00:00+00:00",
        "payload": {"name": "Ann Example", "employee_id": "1001", "transaction_ids": ["E-1"], "document_ids": [],
                    "reasoning": "x"}}) + "\n")
    done = cli_proc(["accuse", "final", "--mark-not-sent", "p-1", "--allow-final", "--confirm"], tmp_path)
    assert done.returncode == 2 and "--employee-no" in done.stderr, done.stderr
    done = cli_proc(["accuse", "final", "--mark-not-sent", "p-1", "--allow-final", "--confirm", "--employee-no",
                     "9999"], tmp_path)
    assert done.returncode == 2 and "not confirmed" in done.stderr
    done = cli_proc(["accuse", "final", "--mark-not-sent", "p-1", "--allow-final", "--confirm", "--employee-no",
                     "1001"], tmp_path)
    assert done.returncode == 0 and "1 unknown attempt(s) for p-1 marked" in done.stdout, done.stderr


def test_the_wrong_dataset_name_is_refused_and_the_right_one_passes_the_flag_rules(monkeypatch):
    import argparse

    args = argparse.Namespace(serve=True, no_buy=False, send_approved=True, approvals=Path("a.jsonl"),
                              accept_offline_approval=False, dry_run=False, dataset="final", allow_final=True,
                              confirm=True, confirm_dataset="practice")
    with pytest.raises(SystemExit):
        cli._serve_flags(args)
    args.confirm_dataset = "final"
    cli._serve_flags(args)  # no prompt, no exit


def test_promotion_never_has_a_flag(tmp_path):
    parser_help = cli_proc(["cases", "promote", "--help"], tmp_path).stdout
    assert "--employee-no" not in parser_help and "--confirm-dataset" not in parser_help


# ------------------------------------------------------------------ ingest_stop.json

def _case(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUDIT_CLUE_AMOUNT_SIGNS", raising=False)
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    shutil.copytree(REPO / "tests" / "fixtures" / "records", case / "records")
    return case


def _ledger(case, rows):
    import gzip

    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", encoding="utf-8") as f:
        f.write("Entry number,Posting date,Source,Account,Memo,Amount,Side\n" + rows)


def test_ingest_stop_json_without_a_recommendation(tmp_path, monkeypatch):
    from auditclue import ingest as ingest_mod

    case = _case(tmp_path, monkeypatch)
    _ledger(case, "JE-1,2025-01-31,General,5000,a,500.00,D\nJE-1,2025-01-31,General,2000,a,500.00,C\n"
                  "JE-2,2025-02-01,General,5000,b,300.00,D\nJE-2,2025-02-01,General,2000,b,-300.00,C\n"
                  "JE-3,2025-02-02,General,5000,c,10.00,D\nJE-3,2025-02-02,General,2000,c,99.00,C\n")
    with pytest.raises(ingest_mod.IngestStop):
        ingest_mod.ingest("practice")
    stop = json.loads((case / "state" / ingest_mod.STOP_FILE).read_text())
    assert stop["setting"] == "AUDIT_CLUE_AMOUNT_SIGNS" and stop["recommended"] is None
    assert [c["value"] for c in stop["candidates"]] == ["as_written", "credits_negative"]
    assert all(c["evidence"] and c["means"] for c in stop["candidates"])
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert report["ingest"]["stop"]["setting"] == "AUDIT_CLUE_AMOUNT_SIGNS"
    (alert,) = [a for a in report["alerts"] if a["key"].startswith("ingest_stop")]
    assert alert["who"] == "human" and "no value is recommended" in alert["message"]
    monkeypatch.setenv("AUDIT_CLUE_AMOUNT_SIGNS", "as_written")  # a human said which
    ingest_mod.ingest("practice")
    assert not (case / "state" / ingest_mod.STOP_FILE).exists()
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert not [a for a in report["alerts"] if a["key"].startswith("ingest_stop")]


def test_ingest_stop_json_with_a_recommendation(tmp_path, monkeypatch):
    from auditclue import ingest as ingest_mod

    case = _case(tmp_path, monkeypatch)
    rows = "".join(f"JE-{i},2025-01-{i + 1:02d},General,5000,a,{i}00.00,D\nJE-{i},2025-01-{i + 1:02d},General,2000,"
                   f"a,{i}00.00,C\n" for i in range(1, 10))
    _ledger(case, rows + "JE-10,2025-02-02,General,5000,c,10.00,D\nJE-10,2025-02-02,General,2000,c,99.00,C\n")
    done = cli_proc(["ingest", "practice"], tmp_path)
    assert done.returncode == 2, done.stderr
    assert "recommended by the data: AUDIT_CLUE_AMOUNT_SIGNS=as_written" in done.stdout
    stop = json.loads((case / "state" / ingest_mod.STOP_FILE).read_text())
    assert stop["recommended"] == "as_written" and "9 of 10" in stop["candidates"][0]["evidence"]
    (alert,) = [a for a in alerts.open_alerts("practice") if a["key"].startswith("ingest_stop")]
    assert alert["who"] == "agent" and "AUDIT_CLUE_AMOUNT_SIGNS=as_written" in alert["resolve"]


# ------------------------------------------------------------------ tell note / ack

def test_tell_note_and_ack_are_validated_and_never_open_the_database(tmp_path, monkeypatch):
    import auditclue.ingest as ingest

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ingest, "open_db", lambda *a, **k: (_ for _ in ()).throw(AssertionError("database opened")))
    cli.main(["tell", "practice", "note", "starting the loop with cap 40 as Aaron said at 09:20"])
    cli.main(["tell", "practice", "ack", "A-0123456789"])
    rows = [json.loads(line) for line in (tmp_path / "practice" / "state" / serve.INBOX).read_text().splitlines()]
    assert [(r["command"], r.get("text"), r.get("alert_id"), r.get("by")) for r in rows] == [
        ("note", "starting the loop with cap 40 as Aaron said at 09:20", None, "agent"),
        ("ack", None, "A-0123456789", None)]
    for bad in (["note", ""], ["note", "x" * 501], ["ack", "nope"]):
        with pytest.raises(SystemExit):
            cli.main(["tell", "practice", *bad])


import test_loop as tl  # noqa: E402 - the mini case and its mocked PBC

mini = tl.mini


def test_tell_note_reaches_the_run_log_and_the_snapshot(mini, tmp_path):
    db, root = mini
    out = tmp_path / "out"
    inv = tl.investigation(db, tl.FakePbc(), export_dir=out)
    inv.run()
    serve.tell("practice", "note", text="Aaron said cap 20; buying the first batch", by="agent")
    server = serve.Serve(inv, approvals_path=out / "approvals.jsonl", sleep=lambda s: None, out=lambda *_: None,
                         buying=False)
    assert server.tick() is True  # the note is acknowledged and exported
    events = [json.loads(line) for line in (out / "run.jsonl").read_text().splitlines()]
    notes = [e for e in events if e["type"] == "operator_note"]
    assert [(n["by"], n["text"]) for n in notes] == [("agent", "Aaron said cap 20; buying the first batch")]
    snap = json.loads((out / "snapshot.json").read_text())
    assert [n["text"] for n in snap["notes"]] == ["Aaron said cap 20; buying the first batch"]
    status.sync_quietly("practice", out)  # the loop syncs after every export; the next export mirrors the alerts
    serve.tell("practice", "export")
    server.tick()
    snap = json.loads((out / "snapshot.json").read_text())
    ready = [a for a in snap.get("alerts") or [] if a["message"].endswith(")") or "ready" in a["message"]]
    assert any(a["who"] == "human" and a["case"]["person_id"] == tl.CULPRIT for a in ready), snap.get("alerts")
    alert_events = [e for e in (json.loads(l) for l in (out / "run.jsonl").read_text().splitlines())
                    if e["type"] == "alert"]
    assert alert_events and all(e["state"] == "raised" for e in alert_events)
    again = [json.loads(line) for line in (out / "run.jsonl").read_text().splitlines()]
    server._dirty = True
    server.tick()  # nothing new: no event is logged twice
    assert len([json.loads(line) for line in (out / "run.jsonl").read_text().splitlines()]) == len(again)
