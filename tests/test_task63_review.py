"""Task 63, outside review 4 (gemreview4/operation.neon.md, the accuse.py findings): a clearing sentence names only an
act its own cited document shows; "Of the amount:" counts an invoice and its own payment once and always sums to the
Scale amount; the documented amount counts distinct obligations (a duplicate invoice is a second one, a credit note is
named, not netted) and says when a cited entry has no ledger amount. Invented names and numbers."""

import re
from decimal import Decimal

import pytest

import test_accuse as ta
from auditclue import accuse
from auditclue.cases import CaseFile, Hypothesis
from auditclue.gate import MismatchRef

fact, comp, people = ta.fact, ta.comp, ta.people
CULPRIT, CLERK = ta.CULPRIT, ta.CLERK
SUP = "Quillbrook Fittings LLC"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


def story(case, facts, rows, entries=None):
    by_id = {f.fact_id: f for f in facts}
    entries = entries or [r["entry_number"] for r in rows]
    return accuse._Story(case, people(), by_id, [], [], entries, accuse.ListLedger(rows))


# ------------------------------------------------------------------ 1. [BLOCKER] the clearing's own document


REQUEST = "acted on Lior S. Benwick's written request of 2025-02-09"


def _request_case(act_doc):
    case, facts, _ = ta.routed_case()
    facts = list(facts)
    facts.append(fact("doc-req", "entry_correspondence", "sent_message", [ta.ROUTED_PAY], CULPRIT,
                      quote="My bank details have changed.", label="From", counterparty="Odo T. Marrick (p-90002)"))
    # the clerk's own act, on `act_doc`: an unrelated change log, or the request's own document
    facts.append(fact(act_doc, "entry_change_history", "changed_by", [], CLERK, counterparty="p-90009",
                      label="Changed by", date="2025-01-10",
                      quote="2025-01-10 09:00 | Odo T. Marrick (p-90002) | p-90009 | people | payroll_bank_ref | A | B"))
    return case, facts


def test_a_clearing_never_describes_an_act_from_a_document_it_does_not_cite():
    case, facts = _request_case("doc-unrelated")
    s = story(case, facts, [])
    assert s.plain_reason(CLERK, REQUEST, "doc-req") == ""  # the request shows no act of the clerk: left out


def test_a_clearing_describes_the_act_its_own_document_shows():
    case, facts = _request_case("doc-req")
    s = story(case, facts, [])
    said = s.plain_reason(CLERK, REQUEST, "doc-req")
    assert said == "updated the bank details on a staff record on Lior S. Benwick's written request of 9 Feb 2025"


def test_the_whole_text_drops_a_clearing_whose_document_shows_no_act():
    case, facts = _request_case("doc-unrelated")
    case.received = sorted({*case.received, "doc-req", "doc-unrelated"})
    case.accomplices = [{"person_id": CLERK, "name": "Odo T. Marrick", "classification": "cleared",
                         "reason": REQUEST, "source": "doc-req"}]
    text = accuse.write_reasoning(case, people(), facts=facts)
    blame = text.split("Not to blame:", 1)[1] if "Not to blame:" in text else ""
    assert "Odo T. Marrick" not in blame and "doc-unrelated" not in text


# ------------------------------------------------------------------ 2. [HIGH] Of the amount = Scale


def _related(entry, amount):
    return (f"{entry}: {SUP} is paid {amount} on Lior S. Benwick (p-90001, HR business partner, People)'s own act "
            f"(Requested by on the purchase order); the registry extract names Mei R. Oaks as owner of {SUP}, who is Mei "
            "R. Oaks, listed as partner in their personnel file; the disclosures register holds no timely declaration "
            "of that interest.")


def related_case(rows, twice=()):
    """Every row an undisclosed related-party finding; the entries in `twice` also billed a second time."""
    entries = [r["entry_number"] for r in rows]
    po = fact("doc-po", "purchase_order", "requested_by", entries, CULPRIT, counterparty="PO-1", label="Requested by")
    reg = fact("doc-reg", "registry_extract", "owner_of", entries, name="Mei R. Oaks", counterparty=SUP,
               label="Owner", value="owner")
    pf = fact("doc-pf", "personnel_file", "household_contact", [], counterparty=CULPRIT, value="partner",
              name="Mei R. Oaks", label="Contact", quote="Mei R. Oaks | partner")
    facts = [po, reg, pf]
    mism = [MismatchRef(check="undisclosed_related_party", entry_ids=[e], persons=[CULPRIT],
                        fact_ids=[po.fact_id, reg.fact_id, pf.fact_id], person_roles={CULPRIT: ["acted for a party"]},
                        description=_related(e, "5,000.00")) for e in entries]
    comps = [comp("contradiction", "related", [po.fact_id, reg.fact_id], ["doc-po", "doc-reg"], [e],
                  route="undisclosed_related_party") for e in entries]
    for e in twice:
        mism.append(MismatchRef(check="invoice_billed_twice", entry_ids=[e], persons=[CULPRIT], fact_ids=[po.fact_id],
                                person_roles={CULPRIT: ["requested the order"]},
                                description=f"{e}: invoice of {SUP} bills again what an earlier entry billed."))
        comps.append(comp("contradiction", "twice", [po.fact_id], ["doc-po"], [e], route="invoice_billed_twice"))
    comps.append(comp("own_benefit", "household owns it", [reg.fact_id, pf.fact_id], ["doc-reg", "doc-pf"], entries,
                      route="household_ownership"))
    hyp = Hypothesis(hypothesis_id="H-rel", subject_id="supplier-90020", subject_kind="supplier", subject_name=SUP,
                     scheme="duplicate_payments", lead_ids=["l-1"], entry_ids=entries, candidate_person_ids=[CULPRIT],
                     mismatches=mism)
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-rel", lead_id="l-1", hypothesis=hyp, status="ready",
                    components=comps, component_facts=list(facts), person_name="Lior S. Benwick",
                    title="HR business partner", received=sorted({f.document_id for f in facts}))
    case.scheme_entry_ids = entries
    return case, facts, accuse.ListLedger(rows)


INV = {"entry_number": "AP-1", "posting_date": "2025-03-01", "source": "Accounts Payable", "document_number": "INV-1",
       "memo": f"{SUP} inv INV-1", "amount": "5000"}
PAY = {"entry_number": "CD-1", "posting_date": "2025-03-05", "source": "Cash Disbursements", "document_number": "PAY-1",
       "memo": f"AP pymt - {SUP} inv INV-1", "amount": "5000"}
INV2 = {"entry_number": "AP-2", "posting_date": "2025-04-01", "source": "Accounts Payable", "document_number": "INV-2",
        "memo": f"{SUP} inv INV-2", "amount": "7000"}
PAY2 = {"entry_number": "CD-2", "posting_date": "2025-04-05", "source": "Cash Disbursements", "document_number": "PAY-2",
        "memo": f"AP pymt - {SUP} inv INV-2", "amount": "7000"}


def _scale_amount(text):
    m = re.search(r"^Scale: ([\d,]+\.\d{2}) ", text, re.M)
    return Decimal(m.group(1).replace(",", "")) if m else None


def _split_sum(text):
    line = next((ln for ln in text.splitlines() if ln.startswith("Of the amount: ")), "")
    return sum(Decimal(x.replace(",", "")) for x in re.findall(r"(?:^Of the amount: |; )([\d,]+\.\d{2}) \(", line)) \
        if line else None


def test_an_invoice_and_its_own_payment_of_a_related_party_are_not_split():
    case, facts, ledger = related_case([INV, PAY])
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    assert _scale_amount(text) == Decimal("5000")
    assert "Of the amount:" not in text


@pytest.mark.parametrize("rows,twice", [([INV, PAY], ()), ([INV, PAY, INV2, PAY2], ()), ([INV, PAY, INV2], ("AP-2",)),
                                        ([INV, INV2, PAY2], ("AP-1",)), ([INV, PAY, INV2, PAY2], ("AP-2",))])
def test_the_split_of_the_amount_always_sums_to_the_scale_amount(rows, twice):
    case, facts, ledger = related_case(rows, twice)
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    split = _split_sum(text)
    assert split is None or split == _scale_amount(text), text


# ------------------------------------------------------------------ 3. [MEDIUM] what the documented amount counts


def test_a_duplicate_invoice_is_a_second_obligation_even_when_one_payment_names_its_number():
    case, facts, _ = ta.routed_case()
    dup = dict(INV, entry_number="AP-9")  # the same invoice number booked twice, one payment
    total, over, _, missing = story(case, facts, [INV, dup, PAY]).documented(["AP-1", "AP-9", "CD-1"])
    assert total == Decimal("10000") and missing == 0
    assert over == "1 invoice and its payment and 1 invoice"


def test_a_credit_note_is_named_not_added_or_netted():
    case, facts, _ = ta.routed_case()
    rows = [{"entry_number": "SI-1", "posting_date": "2025-12-30", "source": "Sales", "document_number": "INV-S1",
             "memo": "Pinecrest inv INV-S1", "amount": "100000"},
            {"entry_number": "CN-1", "posting_date": "2026-01-05", "source": "Sales", "document_number": "CN-1",
             "memo": "Pinecrest credit note CN-1", "amount": "-100000"}]
    total, over, _, _ = story(case, facts, rows).documented(["SI-1", "CN-1"])
    assert total == Decimal("100000")
    assert over == "1 sales invoice, plus 1 credit note of 100,000.00 that is not added"


def test_a_cited_entry_without_a_ledger_amount_is_said_not_dropped():
    case, facts, _ = ta.routed_case()
    s = story(case, facts, [INV], entries=["AP-1", "AP-404"])
    assert s.documented(["AP-1", "AP-404"])[3] == 1
    assert s.scale_line([]).startswith("Scale: 5,000.00 documented over 1 invoice (on 1 Mar 2025); the amount of 1 "
                                       "further cited entry is not available")
    none = story(case, facts, [], entries=["AP-404"])
    assert none.scale_line([]).startswith("Scale: 1 entry cited, its amount not available")


# ------------------------------------------------------------------ carbon (operation.carbon.md), accuse.py findings


def test_a_name_two_staff_share_keeps_its_id_so_the_board_can_tell_them_apart():
    from auditclue.models import Person
    from auditclue.people import PeopleGraph

    graph = PeopleGraph([*people().persons(), Person(person_id="p-90077", employee_no="770077",
                                                     name="Odo T. Marrick", title="Clerk")], [], [], [])
    text = accuse._hygiene("Not to blame: Odo T. Marrick (p-90002) keyed it. Kenji Q. Shade (p-90004) too.", CULPRIT,
                           keep=accuse._shared_name_ids(graph))
    assert "Odo T. Marrick (p-90002)" in text and "(p-90004)" not in text


def test_an_unpaid_related_party_voucher_is_never_called_a_payment():
    case, facts, ledger = related_case([INV])
    jv = [fact("doc-jv", "journal_voucher", kind, ["AP-1"], CULPRIT, counterparty="JV-7", label=label,
               quote=f"{label}: Lior S. Benwick") for kind, label in (("prepared_by", "Prepared by"),
                                                                       ("approved_by", "Approved by"))]
    facts += jv
    case.component_facts += jv
    case.components.append(comp("decision", "own act", [f.fact_id for f in jv], ["doc-jv"], ["AP-1"], route="test"))
    case.received = sorted({*case.received, "doc-jv"})
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    why = next(ln for ln in text.splitlines() if ln.startswith("Why this is not an error:"))
    assert "the payment" not in why and "prepared and approved the entry" in why
