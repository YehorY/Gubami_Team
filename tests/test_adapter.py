"""The adapter (auditclue/adapter.py): pipeline state -> run directory, end to end on the synthetic mini case.

Invented names only (the mini case). No network: every real httpx transport raises and sockets refuse anything but
loopback; the PBC and accuse endpoints are `httpx.MockTransport`s.
"""

import hashlib
import json
import socket
import threading
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import minicase
from auditclue import accuse, adapter
from auditclue import run as cli
from auditclue.api import create_app
from auditclue.api import fingerprint as server_fingerprint
from auditclue.config import Settings
from auditclue.contract import EVENT_ADAPTER, Finding, Snapshot, check_references, records_view_url
from auditclue.loop import Investigation
from test_loop import CLAIM_LEAD, CULPRIT, CLERK, FakeLlm, FakePbc, _claim_entry

SETTINGS = Settings(token="tok-adapter-secret", gemini_keys=["gem-adapter-secret"], base_url="https://example.test")
JSON = {"content-type": "application/json"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse_http(self, request):  # noqa: ANN001
        raise AssertionError(f"network call attempted: {request.method} {request.url}")

    real_connect = socket.socket.connect

    def loopback_only(self, address, *a, **k):  # noqa: ANN001
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(address, tuple) and host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"socket connect attempted: {address}")
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_http)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)


def copy_records(target: Path) -> None:
    """The mini case's records plus an index.csv in the records zip's layout (CRLF, no preamble)."""
    source = minicase._ROOT / "practice" / "records"
    rows = ["path,kind,subject ids,title"]
    for path in sorted(p for p in source.rglob("*.csv") if p.is_file()):
        rel = path.relative_to(source).as_posix()
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_bytes(path.read_bytes())
        rows.append(f"{rel},{rel.split('/')[0]},all,{rel}")
    (target / "index.csv").write_bytes(("\r\n".join(rows) + "\r\n").encode())


@pytest.fixture
def mini(tmp_path_factory, tmp_path, monkeypatch):
    with minicase.session(tmp_path_factory, *minicase.insert_entries(_claim_entry)) as db:
        monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))
        copy_records(tmp_path / "data" / "practice" / "records")
        yield db, tmp_path


def investigation(db, pbc, **kw):
    return Investigation("practice", SETTINGS, unit_cap=kw.pop("unit_cap", 20), db=db,
                         transport=httpx.MockTransport(pbc.handler), extra_leads=[CLAIM_LEAD], llm=FakeLlm(), **kw)


def with_strong_candidate(inv) -> str:
    """Promote one open case of a person with no ready case to strong_candidate (what the gate does for a case
    with every component but one personnel file), so the export must show it without a sendable accusation."""
    ready = {c.person_id for c in inv.cases if c.status == "ready"}
    case = next(c for c in inv.cases if c.status == "open" and c.person_id not in ready | {CLERK} and c.person_id)
    case.status = "strong_candidate"
    case.reasons = ["only one of the two personnel files is held"]
    return case.person_id


@pytest.fixture
def run(mini):
    """A real investigation run on the mini case (ready, cleared, open; one case promoted to strong_candidate),
    exported once."""
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.prepare()
    inv.run()
    strong = with_strong_candidate(inv)
    out = root / "out" / "practice"
    result = adapter.export(inv, out)
    yield inv, out, result, strong, pbc
    inv.close()


def snapshot_of(out: Path) -> dict:
    return json.loads((out / "snapshot.json").read_text(encoding="utf-8"))


def events_of(out: Path) -> list[dict]:
    return [json.loads(line) for line in (out / "run.jsonl").read_text(encoding="utf-8").splitlines()]


def documented_fingerprint(finding: dict) -> str:
    """The formula exactly as written in API_CONTRACT.md "Approval hash"."""
    a = finding["accusation"]
    return hashlib.sha256(json.dumps(
        {"hypothesis_id": finding["hypothesis_id"], "person_id": finding["person_id"],
         "accusation": {"name": a["name"], "employee_id": a["employee_id"], "transaction_ids": a["transaction_ids"],
                        "document_ids": a["document_ids"], "reasoning": a["reasoning"]}},
        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


# --- shape and references ------------------------------------------------------------------


def test_export_validates_and_resolves(run):
    inv, out, result, _, _ = run
    data = snapshot_of(out)
    snap = Snapshot.model_validate(data)
    assert data["contract_version"] == "0.3" and data["dataset"] == "practice" and data["profile"] == "practice"
    assert adapter.problems(snap, out / "records") == []
    # the only check_references remark: the accusation carries the employee number the API wants, not the person id
    numbers = {n.person_id: n.employee_no for n in snap.nodes if n.kind == "person"}
    for p in check_references(snap, records_root=out / "records"):
        assert "accusation.employee_id" in p
    for f in snap.findings:
        assert f.accusation.employee_id == numbers[f.person_id]
    lines = events_of(out)
    assert [e["seq"] for e in lines] == list(range(1, len(lines) + 1))
    for line in lines:
        EVENT_ADAPTER.validate_python(line)
        assert line["run_id"] == data["run_id"]
    assert lines[0]["type"] == "run_start" and lines[1]["type"] == "stage0"
    assert result.snapshot_written and result.events_appended == len(lines)


def test_every_cited_id_and_file_is_in_the_run_directory(run):
    _, out, _, _, _ = run
    data = snapshot_of(out)
    served = [d for d in data["documents"] if d["document_id"]]
    assert served
    for d in served:
        path = out / "documents" / d["filename"]
        assert path.is_file() and not path.is_symlink()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == d["sha256"]
        assert d["view_url"] == f"/documents/{d['document_id']}"
    assert (out / "records" / "index.csv").is_file()
    for h in data["hypotheses"]:
        for ev in h["supporting_evidence"] + h["counter_evidence"]:
            if ev["ref"]["type"] in ("row", "passage"):
                assert (out / "records" / ev["ref"]["file"]).is_file()
                assert ev["ref"]["view_url"] == records_view_url(ev["ref"]["file"])
    entries = {e["entry_id"] for e in data["entries"]}
    for e in events_of(out):
        for x in e.get("entry_ids", []):
            assert x in entries, e


def test_every_text_traces_to_the_pipeline(run):
    inv, out, _, _, _ = run
    data = snapshot_of(out)
    known = set()
    for c in inv.cases:
        known |= {item.summary for item in c.evidence()} | {k.question for k in c.counter}
        known |= {m.description for m in c.hypothesis.mismatches}
    from auditclue.cases import CaseFile

    for h in adapter._all_hypotheses(inv):  # hypotheses with no candidate yet show their ledger signals
        bare = CaseFile(person_id="", hypothesis_id=h.hypothesis_id, lead_id="", hypothesis=h)
        known |= {item.summary for item in bare.evidence()} | {m.description for m in h.mismatches}
    for h in data["hypotheses"]:
        for ev in h["supporting_evidence"] + h["counter_evidence"]:
            assert ev["summary"] in known or any(ev["summary"].startswith(k) for k in known), ev["summary"]
            if ev["ref"]["type"] == "field" and ev["ref"]["document_value"] is not None:
                assert any(f.quote == ev["ref"]["document_value"] for f in inv.facts)
        for p in h["persons"]:
            if "not_responsible_reason" in p:
                case = next(c for c in inv.cases if c.person_id == p["person_id"]
                            and c.hypothesis_id == h["hypothesis_id"])
                assert p["not_responsible_reason"] == case.not_to_blame.strip() and case.status == "cleared"


# --- states, findings, fingerprints -----------------------------------------------------------


def test_states_findings_and_candidates(run):
    inv, out, _, strong, _ = run
    data = snapshot_of(out)
    states = {h["state"] for h in data["hypotheses"]}
    assert {"READY_FOR_REVIEW", "SUSPICION"} <= states
    statuses = {c.status for c in inv.cases}
    assert {"ready", "open", "strong_candidate"} <= statuses
    assert [f["person_id"] for f in data["findings"]] == [CULPRIT]
    nodes = {n["node_id"]: n for n in data["nodes"]}
    assert nodes[CULPRIT]["state"] == "READY_FOR_REVIEW"
    assert nodes[CLERK]["state"] == "UNFLAGGED"  # the clerk who only keyed entries stays grey
    assert nodes[strong]["state"] == "SUSPICION"
    # a strong candidate is shown as a candidate with its reason, never with a sendable accusation
    assert strong not in {f["person_id"] for f in data["findings"]}
    hyp = next(h for h in data["hypotheses"] if any(p["person_id"] == strong for p in h["persons"])
               and any(c.person_id == strong and c.status == "strong_candidate" and c.hypothesis_id == h["hypothesis_id"]
                       for c in inv.cases))
    assert any("strong candidate" in g and strong in g for g in hyp["gaps"])
    # one accusation row per finding, not sent yet
    assert [(a["finding_id"], a["status"]) for a in data["accusations"]] == [(f["finding_id"], "not_sent")
                                                                            for f in data["findings"]]


def test_cleared_person_carries_the_gates_reason_and_evidence(run):
    inv, out, _, _, _ = run
    data = snapshot_of(out)
    cleared = [c for c in inv.cases if c.status == "cleared"]
    assert cleared, "the mini case clears someone (a declared interest)"
    with_reason = [(h, p) for h in data["hypotheses"] for p in h["persons"] if "not_responsible_reason" in p]
    assert with_reason
    for h, p in with_reason:
        ids = {e["evidence_id"]: e for e in h["counter_evidence"]}
        assert p["not_responsible_evidence_ids"] and set(p["not_responsible_evidence_ids"]) <= set(ids)
        assert all(ids[i]["ref"]["type"] in ("row", "field", "passage") for i in p["not_responsible_evidence_ids"])
    open_people = {(c.hypothesis_id, c.person_id) for c in inv.cases if c.status != "cleared"}
    for h in data["hypotheses"]:
        for p in h["persons"]:
            if (h["hypothesis_id"], p["person_id"]) in open_people:
                assert "not_responsible_reason" not in p


def test_declared_interest_is_a_declared_link_with_its_register_date(run):
    _, out, _, _, _ = run
    data = snapshot_of(out)
    links = [(e, link) for e in data["edges"] for link in e["hidden_links"] if link.get("declared") is True]
    assert links
    evidence = {ev["evidence_id"]: ev for h in data["hypotheses"] for ev in h["supporting_evidence"] + h["counter_evidence"]}
    for edge, link in links:
        ref = evidence[link["evidence_id"]]["ref"]
        assert ref["type"] == "row" and ref["file"].startswith("disclosures/") and ref["row"] >= 1
        assert link["declared_on"] == ref["row_key"]
        assert "declared_late" in link


def test_finding_is_the_payload_build_payload_makes_and_one_fingerprint(run):
    inv, out, _, _, _ = run
    data = snapshot_of(out)
    built = {cases[0].person_id: (cases, payload) for cases, payload in cli.ready_payloads(inv)}
    for f in data["findings"]:
        cases, payload = built[f["person_id"]]
        assert f["hypothesis_id"] == cases[0].hypothesis_id
        assert f["accusation"] == {"name": payload["name"], "employee_id": payload.get("employee_id", ""),
                                   "transaction_ids": payload["transaction_ids"],
                                   "document_ids": payload["document_ids"], "reasoning": payload["reasoning"]}
        ours = accuse.approval_fingerprint(f["hypothesis_id"], f["person_id"], payload)
        assert ours == documented_fingerprint(f) == server_fingerprint(Finding.model_validate(f))
        assert f["verification_status"] == "passed" and f["external_status"] == "not_accused"


# --- idempotence, append-only log, atomic writes ----------------------------------------------


def test_reexport_is_idempotent(run):
    inv, out, _, _, _ = run
    snap_bytes = (out / "snapshot.json").read_bytes()
    log_bytes = (out / "run.jsonl").read_bytes()
    again = adapter.export(inv, out)
    assert not again.snapshot_written and again.events_appended == 0
    assert (out / "snapshot.json").read_bytes() == snap_bytes
    assert (out / "run.jsonl").read_bytes() == log_bytes
    assert not [p for p in out.rglob("*.tmp")]


def test_new_work_appends_and_never_renumbers(mini):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.prepare()
    out = root / "out" / "practice"
    adapter.export(inv, out)  # before anything was requested
    first = (out / "run.jsonl").read_text(encoding="utf-8").splitlines()
    assert not any(json.loads(line)["type"] == "request" for line in first)
    inv.step()
    adapter.export(inv, out)
    second = (out / "run.jsonl").read_text(encoding="utf-8").splitlines()
    assert second[:len(first)] == first and len(second) > len(first)
    added = [json.loads(line) for line in second[len(first):]]
    types = [e["type"] for e in added]
    assert "request" in types and "documents" in types and "state_change" in types
    request = next(e for e in added if e["type"] == "request")
    assert request["selection_reason"] == inv._log_lines()[-1]["choice"]["reason"]
    assert request["budget_spent"] == 1 and request["units"] == 1
    assert any(e["type"] == "ranking" and e["step"] == request["step"] for e in added[:added.index(request)])
    snap = snapshot_of(out)
    assert snap["step"] == request["step"] and snap["budget"]["spent"] == 1
    req = snap["requests"][0]
    assert req["request_id"] == request["request_id"] and req["api_request_id"] == "r-1"
    inv.close()


def test_snapshot_writes_are_atomic(run):
    inv, out, _, _, _ = run
    target = out / "snapshot.json"
    stop = threading.Event()
    torn = []

    def reader():
        while not stop.is_set():
            try:
                json.loads(target.read_text(encoding="utf-8"))
            except FileNotFoundError:
                torn.append("missing")
            except ValueError:
                torn.append("torn")

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for _ in range(15):
            adapter.export(inv, out, force=True)
    finally:
        stop.set()
        thread.join()
    assert torn == []
    assert not [p for p in out.rglob("*.tmp")]


def test_an_invalid_snapshot_writes_nothing(run, monkeypatch):
    inv, out, _, _, _ = run
    before = {p: p.read_bytes() for p in (out / "snapshot.json", out / "run.jsonl")}
    real = adapter.build

    def broken(*a, **k):
        data, ctx = real(*a, **k)
        data["findings"][0]["hypothesis_id"] = "H-does-not-exist"
        return data, ctx

    monkeypatch.setattr(adapter, "build", broken)
    with pytest.raises(adapter.ExportError):
        adapter.export(inv, out, force=True)
    assert {p: p.read_bytes() for p in before} == before


def test_no_secret_or_absolute_path_is_exported(run):
    _, out, _, _, _ = run
    for name in ("snapshot.json", "run.jsonl"):
        text = (out / name).read_text(encoding="utf-8")
        assert "tok-adapter-secret" not in text and "gem-adapter-secret" not in text
        assert str(out.parent.parent) not in text and "/tmp/" not in text and "/home/" not in text


# --- the API server over the exported directory, and the sender's approvals --------------------


def test_server_serves_the_export_and_its_approval_is_what_the_sender_accepts(run):
    inv, out, _, _, pbc = run
    app = create_app(out, out / "records", out / "documents", Settings(token="", gemini_keys=[]), no_auth=True,
                     twofa_mode="offline")
    client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    snap = client.get("/snapshot").json()
    Snapshot.model_validate(snap)
    assert client.get("/runlog").status_code == 200
    for d in snap["documents"]:
        if d["document_id"]:
            assert client.get(d["view_url"]).status_code == 200
    assert client.get("/records/index.csv").status_code == 200
    finding = snap["findings"][0]
    assert finding["fingerprint"] == documented_fingerprint(finding)
    r = client.post(f"/findings/{finding['finding_id']}/review", headers=JSON,
                    json={"decision": "approved", "reason": None, "fingerprint": finding["fingerprint"]})
    assert r.status_code == 200, r.text
    r = client.post("/accusations", headers=JSON, json={"finding_ids": [finding["finding_id"]], "otp_code": None})
    assert r.status_code == 202, r.text

    approvals = accuse.load_approvals(approvals_path=out / "approvals.jsonl", run_id=snap["run_id"])
    cases, payload = next((c, p) for c, p in cli.ready_payloads(inv) if c[0].person_id == finding["person_id"])
    approval = accuse.check_send("practice", payload, cases[0], also=cases[1:], approvals=approvals)
    assert approval.source == "server" and approval.profile == "practice"
    changed = {**payload, "reasoning": payload["reasoning"] + " Changed after the approval."}
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.check_send("practice", changed, cases[0], also=cases[1:], approvals=approvals)

    # an authorised, unsent finding shows as approved for submission in the next export
    adapter.export(inv, out)
    hyp = next(h for h in snapshot_of(out)["hypotheses"] if h["hypothesis_id"] == finding["hypothesis_id"])
    assert hyp["state"] == "APPROVED_FOR_SUBMISSION"

    # sending (mock transport) -> the next export shows the sent accusation and the practice verdict
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"accusation_id": "acc-mini-1", "recorded": True, "correct": True, "found": 1,
                                         "culprits": 1, "wrong": 0, "entries_matched": 1, "entries_cited": 1,
                                         "message": "Correct."})

    accuse.send("practice", payload, inv.settings, case=cases[0], also=cases[1:], approvals=approvals,
                transport=httpx.MockTransport(handler))
    assert [c.url.path for c in calls] == ["/api/practice/accuse"]
    adapter.export(inv, out)
    data = snapshot_of(out)
    f = next(x for x in data["findings"] if x["finding_id"] == finding["finding_id"])
    assert f["external_status"] == "accused" and f["accusation_id"] == "acc-mini-1"
    row = next(a for a in data["accusations"] if a["finding_id"] == finding["finding_id"])
    assert row["status"] == "sent" and row["practice_result"]["correct"] is True and row["sent_at"]
    hyp = next(h for h in data["hypotheses"] if h["hypothesis_id"] == finding["hypothesis_id"])
    assert hyp["state"] == "ACCUSED"
    events = events_of(out)
    assert any(e["type"] == "accusation" and e["accusation_id"] == "acc-mini-1" for e in events)
    assert any(e["type"] == "review_decision" and e["finding_id"] == finding["finding_id"] for e in events)
    chain = {}
    for e in events:
        if e["type"] == "state_change":
            assert e["from"] == chain.get(e["hypothesis_id"], "SUSPICION"), e
            chain[e["hypothesis_id"]] = e["to"]
    assert chain[finding["hypothesis_id"]] == "ACCUSED"
    assert pbc.accuse_calls == 0  # the export and the server never called the accuse endpoint


def test_a_withdrawn_accusation_shows_as_withdrawn_in_the_next_export(run):
    """Task 34: after the organisers withdrew an accusation we sent, the snapshot says so and the run log carries the
    withdrawal. Task 46: the finding can be approved again, explicitly and after the withdrawal, and the next export
    shows it approved for submission (the decision from before the withdrawal never counts)."""
    inv, out, _, _, _ = run
    cases, payload = cli.ready_payloads(inv)[0]
    pid = cases[0].person_id
    log = out.parent.parent / "data" / "practice" / "state" / accuse.LOG_NAME
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:  # what accuse.send and accuse.withdraw write
        handle.write(json.dumps({"at": "2026-11-29T11:30:00+00:00", "attempt_id": "a-1", "person_id": pid,
                                 "payload": payload, "outcome": "recorded", "http": 200,
                                 "approval": {"source": "server", "offline": False},
                                 "response": {"accusation_id": "acc-w-1", "recorded": True}}) + "\n")
        handle.write(json.dumps({"at": "2026-11-29T12:00:00+00:00", "withdrawn_at": "2026-11-29T12:00:00+00:00",
                                 "accusation_id": "acc-w-1", "withdraw_attempt_id": "w-1", "person_id": pid,
                                 "http": 200, "outcome": "withdrawn", "response_body": {}}) + "\n")
    adapter.export(inv, out)
    data = snapshot_of(out)
    Snapshot.model_validate(data)
    f = next(x for x in data["findings"] if x["person_id"] == pid)
    assert f["external_status"] == "withdrawn" and f["accusation_id"] == "acc-w-1"
    assert f["withdrawn_at"] == "2026-11-29T12:00:00Z"  # task 46: the time the sender's rule uses
    row = next(a for a in data["accusations"] if a["finding_id"] == f["finding_id"])
    assert row["status"] == "withdrawn" and row["accusation_id"] == "acc-w-1" and row["sent_at"]
    assert next(h for h in data["hypotheses"] if h["hypothesis_id"] == f["hypothesis_id"])["state"] == "WITHDRAWN"
    events = events_of(out)
    kinds = [(e["type"], e.get("accusation_id")) for e in events if e["type"] in ("accusation", "withdrawal")]
    assert kinds == [("accusation", "acc-w-1"), ("withdrawal", "acc-w-1")]
    for line in events:
        EVENT_ADAPTER.validate_python(line)
    adapter.export(inv, out)  # idempotent: no second withdrawal event
    assert sum(1 for e in events_of(out) if e["type"] == "withdrawal") == 1
    after = datetime(2026, 11, 29, 13, 0, tzinfo=UTC).timestamp()  # task 46: the auditor approves after it
    client = TestClient(create_app(out, out / "records", out / "documents", Settings(token="", gemini_keys=[]),
                                   no_auth=True, twofa_mode="offline", clock=lambda: after),
                        base_url="http://127.0.0.1")
    served = next(x for x in client.get("/snapshot").json()["findings"] if x["finding_id"] == f["finding_id"])
    r = client.post(f"/findings/{f['finding_id']}/review", headers=JSON,
                    json={"decision": "approved", "reason": None, "fingerprint": served["fingerprint"]})
    assert r.status_code == 200, r.text
    code = client.post("/accusations/otp", headers=JSON, json={"finding_ids": [f["finding_id"]]}).json()
    r = client.post("/accusations", headers=JSON,
                    json={"finding_ids": [f["finding_id"]], "otp_code": code["offline_code"]})
    assert r.status_code == 202, r.text
    adapter.export(inv, out)
    data = snapshot_of(out)
    f = next(x for x in data["findings"] if x["person_id"] == pid)
    assert f["external_status"] == "withdrawn"  # until it is sent again
    assert next(h for h in data["hypotheses"] if h["hypothesis_id"] == f["hypothesis_id"])["state"] == \
        "APPROVED_FOR_SUBMISSION"


# --- the loop and the CLI call the same export ---------------------------------------------------


def test_the_loop_exports_after_prepare_and_after_every_batch(mini):
    db, root = mini
    pbc = FakePbc()
    out = root / "out" / "practice"
    inv = investigation(db, pbc, export_dir=out)
    inv.prepare()
    assert (out / "snapshot.json").is_file()
    assert not any(e["type"] == "request" for e in events_of(out))
    inv.step()
    assert any(e["type"] == "request" for e in events_of(out))
    assert snapshot_of(out)["budget"]["spent"] == 1
    inv.close()


def test_the_export_command(monkeypatch, tmp_path):
    seen = {}

    def fake(dataset, out_dir, **kw):
        seen.update(dataset=dataset, out=out_dir)
        return adapter.ExportResult(out_dir=Path(out_dir), snapshot_written=True, events_appended=0, seconds=0.0,
                                    counts={"persons": 0})

    monkeypatch.setattr(adapter, "export_dataset", fake)
    monkeypatch.setattr(cli, "load_settings", lambda: Settings(token="", gemini_keys=[]))
    cli.main(["export", "practice", "--out", str(tmp_path / "x")])
    assert seen == {"dataset": "practice", "out": tmp_path / "x"}


def test_a_counter_fact_without_a_citable_source_stays_visible_as_a_gap(run):
    from auditclue.gate_counters import CounterFact

    inv, out, _, _, _ = run
    case = next(c for c in inv.cases if c.status == "open")
    case.counter.append(CounterFact(counter_id="cf-test", kind="llm_explanation",
                                    question="An innocent explanation the reviewer must check.", ref={}))
    adapter.export(inv, out)
    hyp = next(h for h in snapshot_of(out)["hypotheses"] if h["hypothesis_id"] == case.hypothesis_id)
    assert any("An innocent explanation the reviewer must check." in g for g in hyp["gaps"])


# --- task 19a: an auditor's promotion of a strong candidate -----------------------------------------

PROMOTION_REASON = "The stores supervisor confirmed in writing that the culprit kept the extra claim on purpose."


def demote_culprit(inv):
    """The culprit one element short: every ready case of theirs loses its knowledge component and becomes a strong
    candidate (what the gate gives route A without knowledge). Returns the first such case."""
    cases = [c for c in inv.cases if c.person_id == CULPRIT and c.status == "ready"]
    for c in cases:
        c.status = "strong_candidate"
        c.components = [x for x in c.components if x.name != "knowledge"]
    return cases[0]


def promote_body(cand, **kw):
    return {"person_id": cand["person_id"], "promoted_by": "Avery Q. Ledgerwood", "reason": PROMOTION_REASON,
            "acknowledged_checks": list(cand["checks"]), "case_fingerprint": cand["case_fingerprint"],
            "employee_no": cand["employee_no"], **kw}


def client_for(out):
    app = create_app(out, out / "records", out / "documents", Settings(token="", gemini_keys=[]), no_auth=True, twofa_mode="offline")
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


def test_a_promoted_strong_candidate_becomes_a_flagged_finding_and_lapses_with_its_evidence(run):
    inv, out, _, _, pbc = run
    case = demote_culprit(inv)
    adapter.export(inv, out)
    data = snapshot_of(out)
    assert CULPRIT not in {f["person_id"] for f in data["findings"]}  # never a finding by itself
    cand = next(c for c in data["candidates"] if c["person_id"] == CULPRIT and c["hypothesis_id"] == case.hypothesis_id)
    assert cand["promotable"] and not cand["refusals"] and not cand["promoted"]
    assert cand["missing_elements"] == accuse.missing_elements(case) and len(cand["missing_elements"]) == 1
    assert cand["missing_elements"][0].endswith("knew the entries were wrong")
    assert cand["checks"] == accuse.promotion_checks(case)
    assert cand["case_fingerprint"] == accuse.case_fingerprint(case)

    client = client_for(out)
    r = client.post(f"/candidates/{case.hypothesis_id}/promote", headers=JSON, json=promote_body(cand))
    assert r.status_code == 200, r.text
    assert accuse.load_approvals(approvals_path=out / "approvals.jsonl", run_id=data["run_id"]) == []
    assert pbc.accuse_calls == 0

    adapter.export(inv, out)
    data = snapshot_of(out)
    f = next(x for x in data["findings"] if x["person_id"] == CULPRIT)
    assert f["promoted"] is True and f["missing_elements"] == accuse.missing_elements(case)
    assert f["promotion"]["reason"] == PROMOTION_REASON and f["promotion"]["promoted_by"] == "Avery Q. Ledgerwood"
    assert f["hypothesis_id"] == case.hypothesis_id and f["accusation"]["reasoning"].endswith(PROMOTION_REASON)
    assert not accuse.FORBIDDEN.search(f["accusation"]["reasoning"])
    hyp = next(h for h in data["hypotheses"] if h["hypothesis_id"] == case.hypothesis_id)
    assert hyp["state"] == "READY_FOR_REVIEW"
    assert next(c for c in data["candidates"] if c["hypothesis_id"] == case.hypothesis_id
                and c["person_id"] == CULPRIT)["promoted"] is True
    assert adapter.problems(Snapshot.model_validate(data), out / "records") == []
    fp = documented_fingerprint(f)
    again = adapter.export(inv, out)  # stable: same evidence, same finding, same approval hash
    assert not again.snapshot_written and documented_fingerprint(
        next(x for x in snapshot_of(out)["findings"] if x["person_id"] == CULPRIT)) == fp

    # the normal path applies unchanged: review -> code -> authorise; the sender checks the promotion again
    snap = client.get("/snapshot").json()
    served = next(x for x in snap["findings"] if x["person_id"] == CULPRIT)
    assert served["promoted"] is True and served["fingerprint"] == fp
    assert next(c for c in snap["candidates"] if c["person_id"] == CULPRIT
                and c["hypothesis_id"] == case.hypothesis_id)["promotion"]["current"] is True
    assert client.post(f"/findings/{served['finding_id']}/review", headers=JSON,
                       json={"decision": "approved", "reason": None, "fingerprint": fp}).status_code == 200
    assert client.post("/accusations", headers=JSON,
                       json={"finding_ids": [served["finding_id"]], "otp_code": None}).status_code == 202
    source = accuse.ApprovalSource(approvals_path=out / "approvals.jsonl", run_id=snap["run_id"])
    built = {c[0].person_id: (c, p) for c, p in cli.ready_payloads(inv, promotions=source.promotions())}
    cases, payload = built[CULPRIT]
    assert accuse.approval_fingerprint(cases[0].hypothesis_id, CULPRIT, payload) == fp
    approval = accuse.check_send("practice", payload, cases[0], approvals=source.load(), promotions=source.promotions())
    assert approval.source == "server"
    adapter.export(inv, out)
    hyp = next(h for h in snapshot_of(out)["hypotheses"] if h["hypothesis_id"] == case.hypothesis_id)
    assert hyp["state"] == "APPROVED_FOR_SUBMISSION"

    # the evidence changes: the promotion lapses, the finding disappears and the sender refuses
    case.components[0].summary += " (and a second receipt)"
    adapter.export(inv, out)
    data = snapshot_of(out)
    assert CULPRIT not in {x["person_id"] for x in data["findings"]}
    hyp = next(h for h in data["hypotheses"] if h["hypothesis_id"] == case.hypothesis_id)
    assert hyp["state"] == "SUSPICION"
    snap = client.get("/snapshot").json()
    assert next(c for c in snap["candidates"] if c["person_id"] == CULPRIT
                and c["hypothesis_id"] == case.hypothesis_id)["promotion"]["current"] is False
    with pytest.raises(accuse.AccuseRefused, match="promot"):
        accuse.check_send("practice", payload, case, approvals=source.load(), promotions=source.promotions())
    assert pbc.accuse_calls == 0


def test_never_promotable_candidates_carry_their_refusals(run):
    inv, out, _, strong, _ = run
    case = demote_culprit(inv)
    from auditclue.gate_counters import CounterFact

    case.counter.append(CounterFact(counter_id="cf-rev", kind="reversal", clears=True,
                                    question="The claim was reversed on the next payroll run."))
    adapter.export(inv, out)
    data = snapshot_of(out)
    cand = next(c for c in data["candidates"] if c["person_id"] == CULPRIT and c["hypothesis_id"] == case.hypothesis_id)
    assert not cand["promotable"] and any("reversal" in r for r in cand["refusals"])
    client = client_for(out)
    r = client.post(f"/candidates/{case.hypothesis_id}/promote", headers=JSON, json=promote_body(cand))
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_promotable"
    assert not (out / "approvals.jsonl").exists() or not (out / "approvals.jsonl").read_text()
    # a cleared person on a hypothesis is not a candidate at all
    cleared = next(c for c in inv.cases if c.status == "cleared")
    r = client.post(f"/candidates/{cleared.hypothesis_id}/promote", headers=JSON,
                    json={**promote_body(cand), "person_id": cleared.person_id})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_promotable"
    # every strong candidate is listed (the fixture's own one too), with refusals when it lacks the basics
    assert strong in {c["person_id"] for c in data["candidates"]}


# --- additions 2026-11-28: severity per case, display order, frontend keys ------------------------


def test_every_finding_and_candidate_carries_its_severity(run):
    inv, out, _, strong, _ = run
    data = snapshot_of(out)
    entries = {e["entry_id"]: e for e in data["entries"]}
    rows = adapter._ledger(inv.db, sorted(entries))
    items = [f["severity"] for f in data["findings"]] + [c["severity"] for c in data["candidates"]]
    assert data["findings"] and data["candidates"] and len(items) == len(data["findings"]) + len(data["candidates"])
    for f in data["findings"]:
        assert f["severity"]["documented_entries"] == sorted(f["accusation"]["transaction_ids"])
    for sev in items:
        documented, further = sev["documented_entries"], sev["extent_entries"]
        assert not set(documented) & set(further)
        assert set(documented) | set(further) <= set(entries)  # every severity entry is in entries[]
        once = adapter.counted_once({e: rows[e] for e in documented})
        assert sev["documented_amount"] == round(sum(rows[e]["amount"] for e in once), 2)
        assert sev["entry_count"] == len(set(documented) | set(further))
        dates = sorted(rows[e]["date"] for e in documented + further)
        assert (sev["period_first"], sev["period_last"]) == ((dates[0], dates[-1]) if dates else (None, None))
        assert sev["band"] in adapter.BANDS and sev["band_basis"]
        assert sev["exposure"] >= sev["documented_amount"]
        assert sev["sentence"].startswith(f"Documented {sev['documented_amount']:,.2f} over {len(documented)} entr")


def test_extent_entries_are_exactly_what_the_extent_sentence_counts(run):
    inv, out, _, _, _ = run
    data = snapshot_of(out)
    facts = {f.fact_id: f for f in inv.facts}
    built = {cases[0].person_id: cases for cases, _ in cli.ready_payloads(inv)}
    for f in data["findings"]:
        cases = built[f["person_id"]]
        for c in cases:
            for fact in c.component_facts:
                facts.setdefault(fact.fact_id, fact)
        text = accuse.extent_sentence(cases[0], inv.people, facts, f["accusation"]["transaction_ids"],
                                      also=cases[1:], ledger=accuse.DbLedger(inv.db))
        m = adapter.EXTENT_COUNT.search(text or "")
        assert len(f["severity"]["extent_entries"]) == (int(m.group(1)) if m else 0)


def test_the_extent_comes_from_accuse_extent_entries(run, monkeypatch):
    """The adapter does not re-derive the extent: it shows what `accuse.extent_entries` returns (task 34 part B)."""
    inv, out, _, _, _ = run
    data = snapshot_of(out)
    seen = []

    def fake(case, people, by_id, cited, also=(), ledger=None):
        seen.append(case.person_id)
        return sorted(cited)[:1]  # an entry that is also documented: counted once

    monkeypatch.setattr(accuse, "extent_entries", fake)
    adapter.export(inv, out, force=True)
    after = snapshot_of(out)
    assert {f["person_id"] for f in data["findings"]} <= set(seen)  # candidates are rated the same way
    for f in after["findings"]:
        assert f["severity"]["extent_entries"] == sorted(f["accusation"]["transaction_ids"])[:1]


def test_money_is_counted_once_and_the_band_follows_the_companys_scale():
    rows = {"INV": {"source": "Accounts Payable", "invoice_no": "INV-909549", "memo": "Ostmark inv INV-909549",
                    "amount": 149.96},
            "PAY": {"source": "Cash Disbursements", "invoice_no": "PAYREF-1", "memo": "AP pymt - inv INV-909549",
                    "amount": 149.96},
            "OTHER": {"source": "Accounts Payable", "invoice_no": "INV-1", "memo": "other", "amount": 10.0}}
    assert adapter.counted_once(rows) == ["OTHER", "PAY"]
    assert adapter._sum_once(rows) == 159.96
    assert adapter.band_for(50, 100, None)[0] == "low"
    assert adapter.band_for(500, 100, None)[0] == "medium"
    assert adapter.band_for(5_000, 100, None)[0] == "high"
    assert adapter.band_for(50_000, 100, None)[0] == "very_high"
    assert adapter.band_for(50, 100, 40)[0] == "high"  # at least the person's own approval limit
    assert adapter.band_for(500, 100, 40)[0] == "very_high"  # ten times it
    assert adapter.band_for(50, None, None) == ("low", "50.00; no median entry or approval limit is known, so the "
                                                       "band is low by default")
    band, basis = adapter.band_for(500, 100, float("inf"))
    assert band == "medium" and "approval limit" not in basis


def test_display_order_puts_conclusions_first_and_cleared_last(run):
    _, out, _, _, _ = run
    data = snapshot_of(out)
    hyps = sorted(data["hypotheses"], key=lambda h: h["display_order"])
    assert [h["display_order"] for h in hyps] == list(range(1, len(hyps) + 1))
    groups = [0 if h["state"] in ("ACCUSED", "APPROVED_FOR_SUBMISSION", "READY_FOR_REVIEW") else
              2 if h["state"] == "CLEARED_FOR_HYPOTHESIS" else 1 for h in hyps]
    assert groups == sorted(groups) and groups[0] == 0
    assert all("_statuses" not in h for h in data["hypotheses"])
    described = [h for h in data["hypotheses"] if h["scheme"] in adapter.SCHEME_DESCRIPTIONS]
    assert described and all(h["scheme_description"] == adapter.SCHEME_DESCRIPTIONS[h["scheme"]] for h in described)


def test_frontend_keys_quote_header_line_fields_budget_and_stage0(run):
    from auditclue.contract import passage_found, record_text

    inv, out, _, _, _ = run
    data = snapshot_of(out)
    docs = {d["document_id"]: d for d in data["documents"] if d["status"] == "served"}
    refs = [e["ref"] for h in data["hypotheses"] for e in h["supporting_evidence"] + h["counter_evidence"]]
    quoted = [r for r in refs if r["type"] == "field" and "quote" in r]
    assert quoted
    for r in quoted:
        assert passage_found(r["quote"], record_text(out / "documents" / docs[r["document_id"]]["filename"]))
    rows = [r for r in refs if r["type"] == "row" and r["file"].endswith(".csv")]
    assert rows
    for r in rows:
        lines = (out / "records" / r["file"]).read_bytes().decode("utf-8").splitlines()
        header = lines[r["header_line"]]
        assert header and not lines[r["header_line"] - 1].strip() if r["header_line"] else header
    with_fields = [d for d in docs.values() if d.get("fields")]
    assert with_fields
    facts = [f for f in inv.facts if not f.needs_review and not f.unverified_quote]
    for d in with_fields:
        assert len(d["fields"]) <= adapter.MAX_DOCUMENT_FIELDS
        # task 40: a person's column (Changed by, From, ...) shows the person, not the other column's value
        own = {((f.label or f.kind), (((f.subject_name or f.value) if f.kind in adapter.PERSON_VALUED
                                        else (f.value or f.subject_name)) or "").strip()) for f in facts
               if f.document_id == d["document_id"]}
        assert all((x["field"], x["value"]) in own for x in d["fields"])
    budget = data["budget"]
    assert "control_reserved" not in budget and budget["floor"] == 6
    assert budget["metered_units"] == max(r["server_usage"]["transaction_units"]
                                          for r in adapter._jsonl(Path(inv.state_dir) / "pbc.jsonl"))
    assert data["stage0"]["engine"] == "chDB, embedded ClickHouse" and "leads" in data["stage0"]["timings_seconds"]
    stage0 = next(e for e in events_of(out) if e["type"] == "stage0")
    assert stage0["ledger_lines"] == data["stage0"]["ledger_lines"] and stage0["engine"] == adapter.ENGINE


def test_floor_is_omitted_when_no_number_is_known_and_a_brief_overrides_it(tmp_path):
    assert adapter.people_to_find("final", None) == 20
    (tmp_path / "brief.json").write_text('{"people_to_find": 18}', encoding="utf-8")
    assert adapter.people_to_find("final", tmp_path) == 18
    assert adapter.people_to_find("other", None) is None


def test_header_line_rule(tmp_path):
    path = tmp_path / "r.csv"
    path.write_bytes(b"Record,Staff\r\nSource,\"A, Inc.\"\r\n\r\nPerson ID,Name\r\np-1,A\r\n")
    assert adapter.header_line(path) == 3
    path.write_bytes(b"path,kind\nx,y\n")
    assert adapter.header_line(path) == 0


def test_display_order_rule():
    def row(hid, state, score, statuses=()):
        return {"hypothesis_id": hid, "state": state, "topsis_score": score, "_statuses": set(statuses)}

    rows = [row("H-open-low", "SUSPICION", 0.1, {"open"}), row("H-cleared", "CLEARED_FOR_HYPOTHESIS", 0.9, {"cleared"}),
            row("H-ready-small", "READY_FOR_REVIEW", 0.0), row("H-ready-big", "READY_FOR_REVIEW", 0.0),
            row("H-held", "SUSPICION", 0.8, {"held"}), row("H-strong", "SUSPICION", 0.0, {"strong_candidate"}),
            row("H-accused", "ACCUSED", 0.0), row("H-approved", "APPROVED_FOR_SUBMISSION", 0.0),
            row("H-open-high", "SUSPICION", 0.7, {"open"})]
    adapter.display_order(rows, {"H-ready-big": (-3, -1000.0), "H-ready-small": (-1, -10.0)})
    order = [r["hypothesis_id"] for r in sorted(rows, key=lambda r: r["display_order"])]
    assert order == ["H-accused", "H-approved", "H-ready-big", "H-ready-small", "H-strong", "H-held", "H-open-high",
                     "H-open-low", "H-cleared"]
    assert all("_statuses" not in r for r in rows)


# ---- task 40: viewer keys from the file itself, the cited fact, who the text clears (invented names only)

HISTORY_CSV = (
    "Record,Change history about a ledger entry\n"
    'Source,"Mockridge Fabrication, Inc."\n'
    "Supplier onboarded by,Morgan E. Phantomly (p-99001)\n"
    "\n"
    "Changed at,Changed by,Record,Record type,Field,Old value,New value\n"
    "2025-05-07 17:07,Casey L. Placeholder (p-99002),p-99003,people,record,-,created\n"
    "\n"
    "HR actions on the employee record\n"
    "HR action,Effective on,Amount,Approved by,Reference\n"
    "None recorded,-,-,-,-\n"
)


def _fact(**kw):
    from auditclue.facts import Fact

    return Fact(**{"document_id": "doc-99990000000000000c01", "doc_kind": "entry_change_history", **kw})


def test_csv_cell_reads_row_header_line_and_cell_from_the_file(tmp_path):
    path = tmp_path / "h.csv"
    path.write_text(HISTORY_CSV)
    changed_by = _fact(kind="changed_by", label="Changed by", subject_name="Casey L. Placeholder", value="record",
                       quote="2025-05-07 17:07 | Casey L. Placeholder (p-99002) | p-99003 | people | record | - |",
                       locator='table 1 row 1 col "Changed by"')
    assert adapter.csv_cell(path, changed_by.locator, changed_by) == {
        "header_line": 4, "row": 1, "row_key": "2025-05-07 17:07", "quote": "Casey L. Placeholder (p-99002)"}
    assert adapter.csv_cell(path, 'table "HR actions on the employee record" row 1 col "HR action"') == {
        "header_line": 8, "row": 1, "row_key": "None recorded", "quote": "None recorded"}
    assert adapter.csv_cell(path, 'header "Supplier onboarded by"') == {"quote": "Morgan E. Phantomly (p-99001)"}
    assert adapter.csv_cell(path, 'table 1 row 9 col "Changed by"') == {}
    assert adapter.csv_cell(path, "page 1 line 3") == {}


def test_a_person_column_shows_the_person_not_the_other_columns_value():
    changed_by = _fact(kind="changed_by", label="Changed by", subject_name="Casey L. Placeholder", value="record",
                       quote="x | Casey L. Placeholder (p-99002) | record", locator='table 1 row 1 col "Changed by"')
    amount = _fact(kind="amount", label="Gross pay", subject_name="Casey L. Placeholder", value="10.00",
                   quote="Gross pay: 10.00", locator='table.kv row "Gross pay"')
    assert adapter.document_fields([changed_by, amount]) == [
        {"field": "Changed by", "value": "Casey L. Placeholder", "page": None},
        {"field": "Gross pay", "value": "10.00", "page": None}]
    text = "Changed by Casey L. Placeholder (p-99002) field record"
    assert adapter.verbatim_quote(changed_by, text) == "Casey L. Placeholder"


def test_a_document_ref_takes_document_locator_and_quote_from_the_fact_its_summary_quotes():
    told = _fact(document_id="doc-99990000000000000c02", doc_kind="entry_correspondence", kind="statement",
                 subject_name="Morgan E. Phantomly", value="asks", quote="Please confirm which amount is right.",
                 locator="msg 1 body")
    reply = _fact(document_id="doc-99990000000000000c02", doc_kind="entry_correspondence", kind="statement",
                  subject_name="Casey L. Placeholder", value="confirms", quote="The amounts are as submitted.",
                  locator="msg 2 body")
    account = _fact(document_id="doc-99990000000000000c03", doc_kind="payment_instruction", kind="payee_account",
                    label="Beneficiary account", value="ACCT-999900001111",
                    quote="Beneficiary account: ACCT-999900001111", locator='cell "Beneficiary account"')
    home = _fact(document_id="doc-99990000000000000c04", doc_kind="personnel_file", kind="address",
                 label="Home address", value="1 Mock Lane", quote="Home address: 1 Mock Lane",
                 locator='table.kv row "Home address"')
    facts = {f.fact_id: f for f in (told, reply, account, home)}
    docs = {d: {"filename": f"{d}__x.html"} for d in ("doc-99990000000000000c02", "doc-99990000000000000c03",
                                                      "doc-99990000000000000c04")}
    ctx = adapter._Ctx(inv=None, records=None, facts=facts, docs=docs, entries=set(), persons=set(), notes=[])
    raw = {"type": "document", "document_id": told.document_id, "fact_ids": [told.fact_id, reply.fact_id],
           "locator": told.locator}
    ref = adapter._contract_ref(raw, ctx, 'Casey L. Placeholder was told and asserted: "The amounts are as submitted.".')
    assert (ref["field"], ref["document_value"]) == ("msg 2 body", "The amounts are as submitted.")
    # several documents: the locator, the document and the quote are one fact's, never mixed
    raw = {"type": "document", "document_id": home.document_id,
           "document_ids": [home.document_id, account.document_id], "fact_ids": [account.fact_id, home.fact_id],
           "locator": account.locator}
    ref = adapter._contract_ref(raw, ctx, "payments went to account acct-999900001111")
    assert (ref["document_id"], ref["field"], ref["document_value"]) == (
        account.document_id, 'cell "Beneficiary account"', "Beneficiary account: ACCT-999900001111")
    assert ref["note"] == f"Also in {home.document_id}"


def test_not_to_blame_rows_are_the_sentences_of_the_text_with_their_sources():
    class People:
        def persons(self):
            from types import SimpleNamespace

            return [SimpleNamespace(name="Robin Q. Mockwell", person_id="p-99011"),
                    SimpleNamespace(name="Casey L. Placeholder", person_id="p-99002")]

    docs = {"doc-99990000000000000c05": {"filename": "doc-99990000000000000c05__memo.html"}}
    ctx = adapter._Ctx(inv=None, records=None, facts={}, docs=docs, entries=set(),
                       persons={"p-99010", "p-99011", "p-99002"}, notes=[])
    reasoning = ("Casey L. Placeholder (p-99002) did it.\nWhat the records show:\n1. A fact [doc-99990000000000000c05].\n"
                 "Not to blame: Dana T. Mockford (p-99010): acted on Casey L. Placeholder's written request "
                 "[doc-99990000000000000c05]. Robin Q. Mockwell approved the entries in the ordinary chain; no document "
                 "shows them arranging the payments.")
    rows = adapter.not_to_blame(reasoning, "p-99002", People(), ctx)
    assert [r["person_ids"] for r in rows] == [["p-99010"], ["p-99011"]]
    assert rows[0]["text"].startswith("Dana T. Mockford (p-99010): acted on")
    assert rows[0]["refs"] == [{"type": "field", "document_id": "doc-99990000000000000c05", "page": None,
                                "field": "document", "document_value": None, "registry_value": None}]
    assert rows[1]["refs"] == []
    assert adapter.not_to_blame("No such line.", "p-99002", People(), ctx) == []


def test_every_case_a_finding_covers_points_to_it(run):
    """Task 40: a person's ready cases are merged into one finding; each covered hypothesis names it."""
    snap = json.loads((run[1] / "snapshot.json").read_text())
    covered = {h["hypothesis_id"]: h.get("finding_ids") for h in snap["hypotheses"]}
    for f in snap["findings"]:
        assert f["finding_id"] in covered[f["hypothesis_id"]]
    for h in snap["hypotheses"]:
        if h["state"] in ("READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION", "ACCUSED"):
            assert h.get("finding_ids"), h["hypothesis_id"]
