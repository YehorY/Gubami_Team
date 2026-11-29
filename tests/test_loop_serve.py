"""Task 56: `run --serve` - the running loop sends, withdraws, rebuilds for promotions and reads the operator inbox.

Mini ledger and mocked PBC from test_loop, a mocked organiser accuse API from test_withdrawal, server approvals files
written as the API server writes them (test_accuse helpers). Sockets and real HTTP are refused; no sleeping (the poll
sleep is a no-op)."""

import json
import socket

import httpx
import pytest

import test_accuse as ta
import test_loop as tl
import test_withdrawal as tw
from auditclue import accuse, serve
from auditclue import run as cli
from auditclue.config import load_env_file
from auditclue.ingest import SettingsChanged, check_settings

PAST, FUTURE = "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
CULPRIT = tl.CULPRIT
FINDING = f"F-{CULPRIT}"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse_http(self, request):  # noqa: ANN001
        raise AssertionError(f"network call attempted: {request.method} {request.url}")

    real_connect = socket.socket.connect

    def loopback_only(self, address, *a, **k):  # noqa: ANN001
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"socket connect attempted: {address}")
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_http)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)


mini = tl.mini


def ran(db, **kw):
    """The investigation after its loop made the culprit's case ready (one batch on the mocked PBC)."""
    pbc = tl.FakePbc()
    inv = tl.investigation(db, pbc, **kw)
    inv.run()
    assert any(c.person_id == CULPRIT and c.status == "ready" for c in inv.cases)
    return inv, pbc


def fingerprint(inv):
    (cases, payload), = cli.ready_payloads(inv)
    return accuse.preview_record(cases[0], payload, cases[1:])["fingerprint"], payload


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def authorised(fp, *, profile="practice", at=PAST, fid=FINDING):
    rows = [ta.row("otp_consumed", challenge_id="c-1", reason="verified"),
            ta.authorized(fid, fp, profile=profile)]
    for r in rows:
        r["at"] = at
    return rows


def server(inv, path, org, **kw):
    out = []
    kw.setdefault("send_approved", True)
    kw.setdefault("buying", False)
    s = serve.Serve(inv, approvals_path=path, run_id=ta.RUN, transport=org.transport, sleep=lambda s: None,
                    out=out.append, **kw)
    return s, out


def posts(org):
    return [c for c in org.calls if c.method == "POST"]


# ------------------------------------------------------------------ b. sends


def test_serve_sends_an_authorised_finding_exactly_once(mini, tmp_path):
    db, root = mini
    inv, _ = ran(db)
    fp, payload = fingerprint(inv)
    org = tw.Organiser()
    path = write(tmp_path / "approvals.jsonl", authorised(fp))
    s, out = server(inv, path, org)
    s.tick()
    assert len(posts(org)) == 1 and json.loads(posts(org)[0].content) == payload
    sending = [line for line in out if line.startswith("# SENDING")]
    assert sending and "employee 1005" in sending[0] and "1 entries" in sending[0] and "characters" in sending[0]
    s.tick()
    s.tick()
    assert len(posts(org)) == 1
    again, _ = server(inv, path, org)  # a restart: the standing accusation refuses a second send
    again.tick()
    assert len(posts(org)) == 1 and any("standing accusation" in line for line in _)
    rows = accuse.read_records(root / "practice" / "state" / serve.SERVE_LOG)
    assert [r["type"] for r in rows] == ["send_intent", "send_done"] and rows[1]["outcome"] == "recorded"


def test_serve_refuses_a_stale_approval_and_sends_nothing_without_the_flag(mini, tmp_path):
    db, _ = mini
    inv, _ = ran(db)
    org = tw.Organiser()
    path = write(tmp_path / "approvals.jsonl", authorised("0" * 64))
    s, out = server(inv, path, org)
    s.tick()
    s.tick()
    assert posts(org) == []
    assert sum("earlier text" in line for line in out) == 1  # said once, not every poll
    fp, _ = fingerprint(inv)
    write(path, authorised(fp))
    quiet, _ = server(inv, path, org, send_approved=False)
    quiet.tick()
    assert posts(org) == []


def test_withdrawal_request_is_executed_and_resend_needs_a_fresh_approval(mini, tmp_path):
    db, root = mini
    inv, _ = ran(db)
    fp, _ = fingerprint(inv)
    inv.dataset = "final"  # the same payloads, as if on final
    org = tw.Organiser()
    rows = authorised(fp, profile="final")
    path = write(tmp_path / "approvals.jsonl", rows)
    s, out = server(inv, path, org, allow_final=True, confirm=True)
    s.tick()
    assert len(posts(org)) == 1
    request = ta.row("withdrawal_requested", accusation_id="acc-1", finding_id=FINDING)
    write(path, rows + [request])
    s.tick()
    assert [c.method for c in org.calls].count("DELETE") == 1
    assert any("withdrawn" in line and "acc-1" in line for line in out)
    s.tick()
    s.tick()
    assert len(posts(org)) == 1 and [c.method for c in org.calls].count("DELETE") == 1
    restarted, said = server(inv, path, org, allow_final=True, confirm=True)
    restarted.tick()  # a restart forgets what it attempted: the old approval still never re-sends the person
    assert len(posts(org)) == 1 and any("withdrawn at" in line for line in said)
    fresh = authorised(fp, profile="final", at=FUTURE)
    fresh[1]["batch_id"] = "B-2"
    write(path, rows + [request] + fresh)
    s.tick()
    assert len(posts(org)) == 2


def test_withdrawals_need_the_final_flags(mini, tmp_path):
    db, _ = mini
    inv, _ = ran(db)
    inv.dataset = "final"
    org = tw.Organiser()
    path = write(tmp_path / "approvals.jsonl", [ta.row("withdrawal_requested", accusation_id="acc-1",
                                                       finding_id=FINDING)])
    s, out = server(inv, path, org, send_approved=False)
    s.tick()
    assert org.calls == [] and any("--allow-final --confirm" in line for line in out)


# ------------------------------------------------------------------ c. promotions


def test_a_promotion_row_appearing_while_idle_rebuilds_and_exports(mini, tmp_path, monkeypatch):
    db, _ = mini
    inv, _ = ran(db)
    org = tw.Organiser()
    path = tmp_path / "approvals.jsonl"
    s, out = server(inv, path, org, send_approved=False)
    exports = []
    monkeypatch.setattr(inv, "export", lambda: exports.append(1))
    s.tick()
    assert exports == []
    built_before = s.payloads()
    promoted = [ta.row("candidate_promoted", hypothesis_id="H-x", person_id="p-009", case_fingerprint="f" * 64,
                       promoted_by="Auditor", reason="the auditor's reason for promoting this case, long enough",
                       acknowledged_checks=[])]
    write(path, promoted)
    s.tick()
    assert exports == [1] and ("H-x", "p-009") in s.promotions
    assert s.payloads() is not built_before  # rebuilt for the new promotions
    s.tick()
    assert exports == [1]
    write(path, promoted + [ta.row("candidate_promotion_revoked", hypothesis_id="H-x", person_id="p-009",
                                   revoked_by="Auditor", reason="revoked")])
    s.tick()
    assert exports == [1, 1] and not s.promotions


# ------------------------------------------------------------------ d. the inbox


def steps(root):
    return [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]


def test_tell_request_buys_exactly_one_entry_within_the_cap_as_tier_manual(mini):
    db, root = mini
    pbc = tl.FakePbc()
    inv = tl.investigation(db, pbc, unit_cap=1)
    inv.prepare()
    s, out = server(inv, None, tw.Organiser(), send_approved=False)
    serve.tell("practice", "request", entry_id="EX-0002", reason="supplier invoice the reviewers asked for")
    s.tick()
    assert pbc.requested == ["EX-0002"]
    done = [r for r in steps(root) if r["type"] == "step"]
    assert done[-1]["choices"][0]["tier"] == "MANUAL" and done[-1]["requested"] == ["EX-0002"]
    assert "supplier invoice the reviewers asked for" in done[-1]["choices"][0]["reason"]
    acks = [r for r in steps(root) if r["type"] == "inbox"]
    assert len(acks) == 1 and acks[0]["result"].startswith("bought EX-0002")
    serve.tell("practice", "request", entry_id=tl.CLAIM_ENTRY, reason="over the cap")
    s.tick()
    assert pbc.requested == ["EX-0002"] and "refused: unit cap" in out[-1]
    serve.tell("practice", "request", entry_id=tl.CLAIM_ENTRY, reason="cap raised for this one", unit_cap=2)
    s.tick()
    assert pbc.requested == ["EX-0002", tl.CLAIM_ENTRY] and inv.gateway.unit_cap == 1


def test_stop_and_resume_buying(mini):
    db, root = mini
    pbc = tl.FakePbc()
    inv = tl.investigation(db, pbc, unit_cap=1)
    inv.prepare()
    s, out = server(inv, None, tw.Organiser(), send_approved=False, buying=True)
    serve.tell("practice", "stop-buying")
    s.serve(max_polls=2)
    assert pbc.requested == [] and not s.buying
    serve.tell("practice", "resume-buying", unit_cap=3, sweep_budget=0)
    s.serve(max_polls=1)
    assert len(pbc.requested) == 3 and inv.gateway.unit_cap == 3 and not s.buying
    assert any("loop stopped buying: unit cap" in line for line in out)


def test_stop_buying_between_batches(mini):
    db, root = mini
    pbc = tl.FakePbc()
    inv = tl.investigation(db, pbc, unit_cap=10, batch=1)
    inv.prepare()
    s, out = server(inv, None, tw.Organiser(), send_approved=False, buying=True)
    s.serve(max_polls=1, on_step=lambda result: serve.tell("practice", "stop-buying"))  # read after the first batch
    assert len(pbc.requested) == 1 and "operator" in inv.stop_reason


def test_inbox_lines_are_processed_once_across_a_restart(mini):
    db, root = mini
    inv = tl.investigation(db, tl.FakePbc())
    inv.prepare()
    serve.tell("practice", "export")
    serve.tell("practice", "unpause", key="T2:expense_claims")
    with (root / "practice" / "state" / serve.INBOX).open("a") as handle:
        handle.write('{"command": "export"')  # a line still being written is not read
    first, out = server(inv, None, tw.Organiser(), send_approved=False)
    first.tick()
    assert [r["result"] for r in steps(root) if r["type"] == "inbox"] == ["exported", "unpaused T2:expense_claims"]
    second, out2 = server(inv, None, tw.Organiser(), send_approved=False)
    second.tick()
    assert len([r for r in steps(root) if r["type"] == "inbox"]) == 2 and out2 == []
    assert any(r.get("type") == "unpause" for r in steps(root))


def test_tell_cli_never_opens_the_database(tmp_path, monkeypatch):
    import auditclue.ingest as ingest

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ingest, "open_db", lambda *a, **k: (_ for _ in ()).throw(AssertionError("database opened")))
    cli.main(["tell", "practice", "request", "GJ-0042", "--reason", "the reviewers want the journal voucher"])
    cli.main(["tell", "practice", "resume-buying", "--unit-cap", "90"])
    rows = [json.loads(line) for line in (tmp_path / "practice" / "state" / serve.INBOX).read_text().splitlines()]
    assert [(r["command"], r.get("entry_id"), r.get("unit_cap")) for r in rows] == [
        ("request", "GJ-0042", None), ("resume-buying", None, 90)]
    with pytest.raises(SystemExit):
        cli.main(["tell", "practice", "request", "bad id with spaces"])


# ------------------------------------------------------------------ Ctrl-C and restart


def test_ctrl_c_during_a_send_leaves_an_unknown_outcome_that_blocks_the_person(mini, tmp_path):
    db, root = mini
    inv, _ = ran(db)
    fp, _ = fingerprint(inv)
    path = write(tmp_path / "approvals.jsonl", authorised(fp))

    class Interrupting(tw.Organiser):
        def handler(self, request):
            if request.method == "POST":
                self.calls.append(request)
                raise KeyboardInterrupt
            return super().handler(request)

    org = Interrupting()
    s, _ = server(inv, path, org)
    with pytest.raises(KeyboardInterrupt):
        s.tick()
    assert not accuse.read_records(root / "practice" / "state" / accuse.LOG_NAME)  # nothing logged by the send
    calm = tw.Organiser()
    calm.listing = []  # GET /accuse does not list it (yet): absence proves nothing
    again, out = server(inv, path, calm)
    again.recover()
    assert accuse.unresolved_unknowns("practice")
    again.tick()
    assert posts(calm) == [] and any("unknown outcome" in line for line in out)
    accuse.mark_not_sent("practice", CULPRIT)  # the operator checked by hand
    again.tick()
    assert len(posts(calm)) == 1


def test_ctrl_c_during_a_manual_request_resumes_on_restart(mini, monkeypatch):
    db, root = mini
    pbc = tl.FakePbc()
    inv = tl.investigation(db, pbc)
    inv.prepare()
    s, _ = server(inv, None, tw.Organiser(), send_approved=False)
    serve.tell("practice", "request", entry_id="EX-0002", reason="interrupted")
    monkeypatch.setattr(inv, "_crosscheck", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        s.tick()
    assert [r["type"] for r in steps(root)] == ["intent"]  # no half-written step, the inbox line not acknowledged
    again = tl.investigation(db, pbc)
    again.prepare()  # the step is finished from the logs, nothing bought twice
    s2, _ = server(again, None, tw.Organiser(), send_approved=False)
    s2.tick()  # the line is processed again: answered from the PBC log, uncharged
    assert pbc.requested == ["EX-0002"]
    assert [r["type"] for r in steps(root)].count("inbox") == 1


# ------------------------------------------------------------------ views and the held database


def test_views_are_written_at_export(mini, tmp_path):
    db, _ = mini
    inv, _ = ran(db, export_dir=tmp_path / "out")
    serve.write_views(inv, tmp_path / "out")
    cases = (tmp_path / "out" / "cases.txt").read_text()
    assert "Yuki Y. Blackford" in cases and "| ready" in cases and cases.rstrip().endswith("cases")
    view = json.loads((tmp_path / "out" / "payloads.json").read_text())
    assert [p["person_id"] for p in view["payloads"]] == [CULPRIT] and "not an approval file" in view["note"]
    with pytest.raises(TypeError):  # never usable as a preview file passed back with --approved
        accuse.load_approvals(approved_file=tmp_path / "out" / "payloads.json")
    assert (tmp_path / "out" / "plan.txt").read_text().startswith("# practice: the next planned batch")


@pytest.mark.parametrize("argv", [["cases", "practice"], ["plan", "practice"], ["accuse", "practice"]])
def test_free_commands_say_the_loop_holds_the_database(tmp_path, monkeypatch, capsys, argv):
    from auditclue.loop import Investigation

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(Investigation, "prepare", lambda self: (_ for _ in ()).throw(
        RuntimeError("Failed to create connection: Error initializing EmbeddedServer")))
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 3
    assert "the loop holds the database; read out/practice/cases.txt" in capsys.readouterr().err


# ------------------------------------------------------------------ .env overrides


def test_env_file_overrides_are_loaded_unless_the_shell_sets_them(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AUDIT_CLUE_DATE_ORDER=dmy\nAUDIT_CLUE_DECIMAL=,\nAUDIT_CLUE_TOKEN=secret-token\nOTHER=x\n")
    for name in ("AUDIT_CLUE_DATE_ORDER", "AUDIT_CLUE_DECIMAL", "AUDIT_CLUE_TOKEN", "OTHER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUDIT_CLUE_DECIMAL", ".")
    names = load_env_file(env)
    import os

    assert names == ["AUDIT_CLUE_DATE_ORDER"]
    assert os.environ["AUDIT_CLUE_DATE_ORDER"] == "dmy" and os.environ["AUDIT_CLUE_DECIMAL"] == "."
    assert "AUDIT_CLUE_TOKEN" not in os.environ and "OTHER" not in os.environ
    monkeypatch.delenv("AUDIT_CLUE_DATE_ORDER")


def test_a_changed_override_stops_prepare_naming_both_values(mini, monkeypatch):
    db, root = mini
    state = root / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    recorded = {"AUDIT_CLUE_LEDGER_COLUMNS": None, "AUDIT_CLUE_DATE_ORDER": "dmy", "AUDIT_CLUE_DECIMAL": None,
                "AUDIT_CLUE_AMOUNT_SIGNS": None, "AUDIT_CLUE_REGISTER_COLUMNS": None}
    (state / "ingest_summary.json").write_text(json.dumps({"ledger": {}, "settings": recorded}))
    monkeypatch.setenv("AUDIT_CLUE_DATE_ORDER", "dmy")
    check_settings("practice")  # the same value: fine
    monkeypatch.setenv("AUDIT_CLUE_DATE_ORDER", "mdy")
    with pytest.raises(SettingsChanged, match="AUDIT_CLUE_DATE_ORDER is 'mdy' in this process but 'dmy' at ingest"):
        tl.investigation(db, tl.FakePbc()).prepare()
    monkeypatch.setenv("AUDIT_CLUE_DATE_ORDER", "dmy")
    monkeypatch.setenv("AUDIT_CLUE_REGISTER_COLUMNS", '{"delegations": {"grantee": "Delegate"}}')
    with pytest.raises(SettingsChanged, match="accept-setting practice AUDIT_CLUE_REGISTER_COLUMNS"):
        check_settings("practice")
    cli.main(["accept-setting", "practice", "AUDIT_CLUE_REGISTER_COLUMNS"])
    check_settings("practice")
    with pytest.raises(SystemExit):
        cli.main(["accept-setting", "practice", "AUDIT_CLUE_DATE_ORDER"])  # a ledger override needs a new ingest


def test_run_serve_flag_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    base = ["run", "final", "--allow-final", "--unit-cap", "5"]
    for extra in (["--send-approved"], ["--no-buy"], ["--serve", "--send-approved"],
                  ["--serve", "--send-approved", "--approvals", "a.jsonl"],  # final without --confirm
                  ["--serve", "--accept-offline-approval"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(base + extra)
        assert stop.value.code == 2, extra
    monkeypatch.setattr("builtins.input", lambda prompt: "practice")  # the dataset name mistyped
    with pytest.raises(SystemExit) as stop:
        cli.main(base + ["--serve", "--send-approved", "--approvals", "a.jsonl", "--confirm"])
    assert stop.value.code == 2
