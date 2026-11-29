"""Auditor promotion (task 19a): a recorded human decision turns a strong candidate into a sendable finding.

The gate never changes: the case stays `strong_candidate`. A `candidate_promoted` row in the server's approvals file,
bound to the case's evidence (`case_fingerprint`) and to the checks the auditor read, lets `build_payload` build an
accusation whose reasoning says which element rests on the auditor's judgement. Sending then needs the same approval
and second-factor rules as any finding. Invented names only; no network (real transports raise, sockets refused).
"""

import json
import re
import socket

import httpx
import pytest

import test_accuse as ta
from auditclue import accuse
from auditclue import run as cli
from auditclue.gate_counters import CounterFact
from auditclue.models import Person
from auditclue.people import PeopleGraph

RUN = "run-1"
KNEW = "that Lior S. Benwick knew the entries were wrong"
TARGET = "a documented target that depended on these entries"
REASON = "The payroll lead confirmed in our interview that only Lior keyed these records and kept the new account."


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
    (tmp_path / "data" / "practice" / "state").mkdir(parents=True)
    (tmp_path / "data" / "final" / "state").mkdir(parents=True)
    return tmp_path / "data"


def strong_case(scheme=None):
    """The ghost-payroll case one element short: contradiction and own benefit, no knowledge (route A). With a
    statement `scheme` the own-benefit component becomes the person's decision (route B without a target)."""
    case, facts, clerk = ta.ghost_case(status="strong_candidate")
    case.components = [c for c in case.components if c.name != "knowledge"]
    if scheme:
        case.hypothesis.scheme = scheme
        case.components[1] = case.components[1].model_copy(update={"name": "decision", "route": "own_journal"})
        case.components.append(ta.comp("knowledge", "Lior S. Benwick signed the record that shows the true state",
                                       [facts[0].fact_id], ["doc-ch1"], [ta.GHOST_PAY], route="held_true_document"))
    cited = {i for c in case.components for i in c.fact_ids}
    case.component_facts = [f for f in facts if f.fact_id in cited]
    case.open_checks = ["Was the record change requested in writing by the payroll lead?"]
    return case, facts, clerk


def promotion(case, reason=REASON, **kw):
    return accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                            case_fingerprint=kw.get("case_fingerprint", accuse.case_fingerprint(case)),
                            promoted_by=kw.get("promoted_by", "Avery Q. Ledgerwood"), reason=reason,
                            acknowledged_checks=kw.get("acknowledged_checks", accuse.promotion_checks(case)),
                            at="2026-11-29T09:00:00Z")


def promoted_built(case, facts, clerk, promo=None):
    promo = promo or promotion(case)
    reasoning = accuse.write_reasoning(case, ta.people(), facts=facts, around=[clerk],
                                       ledger=accuse.ListLedger(ta.LEDGER_ROWS), promotion=promo)
    payload = accuse.build_payload(case, ta.people(), reasoning, facts=facts, received=set(case.received),
                                   ledger=accuse.ListLedger(ta.LEDGER_ROWS), promotion=promo)
    return payload, reasoning


def promo_row(case, *, run_id=RUN, **kw):
    p = promotion(case, **kw)
    return {"v": 1, "type": "candidate_promoted", "run_id": run_id, "at": "2026-11-29T09:00:00Z",
            "hypothesis_id": p.hypothesis_id, "person_id": p.person_id, "case_fingerprint": p.case_fingerprint,
            "promoted_by": p.promoted_by, "reason": p.reason, "acknowledged_checks": p.acknowledged_checks}


def revoke_row(case, *, run_id=RUN):
    return {"v": 1, "type": "candidate_promotion_revoked", "run_id": run_id, "at": "2026-11-29T10:00:00Z",
            "hypothesis_id": case.hypothesis_id, "person_id": case.person_id, "revoked_by": "Avery Q. Ledgerwood",
            "reason": "the interview note was withdrawn"}


def write(tmp_path, rows):
    path = tmp_path / "approvals.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


# ------------------------------------------------------------------ the case's own fingerprint and gaps


def test_case_fingerprint_is_stable_and_changes_with_the_evidence():
    case, _, _ = strong_case()
    again, _, _ = strong_case()
    first = accuse.case_fingerprint(case)
    assert re.fullmatch(r"[0-9a-f]{64}", first) and first == accuse.case_fingerprint(again)
    changes = [
        lambda c: c.components[0].fact_ids.append("f-new"),
        lambda c: c.counter.append(CounterFact(counter_id="cf-1", kind="admission", question="It was an error?")),
        lambda c: c.scheme_entry_ids.append("PR-0099"),
        lambda c: setattr(c, "status", "held"),
        lambda c: c.open_checks.append("Another check?"),
    ]
    for change in changes:
        changed, _, _ = strong_case()
        change(changed)
        assert accuse.case_fingerprint(changed) != first


def test_missing_elements_name_what_the_gate_did_not_find():
    case, _, _ = strong_case()
    assert accuse.missing_elements(case) == ["that Lior S. Benwick knew the entries were wrong"]
    route_b, _, _ = strong_case(scheme="period_shift")
    assert accuse.missing_elements(route_b) == ["a documented target that depended on these entries"]


def test_the_checks_to_acknowledge_are_the_open_checks_and_counter_texts():
    case, _, _ = strong_case()
    case.counter.append(CounterFact(counter_id="cf-ans", kind="admission", question="Did he call it an error?",
                                    answered_by=["f-1"]))
    assert accuse.promotion_checks(case) == ["Was the record change requested in writing by the payroll lead?",
                                             "Did he call it an error?"]


# ------------------------------------------------------------------ payload and reasoning


def test_a_promoted_strong_candidate_gets_a_payload_whose_reasoning_names_the_judgement():
    case, facts, clerk = strong_case()
    payload, reasoning = promoted_built(case, facts, clerk)
    assert case.status == "strong_candidate"  # the gate's status never changes
    assert payload["transaction_ids"] == [ta.GHOST_PAY, ta.GHOST_PAY2] and payload["document_ids"]
    assert reasoning.endswith(f"The auditor's stated reason, in the auditor's own words: {REASON}")  # verbatim, last
    # task 63: what the documents do not establish by themselves, worded as the auditor's conclusion
    assert f"They do not by themselves establish {KNEW}; that conclusion, and that Lior S. Benwick is responsible, is " \
           "the auditor's, for the reason given below." in reasoning
    assert reasoning.count("is the auditor's") == 1 and "No document shows" not in reasoning
    assert not accuse.FORBIDDEN.search(reasoning)
    assert "_" not in re.sub(r"[\w.-]*\d[\w.-]*", "", reasoning)  # no internal names
    assert "Avery" not in reasoning  # the auditor's own name is not sent
    assert 50 <= len(reasoning) <= accuse.MAX_REASONING
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    assert fp == accuse.approval_fingerprint(case.hypothesis_id, case.person_id, promoted_built(case, facts, clerk)[0])


def test_route_b_says_no_document_shows_the_target():
    case, facts, clerk = strong_case(scheme="period_shift")
    _, reasoning = promoted_built(case, facts, clerk)
    assert "They do not by themselves establish a documented target that depended on these entries; that conclusion, " \
           "and that Lior S. Benwick is responsible, is the auditor's, for the reason given below." in reasoning


def test_without_a_promotion_a_strong_candidate_gets_no_payload():
    case, facts, clerk = strong_case()
    reasoning = accuse.write_reasoning(case, ta.people(), facts=facts, around=[clerk])
    with pytest.raises(ValueError):
        accuse.build_payload(case, ta.people(), reasoning, facts=facts, received=set(case.received))


def test_a_promotion_lapses_when_the_evidence_changes():
    case, facts, clerk = strong_case()
    promo = promotion(case)
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promo}) is promo
    case.components[0].summary += " and a second account"
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promo}) is None
    with pytest.raises(ValueError):
        promoted_built(case, facts, clerk, promo)


def test_a_promotion_for_another_case_never_builds():
    case, facts, clerk = strong_case()
    other = promotion(case).model_copy(update={"person_id": ta.CLERK})
    with pytest.raises(ValueError):
        promoted_built(case, facts, clerk, other)


def test_an_incomplete_acknowledgement_is_not_a_promotion():
    case, facts, clerk = strong_case()
    promo = promotion(case, acknowledged_checks=[])
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promo}) is None
    with pytest.raises(ValueError):
        promoted_built(case, facts, clerk, promo)


@pytest.mark.parametrize("reason", ["too short to be a reason", "x" * 601, 'He said "yes" in the interview with us all.',
                                    "The payroll lead confirmed it,\nthen left the room for a while.",
                                    "Our confidence is high after the interview with the payroll lead."])
def test_a_reason_must_be_the_auditors_own_plain_words(reason):
    assert accuse.reason_problem(reason)
    case, _, _ = strong_case()
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promotion(case, reason=reason)}) is None


# ------------------------------------------------------------------ never promotable


def _blocking(kind, clears):
    def apply(case):
        case.counter.append(CounterFact(counter_id=f"cf-{kind}", kind=kind, clears=clears, question=f"{kind} question"))
    return apply


def _no_established(case):
    for f in case.component_facts:
        f.needs_review = True


def _no_link(case):
    case.component_facts = [f.model_copy(update={"resolution": "id_unknown"}) for f in case.component_facts]
    case.supporting = []


NEVER = {
    "reversal or void": _blocking("reversal", True),
    "payee-is-holder household": _blocking("household", False),
    "same name, different person": _blocking("same_name", False),
    "timely disclosure": _blocking("declared_interest", True),
    "an admission it was an error": _blocking("admission", False),
    "cleared": lambda c: setattr(c, "status", "cleared"),
    "held": lambda c: setattr(c, "status", "held"),
    "open": lambda c: setattr(c, "status", "open"),
    "ready (no promotion needed)": lambda c: setattr(c, "status", "ready"),
    "zero established components": _no_established,
    "no components at all": lambda c: setattr(c, "components", []),
    "no established person link": _no_link,
    "no scheme entries": lambda c: setattr(c, "scheme_entry_ids", []),
    "no held document": lambda c: setattr(c, "received", []),
}


@pytest.mark.parametrize("name", list(NEVER))
def test_never_promotable(name):
    case, facts, clerk = strong_case()
    NEVER[name](case)
    assert accuse.promotion_refusals(case, ta.people())
    promo = promotion(case)  # even a record bound to the current evidence and checks
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promo}) is None
    with pytest.raises(ValueError):
        promoted_built(case, facts, clerk, promo)


def test_a_person_without_an_employee_number_is_not_promotable():
    case, _, _ = strong_case()
    people = PeopleGraph([Person(person_id=ta.CULPRIT, employee_no="", name="Lior S. Benwick", title="HR")], [], [], [])
    assert any("employee number" in r for r in accuse.promotion_refusals(case, people))
    assert not accuse.promotion_refusals(case, ta.people())


def test_an_answered_counter_fact_does_not_block():
    case, _, _ = strong_case()
    case.counter.append(CounterFact(counter_id="cf-r", kind="reversal", clears=True, question="Was it reversed?",
                                    answered_by=["f-ledger"]))
    assert not accuse.promotion_refusals(case, ta.people())


# ------------------------------------------------------------------ the approvals file


def test_promotion_rows_are_read_and_a_later_revocation_wins(tmp_path):
    case, _, _ = strong_case()
    path = write(tmp_path, [promo_row(case)])
    promos = accuse.load_promotions(path, RUN)
    assert promos[(case.hypothesis_id, case.person_id)].reason == REASON
    assert accuse.load_approvals(approvals_path=path, run_id=RUN) == []  # a promotion is never an approval
    assert accuse.load_promotions(write(tmp_path, [promo_row(case), revoke_row(case)]), RUN) == {}
    again = accuse.load_promotions(write(tmp_path, [promo_row(case), revoke_row(case), promo_row(case)]), RUN)
    assert (case.hypothesis_id, case.person_id) in again
    assert accuse.load_promotions(write(tmp_path, [promo_row(case, run_id="run-0")]), RUN) == {}


@pytest.mark.parametrize("damage", ["missing key", "unknown key", "checks not a list", "empty reason"])
def test_a_damaged_promotion_row_is_damage(tmp_path, damage):
    case, _, _ = strong_case()
    r = promo_row(case)
    if damage == "missing key":
        del r["acknowledged_checks"]
    elif damage == "unknown key":
        r["extra"] = 1
    elif damage == "checks not a list":
        r["acknowledged_checks"] = "all"
    else:
        r["reason"] = "  "
    with pytest.raises(accuse.ApprovalsDamaged):
        accuse.load_promotions(write(tmp_path, [r]), RUN)
    with pytest.raises(accuse.ApprovalsDamaged):
        accuse.load_approvals(approvals_path=write(tmp_path, [r]), run_id=RUN)


# ------------------------------------------------------------------ sending: the same rules as any finding


def authorised_file(tmp_path, case, payload, *, extra=(), mode="vonage", verified=True, profile="practice"):
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    rows = [promo_row(case), *extra]
    if verified:
        rows.append({"v": 1, "type": "otp_consumed", "run_id": RUN, "at": "2026-11-29T09:05:00Z",
                     "challenge_id": "c-1", "reason": "verified"})
    rows.append({"v": 1, "type": "accusation_authorized", "run_id": RUN, "at": "2026-11-29T09:06:00Z",
                 "batch_id": "B-1", "profile": profile, "twofa_mode": mode, "twofa_verified": verified,
                 "challenge_id": "c-1" if verified else None, "finding_ids": ["F-1"], "fingerprints": {"F-1": fp}})
    return write(tmp_path, rows)


def test_an_authorised_promoted_finding_is_sent_once_with_a_mock_transport(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    source = accuse.ApprovalSource(approvals_path=authorised_file(tmp_path, case, payload), run_id=RUN)
    calls = []
    accuse.send("practice", payload, ta.SETTINGS, case=case, approvals=source, transport=ta.transport(calls))
    assert [c.url.path for c in calls] == ["/api/practice/accuse"] and json.loads(calls[0].content) == payload


def test_a_promoted_case_without_a_promotion_row_is_refused_even_if_authorised(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    path = authorised_file(tmp_path, case, payload)
    path.write_text("".join(line + "\n" for line in path.read_text().splitlines()[1:]))  # drop the promotion
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.send("practice", payload, ta.SETTINGS, case=case,
                    approvals=accuse.ApprovalSource(approvals_path=path, run_id=RUN), transport=ta.transport(calls))
    with pytest.raises(accuse.AccuseRefused, match="promot"):  # a plain list of approvals carries no promotion
        accuse.send("practice", payload, ta.SETTINGS, case=case, approvals=ta.approve(case, payload),
                    transport=ta.transport(calls))
    assert calls == []


def test_a_revoked_promotion_is_not_sendable(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    path = authorised_file(tmp_path, case, payload, extra=[revoke_row(case)])
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.send("practice", payload, ta.SETTINGS, case=case,
                    approvals=accuse.ApprovalSource(approvals_path=path, run_id=RUN), transport=ta.transport(calls))
    assert calls == []


def test_a_revocation_appended_after_loading_stops_the_send(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    path = authorised_file(tmp_path, case, payload)
    source = accuse.ApprovalSource(approvals_path=path, run_id=RUN)
    assert source.promotions()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(revoke_row(case)) + "\n")
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.send("practice", payload, ta.SETTINGS, case=case, approvals=source, transport=ta.transport(calls))
    assert calls == []


def test_a_lapsed_promotion_is_not_sendable(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    source = accuse.ApprovalSource(approvals_path=authorised_file(tmp_path, case, payload), run_id=RUN)
    case.counter.append(CounterFact(counter_id="cf-new", kind="admission", question="A new letter?"))
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.send("practice", payload, ta.SETTINGS, case=case, approvals=source, transport=ta.transport([]))


def test_a_payload_without_the_auditors_reason_is_refused(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    plain = {**payload, "reasoning": payload["reasoning"].replace(REASON, "something else entirely, said nowhere")}
    source = accuse.ApprovalSource(approvals_path=authorised_file(tmp_path, case, plain), run_id=RUN)
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.send("practice", plain, ta.SETTINGS, case=case, approvals=source, transport=ta.transport([]))


def test_on_final_a_promoted_finding_needs_the_same_approval_and_second_factor(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    calls = []

    def final(path, **kw):
        return accuse.send("final", payload, ta.SETTINGS, case=case, allow_final=True, confirm=True,
                           approvals=accuse.ApprovalSource(approvals_path=path, run_id=RUN),
                           transport=ta.transport(calls), **kw)

    only_promoted = write(tmp_path, [promo_row(case)])
    with pytest.raises(accuse.AccuseRefused, match="server authorisation"):
        final(only_promoted)
    offline = authorised_file(tmp_path, case, payload, mode="offline", verified=False, profile="final")
    with pytest.raises(accuse.AccuseRefused, match="second factor"):
        final(offline)
    practice = authorised_file(tmp_path, case, payload, profile="practice")
    with pytest.raises(accuse.AccuseRefused, match="recorded for practice"):
        final(practice)
    with pytest.raises(accuse.AccuseRefused, match="allow_final"):
        accuse.send("final", payload, ta.SETTINGS, case=case, transport=ta.transport(calls),
                    approvals=accuse.ApprovalSource(approvals_path=authorised_file(tmp_path, case, payload,
                                                                                   profile="final"), run_id=RUN))
    assert calls == []
    final(authorised_file(tmp_path, case, payload, profile="final"))
    assert len(calls) == 1


# ------------------------------------------------------------------ the CLI: cases promote / revoke-promotion


class FakeInv:
    def __init__(self, cases, people, dataset="practice"):
        self.cases, self.people, self.dataset = cases, people, dataset
        self.closed = False

    def prepare(self):
        return {}

    def close(self):
        self.closed = True


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    case, facts, clerk = strong_case()
    run_dir = tmp_path / "out" / "practice"
    run_dir.mkdir(parents=True)
    (run_dir / "snapshot.json").write_text(json.dumps({"run_id": RUN}), encoding="utf-8")
    inv = FakeInv([case, clerk], ta.people())
    monkeypatch.setattr(cli, "_investigation", lambda args, **kw: inv)

    def never(*a, **k):
        raise AssertionError("promotion must never send or authorise anything")

    monkeypatch.setattr(accuse, "send", never)
    monkeypatch.setattr(accuse, "_post", never)
    monkeypatch.setattr(accuse, "_client", never)
    return case, run_dir, inv


def promote_argv(case, run_dir, *extra, reason=REASON):
    return ["cases", "promote", "practice", "--hypothesis", case.hypothesis_id, "--person", case.person_id,
            "--by", "Avery Q. Ledgerwood", "--reason", reason, "--run-dir", str(run_dir), *extra]


def rows_of(run_dir):
    path = run_dir / "approvals.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_cli_promote_prints_every_check_and_records_one_row(cli_env, monkeypatch, capsys):
    case, run_dir, inv = cli_env
    monkeypatch.setattr("builtins.input", lambda prompt="": "700001")
    cli.main(promote_argv(case, run_dir, "--ack-all"))
    out = capsys.readouterr().out
    assert "Was the record change requested in writing by the payroll lead?" in out
    assert "that Lior S. Benwick knew the entries were wrong" in out and "nothing was sent" in out.lower()
    rows = rows_of(run_dir)
    assert len(rows) == 1 and rows[0]["type"] == "candidate_promoted" and rows[0]["run_id"] == RUN
    assert rows[0]["reason"] == REASON and rows[0]["case_fingerprint"] == accuse.case_fingerprint(case)
    assert rows[0]["acknowledged_checks"] == accuse.promotion_checks(case)
    assert accuse.load_promotions(run_dir / "approvals.jsonl", RUN)
    assert accuse.load_approvals(approvals_path=run_dir / "approvals.jsonl", run_id=RUN) == []
    assert inv.closed
    assert not list((run_dir.parent.parent / "data").rglob("accusations*.jsonl"))  # no accusation log was touched
    # promoting the same evidence again is refused
    with pytest.raises(SystemExit):
        cli.main(promote_argv(case, run_dir, "--ack-all"))
    assert len(rows_of(run_dir)) == 1


@pytest.mark.parametrize("why", ["no --ack-all", "wrong employee number", "short reason", "blocking counter",
                                 "no snapshot", "damaged approvals"])
def test_cli_promote_refusals_write_nothing(cli_env, monkeypatch, capsys, why):
    case, run_dir, _ = cli_env
    expected = {"no --ack-all": "--ack-all", "wrong employee number": "not confirmed", "short reason": "30 characters",
                "blocking counter": "cannot be promoted", "no snapshot": "run_id", "damaged approvals": "damaged"}[why]
    monkeypatch.setattr("builtins.input", lambda prompt="": "700009" if why == "wrong employee number" else "700001")
    extra = [] if why == "no --ack-all" else ["--ack-all"]
    reason = "too short" if why == "short reason" else REASON
    if why == "blocking counter":
        case.counter.append(CounterFact(counter_id="cf-h", kind="household", question="Same household?"))
    if why == "no snapshot":
        (run_dir / "snapshot.json").unlink()
    if why == "damaged approvals":
        (run_dir / "approvals.jsonl").write_text('{"v": 1\n')
    before = (run_dir / "approvals.jsonl").read_text() if (run_dir / "approvals.jsonl").exists() else None
    with pytest.raises(SystemExit):
        cli.main(promote_argv(case, run_dir, *extra, reason=reason))
    after = (run_dir / "approvals.jsonl").read_text() if (run_dir / "approvals.jsonl").exists() else None
    assert after == before
    assert expected in capsys.readouterr().err


def test_cli_revoke_promotion(cli_env, monkeypatch):
    case, run_dir, _ = cli_env
    monkeypatch.setattr("builtins.input", lambda prompt="": "700001")
    with pytest.raises(SystemExit):  # nothing to revoke yet
        cli.main(["cases", "revoke-promotion", "practice", "--hypothesis", case.hypothesis_id, "--person",
                  case.person_id, "--by", "Avery Q. Ledgerwood", "--reason", "withdrawn", "--run-dir", str(run_dir)])
    cli.main(promote_argv(case, run_dir, "--ack-all"))
    cli.main(["cases", "revoke-promotion", "practice", "--hypothesis", case.hypothesis_id, "--person",
              case.person_id, "--by", "Avery Q. Ledgerwood", "--reason", "withdrawn", "--run-dir", str(run_dir)])
    assert [r["type"] for r in rows_of(run_dir)] == ["candidate_promoted", "candidate_promotion_revoked"]
    assert accuse.load_promotions(run_dir / "approvals.jsonl", RUN) == {}


def test_the_plain_cases_command_still_parses(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli, "cmd_cases", lambda args: seen.update(dataset=args.dataset, status=args.status))
    cli.main(["cases", "practice", "--status", "strong_candidate"])
    assert seen == {"dataset": "practice", "status": "strong_candidate"}


# ------------------------------------------------------------------ fix round 1 (review 1: I1-I4, minors)


def auth_rows(case, payload, *, profile="final", fid="F-1", mode="vonage", verified=True):
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    rows = [{"v": 1, "type": "otp_consumed", "run_id": RUN, "at": "2026-11-29T09:05:00Z", "challenge_id": "c-1",
             "reason": "verified"}] if verified else []
    return rows + [{"v": 1, "type": "accusation_authorized", "run_id": RUN, "at": "2026-11-29T09:06:00Z",
                    "batch_id": "B-1", "profile": profile, "twofa_mode": mode, "twofa_verified": verified,
                    "challenge_id": "c-1" if verified else None, "finding_ids": [fid], "fingerprints": {fid: fp}}]


def try_send(tmp_path, case, payload, rows, *, dataset="final", preview=False, **kw):
    path = write(tmp_path, rows)
    approved = None
    if preview:
        approved = tmp_path / "preview.json"
        approved.write_text(json.dumps([accuse.preview_record(case, payload)]), encoding="utf-8")
    calls = []
    try:
        accuse.send(dataset, payload, ta.SETTINGS, case=case, allow_final=True, confirm=True, transport=ta.transport(calls),
                    approvals=accuse.ApprovalSource(approvals_path=path, approved_file=approved, run_id=RUN), **kw)
        return "sent", calls
    except accuse.AccuseRefused as exc:
        return str(exc), calls


@pytest.mark.parametrize("dataset, kw", [("practice", {}), ("final", {}), ("final", {"accept_offline_approval": True})])
def test_i1_a_preview_file_never_approves_a_promoted_case(tmp_path, dataset, kw):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    outcome, calls = try_send(tmp_path, case, payload, [promo_row(case)], dataset=dataset, preview=True, **kw)
    assert outcome != "sent" and "server authorisation" in outcome and calls == []


def test_i1_a_list_approval_from_a_preview_never_approves_a_promoted_case():
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    promo = promotion(case)
    cli_approval = [accuse.Approval(fingerprint=accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload),
                                    source="cli", offline=True)]
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="server authorisation"):
        accuse.send("practice", payload, ta.SETTINGS, case=case, approvals=cli_approval, transport=ta.transport(calls),
                    promotions={(case.hypothesis_id, case.person_id): promo})
    assert calls == []


def test_i1_on_final_an_offline_server_authorisation_never_sends_a_promoted_case(tmp_path):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    rows = [promo_row(case), *auth_rows(case, payload, mode="offline", verified=False)]
    outcome, calls = try_send(tmp_path, case, payload, rows, accept_offline_approval=True)
    assert outcome != "sent" and "second factor" in outcome and calls == []
    outcome, calls = try_send(tmp_path, case, payload, [promo_row(case), *auth_rows(case, payload)])
    assert outcome == "sent" and len(calls) == 1


def full_route_b(single_document=False):
    case, facts, clerk = strong_case(scheme="period_shift")
    case.components.append(ta.comp("motive", "a bonus plan pays on the quarter's revenue", [facts[0].fact_id],
                                   ["doc-ch1"], [ta.GHOST_PAY], route="target_motive"))
    if single_document:
        for c in case.components:
            c.document_ids = ["doc-ch1"]
    cited = {i for c in case.components for i in c.fact_ids}
    case.component_facts = [f for f in facts if f.fact_id in cited]
    return case, facts, clerk


INTERNAL = re.compile(r"reviewed method|second document backing|route|target_motive|statement-scheme|capped|gate|"
                      r"\bB[123]\b|held_true|self_dealing|own_benefit|cross", re.IGNORECASE)


def test_i2_route_b_with_every_element_says_plainly_what_rests_on_judgement():
    case, facts, clerk = full_route_b()
    assert not accuse.promotion_refusals(case, ta.people())
    labels = accuse.missing_elements(case)
    assert labels and not any(INTERNAL.search(x) for x in labels)
    _, reasoning = promoted_built(case, facts, clerk)
    tail = reasoning[reasoning.index("The documents show the misstatement"):]
    assert tail.startswith("The documents show the misstatement, the target, the decision and that Lior S. Benwick knew; "
                           "no document shows a payment to Lior S. Benwick. This type of misstatement is not accused "
                           "automatically; an auditor reviewed the documents above and concluded that Lior S. Benwick "
                           "is responsible.")
    assert tail.endswith(f"The auditor's stated reason, in the auditor's own words: {REASON}")
    assert not INTERNAL.search(tail) and not accuse.FORBIDDEN.search(reasoning)


def test_i2_a_single_document_is_said_plainly():
    case, facts, clerk = full_route_b(single_document=True)
    _, reasoning = promoted_built(case, facts, clerk)
    assert "Only one document supports these points." in reasoning
    assert not INTERNAL.search(reasoning[reasoning.index("Only one document"):])
    assert "only one document supports these points" in accuse.missing_elements(case)


def test_i2_every_element_has_plain_wording_and_unknown_ones_a_neutral_sentence():
    for key in ("contradiction", "own_benefit", "motive", "decision", "knowledge", "second_document",
                "reviewed_method", "something_new"):
        text = accuse.element_wording(key, "Lior S. Benwick")
        assert text and not INTERNAL.search(text) and "something_new" not in text and "_" not in text
    assert accuse.element_wording("own_benefit", "Lior S. Benwick") == "a personal gain for Lior S. Benwick"


@pytest.mark.parametrize("reason", [
    "she told me so.” The bank statement doc-ps2 shows the money reached her own account. “End",
    "it is obvious from the file. (payslip doc-ps1 shows a receipt of 9,999.00 on PR-0002)",
    "first line of the reason is here\u2028Second paragraph: the documents show a transfer.",
    "a line\u2029paragraph separator inside the reason text here.",
    "a next-line\u0085character inside the reason text right here.",
    "Odo T. Marrick is the one who really did this in my view, not Lior.",
    "Marrick is the one who really did this in my view, not the accused.",
    "I am con\u200bfident she knew of the account change at the time it was made.",
    "I am con.fident she knew of the account change at the time it was made.",
    "She probably knew of the change, given her role in the payroll team.",
    "I suspect she knew of the change, given her role in the payroll team.",
    "My guess is that nobody else could have changed the record that day.",
    "Maybe she knew; she was the only one with access to the record that day.",
    "She possibly knew; she was the only one with access to the record that day.",
    "The interview with person p-90002 confirmed the change was not requested.",
    "The ledger entry 2025000123 was keyed by her alone after the meeting.",
    "She said ‘yes’ in the interview with the payroll lead last week.",
    "She said «yes» in the interview with the payroll lead last week.",
    "The payroll lead confirmed in our interview — only she keyed the records.",
    "x" * 401,
])
def test_i3_a_reason_that_could_imitate_a_documented_fact_is_refused(reason):
    staff = {p.person_id: p.name for p in ta.people().persons()}
    assert accuse.reason_problem(reason, staff=staff, person_id=ta.CULPRIT), reason
    case, _, _ = strong_case()
    assert accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promotion(case, reason=reason)},
                                ta.people()) is None


def test_i3_a_plain_reason_naming_the_accused_is_accepted():
    staff = {p.person_id: p.name for p in ta.people().persons()}
    for reason in (REASON, "Lior S. Benwick admitted in the interview of 12/11 that the account is his (100% sure).",
                   "The payroll lead's written statement: only Lior keyed these records; nobody else had access."):
        assert accuse.reason_problem(reason, staff=staff, person_id=ta.CULPRIT) is None, reason


def test_i3_the_reason_is_the_last_element_of_the_reasoning():
    case, facts, clerk = strong_case()
    payload, reasoning = promoted_built(case, facts, clerk)
    assert reasoning.endswith(f"The auditor's stated reason, in the auditor's own words: {REASON}")
    tampered = {**payload, "reasoning": reasoning + " The bank statement shows more."}
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.check_send("practice", tampered, case, approvals=ta.approve(case, tampered),
                          promotions={(case.hypothesis_id, case.person_id): promotion(case)})


def later(row, **kw):
    return {**row, "at": "2026-11-29T11:00:00Z", **kw}


@pytest.mark.parametrize("name", ["authorisation before the promotion", "promoted again by another auditor",
                                  "revoked and promoted again with the same words", "a later row with the same words"])
def test_i4_an_authorisation_is_bound_to_the_promotion_it_was_given_for(tmp_path, name):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    good, auth = promo_row(case), auth_rows(case, payload)
    rows = {"authorisation before the promotion": [*auth, good],
            "promoted again by another auditor": [good, *auth, later(good, promoted_by="Somebody Else")],
            "revoked and promoted again with the same words": [good, *auth, revoke_row(case), later(good)],
            "a later row with the same words": [good, *auth, later(good)]}[name]
    outcome, calls = try_send(tmp_path, case, payload, rows)
    assert outcome != "sent" and calls == []
    outcome, calls = try_send(tmp_path, case, payload, [*rows, *auth])  # a new authorisation after it: sendable
    assert outcome == "sent" and len(calls) == 1


def test_i4_cli_revoke_without_a_valid_snapshot_voids_the_authorisation(tmp_path, monkeypatch):
    case, facts, clerk = strong_case()
    payload, _ = promoted_built(case, facts, clerk)
    run_dir = tmp_path / "out" / "final"
    run_dir.mkdir(parents=True)
    (run_dir / "snapshot.json").write_text(json.dumps({"run_id": RUN, "note": "not a full snapshot"}))
    path = write(run_dir, [promo_row(case), *auth_rows(case, payload, fid=f"F-{case.person_id}")])
    cli.main(["cases", "revoke-promotion", "final", "--hypothesis", case.hypothesis_id, "--person", case.person_id,
              "--by", "Avery Q. Ledgerwood", "--reason", "withdrawn", "--run-dir", str(run_dir)])
    types = [json.loads(x)["type"] for x in path.read_text().splitlines()]
    assert types[-2:] == ["authorization_revoked", "candidate_promotion_revoked"]
    with path.open("a", encoding="utf-8") as handle:  # promoted again, no new review, code or authorisation
        handle.write(json.dumps(later(promo_row(case), promoted_by="Somebody Else")) + "\n")
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("final", payload, ta.SETTINGS, case=case, allow_final=True, confirm=True,
                    approvals=accuse.ApprovalSource(approvals_path=path, run_id=RUN), transport=ta.transport(calls))
    assert calls == []


def test_m1_the_scheme_is_part_of_the_case_fingerprint():
    case, _, _ = strong_case()
    before = accuse.case_fingerprint(case)
    case.hypothesis.scheme = "period_shift"
    assert accuse.case_fingerprint(case) != before


def test_m2_the_person_link_must_be_a_component_fact():
    case, _, _ = strong_case()
    linked = [f for f in case.component_facts if f.person_id == case.person_id]
    case.supporting = [f.model_copy() for f in linked]
    case.component_facts = [f.model_copy(update={"resolution": "id_unknown"}) if f.person_id == case.person_id else f
                            for f in case.component_facts]
    assert any("links this person" in r for r in accuse.promotion_refusals(case, ta.people()))
