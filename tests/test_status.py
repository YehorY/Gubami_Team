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
    write_loop(state, tick_age=status.LOST_SECONDS + 30)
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


def test_ingest_stop_json_nine_of_ten_is_no_longer_a_recommendation(tmp_path, monkeypatch):
    """Task 71 (review gem4): 9 of 10 balancing was `recommended` (task 64); under SIGN_RECOMMEND_RULE it is a human's
    decision, and the alert is for a human."""
    from auditclue import ingest as ingest_mod

    case = _case(tmp_path, monkeypatch)
    rows = "".join(f"JE-{i},2025-01-{i + 1:02d},General,5000,a,{i}00.00,D\nJE-{i},2025-01-{i + 1:02d},General,2000,"
                   f"a,{i}00.00,C\n" for i in range(1, 10))
    _ledger(case, rows + "JE-10,2025-02-02,General,5000,c,10.00,D\nJE-10,2025-02-02,General,2000,c,99.00,C\n")
    done = cli_proc(["ingest", "practice"], tmp_path)
    assert done.returncode == 2, done.stderr
    assert "no value is recommended" in done.stdout
    stop = json.loads((case / "state" / ingest_mod.STOP_FILE).read_text())
    assert stop["recommended"] is None and "9 of 10" in stop["candidates"][0]["evidence"]
    assert ingest_mod.SIGN_RECOMMEND_RULE in stop["evidence"]
    (alert,) = [a for a in alerts.open_alerts("practice") if a["key"].startswith("ingest_stop")]
    assert alert["who"] == "human" and "no value is recommended" in alert["message"]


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


# ---------------------------------------------------------------- task 71: busy vs lost, and the cost of a status

T0 = 1_800_000_000.0  # a fake clock: the loop's tick and `now` are both given


def write_loop_at(state_dir: Path, *, tick: float, phase_since: float | None = None, phase="rebuilding after batch 7",
                  pid=None):
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / status.LOOP_FILE).write_text(json.dumps({
        "pid": pid or os.getpid(), "dataset": "practice", "started": status._now_iso(T0 - 3600), "argv": ["run"],
        "phase": phase, "phase_since": status._now_iso(phase_since if phase_since is not None else tick),
        "tick_at": status._now_iso(tick), "buying": True, "serving": True, "unit_cap": 40, "export_dir": None}))


def heartbeat_alerts(report):
    return [a for a in report["alerts"] if a["key"].startswith("heartbeat_lost")]


def test_a_live_loop_whose_tick_is_late_but_under_300_s_is_busy_not_lost(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    # fresh: alive, the phase as written
    write_loop_at(state, tick=T0 - 5, phase_since=T0 - 200)
    report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
    assert report["loop"]["alive"] is True and report["loop"]["phase"] == "rebuilding after batch 7"
    assert report["loop"]["lost_after_seconds"] == status.LOST_SECONDS == 300
    # 60 s < tick age < 300 s, the process exists: busy, the last known phase and its age, no alert
    for age in (status.STALE_SECONDS + 1, 150, status.LOST_SECONDS - 1):
        write_loop_at(state, tick=T0 - age, phase_since=T0 - age - 40)
        report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
        loop = report["loop"]
        assert loop["phase"] == "busy" and loop["alive"] is True, (age, loop)
        assert loop["last_phase"] == "rebuilding after batch 7"
        assert loop["last_phase_age_seconds"] == age + 40 and loop["tick_age_seconds"] == age
        assert heartbeat_alerts(report) == []
        assert status.render(report).splitlines()[1].startswith("loop: ALIVE phase busy")
    # over 300 s: lost, the urgent alert
    write_loop_at(state, tick=T0 - status.LOST_SECONDS - 1)
    report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
    assert report["loop"]["phase"] == "lost" and report["loop"]["alive"] is False
    assert len(heartbeat_alerts(report)) == 1 and heartbeat_alerts(report)[0]["level"] == "urgent"
    # back under 300 s (the starved thread ticked again): busy, the alert resolved
    write_loop_at(state, tick=T0 - 100)
    report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
    assert report["loop"]["phase"] == "busy" and heartbeat_alerts(report) == []


def test_a_dead_process_is_lost_at_once_and_a_stopped_loop_stays_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    for age in (1, 100):  # no such process: lost even with a fresh or a merely late tick
        write_loop_at(state, tick=T0 - age, pid=2 ** 22 + 12345)
        report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
        assert report["loop"]["phase"] == "lost" and report["loop"]["alive"] is False
        assert len(heartbeat_alerts(report)) == 1
    for age, pid in ((100, None), (1000, None), (100, 2 ** 22 + 12345)):
        write_loop_at(state, tick=T0 - age, phase="stopped", pid=pid)
        report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
        assert report["loop"]["phase"] == "stopped" and heartbeat_alerts(report) == []


def test_a_phase_change_writes_the_tick_from_the_calling_thread(tmp_path):
    """The main loop's phase change writes loop.json itself (Investigation.on_phase -> Heartbeat.set), so a starved
    ticking thread only matters inside one long phase."""
    class Inv:
        state_dir, dataset, export_dir, approvals_path, batch, stop_reason = tmp_path, "practice", None, None, 1, ""

    clock = [T0]
    beat = status.Heartbeat(Inv(), argv=["run"], interval=3600, clock=lambda: clock[0]).start()  # never ticks itself
    try:
        clock[0] = T0 + 500
        beat.set("rebuilding after batch 1")
        data = json.loads((tmp_path / status.LOOP_FILE).read_text())
        assert data["phase"] == "rebuilding after batch 1"
        assert data["tick_at"] == status._now_iso(T0 + 500) == data["phase_since"]
    finally:
        beat.stop()


def facts_fixture(tmp_path, n=3):
    """A PBC log with n documents and their reader cache files (the inputs of `reader`/`efficiency.documents`)."""
    state = tmp_path / "practice" / "state"
    for sub in ("facts", "../documents"):
        (state / sub).mkdir(parents=True, exist_ok=True)
    docs = [{"document_id": f"D-{i}", "filename": f"d{i}.pdf", "download_path": f"/x/{i}", "sha256": "0" * 64,
             "content_type": "application/pdf", "bytes": None}
            for i in range(n)]
    (state / "pbc.jsonl").write_text(json.dumps({"entry_ids": ["E-1"], "units": 1, "status": "ready",
                                                 "documents": docs}) + "\n")
    for i in range(n):
        (state / "facts" / f"D-{i}.json").write_text(json.dumps({"facts": []}))
    return state


def age_inputs(state: Path, out: Path | None = None, seconds: float = 10.0):
    """Move the mtimes of the inputs back (a file written within the last second is never trusted by the cache)."""
    paths = [state.parent, *state.parent.rglob("*")] + ([out, *out.rglob("*")] if out and out.exists() else [])
    for p in paths:
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns - int(seconds * 1e9)))


def test_the_document_section_is_computed_once_per_change_of_its_inputs(tmp_path, monkeypatch):
    from auditclue import reader

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    status.clear_cache()
    state = facts_fixture(tmp_path)
    age_inputs(state)
    calls = []
    real = reader.document_states
    monkeypatch.setattr(reader, "document_states", lambda *a, **k: calls.append(1) or real(*a, **k))
    first = status.collect("practice", export_dir=tmp_path / "out")
    again = status.collect("practice", export_dir=tmp_path / "out")
    assert len(calls) == 1 and first["reader"] == again["reader"] and first["reader"]["read"] == 3
    # a reader cache file rewritten (atomically, as reader._write_cache does): recomputed, never the old figure
    reader._write_cache(state / "facts" / "D-1.json", {"facts": [], "llm_pending": True})
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert len(calls) == 2 and report["reader"]["read"] == 2 and report["reader"]["pending"] == 1
    # written less than a second ago: not trusted, computed again on the next call too
    status.collect("practice", export_dir=tmp_path / "out")
    assert len(calls) == 3
    age_inputs(state)
    status.collect("practice", export_dir=tmp_path / "out")
    status.collect("practice", export_dir=tmp_path / "out")
    assert len(calls) == 4
    # a new document in the PBC log (append): recomputed
    with (state / "pbc.jsonl").open("a") as handle:
        handle.write(json.dumps({"entry_ids": ["E-2"], "units": 1, "status": "ready", "documents": [
            {"document_id": "D-9", "filename": "d9.pdf", "download_path": "/x/9", "sha256": "0" * 64,
             "content_type": "application/pdf", "bytes": None}]}) + "\n")
    age_inputs(state)
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert len(calls) == 5 and report["units"]["local"] == 2 and report["efficiency"]["documents"]["unread"] == 1


def test_a_cached_snapshot_is_never_older_than_its_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    status.clear_cache()
    state = facts_fixture(tmp_path, n=1)
    out = tmp_path / "out"
    out.mkdir()

    def snapshot(run_id, n):
        tmp = out / ".snap.tmp"
        tmp.write_text(json.dumps({"run_id": run_id, "nodes": [], "hypotheses": [], "candidates": [], "findings": [
            {"finding_id": f"F-P{i}", "person_id": f"P{i}", "hypothesis_id": f"H-{i}", "severity": {}}
            for i in range(n)]}))
        os.replace(tmp, out / "snapshot.json")

    snapshot("r1", 1)
    age_inputs(state, out)
    assert len(status.collect("practice", export_dir=out)["review"]["to_review"]) == 1
    snapshot("r2", 2)  # same second, new file: seen at once
    assert len(status.collect("practice", export_dir=out)["review"]["to_review"]) == 2
    age_inputs(state, out)
    assert len(status.collect("practice", export_dir=out)["review"]["to_review"]) == 2
    # the export passing its own snapshot still wins over the file
    given = {"run_id": "r3", "findings": [], "nodes": [], "hypotheses": [], "candidates": []}
    assert status.collect("practice", export_dir=out, snapshot=given)["review"]["to_review"] == []


# ---------------------------------------------------------------- task 71 follow-up (review gem4)


class _Row:
    def __init__(self, at, **kw):
        self.at = at
        self.__dict__.update(kw)


def _review_world(tmp_path, monkeypatch, *, auth_at=None, rev_at=None, withdrawn_at="2026-11-29T10:00:00+00:00"):
    from auditclue import accuse

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    status.clear_cache()
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    (out / "snapshot.json").write_text(json.dumps({"run_id": "r1", "nodes": [], "hypotheses": [], "candidates": [],
                                                   "findings": [{"finding_id": "F-p1", "person_id": "p1",
                                                                 "hypothesis_id": "H-1", "severity": {}}]}))

    class State:
        auth = {"F-p1": _Row(auth_at, fingerprints={"F-p1": "f" * 64})} if auth_at else {}
        reviews = {"F-p1": _Row(rev_at, decision="approved", fingerprint="f" * 64)} if rev_at else {}
        withdrawals, promotions = {}, set()

    monkeypatch.setattr(status, "_approvals", lambda path, run_id: (State(), None))
    record = {"person_id": "p1", "at": "2026-11-29T09:00:00+00:00", "response": {"accusation_id": "acc-1"}}
    monkeypatch.setattr(accuse, "accusations", lambda ds, **k: [])
    monkeypatch.setattr(accuse, "withdrawn_accusations",
                        lambda ds: [{**record, "withdrawn_at": withdrawn_at}] if withdrawn_at else [])
    monkeypatch.setattr(accuse, "unresolved_unknowns", lambda ds: [])
    return out


def _where(report):
    return [k for k, v in report["review"].items() if isinstance(v, list) and any(i["finding_id"] == "F-p1" for i in v)]


def test_a_withdrawn_accusation_with_its_old_authorisation_reads_withdrawn(tmp_path, monkeypatch):
    out = _review_world(tmp_path, monkeypatch, auth_at="2026-11-29T08:00:00+00:00", rev_at="2026-11-29T07:00:00+00:00")
    report = status.collect("practice", export_dir=out, sync_alerts=False)
    assert _where(report) == ["withdrawn"]


def test_an_authorisation_after_the_withdrawal_counts_again(tmp_path, monkeypatch):
    out = _review_world(tmp_path, monkeypatch, auth_at="2026-11-29T11:00:00+00:00", rev_at="2026-11-29T10:30:00+00:00")
    assert _where(status.collect("practice", export_dir=out, sync_alerts=False)) == ["authorised_waiting"]
    out = _review_world(tmp_path, monkeypatch, rev_at="2026-11-29T10:30:00+00:00")  # approved again, not authorised
    assert _where(status.collect("practice", export_dir=out, sync_alerts=False)) == ["approved_not_authorised"]
    out = _review_world(tmp_path, monkeypatch, auth_at="2026-11-29T08:00:00+00:00", withdrawn_at=None)  # never sent
    assert _where(status.collect("practice", export_dir=out, sync_alerts=False)) == ["authorised_waiting"]


def test_after_resume_buying_the_old_stop_line_is_not_the_stop_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    write_loop(state, tick_age=1, phase="buying batch 4", stop_reason="", buying=True)  # resumed
    (state / "steps.jsonl").write_text(json.dumps({"type": "stop", "reason": "unit cap", "at": "x"}) + "\n")
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert report["buying"]["on"] is True and report["buying"]["stop_reason"] == ""
    assert not [a for a in report["alerts"] if a["key"].startswith("stopped:")]
    write_loop(state, tick_age=1, phase="idle (not buying)", stop_reason="", buying=False)  # stopped, serving
    report = status.collect("practice", export_dir=tmp_path / "out")
    assert report["buying"]["stop_reason"] == "unit cap"
    assert [a for a in report["alerts"] if a["key"].startswith("stopped:")]


def test_a_stopped_loop_is_never_alive(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    write_loop_at(tmp_path / "practice" / "state", tick=T0 - 1, phase="stopped")  # an unreaped process, say
    report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
    assert report["loop"]["alive"] is False and report["loop"]["phase"] == "stopped"
    assert status.render(report).splitlines()[1].startswith("loop: NOT RUNNING")


def test_a_ticking_thread_with_a_silent_main_loop_reads_busy(tmp_path, monkeypatch):
    """The ticker keeps the tick fresh; the main thread's last write (Heartbeat.set: phase changes, the serve loop's
    state) is `main_at`. Silent over MAIN_SECONDS: busy, with that age; no heartbeat alert."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    state = tmp_path / "practice" / "state"
    write_loop_at(state, tick=T0 - 5, phase_since=T0 - 400)
    data = json.loads((state / status.LOOP_FILE).read_text())
    for main_age, phase in ((30, "rebuilding after batch 7"), (status.MAIN_SECONDS + 1, "busy"), (1000, "busy")):
        (state / status.LOOP_FILE).write_text(json.dumps({**data, "main_at": status._now_iso(T0 - main_age)}))
        report = status.collect("practice", export_dir=tmp_path / "out", now=T0)
        assert report["loop"]["phase"] == phase and report["loop"]["main_age_seconds"] == main_age
        assert report["loop"]["alive"] is True and heartbeat_alerts(report) == []
    assert status.MAIN_SECONDS == 120


def test_the_heartbeat_records_the_main_threads_last_write(tmp_path):
    class Inv:
        state_dir, dataset, export_dir, approvals_path, batch, stop_reason = tmp_path, "practice", None, None, 1, ""

    clock = [T0]
    beat = status.Heartbeat(Inv(), argv=["run"], interval=3600, clock=lambda: clock[0]).start()
    try:
        clock[0] = T0 + 50
        beat.set("reading batch 1")
        clock[0] = T0 + 90
        beat.beat()  # what the ticking thread does: the tick moves, main_at does not
        data = json.loads((tmp_path / status.LOOP_FILE).read_text())
        assert data["main_at"] == status._now_iso(T0 + 50) and data["tick_at"] == status._now_iso(T0 + 90)
    finally:
        beat.stop()


def test_a_damaged_approvals_file_raises_its_alert_through_the_status(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    status.clear_cache()
    out = tmp_path / "out"
    out.mkdir()
    (out / "snapshot.json").write_text(json.dumps({"run_id": "r1", "nodes": [], "hypotheses": [], "candidates": [],
                                                   "findings": [{"finding_id": "F-p1", "person_id": "p1",
                                                                 "hypothesis_id": "H-1", "severity": {}}]}))
    (out / "approvals.jsonl").write_text('{"torn\n')
    report = status.collect("practice", export_dir=out)
    keys = [a["key"] for a in report["alerts"]]
    assert "approvals_damaged" in keys and not [k for k in keys if k.startswith("ready:")]
