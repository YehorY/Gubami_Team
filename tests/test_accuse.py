"""Accusations: payload, deterministic reasoning, guarded sending and the practice score."""

import hashlib
import json
import re

import httpx
import pytest
from pydantic import BaseModel

from auditclue import accuse
from auditclue.cases import CaseFile, Component, Hypothesis, LeadRef
from auditclue.config import Settings
from auditclue.facts import Fact
from auditclue.models import Person
from auditclue.people import PeopleGraph

CULPRIT, CLERK, APPROVER, GHOST = "p-90001", "p-90002", "p-90003", "p-90004"
OWN_PAY, GHOST_PAY, GHOST_PAY2, OTHER = "PR-0001", "PR-0002", "PR-0003", "AP-0009"
SETTINGS = Settings(token="secret-token", gemini_keys=[], base_url="https://example.test")
FORBIDDEN = re.compile(r"confiden|probe|calibrat|\btool\b|score|strength|cross-?check|hypothes|\bgate\b|LLM",
                       re.IGNORECASE)


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


def people():
    return PeopleGraph([
        Person(person_id=CULPRIT, employee_no="700001", name="Lior S. Benwick", title="HR business partner"),
        Person(person_id=CLERK, employee_no="700002", name="Odo T. Marrick", title="Payroll administrator"),
        Person(person_id=APPROVER, employee_no="700003", name="Basil K. Thorne", title="Finance manager"),
        Person(person_id=GHOST, employee_no="700004", name="Kenji Q. Shade", title="Production technician"),
    ], [], [], [])


def fact(doc, doc_kind, kind, entries, person=None, quote=None, counterparty=None, value=None, label=None,
         date=None, name=None):
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, person_id=person,
                resolution="id" if person else None, subject_name=name, counterparty=counterparty, value=value,
                label=label, date=date, quote=quote or f"{label or kind}: {value or name or ''}",
                locator=f"{kind} {doc} {value}")


def comp(name, summary, fact_ids, document_ids, entry_ids, route="test"):
    """A Component across gate versions (newer ones carry a route and scheme_entry_ids)."""
    fields = Component.model_fields
    extra = {"route": route} if "route" in fields else {}
    key = "entry_ids" if "entry_ids" in fields else "scheme_entry_ids"
    return Component(name=name, summary=summary, fact_ids=fact_ids, document_ids=document_ids,
                     **{key: entry_ids}, **extra)


def ghost_facts():
    return [
        fact("doc-ch1", "entry_change_history", "changed_by", [GHOST_PAY], CULPRIT, counterparty=GHOST,
             value="record", date="2025-05-07T16:50", name="Lior S. Benwick",
             quote="2025-05-07 16:50 | Lior S. Benwick (p-90001) | p-90004 | people | record | - | created"),
        fact("doc-ps2", "payslip", "payee_account", [GHOST_PAY], GHOST, label="Paid to account",
             value="ACCT-555", quote="Paid to account: ACCT-555"),
        fact("doc-ps2", "payslip", "field", [GHOST_PAY], GHOST, label="Person ID", value=GHOST,
             quote=f"Person ID: {GHOST}"),
        fact("doc-ah", "account_holder", "account_holder", [GHOST_PAY, OWN_PAY], counterparty="ACCT-555",
             name="name as keyed on the payment", quote="Account holder: name as keyed on the payment"),
        # the culprit's own salary, paid into the same account before he created the ghost record
        fact("doc-ps1", "payslip", "payee_account", [OWN_PAY], CULPRIT, label="Paid to account", value="ACCT-555",
             quote="Paid to account: ACCT-555"),
        fact("doc-ps1", "payslip", "field", [OWN_PAY], CULPRIT, label="Person ID", value=CULPRIT,
             quote=f"Person ID: {CULPRIT}"),
        fact("doc-pf", "personnel_file", "household_contact", [OWN_PAY], counterparty=CULPRIT, value="partner",
             name="Mei R. Oaks", quote="Mei R. Oaks | partner | 12 Quarry Lane"),
    ]


def ghost_case(status="ready", extra_docs=0):
    facts = ghost_facts()
    by = {f.document_id: f for f in facts}
    hyp = Hypothesis(hypothesis_id="H-ghost", subject_id="ACCT-555", subject_kind="unknown",
                     scheme="payee_account_held_by_other", lead_ids=["crosscheck:x"], entry_ids=[OWN_PAY, GHOST_PAY],
                     leads=[LeadRef(lead_id="crosscheck:x", pattern="crosscheck:payee_account_held_by_other",
                                    strength=0.9, entry_ids=[OWN_PAY, GHOST_PAY])],
                     candidate_person_ids=[CULPRIT, CLERK])
    comps = [
        comp("contradiction", "account ACCT-555, put on p-90004 through Lior S. Benwick's act, "
                                                "belongs to Lior S. Benwick, not to the party it pays",
                  [by["doc-ch1"].fact_id, by["doc-ps2"].fact_id, facts[4].fact_id],
                  ["doc-ch1", "doc-ps1", "doc-ps2"], [OWN_PAY, GHOST_PAY]),
        comp("own_benefit", "the money went to account ACCT-555, which earlier received their own "
                                              "pay, and Lior S. Benwick arranged it (entry_change_history doc-ch1)",
                  [by["doc-ch1"].fact_id, facts[4].fact_id, by["doc-pf"].fact_id],
                  ["doc-ch1", "doc-pf", "doc-ps1"], [OWN_PAY, GHOST_PAY]),
        comp("knowledge", "the same contradiction (payee_account_held_by_other) recurs for "
                                            "Lior S. Benwick on 3 entries",
                  [by["doc-ah"].fact_id, by["doc-ps2"].fact_id], ["doc-ah", "doc-ps2"], [OWN_PAY, GHOST_PAY]),
    ]
    for i in range(extra_docs):  # more documents than the API accepts
        f = fact(f"doc-x{i:02d}", "bank_statement", "bank_account", [GHOST_PAY], value="ACCT-555",
                 quote=f"row {i} | ACCT-555")
        facts.append(f)
        comps[2].fact_ids.append(f.fact_id)
        comps[2].document_ids.append(f.document_id)
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-ghost", lead_id="crosscheck:x", hypothesis=hyp,
                    status=status, components=comps, person_name="Lior S. Benwick", title="HR business partner",
                    received=sorted({f.document_id for f in facts}))
    case.scheme_entry_ids = [GHOST_PAY, GHOST_PAY2]
    case.scheme_entry_reasons = {GHOST_PAY: "payslip doc-ps2 pays ACCT-555", GHOST_PAY2: "bank statement row pays ACCT-555"}
    clerk = CaseFile(person_id=CLERK, hypothesis_id="H-ghost", lead_id="crosscheck:x", hypothesis=hyp,
                     status="open", person_name="Odo T. Marrick", title="Payroll administrator",
                     not_to_blame="keyed 2 entries as Payroll administrator; no document shows an interest, request, "
                                  "receipt or instruction")
    from auditclue.roles import Role
    clerk.roles = [Role(role="preparer", strength="weak", entry_ids=[GHOST_PAY])]
    return case, facts, clerk


LEDGER_ROWS = [
    {"entry_number": OWN_PAY, "posting_date": "2025-01-27", "source": "Payroll", "document_number": "PAYSLIP-1",
     "memo": "Payroll 2025-01 employee 700001"},
    {"entry_number": GHOST_PAY, "posting_date": "2025-06-27", "source": "Payroll", "document_number": "PAYSLIP-2",
     "memo": "Payroll 2025-06 employee 700004"},
    {"entry_number": GHOST_PAY2, "posting_date": "2025-07-27", "source": "Payroll", "document_number": "PAYSLIP-3",
     "memo": "Payroll 2025-07 employee 700004"},
    {"entry_number": "PR-0000", "posting_date": "2025-04-27", "source": "Payroll", "document_number": "PAYSLIP-0",
     "memo": "Payroll 2025-04 employee 700004"},  # before the record was created: not the scheme
    {"entry_number": OTHER, "posting_date": "2025-07-01", "source": "Accounts Payable", "document_number": "INV-700004",
     "memo": "Supplier invoice 700004"},  # same digits, other source
]


def built(case=None, facts=None, clerk=None, **kw):
    if case is None:
        case, facts, clerk = ghost_case()
    reasoning = accuse.write_reasoning(case, people(), facts=facts, around=[clerk] if clerk else [],
                                       ledger=accuse.ListLedger(LEDGER_ROWS), **kw)
    payload = accuse.build_payload(case, people(), reasoning, facts=facts, received=set(case.received),
                                   ledger=accuse.ListLedger(LEDGER_ROWS))
    return payload, reasoning


# ------------------------------------------------------------------ payload


def test_payload_has_the_api_shape():
    payload, _ = built()
    assert set(payload) == {"name", "employee_id", "transaction_ids", "document_ids", "reasoning"}
    assert payload["name"] == "Lior S. Benwick" and payload["employee_id"] == "700001"


def test_entries_are_the_scheme_entries_only():
    payload, _ = built()
    assert payload["transaction_ids"] == [GHOST_PAY, GHOST_PAY2]
    # his own salary (named by component facts and the hypothesis) and ledger look-alikes are never added
    assert OWN_PAY not in payload["transaction_ids"] and "PR-0000" not in payload["transaction_ids"]


def test_the_requested_entry_and_lead_entries_never_add_an_entry():
    case, facts, clerk = ghost_case()
    case.hypothesis.leads.append(LeadRef(lead_id="dup-1", pattern="duplicate_payment", strength=0.9,
                                         entry_ids=["AP-0100", "AP-0101"]))
    facts.append(fact("doc-inv", "supplier_invoice", "amount", ["AP-0100"], value="500.00",
                      quote="Total: 500.00"))  # served for the requested original
    case.components[0].fact_ids.append(facts[-1].fact_id)
    cited = [r.entry_id for r in accuse.select_entries(case, facts, people())]
    assert cited == [GHOST_PAY, GHOST_PAY2]


def test_a_rightful_payee_entry_is_dropped_even_if_the_gate_lists_it():
    case, facts, _ = ghost_case()
    case.scheme_entry_ids = [OWN_PAY, GHOST_PAY]
    assert [r.entry_id for r in accuse.select_entries(case, facts, people())] == [GHOST_PAY]


def test_each_entry_records_why_it_is_included():
    case, facts, _ = ghost_case()
    why = accuse.entry_reasons(case, people(), facts=facts)
    assert "doc-ps2" in why[GHOST_PAY]


def test_documents_trimmed_to_twenty_most_supported():
    case, facts, clerk = ghost_case(extra_docs=21)
    payload, reasoning = built(case, facts, clerk)
    assert 1 <= len(payload["document_ids"]) <= 20
    assert all(d in reasoning for d in payload["document_ids"])  # each next to the claim it supports
    assert payload["document_ids"][0] in ("doc-ch1", "doc-ps2")  # most decisive first
    assert "doc-ch1" in payload["document_ids"]


def test_documents_must_be_received():
    case, facts, clerk = ghost_case()
    reasoning = accuse.write_reasoning(case, people(), facts=facts, around=[clerk])
    payload = accuse.build_payload(case, people(), reasoning, facts=facts, received={"doc-ch1", "doc-ps2"})
    assert set(payload["document_ids"]) <= {"doc-ch1", "doc-ps2"}
    with pytest.raises(ValueError):
        accuse.build_payload(case, people(), reasoning, facts=facts, received=set())


def test_short_reasoning_raises():
    case, facts, _ = ghost_case()
    with pytest.raises(ValueError):
        accuse.build_payload(case, people(), "too short", facts=facts, received=set(case.received))


def test_only_a_ready_case_gets_a_payload():
    case, facts, _ = ghost_case(status="strong_candidate")
    with pytest.raises(ValueError):
        accuse.build_payload(case, people(), "x" * 80, facts=facts, received=set(case.received))


# ------------------------------------------------------------------ reasoning


def test_reasoning_template_cites_every_document_and_no_forbidden_word():
    payload, reasoning = built()
    for doc in payload["document_ids"]:
        assert doc in reasoning
    assert GHOST_PAY in reasoning
    assert not FORBIDDEN.search(reasoning), FORBIDDEN.search(reasoning)
    assert "_" not in re.sub(r"[\w.-]*\d[\w.-]*", "", reasoning)  # no internal check names
    assert "Odo T. Marrick" in reasoning  # why the people around are not to blame
    assert 50 <= len(reasoning) <= 4000


def test_reasoning_is_deterministic():
    assert built()[1] == built()[1]


class FakeLlm:
    def __init__(self, transform):
        self.transform, self.calls = transform, 0

    def extract(self, parts, schema):
        self.calls += 1
        text = parts[-1]
        new = self.transform(text)
        return schema(text=new, document_ids=re.findall(r"doc-[\w-]+", new),
                      entry_ids=re.findall(r"PR-\d{4}", new))


def test_llm_rewording_that_drops_an_id_is_rejected():
    template = built()[1]
    llm = FakeLlm(lambda t: t.replace("doc-ch1", "the change history"))
    assert built(llm=llm)[1] == template
    assert llm.calls == 1


def test_llm_rewording_that_adds_a_name_is_rejected():
    template = built()[1]
    llm = FakeLlm(lambda t: t + " Zora P. Quill helped.")
    assert built(llm=llm)[1] == template


def test_llm_rewording_that_keeps_every_id_is_used():
    template = built()[1]
    llm = FakeLlm(lambda t: t.replace("What the records show:", "In the documents one sees:"))
    reworded = built(llm=llm)[1]
    assert reworded != template and "In the documents one sees" in reworded


def test_llm_rewording_with_forbidden_words_is_rejected():
    template = built()[1]
    llm = FakeLlm(lambda t: t + " Our confidence score is high.")
    assert built(llm=llm)[1] == template


# ------------------------------------------------------------------ sending


def transport(log, response=None, status=200):
    def handler(request):
        log.append(request)
        body = response or {"recorded": True, "correct": True, "message": "Correct.", "accusation_id": f"acc-{len(log)}",
                            "found": len(log), "culprits": 6, "wrong": 0, "entries_matched": 1, "entries_cited": 1}
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handler)


def approve(case, payload, also=()):
    """A verified server approval of exactly this payload (as load_approvals returns it)."""
    record = accuse.preview_record(case, payload, also)
    return [accuse.Approval(fingerprint=record["fingerprint"], source="server", offline=False, finding_id="F-1")]


def server_approvals(tmp_path, case, payload, *, offline):
    fp = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)
    path = write_rows(tmp_path, [authorized("F-1", fp, mode="offline" if offline else "vonage", verified=not offline)])
    return accuse.load_approvals(approvals_path=path, run_id=RUN)


def test_fingerprint_is_the_api_servers_definition():
    from types import SimpleNamespace

    from auditclue.api import fingerprint
    from auditclue.contract import AccusationPreview

    case, _, _ = ghost_case()
    payload, _ = built()
    finding = SimpleNamespace(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                              accusation=AccusationPreview(**payload))
    assert accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload) == fingerprint(finding)


def test_send_posts_and_logs(data_dir):
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    result = accuse.send("practice", payload, SETTINGS, case=case, approvals=approve(case, payload),
                         transport=transport(calls))
    assert result["correct"] is True
    assert calls[0].url.path == "/api/practice/accuse"
    assert json.loads(calls[0].content) == payload
    assert calls[0].headers["Authorization"] == "Bearer secret-token"
    lines = (data_dir / "practice" / "state" / "accusations.jsonl").read_text().splitlines()
    record = json.loads(lines[-1])
    assert record["payload"] == payload and record["response"]["accusation_id"] == "acc-1"
    assert record["person_id"] == CULPRIT and record["hypothesis_ids"] == ["H-ghost"] and record["at"]
    assert record["outcome"] == "recorded" and record["approval"]["source"] == "server"
    assert "secret-token" not in "\n".join(lines)


def test_send_needs_an_approval_of_this_exact_payload():
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.send("practice", payload, SETTINGS, case=case, transport=transport(calls))
    changed = {**payload, "transaction_ids": [GHOST_PAY]}  # the case changed after the auditor approved
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.send("practice", changed, SETTINGS, case=case, approvals=approve(case, payload),
                    transport=transport(calls))
    assert calls == []


def test_send_refuses_a_case_that_is_not_ready():
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    case.status = "strong_candidate"
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("practice", payload, SETTINGS, case=case, approvals=approvals, transport=transport(calls))
    assert calls == []


def test_send_validates_the_payload():
    case, facts, _ = ghost_case()
    payload, _ = built()
    for bad in ({**payload, "name": "Someone Else"}, {**payload, "transaction_ids": [f"E-{i}" for i in range(150)]},
                {**payload, "reasoning": "Calibration probe with low confidence, " * 3}):
        with pytest.raises(accuse.AccuseRefused):
            accuse.send("practice", bad, SETTINGS, case=case, approvals=approve(case, bad), transport=transport([]))


def test_final_needs_allow_final_and_confirm():
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, transport=transport(calls))
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True,
                    transport=transport(calls))
    assert calls == []
    accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                transport=transport(calls))
    assert len(calls) == 1


def test_offline_server_approval_needs_an_extra_flag_on_final(tmp_path):
    case, facts, _ = ghost_case()
    payload, _ = built()
    offline = server_approvals(tmp_path, case, payload, offline=True)
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="second factor"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=offline, allow_final=True, confirm=True,
                    transport=transport(calls))
    assert calls == []
    accuse.send("final", payload, SETTINGS, case=case, approvals=offline, allow_final=True, confirm=True,
                accept_offline_approval=True, transport=transport(calls))
    assert len(calls) == 1


def test_verified_server_approval_is_enough_on_final(tmp_path):
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    accuse.send("final", payload, SETTINGS, case=case, approvals=server_approvals(tmp_path, case, payload, offline=False),
                allow_final=True, confirm=True, transport=transport(calls))
    assert len(calls) == 1


def test_one_standing_accusation_per_person_confirm_never_bypasses():
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    accuse.send("final", payload, SETTINGS, case=case, approvals=approve(case, payload), allow_final=True,
                confirm=True, transport=transport(calls))
    other = case.model_copy(update={"hypothesis_id": "H-other"})
    changed = {**payload, "transaction_ids": ["PR-0099"]}
    for c, p in ((case, payload), (other, changed)):
        with pytest.raises(accuse.AccuseRefused, match="standing accusation"):
            accuse.send("final", p, SETTINGS, case=c, approvals=approve(c, p), allow_final=True, confirm=True,
                        accept_offline_approval=True, transport=transport(calls))
    assert len(calls) == 1


def test_a_person_in_the_manual_log_counts_as_accused(data_dir):
    case, facts, _ = ghost_case()
    payload, _ = built()
    state = data_dir / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "accusations_manual.jsonl").write_text(json.dumps(
        {"at": "2026-01-01T00:00:00+00:00", "payload": {**payload, "reasoning": "earlier"},
         "response": {"recorded": True, "correct": True, "found": 1, "culprits": 6, "wrong": 0}}) + "\n")
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("practice", payload, SETTINGS, case=case, approvals=approve(case, payload), transport=transport([]))


def flaky(calls, *, post, listing):
    """POST answers `post` ("timeout" or an HTTP status); GET /accuse lists `listing`."""
    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"limit": 200, "accusations": listing})
        if post == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if post == 200:
            return httpx.Response(200, json={"recorded": True, "correct": None, "message": "Recorded.",
                                             "accusation_id": "acc-new"})
        return httpx.Response(post, json={"error": "bad gateway"})
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("post", ["timeout", 502])
def test_an_unknown_outcome_blocks_the_person_until_reconciled(post):
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    calls = []
    with pytest.raises(accuse.AccuseError, match="unknown"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post=post, listing=[]))
    assert accuse.unresolved_unknowns("final")
    # the listing fails: still blocked, no second POST
    def broken(request):
        calls.append(request)
        return httpx.Response(503, json={})
    with pytest.raises(accuse.AccuseRefused, match="unknown outcome"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=httpx.MockTransport(broken))
    assert sum(1 for c in calls if c.method == "POST") == 1


def test_reconcile_finds_the_accusation_standing():
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    calls = []
    with pytest.raises(accuse.AccuseError):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post="timeout", listing=[]))
    listed = [{"accusation_id": "acc-9", "name": payload["name"], "employee_id": payload["employee_id"],
               "transaction_ids": payload["transaction_ids"], "correct": None}]
    with pytest.raises(accuse.AccuseRefused, match="standing accusation"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post=200, listing=listed))
    assert sum(1 for c in calls if c.method == "POST") == 1
    assert [a["response"]["accusation_id"] for a in accuse.accusations("final")] == ["acc-9"]


def test_a_listing_without_the_attempt_is_not_proof_it_did_not_happen():
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    calls = []
    with pytest.raises(accuse.AccuseError):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post=502, listing=[]))
    with pytest.raises(accuse.AccuseRefused, match="unknown outcome"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post=200, listing=[]))
    assert sum(1 for c in calls if c.method == "POST") == 1
    # the operator checked by hand and says it was not recorded
    assert accuse.mark_not_sent("final", CULPRIT) == 1
    accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                transport=flaky(calls, post=200, listing=[]))
    assert sum(1 for c in calls if c.method == "POST") == 2 and not accuse.unresolved_unknowns("final")


def test_a_listing_of_the_person_with_other_entries_settles_as_standing():
    case, facts, _ = ghost_case()
    payload, _ = built()
    approvals = approve(case, payload)
    calls = []
    with pytest.raises(accuse.AccuseError):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post="timeout", listing=[]))
    listed = [{"accusation_id": "acc-7", "name": payload["name"], "employee_id": payload["employee_id"],
               "transaction_ids": ["OTHER-1"], "correct": None}]
    with pytest.raises(accuse.AccuseRefused, match="standing accusation"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=flaky(calls, post=200, listing=listed))
    assert sum(1 for c in calls if c.method == "POST") == 1


def test_replace_withdraws_then_sends_on_final_only():
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    accuse.send("final", payload, SETTINGS, case=case, approvals=approve(case, payload), allow_final=True,
                confirm=True, transport=transport(calls))
    changed = {**payload, "transaction_ids": [GHOST_PAY]}
    with pytest.raises(accuse.AccuseRefused):
        accuse.replace("practice", CULPRIT, changed, SETTINGS, case=case, approvals=approve(case, changed),
                       allow_final=True, confirm=True, transport=transport(calls))
    with pytest.raises(accuse.AccuseRefused):
        accuse.replace("final", CULPRIT, changed, SETTINGS, case=case, approvals=approve(case, changed),
                       allow_final=True, transport=transport(calls))

    def handler(request):
        calls.append(request)
        if request.method == "DELETE":
            return httpx.Response(200, json={"withdrawn": True})
        return httpx.Response(200, json={"recorded": True, "correct": None, "message": "ok", "accusation_id": "acc-2"})
    accuse.replace("final", CULPRIT, changed, SETTINGS, case=case, approvals=approve(case, changed),
                   allow_final=True, confirm=True, transport=httpx.MockTransport(handler))
    assert [c.method for c in calls] == ["POST", "DELETE", "POST"]
    assert [a["response"]["accusation_id"] for a in accuse.accusations("final")] == ["acc-2"]


def test_withdraw_final(data_dir):
    calls = []
    t = transport(calls, response={"withdrawn": True})
    with pytest.raises(accuse.AccuseRefused):
        accuse.withdraw("practice", "acc-1", SETTINGS, allow_final=True, confirm=True, transport=t)
    with pytest.raises(accuse.AccuseRefused):
        accuse.withdraw("final", "acc-1", SETTINGS, allow_final=True, transport=t)
    result = accuse.withdraw("final", "acc-1", SETTINGS, allow_final=True, confirm=True, transport=t)
    assert result["withdrawn"] is True
    assert calls[0].method == "DELETE" and calls[0].url.path == "/api/final/accuse/acc-1"


# ------------------------------------------------------------------ score


def test_score_merges_both_logs(data_dir):
    state = data_dir / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    first = {"accusation_id": "m-0", "correct": False, "culprits": 6, "found": 0, "message": "Not established.",
             "recorded": True, "wrong": 1}  # a bare response, glued to the next record without a newline
    second = {"at": "2026-01-01T10:00:00+00:00", "kind": "calibration_probe", "label": "p",
              "payload": {"name": "Ann A", "employee_id": "1", "transaction_ids": ["E-1"], "document_ids": ["d"],
                          "reasoning": "r" * 60},
              "response": {"accusation_id": "m-1", "correct": True, "culprits": 6, "found": 1, "wrong": 1,
                           "entries_matched": 1, "entries_cited": 1, "recorded": True, "message": "Correct."}}
    (state / "accusations_manual.jsonl").write_text(json.dumps(first) + json.dumps(second) + "\n")
    (state / "accusations.jsonl").write_text(json.dumps(
        {"at": "2026-01-02T10:00:00+00:00", "person_id": "p-1", "hypothesis_ids": ["H"],
         "payload": {"name": "Bo B", "employee_id": "2", "transaction_ids": ["E-2", "E-3"], "document_ids": ["d"],
                     "reasoning": "r" * 60},
         "response": {"accusation_id": "a-1", "correct": True, "culprits": 6, "found": 2, "wrong": 1,
                      "entries_matched": 2, "entries_cited": 2, "recorded": True, "message": "Correct."}}) + "\n"
        + json.dumps({"at": "2026-01-02T11:00:00+00:00", "refused": "duplicate", "payload": {"name": "Bo B"}}) + "\n")
    result = accuse.score("practice", SETTINGS)
    assert (result["found"], result["wrong"], result["culprits"]) == (2, 1, 6)
    assert result["units"] == 0
    assert [a["accusation_id"] for a in result["accusations"]] == ["m-0", "m-1", "a-1"]
    assert result["accusations"][2]["entries_matched"] == 2




# ------------------------------------------------------------------ the server's approvals file (API_CONTRACT.md)


RUN = "run-1"


def row(kind, **fields):
    return {"v": 1, "type": kind, "run_id": fields.pop("run_id", RUN), "at": "2026-11-29T09:00:00Z", **fields}


def authorized(fid, fp, *, batch="B-1", mode="vonage", verified=True, profile="final", run_id=RUN):
    return row("accusation_authorized", run_id=run_id, batch_id=batch, profile=profile, twofa_mode=mode,
               twofa_verified=verified, challenge_id="c-1" if verified else None, finding_ids=[fid],
               fingerprints={fid: fp})


def write_rows(tmp_path, rows, *, tail="\n", otp=True):
    """The rows as the server writes them; a verified authorisation is preceded by its consumed code."""
    if otp:
        rows = [x for r in rows for x in ([row("otp_consumed", run_id=r["run_id"], challenge_id=r["challenge_id"],
                                                reason="verified")] if r.get("type") == "accusation_authorized"
                                          and r.get("challenge_id") else []) + [r]]
    path = tmp_path / "approvals.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + tail)
    return path


def ready_payload():
    case, _, _ = ghost_case()
    payload, _ = built()
    return case, payload, accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload)


def send_final(case, payload, approvals, calls, **kw):
    return accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                       transport=transport(calls), **kw)


def test_fingerprint_is_the_documented_formula():
    payload = {"name": "Åsa Q. Néel", "employee_id": "700009", "transaction_ids": ["E-2", "E-1"],
               "document_ids": ["doc-b", "doc-a"], "reasoning": "Grüße — she arranged it."}
    documented = hashlib.sha256(json.dumps(
        {"hypothesis_id": "H-1", "person_id": "p-1",
         "accusation": {"name": payload["name"], "employee_id": payload["employee_id"],
                        "transaction_ids": payload["transaction_ids"], "document_ids": payload["document_ids"],
                        "reasoning": payload["reasoning"]}},
        sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert accuse.approval_fingerprint("H-1", "p-1", payload) == documented


@pytest.mark.parametrize("damage", ["blank line", "no final newline", "unknown type", "unknown key", "not json",
                                    "missing key"])
def test_a_damaged_approvals_file_refuses_everything(tmp_path, damage):
    case, payload, fp = ready_payload()
    good = authorized("F-1", fp)
    rows, tail = [good], "\n"
    if damage == "blank line":
        path = tmp_path / "approvals.jsonl"
        path.write_text(json.dumps(good) + "\n\n")
    else:
        if damage == "no final newline":
            tail = ""
        elif damage == "unknown type":
            rows.append(row("mystery", finding_id="F-1"))
        elif damage == "unknown key":
            rows[0] = {**good, "extra": 1}
        elif damage == "missing key":
            rows[0] = {k: v for k, v in good.items() if k != "challenge_id"}
        path = write_rows(tmp_path, rows, tail=tail)
        if damage == "not json":
            path.write_text(path.read_text() + "{not json\n")
    with pytest.raises(accuse.ApprovalsDamaged):
        accuse.load_approvals(approvals_path=path, run_id=RUN)


def test_a_revocation_after_the_authorisation_wins(tmp_path):
    case, payload, fp = ready_payload()
    revoked = row("authorization_revoked", finding_id="F-1", fingerprint=fp, batch_id="B-1", reason="rejected")
    calls = []
    approvals = accuse.load_approvals(approvals_path=write_rows(tmp_path, [authorized("F-1", fp), revoked]), run_id=RUN)
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        send_final(case, payload, approvals, calls)
    again = accuse.load_approvals(approvals_path=write_rows(
        tmp_path, [authorized("F-1", fp), revoked, authorized("F-1", fp, batch="B-2")]), run_id=RUN)
    send_final(case, payload, again, calls)
    assert len(calls) == 1


def test_the_fingerprint_must_match_the_rebuilt_payload(tmp_path):
    case, payload, fp = ready_payload()
    stale = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, {**payload, "reasoning": payload["reasoning"] + " "})
    approvals = accuse.load_approvals(approvals_path=write_rows(tmp_path, [authorized("F-1", stale)]), run_id=RUN)
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        send_final(case, payload, approvals, [])


def test_rows_of_another_run_do_not_count(tmp_path):
    case, payload, fp = ready_payload()
    approvals = accuse.load_approvals(approvals_path=write_rows(tmp_path, [authorized("F-1", fp, run_id="run-0")]),
                                      run_id=RUN)
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        send_final(case, payload, approvals, [])
    with pytest.raises(ValueError):
        accuse.load_approvals(approvals_path=write_rows(tmp_path, [authorized("F-1", fp)]))  # run_id is required


def test_final_needs_a_vonage_verified_authorisation_unless_offline_is_accepted(tmp_path):
    case, payload, fp = ready_payload()
    calls = []
    for mode, verified in (("offline", False), ("vonage", False)):
        approvals = accuse.load_approvals(approvals_path=write_rows(
            tmp_path, [authorized("F-1", fp, mode=mode, verified=verified)]), run_id=RUN)
        with pytest.raises(accuse.AccuseRefused, match="second factor"):
            send_final(case, payload, approvals, calls)
    send_final(case, payload, approvals, calls, accept_offline_approval=True)
    assert len(calls) == 1


def test_review_and_otp_rows_are_never_approvals(tmp_path):
    case, payload, fp = ready_payload()
    rows = [row("review", finding_id="F-1", hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                decision="approved", reason=None, fingerprint=fp),
            row("otp_issued", challenge_id="c-1", mode="vonage", issued_epoch=1, expires_epoch=301,
                fingerprints={"F-1": fp}, vonage_request_id="v-1")]
    assert accuse.load_approvals(approvals_path=write_rows(tmp_path, rows), run_id=RUN) == []


# ------------------------------------------------------------------ reasoning order (fix round 1, group 5)


def two_leg_case():
    case, facts, clerk = ghost_case()
    extra = fact("doc-ch2", "entry_change_history", "changed_by", [GHOST_PAY2], CULPRIT, counterparty="p-90005",
                 value="record", date="2025-05-08T10:00", name="Lior S. Benwick",
                 quote="2025-05-08 10:00 | Lior S. Benwick (p-90001) | p-90005 | people | record | - | created")
    facts.append(extra)
    case.components.insert(1, comp("contradiction", "payments owed to p-90005 went to account ACCT-556, held by "
                                   "Mei R. Oaks, their household contact", [extra.fact_id], ["doc-ch2"], [GHOST_PAY2]))
    case.received.append("doc-ch2")
    return case, facts, clerk


def test_reasoning_order_did_then_documents_then_not_an_error_then_not_to_blame():
    case, facts, clerk = two_leg_case()
    _, text = built(case, facts, clerk)
    did, shows = text.index("Lior S. Benwick created the staff records"), text.index("own payslip")
    knew, blame = text.index("Why this is not an error:"), text.index("Odo T. Marrick keyed")
    assert did < shows < knew < blame
    assert "Further documents" not in text


def test_every_leg_of_the_scheme_is_shown():
    case, facts, clerk = two_leg_case()
    _, text = built(case, facts, clerk)
    assert "ACCT-555" in text and "p-90005" in text and "doc-ch2" in text  # both records the person created


def test_names_not_internal_ids():
    case, facts, clerk = two_leg_case()
    _, text = built(case, facts, clerk)
    outside_quotes = re.sub(r'"[^"]*"', "", text)
    known = {p.person_id for p in people().persons()}
    for rid in set(re.findall(r"p-9000\d", outside_quotes)) & known:
        assert re.search(r"[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+ \(" + rid + r"[,)]", outside_quotes), rid
    assert "Kenji Q. Shade" in outside_quotes and "p-90004" not in outside_quotes  # task 63: the name, no id


def test_compact_mode_keeps_the_act_and_every_leg():
    case, facts, clerk = two_leg_case()
    by_id = {f.fact_id: f for f in facts}
    entries = accuse.select_entries(case, by_id, people())
    text = accuse._template(case, people(), by_id, entries, [], [clerk], [], None, compact=4)
    assert "Lior S. Benwick created the staff records" in text and "ACCT-555" in text and "p-90005" in text
    assert "own payslip" in text  # the tie between the person and the money stays
    assert "Odo T. Marrick keyed the entries as their job" in text  # shortened, not dropped (task 63: no id)


def test_a_forbidden_word_in_a_quote_drops_the_sentence_not_letters():
    case, facts, clerk = ghost_case()
    facts[0] = facts[0].model_copy(update={"quote": "Confidential: Scoresby approved the record"})
    _, text = built(case, facts, clerk)
    assert "tial: sby" not in text and not accuse.FORBIDDEN.search(text)


# ------------------------------------------------------------------ fix round 2: sending


class Source:
    """An approvals source whose content changes between reads (a revocation appended meanwhile)."""

    def __init__(self, *versions):
        self.versions, self.reads = list(versions), 0

    def load(self):
        self.reads += 1
        return self.versions[min(self.reads - 1, len(self.versions) - 1)]


def test_approvals_are_reread_immediately_before_each_send(tmp_path):
    case, payload, fp = ready_payload()
    good = [authorized("F-1", fp)]
    revoked = good + [row("authorization_revoked", finding_id="F-1", fingerprint=fp, batch_id="B-1", reason="no")]
    path = write_rows(tmp_path, good)
    source = accuse.ApprovalSource(approvals_path=path, run_id=RUN)
    assert source.load()  # what a caller saw before prepare()
    write_rows(tmp_path, revoked)  # the auditor revokes while the CLI prepares
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=source, allow_final=True, confirm=True,
                    transport=transport(calls))
    assert calls == []


def test_a_damaged_file_at_send_time_refuses(tmp_path):
    case, payload, fp = ready_payload()
    path = write_rows(tmp_path, [authorized("F-1", fp)])
    source = accuse.ApprovalSource(approvals_path=path, run_id=RUN)
    path.write_text(path.read_text() + '{"v": 1')
    with pytest.raises(accuse.AccuseRefused, match="damaged"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=source, allow_final=True, confirm=True,
                    transport=transport([]))


def test_a_preview_file_is_an_offline_approval_on_final(tmp_path):
    case, payload, fp = ready_payload()
    preview = tmp_path / "p.json"
    preview.write_text(json.dumps([accuse.preview_record(case, payload)]))
    approvals = accuse.load_approvals(approved_file=preview)
    assert approvals[0].offline
    calls = []
    with pytest.raises(accuse.AccuseRefused, match="second factor"):
        accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                    transport=transport(calls))
    accuse.send("final", payload, SETTINGS, case=case, approvals=approvals, allow_final=True, confirm=True,
                accept_offline_approval=True, transport=transport(calls))
    assert len(calls) == 1


def test_a_changed_reasoning_is_never_sent_on_an_old_approval(tmp_path):
    case, payload, fp = ready_payload()
    old = {**payload, "reasoning": payload["reasoning"].replace("Lior S. Benwick", "Lior S. Benwick", 1) + " Also."}
    preview = tmp_path / "p.json"
    preview.write_text(json.dumps([accuse.preview_record(case, old)]))
    approvals = accuse.load_approvals(approved_file=preview)
    assert not hasattr(accuse, "with_approved_reasoning")
    with pytest.raises(accuse.AccuseRefused, match="no approval"):
        accuse.send("practice", payload, SETTINGS, case=case, approvals=approvals, transport=transport([]))


def test_replace_runs_every_check_before_withdrawing(tmp_path):
    case, payload, fp = ready_payload()
    calls = []
    accuse.send("final", payload, SETTINGS, case=case, approvals=approve(case, payload), allow_final=True,
                confirm=True, transport=transport(calls))
    changed = {**payload, "transaction_ids": [GHOST_PAY]}
    fp2 = accuse.approval_fingerprint(case.hypothesis_id, case.person_id, changed)
    offline = accuse.load_approvals(approvals_path=write_rows(
        tmp_path, [authorized("F-2", fp2, mode="offline", verified=False)]), run_id=RUN)
    with pytest.raises(accuse.AccuseRefused, match="second factor"):
        accuse.replace("final", CULPRIT, changed, SETTINGS, case=case, approvals=offline, allow_final=True,
                       confirm=True, transport=transport(calls))
    assert [c.method for c in calls] == ["POST"]  # nothing withdrawn
    assert [a["response"]["accusation_id"] for a in accuse.accusations("final")] == ["acc-1"]


def test_vonage_needs_a_matching_verified_code_row(tmp_path):
    case, payload, fp = ready_payload()
    approvals = accuse.load_approvals(approvals_path=write_rows(tmp_path, [authorized("F-1", fp)], otp=False),
                                      run_id=RUN)
    assert approvals[0].offline  # verified on paper, but no consumed code for its challenge
    with pytest.raises(accuse.AccuseRefused, match="second factor"):
        send_final(case, payload, approvals, [])
    no_challenge = authorized("F-1", fp)
    no_challenge["challenge_id"] = None
    approvals = accuse.load_approvals(approvals_path=write_rows(tmp_path, [no_challenge]), run_id=RUN)
    assert approvals[0].offline


@pytest.mark.parametrize("bad", ["empty profile", "objects as finding ids"])
def test_contract_violations_in_authorisations_are_damage(tmp_path, bad):
    case, payload, fp = ready_payload()
    r = authorized("F-1", fp)
    if bad == "empty profile":
        r["profile"] = ""
    else:
        r["finding_ids"], r["fingerprints"] = [{"id": "F-1"}], {"F-1": fp}
    with pytest.raises(accuse.ApprovalsDamaged):
        accuse.load_approvals(approvals_path=write_rows(tmp_path, [r], otp=False), run_id=RUN)


# ------------------------------------------------------------------ fix round 2: reasoning a judge reads


def judged_case():
    """A redirected-pay case as the gate words it: a routing leg, the same leg in a check's words, a benefit, a
    knowing act, the person's own message and two cited entries with the gate's reasons."""
    case, facts, clerk = ghost_case()
    words = ("The new account is on the record now; please make sure every payment for Kenji goes there from this "
             "month on, including the arrears for May and June that were held back while the record was being set "
             "up, and tell me once it is done so I can confirm with him.")
    msg = fact("doc-msg", "entry_correspondence", "statement", [GHOST_PAY], CULPRIT, quote=words, value=words,
               name="Lior S. Benwick", counterparty="Odo T. Marrick (p-90002)")
    facts.append(msg)
    by = {f.document_id: f for f in facts}
    case.components = [
        comp("contradiction", "payments owed to p-90004 went to account acct-555, held by Mei R. Oaks, their household "
                              "contact (Lior S. Benwick)", [by["doc-ps2"].fact_id, by["doc-ch1"].fact_id],
             ["doc-ps2", "doc-ch1"], [GHOST_PAY, GHOST_PAY2], route="routed_account"),
        comp("contradiction", "Account ACCT-555 is on file or paid for Kenji Q. Shade (p-90004, Production technician), "
                              "but the bank details on file name Mei R. Oaks (a name not on the staff list) as the account "
                              "holder", [by["doc-ah"].fact_id], ["doc-ah"], [GHOST_PAY], route="payee_account_held_by_other"),
        comp("own_benefit", "Lior S. Benwick created the record that is paid into it (entry_change_history doc-ch1); the "
                            "account is held by Mei R. Oaks, their household contact",
             [by["doc-ch1"].fact_id, by["doc-pf"].fact_id], ["doc-ch1", "doc-pf"], [GHOST_PAY], route="arranged_routing"),
        comp("knowledge", "Lior S. Benwick personally routed p-90004's money to an account held by Mei R. Oaks, their "
                          "household contact; that cannot be done unknowingly", [by["doc-ch1"].fact_id], ["doc-ch1"],
             [GHOST_PAY], route="self_dealing"),
        comp("knowledge", "the cross-check shows Lior S. Benwick was told or asserted something the documents "
                          "contradict", [msg.fact_id], ["doc-msg"], [GHOST_PAY], route="told_or_asserted"),
    ]
    case.received.append("doc-msg")
    case.scheme_entry_reasons = {GHOST_PAY: "payslip doc-ps2 pays acct-555 for p-90004",
                                 GHOST_PAY2: "payee_account_held_by_other: Account ACCT-555 is on file or paid for "
                                             "Kenji Q. Shade (p-90004), but the bank details on file name Mei R. Oaks"}
    return case, facts, clerk, words


def test_the_persons_own_words_are_never_cut_while_characters_are_spare():
    case, facts, clerk, words = judged_case()
    _, text = built(case, facts, clerk)
    assert len(text) < 4000 and words in text


def test_the_opening_sentence_claims_nothing_the_documents_do_not_show():
    case, facts, clerk, _ = judged_case()
    _, text = built(case, facts, clerk)
    opening = accuse._sentences(text)[0]
    assert "account" in opening and "Lior S. Benwick" in opening
    assert "paid twice" not in opening and "unusual" not in opening


def test_each_cited_entry_is_explained_in_a_clause():
    case, facts, clerk, _ = judged_case()
    payload, text = built(case, facts, clerk)
    for entry in payload["transaction_ids"]:
        assert re.search(r"^- " + re.escape(entry) + r": (the payment of|the invoice|the payroll entry|the expense claim|the entry)", text,
                         re.MULTILINE), entry


def test_no_sentence_repeats_a_leg_in_check_wording():
    case, facts, clerk, _ = judged_case()
    _, text = built(case, facts, clerk)
    for check_words in ("is on file or paid for", "a name not on the staff list", "cross-check", "their household contact ("):
        assert check_words not in text, check_words
    assert text.count("ACCT-555") <= 4


def test_references_are_unambiguous():
    case, facts, clerk, _ = judged_case()
    _, text = built(case, facts, clerk)
    assert "household contact" not in text and "their household" not in text.split("Why this is not an error:")[0]
    assert "Kenji Q. Shade" in text and "p-90004" not in text  # task 63: other people by name only


def test_one_sentence_on_extent_from_the_ledger():
    case, facts, clerk, _ = judged_case()
    rows = LEDGER_ROWS + [{"entry_number": f"PR-08{i}", "posting_date": f"2025-0{8 + i // 10}-{10 + i % 10}",
                           "source": "Payroll", "document_number": f"PAYSLIP-8{i}",
                           "memo": f"Payroll employee 700004"} for i in range(3)]
    text = accuse.write_reasoning(case, people(), facts=facts, around=[clerk], ledger=accuse.ListLedger(rows))
    # task 63: the extent is in the scale line, as unexamined ledger entries of the same pattern
    assert re.search(r"the ledger has (3|three) further entries of the same pattern", text.split("\n")[1]), text
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received),
                                   ledger=accuse.ListLedger(rows))
    assert not set(payload["transaction_ids"]) & {"PR-080", "PR-081", "PR-082", "PR-0000"}


def test_extent_entries_are_the_entries_the_extent_sentence_counts():
    case, facts, _, _ = judged_case()
    rows = LEDGER_ROWS + [{"entry_number": f"PR-08{i}", "posting_date": f"2025-08-1{i}", "source": "Payroll",
                           "document_number": f"PAYSLIP-8{i}", "memo": "Payroll employee 700004"} for i in range(3)]
    by_id = {f.fact_id: f for f in facts}
    for cited in ([GHOST_PAY], [GHOST_PAY, GHOST_PAY2], [GHOST_PAY, "PR-080"]):
        entries = accuse.extent_entries(case, people(), by_id, cited, ledger=accuse.ListLedger(rows))
        text = accuse.extent_sentence(case, people(), by_id, cited, ledger=accuse.ListLedger(rows))
        assert entries == sorted(entries) and not set(entries) & set(cited)
        assert not set(entries) & {"PR-0000", OTHER}  # before the act; another source
        assert re.search(rf"the ledger shows {len(entries)} further entr", text), (cited, entries, text)
    assert accuse.extent_entries(case, people(), by_id, [GHOST_PAY], ledger=accuse.ListLedger(rows)) == \
        sorted(["PR-080", "PR-081", "PR-082", GHOST_PAY2])
    assert accuse.extent_entries(case, people(), by_id, [], ledger=accuse.ListLedger(rows)) == []
    assert accuse.extent_entries(case, people(), by_id, [GHOST_PAY]) == []


# ------------------------------------------------------------------ task 19a: promotions never widen the rules


def test_a_promotion_never_unlocks_a_held_or_merged_case():
    case, facts, clerk = ghost_case(status="strong_candidate")
    case.components = [c for c in case.components if c.name != "knowledge"]
    case.component_facts = list(facts)
    promo = accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                             case_fingerprint=accuse.case_fingerprint(case), promoted_by="Avery Q. Ledgerwood",
                             reason="The payroll lead confirmed it in our interview with the whole team.",
                             acknowledged_checks=accuse.promotion_checks(case), at="2026-11-29T09:00:00Z")
    promotions = {(case.hypothesis_id, case.person_id): promo}
    reasoning = accuse.write_reasoning(case, people(), facts=facts, around=[clerk], promotion=promo)
    payload = accuse.build_payload(case, people(), reasoning, facts=facts, received=set(case.received), promotion=promo)
    other, _, _ = ghost_case()  # a ready case of the same person: never merged with a promoted one
    with pytest.raises(ValueError):
        accuse.build_payload(case, people(), reasoning, facts=facts, received=set(case.received), also=[other],
                             promotion=promo)
    with pytest.raises(accuse.AccuseRefused):
        accuse.check_send("practice", payload, case, also=[other], approvals=approve(case, payload),
                          promotions=promotions)
    case.status = "held"  # the same record on a held case
    with pytest.raises(accuse.AccuseRefused):
        accuse.check_send("practice", payload, case, approvals=approve(case, payload), promotions=promotions)
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("practice", payload, SETTINGS, case=case, approvals=approve(case, payload), promotions=promotions,
                    transport=transport(calls))
    assert calls == []


# ------------------------------------------------------------------ task 22: the organiser's style


SUPPLIER = "supplier-90010"
ROUTED_PAY, ROUTED_PAY2 = "AP-0101", "AP-0102"
ROUTED_WORDS = "The supplier has moved bank. The new details are on the record; please pay the next invoices there."
INTERNAL = re.compile(r"\broute|component|\bgate\b|mismatch|hypothes|severity|strong candidate|self.dealing|"
                      r"own.benefit|told.or.asserted|arranged.routing|routed.account|cross", re.IGNORECASE)


def routed_case():
    """Lior S. Benwick put his partner's account on a supplier record and told the clerk to pay into it."""
    from auditclue.gate_counters import CounterFact
    from auditclue.roles import Role

    change = fact("doc-chg", "entry_change_history", "changed_by", [ROUTED_PAY], CULPRIT, counterparty=SUPPLIER,
                  value="bank_notice", date="2025-02-04T09:55", label="Changed by",
                  quote="2025-02-04 09:55 | Lior S. Benwick (p-90001) | supplier-90010 | vendors | bank_notice | - | ACCT-777")
    change.details = {"Changed at": "2025-02-04T09:55", "Changed by": "Lior S. Benwick (p-90001)", "Record": SUPPLIER,
                      "Record type": "vendors", "Field": "bank_notice", "Old value": "-", "New value": "ACCT-777"}
    pay = fact("doc-pi", "payment_instruction", "payee_account", [ROUTED_PAY], counterparty="PAYREF-0101",
               value="ACCT-777", label="Beneficiary account", quote="Beneficiary account: ACCT-777")
    party = fact("doc-pi", "payment_instruction", "party", [ROUTED_PAY], counterparty="PAYREF-0101", value=SUPPLIER,
                 label="Supplier", quote="Supplier: Brackwell Tools Ltd (supplier-90010)")
    holder = fact("doc-ah", "account_holder", "account_holder", [ROUTED_PAY], counterparty="ACCT-777",
                  label="Account holder", quote="Account holder: Mei R. Oaks")
    holder_at = fact("doc-ah", "account_holder", "address", [ROUTED_PAY], counterparty="ACCT-777",
                     value="12 Quarry Lane; Eastmere", label="Holder address",
                     quote="Holder address: 12 Quarry Lane; Eastmere")
    house = fact("doc-pf", "personnel_file", "household_contact", [], counterparty=CULPRIT, value="partner",
                 label="Contact", quote="Mei R. Oaks | partner | 12 Quarry Lane; Eastmere")
    house.details = {"Contact": "Mei R. Oaks", "Relationship": "partner", "Address": "12 Quarry Lane; Eastmere"}
    home = fact("doc-pf", "personnel_file", "address", [], CULPRIT, counterparty=CULPRIT,
                value="12 Quarry Lane; Eastmere", label="Home address", quote="Home address: 12 Quarry Lane; Eastmere")
    msg = fact("doc-msg", "entry_correspondence", "sent_message", [ROUTED_PAY], CULPRIT, quote=ROUTED_WORDS,
               counterparty="Odo T. Marrick (p-90002)", value="Bank details", date="2025-02-09", label="From")
    statement = fact("doc-bs", "bank_statement", "bank_account", [ROUTED_PAY2], counterparty="ACCT-100",
                     value="ACCT-777", label="Account",
                     quote="2025-03-01 | AP-0102 | Supplier payment | 1200.00 | - | - | Brackwell Tools Ltd | ACCT-777")
    statement.details = {"Date": "2025-03-01", "Journal entry": ROUTED_PAY2, "Description": "Supplier payment",
                         "Paid out": "1200.00", "Paid in": "", "Balance": "", "Counterparty": "Brackwell Tools Ltd",
                         "Account": "ACCT-777"}
    facts = [change, pay, party, holder, holder_at, house, home, msg, statement]
    ids = lambda *fs: [f.fact_id for f in fs]  # noqa: E731
    hyp = Hypothesis(hypothesis_id="H-routed", subject_id=SUPPLIER, subject_kind="supplier", subject_name="Brackwell Tools Ltd",
                     scheme="duplicate_payments", lead_ids=["dup-1"], entry_ids=[ROUTED_PAY, ROUTED_PAY2],
                     leads=[LeadRef(lead_id="dup-1", pattern="duplicate_payment", strength=0.9,
                                    entry_ids=[ROUTED_PAY, ROUTED_PAY2])], candidate_person_ids=[CULPRIT, CLERK])
    comps = [
        comp("contradiction", "payments owed to supplier-90010 went to account acct-777, held by Mei R. Oaks, their "
                              "household contact", ids(pay, party, holder, holder_at, house, statement),
             ["doc-pi", "doc-ah", "doc-pf", "doc-bs"], [ROUTED_PAY, ROUTED_PAY2], route="routed_account"),
        comp("own_benefit", "Lior S. Benwick changed the record's bank account (entry_change_history doc-chg)",
             ids(change, home), ["doc-chg", "doc-pf"], [ROUTED_PAY], route="arranged_routing"),
        comp("knowledge", "Lior S. Benwick personally routed supplier-90010's money; that cannot be done unknowingly",
             ids(change), ["doc-chg"], [ROUTED_PAY], route="self_dealing"),
        comp("knowledge", "the cross-check shows Lior S. Benwick was told or asserted something the documents "
                          "contradict", ids(msg), ["doc-msg"], [ROUTED_PAY], route="told_or_asserted"),
    ]
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-routed", lead_id="dup-1", hypothesis=hyp, status="ready",
                    components=comps, component_facts=list(facts), person_name="Lior S. Benwick",
                    title="HR business partner", received=sorted({f.document_id for f in facts}))
    case.scheme_entry_ids = [ROUTED_PAY, ROUTED_PAY2]
    case.scheme_entry_reasons = {ROUTED_PAY: "payment_instruction doc-pi pays acct-777 for supplier-90010"}
    clerk = CaseFile(person_id=CLERK, hypothesis_id="H-routed", lead_id="dup-1", hypothesis=hyp, status="open",
                     person_name="Odo T. Marrick", roles=[Role(role="preparer", strength="weak", entry_ids=[ROUTED_PAY])],
                     not_to_blame="keyed 2 entries as Payroll administrator; no document shows an interest")
    boss = CaseFile(person_id=APPROVER, hypothesis_id="H-routed", lead_id="dup-1", hypothesis=hyp, status="open",
                    person_name="Basil K. Thorne", roles=[Role(role="approver", strength="weak", entry_ids=[ROUTED_PAY])])
    declared = CaseFile(person_id=GHOST, hypothesis_id="H-routed", lead_id="dup-1", hypothesis=hyp, status="cleared",
                        person_name="Kenji Q. Shade", roles=[Role(role="declared_interest", strength="weak")],
                        counter=[CounterFact(counter_id="c-1", kind="declared_interest", clears=True, source="registry",
                                             level=3, question="p-90004 declared an interest in Brackwell Tools Ltd",
                                             ref={"type": "row", "file": "disclosures/all.csv", "row": 4,
                                                  "filed_on": "2024-06-08"},
                                             because="declared an interest in Brackwell Tools Ltd on the disclosures "
                                                     "register (filed 2024-06-08), as the rules require; a declared "
                                                     "interest is the innocent look-alike")])
    return case, facts, [clerk, boss, declared]


def routed_reasoning(**kw):
    case, facts, around = routed_case()
    return accuse.write_reasoning(case, people(), facts=facts, around=around, **kw)


def numbered(text):
    block = text.split("What the records show:", 1)[1].split("Why this is not an error:", 1)[0]
    return [line.strip() for line in block.strip().splitlines() if line.strip()]


def outside_quotes(text):
    return re.sub(r'"[^"]*"', '""', text)


def test_t22_sections_are_present_and_in_order():
    text = routed_reasoning()
    heads = ["What the records show:", "Why this is not an error:", "Entries:", "Not to blame:"]
    where = [text.index(h) for h in heads]
    assert where == sorted(where), where
    opening, scale = text[:where[0]].strip().split("\n")  # task 63: the scale line right under the opening
    assert scale.startswith("Scale: ")
    assert opening.startswith("Lior S. Benwick (p-90001), HR business partner, ")
    assert len(accuse._sentences(opening)) == 1 and opening.endswith(".")  # one sentence
    assert "Mei R. Oaks" in opening and "Brackwell Tools Ltd" in opening


def test_t22_one_fact_per_numbered_sentence_each_with_its_document():
    text = routed_reasoning()
    lines = numbered(text)
    assert len(lines) >= 4
    for i, line in enumerate(lines, start=1):
        assert line.startswith(f"{i}. "), line
        assert re.search(r"\[(doc-[\w]+|[\w/.-]+\.csv row \d+)(, doc-[\w]+)*\]\.$", line), line


def test_t22_every_cited_document_sits_next_to_a_fact():
    case, facts, around = routed_case()
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received))
    bracketed = {d for group in re.findall(r"\[([^\]]+)\]", text) for d in re.findall(r"doc-\w+", group)}
    assert payload["document_ids"] and set(payload["document_ids"]) <= bracketed
    assert {"doc-chg", "doc-pi", "doc-ah", "doc-pf", "doc-msg"} <= bracketed


def test_t22_the_persons_words_are_quoted_verbatim_and_in_full():
    text = routed_reasoning()
    assert f'"{ROUTED_WORDS}"' in text
    assert "On 9 Feb 2025 Lior S. Benwick wrote to Odo T. Marrick: " in text


def test_t22_no_forbidden_or_internal_words_and_no_raw_rows():
    text = routed_reasoning()
    assert not accuse.FORBIDDEN.search(text) and not FORBIDDEN.search(text)
    assert not INTERNAL.search(text), INTERNAL.search(text)
    assert "|" not in outside_quotes(text) and "_" not in re.sub(r"[\w.-]*\d[\w.-]*", "", text)
    assert "household contact" not in text and "This is not an error" not in text


def test_t22_length_within_the_target():
    text = routed_reasoning()
    assert 900 <= len(text) <= 2000, len(text)


def test_t22_change_log_row_as_a_sentence():
    lines = numbered(routed_reasoning())
    assert lines[0] == ("1. On 4 Feb 2025 Lior S. Benwick changed the bank account on the supplier record of Brackwell "
                        "Tools Ltd to ACCT-777 [doc-chg].")  # the supplier's id came with its first mention


def test_t22_the_tie_between_person_and_money():
    text = routed_reasoning()
    assert "The account holder record for ACCT-777 names Mei R. Oaks, at 12 Quarry Lane, Eastmere [doc-ah]." in text
    assert "Lior S. Benwick's personnel file names Mei R. Oaks as partner, at the same address [doc-pf]." in text


def test_t22_names_first_with_their_id_then_by_name_only():
    text = outside_quotes(routed_reasoning())
    assert text.count("(p-90001") == 1  # task 63: the accused person's id once, at the first mention
    for rid in ("p-90002", SUPPLIER):  # task 63: no other internal id in prose
        assert text.count(f"({rid}") == 0, rid
    assert re.search(r"(?<![\w(-])supplier-90010", text) is None  # never a bare id


def test_t22_entries_each_with_what_it_is():
    text = routed_reasoning()
    entries = text.split("Entries:", 1)[1].split("Not to blame:", 1)[0]
    assert "AP-0101: the entry for Brackwell Tools Ltd [doc-pi]" in entries  # no ledger row: kind unknown
    assert "AP-0102: the payment of 1,200.00 to Brackwell Tools Ltd on 1 Mar 2025 [doc-bs]" in entries  # its bank row


def test_t22_not_to_blame_and_the_look_alike_with_its_records_path():
    text = routed_reasoning()
    blame = text.split("Not to blame:", 1)[1]
    assert "Odo T. Marrick" in blame and "Basil K. Thorne" in blame
    assert ("Kenji Q. Shade also has an interest in Brackwell Tools Ltd, but declared it on the disclosures "
            "register on 8 Jun 2024 [disclosures/all.csv row 4].") in blame


def test_t22_a_register_without_a_records_path_is_never_given_one():
    case, facts, around = routed_case()
    around[2].counter[0].ref = {"type": "row", "file": "disclosures", "row": 4, "filed_on": "2024-06-08"}
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    assert "disclosures/" not in text and ".csv" not in text
    assert "declared it on the disclosures register on 8 Jun 2024 (row 4)." in text


def test_t22_why_it_is_not_an_error():
    text = routed_reasoning()
    why = text.split("Why this is not an error:", 1)[1].split("Entries:", 1)[0]
    assert "Lior S. Benwick changed the bank details personally, and the money went to an account of their household." in why
    assert len(accuse._sentences(why.strip())) <= 3  # task 63: the act, the words, then the repetition


def test_t22_asked_and_kept_it():
    case, facts, clerk = ghost_case()
    words = "The amounts are as submitted."
    asked = "One receipt total differs from the amount claimed. Please confirm which is right."
    msgs = []
    for day in ("2025-10-11", "2025-12-11"):
        msgs.append(fact("doc-mail", "entry_correspondence", "statement", [GHOST_PAY], CLERK, quote=asked,
                         counterparty="Lior S. Benwick (p-90001)", date=day, value=f"asks {day}"))
        msgs.append(fact("doc-mail", "entry_correspondence", "statement", [GHOST_PAY], CULPRIT, quote=words,
                         counterparty="Odo T. Marrick (p-90002)", date=day[:-2] + "12", value=f"answers {day}"))
    facts += msgs
    case.components.append(comp("knowledge", "told", [m.fact_id for m in msgs], ["doc-mail"], [GHOST_PAY],
                                route="told_or_asserted"))
    case.received.append("doc-mail")
    _, text = built(case, facts, clerk)
    assert f'On 11 Oct 2025 Odo T. Marrick wrote to Lior S. Benwick: "{asked}" [doc-mail].' in text
    assert f'On 12 Oct 2025 Lior S. Benwick replied: "{words}" [doc-mail].' in text
    assert "The same messages were sent again on 11 Dec 2025 and 12 Dec 2025 [doc-mail]." in text
    assert "Lior S. Benwick was asked about it twice and stood by it each time." in text


def test_t22_approvals_recorded_in_another_name_make_that_person_the_trap():
    case, facts, around = routed_case()
    rows = []
    for i, (entry, day) in enumerate(((ROUTED_PAY, "2025-01-14T14:08"), (ROUTED_PAY2, "2025-01-17T10:09"))):
        f = fact(f"doc-ap{i}", "entry_change_history", "changed_by", [entry], CULPRIT, counterparty=entry,
                 value="approval", date=day, label="Changed by",
                 quote=f"{day.replace('T', ' ')} | Lior S. Benwick (p-90001) | {entry} | manual_journals | approval | "
                       f"pending | approved as p-90003")
        f.details = {"Changed at": day, "Record": entry, "Record type": "manual_journals", "Field": "approval",
                     "Old value": "pending", "New value": "approved as p-90003"}
        rows.append(f)
    facts += rows
    case.components.append(comp("contradiction", "approved as another", [f.fact_id for f in rows],
                                ["doc-ap0", "doc-ap1"], [ROUTED_PAY], route="test"))
    case.component_facts += rows
    case.received += ["doc-ap0", "doc-ap1"]
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    assert ("On 14 Jan 2025 and 17 Jan 2025 Lior S. Benwick changed the approval of entries AP-0101 and AP-0102 from "
            "pending to approved as Basil K. Thorne [doc-ap0, doc-ap1].") in text
    assert ("Basil K. Thorne's name is on the approvals, but the change log shows Lior S. Benwick recorded them "
            "[doc-ap0, doc-ap1].") in text


def test_t22_deterministic_across_hash_seeds():
    import os
    import subprocess
    import sys
    from pathlib import Path

    tests = Path(__file__).resolve().parent
    script = (f"import sys; sys.path[:0] = [{str(tests.parent)!r}, {str(tests)!r}]\n"
              "import test_accuse as t\nsys.stdout.write(t.routed_reasoning())")
    outputs = set()
    for seed in ("0", "1", "2", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True)
        outputs.add(done.stdout)
    assert len(outputs) == 1 and next(iter(outputs)) == routed_reasoning()


def test_t22_a_promoted_finding_keeps_its_ending():
    case, facts, around = routed_case()
    case.status = "strong_candidate"
    case.components = [c for c in case.components if c.name != "knowledge"]
    promo = accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                             case_fingerprint=accuse.case_fingerprint(case), promoted_by="Avery Q. Ledgerwood",
                             reason="The supplier confirmed in writing that it never changed its bank.",
                             acknowledged_checks=accuse.promotion_checks(case))
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, promotion=promo)
    ending = accuse.judgement_sentence(case, promo, "Lior S. Benwick")
    assert text.endswith("\n" + ending) and text.endswith(accuse.own_words(promo.reason))
    assert text.count("is the auditor's") == 1 and len(text) <= accuse.MAX_REASONING  # task 63: one conclusion


def test_t22_length_pressure_keeps_the_words_and_the_tie():
    case, facts, around = routed_case()
    long_words = " ".join(["The supplier asked me to confirm the new account by phone, which I did."] * 30)
    msg = next(f for f in facts if f.kind == "sent_message")
    msg.quote = long_words
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    assert len(text) <= accuse.MAX_REASONING
    assert long_words in text and "names Mei R. Oaks" in text


# ------------------------------------------------------------------ task 22 follow-up: accuracy


ROUTED_LEDGER = [
    {"entry_number": ROUTED_PAY, "posting_date": "2025-02-20", "source": "Accounts Payable", "document_number": "INV-77",
     "memo": "Brackwell Tools Ltd inv INV-77", "amount": "500"},
    {"entry_number": ROUTED_PAY2, "posting_date": "2025-03-01", "source": "Cash Disbursements",
     "document_number": "PAYREF-0102", "memo": "AP pymt - Brackwell Tools Ltd inv INV-77", "amount": "500"},
]


def routed_with_entry_documents():
    case, facts, around = routed_case()
    invoice = fact("doc-inv", "supplier_invoice", "amount", [ROUTED_PAY], counterparty="INV-77", value="500.00",
                   label="Total", quote="Total: 500.00")
    order = fact("doc-pi2", "payment_instruction", "payee_account", [ROUTED_PAY2], counterparty="PAYREF-0102",
                 value="ACCT-777", label="Beneficiary account", quote="Beneficiary account: ACCT-777")
    facts += [invoice, order]  # held documents of the entries themselves, outside the evidence
    return case, facts, around


def test_t22b_entry_lines_say_what_the_entry_is_from_the_ledger_and_cite_its_own_document():
    case, facts, around = routed_with_entry_documents()
    case.received += ["doc-inv", "doc-pi2"]
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(ROUTED_LEDGER))
    entries = text.split("Entries:", 1)[1].split("Not to blame:", 1)[0]
    assert "- AP-0101: the invoice INV-77 of Brackwell Tools Ltd for 500.00 [doc-inv]." in entries
    assert "- AP-0102: the payment of 500.00 to Brackwell Tools Ltd on 1 Mar 2025 [doc-pi2]." in entries
    assert "doc-pi]" not in entries  # the payment instruction of another entry is never this entry's document


def test_t22b_an_entry_of_unknown_kind_is_called_the_entry():
    entries = routed_reasoning().split("Entries:", 1)[1].split("Not to blame:", 1)[0]
    assert "- AP-0101: the entry for Brackwell Tools Ltd [doc-pi]." in entries
    assert "the payment for" not in entries


UNLISTED_ACCT = "ACCT-888"


def unlisted_case():
    """Lior S. Benwick prepared a wire to 'Larkspur Counsel', a payee on no list, into his own payroll account."""
    prepared = fact("doc-wire", "wire_instruction", "prepared_by", [GHOST_PAY], CULPRIT, counterparty="WIRE-10",
                    label="Prepared by", quote="Prepared by: Lior S. Benwick (p-90001)")
    wire = fact("doc-wire", "wire_instruction", "payee_account", [GHOST_PAY], counterparty="WIRE-10",
                value=UNLISTED_ACCT, label="Beneficiary account", quote=f"Beneficiary account: {UNLISTED_ACCT}")
    named = fact("doc-wire", "wire_instruction", "beneficiary", [GHOST_PAY], counterparty="WIRE-10",
                 label="Beneficiary name", quote="Beneficiary name: Larkspur Counsel")
    own = fact("doc-slip", "payslip", "payee_account", [OWN_PAY], CULPRIT, counterparty="PAYSLIP-2025-01-1",
               value=UNLISTED_ACCT, label="Paid to account", quote=f"Paid to account: {UNLISTED_ACCT}")
    setup = [fact("doc-setup", "payee_setup", "payee_name", [GHOST_PAY, OWN_PAY], counterparty=UNLISTED_ACCT,
                  label="Payee name as keyed", quote="Payee name as keyed: Larkspur Counsel"),
             fact("doc-setup", "payee_setup", "field", [GHOST_PAY, OWN_PAY], counterparty=UNLISTED_ACCT,
                  value="payee setup form", label="Set up from", quote="Set up from: payee setup form"),
             fact("doc-setup", "payee_setup", "date", [GHOST_PAY, OWN_PAY], counterparty=UNLISTED_ACCT,
                  value="2025-01-27", label="First paid on", quote="First paid on: 2025-01-27"),
             fact("doc-setup", "payee_setup", "field", [GHOST_PAY, OWN_PAY], counterparty=UNLISTED_ACCT,
                  value=OWN_PAY, label="First payment", quote=f"First payment: {OWN_PAY}")]
    facts = [prepared, wire, named, own, *setup]
    hyp = Hypothesis(hypothesis_id="H-unlisted", subject_id="Larkspur Counsel", subject_kind="unknown",
                     subject_name="Larkspur Counsel", scheme="unregistered_payee", lead_ids=["l-1"],
                     entry_ids=[GHOST_PAY], candidate_person_ids=[CULPRIT])
    comps = [comp("contradiction", "payments owed to larkspur counsel went to their own account",
                  [wire.fact_id, own.fact_id], ["doc-wire", "doc-slip"], [GHOST_PAY], route="routed_account"),
             comp("own_benefit", "prepared it", [prepared.fact_id, own.fact_id], ["doc-wire", "doc-slip"], [GHOST_PAY],
                  route="arranged_routing")]
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-unlisted", lead_id="l-1", hypothesis=hyp, status="ready",
                    components=comps, component_facts=[prepared, wire, named, own], person_name="Lior S. Benwick",
                    title="HR business partner", received=sorted({f.document_id for f in facts}))
    case.scheme_entry_ids = [GHOST_PAY]
    case.scheme_entry_reasons = {GHOST_PAY: f"wire_instruction doc-wire pays {UNLISTED_ACCT.lower()} for larkspur counsel"}
    return case, facts


def test_t22b_a_payee_on_no_list_is_not_owed_money():
    case, facts = unlisted_case()
    text = accuse.write_reasoning(case, people(), facts=facts)
    opening = text.split("\n", 1)[0]
    assert opening == ("Lior S. Benwick (p-90001), HR business partner, paid company money to a payee named Larkspur "
                       "Counsel whose bank account was Benwick's own payroll account.")
    assert "owed to" not in text
    assert ("The payee setup record for ACCT-888 gives no address and was set up from a payee setup form; the first "
            "payment into the account, on 27 Jan 2025, was Lior S. Benwick's own payslip PAYSLIP-2025-01-1 "
            "[doc-setup, doc-slip].") in text


def test_t22b_a_listed_payee_is_still_owed_the_money():
    opening = routed_reasoning().split("\n", 1)[0]
    assert "had payments owed to Brackwell Tools Ltd paid into" in opening  # task 63: no supplier id in prose


def test_t22b_the_whole_message_body_is_quoted():
    case, facts, clerk = ghost_case()
    body = "Delivered direct to the line. I signed the receipts myself."
    said = fact("doc-mail", "entry_correspondence", "statement", [GHOST_PAY], CULPRIT, quote="I signed the receipts myself.",
                counterparty="Odo T. Marrick (p-90002)", date="2025-04-27", value="says she signed")
    sent = fact("doc-mail", "entry_correspondence", "sent_message", [GHOST_PAY], CULPRIT, quote=body,
                counterparty="Odo T. Marrick (p-90002)", value="Re: Deliveries", label="From", date="2025-04-27")
    sent.details = {"Subject": "Re: Deliveries", "At": "2025-04-27T10:18", "From": "Lior S. Benwick (p-90001)",
                    "To": "Odo T. Marrick (p-90002)"}
    facts += [said, sent]  # only the shorter statement is part of the evidence
    case.components.append(comp("knowledge", "told", [said.fact_id], ["doc-mail"], [GHOST_PAY], route="told_or_asserted"))
    case.received.append("doc-mail")
    _, text = built(case, facts, clerk)
    assert f'"{body}"' in text and text.count("I signed the receipts myself.") == 1


# ------------------------------------------------------------------ task 22c: documents, motives, cleared people, amount


def cited_docs(text):
    return list(dict.fromkeys(re.findall(r"doc-\w+", text)))


def test_t22c_every_cited_document_is_in_the_payload_and_back():
    case, facts, around = routed_with_entry_documents()
    case.received += ["doc-inv", "doc-pi2"]
    ledger = accuse.ListLedger(ROUTED_LEDGER)
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=ledger)
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received), ledger=ledger)
    assert set(payload["document_ids"]) == set(cited_docs(text))
    assert {"doc-inv", "doc-pi2"} <= set(payload["document_ids"])


def test_t22c_a_document_not_received_is_never_cited():
    case, facts, around = routed_with_entry_documents()  # doc-inv and doc-pi2 are held facts but not received
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(ROUTED_LEDGER))
    assert "doc-inv" not in text and "doc-pi2" not in text
    assert set(cited_docs(text)) <= set(case.received)


def many_entries_case(n=30):
    case, facts, around = routed_case()
    rows = []
    for i in range(n):
        entry, number = f"AP-1{i:03d}", f"INV-9{i:03d}"
        doc = f"doc-inv{i:03d}"
        facts.append(fact(doc, "supplier_invoice", "amount", [entry], counterparty=number, value="10.00",
                          label="Total", quote=f"Total: 10.00 {i}"))
        rows.append({"entry_number": entry, "posting_date": f"2025-04-{1 + i % 28:02d}", "source": "Accounts Payable",
                     "document_number": number, "memo": f"Brackwell Tools Ltd inv {number}", "amount": "10"})
        case.received.append(doc)
    case.scheme_entry_ids = [ROUTED_PAY, ROUTED_PAY2] + [r["entry_number"] for r in rows]
    return case, facts, around, accuse.ListLedger(ROUTED_LEDGER + rows)


def test_t22c_at_most_twenty_documents_and_the_tie_and_words_keep_theirs():
    case, facts, around, ledger = many_entries_case()
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=ledger)
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received), ledger=ledger)
    assert len(cited_docs(text)) <= accuse.MAX_DOCUMENTS
    assert set(payload["document_ids"]) == set(cited_docs(text))
    assert {"doc-ah", "doc-pf", "doc-msg"} <= set(cited_docs(text))  # the tie and the person's own words
    assert f'"{ROUTED_WORDS}" [doc-msg]' in text


def motive_case(summary_ref):
    case, facts, around = routed_case()
    case.components.append(comp("motive", "Lior S. Benwick certifies, is measured by or paid on covenant net leverage "
                                          "(FY2025); without the contradicted entries the threshold would have been "
                                          f"missed ({summary_ref}; leverage 3.4 instead of 3.6)", [], [],
                                [ROUTED_PAY], route="target_motive"))
    return accuse.write_reasoning(case, people(), facts=facts, around=around)


def test_t22c_a_target_motive_cites_its_records_file_by_path_and_row():
    text = motive_case("covenant_certificate/FY2025.csv row 2")
    assert ("Lior S. Benwick is measured against covenant net leverage (FY2025); without the cited "
            "entries the threshold would have been missed [covenant_certificate/FY2025.csv row 2].") in text
    assert "()" not in text and "[]" not in text


def test_t22c_a_target_motive_without_a_path_has_no_brackets():
    text = motive_case("the certificate")
    line = next(ln for ln in numbered(text) if "covenant net leverage" in ln)
    assert line.endswith("would have been missed.") and "()" not in text and "[]" not in text


def test_t22c_cleared_people_with_their_reason_and_source_ahead_of_the_generic_sentence():
    from auditclue.gate_counters import CounterFact

    case, facts, around = routed_case()
    boss = around[1]
    boss.status = "cleared"
    boss.counter = [CounterFact(counter_id="c-2", kind="delegation", clears=True, source="registry", level=2,
                                question="A delegation from Ines Q. Dorr to p-90003 was valid",
                                ref={"type": "row", "file": "delegations/all.csv", "row": 3},
                                because="approved under a delegation from Ines Q. Dorr valid on 1 of 1 approval date(s) "
                                        "(payments)")]
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    blame = text.split("Not to blame:", 1)[1]
    cleared = ("Basil K. Thorne approved under a delegation from Ines Q. Dorr valid on 1 of 1 approval "
               "date (payments) [delegations/all.csv row 3].")
    assert cleared in blame and blame.index(cleared) < blame.index("keyed the entries as their job")
    assert "Basil K. Thorne approved them" not in blame and "Basil K. Thorne approved the entries" not in blame  # not
    # listed again in the generic sentence


def test_t22c_amount_of_invoices_and_their_payments_counted_once():
    case, facts, around = routed_with_entry_documents()
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(ROUTED_LEDGER))
    scale = text.splitlines()[1]  # task 63: the total is the scale line's, right under the opening
    assert scale.startswith("Scale: 500.00 documented over 1 invoice and its payment (20 Feb–1 Mar 2025)")
    assert "Amount:" not in text


def test_t22c_amount_is_left_out_when_the_ledger_cannot_be_read():
    assert "Amount:" not in routed_reasoning()
    rows = [dict(r, amount="n/a") for r in ROUTED_LEDGER]
    case, facts, around = routed_case()
    assert "Amount:" not in accuse.write_reasoning(case, people(), facts=facts, around=around,
                                                   ledger=accuse.ListLedger(rows))


def test_t22c_amount_of_an_overclaim_is_the_excess_and_the_claim_total():
    case, facts, clerk = ghost_case()
    claim = fact("doc-claim", "claim_form", "claimed_by", [GHOST_PAY], CULPRIT, counterparty="EC-1",
                 label="Claimant", quote="Claimant: Lior S. Benwick")
    line = fact("doc-claim", "claim_form", "amount", [GHOST_PAY], CULPRIT, counterparty="Drivewell", value="96.58",
                label="Claimed", quote="2 | Travel | Drivewell | 2025-04-05 | 96.58 | -")
    line.details = {"Line": "2", "Merchant": "Drivewell", "Expense date": "2025-04-05", "Claimed": "96.58"}
    receipt = fact("doc-rcpt", "expense_receipt", "amount", [GHOST_PAY], counterparty="R-1", value="71.36",
                   label="Total", quote="Total: USD 71.36")
    facts += [claim, line, receipt]
    case.components = [comp("contradiction", "claim above receipt", [claim.fact_id, line.fact_id, receipt.fact_id],
                            ["doc-claim", "doc-rcpt"], [GHOST_PAY], route="claim_above_receipt")]
    case.received += ["doc-claim", "doc-rcpt"]
    case.scheme_entry_ids = [GHOST_PAY]
    rows = [{"entry_number": GHOST_PAY, "posting_date": "2025-04-29", "source": "Expense Claims",
             "document_number": "EC-1", "memo": "Expense claim EC-1 employee 700001", "amount": "239.94"}]
    text = accuse.write_reasoning(case, people(), facts=facts, around=[clerk], ledger=accuse.ListLedger(rows))
    assert text.splitlines()[1].startswith("Scale: 25.22 claimed above the receipt, on expense claim EC-1 of 239.94")
