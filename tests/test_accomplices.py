"""Task 37: the second person of a pair (auditclue.accomplices). All names are invented.

The pair that must be found: a department manager who requests orders from a supplier she owns, and a stores receiver
who signs the goods receipts although the stores log holds no entry, for two suppliers. The instructing superior. Six
honest twins that must stay out: the AP clerk who keyed and paid on the signed receipt (the organiser's trap), the
approver within their limit in the ordinary chain, a receiver whose receipt the stores log confirms, the manager whose
name someone else recorded on the approval (change log), a colleague who only asks a question in the thread, and a
line manager who recurs with the primary only because they approve every claim of the department.
"""

import re

import pytest

from auditclue import accuse
from auditclue.accomplices import own_sentences, pair_presignal, requester_receiver_rows
from auditclue.cases import EntryPeople, build_cases
from auditclue.crosschecks.base import Mismatch
from auditclue.facts import Fact
from auditclue.models import Lead, Person
from auditclue.people import PeopleGraph

BOSS, MGR, RECV, CLERK, APPR, RHEA, STORES, MARA, TESS = (f"p-910{n:02d}" for n in range(1, 10))
NAMES = {
    BOSS: ("Hector B. Lanne", "Plant director", ""), MGR: ("Wren P. Halvard", "Department manager", BOSS),
    RECV: ("Ivo K. Brannock", "Stores receiver", MGR), CLERK: ("Odo T. Marrick", "Accounts payable specialist", APPR),
    APPR: ("Basil K. Thorne", "Finance manager", BOSS), RHEA: ("Rhea M. Colder", "Stores receiver", MGR),
    STORES: ("Sven D. Lorrin", "Storekeeper", MGR), MARA: ("Mara J. Quell", "Finance director", BOSS),
    TESS: ("Tess A. Varden", "Stores receiver", MGR),
}
SUP_A, SUP_B = ("Ketterby Bearings LLC", "supplier-91001"), ("Dunmore Fittings Ltd", "supplier-91002")
INV1, PAY1, INV2, INV3, INV5, JV = "GJ-9-1001", "GJ-9-1002", "GJ-9-1003", "GJ-9-1004", "GJ-9-1005", "GJ-9-1006"


def people(manager_of_recv=MGR):
    persons = [Person(person_id=pid, employee_no=f"7{pid[-3:]}", name=name, title=title, department="Plant",
                      manager_id=manager_of_recv if pid == RECV else boss)
               for pid, (name, title, boss) in NAMES.items()]
    authority = [{"role": "fin", "title": "Finance manager", "approval_limit": "25000.00", "scope": "own function"},
                 {"role": "ap", "title": "Accounts payable specialist", "approval_limit": "0.00", "scope": "own"}]
    return PeopleGraph(persons, [], [], authority)


def fact(doc, doc_kind, kind, person=None, entries=(INV1,), counterparty=None, quote=None, value=None, date=None,
         details=None, label=None, locator=None, name=None):
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name or (NAMES[person][0] if person else None), person_id=person,
                resolution="id" if person else None, counterparty=counterparty, value=value, date=date,
                quote=quote or f"{label or kind}: {NAMES[person][0] + ' (' + person + ')' if person else value or ''}",
                locator=locator or f"{kind} {person or value or counterparty}", details=details or {})


def order(n, supplier, entry, receiver, logged_by=None, category="goods"):
    """Purchase order PO-n requested by the manager, its goods receipt accepted by `receiver`."""
    po, gr = f"d-po{n}", f"d-gr{n}"
    out = [fact(po, "purchase_order", "requested_by", MGR, (entry,), f"PO-{n}"),
           fact(po, "purchase_order", "party", None, (entry,), f"PO-{n}", value=supplier[1], label="Supplier",
                name=supplier[0], quote=f"Supplier: {supplier[0]}"),
           fact(po, "purchase_order", "field", None, (entry,), f"PO-{n}", value=category, label="Category",
                quote=f"Category: {category}"),
           fact(po, "purchase_order", "amount", None, (entry,), f"PO-{n}", value="1200.00", label="Order total",
                quote="Order total: USD 1,200.00"),
           fact(gr, "goods_receipt", "received_by", receiver, (entry,), f"PO-{n}", label="Accepted by",
                date="2025-03-0" + str(n)),
           fact(gr, "goods_receipt", "field", None, (entry,), f"PO-{n}", value=category, label="Category",
                quote=f"Category: {category}")]
    if logged_by:
        out.append(fact(gr, "goods_receipt", "logged_by", logged_by, (entry,), f"PO-{n}", label="Logged by",
                        quote=f"2025-03-0{n} | {NAMES[logged_by][0]} ({logged_by}) | BAY-2 | Road"))
    return out


def scenario(*, question=False, assert_msg=None, second_supplier=True):
    """The manager's scheme on supplier A (she owns it; PO-1 accepted by Ivo, no stores entry), with every twin."""
    facts = order(1, SUP_A, INV1, RECV)
    facts += [
        fact("d-inv1", "supplier_invoice", "amount", None, (INV1,), "INV-1", value="4800.00", label="Total due",
             quote="Total due: USD 4,800.00"),
        fact("d-reg", "registry_extract", "owner_of", MGR, (INV1,), SUP_A[0], value="100 percent",
             quote="Wren P. Halvard | 100 percent | 2019-04-02"),
        fact("d-cor", "entry_correspondence", "statement", MGR, (INV1,), SUP_A[0],
             quote="Please pay Ketterby today, the goods are here.", date="2025-03-02", locator="msg 1 body"),
        # twin 1: the AP clerk keyed the voucher (and the ledger lines) on the signed receipt
        fact("d-apv1", "ap_voucher", "prepared_by", CLERK, (INV1, PAY1), "INV-1", label="Prepared by"),
        # twin 2: the approver approved within the authority matrix limit, in the ordinary chain
        fact("d-apr1", "approval_record", "approved_by", APPR, (INV1,), INV1, label="Approved by"),
        fact("d-apr1", "approval_record", "amount", None, (INV1,), INV1, value="4800.00", label="Amount",
             quote="Amount: 4,800.00"),
        # twin 4: the director's name on a journal approval that the manager recorded herself (change log)
        fact("d-jv", "journal_voucher", "approved_by", MARA, (JV,), "JV-1", label="Approved by"),
        fact("d-jv", "journal_voucher", "approval_recorded_by", MGR, (JV,), "JV-1", label="Approval recorded by"),
        fact("d-jv", "journal_voucher", "amount", None, (JV,), "JV-1", value="900.00", label="Amount",
             quote="Amount: 900.00"),
        fact("d-jvch", "entry_change_history", "changed_by", MGR, (JV,), JV, value="approval",
             quote=f"2025-03-04 | Wren P. Halvard ({MGR}) | {JV} | approval | pending | approved as Mara J. Quell",
             details={"Changed by": f"Wren P. Halvard ({MGR})", "Record": JV, "Field": "approval",
                      "Old value": "pending", "New value": f"approved as Mara J. Quell ({MARA})"}),
    ]
    facts += order(3, SUP_A, INV3, RHEA, logged_by=STORES)  # twin 3: the stores log confirms Rhea's receipt
    facts += order(5, SUP_A, INV5, TESS)  # twin 5: Tess's receipt has no stores entry either ...
    facts.append(fact("d-cor5", "entry_correspondence", "sent_message", TESS, (INV5,), f"Wren P. Halvard ({MGR})",
                      quote="Has the delivery for PO-5 from Ketterby arrived yet?" if question
                      else "Noted, thanks.", date="2025-03-05", locator="msg 1",
                      details={"From": f"Tess A. Varden ({TESS})", "Subject": "PO-5"}))
    if second_supplier:  # the pair recurs: Ivo signed for the manager's order of a second supplier
        facts += order(2, SUP_B, INV2, RECV)
    if assert_msg:
        facts.append(fact("d-cor2", "entry_correspondence", "sent_message", RECV, (INV1,), f"Wren P. Halvard ({MGR})",
                          quote=assert_msg, date="2025-03-03", locator="msg 2",
                          details={"From": f"Ivo K. Brannock ({RECV})", "Subject": "Ketterby PO-1"}))
    return facts


def primary_mismatch(facts):
    """The manager's own contradiction (what a cross-check gives her): she pressed for payment of goods she owns."""
    cited = [f for f in facts if f.person_id == MGR and f.kind in ("requested_by", "statement") and INV1 in f.entry_ids]
    cited += [f for f in facts if f.document_id == "d-inv1"]
    return Mismatch(check="paid_without_delivery", entry_ids=[INV1], document_ids=sorted({f.document_id for f in cited}),
                    fact_ids=[f.fact_id for f in cited], persons=[MGR], person_roles={MGR: ["acted"]},
                    description="Order paid although stores logged no delivery", severity_hint=0.6,
                    severity_components={"contradiction": 0.7, "benefit": True, "knowledge": True},
                    person_components={MGR: {"contradiction": 0.7, "benefit": True, "knowledge": True}})


LEDGER = {INV1: EntryPeople(CLERK, APPR, "2025-03-01"), PAY1: EntryPeople(CLERK, APPR, "2025-03-03"),
          INV3: EntryPeople(CLERK, APPR, "2025-03-03"), INV5: EntryPeople(CLERK, APPR, "2025-03-05")}


def lead(entries=(INV1, PAY1, INV3, INV5, JV), supplier=SUP_A, candidates=(CLERK,)):
    return Lead(lead_id=f"fast_payment-{supplier[1]}", pattern="fast_payment", entry_ids=list(entries),
                counterparties=[f"{supplier[0]} ({supplier[1]})"], candidate_person_ids=list(candidates),
                proving_document_kinds=[], strength=0.6, innocent_checks=[], summary="paid within days")


def build(facts=None, graph=None, leads=None, mismatches=None, **kw):
    facts = scenario(**kw) if facts is None else facts
    return build_cases(leads or [lead()], facts, graph or people(),
                       mismatches=[primary_mismatch(facts)] if mismatches is None else mismatches,
                       received={f.document_id for f in facts}, entry_people=LEDGER), facts


def of(cases, pid, hyp=None):
    found = [c for c in cases if c.person_id == pid and (hyp is None or c.hypothesis_id == hyp)]
    assert found, f"no case for {pid}"
    return found[0]


def verdicts(case):
    return {v["person_id"]: v for v in case.accomplices or []}


# ---------------------------------------------------------------- the pair that must be found


def test_primary_stays_ready_and_the_receiver_is_an_accomplice_candidate_by_recurrence():
    cases, _ = build()
    primary = of(cases, MGR)
    assert primary.status == "ready", primary.reasons
    v = verdicts(primary)[RECV]
    assert v["classification"] == "accomplice_candidate" and v["kind"] == "peer"
    assert v["contradiction"]["document_ids"] == ["d-gr1", "d-po1"]
    assert {c["kind"] for c in v["corroboration"]} == {"REP"}
    assert "2 distinct subjects" in v["corroboration"][0]["summary"]
    ivo = of(cases, RECV)
    assert ivo.status == "strong_candidate" and ivo.accomplice_of["person_id"] == MGR
    assert {(c.name, c.route) for c in ivo.components} >= {("contradiction", "accomplice_confirmation"),
                                                           ("knowledge", "pair_repetition")}
    assert "receiver" in ivo.role_names() and ivo.not_to_blame is None
    assert {c.person_id for c in cases if c.status == "ready"} == {MGR}  # nobody else becomes ready


def test_without_recurrence_the_receiver_is_not_examined_and_names_what_would_settle_it():
    cases, _ = build(second_supplier=False)
    v = verdicts(of(cases, MGR))[RECV]
    assert v["classification"] == "not_examined"
    assert {r["kind"] for r in v["settle"]} == {"personnel_file", "entry_correspondence", "goods_receipt"}
    assert of(cases, RECV).status == "open"


def test_an_own_assertion_of_the_delivery_is_corroboration_too():
    cases, _ = build(second_supplier=False, assert_msg="I signed for them, the goods have arrived in full.")
    v = verdicts(of(cases, MGR))[RECV]
    assert v["classification"] == "accomplice_candidate" and [c["kind"] for c in v["corroboration"]] == ["MSG"]


@pytest.mark.parametrize("msg", ["Did the goods for PO-1 from Ketterby arrive?", "I have not received anything yet.",
                                 "Fwd: I signed for them", "Noted, I signed for it."])
def test_a_question_negation_forward_or_acknowledgement_is_no_corroboration(msg):
    cases, _ = build(second_supplier=False, assert_msg=msg)
    assert verdicts(of(cases, MGR))[RECV]["classification"] == "not_examined"


def test_promotion_payload_and_reasoning_of_the_accomplice_end_to_end():
    cases, facts = build()
    ivo, graph = of(cases, RECV), people()
    assert accuse.promotion_refusals(ivo, graph) == []
    promotion = accuse.Promotion(hypothesis_id=ivo.hypothesis_id, person_id=RECV, case_fingerprint=accuse.case_fingerprint(ivo),
                                 promoted_by="A. Auditor", acknowledged_checks=accuse.promotion_checks(ivo),
                                 reason="He signed the receipts for both suppliers although stores logged nothing.")
    assert accuse.promotion_for(ivo, {(ivo.hypothesis_id, RECV): promotion}, graph) is promotion
    around = [c for c in cases if c.hypothesis_id == ivo.hypothesis_id and c.person_id != RECV]
    by_id = {f.fact_id: f for f in facts}
    text = accuse.write_reasoning(ivo, graph, facts=by_id, around=around, promotion=promotion)
    payload = accuse.build_payload(ivo, graph, text, facts=by_id, received={f.document_id for f in facts},
                                   promotion=promotion)
    assert payload["employee_id"] == "7" + RECV[-3:] and payload["name"] == "Ivo K. Brannock"
    first = text.split("What the records show:\n", 1)[1].split("\n", 1)[0]
    assert text.startswith(f"Ivo K. Brannock ({RECV}), stores receiver, confirmed what the documents contradict, "
                           f"together with Wren P. Halvard.")  # task 63: another person's id is not repeated
    assert first == ("1. Ivo K. Brannock acted with Wren P. Halvard: Wren P. Halvard requested order PO-1 of "
                     "Ketterby Bearings LLC and Ivo K. Brannock accepted the goods on it; the goods receipt shows no "
                     "stores log entry for it [d-gr1, d-gr2, d-po1].")
    assert "Ivo K. Brannock accepted the goods on" in text  # their own act, from the documents
    assert text.rstrip().endswith(accuse.own_words(promotion.reason))
    blame = text.split("Not to blame:", 1)[1].split("No document shows", 1)[0]
    assert "keyed the entries as their job" not in blame and "ordinary chain" not in blame  # the primary's verdicts
    assert "Mara J. Quell" in blame and "their name is on the approval" in blame


def test_an_accomplice_is_never_promoted_automatically_and_never_ready():
    cases, _ = build()
    ivo = of(cases, RECV)
    assert ivo.status == accuse.PROMOTABLE
    assert accuse.promotion_for(ivo, {}, people()) is None


def test_task46_an_accomplice_with_every_core_element_is_promotable_and_says_what_the_auditor_decides():
    """An accomplice candidate is never automatic, so the human path must work even when no core element is missing:
    what rests on the auditor's judgement is that the two acted together."""
    from auditclue.cases import Component

    cases, facts = build()
    ivo, graph = of(cases, RECV), people()
    knew = next(c for c in ivo.components if c.name == "knowledge")
    ivo.components.append(Component(name="own_benefit", route="test", summary="a gain", fact_ids=list(knew.fact_ids),
                                    document_ids=list(knew.document_ids), scheme_entry_ids=list(knew.scheme_entry_ids)))
    assert accuse.missing_elements(ivo, graph) == ["that Ivo K. Brannock acted together with Wren P. Halvard"]
    assert accuse.promotion_refusals(ivo, graph) == []
    promotion = accuse.Promotion(hypothesis_id=ivo.hypothesis_id, person_id=RECV, case_fingerprint=accuse.case_fingerprint(ivo),
                                 promoted_by="A. Auditor", acknowledged_checks=accuse.promotion_checks(ivo),
                                 reason="He signed the receipts for both suppliers although stores logged nothing.")
    assert accuse.promotion_for(ivo, {(ivo.hypothesis_id, RECV): promotion}, graph) is promotion
    ending = accuse.judgement_sentence(ivo, promotion, "Ivo K. Brannock")
    assert ending.startswith("The documents show what Ivo K. Brannock did and the record that contradicts it; that Ivo "
                             "K. Brannock acted together with Wren P. Halvard rests on the auditor's judgement.")
    assert "No document shows" not in ending and ending.endswith(accuse.own_words(promotion.reason))
    promotion.acknowledged_checks = []  # the usual acknowledgement of every open check still applies
    assert accuse.promotion_for(ivo, {(ivo.hypothesis_id, RECV): promotion}, graph) is None or \
        not accuse.promotion_checks(ivo)


# ---------------------------------------------------------------- the instructing superior


def instruction_scenario(day="2025-03-01"):
    facts = scenario(second_supplier=False)
    facts.append(fact("d-boss", "entry_correspondence", "sent_message", BOSS, (INV1,), f"Wren P. Halvard ({MGR})",
                      quote="Please order the bearings from Ketterby Bearings LLC and have them paid this week.",
                      date=day, locator="msg 9", details={"From": f"Hector B. Lanne ({BOSS})", "Subject": "Ketterby"}))
    return facts


def test_a_superiors_written_instruction_before_the_act_raises_a_review_note_and_a_candidate():
    cases, _ = build(instruction_scenario())
    primary = of(cases, MGR)
    assert primary.status == "ready"  # not changed tonight
    note = "instruction from Hector B. Lanne on 2025-03-01 [d-boss]: review who is responsible"
    assert note in primary.open_checks
    v = verdicts(primary)[BOSS]
    assert v["classification"] == "accomplice_candidate" and v["kind"] == "instructing_superior"
    boss = of(cases, BOSS)
    assert boss.status == "strong_candidate" and boss.accomplice_of["kind"] == "instructing_superior"
    assert {(c.name, c.route) for c in boss.components} >= {("contradiction", "instructed_act"),
                                                           ("knowledge", "written_instruction")}
    assert accuse.promotion_refusals(boss, people()) == []


def test_task50_an_instructing_superior_is_never_said_to_have_confirmed_anything():
    cases, facts = build(instruction_scenario())
    boss, graph = of(cases, BOSS), people()
    promotion = accuse.Promotion(hypothesis_id=boss.hypothesis_id, person_id=BOSS, case_fingerprint=accuse.case_fingerprint(boss),
                                 promoted_by="A. Auditor", acknowledged_checks=accuse.promotion_checks(boss),
                                 reason="He ordered the purchase although the goods were never delivered.")
    around = [c for c in cases if c.hypothesis_id == boss.hypothesis_id and c.person_id != BOSS]
    text = accuse.write_reasoning(boss, graph, facts={f.fact_id: f for f in facts}, around=around, promotion=promotion)
    assert "confirmed what the documents contradict" not in text
    assert text.splitlines()[0].endswith(f"instructed Wren P. Halvard in writing to make the booking the "
                                         "documents contradict.")


def test_an_instruction_written_after_the_act_is_none():
    cases, _ = build(instruction_scenario(day="2025-04-30"))
    assert not any(q.startswith("instruction from") for q in of(cases, MGR).open_checks)
    assert BOSS not in verdicts(of(cases, MGR))


# ---------------------------------------------------------------- the six honest twins


def test_twin_1_the_ap_clerk_who_keyed_on_the_signed_receipt_is_cleared_with_the_reason():
    v = verdicts(of(build()[0], MGR))[CLERK]
    assert v["classification"] == "cleared"
    assert v["reason"].startswith("keyed the entries after ") and "signed the goods receipt" in v["reason"]


def test_twin_2_the_approver_within_their_limit_is_cleared():
    v = verdicts(of(build()[0], MGR))[APPR]
    assert v["classification"] == "cleared"
    assert v["reason"] == "approved within the authority matrix limit for Finance manager (25,000.00)"


def test_twin_2b_an_approval_above_the_limit_is_a_false_confirmation():
    facts = [f if not (f.document_id == "d-apr1" and f.kind == "amount") else f.model_copy(update={"value": "48000.00"})
             for f in scenario(second_supplier=False)]
    v = verdicts(of(build(facts)[0], MGR))[APPR]
    assert v["classification"] == "not_examined" and "25000.00" in v["contradiction"]["summary"]


def test_twin_3_a_receipt_the_stores_log_confirms_is_cleared():
    v = verdicts(of(build()[0], MGR))
    assert v[RHEA]["classification"] == "cleared" and v[RHEA]["reason"] == "the stores log confirms the receipt"
    assert v[RHEA]["source"] == "d-gr3"
    assert v[STORES]["classification"] == "cleared" and v[STORES]["reason"] == "logged the delivery for stores"


def test_twin_4_the_manager_whose_name_someone_else_recorded_is_cleared():
    v = verdicts(of(build()[0], MGR))[MARA]
    assert v["classification"] == "cleared"
    assert v["reason"] == f"their name is on the approval, but the change log shows Wren P. Halvard ({MGR}) recorded it"


@pytest.mark.parametrize("question", [True, False])
def test_twin_5_a_colleague_who_only_asks_a_question_stays_out(question):
    cases, _ = build(question=question)
    v = verdicts(of(cases, MGR))[TESS]
    assert v["classification"] == "not_examined" and not v["corroboration"]
    assert of(cases, TESS).status == "open"


def claim_scenario(approver_is_manager=True, other_approver=False):
    """An overclaiming claimant (ready: told and maintained) whose two claims the same approver signed."""
    claimant, approver = MGR, APPR
    graph = people()
    if approver_is_manager:
        graph = PeopleGraph([p.model_copy(update={"manager_id": APPR}) if p.person_id == MGR else p
                             for p in graph.persons()], [], [], [])
    facts, ms = [], []
    for n, entry in ((1, "GJ-9-2001"), (2, "GJ-9-2002")):
        chunk = [fact(f"d-claim{n}", "claim_form", "claimed_by", claimant, (entry,), f"EC-{n}", label="Claimant"),
                 fact(f"d-claim{n}", "claim_form", "amount", claimant, (entry,), f"EC-{n}", value="96.58",
                      label="Claimed", quote="2 | Travel | Car rental | 96.58", details={"Line": "2", "Claimed": "96.58"}),
                 fact(f"d-rcpt{n}", "expense_receipt", "amount", None, (entry,), f"R-{n}", value="71.36",
                      label="Total", quote="Total: USD 71.36"),
                 fact(f"d-claim{n}", "claim_form", "approved_by", approver, (entry,), f"EC-{n}", label="Approved by"),
                 fact(f"d-mail{n}", "entry_correspondence", "statement", CLERK, (entry,), f"Wren P. Halvard ({MGR})",
                      quote="The receipt total differs from the amount claimed.", date="2025-10-11"),
                 fact(f"d-mail{n}", "entry_correspondence", "statement", claimant, (entry,), f"Odo T. Marrick ({CLERK})",
                      quote="The amounts are as submitted.", date="2025-10-12", locator="msg 2")]
        facts += chunk
        ms.append(Mismatch(check="claim_above_receipt", entry_ids=[entry], document_ids=sorted({f.document_id for f in chunk}),
                           fact_ids=[f.fact_id for f in chunk], persons=[claimant, approver],
                           person_roles={claimant: ["acted"], approver: ["acted"]}, description="claim above receipt",
                           severity_hint=0.6, severity_components={"contradiction": 0.7, "explained": False},
                           person_components={claimant: {"contradiction": 0.7, "benefit": True, "knowledge": True},
                                              approver: {"contradiction": 0.7, "benefit": False, "knowledge": False}}))
    if other_approver:  # a colleague's claim in the same department, approved by someone else
        facts += [fact("d-claim9", "claim_form", "claimed_by", STORES, ("GJ-9-2009",), "EC-9", label="Claimant"),
                  fact("d-claim9", "claim_form", "approved_by", MARA, ("GJ-9-2009",), "EC-9", label="Approved by")]
    leads = [Lead(lead_id=f"claim-{n}", pattern="crosscheck:claim_above_receipt", entry_ids=[e], counterparties=[],
                  candidate_person_ids=[claimant], proving_document_kinds=[], strength=0.6, innocent_checks=[],
                  summary="claim") for n, e in ((1, "GJ-9-2001"), (2, "GJ-9-2002"))]
    cases = build_cases(leads, facts, graph, mismatches=ms, received={f.document_id for f in facts}, entry_people={})
    return cases


def test_twin_6_the_line_manager_who_approves_every_claim_recurs_but_stays_out():
    cases = claim_scenario(approver_is_manager=True)
    primaries = [c for c in cases if c.person_id == MGR and c.status == "ready"]
    assert primaries
    for primary in primaries:
        v = verdicts(primary)[APPR]
        assert v["classification"] == "not_examined", v
        # task 49 (review 2): the claims of one claimant are one subject, so no pair repetition is even found
        assert "no recurrence" in v["reason"]
    assert {c.status for c in cases if c.person_id == APPR} == {"open"}


def test_twin_6b_the_only_approver_of_the_department_recurs_but_stays_out():
    primary = next(c for c in claim_scenario(approver_is_manager=False) if c.person_id == MGR and c.status == "ready")
    v = verdicts(primary)[APPR]
    assert v["classification"] == "not_examined" and "no recurrence" in v["reason"]


def test_twin_6c_a_pool_approver_of_one_claimants_overclaims_is_not_a_pair_by_repetition():
    # task 49 (review 2, carbon 3): an approver from a pool who approved several overclaimed claims of the SAME
    # claimant has one subject, not two: approving is their routine; only an own message or a benefit link raises them
    cases = claim_scenario(approver_is_manager=False, other_approver=True)
    primary = next(c for c in cases if c.person_id == MGR and c.status == "ready")
    v = verdicts(primary)[APPR]
    assert v["classification"] == "not_examined" and not v["corroboration"]
    assert {c.person_id for c in cases if c.status == "ready"} == {MGR}


# ---------------------------------------------------------------- the accusation text of the primary


def primary_text(cases, facts):
    primary = of(cases, MGR)
    around = [c for c in cases if c.hypothesis_id == primary.hypothesis_id and c.person_id != MGR]
    return accuse.write_reasoning(primary, people(), facts={f.fact_id: f for f in facts}, around=around)


def test_not_to_blame_lists_only_people_cleared_with_their_documented_reason():
    cases, facts = build(question=True)
    blame = primary_text(cases, facts).split("Not to blame:", 1)[1]
    for pid in (RECV, TESS):  # the accomplice candidate and the person not examined are never cleared
        assert f"{NAMES[pid][0]} ({pid}):" not in blame and f"{NAMES[pid][0]}:" not in blame, blame
        assert not re.search(rf"(?:^|\. ){re.escape(NAMES[pid][0])} ", blame.strip()), blame  # task 63: "Name did ..."
    assert "Tess A. Varden" not in blame
    assert "keyed the entries as their job" not in blame and "ordinary chain" not in blame
    assert f"Basil K. Thorne approved the entry {INV1} within the authority matrix limit for Finance manager" \
        in blame  # task 63; task 74: the entries they approved
    assert f"Rhea M. Colder: the stores log confirms the receipt [d-gr3]." in blame
    assert (f"Mara J. Quell: their name is on the approval, but the change log shows Wren P. Halvard "
            "recorded it [d-jv, d-jvch].") in blame
    assert f"Odo T. Marrick keyed the entries after" in blame


def test_without_an_examination_the_text_is_as_before():
    cases, facts = build()
    for c in cases:
        c.accomplices = None
    blame = primary_text(cases, facts).split("Not to blame:", 1)[1]
    assert "keyed the entries as their job" in blame


# ---------------------------------------------------------------- the task 23 rule, reused


@pytest.mark.parametrize("text,kept", [
    ("I signed for them myself.", True), ("The goods have arrived.", True), ("Please pay this one today.", True),
    ("Has it arrived?", False), ("It has not arrived.", False), ("Fwd: the goods have arrived", False),
    ("Thanks, received.", False),
])
def test_own_sentences(text, kept):
    f = fact("d-x", "entry_correspondence", "sent_message", RECV, quote=text, details={"From": f"Ivo K. Brannock ({RECV})"})
    assert bool(own_sentences(f)) is kept


def test_someone_elses_words_are_never_the_persons_own():
    f = fact("d-x", "entry_correspondence", "sent_message", RECV, quote="I signed for them.",
             details={"From": f"Rhea M. Colder ({RHEA})"})
    assert own_sentences(f) == []


# ---------------------------------------------------------------- the free pre-signal


def test_pair_presignal_finds_the_pair_volumes_do_not_explain_and_orders_line_pairs_last():
    rows = [{"entry_number": f"E{i}", "source": "AP", "preparer_id": "a", "approver_id": "b" if i % 10 else "x"}
            for i in range(100)]
    rows += [{"entry_number": f"F{i}", "source": "AP", "preparer_id": "c", "approver_id": "d"} for i in range(5)]
    flagged = {"F0", "F1", "F2", "F3", "E1"}
    out = pair_presignal(rows, flagged)
    assert [(r["preparer_id"], r["approver_id"]) for r in out] == [("c", "d")]
    assert out[0]["flagged"] == 4 and out[0]["entries"] == 5 and out[0]["lift"] > 3
    graph = PeopleGraph([Person(person_id="c", name="C c", manager_id="d")], [], [], [])
    assert pair_presignal(rows, flagged, graph)[0]["line_manager"] is True


def test_requester_receiver_rows_feed_the_same_statistic():
    facts = scenario()
    rows = requester_receiver_rows(facts)
    assert {(r["requester"], r["receiver"]) for r in rows} == {(MGR, RECV), (MGR, RHEA), (MGR, TESS)}
    out = pair_presignal(rows, {INV1, INV2}, first="requester", second="receiver", min_lift=1.0)
    assert out[0]["receiver"] == RECV and out[0]["flagged"] == 2


def test_the_examination_is_deterministic():
    a, _ = build()
    b, _ = build()
    assert [c.model_dump(mode="json") for c in a] == [c.model_dump(mode="json") for c in b]


# ---------------------------------------------------------------- the cases CLI and the snapshot


def test_cases_cli_shows_the_pair_and_the_link():
    from auditclue.run import _case_lines

    cases, _ = build(instruction_scenario())
    primary_lines = "\n".join(_case_lines(of(cases, MGR)))
    assert f"pair: Ivo K. Brannock ({RECV}) not_examined" in primary_lines
    assert f"pair: Hector B. Lanne ({BOSS}) accomplice_candidate (instructing_superior)" in primary_lines
    assert "review: instruction from Hector B. Lanne on 2025-03-01 [d-boss]" in primary_lines
    assert "would settle it: personnel_file" in primary_lines
    boss_lines = "\n".join(_case_lines(of(cases, BOSS)))
    assert "| strong_candidate" in boss_lines and f"accomplice of Wren P. Halvard ({MGR})" in boss_lines


from test_adapter import mini, no_network, run, snapshot_of  # noqa: E402,F401  (the mini case's real export)


def test_snapshot_marks_an_accomplice_candidate_and_a_review_note(run):
    from auditclue import adapter

    inv, out, _, strong, _ = run
    primary = next(c for c in inv.cases if c.status == "ready")
    case = next(c for c in inv.cases if c.status == "strong_candidate" and c.person_id == strong)
    case.accomplice_of = {"person_id": primary.person_id, "name": primary.person_name, "kind": "peer",
                          "hypothesis_id": primary.hypothesis_id, "sentence": "", "document_ids": []}
    primary.open_checks = [*primary.open_checks, "instruction from Hector B. Lanne on 2025-03-01 [doc-x]: review who "
                                                 "is responsible"]
    adapter.export(inv, out)
    snap = snapshot_of(out)
    cand = next(c for c in snap["candidates"] if c["person_id"] == strong and c["hypothesis_id"] == case.hypothesis_id)
    assert cand["kind"] == "accomplice"
    assert cand["accomplice_of"] == {"person_id": primary.person_id, "hypothesis_id": primary.hypothesis_id,
                                     "relation": "peer"}
    assert all("kind" not in c for c in snap["candidates"] if c is not cand)
    finding = next(f for f in snap["findings"] if f["person_id"] == primary.person_id)
    assert finding["review_notes"] == ["instruction from Hector B. Lanne on 2025-03-01 [doc-x]: review who is "
                                       "responsible"]


def test_a_record_change_on_the_record_owners_written_request_is_cleared():
    facts = scenario(second_supplier=False) + [
        fact("d-chg", "entry_change_history", "changed_by", BOSS, (INV1,), MGR, value="payroll_bank_ref",
             date="2025-03-06", quote=f"2025-03-06 | Hector B. Lanne ({BOSS}) | {MGR} | people | payroll_bank_ref",
             details={"Changed by": f"Hector B. Lanne ({BOSS})", "Record": MGR, "Field": "payroll_bank_ref",
                      "Old value": "ACCT-1", "New value": "ACCT-2"}),
        fact("d-req", "entry_correspondence", "sent_message", MGR, (INV1,), f"Hector B. Lanne ({BOSS})",
             quote="My bank details have changed. The signed form is attached.", date="2025-03-05", locator="msg 7",
             details={"From": f"Wren P. Halvard ({MGR})", "Subject": "Bank details"})]
    v = verdicts(of(build(facts)[0], MGR))[BOSS]
    assert v["classification"] == "cleared"
    assert v["reason"] == f"acted on Wren P. Halvard ({MGR})'s written request of 2025-03-05"


# ---------------------------------------------------------------- task 74: "approved within" only for own approvals


def test_task74_approved_within_names_only_the_entries_the_person_approved():
    """Basil approved INV1 (4,800.00) only; the sentence names that entry, never every entry of the text."""
    cases, facts = build()
    blame = primary_text(cases, facts).split("Not to blame:", 1)[1]
    assert (f"Basil K. Thorne approved the entry {INV1} within the authority matrix limit for Finance manager "
            "(25,000.00) [d-apr1].") in blame, blame
    assert "Basil K. Thorne approved within" not in blame


def test_task74_approved_within_is_dropped_when_an_own_approval_is_above_the_stated_limit():
    """The clearing reason says a limit (1,000.00) that the approved entry's own amount (4,800.00) exceeds: the
    sentence is left out, never a vaguer claim."""
    cases, facts = build()
    primary = of(cases, MGR)
    for row in primary.accomplices:
        if row["person_id"] == APPR:
            row["reason"] = "approved within the authority matrix limit for Finance manager (1,000.00)"
    blame = primary_text(cases, facts).split("Not to blame:", 1)[1]
    assert "Basil K. Thorne" not in blame, blame


def test_task74_approved_within_is_dropped_when_the_person_approved_no_entry_of_the_text():
    cases, facts = build()
    facts = [f for f in facts if not (f.kind == "approved_by" and f.person_id == APPR)]
    blame = primary_text(cases, facts).split("Not to blame:", 1)[1]
    assert "Basil K. Thorne approved" not in blame, blame


def test_task74_a_name_is_listed_once_with_or_without_its_id():
    assert accuse._join(["Vexford Security LLC (supplier-00023)", "Yarview Consulting Ltd (supplier-00021)",
                         "Vexford Security LLC"]) == \
        "Vexford Security LLC (supplier-00023) and Yarview Consulting Ltd (supplier-00021)"
    assert accuse._join(["Vexford Security LLC", "Vexford  Security LLC (supplier-00023)"]) == "Vexford Security LLC"
    assert accuse._join(["Ann B. Cole (p-00001)", "Ann B. Cole (p-00002)"]) == \
        "Ann B. Cole (p-00001) and Ann B. Cole (p-00002)"  # two people of one name stay two
    assert accuse._join(["GJ-1", "GJ-2", "GJ-1"]) == "GJ-1 and GJ-2"
