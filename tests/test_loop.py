"""The investigation loop end to end, offline: mini ledger, mocked PBC documents, fake LLM."""

import hashlib
import json
import re

import httpx
import pytest

import minicase
from auditclue import run as cli
from auditclue.config import Settings
from auditclue.loop import Investigation
from auditclue.models import Lead

SETTINGS = Settings(token="t", gemini_keys=[], base_url="https://example.test")
CLAIM_ENTRY = "EX-0001"
CULPRIT, TELLER, CLERK = "p-005", "p-003", "p-001"  # Yuki Y. Blackford, Cara S. Super, Ann Q. Clerk

STEP_KEYS = {"step", "choice", "documents", "new_facts", "mismatches_added", "ranking_before", "ranking_after",
             "status_changes", "units_used", "timing"}


def _claim_entry(led):
    led.entry("EX-0001", 110, "Expense Claims", "EC-9001", "Expense claim EC-9001 employee 1005", "88.40",
              "EXP 002 Travel", "CASH 001 Cash", preparer=CLERK, approver=TELLER)


def _html(title: str, body: str) -> str:
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body>{body}</body></html>"


def _kv(rows: list[tuple[str, str]]) -> str:
    return "<table class='kv'>" + "".join(f"<tr><th>{k}</th><td><div>{v}</div></td></tr>" for k, v in rows) + "</table>"


CLAIM_FORM = _html("Expense claim form EC-9001", (
    "<h1>Expense claim form</h1>"
    + _kv([("Claim", "EC-9001"), ("Submitted on", "2025-05-20")])
    + _kv([("Claimant", "Yuki Y. Blackford"), ("Employee number", "1005"), ("Person ID", CULPRIT),
           ("Department", "Procurement"), ("Approved by", f"Cara S. Super ({TELLER})"), ("Reimbursed on", "2025-05-28"),
           ("Reimbursed to account", "ACCT-100500"), ("Later adjustments", "None recorded")])
    + "<table class='lines'><thead><tr><th>Line</th><th>Category</th><th>Merchant</th><th>Expense date</th>"
      "<th>Claimed</th><th>Note</th></tr></thead><tbody>"
      "<tr><td>1</td><td>Travel</td><td>Harrowgate Coach Hire</td><td>2025-05-05</td><td>88.40</td><td>-</td></tr>"
      "</tbody></table><table class='totals'><tr class='grand'><th>Total claimed</th><td>USD 88.40</td></tr></table>"))
RECEIPT = _html("Receipt H-55120", (
    "<div class='c'><div class='name'>Harrowgate Coach Hire</div><div>14 Mill Row</div></div>"
    "<table><tr><td>Receipt No.</td><td class='a'>H-55120</td></tr><tr><td>Date</td><td class='a'>5 April 2025</td>"
    "</tr><tr><td>Paid by</td><td class='a'>personal card</td></tr></table>"
    "<table><tr><td>Travel</td><td class='a'>57.00</td></tr></table>"
    "<table><tr class='tot'><td>Tax</td><td class='a'>4.25</td></tr><tr class='tot grand'><td>Total</td>"
    "<td class='a'>USD 61.25</td></tr></table>"))


def _msg(sender, to, when, subject, text):
    return (f"<div class='msg'><div class='mh'><span class='f'>{sender}</span><span class='d'>{when}</span></div>"
            f"<div class='to'>To: {to}</div><div class='subj'>{subject}</div><div class='b'><p>{text}</p></div></div>")


CORRESPONDENCE = _html("Correspondence about a ledger entry EX-0001", (
    "<h1>Correspondence about a ledger entry</h1>"
    + _kv([("Mail archive search", f"EX-0001, EC-9001, {CULPRIT}"), ("Messages found", "2"), ("Further messages", "no")])
    + _msg(f"Cara S. Super ({TELLER})", f"Yuki Y. Blackford ({CULPRIT})", "2025-06-02 09:15", "Your travel claim",
           "The receipt you attached shows a lower total than the amount on your claim. Which figure should we pay?")
    + _msg(f"Yuki Y. Blackford ({CULPRIT})", f"Cara S. Super ({TELLER})", "2025-06-02 16:40",
           "Re: Your travel claim", "I stand by the claim; no change is needed.")))


def _invoice(entry: str) -> str:
    return _html(f"Supplier invoice {entry}", "<h1>Supplier invoice</h1>" + _kv([
        ("Invoice", f"INV-{entry}"), ("Invoice date", "2025-03-01"), ("Prepared by", f"Ann Q. Clerk ({CLERK})"),
        ("Terms", "Net 30 days"), ("Total", "USD 100.00")]))


def documents_for(entry: str) -> list[tuple[str, str, str]]:
    """(filename, content type, content) the mocked document system serves for an entry."""
    if entry == CLAIM_ENTRY:
        return [("claim_form-9001.html", "text/html", CLAIM_FORM),
                ("expense_receipt-9001.1.html", "text/html", RECEIPT),
                ("entry_correspondence-9001.html", "text/html", CORRESPONDENCE)]
    return [(f"supplier_invoice-{entry}.html", "text/html", _invoice(entry))]


class FakePbc:
    def __init__(self):
        self.requested: list[str] = []
        self.files: dict[str, bytes] = {}
        self.accuse_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/accuse" in path:
            self.accuse_calls += 1
            return httpx.Response(500, json={"error": "the loop must never accuse"})
        if path == "/api/practice/pbc":
            ids = json.loads(request.content)["transaction_ids"]
            self.requested += ids
            docs = []
            for entry in ids:
                for filename, ctype, content in documents_for(entry):
                    doc_id = "doc-" + hashlib.sha1(f"{entry}/{filename}".encode()).hexdigest()[:20]
                    self.files[doc_id] = content.encode()
                    docs.append({"document_id": doc_id, "download_path": f"/api/practice/documents/{doc_id}",
                                 "filename": filename, "content_type": ctype, "sha256": None, "bytes": None})
            return httpx.Response(200, json={"documents": docs, "unavailable": [], "dataset_version": "t",
                                             "request_id": f"r-{len(self.requested)}",
                                             "metered": {"transaction_units": len(ids)},
                                             "usage": {"transaction_units": len(self.requested)}})
        if path.startswith("/api/practice/documents/"):
            return httpx.Response(200, content=self.files[path.rsplit("/", 1)[1]])
        return httpx.Response(404, json={"error": "unknown"})


class FakeLlm:
    """Reads each message body as one statement by its sender (what Gemini does for correspondence);
    any other call returns an empty extraction."""

    def __init__(self):
        self.calls = 0

    def extract(self, parts, schema):
        self.calls += 1
        text = "\n".join(p for p in parts if isinstance(p, str))
        facts = [{"kind": "statement", "quote": body.strip(), "value": body.strip(), "message_index": int(index)}
                 for index, body in re.findall(r"Message (\d+)\n(?:.*\n)*?Body: (.*)", text)]
        try:
            return schema.model_validate({"facts": facts})
        except Exception:  # noqa: BLE001 - a schema without facts
            return schema()


CLAIM_LEAD = Lead(lead_id="expense_claims-test", pattern="expense_claims", entry_ids=[CLAIM_ENTRY],
                  counterparties=[], candidate_person_ids=[CULPRIT],
                  proving_document_kinds=["claim_form", "expense_receipt", "entry_correspondence", "personnel_file"],
                  strength=0.95, innocent_checks=[], summary="claims rounded just under the receipt limit",
                  request_entry_id=CLAIM_ENTRY)


@pytest.fixture
def mini(tmp_path_factory, tmp_path, monkeypatch):
    with minicase.session(tmp_path_factory, *minicase.insert_entries(_claim_entry)) as db:
        monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))  # state, documents and logs of this test
        yield db, tmp_path


def investigation(db, pbc, **kw):
    return Investigation("practice", SETTINGS, unit_cap=kw.pop("unit_cap", 20), db=db,
                         transport=httpx.MockTransport(pbc.handler), extra_leads=[CLAIM_LEAD], llm=FakeLlm(), **kw)


def test_run_end_to_end_offline(mini):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    timing = inv.prepare()
    assert {"db", "people", "leads", "read", "crosschecks", "cases"} <= set(timing)
    assert not [c for c in inv.cases if c.status == "ready"]  # nothing held yet

    results = inv.run()
    assert results and results[0].choice["entry_id"] == CLAIM_ENTRY
    by_person = {}
    for case in inv.cases:
        by_person.setdefault(case.person_id, set()).add(case.status)
    assert "ready" in by_person[CULPRIT]
    assert "ready" not in by_person.get(CLERK, set())
    assert any(ch["person_id"] == CULPRIT and ch["to"] == "ready" for ch in results[0].status_changes)
    assert inv.gateway.units_used() == len(set(pbc.requested)) == len(pbc.requested)
    assert pbc.accuse_calls == 0

    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    assert all(r["type"] in ("step", "intent", "stop") for r in rows)
    rows = [r for r in rows if r["type"] != "stop"]  # a dry-batch stop line, when the run ended that way
    lines = [r for r in rows if r["type"] == "step"]
    intents = [r for r in rows if r["type"] == "intent"]
    assert len(intents) == len(lines) == len(results)
    assert all({"strategy", "seed", "unit_cap", "llm", "units_before"} <= set(r) for r in rows)
    assert all("hypothesis_ids" in r["choice"] for r in rows) and [line["step"] for line in lines] == list(range(1, len(results) + 1))
    for line in lines:
        assert STEP_KEYS <= set(line)
        assert {"entry_id", "hypothesis_id", "reason", "score"} <= set(line["choice"])
        assert all({"document_id", "kind", "parsed_by"} <= set(d) for d in line["documents"])
        assert {"request", "read", "crosschecks", "cases"} <= set(line["timing"])
    assert lines[0]["documents"] and lines[0]["new_facts"] > 0
    assert any(m["check"] == "claim_above_receipt" for m in lines[0]["mismatches_added"])

    # a second run resumes from the logs: nothing held is requested again
    before = list(pbc.requested)
    again = investigation(db, pbc)
    more = again.run()
    assert len(set(pbc.requested)) == len(pbc.requested)
    assert again.gateway.units_used() == len(pbc.requested)
    assert more == [] or more[0].step == len(results) + 1
    assert set(before) <= set(pbc.requested)
    assert again.stop_reason


def test_unit_cap_stops_the_run(mini):
    db, _ = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, unit_cap=1)
    results = inv.run()
    assert len(results) == 1 and pbc.requested == [CLAIM_ENTRY]
    assert "unit cap" in inv.stop_reason


def test_dry_run_step_sends_nothing(mini):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, dry_run=True)
    result = inv.step()
    assert result.dry_run and result.choice["entry_id"] == CLAIM_ENTRY
    assert pbc.requested == [] and not (root / "practice" / "state" / "steps.jsonl").exists()


def test_accuse_without_send_sends_nothing(mini, capsys):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.run()
    sent = cli.accuse_ready(inv, send=False, transport=httpx.MockTransport(pbc.handler))
    out = capsys.readouterr().out
    assert sent == [] and pbc.accuse_calls == 0
    assert "Yuki Y. Blackford" in out and CLAIM_ENTRY in out
    assert not (root / "practice" / "state" / "accusations.jsonl").exists()


@pytest.fixture
def offline_cli(tmp_path, monkeypatch):
    """The CLI with a throwaway data dir, an empty token and every socket blocked."""
    import socket

    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "load_settings", lambda: Settings(token="", gemini_keys=[], base_url="https://blocked.test"))

    def refuse(*args, **kwargs):
        raise OSError("network blocked in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    return tmp_path


def test_cli_safety(offline_cli):
    with pytest.raises(SystemExit):
        cli.main(["run", "practice"])  # --unit-cap is mandatory
    for argv in (["run", "final", "--unit-cap", "5"], ["step", "final", "--unit-cap", "5"],
                 ["accuse", "final", "--send"], ["accuse", "final", "--send", "--allow-final"],
                 ["accuse", "practice", "--send"],  # no approval given
                 ["accuse", "final", "--send", "--allow-final", "--confirm"],  # still no approval
                 ["accuse", "practice", "--send", "--approved", "x.json", "--reword"],
                 ["accuse", "practice", "--replace", "p-1", "--approved", "x.json"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(argv)
        assert stop.value.code == 2, argv


def test_investigation_on_final_needs_allow_final(offline_cli):
    with pytest.raises(PermissionError):
        Investigation("final", SETTINGS, unit_cap=5)
    Investigation("final", SETTINGS, unit_cap=0, dry_run=True)  # a dry run may prepare it


def test_accuse_sends_only_the_approved_preview(mini, tmp_path):
    from auditclue import accuse

    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.run()
    preview = tmp_path / "preview.json"
    cli.accuse_ready(inv, out=preview)
    approved = json.loads(preview.read_text())
    assert [p["person_id"] for p in approved] == [CULPRIT]
    approvals = accuse.load_approvals(approved_file=preview)
    sent = []

    def handler(request):
        sent.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"accusations": []})
        return httpx.Response(200, json={"recorded": True, "correct": True, "message": "ok", "accusation_id": "a-1"})

    other = [accuse.Approval(fingerprint="0" * 64, source="cli", offline=False)]  # approves something else
    assert cli.accuse_ready(inv, send=True, approvals=other, transport=httpx.MockTransport(handler)) == []
    assert not [r for r in sent if r.method == "POST"]
    responses = cli.accuse_ready(inv, send=True, approvals=approvals, transport=httpx.MockTransport(handler))
    assert len(responses) == 1 and json.loads(sent[-1].content) == approved[0]["payload"]
    # sending again: one standing accusation per person
    assert cli.accuse_ready(inv, send=True, approvals=approvals, transport=httpx.MockTransport(handler)) == []
    assert len([r for r in sent if r.method == "POST"]) == 1


class FlakyPbc(FakePbc):
    """Download of the claim form fails `fail_downloads` times; `unknown` entries are refused as unknown."""

    def __init__(self, fail_downloads=0, unknown=()):
        super().__init__()
        self.fail_downloads, self.unknown, self.downloads = fail_downloads, set(unknown), []

    def handler(self, request):
        path = request.url.path
        if path == "/api/practice/pbc":
            ids = json.loads(request.content)["transaction_ids"]
            if set(ids) & self.unknown:
                return httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": "no such entry"})
        if path.startswith("/api/practice/documents/"):
            doc_id = path.rsplit("/", 1)[1]
            self.downloads.append(doc_id)
            if self.files[doc_id] == CLAIM_FORM.encode() and self.fail_downloads > 0:
                self.fail_downloads -= 1
                return httpx.Response(404, json={"error": "temporarily missing"})
        return super().handler(request)


def test_a_failed_download_is_retried_and_the_unit_is_not_lost(mini):
    db, root = mini
    pbc = FlakyPbc(fail_downloads=1)
    inv = investigation(db, pbc)
    first = inv.step()
    assert first.requested == [CLAIM_ENTRY] and "download pending" in first.problems[CLAIM_ENTRY]
    assert CLAIM_ENTRY in inv.missing_documents()
    inv.run()
    assert not inv.missing_documents()
    assert any(c.person_id == CULPRIT and c.status == "ready" for c in inv.cases)
    assert pbc.requested.count(CLAIM_ENTRY) == 1 and inv.gateway.units_used() == len(set(pbc.requested))


def test_a_restart_fetches_documents_a_crash_left_behind(mini):
    db, root = mini
    pbc = FlakyPbc(fail_downloads=1)
    inv = investigation(db, pbc)
    inv.step()
    again = investigation(db, pbc)  # a new process: prepare() downloads what is missing before reading
    again.prepare()
    assert not again.missing_documents()
    assert any(c.person_id == CULPRIT and c.status == "ready" for c in again.cases)


def test_a_crash_after_the_request_is_finished_on_restart(mini, monkeypatch):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.prepare()
    monkeypatch.setattr(inv, "_crosscheck", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        inv.step()
    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    assert [r["type"] for r in rows] == ["intent"] and rows[0]["choice"]["entry_id"] == CLAIM_ENTRY
    again = investigation(db, pbc)
    again.prepare()
    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    done = [r for r in rows if r["type"] == "step"]
    assert done[0]["step"] == 1 and done[0]["finished_on_restart"] and done[0]["requested"] == [CLAIM_ENTRY]
    assert pbc.requested == [CLAIM_ENTRY]
    nxt = again.step()
    assert nxt.step == 2 and CLAIM_ENTRY not in nxt.requested


def test_a_refused_entry_is_recorded_and_the_run_continues(mini):
    db, root = mini
    pbc = FlakyPbc(unknown={CLAIM_ENTRY})
    inv = investigation(db, pbc)
    results = inv.run()
    assert results and "refused" in results[0].problems[CLAIM_ENTRY]
    assert len(results) > 1 and CLAIM_ENTRY not in pbc.requested
    assert CLAIM_ENTRY in (root / "practice" / "state" / "refused.jsonl").read_text()
    again = investigation(db, pbc)
    again.prepare()
    assert again.next_choice() is None or again.next_choice().entry_id != CLAIM_ENTRY


def test_cli_refuses_everything_on_a_damaged_approvals_file(offline_cli):
    bad = offline_cli / "approvals.jsonl"
    bad.write_text('{"v": 1, "type": "review"')  # torn last line
    with pytest.raises(SystemExit) as stop:
        cli.main(["accuse", "practice", "--send", "--approvals", str(bad), "--run-id", "r-1"])
    assert stop.value.code == 2
    with pytest.raises(SystemExit) as stop:  # no run id and no snapshot next to the file
        cli.main(["accuse", "practice", "--send", "--approvals", str(bad)])
    assert stop.value.code == 2


def test_a_batch_requests_several_hypotheses_and_rebuilds_once(mini, monkeypatch):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, batch=3)
    inv.prepare()
    builds = []
    original = inv._build
    monkeypatch.setattr(inv, "_build", lambda: builds.append(1) or original())
    result = inv.step()
    assert len(result.choices) == len(result.requested) == 3 and builds == [1]
    assert len({c["hypothesis_id"] for c in result.choices}) == 3
    assert result.choices[0]["entry_id"] == CLAIM_ENTRY
    by_doc = {d["document_id"]: d["entry_ids"] for d in result.documents}
    assert all(len(entries) == 1 for entries in by_doc.values())  # each document keeps its own entry
    assert inv.gateway.units_used() == len(set(pbc.requested)) == 3
    assert any(c.person_id == CULPRIT and c.status == "ready" for c in inv.cases)


def test_batch_one_is_one_entry_per_step(mini):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, batch=1)
    result = inv.step()
    assert len(result.choices) == 1 and pbc.requested == [CLAIM_ENTRY]


def test_person_entries_are_the_persons_own_ledger_entries(mini):
    db, root = mini
    inv = investigation(db, FakePbc())
    inv.prepare()
    assert CLAIM_ENTRY in inv.person_entries(CULPRIT)  # the claim memo names employee 1005
    assert inv.person_entries("p-unknown") == []


def test_motives_reach_the_case_builder(mini, monkeypatch):
    import auditclue.loop as loop_module
    import auditclue.motives as motives

    db, root = mini
    seen = {}
    monkeypatch.setattr(motives, "case_motives", lambda db, case: (["M"], []))
    monkeypatch.setattr(motives, "link_leads", lambda leads, ms, db: (["L"], []))
    original = loop_module.build_cases
    monkeypatch.setattr(loop_module, "build_cases", lambda *a, **kw: seen.update(kw) or original(*a, **{
        k: v for k, v in kw.items() if k not in ("motives", "motive_links")}))
    inv = investigation(db, FakePbc())
    inv.prepare()
    assert seen["motives"] == ["M"] and seen["motive_links"] == ["L"]


def test_a_motives_failure_is_a_note_not_a_stop(mini, monkeypatch):
    import auditclue.motives as motives

    db, root = mini
    monkeypatch.setattr(motives, "case_motives", lambda db, case: (_ for _ in ()).throw(RuntimeError("bad record")))
    inv = investigation(db, FakePbc())
    inv.prepare()
    assert inv.cases and any("motives" in n and "bad record" in n for n in inv.notes)


def test_gap_requests_are_counted_from_the_log(mini):
    db, root = mini
    state = root / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "step", "step": i, "requested": [f"E-{i}"],
             "choices": [{"entry_id": f"E-{i}", "gap_key": "p-1|H-1|personnel_file|p-2"}]} for i in (1, 2)]
    (state / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    inv = investigation(db, FakePbc())
    assert inv.parked == {"p-1|H-1|personnel_file|p-2": 2}


# ------------------------------------------------------------------ fix round 2: the CLI sending path


def test_send_never_writes_an_approval_file(offline_cli):
    for argv in (["accuse", "practice", "--send", "--approved", "p.json", "--out", "p.json"],
                 ["accuse", "final", "--replace", "p-1", "--approved", "p.json", "--out", "p.json", "--allow-final",
                  "--confirm"],
                 ["accuse", "practice", "--preview", "--reword", "--out", "p.json"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(argv)
        assert stop.value.code == 2, argv


def test_mark_not_sent_is_explicit(offline_cli, capsys, monkeypatch):
    from auditclue import accuse

    state = offline_cli / "final" / "state"
    state.mkdir(parents=True)
    (state / "accusations.jsonl").write_text(json.dumps({"at": "t", "attempt_id": "a-1", "outcome": "unknown",
                                                         "person_id": "p-1", "payload": {"name": "X Y",
                                                                                         "employee_id": "1001"}}) + "\n")
    with pytest.raises(SystemExit):  # task 56: on final only with both flags
        cli.main(["accuse", "final", "--mark-not-sent", "p-1"])
    monkeypatch.setattr("builtins.input", lambda prompt: "9999")
    with pytest.raises(SystemExit):  # and the employee number typed
        cli.main(["accuse", "final", "--mark-not-sent", "p-1", "--allow-final", "--confirm"])
    assert accuse.unresolved_unknowns("final")
    monkeypatch.setattr("builtins.input", lambda prompt: "1001")
    cli.main(["accuse", "final", "--mark-not-sent", "p-1", "--allow-final", "--confirm"])
    assert "1" in capsys.readouterr().out and not accuse.unresolved_unknowns("final")


def preview_and_inv(db, tmp_path):
    pbc = FakePbc()
    inv = investigation(db, pbc)
    inv.run()
    preview = tmp_path / "preview.json"
    cli.accuse_ready(inv, out=preview)
    return inv, preview


def final_handler(sent):
    def handler(request):
        sent.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"accusations": []})
        return httpx.Response(200, json={"recorded": True, "correct": None, "message": "ok", "accusation_id": "a-1"})
    return httpx.MockTransport(handler)


def test_final_preview_file_needs_the_offline_flag_and_a_typed_employee_id(mini, tmp_path, monkeypatch):
    from auditclue import accuse

    db, root = mini
    inv, preview = preview_and_inv(db, tmp_path)
    inv.dataset = "final"  # the same payloads, as if on final
    source = accuse.ApprovalSource(approved_file=preview)
    sent, asked = [], []
    common = dict(send=True, allow_final=True, confirm=True, approvals=source, transport=final_handler(sent))
    assert cli.accuse_ready(inv, **common) == []  # offline without the flag: refused
    assert cli.accuse_ready(inv, accept_offline_approval=True, ask=lambda prompt: asked.append(prompt) or "999",
                            **common) == []  # wrong employee id typed
    assert not [r for r in sent if r.method == "POST"] and asked
    responses = cli.accuse_ready(inv, accept_offline_approval=True, ask=lambda prompt: "1005", **common)
    assert len(responses) == 1 and len([r for r in sent if r.method == "POST"]) == 1


def test_the_cap_mid_batch_logs_what_was_bought_and_finishes_the_step(mini):
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, unit_cap=2, batch=3)
    results = inv.run()
    assert len(results) == 1 and results[0].requested == pbc.requested and len(pbc.requested) == 2
    assert "unit cap" in inv.stop_reason and "unit cap" in " ".join(results[0].problems.values())
    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    done = [r for r in rows if r["type"] == "step"]
    assert done[-1]["requested"] == pbc.requested and done[-1]["units_used"] == 2 and done[-1]["units_before"] == 0


class Forbidden(FakePbc):
    def handler(self, request):
        if request.url.path == "/api/practice/pbc" and CLAIM_ENTRY in json.loads(request.content)["transaction_ids"]:
            return httpx.Response(403, json={"code": "FORBIDDEN", "message": "not for this entry"})
        return super().handler(request)


def test_a_plain_403_on_one_entry_is_refused_and_skipped(mini):
    db, root = mini
    pbc = Forbidden()
    inv = investigation(db, pbc)
    results = inv.run()
    assert results and "refused" in results[0].problems[CLAIM_ENTRY] and len(results) > 1
    assert CLAIM_ENTRY in inv.refused


# ---------------------------------------------------------------- stop after dry batches


def _fake_steps(inv, batches, monkeypatch):
    """Replace step() with results carrying the given progress counts (a dict per batch; "refused" for a batch
    whose every entry was refused; None = no more)."""
    from auditclue.loop import StepResult

    calls = iter(batches)

    def step(batch=None):
        counts = next(calls, None)
        if counts is None:
            return None
        number = inv._next_step_number()
        inv._append_line({"type": "step", "step": number})
        if counts == "refused":
            return StepResult(step=number, choice={"entry_id": f"E-{number}"}, requested=[],
                              problems={f"E-{number}": "refused: unknown transaction"}, progress=dict(DRY))
        return StepResult(step=number, choice={"entry_id": f"E-{number}"}, requested=[f"E-{number}"], progress=counts)

    monkeypatch.setattr(inv, "step", step)


DRY = {"status_changes": 0, "mismatches_added": 0, "person_links_added": 0, "requests_added": 0}


def _stops(root):
    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    return [r for r in rows if r.get("type") == "stop"]


def test_run_stops_after_three_dry_batches_and_logs_it(mini, monkeypatch):
    db, root = mini
    inv = investigation(db, FakePbc())
    _fake_steps(inv, [{**DRY, "status_changes": 2}, DRY, {**DRY, "person_links_added": 1}, DRY, DRY, DRY, DRY],
                monkeypatch)
    results = inv.run()
    assert len(results) == 6 and inv.stop_reason.startswith("no progress")
    (stop,) = _stops(root)
    assert stop["reason"] == "no progress" and stop["dry_batches"] == 3
    assert [c["step"] for c in stop["batches"]] == [4, 5, 6]
    assert all(c == {"step": c["step"], **DRY} for c in stop["batches"])
    # the next run call may continue (an explicit human decision); its count starts afresh
    _fake_steps(inv, [DRY, {**DRY, "mismatches_added": 1}], monkeypatch)
    more = inv.run()
    assert len(more) == 2 and not inv.stop_reason.startswith("no progress")


def test_dry_batches_zero_disables_the_stop(mini, monkeypatch):
    db, _ = mini
    inv = investigation(db, FakePbc(), dry_batches=0)
    _fake_steps(inv, [DRY] * 6, monkeypatch)
    assert len(inv.run()) == 6 and not inv.stop_reason.startswith("no progress")


def test_batches_whose_every_entry_is_refused_stop_after_two_with_their_own_reason(mini, monkeypatch):
    db, root = mini
    inv = investigation(db, FakePbc())
    _fake_steps(inv, [DRY, "refused", DRY, "refused", "refused", DRY], monkeypatch)
    results = inv.run()
    assert len(results) == 5 and inv.stop_reason.startswith("all refused")
    (stop,) = _stops(root)
    assert stop["reason"] == "all refused" and [b["step"] for b in stop["batches"]] == [4, 5]


def test_a_real_step_reports_its_progress_counts(mini):
    db, _ = mini
    inv = investigation(db, FakePbc(), batch=1)
    first = inv.step()
    assert set(first.progress) == set(DRY)
    # the claim case existed (the lead names the claimant) and goes open -> ready: a status change, no new link; a case
    # file first built after the batch that is already decided counts too (a0be034, review carbon 6)
    existing = [c for c in first.status_changes if c["from"] != "new"]
    decided_new = [c for c in first.status_changes if c["from"] == "new"
                   and c["to"] in ("cleared", "strong_candidate", "ready", "held")]
    assert existing and first.progress["status_changes"] == len(existing) + len(decided_new)
    # links come only from case files first built after the batch (pruned before it), never from the existing claim
    assert first.progress["person_links_added"] <= len([c for c in first.status_changes if c["from"] == "new"])


def test_documents_naming_only_already_linked_people_are_no_progress(mini):
    """After the claim, the next requests return supplier invoices naming the clerk who prepared them: new
    established facts about people already linked, no status change, no mismatch: the run stops."""
    db, root = mini
    pbc = FakePbc()
    inv = investigation(db, pbc, batch=1, dry_batches=2, unit_cap=30)
    results = inv.run()
    assert inv.stop_reason.startswith("no progress"), inv.stop_reason
    assert inv.gateway.units_used() < 30
    dry = results[-2:]
    assert all(r.new_facts > 0 and r.progress == DRY for r in dry)  # facts arrived, but linked nobody new
    (stop,) = _stops(root)
    assert stop["reason"] == "no progress"


def test_a_dry_stop_with_paid_documents_missing_says_downloads_pending(mini):
    db, root = mini
    pbc = FlakyPbc(fail_downloads=10 ** 6)  # the claim form never downloads
    inv = investigation(db, pbc, batch=1, dry_batches=2)
    inv.run()
    assert inv.stop_reason.startswith("downloads pending"), inv.stop_reason
    assert CLAIM_ENTRY in inv.missing_documents()
    (stop,) = _stops(root)
    assert stop["reason"] == "downloads pending" and CLAIM_ENTRY in stop["documents_missing"]


def test_cli_passes_dry_batches(offline_cli, monkeypatch):
    seen = {}

    class Inv:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def prepare(self):
            return {}

        def run(self, **kwargs):
            return []

        def state(self):
            return {"units_used": 0, "unit_cap": 1, "leads": 0, "facts": 0, "mismatches": 0, "cases": 0,
                    "statuses": {}, "ready": [], "documents_missing": {}, "refused": {}, "stop_reason": ""}

        def close(self):
            pass

    import auditclue.loop as loop_module
    monkeypatch.setattr(loop_module, "Investigation", Inv)
    cli.main(["run", "practice", "--unit-cap", "1", "--no-export", "--dry-batches", "5"])
    assert seen["dry_batches"] == 5
    cli.main(["run", "practice", "--unit-cap", "1", "--no-export"])
    assert seen["dry_batches"] == 3


# ---------------------------------------------------------------- task 21: tiers in the loop


def test_cli_passes_the_sweep_budget_and_reminds_to_check_server_usage(offline_cli, monkeypatch, capsys):
    seen = {}

    class Inv:
        def __init__(self, *args, **kwargs):
            seen.update(kwargs)

        def prepare(self):
            return {}

        def run(self, **kwargs):
            return []

        def state(self):
            return {"units_used": 0, "unit_cap": 1, "leads": 0, "facts": 0, "mismatches": 0, "cases": 0,
                    "statuses": {}, "ready": [], "documents_missing": {}, "refused": {}, "stop_reason": ""}

        def close(self):
            pass

    import auditclue.loop as loop_module
    monkeypatch.setattr(loop_module, "Investigation", Inv)
    cli.main(["run", "practice", "--unit-cap", "1", "--no-export", "--sweep-budget", "24"])
    assert seen["sweep_budget"] == 24
    assert "verify server usage before raising the cap" in capsys.readouterr().out
    cli.main(["run", "practice", "--unit-cap", "1", "--no-export"])
    assert seen["sweep_budget"] == 0


def test_every_logged_choice_carries_its_tier_and_justification(mini):
    db, root = mini
    inv = investigation(db, FakePbc(), batch=2)
    inv.step()
    rows = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    choices = [c for r in rows for c in r.get("choices") or []]
    assert choices
    for c in choices:
        assert c["tier"] in ("T1", "T2", "T3", "T4")
        j = c["justification"]
        assert j["target"] and j["signals"] and j["expected_document_kinds"] and j["settles"], j


def test_sweep_requests_are_counted_from_the_log(mini):
    db, root = mini
    state = root / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "step", "step": 1, "requested": ["W-1", "W-2"],
             "choices": [{"entry_id": "W-1", "tier": "T4"}, {"entry_id": "W-2", "tier": "T2"},
                         {"entry_id": "W-3", "tier": "T4"}]}]
    (state / "steps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    inv = investigation(db, FakePbc(), sweep_budget=3)
    assert inv.sweep_used == 1 and inv.signals().sweep_budget == 2


def test_the_selector_learns_which_entry_families_return_which_documents(mini):
    db, root = mini
    inv = investigation(db, FakePbc(), batch=1)
    inv.step()  # the claim entry: claim form, receipt, correspondence
    kinds, learned = inv.family_kinds()
    assert "Expense Claims" in learned
    assert {"claim_form", "expense_receipt", "entry_correspondence"} <= set(kinds["Expense Claims"])


def test_plan_prints_tiers_justifications_the_budget_view_and_what_is_skipped(offline_cli, monkeypatch, capsys):
    from auditclue.selector import Signals

    def mk(i, pattern, strength, entries, cp):
        return Lead(lead_id=f"{pattern}-{i}", pattern=pattern, entry_ids=entries, counterparties=[cp],
                    candidate_person_ids=[], proving_document_kinds=["supplier_invoice"], strength=strength,
                    innocent_checks=[], summary="t", request_entry_id=entries[0])

    leads = [mk(1, "duplicate_payment", 0.9, ["AP-1"], "Anvel Tubes (supplier-101)"),
             mk(2, "fast_payment", 0.2, ["AP-2"], "Brisk Gears (supplier-102)"),
             mk(3, "manual_approval_band", 0.2, ["AP-2"], "Brisk Gears (supplier-102)"),
             mk(4, "fast_payment", 0.25, ["AP-4"], "Coldby Wire (supplier-104)")]
    sweep = [{"name": "Dunmore Partners", "payments": 2, "total": 500.0, "preparers": ["p-1"], "first_entry_id": "W-1",
              "entry_ids": ["W-1"], "lookalike": None, "person_prepared": True}]

    class Inv:
        def __init__(self, *args, **kwargs):
            self.sweep_budget, self.sweep_used, self.sweep = kwargs["sweep_budget"], 0, sweep
            self.leads, self.cases, self.parked = leads, [], {}

        def prepare(self):
            return {}

        def signals(self):
            return Signals(sweep=self.sweep, sweep_budget=self.sweep_budget)

        def _held(self):
            class H:
                def held(self, e):
                    return False
            return H()

        def held_kinds(self):
            return {}

        def person_entries(self, pid):
            return []

        def close(self):
            pass

    import auditclue.loop as loop_module
    monkeypatch.setattr(loop_module, "Investigation", Inv)
    cli.main(["plan", "practice", "--strategy", "utility", "--sweep-budget", "1", "--show-skipped"])
    out = capsys.readouterr().out
    assert " T1 AP-2 " in out and " T2 AP-1 " in out and " T4 W-1 " in out
    assert "signal fast_payment" in out and "would settle" in out and "expects" in out
    assert "T1 intersection: 1 target(s), 1 unit(s)" in out and "T4 payee sweep: 1 target(s), 1 unit(s)" in out
    assert "skipped (1;" in out and "fast_payment 0.250 AP-4" in out and "weak single signal" in out
