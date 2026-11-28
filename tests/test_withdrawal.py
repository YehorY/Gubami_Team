"""Task 34: withdrawing an accusation at the organisers, from the CLI and from the auditor's UI requests.

The UI's Withdraw only records a `withdrawal_requested` row in the server's approvals file; `accuse --send` and
`accuse --withdraw-requested` execute those rows (DELETE /api/final/accuse/{id}). `accuse --withdraw` withdraws one
accusation directly. Unknown outcomes are settled with GET /accuse before any retry. A withdrawn person is accused
again only on a server authorisation recorded after the withdrawal. Mock transports only; sockets refused.
"""

import json
import socket

import httpx
import pytest

import test_accuse as ta
from auditclue import accuse
from auditclue import run as cli

SETTINGS = ta.SETTINGS
PAST, FUTURE = "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"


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


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
    for name in ("practice", "final"):
        (tmp_path / "data" / name / "state").mkdir(parents=True)
    return tmp_path / "data"


class Organiser:
    """A mock of the organisers' accuse API: POST records, DELETE answers `delete`, GET lists what stands."""

    def __init__(self, delete=200, listing="auto"):
        self.calls, self.delete, self.listing, self.standing, self.posted = [], delete, listing, [], 0

    def handler(self, request):
        self.calls.append(request)
        if request.method == "POST":
            self.posted += 1
            acc = f"acc-{self.posted}"
            body = json.loads(request.content)
            self.standing.append({"accusation_id": acc, "name": body["name"], "employee_id": body["employee_id"],
                                  "transaction_ids": body["transaction_ids"], "correct": None})
            return httpx.Response(200, json={"recorded": True, "correct": None, "message": "ok", "accusation_id": acc})
        if request.method == "GET":
            if self.listing == "error":
                return httpx.Response(503, json={"error": "busy"})
            listed = self.standing if self.listing == "auto" else self.listing
            return httpx.Response(200, json={"limit": 200, "accusations": listed})
        answer = self.delete.pop(0) if isinstance(self.delete, list) else self.delete
        if answer == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        acc = request.url.path.rsplit("/", 1)[-1]
        if answer == 200:
            self.standing = [a for a in self.standing if a["accusation_id"] != acc]
            return httpx.Response(200, json={"withdrawn": True, "accusation_id": acc})
        return httpx.Response(answer, json={"error": "no such accusation" if answer == 404 else "conflict"})

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)

    def methods(self):
        return [c.method for c in self.calls]


def sent_one(org):
    """One accusation sent on final for the ghost-payroll culprit (acc-1)."""
    case, payload, _ = ta.ready_payload()
    accuse.send("final", payload, SETTINGS, case=case, approvals=ta.approve(case, payload), allow_final=True,
                confirm=True, transport=org.transport)
    org.calls.clear()
    return case, payload


def log_rows(data_dir):
    return accuse.read_records(data_dir / "final" / "state" / accuse.LOG_NAME)


def withdraw(org, target="acc-1", **kw):
    return accuse.withdraw_accusation("final", target, SETTINGS, allow_final=True, confirm=True,
                                      transport=org.transport, **kw)


# ------------------------------------------------------------------ accuse.withdraw_accusation


def test_withdraw_by_accusation_id_sends_delete_logs_it_and_is_idempotent(data_dir):
    org = Organiser()
    sent_one(org)
    assert [r["status"] for r in withdraw(org)] == ["withdrawn"]
    assert org.methods() == ["DELETE"] and org.calls[0].url.path == "/api/final/accuse/acc-1"
    assert accuse.accusations("final") == []
    row = next(r for r in log_rows(data_dir) if r.get("withdrawn_at"))
    assert row["http"] == 200 and row["outcome"] == "withdrawn" and row["person_id"] == ta.CULPRIT
    org.calls.clear()
    assert [r["status"] for r in withdraw(org)] == ["already_withdrawn"]
    assert org.calls == []  # nothing sent the second time


def test_withdraw_by_person_id_or_employee_number(data_dir):
    org = Organiser()
    sent_one(org)
    assert withdraw(org, ta.CULPRIT)[0]["status"] == "withdrawn"
    assert withdraw(org, "700001") == [{"accusation_id": "acc-1", "status": "already_withdrawn"}]
    assert org.methods() == ["DELETE"]


def test_withdraw_refuses_an_accusation_we_did_not_send_and_practice_and_missing_flags():
    org = Organiser()
    sent_one(org)
    with pytest.raises(accuse.AccuseRefused, match="names no accusation we sent"):
        withdraw(org, "acc-999")
    with pytest.raises(accuse.AccuseRefused, match="names no accusation"):
        withdraw(org, ta.CULPRIT, by_id_only=True)
    with pytest.raises(accuse.AccuseRefused, match="only final"):
        accuse.withdraw_accusation("practice", "acc-1", SETTINGS, allow_final=True, confirm=True,
                                   transport=org.transport)
    with pytest.raises(accuse.AccuseRefused, match="allow_final and confirm"):
        accuse.withdraw_accusation("final", "acc-1", SETTINGS, allow_final=True, transport=org.transport)
    assert org.calls == []


def test_a_timeout_is_settled_by_get_before_any_retry_still_listed_means_retry(data_dir):
    org = Organiser(delete=["timeout", 200])
    sent_one(org)
    with pytest.raises(accuse.WithdrawUnknown, match="outcome unknown"):
        withdraw(org)
    assert [r["response"]["accusation_id"] for r in accuse.accusations("final")] == ["acc-1"]  # not counted as withdrawn
    org.calls.clear()
    assert [r["status"] for r in withdraw(org)] == ["withdrawn"]
    assert org.methods() == ["GET", "DELETE"]  # reconciled first, then retried
    assert accuse.accusations("final") == []


def test_a_timeout_after_which_get_no_longer_lists_it_is_settled_withdrawn_without_a_new_delete(data_dir):
    org = Organiser(delete=["timeout"])
    sent_one(org)
    with pytest.raises(accuse.WithdrawUnknown):
        withdraw(org)
    org.standing = []  # the DELETE took effect after all
    org.calls.clear()
    result = withdraw(org)
    assert result[0]["status"] == "withdrawn" and result[0]["settled_by"] == "GET /accuse"
    assert org.methods() == ["GET"]
    assert accuse.accusations("final") == []
    org.calls.clear()
    assert withdraw(org)[0]["status"] == "already_withdrawn" and org.calls == []


def test_a_timeout_with_no_usable_listing_sends_nothing_more(data_dir):
    org = Organiser(delete=["timeout"])
    sent_one(org)
    with pytest.raises(accuse.WithdrawUnknown):
        withdraw(org)
    org.listing, org.calls = "error", []
    with pytest.raises(accuse.AccuseError, match="no usable answer"):
        withdraw(org)
    assert org.methods() == ["GET"]  # no DELETE retried blind
    assert [r["response"]["accusation_id"] for r in accuse.accusations("final")] == ["acc-1"]


@pytest.mark.parametrize("status", [404, 409])
def test_a_refused_delete_that_get_no_longer_lists_is_withdrawn(data_dir, status):
    org = Organiser(delete=status)
    sent_one(org)
    org.standing = []
    assert withdraw(org)[0] == {"accusation_id": "acc-1", "status": "withdrawn", "settled_by": "GET /accuse",
                                "http": status}
    assert org.methods() == ["DELETE", "GET"]
    assert accuse.accusations("final") == []


@pytest.mark.parametrize("status", [404, 409])
def test_a_refused_delete_that_get_still_lists_raises_and_the_accusation_stands(data_dir, status):
    org = Organiser(delete=status)
    sent_one(org)
    with pytest.raises(accuse.AccuseError, match=f"HTTP {status}.*still lists it"):
        withdraw(org)
    assert [r["response"]["accusation_id"] for r in accuse.accusations("final")] == ["acc-1"]
    rejected = [r for r in log_rows(data_dir) if r.get("outcome") == "withdraw_rejected"]
    assert len(rejected) == 1 and rejected[0]["http"] == status


def test_a_5xx_on_delete_is_an_unknown_outcome(data_dir):
    org = Organiser(delete=[502, 200])
    sent_one(org)
    with pytest.raises(accuse.WithdrawUnknown, match="HTTP 502"):
        withdraw(org)
    org.calls.clear()
    assert withdraw(org)[0]["status"] == "withdrawn" and org.methods() == ["GET", "DELETE"]


def test_an_unknown_withdrawal_does_not_block_or_confuse_sending_rules(data_dir):
    org = Organiser(delete=["timeout"])
    case, payload = sent_one(org)
    with pytest.raises(accuse.WithdrawUnknown):
        withdraw(org)
    assert accuse.unresolved_unknowns("final") == []  # a withdrawal attempt is not a send attempt
    with pytest.raises(accuse.AccuseRefused, match="standing accusation"):  # it still stands
        accuse.check_send("final", payload, case, approvals=ta.approve(case, payload), allow_final=True, confirm=True)


# ------------------------------------------------------------------ a withdrawn person needs a fresh approval


def server_approval(case, payload, at):
    return [accuse.Approval(fingerprint=accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload),
                            source="server", offline=False, finding_id="F-1", profile="final", at=at)]


def test_a_withdrawn_person_is_not_resent_on_an_approval_from_before_the_withdrawal():
    org = Organiser()
    case, payload = sent_one(org)
    withdraw(org)
    for stale in (server_approval(case, payload, PAST), ta.approve(case, payload)):
        with pytest.raises(accuse.AccuseRefused, match="withdrawn at .* recorded after that withdrawal"):
            accuse.send("final", payload, SETTINGS, case=case, approvals=stale, allow_final=True, confirm=True,
                        transport=org.transport)
    cli_file = [accuse.Approval(fingerprint=ta.approve(case, payload)[0].fingerprint, source="cli", offline=True)]
    with pytest.raises(accuse.AccuseRefused, match="withdrawn"):
        accuse.check_send("final", payload, case, approvals=cli_file, allow_final=True, confirm=True,
                          accept_offline_approval=True)
    assert "POST" not in org.methods()
    accuse.send("final", payload, SETTINGS, case=case, approvals=server_approval(case, payload, FUTURE),
                allow_final=True, confirm=True, transport=org.transport)
    assert org.methods()[-1] == "POST"


def test_replace_is_not_blocked_by_its_own_withdrawal():
    org = Organiser()
    case, payload = sent_one(org)
    changed = {**payload, "transaction_ids": [ta.GHOST_PAY]}
    accuse.replace("final", ta.CULPRIT, changed, SETTINGS, case=case, approvals=ta.approve(case, changed),
                   allow_final=True, confirm=True, transport=org.transport)
    assert org.methods() == ["DELETE", "POST"]
    assert [a["response"]["accusation_id"] for a in accuse.accusations("final")] == ["acc-2"]  # the new one
    assert len(accuse.withdrawn_accusations("final")) == 1


# ------------------------------------------------------------------ the UI's withdrawal requests


def requests_file(tmp_path, *rows, run_id=ta.RUN):
    return ta.write_rows(tmp_path, [ta.row("withdrawal_requested", run_id=run_id, accusation_id=a, finding_id=f)
                                    for a, f in rows], otp=False)


def execute(org, path):
    return accuse.execute_withdrawal_requests("final", SETTINGS, path, allow_final=True, confirm=True,
                                              transport=org.transport)


def test_a_requested_withdrawal_is_executed_once_with_the_row_as_its_authorisation(tmp_path, data_dir):
    org = Organiser()
    sent_one(org)
    path = requests_file(tmp_path, ("acc-1", f"F-{ta.CULPRIT}"))
    assert [r["status"] for r in execute(org, path)] == ["withdrawn"]
    assert org.methods() == ["DELETE"]
    row = next(r for r in log_rows(data_dir) if r.get("outcome") == "withdrawn")
    assert row["authorised_by"] == {"source": "approvals.jsonl", "type": "withdrawal_requested",
                                    "at": "2026-11-29T09:00:00Z", "finding_id": f"F-{ta.CULPRIT}", "run_id": ta.RUN}
    org.calls.clear()
    assert [r["status"] for r in execute(org, path)] == ["already_withdrawn"]
    assert org.calls == []


def test_a_request_naming_an_accusation_we_did_not_send_or_another_finding_is_refused(tmp_path):
    org = Organiser()
    sent_one(org)
    path = requests_file(tmp_path, ("acc-999", f"F-{ta.CULPRIT}"), ("acc-1", "F-p-00000"),
                         (ta.CULPRIT, f"F-{ta.CULPRIT}"))
    results = execute(org, path)
    assert [(r["status"], r["message"]) for r in results] == [
        ("refused", "names no accusation we sent"), ("refused", "the finding does not match the accusation"),
        ("refused", "names no accusation we sent")]
    assert org.calls == []
    assert [r["response"]["accusation_id"] for r in accuse.accusations("final")] == ["acc-1"]


def test_a_failed_request_is_reported_and_retried_on_the_next_run(tmp_path):
    org = Organiser(delete=["timeout", 200])
    sent_one(org)
    path = requests_file(tmp_path, ("acc-1", f"F-{ta.CULPRIT}"))
    first = execute(org, path)
    assert first[0]["status"] == "failed" and "outcome unknown" in first[0]["message"]
    assert [r["status"] for r in execute(org, path)] == ["withdrawn"]


def test_requests_need_final_flags_and_an_intact_file(tmp_path):
    org = Organiser()
    sent_one(org)
    path = requests_file(tmp_path, ("acc-1", f"F-{ta.CULPRIT}"))
    with pytest.raises(accuse.AccuseRefused):
        accuse.execute_withdrawal_requests("final", SETTINGS, path, allow_final=True, transport=org.transport)
    with pytest.raises(accuse.AccuseRefused):
        accuse.execute_withdrawal_requests("practice", SETTINGS, path, allow_final=True, confirm=True,
                                           transport=org.transport)
    path.write_text(path.read_text() + "not json\n")
    with pytest.raises(accuse.ApprovalsDamaged):
        execute(org, path)
    assert org.calls == []


# ------------------------------------------------------------------ the CLI


@pytest.fixture
def cli_org(monkeypatch):
    org = Organiser()
    monkeypatch.setattr(cli, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(accuse, "_client", lambda settings, transport: httpx.Client(
        base_url=settings.base_url, transport=org.transport, headers={"Authorization": "Bearer x"}))
    return org


def test_cli_withdraw_needs_final_and_both_flags(cli_org):
    sent_one(cli_org)
    for argv in (["accuse", "practice", "--withdraw", "acc-1"],
                 ["accuse", "final", "--withdraw", "acc-1", "--allow-final"],
                 ["accuse", "final", "--withdraw", "acc-1", "--confirm"],
                 ["accuse", "final", "--withdraw", "acc-1", "--allow-final", "--confirm", "--send"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 2
    assert cli_org.calls == []


def test_cli_withdraw_by_id_then_again(cli_org, capsys):
    sent_one(cli_org)
    cli.main(["accuse", "final", "--withdraw", "acc-1", "--allow-final", "--confirm"])
    assert "acc-1: withdrawn" in capsys.readouterr().out
    cli.main(["accuse", "final", "--withdraw", ta.CULPRIT, "--allow-final", "--confirm"])
    assert "acc-1: already withdrawn" in capsys.readouterr().out
    assert cli_org.methods() == ["DELETE"]
    with pytest.raises(SystemExit) as exc:
        cli.main(["accuse", "final", "--withdraw", "acc-404", "--allow-final", "--confirm"])
    assert exc.value.code == 1 and "names no accusation we sent" in capsys.readouterr().err


def run_dir(tmp_path, *rows):
    path = requests_file(tmp_path, *rows)
    (tmp_path / "snapshot.json").write_text(json.dumps({"run_id": ta.RUN}))
    return path


def test_cli_withdraw_requested_alone_executes_the_ui_requests(cli_org, tmp_path, capsys, monkeypatch):
    sent_one(cli_org)
    path = run_dir(tmp_path, ("acc-1", f"F-{ta.CULPRIT}"))
    monkeypatch.setattr(cli, "_investigation", lambda *a, **k: pytest.fail("no investigation is needed"))
    cli.main(["accuse", "final", "--withdraw-requested", "--approvals", str(path), "--allow-final", "--confirm"])
    assert "acc-1 (F-p-90001): withdrawn" in capsys.readouterr().out
    assert cli_org.methods() == ["DELETE"]
    with pytest.raises(SystemExit) as exc:  # needs --approvals
        cli.main(["accuse", "final", "--withdraw-requested", "--allow-final", "--confirm"])
    assert exc.value.code == 2


def test_cli_send_executes_the_requests_before_building_any_payload(cli_org, tmp_path, monkeypatch):
    sent_one(cli_org)
    path = run_dir(tmp_path, ("acc-1", f"F-{ta.CULPRIT}"))

    class Stop(Exception):
        pass

    def investigation(*a, **k):
        assert cli_org.methods() == ["DELETE"] and accuse.accusations("final") == []
        raise Stop

    monkeypatch.setattr(cli, "_investigation", investigation)
    with pytest.raises(Stop):
        cli.main(["accuse", "final", "--send", "--approvals", str(path), "--allow-final", "--confirm"])


# ------------------------------------------------------------------ task 46: the whole cycle, server and sender agree


def test_task46_approve_send_withdraw_approve_again_send_once(tmp_path, data_dir):
    """approve -> send -> withdraw -> (the old approval never counts again) -> a fresh explicit approval of the
    current text on the server -> sent once more -> never a third time while it stands."""
    import shutil
    import time

    import test_api as tapi
    from auditclue import adapter

    org = Organiser()
    case, payload, _ = ta.ready_payload()
    case.hypothesis_id, case.person_id = "H-021", "p-99901"  # the golden snapshot's open finding F-004
    run_dir = tmp_path / "run"
    shutil.copytree(tapi.GOLDEN, run_dir, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    snap = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    snap["profile"] = snap["dataset"] = "final"
    finding = next(f for f in snap["findings"] if f["finding_id"] == "F-004")
    finding["accusation"] = {k: payload[k] for k in ("name", "employee_id", "transaction_ids", "document_ids",
                                                     "reasoning")}
    tapi.write_snapshot_dict(run_dir, snap)
    clock = tapi.Clock(time.time() - 120)
    client = tapi.make_client(run_dir, clock)

    def authorise():
        assert client.post("/findings/F-004/review", json={"decision": "approved", "reason": None}).status_code == 200
        code = client.post("/accusations/otp", json={"finding_ids": ["F-004"]})
        assert code.status_code == 200, code.text
        r = client.post("/accusations", json={"finding_ids": ["F-004"], "otp_code": code.json()["offline_code"]})
        assert r.status_code == 202 and r.json()["accusations"][0]["status"] == "authorized", r.text

    def send():
        source = accuse.ApprovalSource(approvals_path=run_dir / "approvals.jsonl", run_id=snap["run_id"])
        return accuse.send("final", payload, SETTINGS, case=case, approvals=source, allow_final=True, confirm=True,
                           accept_offline_approval=True, transport=org.transport)

    authorise()
    assert send()["accusation_id"] == "acc-1"
    assert [r["status"] for r in withdraw(org)] == ["withdrawn"]
    with pytest.raises(accuse.AccuseRefused, match="recorded after that withdrawal"):
        send()  # the approval from before the withdrawal never re-sends the person

    # the next export: the finding is withdrawn, with the time of the withdrawal the sender uses
    since = accuse.last_withdrawal("final", case, payload)
    finding |= {"external_status": "withdrawn", "accusation_id": "acc-1", "withdrawn_at": adapter._ts(since)}
    acc = next(a for a in snap["accusations"] if a["finding_id"] == "F-004")
    acc |= {"accusation_id": "acc-1", "status": "withdrawn", "sent_at": adapter._ts(since)}
    tapi.write_snapshot_dict(run_dir, snap)
    clock.t = time.time() + 5
    view = next(f for f in client.get("/snapshot").json()["findings"] if f["finding_id"] == "F-004")
    assert view["review"]["decision"] is None and view.get("authorization") is None  # the old decision is void
    r = client.post("/accusations/otp", json={"finding_ids": ["F-004"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_approved"  # explicit approval first
    authorise()
    assert send()["accusation_id"] == "acc-2"
    with pytest.raises(accuse.AccuseRefused, match="standing accusation"):
        send()  # sendable once
    assert org.methods().count("POST") == 2


def test_task50_replace_never_resends_the_standing_payload_or_uses_an_older_authorisation():
    org = Organiser()
    case, payload = sent_one(org)
    with pytest.raises(accuse.AccuseRefused, match="already standing"):
        accuse.replace("final", ta.CULPRIT, payload, SETTINGS, case=case, approvals=ta.approve(case, payload),
                       allow_final=True, confirm=True, transport=org.transport)
    changed = {**payload, "transaction_ids": [ta.GHOST_PAY]}
    with pytest.raises(accuse.AccuseRefused, match="predates the standing accusation"):
        accuse.replace("final", ta.CULPRIT, changed, SETTINGS, case=case,
                       approvals=server_approval(case, changed, PAST), allow_final=True, confirm=True,
                       transport=org.transport)
    assert org.methods() == []  # nothing withdrawn, nothing sent
