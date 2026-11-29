"""Task 54: the accusation sentences Task 49 left to accuse.py: the preparer of an unsupported entry on a superior's
written instruction (and that superior as the primary), knowledge by repetition on route B (an own act on three
contradicted entries, each on its own document), and the same-name hold on a household owner. Invented names only."""

import pytest

import minicase
import test_crosschecks_journals as tj
import test_task49 as t9
from auditclue import accuse
from auditclue.people import PeopleGraph

REASON = "The release was made to meet the quarter plan, as the interview confirmed."


def _promo(c, reason=REASON):
    return accuse.Promotion(hypothesis_id=c.hypothesis_id, person_id=c.person_id,
                            case_fingerprint=accuse.case_fingerprint(c), promoted_by="A. Auditor",
                            acknowledged_checks=accuse.promotion_checks(c), reason=reason)


@pytest.fixture(scope="module")
def reserve(tmp_path_factory):
    """Task 48's reserve release: Ola H. Ledger (p-211) prepared it on Sam K. Chief's (p-220) written instruction."""
    from auditclue.cases import build_cases
    from auditclue.crosschecks import mismatches_to_leads, run_crosschecks_report

    book, e = tj.scenario()
    facts = tj.facts_for(e)
    out = {}
    with minicase.session(tmp_path_factory, *(tj.setup_sql() + book.sql())) as db:
        people = PeopleGraph.load(db)
        run = run_crosschecks_report(facts, db, people)
        motive = {"motive_id": "target:q3-profit", "persons": ["p-220"], "entry_ids": [e["release"]],
                  "would_miss": True, "summary": "Operating profit at least 1,000,000.00 (2025-Q3)",
                  "ref": {"file": "records/targets.csv", "row": 2}}
        cases = build_cases(mismatches_to_leads(run.mismatches), facts, people, mismatches=run.mismatches,
                            received={f.document_id for f in facts}, motives=[motive])
        ledger, by_id = accuse.DbLedger(db), {f.fact_id: f for f in facts}
        for c in cases:
            if c.hypothesis.scheme == "reserve_released_without_exposure" and c.person_id in ("p-211", "p-220"):
                around = [o for o in cases if o.hypothesis_id == c.hypothesis_id and o.person_id != c.person_id]
                out[c.person_id] = (c, accuse.write_reasoning(c, people, facts=by_id, around=around, ledger=ledger,
                                                             promotion=_promo(c)),
                                    accuse.unrendered_facts(c, people, facts=by_id, ledger=ledger))
    return out, e


def _journals():
    """Task 49's three unsupported journals: Inge P. Marwood prepared each on the CFO's own written instruction."""
    cases, people = t9._journals(), t9._people5()
    facts = {f.fact_id: f for c in cases for f in c.component_facts}
    out = {}
    for pid in (t9.CFO5, t9.GL5):
        c = t9._best(cases, pid)
        around = [o for o in cases if o.hypothesis_id == c.hypothesis_id and o.person_id != c.person_id]
        out[pid] = (c, accuse.write_reasoning(c, people, facts=facts, around=around, promotion=_promo(c)),
                    accuse.unrendered_facts(c, people, facts=facts))
    return out


# ---------------------------------------------------------------- 1. the instructed preparer and the superior


def test_the_instructed_preparer_prepared_the_unsupported_entry_on_the_superiors_written_instruction(reserve):
    (case, text, unrendered), e = reserve[0]["p-211"], reserve[1]
    entry = e["release"]
    assert case.accomplice_of["kind"] == "instructed_preparer"
    assert text.splitlines()[0] == (
        f"Ola H. Ledger (p-211), accountant, prepared the journal entry {entry}, which the documents do not support, "
        f"on the written instruction of Sam K. Chief [corr-{entry}, jv-{entry}].")  # task 63: one id, the accused's
    assert "confirmed what the documents contradict" not in text and "together with" not in text
    assert text.endswith(
        "The documents show that Ola H. Ledger prepared the journal entry on Sam K. Chief's written instruction and "
        "the record that contradicts it; that Ola H. Ledger knew the booking was unsupported rests on the auditor's "
        "judgement. " + accuse.own_words(REASON))
    assert "knew the entries were wrong" not in text
    assert unrendered == []


def test_the_instructed_preparer_of_three_journals_names_each_entry_and_cites_instruction_and_voucher():
    case, text, unrendered = _journals()[t9.GL5]
    first = text.splitlines()[0]
    assert first.startswith(
        "Inge P. Marwood (p-94903), assistant controller, prepared the journal entries GJ-9-4910, GJ-9-4911 and "
        "GJ-9-4912, which the documents do not support, on the written instruction of Ottilie V. Brandt [")
    assert "d-msg-GJ-9-4910" in first and "d-jv-GJ-9-4910" in first
    assert ("The documents show that Inge P. Marwood prepared the journal entries on Ottilie V. Brandt's written "
            "instruction and the record that contradicts them; that Inge P. Marwood knew the booking was unsupported "
            "rests on the auditor's judgement.") in text
    assert unrendered == []


def test_the_instructing_superior_as_primary_names_the_preparer_who_booked_it_on_their_instruction(reserve):
    (case, text, unrendered), e = reserve[0]["p-220"], reserve[1]
    entry = e["release"]
    assert case.accomplice_of is None
    assert f"Ola H. Ledger prepared the journal entry {entry} on Sam K. Chief's written instruction [" in text
    line = next(ln for ln in text.splitlines() if "on Sam K. Chief's written instruction" in ln)
    assert f"jv-{entry}" in line and f"corr-{entry}" in line
    assert unrendered == []


def test_a_primary_without_an_instructed_preparer_has_no_such_line():
    import test_accomplices as ta

    cases, facts = ta.build(ta.instruction_scenario())
    boss, graph = ta.of(cases, ta.BOSS), ta.people()
    around = [c for c in cases if c.hypothesis_id == boss.hypothesis_id and c.person_id != ta.BOSS]
    text = accuse.write_reasoning(boss, graph, facts={f.fact_id: f for f in facts}, around=around,
                                  promotion=_promo(boss))
    assert "written instruction [" not in text and "on the written instruction of" not in text


# ---------------------------------------------------------------- 2. route-B knowledge by repetition


def test_knowledge_by_repetition_is_one_line_in_why_this_is_not_an_error():
    case, text, unrendered = _journals()[t9.CFO5]
    assert ("knowledge", "repetition") in {(c.name, c.route) for c in case.components}
    why = next(ln for ln in text.splitlines() if ln.startswith("Why this is not an error:"))
    assert ("Ottilie V. Brandt gave a written instruction for each of the 3 contradicted entries between 28 Mar 2025 "
            "and 28 May 2025, each on its own document [d-msg-GJ-9-4910, d-msg-GJ-9-4911, d-msg-GJ-9-4912].") in why
    assert "It happened 3 times" not in why  # the count is said once
    assert unrendered == []


def test_without_repetition_there_is_no_own_document_line(reserve):
    _, text, _ = reserve[0]["p-220"]
    assert "each on its own document" not in text


# ---------------------------------------------------------------- 3. the same-name hold on a household owner


def _household_case():
    facts = t9._household()
    case = t9._assessed(facts)
    (hold,) = [c for c in case.counter if c.kind == "same_name"]
    return case, hold, facts


PLAIN = ("Is Ilka R. Brannigan, whom the registry extract d49-reg names as an owner of Brackwell Advisory, the same "
         "person as Ilka R. Brannigan, Corin V. Ashdale's spouse in the personnel file d17-pf-p-90070? The two "
         "documents match on the name only; an ID or the owner's address must confirm it.")


def test_the_household_same_name_hold_is_a_plain_question_in_the_open_checks():
    case, hold, _ = _household_case()
    checks = accuse.promotion_checks(case)
    assert PLAIN in checks
    assert hold.question not in checks  # the gate's own wording is shown once, as the plain question
    assert f"blocking counter-fact (same_name): {PLAIN}" in accuse.promotion_refusals(case)


def test_a_promoted_household_owner_says_what_the_auditor_confirmed():
    case, hold, _ = _household_case()
    case.answers[hold.counter_id] = "The registry filing gives the owner's ID; it matches the personnel file."
    assert not [r for r in accuse.promotion_refusals(case) if r.startswith("blocking counter-fact")]
    ending = accuse.judgement_sentence(case, _promo(case), "Corin V. Ashdale")
    assert ending.startswith("The auditor confirmed that Ilka R. Brannigan, named in the registry extract as an owner "
                             "of Brackwell Advisory, is Corin V. Ashdale's spouse named in the personnel file.")
    assert ending.endswith(accuse.own_words(REASON))


def test_an_unanswered_hold_is_never_said_to_be_confirmed():
    case, _, _ = _household_case()
    assert "The auditor confirmed" not in accuse.judgement_sentence(case, _promo(case), "Corin V. Ashdale")
