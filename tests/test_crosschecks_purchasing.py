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

B5 = "self_accepted_tied_supplier"


def worked_example(tie=True, stores_none=True, disclosure=None):
    facts = order("PO-71", "E71") + order("PO-72", "E72", day="2025-04-02")
    facts.append(said("p-21", "I signed the receipts myself, delivered direct to the line.", "E71"))
    if stores_none:
        facts.append(said("p-22", "No delivery from Quillon Seals Co has been booked through stores this month.", "E71",
                          day="2025-03-09", to="Tamsin O. Vell (p-21)"))
    if tie:
        facts += registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    return facts


def test_worked_example_with_household_tie_is_contradiction_benefit_and_knowledge():
    found, _ = run(worked_example(), B5)
    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-21"]
    assert m.person_components["p-21"]["benefit"] is True
    assert m.person_components["p-21"]["knowledge"] is True
    assert m.severity_components["contradiction"] > 0
    assert m.severity_hint >= 0.8
    assert "p-22" in m.context_persons and "p-22" not in m.persons
    assert set(m.entry_ids) == {"E71", "E72"}
    assert "Bram K. Vell" in m.description and "spouse" in m.description


def test_worked_example_without_tie_is_conduct_only_and_capped():
    found, _ = run(worked_example(tie=False), B5)
    m = found[0]
    assert m.severity_components["conduct_only"] is True
    assert m.person_components["p-21"]["benefit"] is False
    assert m.severity_hint <= 0.45


def test_tie_without_positive_stores_record_has_benefit_but_no_contradiction():
    found, _ = run(worked_example(stores_none=False), B5)
    m = found[0]
    assert m.severity_components["contradiction"] == 0
    assert m.person_components["p-21"]["benefit"] is True
    assert m.severity_hint <= 0.60


def test_owner_is_the_person_themselves():
    facts = order("PO-71", "E71") + [said("p-21", "I signed the receipts myself.", "E71")]
    facts += registry("Quillon Seals Co", "Tamsin O. Vell", owner_pid="p-21")
    m = run(facts, B5)[0][0]
    assert m.person_components["p-21"]["benefit"] is True


def test_supplier_registered_at_the_persons_home():
    facts = order("PO-71", "E71") + [said("p-21", "I signed the receipts myself.", "E71")]
    facts += registry("Quillon Seals Co", "Bram K. Vell", address="4 Orchard Way; Lowmarsh")
    facts.append(F("d-pf-p-21", "address", "Home address", kind_of="personnel_file", entries=("E99",),
                   pid="p-21", name=NAME["p-21"], cp="p-21", value="4 Orchard Way; Lowmarsh"))
    m = run(facts, B5)[0][0]
    assert m.person_components["p-21"]["benefit"] is True
    assert "home address" in m.description


def test_timely_disclosure_explains_the_tie():
    disclosures = [{"employee": "Tamsin O. Vell (p-21)", "supplier": "Quillon Seals Co", "supplier_id": "supplier-901",
                    "filed_on": "2024-01-10"}]
    found, _ = run(worked_example(), B5, people=graph(disclosures=disclosures))
    m = found[0]
    assert m.severity_hint <= 0.35
    assert m.person_components["p-21"]["benefit"] is False


def test_logged_receipt_at_a_one_person_site_is_quiet():
    facts = order("PO-71", "E71", logged="p-21") + [said("p-21", "I signed the receipts myself.", "E71")]
    facts += registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    assert run(facts, B5)[0] == []


def test_requester_acceptor_without_own_statement_is_left_to_the_older_check():
    facts = order("PO-71", "E71") + registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    assert run(facts, B5)[0] == []


def test_different_acceptor_is_quiet():
    facts = order("PO-71", "E71", acceptor="p-26") + [said("p-21", "I signed the receipts myself.", "E71")]
    assert run(facts, B5)[0] == []


def test_stores_statement_that_it_has_since_been_booked_is_not_a_contradiction():
    facts = worked_example(stores_none=False)
    facts.append(said("p-22", "No delivery from Quillon Seals Co was booked through stores at first; it has since "
                              "been booked.", "E71", to="Tamsin O. Vell (p-21)"))
    m = run(facts, B5)[0][0]
    assert m.severity_components["contradiction"] == 0


def test_movement_listing_without_the_orders_receipt_is_the_contradiction():
    facts = worked_example(stores_none=False)
    mv = "d-mv"
    facts.append(F(mv, "field", "Filter", kind_of="stock_movements", entries=("E71",), cp="MV", value="item=QS-11"))
    for i, (d, ref) in enumerate((("2025-02-01", "PO-60"), ("2025-05-01", "PO-90"))):
        facts.append(F(mv, "line", "Date", kind_of="stock_movements", entries=("E71",), cp="MV", value=d, day=d,
                       loc=f"table 1 row {i}", details={"Date": d, "Movement": "receipt", "Site": "SITE-A",
                                                         "Item": "QS-11", "Quantity": "5", "Document": ref}))
    m = run(facts, B5)[0][0]
    assert m.severity_components["contradiction"] > 0


# --- B1: invoice price above standard -------------------------------------------------------------

B1 = "invoice_price_above_standard"


def priced_chain(n=3, price="24.00", requester="p-21", item="QS-11", supplier="Quillon Seals Co", start=70,
                 month=3):
    facts = []
    for k in range(n):
        ref, entry = f"PO-{start + k}", f"E{start + k}"
        line = ((item, "Seal ring", "6 each", price),)
        facts += order(ref, entry, requester=requester, acceptor=None, lines=line, supplier=supplier,
                       day=f"2025-0{month + k}-03")
        facts += invoice(ref, entry, f"INV-{start + k}", lines=line, supplier=supplier, day=f"2025-0{month + k}-05")
    return facts


def test_repeated_prices_above_standard_for_one_requester_is_a_contradiction(item_master):
    facts = priced_chain() + priced_chain(1, price="20.00", requester="p-25", start=90)  # a peer at standard
    found, _ = run(facts, B1, db=item_master)
    strong = [m for m in found if m.persons]
    assert len(strong) == 1
    m = strong[0]
    assert m.persons == ["p-21"]
    assert m.severity_components["contradiction"] > 0
    assert m.person_components["p-21"]["benefit"] is False  # no tie: route B
    assert set(m.entry_ids) == {"E70", "E71", "E72"}
    assert "+20.0%" in m.description


def test_tie_to_the_supplier_gives_benefit(item_master):
    facts = priced_chain() + registry("Quillon Seals Co", "Bram K. Vell") + [household("p-21", "Bram K. Vell")]
    m = [m for m in run(facts, B1, db=item_master)[0] if m.persons][0]
    assert m.person_components["p-21"]["benefit"] is True


def test_a_single_high_price_is_context_only(item_master):
    found, _ = run(priced_chain(1), B1, db=item_master)
    assert len(found) == 1
    assert found[0].persons == []
    assert "p-21" in found[0].context_persons
    assert found[0].severity_hint <= 0.2


def test_genuine_price_increase_across_all_suppliers_is_quiet(item_master):
    facts = priced_chain() + priced_chain(2, requester="p-25", supplier="Harrow Gaskets Ltd", start=90)
    facts += priced_chain(2, requester="p-23", start=95)
    assert run(facts, B1, db=item_master)[0] == []


def test_a_held_price_list_covering_the_price_is_quiet(item_master):
    facts = priced_chain()
    facts.append(F("d-sc", "line", "Item", kind_of="supplier_contract_file", entries=("E97",), cp="SC-1",
                   value="QS-11", details={"Item": "QS-11", "Description": "Seal ring", "Unit price": "24.00"}))
    assert run(facts, B1, db=item_master)[0] == []


def test_below_the_materiality_floor_is_quiet(item_master):
    assert run(priced_chain(price="20.80"), B1, db=item_master)[0] == []  # 4%
    facts = []
    for k in range(3):  # 25% but 1 unit: 5.00 on the line
        line = (("KB-3", "Bracket", "1 each", "18.75"),)
        facts += order(f"PO-8{k}", f"E8{k}", acceptor=None, lines=line) + invoice(f"PO-8{k}", f"E8{k}", f"INV-8{k}",
                                                                                   lines=line)
    assert run(facts, B1, db=item_master)[0] == []


def test_without_item_master_the_suppliers_earlier_price_is_the_reference():
    facts = priced_chain(1, price="20.00", requester="p-25", start=60, month=1) + priced_chain(start=70)
    found, report = run(facts, B1)
    strong = [m for m in found if m.persons]
    assert len(strong) == 1 and strong[0].persons == ["p-21"]
    assert "earlier price" in strong[0].description
    assert any("no item master" in n for n in report.notes.get(B1, []))


def test_copies_of_one_invoice_count_once(item_master):
    facts = priced_chain(2)
    copy = [f.model_copy(update={"document_id": "d-copy"}) for f in invoice("PO-71", "E71", "INV-71")]
    found, _ = run(facts + copy, B1, db=item_master)
    assert all(not m.persons for m in found)


# --- B2: one receipt claimed twice ----------------------------------------------------------------

B2 = "receipt_claimed_twice"


def claim(ref, entry, pid, lines, *, submitted="2025-05-02", approver="p-24"):
    doc, e = f"d-cl-{ref}", (entry,)
    facts = [F(doc, "claimed_by", "Claimant", kind_of="claim_form", entries=e, name=NAME[pid], pid=pid, cp=ref),
             F(doc, "date", "Submitted on", kind_of="claim_form", entries=e, cp=ref, value=submitted, day=submitted),
             F(doc, "approved_by", "Approved by", kind_of="claim_form", entries=e, name=NAME[approver], pid=approver,
               cp=ref)]
    for i, (merchant, day, amount) in enumerate(lines, 1):
        facts.append(F(doc, "amount", "Claimed", kind_of="claim_form", entries=e, name=NAME[pid], pid=pid, cp=merchant,
                       value=amount, day=day, loc=f"lines 1 row {i} col Claimed",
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


def test_same_receipt_number_on_two_claims_of_one_person():
    facts = claim("EC-31", "E31", "p-25", [MEAL], submitted="2025-04-15") + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-25", [MEAL], submitted="2025-05-20") + receipt("d-r2", ["E38"], *MEAL, "R-5501")
    found, _ = run(facts, B2)
    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-25"]
    assert m.person_components["p-25"]["benefit"] is True
    assert m.severity_components["contradiction"] > 0
    assert m.entry_ids == ["E38"] and "E31" in m.context_entry_ids
    assert "p-24" in m.context_persons


def test_one_receipt_document_on_claims_of_two_people_names_the_later_claimant():
    facts = claim("EC-31", "E31", "p-25", [MEAL], submitted="2025-04-15")
    facts += claim("EC-40", "E40", "p-21", [MEAL], submitted="2025-04-30")
    facts += receipt("d-r1", ["E31", "E40"], *MEAL, None)
    m = run(facts, B2)[0][0]
    assert m.persons == ["p-21"]
    assert "p-25" in m.context_persons


def test_two_meals_at_the_same_merchant_and_amount_on_different_dates_are_quiet():
    other = ("Corran Grill", "2025-04-18", "86.40")
    facts = claim("EC-31", "E31", "p-25", [MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-25", [other]) + receipt("d-r2", ["E38"], *other, "R-5502")
    assert run(facts, B2)[0] == []


def test_same_merchant_date_and_amount_with_different_receipt_numbers_is_quiet():
    facts = claim("EC-31", "E31", "p-25", [MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-21", [MEAL]) + receipt("d-r2", ["E38"], *MEAL, "R-5502")
    assert run(facts, B2)[0] == []


def test_repaid_second_claim_is_explained():
    facts = claim("EC-31", "E31", "p-25", [MEAL], submitted="2025-04-15") + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    facts += claim("EC-38", "E38", "p-25", [MEAL], submitted="2025-05-20") + receipt("d-r2", ["E38"], *MEAL, "R-5501")
    facts += [F("d-adj", "field", "Claim", kind_of="claim_adjustment_note", entries=("E44",), cp="ADJ-1", value="EC-38"),
              F("d-adj", "amount", "Repaid", kind_of="claim_adjustment_note", entries=("E44",), cp="ADJ-1",
                value="86.40")]
    m = run(facts, B2)[0][0]
    assert m.severity_hint <= 0.35
    assert m.person_components["p-25"]["benefit"] is False


def test_two_identical_lines_of_one_claim_with_one_receipt_is_unresolved():
    facts = claim("EC-31", "E31", "p-25", [MEAL, MEAL]) + receipt("d-r1", ["E31"], *MEAL, "R-5501")
    m = run(facts, B2)[0][0]
    assert m.severity_components["unresolved"]
    assert m.severity_components["conduct_only"] is True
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
    found, _ = run(split(), B4)
    assert len(found) == 1
    m = found[0]
    assert m.persons == ["p-25"]
    assert "p-23" in m.context_persons
    assert m.severity_components["conduct_only"] is True
    assert m.severity_hint <= 0.45
    assert m.person_components["p-25"]["benefit"] is False
    assert set(m.entry_ids) == {"E50", "E51", "E52"}


def test_orders_for_different_goods_are_quiet():
    assert run(split(goods=("KB-3", "QS-12", "QS-11")), B4)[0] == []


def test_orders_further_apart_than_the_window_are_quiet():
    assert run(split(days=("2025-06-02", "2025-06-12", "2025-06-22")), B4)[0] == []


def test_approver_whose_limit_covers_the_total_is_quiet():
    assert run(split(approver="p-24"), B4)[0] == []


def test_orders_that_stay_under_the_limit_together_are_quiet():
    assert run(split(price="200.00"), B4)[0] == []


def test_delegation_to_the_approver_explains_it():
    delegations = [{"from": "Ilse M. Brand (p-24)", "to": "Wanda E. Crisp (p-23)", "valid_from": "2025-06-01",
                    "valid_to": "2025-06-30", "scope": "purchasing"}]
    m = run(split(), B4, people=graph(delegations=delegations))[0][0]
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


def movements(rows, items=("KB-3",)):
    facts = [F("d-mv2", "field", "Filter", kind_of="stock_movements", entries=("E81",), cp="MV2",
               value="item=" + ",".join(items))]
    for i, (day, kind, site, item, qty, ref) in enumerate(rows):
        facts.append(F("d-mv2", "line", "Date", kind_of="stock_movements", entries=("E81",), cp="MV2", value=day,
                       day=day, loc=f"table 1 row {i}", details={"Date": day, "Movement": kind, "Site": site,
                                                                  "Item": item, "Quantity": str(qty), "Document": ref}))
    return facts


SPAN = [("2025-02-01", "receipt", "BAY-3", "KB-3", 40, "PO-41"), ("2025-05-20", "shipment", "BAY-3", "KB-3", 30, "SO-9")]


def inflated(extra=()):
    return count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "20.00")]) + movements(SPAN) + list(extra)


def test_count_above_book_without_receipts_is_a_contradiction_without_candidate():
    found, _ = run(inflated(), B3)
    assert len(found) == 1
    m = found[0]
    assert m.severity_components["contradiction"] > 0
    assert m.persons == [] and "p-26" in m.context_persons


def test_counter_told_about_the_variance_is_the_candidate():
    told = said("p-27", "The count variance on KB-3 at BAY-3 looks far too high, please recount.", "E81",
                to="Petra N. Holm (p-26)")
    m = run(inflated([told]), B3)[0][0]
    assert m.persons == ["p-26"]
    assert m.person_components["p-26"]["knowledge"] is True
    assert m.person_components["p-26"]["benefit"] is False


def test_later_recount_correcting_the_gain_is_quiet():
    recount = count_sheet("SC-2", "E82", "2025-04-20", [("KB-3", 160, 101, "20.00")])
    assert run(inflated(recount), B3)[0] == []


def test_receipt_booked_just_after_the_count_explains_it():
    late = movements(SPAN + [("2025-04-02", "receipt", "BAY-3", "KB-3", 60, "PO-77")])
    facts = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "20.00")]) + late
    assert run(facts, B3)[0] == []


def test_without_a_movement_listing_it_is_unresolved():
    facts = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 100, 160, "20.00")])
    m = run(facts, B3)[0][0]
    assert m.severity_components["unresolved"]
    assert m.severity_components["conduct_only"] is True and m.severity_hint <= 0.3


def test_a_gain_inside_the_normal_count_spread_is_quiet():
    facts = count_sheet("SC-1", "E81", "2025-03-31", NORMAL + [("KB-3", 1000, 1003, "20.00")]) + movements(SPAN)
    assert run(facts, B3)[0] == []
