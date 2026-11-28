"""The adapter (auditclue/adapter.py): pipeline state -> run directory, end to end on the synthetic mini case.

Invented names only (the mini case). No network: every real httpx transport raises and sockets refuse anything but
loopback; the PBC and accuse endpoints are `httpx.MockTransport`s.
"""

import hashlib
import json
import socket
import threading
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
    app = create_app(out, out / "records", out / "documents", Settings(token="", gemini_keys=[]),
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
    app = create_app(out, out / "records", out / "documents", Settings(token="", gemini_keys=[]), twofa_mode="offline")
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
