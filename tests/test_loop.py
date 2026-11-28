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
    led.entry("EX-0001", 110, "Expense Claims", "EC-9001", "Expense claim EC-9001 employee 1005", "96.58",
              "EXP 002 Travel", "CASH 001 Cash", preparer=CLERK, approver=TELLER)


def _html(title: str, body: str) -> str:
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{title}</title></head><body>{body}</body></html>"


def _kv(rows: list[tuple[str, str]]) -> str:
    return "<table class='kv'>" + "".join(f"<tr><th>{k}</th><td><div>{v}</div></td></tr>" for k, v in rows) + "</table>"


CLAIM_FORM = _html("Expense claim form EC-9001", (
    "<h1>Expense claim form</h1>"
    + _kv([("Claim", "EC-9001"), ("Submitted on", "2025-04-24")])
    + _kv([("Claimant", "Yuki Y. Blackford"), ("Employee number", "1005"), ("Person ID", CULPRIT),
           ("Department", "Procurement"), ("Approved by", f"Cara S. Super ({TELLER})"), ("Reimbursed on", "2025-04-29"),
           ("Reimbursed to account", "ACCT-100500"), ("Later adjustments", "None recorded")])
    + "<table class='lines'><thead><tr><th>Line</th><th>Category</th><th>Merchant</th><th>Expense date</th>"
      "<th>Claimed</th><th>Note</th></tr></thead><tbody>"
      "<tr><td>1</td><td>Travel</td><td>Drivewell Car Rental</td><td>2025-04-05</td><td>96.58</td><td>-</td></tr>"
      "</tbody></table><table class='totals'><tr class='grand'><th>Total claimed</th><td>USD 96.58</td></tr></table>"))
RECEIPT = _html("Receipt R8034601", (
    "<div class='c'><div class='name'>Drivewell Car Rental</div><div>89 Bridge Street</div></div>"
    "<table><tr><td>Receipt No.</td><td class='a'>R8034601</td></tr><tr><td>Date</td><td class='a'>April 5, 2025</td>"
    "</tr><tr><td>Paid by</td><td class='a'>personal card</td></tr></table>"
    "<table><tr><td>Travel</td><td class='a'>67.33</td></tr></table>"
    "<table><tr class='tot'><td>Tax</td><td class='a'>4.03</td></tr><tr class='tot grand'><td>Total</td>"
    "<td class='a'>USD 71.36</td></tr></table>"))


def _msg(sender, to, when, subject, text):
    return (f"<div class='msg'><div class='mh'><span class='f'>{sender}</span><span class='d'>{when}</span></div>"
            f"<div class='to'>To: {to}</div><div class='subj'>{subject}</div><div class='b'><p>{text}</p></div></div>")


CORRESPONDENCE = _html("Correspondence about a ledger entry EX-0001", (
    "<h1>Correspondence about a ledger entry</h1>"
    + _kv([("Mail archive search", f"EX-0001, EC-9001, {CULPRIT}"), ("Messages found", "2"), ("Further messages", "no")])
    + _msg(f"Cara S. Super ({TELLER})", f"Yuki Y. Blackford ({CULPRIT})", "2025-10-11 14:26", "Claim query employee 1005",
           "One receipt total differs from the amount claimed on your latest claim. Please confirm which is right.")
    + _msg(f"Yuki Y. Blackford ({CULPRIT})", f"Cara S. Super ({TELLER})", "2025-10-12 10:37",
           "Re: Claim query employee 1005", "The amounts are as submitted.")))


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

    lines = [json.loads(line) for line in (root / "practice" / "state" / "steps.jsonl").read_text().splitlines()]
    assert len(lines) == len(results) and [line["step"] for line in lines] == list(range(1, len(results) + 1))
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


def test_cli_safety(monkeypatch):
    with pytest.raises(SystemExit):
        cli.main(["run", "practice"])  # --unit-cap is mandatory
    with pytest.raises(SystemExit) as stop:
        cli.main(["run", "final", "--unit-cap", "5"])  # final needs --allow-final
    assert stop.value.code != 0
    with pytest.raises(SystemExit) as stop:
        cli.main(["step", "final", "--unit-cap", "5"])
    assert stop.value.code != 0
    with pytest.raises(SystemExit) as stop:
        cli.main(["accuse", "final", "--send"])  # sending on final needs --allow-final and --confirm
    assert stop.value.code != 0
