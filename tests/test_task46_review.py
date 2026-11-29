"""Task 46: the outside review's findings on the accusation text, the payload and the export (gemreview1).

Invented names and numbers throughout; mock transports only."""

import json
import re

import httpx
import pytest

import test_accuse as ta
from auditclue import accuse, adapter
from auditclue.gate import MismatchRef

fact, comp, people = ta.fact, ta.comp, ta.people
CULPRIT, CLERK, GHOST = ta.CULPRIT, ta.CLERK, ta.GHOST


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


# ------------------------------------------------------------------ carbon 1: rightful pay vs a receipt claimed twice


def test_a_receipt_claimed_twice_is_not_rightful_pay_of_the_claimant():
    case, facts, _ = ta.ghost_case()
    e1, e2 = "EC-0901", "EC-0902"
    for doc, entry in (("doc-cl1", e1), ("doc-cl2", e2)):
        facts += [fact(doc, "claim_form", "field", [entry], label="Person ID", value=CULPRIT,
                       quote=f"Person ID: {CULPRIT}"),
                  fact(doc, "claim_form", "payee_account", [entry], CULPRIT, label="Reimbursed to account",
                       value="ACCT-321", quote="Reimbursed to account: ACCT-321")]
    case.hypothesis.mismatches = [MismatchRef(check="receipt_claimed_twice", entry_ids=[e1, e2], persons=[CULPRIT],
                                              person_roles={CULPRIT: ["claimed_same_receipt"]},
                                              severity_components={"contradiction": 0.5})]
    case.scheme_entry_ids = [e1, e2]
    assert [e.entry_id for e in accuse.select_entries(case, facts, people())] == [e1, e2]


# ------------------------------------------------------------------ carbon 3: reconcile vs withdrawn listings


@pytest.mark.parametrize("item", [{"status": "withdrawn"}, {"withdrawn": True},
                                  {"withdrawn_at": "2026-11-29T10:00:00Z"}])
def test_reconcile_never_takes_a_withdrawn_listing_for_a_standing_accusation(item):
    _, payload, _ = ta.ready_payload()
    accuse._append("final", {"at": "2026-11-29T11:00:00+00:00", "attempt_id": "u-1", "outcome": "unknown",
                             "person_id": CULPRIT, "payload": payload})
    listed = [{"accusation_id": "acc-old", "employee_id": payload["employee_id"], "name": payload["name"], **item}]
    tr = httpx.MockTransport(lambda r: httpx.Response(200, json={"limit": 200, "accusations": listed}))
    assert accuse.reconcile("final", ta.SETTINGS, transport=tr, allow_final=True) == []
    assert accuse.accusations("final") == [] and len(accuse.unresolved_unknowns("final")) == 1


def test_reconcile_skips_an_accusation_we_withdrew_even_when_the_listing_does_not_say_so():
    _, payload, _ = ta.ready_payload()
    accuse._append("final", {"at": "2026-11-29T09:00:00+00:00", "attempt_id": "a-0", "outcome": "recorded",
                             "person_id": CULPRIT, "payload": payload, "response": {"accusation_id": "acc-old"}})
    accuse._append("final", {"at": "2026-11-29T10:00:00+00:00", "withdrawn_at": "2026-11-29T10:00:00+00:00",
                             "accusation_id": "acc-old", "http": 200, "outcome": "withdrawn"})
    accuse._append("final", {"at": "2026-11-29T11:00:00+00:00", "attempt_id": "u-1", "outcome": "unknown",
                             "person_id": CULPRIT, "payload": payload})
    listed = [{"accusation_id": "acc-old", "employee_id": payload["employee_id"], "name": payload["name"]}]
    tr = httpx.MockTransport(lambda r: httpx.Response(200, json={"limit": 200, "accusations": listed}))
    assert accuse.reconcile("final", ta.SETTINGS, transport=tr, allow_final=True) == []


# ------------------------------------------------------------------ carbon 4: a motive in a held (flat) document


def test_a_target_motive_in_a_held_document_cites_that_document():
    doc = "doc-0123456789abcdef0123"
    case, facts, around = ta.routed_case()
    case.components.append(comp("motive", "Lior S. Benwick certifies, is measured by or paid on the sales bonus target "
                                          "(FY2025); without the contradicted entries the threshold would have been "
                                          f"missed ({doc}__incentive_statement-p-90001.csv line 6: Target | 50000)",
                                [], [], [ta.ROUTED_PAY], route="target_motive"))
    case.received.append(doc)
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    line = next(ln for ln in ta.numbered(text) if "sales bonus target" in ln)
    assert line.endswith(f"would have been missed [{doc}].")
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received))
    assert doc in payload["document_ids"]


def test_a_target_motive_in_a_document_not_received_cites_nothing():
    case, facts, around = ta.routed_case()
    case.components.append(comp("motive", "Lior S. Benwick certifies, is measured by or paid on the sales bonus target "
                                          "(FY2025); without the contradicted entries the threshold would have been "
                                          "missed (doc-0123456789abcdef0999__incentive_statement-p-90001.csv line 6)",
                                [], [], [ta.ROUTED_PAY], route="target_motive"))
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    assert "doc-0123456789abcdef0999" not in text and "__incentive" not in text


# ------------------------------------------------------------------ carbon 5 / neon 7: each claim by its own number


def two_claims():
    case, facts, clerk = ta.ghost_case()
    new = []
    for doc, ref, day, value, entry in (("doc-c1", "EC-1", "2025-03-01", "90.00", ta.GHOST_PAY),
                                         ("doc-c2", "EC-2", "2025-04-01", "120.00", ta.GHOST_PAY2)):
        new.append(fact(doc, "claim_form", "claimed_by", [entry], CULPRIT, counterparty=ref, label="Claimant",
                        quote="Claimant: Lior S. Benwick", date=day))
        line = fact(doc, "claim_form", "amount", [entry], CULPRIT, counterparty="Drivewell", value=value,
                    label="Claimed", quote=f"1 | Travel | Drivewell | {day} | {value} | -", date=day)
        line.details = {"Line": "1", "Merchant": "Drivewell", "Expense date": day, "Claimed": value}
        new.append(line)
    facts += new
    case.components = [comp("contradiction", "claim above receipt", [f.fact_id for f in new], ["doc-c1", "doc-c2"],
                            [ta.GHOST_PAY, ta.GHOST_PAY2], route="claim_above_receipt")]
    case.received += ["doc-c1", "doc-c2"]
    return case, facts, clerk


def test_each_claim_line_carries_the_number_of_its_own_claim():
    case, facts, clerk = two_claims()
    text = accuse.write_reasoning(case, people(), facts=facts, around=[clerk])
    assert "Claim EC-1 line 1 asks for 90.00 for Drivewell on 1 Mar 2025 [doc-c1]." in text
    assert "Claim EC-2 line 1 asks for 120.00 for Drivewell on 1 Apr 2025 [doc-c2]." in text


# ------------------------------------------------------------------ carbon 6 / neon 1: never over 4,000 characters


def test_forty_long_quotes_still_fit_the_api_limit_and_the_payload_builds():
    case, facts, around = ta.routed_case()
    msgs = []
    for i in range(40):
        body = f"Message {i:02d}: " + " ".join(f"please release payment {i} for the Brackwell order today" for _ in range(6))
        msgs.append(fact(f"doc-m{i:02d}", "entry_correspondence", "sent_message", [ta.ROUTED_PAY], CULPRIT, quote=body,
                         counterparty="Odo T. Marrick (p-90002)", date=f"2025-02-{10 + i % 18:02d}", value=f"m{i}"))
    facts += msgs
    case.components.append(comp("knowledge", "told", [m.fact_id for m in msgs], [m.document_id for m in msgs],
                                [ta.ROUTED_PAY], route="told_or_asserted"))
    case.received += [m.document_id for m in msgs]
    text = accuse.write_reasoning(case, people(), facts=facts, around=around)
    assert accuse.MIN_REASONING <= len(text) <= accuse.MAX_REASONING
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received))
    accuse.validate_payload(payload, case)
    assert "Message 00" in text  # the person's own words are shortened, not all dropped
    for must in ("Entries:", "Mei R. Oaks", "[doc-chg]", "Not to blame:"):  # task 50: the decisive lines stay
        assert must in text, must
    block = text.split("What the records show:", 1)[1].split("\n\n", 1)[0]
    numbers = [int(m.group(1)) for m in re.finditer(r"(?m)^(\d+)\. ", block)]
    assert numbers == list(range(1, len(numbers) + 1))  # numbered without gaps
    assert not re.search(r"(?m)^[A-Z][a-z ]+:\n(?=[A-Z][a-z ]+:|\Z)", text)  # no header left without its lines


# ------------------------------------------------------------------ carbon 7: same-day order and "stood by it"


def test_on_the_same_day_the_question_comes_before_the_reply():
    case, facts, clerk = ta.ghost_case()
    ask = fact("doc-mail", "entry_correspondence", "statement", [ta.GHOST_PAY], CLERK, quote="Where is the receipt?",
               counterparty="Lior S. Benwick (p-90001)", date="2025-03-05", value="asks")
    say = fact("doc-mail", "entry_correspondence", "statement", [ta.GHOST_PAY], CULPRIT, quote="It is on file.",
               counterparty="Odo T. Marrick (p-90002)", date="2025-03-05", value="answers")
    facts += [say, ask]
    case.components.append(comp("knowledge", "told", [say.fact_id, ask.fact_id], ["doc-mail"], [ta.GHOST_PAY],
                                route="told_or_asserted"))
    case.received.append("doc-mail")
    _, text = ta.built(case, facts, clerk)
    assert text.index("Where is the receipt?") < text.index("It is on file.")
    assert 'Lior S. Benwick replied: "It is on file."' in text


def test_an_unanswered_question_is_not_standing_by_it():
    case, facts, clerk = ta.ghost_case()
    said = fact("doc-c1", "entry_correspondence", "sent_message", [ta.GHOST_PAY], CULPRIT, quote="Pay this today.",
                counterparty="Odo T. Marrick (p-90002)", date="2025-03-01", value="m1")
    ask = fact("doc-c2", "entry_correspondence", "sent_message", [ta.GHOST_PAY], CLERK, quote="Where is the receipt?",
               counterparty="Lior S. Benwick (p-90001)", date="2025-03-20", value="m2")
    facts += [said, ask]
    case.components.append(comp("knowledge", "told", [said.fact_id, ask.fact_id], ["doc-c1", "doc-c2"],
                                [ta.GHOST_PAY], route="told_or_asserted"))
    case.received += ["doc-c1", "doc-c2"]
    _, text = ta.built(case, facts, clerk)
    assert "stood by it" not in text


# carbon 8 (registers named by table, no path): not changed here. A bare table name is deliberately never given an
# invented records path (test_accuse.test_t22_a_register_without_a_records_path_is_never_given_one); the row numbers
# are the register's parsed rows, not proven file rows. The source (gate_counters / roles) should carry the path.


# ------------------------------------------------------------------ neon 3: an entry's own document only


def test_another_documents_reference_to_the_same_number_is_never_the_entrys_document():
    case, facts, around = ta.routed_case()
    facts.append(fact("doc-other", "entry_correspondence", "field", ["GJ-9999"], counterparty="INV-77", value="x"))
    received = set(case.received) | {"doc-other"}
    ledger = accuse.ListLedger(ta.ROUTED_LEDGER)
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=ledger, received=received)
    payload = accuse.build_payload(case, people(), text, facts=facts, received=received, ledger=ledger)
    assert "doc-other" not in payload["document_ids"]


def test_a_placeholder_document_number_names_no_document():
    case, facts, around = ta.routed_case()
    facts.append(fact("doc-dash", "supplier_invoice", "amount", ["GJ-9999"], counterparty="-", value="1.00"))
    rows = [dict(r, document_number="-") for r in ta.ROUTED_LEDGER]
    received = set(case.received) | {"doc-dash"}
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(rows),
                                  received=received)
    assert "doc-dash" not in text


# ------------------------------------------------------------------ neon 4: whose claim, which bank account


def test_another_employees_expense_claim_is_theirs_and_an_expense_account_is_not_payroll():
    case, facts, clerk = ta.ghost_case()
    chg = fact("doc-chg", "entry_change_history", "changed_by", ["EC-10"], CULPRIT, counterparty=GHOST,
               value="expense_bank_ref", date="2025-03-01",
               quote="2025-03-01 10:00 | Lior S. Benwick (p-90001) | p-90004 | people | expense_bank_ref | ACCT-1 | ACCT-555")
    claim = fact("doc-ec", "claim_form", "claimed_by", ["EC-10"], GHOST, counterparty="EC-99", label="Claimant",
                 quote="Claimant: Kenji Q. Shade")
    facts += [chg, claim]
    case.components.append(comp("own_benefit", "changed it", [chg.fact_id], ["doc-chg"], ["EC-10"], route="test"))
    case.received += ["doc-chg", "doc-ec"]
    case.scheme_entry_ids = ["EC-10"]
    ledger = accuse.ListLedger([{"entry_number": "EC-10", "posting_date": "2025-03-05", "source": "Expense Claims",
                                 "document_number": "EC-99", "memo": "Expense claim EC-99 employee 700004",
                                 "amount": "500"}])
    text = accuse.write_reasoning(case, people(), facts=facts, around=[clerk], ledger=ledger)
    assert "payroll bank account" not in text and "changed the expense bank account of Kenji Q. Shade" in text
    assert "expense claim EC-99 of Lior S. Benwick" not in text
    assert "expense claim EC-99 of Kenji Q. Shade for 500.00" in text


# ------------------------------------------------------------------ neon 5: why it is not an error


def story(case, facts, rows):
    by_id = {f.fact_id: f for f in facts}
    return accuse._Story(case, people(), by_id, [], [], [r["entry_number"] for r in rows], accuse.ListLedger(rows))


def test_a_journal_voucher_prepared_and_approved_is_not_called_a_payment():
    case, facts, _ = ta.ghost_case()
    jv = [fact("doc-jv", "journal_voucher", kind, [ta.GHOST_PAY], CULPRIT, counterparty="JV-7", label=label,
               quote=f"{label}: Lior S. Benwick") for kind, label in (("prepared_by", "Prepared by"),
                                                                       ("approved_by", "Approved by"))]
    facts = [*jv]
    case.components = [comp("contradiction", "booked without a count", [f.fact_id for f in jv], ["doc-jv"],
                            [ta.GHOST_PAY], route="test")]
    s = story(case, facts, [{"entry_number": ta.GHOST_PAY, "posting_date": "2025-06-30", "source": "General Journal",
                             "document_number": "JV-7", "memo": "Inventory adjustment", "amount": "900"}])
    why = " ".join(s.why())
    assert "payment" not in why and "prepared and approved the entry personally" in why


def test_an_invoice_and_its_own_payment_happened_once():
    case, facts, around = ta.routed_with_entry_documents()
    text = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(ta.ROUTED_LEDGER))
    assert "It happened twice" not in text


# ------------------------------------------------------------------ neon 6: a batch payment of two invoices


BATCH = [
    {"entry_number": "AP-1", "posting_date": "2025-02-01", "source": "Accounts Payable", "document_number": "INV-1",
     "memo": "S inv INV-1", "amount": "100"},
    {"entry_number": "AP-2", "posting_date": "2025-02-02", "source": "Accounts Payable", "document_number": "INV-2",
     "memo": "S inv INV-2", "amount": "200"},
    {"entry_number": "CD-1", "posting_date": "2025-02-10", "source": "Cash Disbursements", "document_number": "PAY-1",
     "memo": "AP pymt INV-1 INV-2", "amount": "300"},
]


def test_a_batch_payment_of_two_cited_invoices_counts_no_negative_payments():
    case, facts, _ = ta.routed_case()
    s = story(case, facts, BATCH)
    line = s.scale_line([])  # task 63: the total is the scale line's
    assert "-1" not in line
    assert line.startswith("Scale: 300.00 documented over 2 invoices and their payment (1 Feb–10 Feb 2025)")
    assert "It happened twice between 1 Feb 2025 and 10 Feb 2025." in s.why()  # two invoices, paid together


def test_claims_next_to_payments_are_named_in_the_amount():
    case, facts, _ = ta.routed_case()
    rows = [BATCH[2], {"entry_number": "EC-5", "posting_date": "2025-02-12", "source": "Expense Claims",
                       "document_number": "EC-5", "memo": "Expense claim EC-5 employee 700001", "amount": "40"}]
    assert "1 expense claim" in story(case, facts, rows).scale_line([])  # task 63: in the scale line


# ------------------------------------------------------------------ server 4: a withdrawn finding never buries others


def test_an_active_finding_outranks_a_withdrawn_one_on_the_same_hypothesis():
    assert adapter._max_state(["WITHDRAWN", "READY_FOR_REVIEW"]) == "READY_FOR_REVIEW"
    assert adapter._max_state(["APPROVED_FOR_SUBMISSION", "WITHDRAWN"]) == "APPROVED_FOR_SUBMISSION"
    assert adapter._max_state(["WITHDRAWN", "SUSPICION"]) == "WITHDRAWN"
    json.dumps(adapter.STATE_RANK)


# ------------------------------------------------------------------ review notes must be acknowledged (controller)


NOTE = "instruction from Basil K. Thorne (p-90003) on 2025-02-03: review who is responsible"


def noted_client(tmp_path, notes=(NOTE,)):
    import shutil
    import time

    import test_api as tapi

    run_dir = tmp_path / "run"
    shutil.copytree(tapi.GOLDEN, run_dir, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    snap = json.loads((run_dir / "snapshot.json").read_text(encoding="utf-8"))
    finding = next(f for f in snap["findings"] if f["finding_id"] == "F-004")
    if notes:
        finding["review_notes"] = list(notes)
    tapi.write_snapshot_dict(run_dir, snap)
    return tapi.make_client(run_dir, tapi.Clock(time.time())), run_dir, snap


def test_approving_a_finding_with_review_notes_needs_each_note_acknowledged(tmp_path):
    client, run_dir, _ = noted_client(tmp_path)
    r = client.post("/findings/F-004/review", json={"decision": "approved", "reason": None})
    assert r.status_code == 409 and r.json()["error"]["code"] == "review_notes_unacknowledged"
    assert r.json()["error"]["details"]["review_notes"] == [NOTE]
    r = client.post("/findings/F-004/review", json={"decision": "approved", "reason": None,
                                                    "acknowledged_review_notes": ["something else"]})
    assert r.status_code == 409
    r = client.post("/findings/F-004/review", json={"decision": "approved", "reason": None,
                                                    "acknowledged_review_notes": [NOTE]})
    assert r.status_code == 200 and r.json()["review"]["decision"] == "approved"
    row = json.loads((run_dir / "approvals.jsonl").read_text().splitlines()[-1])
    assert row["acknowledged_review_notes"] == [NOTE]
    accuse.read_server_approvals(run_dir / "approvals.jsonl")  # the sender reads the row
    code = client.post("/accusations/otp", json={"finding_ids": ["F-004"]})
    assert code.status_code == 200, code.text


def test_a_rejection_or_a_finding_without_notes_needs_no_acknowledgement(tmp_path):
    client, run_dir, _ = noted_client(tmp_path, notes=())
    assert client.post("/findings/F-004/review", json={"decision": "approved", "reason": None}).status_code == 200
    assert "acknowledged_review_notes" not in json.loads((run_dir / "approvals.jsonl").read_text().splitlines()[-1])
    client, _, _ = noted_client(tmp_path / "b")
    assert client.post("/findings/F-004/review", json={"decision": "rejected", "reason": "not him"}).status_code == 200


def test_an_approval_from_before_a_review_note_appeared_no_longer_counts(tmp_path):
    import test_api as tapi

    client, run_dir, snap = noted_client(tmp_path, notes=())
    assert client.post("/findings/F-004/review", json={"decision": "approved", "reason": None}).status_code == 200
    finding = next(f for f in snap["findings"] if f["finding_id"] == "F-004")
    finding["review_notes"] = [NOTE]  # the next export raised a note; the text is unchanged
    tapi.write_snapshot_dict(run_dir, snap)
    view = next(f for f in client.get("/snapshot").json()["findings"] if f["finding_id"] == "F-004")
    assert view["review"]["decision"] is None
    r = client.post("/accusations/otp", json={"finding_ids": ["F-004"]})
    assert r.status_code == 409


def test_the_sender_refuses_an_approval_that_did_not_acknowledge_the_cases_review_notes(tmp_path):
    case, payload, fp = ta.ready_payload()
    case.open_checks = [*case.open_checks, NOTE]
    review = lambda acked: ta.row("review", finding_id="F-1", hypothesis_id=case.hypothesis_id,  # noqa: E731
                                  person_id=case.person_id, decision="approved", reason=None, fingerprint=fp,
                                  **({"acknowledged_review_notes": acked} if acked is not None else {}))
    for rows, ok in (([review(None), ta.authorized("F-1", fp)], False),
                     ([review([NOTE]), ta.authorized("F-1", fp)], True),
                     ([ta.authorized("F-1", fp), review([NOTE])], False)):  # acknowledged only after authorising
        path = ta.write_rows(tmp_path, rows)
        approvals = accuse.load_approvals(approvals_path=path, run_id=ta.RUN)
        if ok:
            accuse.check_send("final", payload, case, approvals=approvals, allow_final=True, confirm=True)
        else:
            with pytest.raises(accuse.AccuseRefused, match="review note"):
                accuse.check_send("final", payload, case, approvals=approvals, allow_final=True, confirm=True)
    cli = [accuse.Approval(fingerprint=fp, source="cli", offline=True)]
    with pytest.raises(accuse.AccuseRefused, match="review note"):
        accuse.check_send("practice", payload, case, approvals=cli)


# ------------------------------------------------------------------ task 50: the length limiter (gemreview2 blocker)


def _within(seconds, fn):
    import signal

    def boom(*_):
        raise TimeoutError("the length limiter did not terminate")
    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(seconds)
    try:
        return fn()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_fit_terminates_on_quotes_that_a_word_cut_cannot_shorten():
    lines = ["Opening.", "What the records show:"] + \
        [f'{i}. Lior S. Benwick wrote: "' + ("word " * 31 + "1234 B") + '" [doc-m].' for i in range(1, 26)]
    lines += ['%d. X wrote: "%s" [doc-n].' % (26 + i, "y" * 400) for i in range(5)]  # no space at all
    out = _within(5, lambda: accuse._fit(lines, 1000, "Lior S. Benwick"))
    assert len(out) <= 1000 and out.startswith("Opening.")


def test_many_long_quotes_keep_the_act_the_tie_the_entries_and_not_to_blame():
    case, facts, around = ta.routed_case()
    msg = ("x" * 159) + " tail words" * 20
    for i in range(25):
        did = f"doc-m{i:02d}"
        facts.append(fact(did, "entry_correspondence", "sent_message", [ta.ROUTED_PAY], CULPRIT, quote=f"{i} {msg}",
                          counterparty="Odo T. Marrick (p-90002)", date=f"2025-02-{3 + i % 20:02d}", value=f"m{i}"))
        case.received.append(did)
    case.components.append(comp("knowledge", "told", [f.fact_id for f in facts[-25:]], case.received[-25:],
                                [ta.ROUTED_PAY], route="told_or_asserted"))
    full = accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=accuse.ListLedger(ta.ROUTED_LEDGER))
    text = _within(10, lambda: accuse.write_reasoning(case, people(), facts=facts, around=around,
                                                      ledger=accuse.ListLedger(ta.ROUTED_LEDGER)))
    assert text == full and len(text) <= accuse.MAX_REASONING
    for must in ("[doc-chg]", "[doc-pf]", "AP-0101", "Entries:", "Not to blame:", "Mei R. Oaks"):
        assert must in text, must
    assert text.splitlines()[0].startswith("Lior S. Benwick (p-90001)")
    assert sum('" [doc-m' in ln for ln in text.splitlines()) >= 10  # the person's words are shortened, not dropped


def test_a_text_whose_long_parts_are_facts_still_fits_and_keeps_its_opening_and_entries():
    case, facts, around, ledger = ta.many_entries_case(n=95)
    for f in facts:
        if f.doc_kind == "supplier_invoice":
            f.counterparty = f.counterparty + "-" + "LONGREFERENCE" * 3
    text = _within(10, lambda: accuse.write_reasoning(case, people(), facts=facts, around=around, ledger=ledger))
    assert len(text) <= accuse.MAX_REASONING
    assert text.splitlines()[0].startswith("Lior S. Benwick (p-90001)") and "Entries:" in text
    payload = accuse.build_payload(case, people(), text, facts=facts, received=set(case.received), ledger=ledger)
    accuse.validate_payload(payload, case)


def test_task50_the_sender_uses_the_last_approving_review_before_the_authorisation_and_a_later_rejection_revokes():
    case, payload, fp = ta.ready_payload()
    review = lambda decision: ta.row("review", finding_id="F-1", hypothesis_id=case.hypothesis_id,  # noqa: E731
                                     person_id=case.person_id, decision=decision,
                                     reason=None if decision == "approved" else "not him", fingerprint=fp)
    tmp = __import__("pathlib").Path(__import__("tempfile").mkdtemp())
    path = ta.write_rows(tmp, [review("approved"), ta.authorized("F-1", fp)])
    assert accuse.load_approvals(approvals_path=path, run_id=ta.RUN)
    path = ta.write_rows(tmp, [review("approved"), ta.authorized("F-1", fp), review("rejected")])
    assert accuse.load_approvals(approvals_path=path, run_id=ta.RUN) == []


# ------------------------------------------------------------------ task 50: every name in "Not to blame" is cited


def _verdict(pid, name, reason, source, classification="cleared"):
    return {"person_id": pid, "name": name, "classification": classification, "reason": reason, "source": source}


def test_task50_each_cleared_person_keeps_their_own_source_and_an_uncited_reason_is_left_out():
    case, facts, around = ta.routed_case()
    case.received += ["doc-gr3", "doc-gr4"]
    facts += [fact(d, "goods_receipt", "logged_by", [ta.ROUTED_PAY], label="Logged by", value="x") for d in ("doc-gr3", "doc-gr4")]
    # task 63: each log names its order and day, so each clearing says which delivery it is about
    facts += [fact(d, "goods_receipt", "logged_by", [ta.ROUTED_PAY], p, label="Logged by", counterparty=po,
                   date=day) for d, p, po, day in (("doc-gr3", CLERK, "PO-3", "2025-03-03"),
                                                   ("doc-gr4", ta.APPROVER, "PO-4", "2025-03-04"))]
    case.accomplices = [_verdict(CLERK, "Odo T. Marrick", "logged the delivery for stores", "doc-gr3"),
                        _verdict(ta.APPROVER, "Basil K. Thorne", "logged the delivery for stores", "doc-gr4"),
                        _verdict(GHOST, "Kenji Q. Shade", "approved it as their job", "")]
    blame = accuse.write_reasoning(case, people(), facts=facts, around=around).split("Not to blame:", 1)[1]
    assert "Odo T. Marrick logged the delivery on order PO-3 for stores on 3 Mar 2025 [doc-gr3]." in blame
    assert "Basil K. Thorne logged the delivery on order PO-4 for stores on 4 Mar 2025 [doc-gr4]." in blame
    assert "approved it as their job" not in blame


def test_task50_a_staff_holder_examined_as_an_accomplice_is_never_said_to_only_hold_the_account():
    from auditclue.models import Person
    from auditclue.people import PeopleGraph

    case, facts, around = ta.routed_case()
    graph = PeopleGraph([*people().persons(), Person(person_id="p-90005", employee_no="700005", name="Mei R. Oaks",
                                                     title="Clerk")], [], [], [])
    case.accomplices = [_verdict("p-90005", "Mei R. Oaks", "", "", classification="accomplice_candidate")]
    text = accuse.write_reasoning(case, graph, facts=facts, around=around)
    assert "Mei R. Oaks only holds the account" not in text
    case.accomplices = None
    assert "Mei R. Oaks only holds the account" in accuse.write_reasoning(case, graph, facts=facts, around=around)
