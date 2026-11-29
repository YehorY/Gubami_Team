"""Task 57: a clearing reason is printed only for the people it is about, and nobody cleared by name is "and N others".

Invented names and numbers throughout."""

import re

import pytest

import test_accuse as ta
from auditclue import accuse
from auditclue.cases import CaseFile
from auditclue.gate_counters import CounterFact
from auditclue.models import Person
from auditclue.people import PeopleGraph
from auditclue.roles import Role

OWNERS = "Brackwell Tools Ltd's owners per the registry (Quill N. Farrowby) are not staff and no document links them " \
         "to an employee"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


def _outside(pid, name, hyp, role):
    """A case cleared because the hypothesis itself is cleared by the supplier's outside owners."""
    return CaseFile(person_id=pid, hypothesis_id=hyp.hypothesis_id, lead_id="dup-1", hypothesis=hyp, status="cleared",
                    person_name=name, roles=[Role(role=role, strength="weak", entry_ids=[ta.ROUTED_PAY])],
                    counter=[CounterFact(counter_id=f"outside-{pid}", kind="outside_owner", clears=True,
                                         question="the owners are not staff", because=OWNERS,
                                         ref={"type": "document", "document_id": "doc-reg", "locator": "owners"})])


def _with_registry(case, facts):
    facts.append(ta.fact("doc-reg", "registry_extract", "owner_of", [], counterparty="Brackwell Tools Ltd",
                         name="Quill N. Farrowby", label="Owner", value="Quill N. Farrowby"))
    case.received = sorted({*case.received, "doc-reg"})


def test_an_outside_owner_clearance_of_the_hypothesis_is_never_the_reason_given_for_staff():
    case, facts, around = ta.routed_case()
    _with_registry(case, facts)
    around += [_outside(ta.CLERK, "Odo T. Marrick", case.hypothesis, "preparer"),
               _outside(ta.APPROVER, "Basil K. Thorne", case.hypothesis, "approver")]
    case.accomplices = []  # examined, with no own reason for anyone: nobody is cleared by the owners' reason
    text = accuse.write_reasoning(case, ta.people(), facts=facts, around=around)
    blame = text.split("Not to blame:", 1)[1] if "Not to blame:" in text else ""
    assert "owners per the registry" not in blame
    assert "Odo T. Marrick" not in blame and "Basil K. Thorne" not in blame


def test_staff_cleared_with_their_own_examined_reason_keep_it_and_the_owner_reason_is_not_theirs():
    case, facts, around = ta.routed_case()
    _with_registry(case, facts)
    around += [_outside(ta.CLERK, "Odo T. Marrick", case.hypothesis, "preparer")]
    facts.append(ta.fact("doc-req", "entry_correspondence", "sent_message", [ta.ROUTED_PAY], ta.CULPRIT,
                         quote="Please pay it.", label="From"))
    # task 63: what the clerk did, so the clearing can say it in plain words
    facts.append(ta.fact("doc-req", "entry_correspondence", "entered_by", [ta.ROUTED_PAY], ta.CLERK,
                         counterparty="PAYREF-7", label="Keyed by"))
    case.received = sorted({*case.received, "doc-req"})
    case.accomplices = [{"person_id": ta.CLERK, "name": "Odo T. Marrick", "classification": "cleared",
                         "reason": "acted on Lior S. Benwick's written request of 2025-02-09", "source": "doc-req"}]
    blame = accuse.write_reasoning(case, ta.people(), facts=facts, around=around).split("Not to blame:", 1)[1]
    assert ("Odo T. Marrick keyed the entry correspondence PAYREF-7 on Lior S. Benwick's written request of 9 Feb 2025 "
            "[doc-req].") in blame  # task 63: what they did, the date in words
    assert "owners per the registry" not in blame


def test_everyone_cleared_with_the_same_reason_is_named_never_and_n_others():
    extra = [(f"p-9010{i}", f"{first} K. Ashmoor") for i, first in enumerate(("Ada", "Bram", "Cleo", "Dov", "Eli"))]
    graph = PeopleGraph([*ta.people().persons(),
                         *(Person(person_id=p, employee_no=f"71000{i}", name=n, title="Clerk")
                           for i, (p, n) in enumerate(extra))], [], [], [])
    case, facts, around = ta.routed_case()
    facts.append(ta.fact("doc-gr", "goods_receipt", "logged_by", [ta.ROUTED_PAY], label="Logged by", value="x"))
    facts += [ta.fact("doc-gr", "goods_receipt", "logged_by", [ta.ROUTED_PAY], p, label="Logged by",
                      counterparty="PO-7", date="2025-03-01", value=p) for p, _ in extra]  # task 63: which delivery
    case.received = sorted({*case.received, "doc-gr"})
    case.accomplices = [{"person_id": p, "name": n, "classification": "cleared",
                         "reason": "logged the delivery for stores", "source": "doc-gr"} for p, n in extra]
    text = accuse.write_reasoning(case, graph, facts=facts, around=around)
    assert not re.search(r"and \d+ others?\b", text)
    blame = text.split("Not to blame:", 1)[1]
    assert all(n in blame for _, n in extra)


# ------------------------------------------------------------------ the stores counter cites the stores record


def test_the_stores_counter_refers_to_the_stores_record_that_confirms_the_receipt():
    from test_task49 import _case, _ctx, lf
    from auditclue.gate_counters import counters

    gr = lf("d57-gr", "goods_receipt", "logged_by", "Logged by", value="x")
    case = _case()
    case.roles = [Role(role="receiver", strength="weak", note="receipt confirmed by goods_receipt d57-gr",
                       fact_ids=[gr.fact_id])]
    stores = [c for c in counters(case, _ctx([gr])) if c.kind == "stores_present"]
    assert stores and stores[0].ref.get("type") == "document" and stores[0].ref["document_id"] == "d57-gr"


# ------------------------------------------------------------------ a reference number is not a date


@pytest.mark.parametrize("text", ["Ref 02-55-1234", "Ticket 13-45-2025", "Order 04/03/1234", "Part 31.13.2025"])
def test_a_reference_number_never_sets_the_documents_day_order(text):
    from auditclue.reader_common import document_day_order

    assert document_day_order(text) is None
    assert document_day_order(f"{text}\nShipped 28/03/2025") is True


@pytest.mark.parametrize("value", ["02/13/1234", "13.02.0999", "02/13/9999", "31/13/2025"])
def test_a_numeric_date_needs_a_plausible_year_and_valid_parts(value):
    from auditclue.reader_common import normalise_date

    assert normalise_date(value) is None
