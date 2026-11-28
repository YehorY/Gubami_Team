"""Purchasing cross-checks (auditclue/crosschecks/purchasing.py, task 19b). Invented names and numbers only."""

import itertools

import pytest
from chdb import session as chs

from auditclue.crosschecks import run_crosschecks_report
from auditclue.facts import Fact
from auditclue.models import Person
from auditclue.people import PeopleGraph

STAFF = [
    Person(person_id="p-21", name="Tamsin O. Vell", title="Department manager", department="Quality"),
    Person(person_id="p-22", name="Rufus D. Okafor", title="Stores supervisor", department="Stores"),
    Person(person_id="p-23", name="Wanda E. Crisp", title="Buyer", department="Procurement"),
    Person(person_id="p-24", name="Ilse M. Brand", title="Finance manager", department="Finance"),
    Person(person_id="p-25", name="Oskar J. Lunde", title="Department manager", department="Production"),
    Person(person_id="p-26", name="Petra N. Holm", title="Stores operative", department="Stores"),
    Person(person_id="p-27", name="Gideon F. Ash", title="General ledger accountant", department="Finance"),
]
AUTHORITY = [{"title": "Buyer", "approval_limit": "5000.00"},
             {"title": "Finance manager", "approval_limit": "50000.00"},
             {"title": "Department manager", "approval_limit": "5000.00"}]
_n = itertools.count()


def graph(disclosures=None, delegations=None) -> PeopleGraph:
    return PeopleGraph(STAFF, disclosures or [], delegations or [], AUTHORITY)


def F(doc, kind, label=None, *, kind_of="purchase_order", entries=("E1",), name=None, pid=None, cp=None, value=None,
      day=None, details=None, quote=None, loc=None) -> Fact:
    return Fact(document_id=doc, doc_kind=kind_of, entry_ids=list(entries), kind=kind, label=label, subject_name=name,
                person_id=pid, resolution="id" if pid else None, counterparty=cp, value=value, date=day,
                quote=quote if quote is not None else f"{label}: {name or value}", locator=loc or f"loc {next(_n)}",
                details=details or {})


def run(facts, check, db=None, people=None):
    report = run_crosschecks_report(facts, db, people or graph())
    return [m for m in report.mismatches if m.check == check], report


NAME = {p.person_id: p.name for p in STAFF}


def order(ref, entry, *, requester="p-21", acceptor="p-21", logged=None, supplier="Quillon Seals Co",
          supplier_id="supplier-901", day="2025-03-03", lines=(("QS-11", "Seal ring", "6 each", "24.00"),),
          approver=None, total=None):
    po, gr = f"d-po-{ref}", f"d-gr-{ref}"
    e = (entry,)
    facts = [
        F(po, "field", "No.", entries=e, cp=ref, value=ref),
        F(po, "date", "Order date", entries=e, cp=ref, value=day, day=day),
        F(po, "party", "Supplier", entries=e, name=supplier, cp=ref),
        F(po, "field", "Supplier ID", entries=e, cp=ref, value=supplier_id),
        F(po, "requested_by", "Requested by", entries=e, name=NAME[requester], pid=requester, cp=ref),
    ]
    amount = Decimal_sum(lines)
    facts.append(F(po, "amount", "Order total", entries=e, cp=ref, value=total or amount))
    for i, (item, desc, qty, price) in enumerate(lines, 1):
        facts.append(F(po, "line", "Item", entries=e, cp=ref, value=item, loc=f"lines 1 row {i}",
                       details={"Item": item, "Description": desc, "Quantity": qty, "Unit price": price}))
    if approver:
        facts.append(F(po, "approved_by", "Approved by", entries=e, name=NAME[approver], pid=approver, cp=ref))
    if acceptor:
        facts += [
            F(gr, "field", "Purchase order", kind_of="goods_receipt", entries=e, cp=ref, value=ref),
            F(gr, "date", "Accepted on", kind_of="goods_receipt", entries=e, cp=ref, value=day, day=day),
            F(gr, "party", "Supplier", kind_of="goods_receipt", entries=e, name=supplier, cp=ref),
            F(gr, "received_by", "Accepted by", kind_of="goods_receipt", entries=e, name=NAME[acceptor], pid=acceptor,
              cp=ref),
        ]
        if logged:
            facts.append(F(gr, "logged_by", "Stores log", kind_of="goods_receipt", entries=e, name=NAME[logged],
                           pid=logged, cp="BAY-2"))
    return facts


def Decimal_sum(lines):
    from decimal import Decimal
    return f"{sum(Decimal(q.split()[0]) * Decimal(p) for _, _, q, p in lines):.2f}"


def invoice(ref, entry, number, *, supplier="Quillon Seals Co", day="2025-03-05",
            lines=(("QS-11", "Seal ring", "6 each", "24.00"),)):
    doc, e = f"d-inv-{number}", (entry,)
    facts = [F(doc, "issuer", "Issuer", kind_of="supplier_invoice", entries=e, name=supplier, cp=number),
             F(doc, "date", "Date", kind_of="supplier_invoice", entries=e, cp=number, value=day, day=day),
             F(doc, "field", "Purchase order", kind_of="supplier_invoice", entries=e, cp=number, value=ref)]
    for i, (item, desc, qty, price) in enumerate(lines, 1):
        facts.append(F(doc, "line", "Item", kind_of="supplier_invoice", entries=e, cp=number, value=item,
                       loc=f"lines 1 row {i}",
                       details={"Item": item, "Description": desc, "Quantity": qty, "Unit price": price}))
    return facts


def said(pid, text, entry, day="2025-03-10", to="Rufus D. Okafor (p-22)"):
    return F(f"d-co-{entry}", "statement", None, kind_of="entry_correspondence", entries=(entry,), name=NAME[pid],
             pid=pid, cp=to, value=text, quote=text, day=day, loc=f"msg {next(_n)} body")


def household(pid, contact, relation="spouse"):
    return F(f"d-pf-{pid}", "household_contact", "Contact", kind_of="personnel_file", entries=("E99",), name=contact,
             cp=pid, value=relation)


def registry(supplier, owner, owner_pid=None, address="12 Fenn Row; Lowmarsh"):
    doc = f"d-reg-{supplier}"
    return [F(doc, "party", "Entity", kind_of="registry_extract", entries=("E98",), name=supplier, cp="REG-1"),
            F(doc, "owner_of", "Name", kind_of="registry_extract", entries=("E98",), name=owner, pid=owner_pid,
              cp=supplier, value="100 percent"),
            F(doc, "address", "Registered address", kind_of="registry_extract", entries=("E98",), cp="REG-1",
              value=address)]


@pytest.fixture
def item_master():
    db = chs.Session()
    db.query("CREATE TABLE item_master (item String, description String, standard_cost String) ENGINE = Memory")
    db.query("INSERT INTO item_master VALUES ('QS-11', 'Seal ring', '20.00'), ('QS-12', 'Seal kit', '80.00'), "
             "('KB-3', 'Bracket', '15.00')")
    yield db
    db.close()


# --- B5: the worked example ----------------------------------------------------------------------

# --- B5: the worked example ----------------------------------------------------------------------
# Every B5 mismatch is conduct only: benefit is never set by the check (the gate judges the tie it names).

B5 = "self_accepted_tied_supplier"
VOUCH = "Delivered direct to the line. I signed the receipts myself."
NONE = "No delivery from Quillon Seals Co has been booked through stores this month. Where is it being received?"


def worked_example(tie=True, stores_none=True):
    facts = order("PO-71", "E71") + order("PO-72", "E72", day="2025-04-02")
    facts.append(said("p-21", VOUCH, "E71"))
    if stores_none:
        facts.append(said("p-22", NONE, "E71", day="2025-03-09", to="Tamsin O. Vell (p-21)"))
    if tie:
        facts += registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    return facts


def b5(facts, **kw):
    found, _ = run(facts, B5, **kw)
    assert len(found) == 1, found
    return found[0]


def test_worked_example_is_conduct_with_knowledge_and_names_the_tie_for_the_gate():
    m = b5(worked_example())
    assert m.persons == ["p-21"]
    assert m.person_components["p-21"]["benefit"] is False
    assert m.person_components["p-21"]["knowledge"] is True
    assert m.severity_components["contradiction"] == 0 and m.severity_hint <= 0.45
    assert m.severity_components["route"] == "gate_tie"
    assert m.severity_components["tie_fact_ids"] and "Bram K. Vell" in m.severity_components["tie"][0]
    assert m.severity_components["disclosure"] == "none"
    assert "p-22" in m.context_persons and "p-22" not in m.persons
    assert m.entry_ids == ["E71"] and "E72" in m.context_entry_ids  # PO-72 was accepted after the stores message
    assert SAME_NAME_TEXT in m.innocent_checks


SAME_NAME_TEXT = "same name, different person: confirm identity (address, employee number) before relying on it"


def test_without_tie_it_is_judgement_conduct_only():
    m = b5(worked_example(tie=False))
    assert m.severity_components["route"] == "judgement"
    assert m.severity_components["tie"] == []
    assert m.person_components["p-21"]["benefit"] is False
    assert m.person_components["p-21"]["knowledge"] is True
    assert m.severity_hint <= 0.45


def test_stores_record_not_held_is_unresolved():
    m = b5(worked_example(stores_none=False))
    assert m.severity_components["unresolved"]
    assert m.severity_components["request_entry_id"] in ("E71", "E72")
    assert m.severity_components["knowledge"] is False and m.severity_hint <= 0.3
    assert m.severity_components["route"] == "judgement"


@pytest.mark.parametrize("text, speaker, day", [
    ("No delivery problems here: the goods from Quillon Seals Co were received in stores on 3 March.", "p-22", "2025-03-09"),
    ("Is it true that no delivery from Quillon Seals Co was booked through stores?", "p-22", "2025-03-09"),
    ("No delivery from Harrow Gaskets Ltd has been booked through stores this month.", "p-22", "2025-03-09"),
    ("No delivery from Quillon Seals Co has been booked through stores this month.", "p-24", "2025-03-09"),  # not stores
    ("No delivery from Quillon Seals Co has been booked through stores this month.", "p-22", "2025-02-20"),  # before
    ("No delivery from Quillon Seals Co has been booked through stores this month.", "p-21", "2025-03-09"),  # own
])
def test_stores_statement_that_does_not_count_gives_no_knowledge(text, speaker, day):
    facts = worked_example(stores_none=False) + [said(speaker, text, "E71", day=day, to="Tamsin O. Vell (p-21)")]
    m = b5(facts)
    assert m.person_components["p-21"]["knowledge"] is False
    assert m.severity_components["unresolved"]


def test_stores_message_retracted_later_does_not_count():
    facts = worked_example() + [said("p-22", "Thanks, found it. Booked in under bay 2 today.", "E71", day="2025-03-12",
                                     to="Tamsin O. Vell (p-21)")]
    m = b5(facts)
    assert m.person_components["p-21"]["knowledge"] is False


def test_vouching_before_the_stores_message_is_not_knowledge():
    facts = order("PO-71", "E71") + [said("p-21", VOUCH, "E71", day="2025-03-05"),
                                      said("p-22", NONE, "E71", day="2025-03-09", to="Tamsin O. Vell (p-21)")]
    m = b5(facts)
    assert m.person_components["p-21"]["knowledge"] is False
    assert not m.severity_components.get("unresolved")


def test_denial_is_not_vouching():
    facts = order("PO-71", "E71") + [said("p-21", "I have not received anything myself yet.", "E71"),
                                      said("p-22", NONE, "E71", day="2025-03-09", to="Tamsin O. Vell (p-21)")]
    assert run(facts, B5)[0] == []


def test_a_stores_person_who_requested_and_accepted_is_not_their_own_stores_record():
    facts = order("PO-71", "E71", requester="p-26", acceptor="p-26")
    facts += [said("p-26", "I signed the receipts myself.", "E71"),
              said("p-26", "No delivery from Quillon Seals Co has been booked through stores this month.", "E71",
                   day="2025-03-09")]
    m = b5(facts)
    assert m.person_components["p-26"]["knowledge"] is False and m.severity_components["unresolved"]


def test_vouching_by_someone_else_is_quiet():
    facts = order("PO-71", "E71") + [said("p-22", "She signed the receipts herself.", "E71")]
    assert run(facts, B5)[0] == []


def test_requester_acceptor_without_own_statement_is_quiet_even_with_other_statements():
    facts = order("PO-71", "E71") + [said("p-22", NONE, "E71", day="2025-03-09", to="Tamsin O. Vell (p-21)")]
    facts += registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    assert run(facts, B5)[0] == []


def test_logged_receipt_at_a_one_person_site_is_quiet():
    facts = order("PO-71", "E71", logged="p-21") + [said("p-21", VOUCH, "E71")]
    assert run(facts, B5)[0] == []


def test_stores_log_held_as_a_separate_document_is_quiet():
    facts = order("PO-71", "E71") + [said("p-21", VOUCH, "E71")]
    facts += [F("d-sl", "field", "Purchase order", kind_of="stores_log", entries=("E71",), cp="SL-1", value="PO-71"),
              F("d-sl", "logged_by", "Logged by", kind_of="stores_log", entries=("E71",), name=NAME["p-26"],
                pid="p-26", cp="SL-1")]
    assert run(facts, B5)[0] == []


def test_different_acceptor_is_quiet():
    facts = order("PO-71", "E71", acceptor="p-26") + [said("p-21", VOUCH, "E71")]
    assert run(facts, B5)[0] == []


def test_disclosure_judged_against_the_first_payment():
    disclosures = [{"employee": "Tamsin O. Vell (p-21)", "supplier": "Quillon Seals Co", "supplier_id": "supplier-901",
                    "filed_on": "2025-03-05"}]  # after the order, before any payment
    m = b5(worked_example(), people=graph(disclosures=disclosures))
    assert m.severity_components["disclosure"] == "timely"
    assert m.person_components["p-21"]["benefit"] is False


def test_delegation_explains():
    delegations = [{"from": "Ilse M. Brand (p-24)", "to": "Tamsin O. Vell (p-21)", "valid_from": "2025-03-01",
                    "valid_to": "2025-03-31", "scope": "receiving"}]
    m = b5(worked_example(), people=graph(delegations=delegations))
    assert m.severity_hint <= 0.35 and m.person_components["p-21"]["knowledge"] is False


def test_tie_kinds_are_named():
    own = order("PO-71", "E71") + [said("p-21", VOUCH, "E71")] + registry("Quillon Seals Co", "Tamsin O. Vell",
                                                                          owner_pid="p-21")
    assert "the registry names" in b5(own).severity_components["tie"][0]
    home = order("PO-71", "E71") + [said("p-21", VOUCH, "E71")]
    home += registry("Quillon Seals Co", "Bram K. Vell", address="4 Orchard Way; Lowmarsh")
    home.append(F("d-pf-p-21", "address", "Home address", kind_of="personnel_file", entries=("E99",), pid="p-21",
                  name=NAME["p-21"], cp="p-21", value="4 Orchard Way; Lowmarsh"))
    assert "home address" in b5(home).severity_components["tie"][0]


def listing(rows, filt="item=QS-11", further="no"):
    facts = [F("d-mv", "field", "Filter", kind_of="stock_movements", entries=("E71",), cp="MV", value=filt),
             F("d-mv", "field", "Further pages", kind_of="stock_movements", entries=("E71",), cp="MV", value=further)]
    for i, (d, ref, kind) in enumerate(rows):
        facts.append(F("d-mv", "line", "Date", kind_of="stock_movements", entries=("E71",), cp="MV", value=d, day=d,
                       loc=f"table 1 row {i}", details={"Date": d, "Movement": kind, "Site": "SITE-A",
                                                         "Item": "QS-11", "Quantity": "5", "Document": ref}))
    return facts


SPAN_ROWS = [("2025-02-01", "PO-60", "receipt"), ("2025-05-01", "PO-90", "receipt")]


def test_complete_movement_listing_without_the_receipt_counts_as_stores_record():
    m = b5(worked_example(stores_none=False) + listing(SPAN_ROWS))
    assert m.person_components["p-21"]["knowledge"] is True
    assert not m.severity_components.get("unresolved")


def test_listing_with_further_pages_or_a_receipt_near_acceptance_does_not_count():
    m = b5(worked_example(stores_none=False) + listing(SPAN_ROWS, further="yes - ask for page 2"))
    assert m.severity_components["unresolved"] and m.person_components["p-21"]["knowledge"] is False
    grn = SPAN_ROWS + [("2025-03-03", "GRN-71", "receipt")]  # PO-71's goods did arrive, under a GRN number
    m = b5(worked_example(stores_none=False) + listing(grn))
    assert m.entry_ids == ["E72"] and "E71" in m.context_entry_ids
    assert m.person_components["p-21"]["knowledge"] is False  # her statement predates the only unanswered order


# --- B1: invoice price above standard -------------------------------------------------------------

B1 = "invoice_price_above_standard"


def priced_chain(n=3, price="24.00", requester="p-21", item="QS-11", supplier="Quillon Seals Co", start=70,
                 month=3, qty="6 each", approver=None):
    facts = []
    for k in range(n):
        ref, entry = f"PO-{start + k}", f"E{start + k}"
        line = ((item, "Seal ring", qty, price),)
        facts += order(ref, entry, requester=requester, acceptor=None, lines=line, supplier=supplier,
                       day=f"2025-0{month + k}-03", approver=approver)
        facts += invoice(ref, entry, f"INV-{start + k}", lines=line, supplier=supplier, day=f"2025-0{month + k}-05")
    return facts


PEER = dict(n=1, price="20.00", requester="p-25", start=90)  # another requester paying the standard


def strong(found):
    return [m for m in found if m.persons]


def test_repeated_prices_above_standard_with_peer_evidence_is_judgement(item_master):
    found, _ = run(priced_chain() + priced_chain(**PEER), B1, db=item_master)
    (m,) = strong(found)
    assert m.persons == ["p-21"]
    assert m.severity_components["contradiction"] > 0 and m.severity_components["route"] == "judgement"
    assert m.person_components["p-21"]["benefit"] is False and m.severity_hint <= 0.45
    assert set(m.entry_ids) == {"E70", "E71", "E72"}
    assert "+20.0%" in m.description


def test_without_peers_a_stale_standard_is_unresolved(item_master):
    (m,) = strong(run(priced_chain(), B1, db=item_master)[0])
    assert m.severity_components["contradiction"] == 0 and m.severity_components["unresolved"]


def test_tie_gives_benefit_only_for_the_tied_suppliers_invoices(item_master):
    facts = priced_chain(2) + priced_chain(1, supplier="Harrow Gaskets Ltd", start=80, month=6) + priced_chain(**PEER)
    facts += priced_chain(1, price="20.00", requester="p-25", supplier="Harrow Gaskets Ltd", start=95)
    facts += registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    found = strong(run(facts, B1, db=item_master)[0])
    money_ = [m for m in found if m.severity_components["route"] == "money"]
    assert len(money_) == 1
    assert money_[0].person_components["p-21"]["benefit"] is True
    assert set(money_[0].entry_ids) == {"E70", "E71"}
    assert "E80" not in money_[0].entry_ids + money_[0].context_entry_ids
    assert all(m.person_components.get("p-21", {}).get("benefit") is False for m in found if m not in money_)


def test_timely_disclosure_removes_the_money_route(item_master):
    facts = priced_chain() + priced_chain(**PEER) + registry("Quillon Seals Co", "Bram K. Vell")
    facts.append(household("p-21", "Bram K. Vell"))
    disclosures = [{"employee": "Tamsin O. Vell (p-21)", "supplier": "Quillon Seals Co", "supplier_id": "supplier-901",
                    "filed_on": "2024-12-01"}]
    found = strong(run(facts, B1, db=item_master, people=graph(disclosures=disclosures))[0])
    assert found and all(m.severity_components["route"] == "judgement" for m in found)
    assert all(not v["benefit"] for m in found for v in m.person_components.values())


def test_a_single_high_price_is_context_only(item_master):
    found, _ = run(priced_chain(1), B1, db=item_master)
    assert len(found) == 1 and found[0].persons == [] and "p-21" in found[0].context_persons
    assert found[0].severity_hint <= 0.2


def test_genuine_price_increase_across_all_suppliers_is_quiet(item_master):
    facts = priced_chain() + priced_chain(2, requester="p-25", supplier="Harrow Gaskets Ltd", start=90)
    facts += priced_chain(2, requester="p-23", start=95)
    assert run(facts, B1, db=item_master)[0] == []


def test_market_rise_with_one_approver_on_every_order_is_quiet(item_master):
    facts = priced_chain(approver="p-24") + priced_chain(3, requester="p-25", start=80, approver="p-24")
    facts += priced_chain(3, requester="p-23", start=90, supplier="Harrow Gaskets Ltd", approver="p-24")
    assert strong(run(facts, B1, db=item_master)[0]) == []


def test_payment_approval_does_not_make_an_approver(item_master):
    facts = priced_chain() + priced_chain(**PEER)
    for k in range(70, 73):
        facts.append(F(f"d-pay-{k}", "approved_by", "Approved by", kind_of="payment_instruction", entries=(f"E{k}",),
                       name=NAME["p-24"], pid="p-24", cp=f"PAY-{k}"))
    found = strong(run(facts, B1, db=item_master)[0])
    assert {p for m in found for p in m.persons} == {"p-21"}


def test_order_approver_is_a_candidate(item_master):
    facts = priced_chain(approver="p-24") + priced_chain(**PEER)
    found = strong(run(facts, B1, db=item_master)[0])
    assert {p for m in found for p in m.persons} == {"p-21", "p-24"}


def test_unit_of_measure_mismatch_is_unresolved():
    db = chs.Session()
    db.query("CREATE TABLE item_master (item String, unit String, standard_cost String) ENGINE = Memory")
    db.query("INSERT INTO item_master VALUES ('QS-11', 'each', '20.00')")
    try:
        facts = priced_chain(price="240.00", qty="2 box") + priced_chain(**PEER)
        (m,) = strong(run(facts, B1, db=db)[0])
        assert m.severity_components["contradiction"] == 0 and m.severity_components["unresolved"]
        assert "invoiced per box" in m.description
    finally:
        db.close()


def price_doc(item_key="Item", price_key="Unit price", supplier="Quillon Seals Co", kind_of="supplier_contract_file"):
    return [F("d-sc", "party", "Party", kind_of=kind_of, entries=("E97",), name=supplier, cp="SC-1"),
            F("d-sc", "line", item_key, kind_of=kind_of, entries=("E97",), cp="SC-1", value="QS-11",
              details={item_key: "QS-11", "Description": "Seal ring", price_key: "24.00"})]


def test_a_held_price_document_of_that_supplier_covering_the_price_is_quiet(item_master):
    base = priced_chain() + priced_chain(**PEER)
    assert strong(run(base + price_doc(), B1, db=item_master)[0]) == []
    assert strong(run(base + price_doc("Material no", "Net price"), B1, db=item_master)[0]) == []


def test_a_sales_document_or_another_suppliers_list_does_not_exempt(item_master):
    base = priced_chain() + priced_chain(**PEER)
    assert strong(run(base + price_doc(supplier="Corvane Mining Inc", kind_of="sales_order"), B1, db=item_master)[0])
    assert strong(run(base + price_doc(supplier="Harrow Gaskets Ltd"), B1, db=item_master)[0])


def test_below_the_materiality_floor_is_quiet(item_master):
    assert run(priced_chain(price="20.80", qty="100 each"), B1, db=item_master)[0] == []  # 4%, 80.00 per line
    facts = priced_chain(1, price="15.00", item="KB-3", requester="p-25", start=60, qty="1 each")
    for k in range(3):  # 25% but 1 unit: 3.75 on the line
        line = (("KB-3", "Bracket", "1 each", "18.75"),)
        facts += order(f"PO-8{k}", f"E8{k}", acceptor=None, lines=line) + invoice(f"PO-8{k}", f"E8{k}", f"INV-8{k}",
                                                                                   lines=line)
    assert run(facts, B1, db=item_master)[0] == []


def test_without_item_master_the_suppliers_earlier_price_is_the_reference():
    facts = priced_chain(1, price="20.00", requester="p-25", start=60, month=1) + priced_chain(start=70)
    found, report = run(facts, B1)
    (m,) = strong(found)
    assert m.persons == ["p-21"] and "earlier price" in m.description
    assert m.severity_components["contradiction"] > 0
    assert any("no item master" in n for n in report.notes.get(B1, []))


def test_copies_of_one_invoice_count_once(item_master):
    facts = priced_chain(2) + priced_chain(**PEER)
    facts += [f.model_copy(update={"document_id": "d-copy", "fact_id": f.fact_id + "c"})
              for f in invoice("PO-71", "E71", "INV-71")]
    facts += [f.model_copy(update={"document_id": "d-vch", "fact_id": f.fact_id + "v", "counterparty": "VCH-71"})
              for f in invoice("PO-71", "E71", "INV-71")]
    found = run(facts, B1, db=item_master)[0]
    assert strong(found) == [] and len(found) == 2  # one context line per invoice, copies not repeated


# --- B2: one receipt claimed twice ----------------------------------------------------------------

B2 = "receipt_claimed_twice"


def claim(ref, entry, pid, lines, *, submitted="2025-05-02", approver="p-24", paid=True, status=None, doc=None):
    doc, e = doc or f"d-cl-{ref}", (entry,)
    facts = [F(doc, "claimed_by", "Claimant", kind_of="claim_form", entries=e, name=NAME[pid], pid=pid, cp=ref),
             F(doc, "date", "Submitted on", kind_of="claim_form", entries=e, cp=ref, value=submitted, day=submitted),
             F(doc, "approved_by", "Approved by", kind_of="claim_form", entries=e, name=NAME[approver], pid=approver,
               cp=ref)]
    if paid:
        facts.append(F(doc, "date", "Reimbursed on", kind_of="claim_form", entries=e, cp=ref, value="2025-05-09",
                       day="2025-05-09"))
    if status:
        facts.append(F(doc, "field", "Status", kind_of="claim_form", entries=e, cp=ref, value=status))
    for i, (merchant, day, amount) in enumerate(lines, 1):
        facts.append(F(doc, "amount", "Claimed", kind_of="claim_form", entries=e, name=NAME[pid], pid=pid, cp=merchant,
                       value=amount, day=day, loc=f"{doc} lines 1 row {i} col Claimed",
                       details={"Line": str(i), "Merchant": merchant, "Expense date": day, "Claimed": amount}))
    return facts


def receipt(doc, entries, merchant, day, total, number):
    e = tuple(entries)
    facts = [F(doc, "issuer", "Issuer", kind_of="expense_receipt", entries=e, name=merchant, cp=number or doc),
             F(doc, "date", "Date", kind_of="expense_receipt", entries=e, cp=number or doc, value=day, day=day),
             F(doc, "amount", "Total", kind_of="expense_receipt", entries=e, cp=number or doc, value=total)]
    if number:
        facts.append(F(doc, "field", "Receipt No.", kind_of="expense_receipt", entries=e, cp=number, value=number))
    return facts


MEAL = ("Corran Grill", "2025-04-11", "86.40")


def twice(pid2="p-25", **kw):
    facts = claim("EC-31", "E31", "p-25", [MEAL], submitted="2025-04-15") + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", pid2, [MEAL], submitted="2025-05-20", **kw) + receipt("d-r2", ["E38"], *MEAL,
                                                                                          "R-5501")
    return facts


def test_same_receipt_number_on_two_paid_claims_is_a_judgement_contradiction():
    (m,) = run(twice(), B2)[0]
    assert m.persons == ["p-25"]
    assert m.person_components["p-25"]["benefit"] is False and m.person_components["p-25"]["knowledge"] is False
    assert m.severity_components["contradiction"] > 0 and m.severity_hint <= 0.45
    assert m.severity_components["route"] == "judgement"
    assert set(m.entry_ids) == {"E31", "E38"}
    assert "p-24" in m.context_persons


def test_two_claimants_are_both_named_without_benefit():
    (m,) = run(twice(pid2="p-21"), B2)[0]
    assert set(m.persons) == {"p-21", "p-25"}
    assert not any(v["benefit"] for v in m.person_components.values())


def test_payment_of_a_claim_not_shown_is_unresolved():
    (m,) = run(twice(paid=False), B2)[0]
    assert m.severity_components["unresolved"] and m.severity_components["contradiction"] == 0


def test_rejected_and_resubmitted_claim_is_quiet():
    facts = claim("EC-31", "E31", "p-25", [MEAL], status="Rejected - wrong cost centre, resubmit")
    facts += receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-25", [MEAL]) + receipt("d-r2", ["E38"], *MEAL, "R-5501")
    assert run(facts, B2)[0] == []


def test_same_claim_held_twice_is_quiet():
    facts = claim("EC-31", "E31", "p-25", [MEAL]) + claim("EC-31", "E31", "p-25", [MEAL], doc="d-cl-copy")
    facts += receipt("d-r1", ["E31"], *MEAL, "R-5501")
    assert run(facts, B2)[0] == []


def test_shared_bill_adding_up_to_the_receipt_is_quiet():
    half = ("Corran Grill", "2025-04-11", "43.20")
    facts = claim("EC-31", "E31", "p-25", [half]) + receipt("d-r1", ["E31", "E38"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-21", [half])
    assert run(facts, B2)[0] == []


def test_repayment_naming_the_first_claim_clears_it():
    facts = twice() + [F("d-adj", "field", "Claim", kind_of="claim_adjustment_note", entries=("E44",), cp="ADJ-1",
                         value="EC-31"),
                       F("d-adj", "amount", "Repaid by claimant", kind_of="claim_adjustment_note", entries=("E44",),
                         cp="ADJ-1", value="86.40")]
    assert run(facts, B2)[0] == []


def test_a_payment_advice_naming_the_claim_is_not_a_repayment():
    facts = twice() + [F("d-pa", "field", "Claim", kind_of="payment_advice", entries=("E38",), cp="PA-1", value="EC-38"),
                       F("d-pa", "amount", "Amount", kind_of="payment_advice", entries=("E38",), cp="PA-1",
                         value="86.40")]
    assert len(run(facts, B2)[0]) == 1


def test_identity_needs_number_date_and_merchant():
    other_day = ("Corran Grill", "2025-04-18", "86.40")
    other_shop = ("Velvet Bistro", "2025-04-11", "86.40")
    for second in (other_day, other_shop):
        facts = claim("EC-31", "E31", "p-25", [MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
        facts += claim("EC-38", "E38", "p-25", [second]) + receipt("d-r2", ["E38"], *second, "R-5501")
        assert run(facts, B2)[0] == []
    facts = claim("EC-31", "E31", "p-25", [MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-21", [MEAL]) + receipt("d-r2", ["E38"], *MEAL, "R-5502")
    assert run(facts, B2)[0] == []


def test_one_unnumbered_receipt_document_on_two_claims_is_unresolved():
    facts = claim("EC-31", "E31", "p-25", [MEAL]) + claim("EC-40", "E40", "p-21", [MEAL])
    facts += receipt("d-r1", ["E31", "E40"], *MEAL, None)
    (m,) = run(facts, B2)[0]
    assert m.severity_components["unresolved"] and m.severity_hint <= 0.3


def test_two_identical_lines_of_one_claim_with_one_receipt_is_unresolved():
    facts = claim("EC-31", "E31", "p-25", [MEAL, MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    (m,) = run(facts, B2)[0]
    assert m.severity_components["unresolved"] and m.severity_components["conduct_only"] is True
    assert m.severity_hint <= 0.3


# --- B4: split orders ---------------------------------------------------------------------------

B4 = "split_orders_under_limit"


def split(goods=("KB-3", "KB-3", "KB-3"), days=("2025-06-02", "2025-06-04", "2025-06-06"), price="300.00",
          approver="p-23"):
    facts = []
    for k, (item, day) in enumerate(zip(goods, days)):
        line = ((item, "Bracket" if item == "KB-3" else "Seal kit", "6 each", price), ("FRT", "Freight", "1 lot", "5.00"))
        facts += order(f"PO-5{k}", f"E5{k}", requester="p-25", acceptor=None, lines=line, supplier="Harrow Gaskets Ltd",
                       day=day, approver=approver)
    for k in range(4):  # unrelated orders that also carry freight
        facts += order(f"PO-6{k}", f"E6{k}", requester="p-21", acceptor=None, supplier=f"Other Co {k}",
                       lines=(("QS-12", "Seal kit", "1 each", "80.00"), ("FRT", "Freight", "1 lot", "5.00")),
                       day=f"2025-0{k + 1}-10")
    return facts


def test_three_orders_each_under_the_buyer_limit_together_over_it():
    (m,) = run(split(), B4)[0]
    assert m.persons == ["p-25"] and "p-23" in m.context_persons
    assert m.severity_components["route"] == "judgement" and m.severity_hint <= 0.45
    assert m.person_components["p-25"]["benefit"] is False and m.person_components["p-25"]["knowledge"] is False
    assert set(m.entry_ids) == {"E50", "E51", "E52"}


def test_orders_for_different_goods_are_quiet():
    assert run(split(goods=("KB-3", "QS-12", "QS-11")), B4)[0] == []


def test_orders_with_an_extra_different_goods_line_are_not_the_same_goods():
    facts = split()
    facts.append(F("d-po-PO-51", "line", "Item", entries=("E51",), cp="PO-51", value="ZX-9", loc="lines 1 row 9",
                   details={"Item": "ZX-9", "Description": "Hinge", "Quantity": "1 each", "Unit price": "80.00"}))
    found = run(facts, B4)[0]
    assert all("PO-51" not in m.counterparties for m in found)


def test_one_order_signed_by_a_higher_authority_clears_the_split():
    facts = split()
    facts.append(F("d-po-PO-52", "approved_by", "Approved by", entries=("E52",), name=NAME["p-24"], pid="p-24",
                   cp="PO-52"))
    assert run(facts, B4)[0] == []


def test_orders_further_apart_than_the_window_are_quiet():
    assert run(split(days=("2025-06-02", "2025-06-12", "2025-06-22")), B4)[0] == []


def test_approver_whose_limit_covers_the_total_is_quiet():
    assert run(split(approver="p-24"), B4)[0] == []


def test_orders_that_stay_under_the_limit_together_are_quiet():
    assert run(split(price="200.00"), B4)[0] == []


def test_without_an_approval_on_the_orders_there_is_a_note_and_no_mismatch():
    found, report = run(split(approver=None), B4)
    assert found == []
    assert any("no approval" in n or "carry no approval" in n for n in report.notes.get(B4, []))


def test_delegation_to_the_approver_explains_it():
    delegations = [{"from": "Ilse M. Brand (p-24)", "to": "Wanda E. Crisp (p-23)", "valid_from": "2025-06-01",
                    "valid_to": "2025-06-30", "scope": "purchasing"}]
    (m,) = run(split(), B4, people=graph(delegations=delegations))[0]
    assert m.severity_hint <= 0.35


# --- B3: a count the movements do not support ---------------------------------------------------

B3 = "count_not_supported"


def count_sheet(ref, entry, day, rows, counter="p-26", site="North bay (BAY-3), 1 Mill Lane"):
    doc, e = f"d-sc-{ref}", (entry,)
    facts = [F(doc, "date", "Counted on", kind_of="stock_count_sheet", entries=e, cp=ref, value=day, day=day),
             F(doc, "field", "Site", kind_of="stock_count_sheet", entries=e, cp=ref, value=site),
             F(doc, "counted_by", "Counted by", kind_of="stock_count_sheet", entries=e, name=NAME[counter], pid=counter,
               cp=ref)]
    for i, (item, book, counted, cost) in enumerate(rows, 1):
        facts.append(F(doc, "line", "Item", kind_of="stock_count_sheet", entries=e, cp=ref, value=item,
                       loc=f"lines 1 row {i}", details={"Item": item, "Book quantity": str(book),
                                                         "Counted quantity": str(counted), "Unit cost": cost}))
    return facts


NORMAL = [(f"NB-{k}", 1000, 1000 + (k % 5) - 2, "10.00") for k in range(12)]  # small honest variances


def movements(rows, items=("KB-3",), further="no"):
    facts = [F("d-mv2", "field", "Filter", kind_of="stock_movements", entries=("E81",), cp="MV2",
               value="item=" + ",".join(items)),
             F("d-mv2", "field", "Further pages", kind_of="stock_movements", entries=("E81",), cp="MV2", value=further)]
    for i, (day, kind, site, item, qty, ref) in enumerate(rows):
        facts.append(F("d-mv2", "line", "Date", kind_of="stock_movements", entries=("E81",), cp="MV2", value=day,
                       day=day, loc=f"table 1 row {i}", details={"Date": day, "Movement": kind, "Site": site,
                                                                  "Item": item, "Quantity": str(qty), "Document": ref}))
    return facts


SPAN = [("2025-02-01", "receipt", "BAY-3", "KB-3", 40, "PO-41"), ("2025-05-20", "shipment", "BAY-3", "KB-3", 30, "SO-9")]


def inflated(extra=(), rows=SPAN, further="no"):
    return (count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "20.00")])
            + movements(rows, further=further) + list(extra))


def test_count_above_book_against_a_complete_listing_is_a_judgement_contradiction():
    (m,) = run(inflated(), B3)[0]
    assert m.severity_components["contradiction"] > 0 and m.severity_hint <= 0.45
    assert m.severity_components["route"] == "judgement"
    assert m.persons == [] and "p-26" in m.context_persons


def test_a_message_to_the_counter_gives_neither_candidate_nor_knowledge():
    told = said("p-27", "The count variance on KB-3 at BAY-3 looks far too high, please recount.", "E81",
                to="Petra N. Holm (p-26)")
    (m,) = run(inflated([told]), B3)[0]
    assert m.persons == [] and m.severity_components["knowledge"] is False


def test_counter_who_changed_the_adjustment_is_the_candidate_without_knowledge():
    change = F("d-ch", "changed_by", "Changed by", kind_of="entry_change_history", entries=("E81",), name=NAME["p-26"],
               pid="p-26", cp="E81", value="amount")
    (m,) = run(inflated([change]), B3)[0]
    assert m.persons == ["p-26"]
    assert m.person_components["p-26"]["knowledge"] is False and m.person_components["p-26"]["benefit"] is False


@pytest.mark.parametrize("recount_site, recount_day", [("North bay (BAY-3), 1 Mill Lane", "2025-04-20"),
                                                       ("BAY-3", "2025-04-20"), ("BAY-3", "2025-03-31")])
def test_recount_correcting_the_gain_is_quiet(recount_site, recount_day):
    recount = count_sheet("SC-2", "E82", recount_day, [("KB-3", 160, 101, "20.00")], site=recount_site)
    assert run(inflated(recount), B3)[0] == []


@pytest.mark.parametrize("extra", [
    [("2025-04-02", "receipt", "BAY-3", "KB-3", 60, "PO-77")],
    [("2025-03-29", "receipt", "BAY-3", "KB-3", 30, "PO-77"), ("2025-04-01", "receipt", "BAY-3", "KB-3", 30, "PO-78")],
    [("2025-03-31", "transfer in", "BAY-3", "KB-3", 60, "TR-5")],
])
def test_inbound_movements_around_the_count_explain_it(extra):
    assert run(inflated(rows=SPAN + extra), B3)[0] == []


def test_listing_with_further_pages_is_unresolved():
    (m,) = run(inflated(further="yes - ask for page 2"), B3)[0]
    assert m.severity_components["unresolved"] and m.severity_components["contradiction"] == 0


def test_unit_conversion_message_makes_it_unresolved():
    note = said("p-26", "The KB-3 count was taken in boxes of 12 and converted to units.", "E81", to="Gideon F. Ash (p-27)")
    (m,) = run(inflated([note]), B3)[0]
    assert m.severity_components["unresolved"]


def test_without_a_movement_listing_it_is_unresolved():
    facts = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "20.00")])
    (m,) = run(facts, B3)[0]
    assert m.severity_components["unresolved"]
    assert m.severity_components["conduct_only"] is True and m.severity_hint <= 0.3


def test_a_gain_below_the_spread_or_the_value_floor_is_quiet():
    small = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 1000, 1003, "20.00")]) + movements(SPAN)
    assert run(small, B3)[0] == []
    cheap = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "1.00")]) + movements(SPAN)
    assert run(cheap, B3)[0] == []
    spread = [(f"NB-{k}", 1000, 1000 + 40 * (k % 6), "10.00") for k in range(12)]  # gains up to 20% are normal here
    wide = count_sheet("SC-1", "E81", "2025-03-31", spread + [("KB-3", 100, 107, "20.00")]) + movements(SPAN)
    assert run(wide, B3)[0] == []


def test_judgement_checks_never_carry_benefit_or_knowledge(item_master):
    facts = twice() + split() + inflated() + priced_chain() + priced_chain(**PEER)
    report = run_crosschecks_report(facts, item_master, graph())
    for m in report.mismatches:
        if m.severity_components.get("route") == "judgement":
            assert not any(v.get("benefit") or v.get("knowledge") for v in m.person_components.values()), m.check
            assert m.severity_hint <= 0.45
