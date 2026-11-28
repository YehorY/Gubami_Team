"""Accusations: payload, deterministic reasoning, guarded sending and the practice score."""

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


def comp(name, summary, fact_ids, document_ids, entry_ids):
    """A Component across gate versions (newer ones carry a route and scheme_entry_ids)."""
    fields = Component.model_fields
    extra = {"route": "test"} if "route" in fields else {}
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


def test_entries_exclude_where_the_person_is_the_rightful_payee():
    payload, _ = built()
    assert OWN_PAY not in payload["transaction_ids"]  # his own salary, merely paid into the same account
    assert payload["transaction_ids"][0] == GHOST_PAY


def test_entries_include_the_ledger_repetition_of_an_arranged_record():
    payload, _ = built()
    assert GHOST_PAY2 in payload["transaction_ids"]  # later pay to the record he created
    assert "PR-0000" not in payload["transaction_ids"]  # before he created it
    assert OTHER not in payload["transaction_ids"]  # same digits in another source


def test_each_entry_records_why_it_is_included():
    case, facts, _ = ghost_case()
    rows = accuse.select_entries(case, facts, people(), ledger=accuse.ListLedger(LEDGER_ROWS))
    why = {r.entry_id: r.why for r in rows}
    assert "contradiction" in why[GHOST_PAY]
    assert "700004" in why[GHOST_PAY2] or "Kenji Q. Shade" in why[GHOST_PAY2]


def test_documents_trimmed_to_twenty_most_supported():
    case, facts, clerk = ghost_case(extra_docs=21)
    payload, _ = built(case, facts, clerk)
    assert len(payload["document_ids"]) == 20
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
    llm = FakeLlm(lambda t: t.replace("The ledger", "In the ledger, the books"))
    reworded = built(llm=llm)[1]
    assert reworded != template and "In the ledger" in reworded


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


def test_send_posts_and_logs(data_dir):
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    result = accuse.send("practice", payload, SETTINGS, case=case, transport=transport(calls))
    assert result["correct"] is True
    assert calls[0].url.path == "/api/practice/accuse"
    assert json.loads(calls[0].content) == payload
    assert calls[0].headers["Authorization"] == "Bearer secret-token"
    lines = (data_dir / "practice" / "state" / "accusations.jsonl").read_text().splitlines()
    record = json.loads(lines[-1])
    assert record["payload"] == payload and record["response"]["accusation_id"] == "acc-1"
    assert record["person_id"] == CULPRIT and record["hypothesis_ids"] == ["H-ghost"] and record["at"]
    assert "secret-token" not in "\n".join(lines)


def test_send_refuses_a_case_that_is_not_ready():
    case, facts, _ = ghost_case()
    payload, _ = built()
    case.status = "strong_candidate"
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("practice", payload, SETTINGS, case=case, transport=transport(calls))
    assert calls == []


def test_final_needs_allow_final_and_confirm():
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("final", payload, SETTINGS, case=case, transport=transport(calls))
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("final", payload, SETTINGS, case=case, allow_final=True, transport=transport(calls))
    assert calls == []
    accuse.send("final", payload, SETTINGS, case=case, allow_final=True, confirm=True, transport=transport(calls))
    assert len(calls) == 1


def test_duplicates_are_refused():
    case, facts, _ = ghost_case()
    payload, _ = built()
    calls = []
    accuse.send("practice", payload, SETTINGS, case=case, transport=transport(calls))
    with pytest.raises(accuse.AccuseRefused):  # same person, same hypothesis
        accuse.send("practice", payload, SETTINGS, case=case, transport=transport(calls))
    other = case.model_copy(update={"hypothesis_id": "H-other"})
    with pytest.raises(accuse.AccuseRefused):  # same person, same entries
        accuse.send("practice", payload, SETTINGS, case=other, transport=transport(calls))
    changed = {**payload, "transaction_ids": ["PR-0099"]}
    with pytest.raises(accuse.AccuseRefused):  # new entries: a new claim, needs confirm again
        accuse.send("practice", changed, SETTINGS, case=other, transport=transport(calls))
    accuse.send("practice", changed, SETTINGS, case=other, confirm=True, transport=transport(calls))
    assert len(calls) == 2


def test_a_person_in_the_manual_log_counts_as_accused(data_dir):
    case, facts, _ = ghost_case()
    payload, _ = built()
    state = data_dir / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "accusations_manual.jsonl").write_text(json.dumps(
        {"at": "2026-01-01T00:00:00+00:00", "payload": {**payload, "reasoning": "earlier"},
         "response": {"recorded": True, "correct": True, "found": 1, "culprits": 6, "wrong": 0}}) + "\n")
    with pytest.raises(accuse.AccuseRefused):
        accuse.send("practice", payload, SETTINGS, case=case, transport=transport([]))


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


def test_duplicate_pattern_cites_the_later_copy_not_the_original():
    case, facts, clerk = ghost_case()
    case.hypothesis.leads.append(LeadRef(lead_id="dup-1", pattern="duplicate_payment", strength=0.8,
                                         entry_ids=["AP-0100", "AP-0101", "CD-0100", "CD-0101"]))
    rows = LEDGER_ROWS + [
        {"entry_number": "AP-0100", "posting_date": "2025-03-01", "source": "Accounts Payable", "amount": "500.00",
         "document_number": "INV-1", "memo": "inv INV-1"},
        {"entry_number": "AP-0101", "posting_date": "2025-03-20", "source": "Accounts Payable", "amount": "500.00",
         "document_number": "INV-1R", "memo": "inv INV-1R"},
        {"entry_number": "CD-0100", "posting_date": "2025-04-01", "source": "Cash Disbursements", "amount": "500.00",
         "document_number": "PAY-1", "memo": "pymt inv INV-1"},
        {"entry_number": "CD-0101", "posting_date": "2025-04-21", "source": "Cash Disbursements", "amount": "500.00",
         "document_number": "PAY-2", "memo": "pymt inv INV-1R"},
    ]
    cited = [r.entry_id for r in accuse.select_entries(case, facts, people(), ledger=accuse.ListLedger(rows))]
    assert "AP-0101" in cited and "CD-0101" in cited
    assert "AP-0100" not in cited and "CD-0100" not in cited
