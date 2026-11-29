"""Task 50: the accusation text for the checks whose contradiction the ledger shows (Task 48: journals, stock,
related parties, invoices billed twice), in the organiser's worked-example style. Invented names and numbers."""

import pytest

import test_accuse as ta
from auditclue import accuse
from auditclue.cases import CaseFile, Hypothesis
from auditclue.gate import MismatchRef

fact, comp, people = ta.fact, ta.comp, ta.people
CULPRIT, CLERK = ta.CULPRIT, ta.CLERK
E1, E2, E0 = "GJ-7001", "GJ-7002", "GJ-6990"
SUP = "Quillbrook Fittings LLC"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    return tmp_path


def related(entry, amount):
    return (f"{entry}: {SUP} is paid {amount} on Lior S. Benwick (p-90001, HR business partner, People)'s own act "
            f"(Requested by on the purchase order); the registry extract names Mei R. Oaks as owner of {SUP}, who is Mei "
            "R. Oaks, listed as partner in their personnel file; the disclosures register holds no timely declaration "
            "of that interest.")


def mixed_case():
    """E1 bills again what E0 billed and is paid to the culprit's partner's company; E2 is a genuine invoice of that
    company, there only as a related-party payment."""
    po1 = fact("doc-po1", "purchase_order", "requested_by", [E1], CULPRIT, counterparty="PO-1", label="Requested by")
    po2 = fact("doc-po2", "purchase_order", "requested_by", [E2], CULPRIT, counterparty="PO-2", label="Requested by")
    reg = fact("doc-reg", "registry_extract", "owner_of", [E1, E2], name="Mei R. Oaks", counterparty=SUP,
               label="Owner", value="owner")
    pf = fact("doc-pf", "personnel_file", "household_contact", [], counterparty=CULPRIT, value="partner",
              name="Mei R. Oaks", label="Contact", quote="Mei R. Oaks | partner")
    inv = fact("doc-inv1", "supplier_invoice", "field", [E1], counterparty="INV-55-A", label="Duplicate check",
               value="INV-55")
    facts = [po1, po2, reg, pf, inv]
    twice = MismatchRef(check="invoice_billed_twice", entry_ids=[E1], persons=[CULPRIT], fact_ids=[inv.fact_id, po1.fact_id],
                        person_roles={CULPRIT: ["requested the order"]},
                        description=f"{E1}: invoice INV-55-A of {SUP} for 4,000.00 bills again what {E0} billed: its own "
                                    f"duplicate check names INV-55, booked as {E0} on 2025-03-01 for the same amount; no "
                                    "stores record confirms a second delivery (goods receipt accepted by Lior S. Benwick "
                                    "(p-90001, HR business partner, People)).")
    rel = [MismatchRef(check="undisclosed_related_party", entry_ids=[e], persons=[CULPRIT],
                       fact_ids=[po.fact_id, reg.fact_id, pf.fact_id], person_roles={CULPRIT: ["acted for a party"]},
                       description=related(e, a)) for e, a, po in ((E1, "4,000.00", po1), (E2, "6,000.00", po2))]
    hyp = Hypothesis(hypothesis_id="H-mix", subject_id="supplier-90020", subject_kind="supplier", subject_name=SUP,
                     scheme="duplicate_payments", lead_ids=["l-1"], entry_ids=[E1, E2], candidate_person_ids=[CULPRIT],
                     mismatches=[twice, *rel])
    comps = [comp("contradiction", "billed twice", [inv.fact_id, po1.fact_id], ["doc-inv1", "doc-po1"], [E1],
                  route="invoice_billed_twice"),
             comp("contradiction", "related", [po1.fact_id, reg.fact_id], ["doc-po1", "doc-reg"], [E1],
                  route="undisclosed_related_party"),
             comp("contradiction", "related", [po2.fact_id, reg.fact_id], ["doc-po2", "doc-reg"], [E2],
                  route="undisclosed_related_party"),
             comp("own_benefit", "household owns it", [reg.fact_id, pf.fact_id], ["doc-reg", "doc-pf"], [E1, E2],
                  route="household_ownership")]
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-mix", lead_id="l-1", hypothesis=hyp, status="ready",
                    components=comps, component_facts=list(facts), person_name="Lior S. Benwick",
                    title="HR business partner", received=sorted({f.document_id for f in facts}))
    case.scheme_entry_ids = [E1, E2]
    rows = [{"entry_number": E1, "posting_date": "2025-03-20", "source": "Accounts Payable", "document_number": "INV-55-A",
             "memo": f"{SUP} inv INV-55-A", "amount": "4000"},
            {"entry_number": E2, "posting_date": "2025-06-02", "source": "Accounts Payable", "document_number": "INV-80",
             "memo": f"{SUP} inv INV-80", "amount": "6000"}]
    return case, facts, accuse.ListLedger(rows)


def test_each_entry_follows_its_own_check_in_the_opening_the_entries_and_the_amount():
    case, facts, ledger = mixed_case()
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    # task 63: only invoices are cited, so the money is billed, not paid
    assert text.splitlines()[0] == (f"Lior S. Benwick (p-90001), HR business partner, had the same goods billed a "
                                    f"second time, and had the company buy from {SUP}, which the registry shows is owned "
                                    "by their partner, without declaring the interest.")
    assert text.splitlines()[1].startswith("Scale: 10,000.00 documented over 2 invoices (20 Mar–2 Jun 2025)")
    assert f"- {E1}: the invoice INV-55-A of {SUP} for 4,000.00, billed a second time by a company owned by " \
           "their partner" in text
    assert f"- {E2}: the invoice INV-80 of {SUP} for 6,000.00, billed by a company owned by their partner" in text
    assert "billed a second time" not in text.split(f"- {E2}:", 1)[1].split("\n", 1)[0]
    assert (f"Of the amount: 4,000.00 ({E1}) billed a second time by a company owned by their partner; 6,000.00 ({E2}) "
            "billed by a company owned by their partner.") in text
    assert "It happened" not in text  # task 63: entries of two different checks are not one thing repeated
    assert accuse.unrendered_facts(case, people(), facts=facts, ledger=ledger) == []


def test_an_undisclosed_related_party_reads_like_the_worked_example_each_line_cited_by_its_own_document():
    case, facts, ledger = mixed_case()
    lines = ta.numbered(accuse.write_reasoning(case, people(), facts=facts, ledger=ledger))
    # task 63: the order's own figure, never "paid" without a payment; the register as the company records hold it
    assert any(ln.endswith(f"The purchase order that Lior S. Benwick requested gives 4,000.00 for {SUP} [doc-po1].")
               for ln in lines)
    assert any(ln.endswith(f"The company registry names Mei R. Oaks as owner of {SUP}; Lior S. Benwick's personnel file "
                           "lists Mei R. Oaks as partner [doc-reg, doc-pf].") for ln in lines)
    assert any(ln.endswith(f"The disclosures register in the company records has no timely entry for Lior S. Benwick "
                           f"declaring an interest in {SUP}.") for ln in lines)
    assert sum("The company registry names" in ln for ln in lines) == 1  # said once, not once per payment
    assert any(f"bills again what {E0} billed" in ln and "(p-90001, HR" not in ln for ln in lines)


def journal_case(check, description, roles=("prepared the journal",)):
    jv = fact("doc-jv", "journal_voucher", "approved_by", [E1], CULPRIT, counterparty="JV-9", label="Approved by")
    hyp = Hypothesis(hypothesis_id="H-j", subject_id="ACC-1", subject_kind="unknown", scheme="manual_topside",
                     lead_ids=["l-1"], entry_ids=[E1], candidate_person_ids=[CULPRIT], no_cash=True,
                     mismatches=[MismatchRef(check=check, entry_ids=[E1], persons=[CULPRIT], fact_ids=[jv.fact_id],
                                             person_roles={CULPRIT: list(roles)}, description=description)])
    case = CaseFile(person_id=CULPRIT, hypothesis_id="H-j", lead_id="l-1", hypothesis=hyp, status="ready",
                    components=[comp("contradiction", "x", [jv.fact_id], ["doc-jv"], [E1], route=check)],
                    component_facts=[jv], person_name="Lior S. Benwick", title="HR business partner", received=["doc-jv"])
    case.scheme_entry_ids = [E1]
    rows = [{"entry_number": E1, "posting_date": "2025-09-30", "source": "General",
             "document_number": "Not applicable - internal journal", "memo": "Release of contingencies",
             "amount": "300000"}]
    return case, [jv], accuse.ListLedger(rows)


RESERVE = ("A reserve built by journals and never used against a cost is released into income at a period end, and the "
           f"entry's documents hold no record of an exposure: {E1} on 2025-09-30 (0 day(s) before the 2025-Q3 end "
           "2025-09-30) releases 300,000.00 of 2300 Contingencies into 6100 Fees (voucher JV-9, reason 'no longer "
           "required'); 2300 Contingencies was built by 2 journal(s) totalling 800,000.00 (GJ-1, GJ-2) and no invoice or "
           "payment ever used it. No written instruction naming the entries is held.")


def test_a_reserve_release_says_what_the_ledger_shows_and_the_entry_is_the_journal():
    case, facts, ledger = journal_case("reserve_released_without_exposure", RESERVE)
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    assert text.splitlines()[0].endswith("had a reserve released into profit at a period end although the ledger shows "
                                         "no cost was ever charged against it.")
    assert (f"{E1} on 30 Sep 2025 (the last day of 2025-Q3) releases 300,000.00 of 2300 Contingencies into 6100 Fees "
            "(voucher JV-9, reason 'no longer required'); 2300 Contingencies was built by 2 journals totalling "
            "800,000.00 (GJ-1, GJ-2) and no invoice or payment ever used it [doc-jv].") in text
    assert "No written instruction" not in text
    assert f"- {E1}: the journal entry of 300,000.00 on 30 Sep 2025 ('Release of contingencies'), a reserve released " \
           "into profit [doc-jv]." in text


COUNT = (f"Count SC-1 on 2025-12-31 (Main store) records 1930 of SK-3 against a book quantity of 130: 1800 more; the "
         "change log shows Lior S. Benwick (p-90001, HR business partner, People) raising the counted quantity (130 -> "
         "1930) after the count was signed.")


def test_a_raised_count_is_not_called_a_signed_count_and_a_signer_keeps_the_old_opening():
    case, facts, ledger = journal_case("count_not_supported", COUNT, roles=("raised the counted quantity",))
    opening = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger).splitlines()[0]
    assert "raised the counted quantity of a stock count after it was signed" in opening and "signed a" not in opening
    case, facts, ledger = journal_case("count_not_supported", COUNT, roles=("counted_by",))
    opening = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger).splitlines()[0]
    assert opening.endswith("signed a stock count that the stock movements do not support.")


def test_the_correspondence_archive_header_is_not_rendered_as_a_fact():
    case, facts, ledger = journal_case("reserve_released_without_exposure", RESERVE)
    noise = fact("doc-mail", "entry_correspondence", "field", [E1], label="Mail archive search", value=E1)
    facts.append(noise)
    case.components[0].fact_ids.append(noise.fact_id)
    case.received.append("doc-mail")
    text = accuse.write_reasoning(case, people(), facts=facts, ledger=ledger)
    assert "mail archive search" not in text.lower()
    assert accuse.unrendered_facts(case, people(), facts=facts, ledger=ledger) == []
