"""Task 48: cross-checks for journal-only statement schemes (auditclue/crosschecks/journals.py), stock written off as
scrapped that left on a delivery note (stock.py), the count raised in the change log (purchasing.py) and a round trip
that comes back less a kept share (leads/self_funded_customer.py). Invented names and numbers only."""

import itertools
from datetime import date, timedelta

import pytest

import minicase
import statement_case as sc
from auditclue.crosschecks import run_crosschecks_report
from auditclue.facts import Fact
from auditclue.people import PeopleGraph
from minicase import _q

_n = itertools.count()
JOURNAL_CHECKS = ("capitalised_by_journal", "reserve_released_without_exposure", "topside_without_support")
STOCK = "scrapped_stock_issued_out"
# Person ID, employee no, name, title, department, manager: the accountants report to the controller, the controller
# to the finance director
STAFF = [
    ("p-210", "9110", "Ned G. Ledger", "Accountant", "Finance", "p-230"),
    ("p-211", "9111", "Ola H. Ledger", "Accountant", "Finance", "p-230"),
    ("p-212", "9112", "Pia I. Count", "Stores clerk", "Operations", "p-214"),
    ("p-213", "9113", "Rex J. Count", "Stores clerk", "Operations", "p-214"),
    ("p-214", "9114", "Tor L. Yard", "Operations manager", "Operations", "p-220"),
    ("p-220", "9120", "Sam K. Chief", "Finance director", "Finance", ""),
    ("p-230", "9130", "Uma M. Close", "Financial controller", "Finance", "p-220"),
]
NAME = {pid: name for pid, _, name, *_ in STAFF}


def F(doc, doc_kind, kind, label=None, *, entries=(), value=None, day=None, pid=None, cp=None, details=None,
      quote=None):
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=NAME.get(pid) if pid else None, person_id=pid, resolution="id" if pid else None,
                counterparty=cp, value=value, date=day, quote=quote if quote is not None else f"{label}: {value}",
                locator=f"loc {next(_n)}", details=details or {})


def voucher(entry, day, lines, *, preparer, approver=None, reason="", purpose="", reverses=None):
    doc = f"jv-{entry}"
    e = [entry]
    out = [F(doc, "journal_voucher", "field", "Voucher", entries=e, value=f"JV-{entry[-5:]}"),
           F(doc, "journal_voucher", "date", "Posting date", entries=e, value=day, day=day),
           F(doc, "journal_voucher", "field", "Journal entry", entries=e, value=entry),
           F(doc, "journal_voucher", "prepared_by", "Prepared by", entries=e, pid=preparer)]
    if approver:
        out.append(F(doc, "journal_voucher", "approved_by", "Approved by", entries=e, pid=approver))
    if reason:
        out.append(F(doc, "journal_voucher", "field", "Reason", entries=e, value=reason))
    if purpose:
        out.append(F(doc, "journal_voucher", "field", "Purpose", entries=e, value=purpose))
    if reverses:
        out.append(F(doc, "journal_voucher", "field", "Reverses entry", entries=e, value=reverses))
    for account, dr, cr in lines:
        out.append(F(doc, "journal_voucher", "line", "Account", entries=e, value=sc.ACC[account],
                     details={"Account": sc.ACC[account], "Debit": f"{dr:.2f}" if dr else "",
                              "Credit": f"{cr:.2f}" if cr else ""}))
    return out


def message(entry, sender, to, at, body):
    doc = f"corr-{entry}"
    return [F(doc, "entry_correspondence", "field", "Mail archive search", entries=[entry], value=entry),
            F(doc, "entry_correspondence", "sent_message", "From", entries=[entry], pid=sender,
              cp=f"{NAME[to]} ({to})", value="Quarter close", quote=body,
              details={"Subject": "Quarter close", "At": at, "From": f"{NAME[sender]} ({sender})",
                       "To": f"{NAME[to]} ({to})"})]


def scenario():
    book = sc.Book(date(2025, 1, 1))
    book.opening()
    book.background_costs()
    e = {}
    J = lambda d, lines, prep, appr="p-230": book.multi(d, "General", "JV", "Manual journal", lines,  # noqa: E731
                                                       preparer=prep, approver=appr)
    # capitalisation: running costs moved to plant on an instruction; twins with a capital approval, a correction,
    # an instruction written after the posting
    e["cap"] = J(date(2025, 4, 18), [("equip", 150000.0, 0), ("upkeep", 0, 150000.0)], "p-210", "p-220")
    e["cap_approved"] = J(date(2025, 5, 12), [("equip", 64000.0, 0), ("upkeep", 0, 64000.0)], "p-211")
    e["cap_correction"] = J(date(2025, 5, 14), [("equip", 18000.0, 0), ("upkeep", 0, 18000.0)], "p-211")
    e["cap_late"] = J(date(2025, 8, 11), [("equip", 90000.0, 0), ("upkeep", 0, 90000.0)], "p-211", "p-220")
    # a reserve built by journals and released into income at quarter ends; twins: a routine accrual reversed the next
    # day, a release whose exposure document is held
    e["build1"] = J(date(2025, 3, 31), [("interest", 80000.0, 0), ("accr", 0, 80000.0)], "p-211", "p-220")
    e["build2"] = J(date(2025, 6, 30), [("interest", 60000.0, 0), ("accr", 0, 60000.0)], "p-211", "p-220")
    e["release"] = J(date(2025, 9, 30), [("accr", 70000.0, 0), ("interest", 0, 70000.0)], "p-211", "p-220")
    e["routine"] = J(date(2025, 11, 30), [("interest", 6123.45, 0), ("accr", 0, 6123.45)], "p-211")
    e["routine_rev"] = J(date(2025, 12, 30), [("accr", 6123.45, 0), ("interest", 0, 6123.45)], "p-211")
    e["release_doc"] = J(date(2025, 12, 31), [("accr", 30000.0, 0), ("interest", 0, 30000.0)], "p-211", "p-220")
    # topside: a round credit to bad debts far above their routine, self-approved, just after a quarter end; twins
    # approved independently, and not round
    for k in range(10):
        book.multi(date(2025, 1, 20) + timedelta(days=30 * k), "General", f"BD-{k}", "Debts written off",
                   [("baddebt", 2000.0 + 37 * k, 0), ("ar", 0, 2000.0 + 37 * k)], preparer="p-210", approver="p-230")
    e["topside"] = J(date(2025, 7, 3), [("ar", 250000.0, 0), ("baddebt", 0, 250000.0)], "p-210", "p-210")
    e["topside_indep"] = J(date(2025, 10, 2), [("ar", 240000.0, 0), ("baddebt", 0, 240000.0)], "p-210", "p-230")
    e["topside_odd"] = J(date(2025, 4, 3), [("ar", 247318.55, 0), ("baddebt", 0, 247318.55)], "p-210", "p-210")
    # write-offs: goods "scrapped" that the listing shows issued on a delivery note to the clerk's home; twin: a
    # scrapping recorded as such
    e["wo"] = J(date(2025, 3, 28), [("loss", 18400.0, 0), ("stock", 0, 18400.0)], "p-212", "p-212")
    e["wo_scrap"] = J(date(2025, 8, 29), [("loss", 6900.0, 0), ("stock", 0, 6900.0)], "p-213", "p-230")
    return book, e


def facts_for(e):
    out = []
    out += voucher(e["cap"], "2025-04-18", [("equip", 150000.0, 0), ("upkeep", 0, 150000.0)], preparer="p-210",
                   approver="p-220", reason="per director instruction")
    out += message(e["cap"], "p-220", "p-210", "2025-04-16T18:40",
                   "Book 150,000.00 of upkeep to plant before the results go out.")
    out += voucher(e["cap_approved"], "2025-05-12", [("equip", 64000.0, 0), ("upkeep", 0, 64000.0)],
                   preparer="p-211", approver="p-230")
    out.append(F("capex-1", "capital_approval", "field", "Capital approval", entries=[e["cap_approved"]],
                 value="CAPEX-2025-07 line refit"))
    out += voucher(e["cap_correction"], "2025-05-14", [("equip", 18000.0, 0), ("upkeep", 0, 18000.0)],
                   preparer="p-211", approver="p-230", reverses="JE-00042")
    out += voucher(e["cap_late"], "2025-08-11", [("equip", 90000.0, 0), ("upkeep", 0, 90000.0)], preparer="p-211",
                   approver="p-220")
    out += message(e["cap_late"], "p-220", "p-211", "2025-08-20T10:00", "Book 90,000.00 of upkeep to plant.")
    for key, day, amt in (("build1", "2025-03-31", 80000.0), ("build2", "2025-06-30", 60000.0)):
        out += voucher(e[key], day, [("interest", amt, 0), ("accr", 0, amt)], preparer="p-211", approver="p-220",
                       reason="general contingency")
    out += voucher(e["release"], "2025-09-30", [("accr", 70000.0, 0), ("interest", 0, 70000.0)], preparer="p-211",
                   approver="p-220", reason="no longer required")
    out += message(e["release"], "p-220", "p-211", "2025-09-30T16:45",
                   "Release 70,000.00 from the reserve so the quarter meets the plan.")
    out += voucher(e["routine_rev"], "2025-12-30", [("accr", 6123.45, 0), ("interest", 0, 6123.45)],
                   preparer="p-211", approver="p-230")
    out += voucher(e["release_doc"], "2025-12-31", [("accr", 30000.0, 0), ("interest", 0, 30000.0)],
                   preparer="p-211", approver="p-220", reason="claim withdrawn")
    out.append(F("letter-1", "settlement_letter", "field", "Claim", entries=[e["release_doc"]],
                 value="Claim CL-88 withdrawn by the claimant"))
    for key, day, amt, appr in (("topside", "2025-07-03", 250000.0, "p-210"), ("topside_indep", "2025-10-02", 240000.0,
                                                                                "p-230"),
                                ("topside_odd", "2025-04-03", 247318.55, "p-210")):
        out += voucher(e[key], day, [("ar", amt, 0), ("baddebt", 0, amt)], preparer="p-210", approver=appr,
                       reason="per review")
    out += voucher(e["wo"], "2025-03-28", [("loss", 18400.0, 0), ("stock", 0, 18400.0)], preparer="p-212",
                   approver="p-212", reason="water damage, scrapped")
    out += [F("dn-w1", "delivery_note", "field", "No.", entries=[e["wo"]], value="DN-W1"),
            F("dn-w1", "delivery_note", "date", "Shipped on", entries=[e["wo"]], value="2025-03-27", day="2025-03-27"),
            F("dn-w1", "delivery_note", "address", "Deliver to address", entries=[e["wo"]], value="12 Elm Row; Fenby"),
            F("dn-w1", "delivery_note", "released_by", "Released by", entries=[e["wo"]], pid="p-212"),
            F("pf-212", "personnel_file", "address", "Home address", entries=["JE-PAY"], pid="p-212",
              value="12 Elm Row; Fenby")]
    out += voucher(e["wo_scrap"], "2025-08-29", [("loss", 6900.0, 0), ("stock", 0, 6900.0)], preparer="p-213",
                   approver="p-230", reason="obsolete, scrapped per count")
    rows = [("2025-03-27", "issue", "MS-2", "60", "DN-W1", e["wo"]), ("2025-08-29", "scrap", "MS-6", "300", "SC-8",
                                                                       e["wo_scrap"]),
            ("2025-02-05", "receipt", "MS-2", "25", "PO-5011", "-")]
    for i, (day, kind, item, qty, ref, entry) in enumerate(rows):
        out.append(F("mv-1", "stock_movements", "line", "Date", entries=[e["wo"], e["wo_scrap"]], value=day, day=day,
                     details={"Date": day, "Movement": kind, "Site": "WH-1", "Item": item, "Quantity": qty,
                              "Document": ref, "Journal entry": entry}))
    return out


def setup_sql():
    sql = sc.setup_sql()
    sql.append("TRUNCATE TABLE staff")
    sql.append("INSERT INTO staff (person_id, employee_no, name, title, department, manager) VALUES "
               + ", ".join("(" + ", ".join(_q(v) for v in row) + ")" for row in STAFF))
    return sql


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    book, e = scenario()
    facts = facts_for(e)
    with minicase.session(tmp_path_factory, *(setup_sql() + book.sql())) as db:
        people = PeopleGraph.load(db)
        run = run_crosschecks_report(facts, db, people)
        again = run_crosschecks_report(facts, db, people)
    return run, again, e


def of(run, check):
    return [m for m in run.mismatches if m.check == check]


def entries(run, check):
    return {x for m in of(run, check) for x in m.entry_ids}


def test_the_checks_run(result):
    run, _, _ = result
    for check in (*JOURNAL_CHECKS, STOCK):
        assert check in run.ran, run.skipped.get(check)


def test_costs_moved_to_plant_on_an_instruction(result):
    run, _, e = result
    (m,) = [m for m in of(run, "capitalised_by_journal") if e["cap"] in m.entry_ids]
    assert m.person_roles["p-210"] == ["prepared the journal"]
    assert m.person_roles["p-220"] == ["instructed it in writing"]
    assert m.severity_components["contradiction"] == 0.5 and m.severity_components["route"] == "statement"
    assert not m.severity_components["benefit"] and not m.severity_components["knowledge"]
    assert "jv-" + e["cap"] not in m.document_ids  # the voucher stays the document of the approver's own act
    assert f"corr-{e['cap']}" in m.document_ids


def test_capital_approval_and_correction_are_honest_twins(result):
    run, _, e = result
    assert e["cap_approved"] not in entries(run, "capitalised_by_journal")
    assert e["cap_correction"] not in entries(run, "capitalised_by_journal")


def test_an_instruction_written_after_the_posting_names_no_instructor(result):
    run, _, e = result
    (m,) = [m for m in of(run, "capitalised_by_journal") if e["cap_late"] in m.entry_ids]
    assert set(m.persons) == {"p-211"} and m.severity_components["contradiction"] == 0.4


def test_reserve_released_into_income_without_exposure(result):
    run, _, e = result
    (m,) = of(run, "reserve_released_without_exposure")
    assert m.entry_ids == [e["release"]]
    assert set(m.persons) == {"p-211", "p-220"}
    assert e["build1"] in m.description and e["build2"] in m.description


def test_routine_reversal_and_documented_exposure_are_honest_twins(result):
    run, _, e = result
    flagged = entries(run, "reserve_released_without_exposure") | entries(run, "topside_without_support")
    assert e["routine_rev"] not in flagged and e["release_doc"] not in flagged


def test_round_self_approved_topside_at_the_quarter_end(result):
    run, _, e = result
    flagged = entries(run, "topside_without_support")
    assert e["topside"] in flagged
    assert e["topside_indep"] not in flagged  # approved by someone independent
    assert e["topside_odd"] not in flagged  # not a round amount
    (m,) = of(run, "topside_without_support")
    assert m.persons == ["p-210"] and "approved by its own preparer" in m.description


def test_scrapped_stock_issued_to_the_clerks_home(result):
    run, _, e = result
    (m,) = of(run, STOCK)
    assert m.entry_ids == [e["wo"]]
    assert m.persons == ["p-212"] and "released the goods" in m.person_roles["p-212"]
    assert m.severity_components["route"] == "judgement"
    assert not any(v["benefit"] or v["knowledge"] for v in m.person_components.values())
    assert "home address of Pia I. Count" in m.description
    assert "water damage, scrapped" in m.description and "pf-212" in m.document_ids


def test_a_recorded_scrapping_is_an_honest_twin(result):
    run, _, e = result
    assert e["wo_scrap"] not in entries(run, STOCK)


def test_deterministic(result):
    run, again, _ = result
    assert [m.model_dump() for m in run.mismatches] == [m.model_dump() for m in again.mismatches]


# --- count raised in the change log (purchasing.count_not_supported) ------------------------------------------------


def test_the_person_who_raised_the_count_is_the_candidate_not_the_counter():
    from test_crosschecks_purchasing import NAME as PNAME, F as PF, inflated, run as prun

    def change(old, new):
        return PF("d-ch", "changed_by", "Changed by", kind_of="entry_change_history", entries=("E81",),
                  name=PNAME["p-25"], pid="p-25", cp="SC-1", value="counted_quantity KB-3",
                  details={"Changed at": "2025-04-03T19:12", "Changed by": f"{PNAME['p-25']} (p-25)", "Record": "SC-1",
                           "Field": "counted_quantity KB-3", "Old value": old, "New value": new})

    (m,) = prun(inflated([change("100", "160")]), "count_not_supported")[0]
    assert m.persons == ["p-25"] and m.person_roles["p-25"] == ["raised the counted quantity"]
    assert "p-26" in m.context_persons and "p-25" not in m.context_persons
    assert "raising the counted quantity (100 -> 160)" in m.description
    (twin,) = prun(inflated([change("170", "160")]), "count_not_supported")[0]  # lowered it: not the raiser
    assert twin.persons == []


# --- a round trip that comes back less a kept share (leads.self_funded_customer) -------------------------------------


def _round_trip_book(share: float):
    book = sc.Book(date(2025, 1, 1))
    book.opening()
    book.background_costs()
    book.background_sales(["Tamber Rigs Co", "Ulvane Drilling Ltd"], ["9101", "9102"], per_week=1)
    for k, (d, amount) in enumerate([(date(2025, 3, 10), 240000.0), (date(2025, 6, 9), 310000.0),
                                     (date(2025, 9, 8), 275000.0)]):
        paid = round(amount / share, 2)
        book.multi(d, "Purchases", f"SI-R{k}", f"Farrow Holdings Inc inv SI-R{k}", [("upkeep", paid, 0), ("ap", 0, paid)],
                   preparer="p-211")
        book.multi(d + timedelta(days=2), "Payments", f"PAY-R{k}", f"AP pymt - Farrow Holdings Inc inv SI-R{k}",
                   [("ap", paid, 0), ("cash", 0, paid)], preparer="p-211")
        inv = book.sale(d + timedelta(days=3), "Yelland Ores Co", "9103", amount)
        book.multi(d + timedelta(days=8), "Receipts", f"RC-R{k}", f"Receipt - Yelland Ores Co {inv}",
                   [("cash", amount, 0), ("ar", 0, amount)])
    return book


@pytest.mark.parametrize("share, fires", [(1 / 1.04, True), (None, False)])
def test_round_trip_returning_the_same_share(tmp_path_factory, share, fires):
    from auditclue.leads import self_funded_customer as sfc

    if share is None:  # honest twin: a customer who also pays what it owes, in amounts unrelated to the payments
        book = sc.Book(date(2025, 1, 1))
        book.opening()
        book.background_costs()
        book.background_sales(["Tamber Rigs Co", "Yelland Ores Co"], ["9101", "9103"], per_week=1)
    else:
        book = _round_trip_book(share)
    with minicase.session(tmp_path_factory, *(setup_sql() + book.sql())) as db:
        leads, _ = sfc.find(db, PeopleGraph.load(db))
    margin = [lead for lead in leads if "returned_share" in lead.tags]
    if fires:
        (lead,) = margin
        assert lead.counterparties[0].startswith("Yelland Ores Co") and "96.2%" in lead.summary
        assert len(lead.entry_ids) == 6
    else:
        assert margin == []


# --- through the gate: route B / judgement, never ready, and every component fact has a sentence --------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    from auditclue import accuse
    from auditclue.cases import build_cases
    from auditclue.crosschecks import mismatches_to_leads

    book, e = scenario()
    facts = facts_for(e)
    with minicase.session(tmp_path_factory, *(setup_sql() + book.sql())) as db:
        people = PeopleGraph.load(db)
        run = run_crosschecks_report(facts, db, people)
        motive = {"motive_id": "target:q3-profit", "persons": ["p-220"], "entry_ids": [e["release"]],
                  "would_miss": True, "summary": "Operating profit at least 1,000,000.00 (2025-Q3)",
                  "ref": {"file": "records/targets.csv", "row": 2}}
        cases = build_cases(mismatches_to_leads(run.mismatches), facts, people, mismatches=run.mismatches,
                            received={f.document_id for f in facts}, motives=[motive])
        unrendered = {(c.person_id, c.hypothesis.scheme): accuse.unrendered_facts(c, people, facts=facts,
                                                                                 ledger=accuse.DbLedger(db))
                      for c in cases if c.components}
    return cases, unrendered, e


def test_no_case_is_ever_ready_and_the_instructing_director_is_a_strong_candidate(built):
    cases, _, _ = built
    assert not [c for c in cases if c.status in ("ready", "held")]
    status = {(c.person_id, c.hypothesis.scheme): c.status for c in cases}
    # contradiction (the reserve check), decision (their approval of the release), motive (the target)
    assert status[("p-220", "reserve_released_without_exposure")] == "strong_candidate"
    # task 49 (item 5): the preparer released the reserve on p-220's written instruction, an entry the reserve check finds
    # unsupported: an accomplice candidate of p-220 (never automatic), no longer cleared by the request
    preparer = next(c for c in cases if c.person_id == "p-211" and c.hypothesis.scheme == "reserve_released_without_exposure")
    assert preparer.status == "strong_candidate"
    assert preparer.accomplice_of["person_id"] == "p-220" and preparer.accomplice_of["kind"] == "instructed_preparer"
    assert status[("p-210", "topside_without_support")] == "open"
    assert status[("p-212", STOCK)] == "strong_candidate"  # judgement: the clerk's own write-off and release


def test_every_component_fact_has_a_sentence(built):
    _, unrendered, _ = built
    assert unrendered and all(not facts for facts in unrendered.values()), {
        k: [(f.doc_kind, f.kind, f.label) for f in v] for k, v in unrendered.items() if v}


def test_a_target_table_with_a_person_id_column_names_the_person():
    from auditclue import motives

    text = ("Record,Management targets\nSource,Invented Co\nNumber,Management targets\n\n"
            "Employee,Person ID,Period,Metric,Target,Reported\n"
            "Sam K. Chief,p-220,2025-Q3,Operating profit,1000000.00,1040000.00\n")
    (m,) = motives._from_csv(text, "management_targets/all.csv", 1, "records")
    assert [(p.person_id, p.role) for p in m.persons] == [("p-220", "measured_by")]


# --- controller's addition: an invoice billed twice (T07) and an undisclosed related party (T09) --------------------


def _ap(entry, inv, po, day, *, received, logged=None, overrider=None, amount="4200.00", dup=None):
    from test_crosschecks_purchasing import NAME as PN, F as PF

    e = (entry,)
    out = [PF(f"apv-{entry}", "field", "Supplier invoice", kind_of="ap_voucher", entries=e, value=inv),
           PF(f"apv-{entry}", "date", "Invoice date", kind_of="ap_voucher", entries=e, value=day, day=day),
           PF(f"apv-{entry}", "party", "Supplier", kind_of="ap_voucher", entries=e, name="Quillon Seals Co",
              value="supplier-901"),
           PF(f"apv-{entry}", "field", "Purchase order", kind_of="ap_voucher", entries=e, value=po),
           PF(f"apv-{entry}", "amount", "Invoice amount", kind_of="ap_voucher", entries=e, value=amount),
           PF(f"si-{entry}", "line", "Item", kind_of="supplier_invoice", entries=e, value="QS-11",
              details={"Item": "QS-11", "Description": "Seal ring", "Quantity": "400 each", "Unit price": "10.50",
                       "Amount": amount}),
           PF(f"po-{entry}", "requested_by", "Requested by", kind_of="purchase_order", entries=e, name=PN[received],
              pid=received, cp=po),
           PF(f"gr-{entry}", "received_by", "Accepted by", kind_of="goods_receipt", entries=e, name=PN[received],
              pid=received, cp=po)]
    if logged:
        out.append(PF(f"gr-{entry}", "logged_by", "Logged by", kind_of="goods_receipt", entries=e, name=PN[logged],
                      pid=logged, cp=po))
    if overrider:
        out.append(PF(f"apv-{entry}", "overridden_by", "Duplicate check overridden by", kind_of="ap_voucher",
                      entries=e, name=PN[overrider], pid=overrider))
    if dup:
        out.append(PF(f"apv-{entry}", "field", "Duplicate check result", kind_of="ap_voucher", entries=e, value=dup))
    return out


def _mail(entry, sender, to, at, subject, body):
    from test_crosschecks_purchasing import NAME as PN, F as PF

    return PF(f"corr-{entry}", "sent_message", "From", kind_of="entry_correspondence", entries=(entry,),
              name=PN[sender], pid=sender, cp=f"{PN[to]} ({to})", value=subject, quote=body,
              details={"Subject": subject, "At": at, "From": f"{PN[sender]} ({sender})", "To": f"{PN[to]} ({to})"})


def test_an_invoice_billed_again_for_goods_stores_never_received():
    from test_crosschecks_purchasing import run as prun

    facts = (_ap("E1", "INV-71", "PO-71", "2025-03-10", received="p-26", logged="p-22")
             + _ap("E2", "INV-71-A", "PO-72", "2025-03-19", received="p-23", overrider="p-24",
                   dup="possible duplicate of INV-71")
             + [_mail("E2", "p-22", "p-23", "2025-03-20T08:30", "Receipt for PO-72",
                      "Stores has no delivery for PO-72; the seal rings were already received on PO-71."),
                _mail("E2", "p-23", "p-24", "2025-03-20T09:10", "Invoice INV-71-A",
                      "INV-71-A is a separate delivery. Please override the check and pay it.")])
    (m,) = prun(facts, "invoice_billed_twice")[0]
    assert m.entry_ids == ["E2"] and "E1" in m.context_entry_ids
    assert m.persons == ["p-23"]  # requested and accepted the second delivery
    assert "p-24" in m.context_persons  # overrode the check on the buyer's written request
    assert m.person_components["p-23"]["knowledge"] is True  # told by stores, kept to it in writing
    assert not m.person_components["p-23"]["benefit"]  # the gate decides any benefit


def test_a_second_delivery_that_stores_logged_and_different_goods_are_honest_twins():
    from test_crosschecks_purchasing import run as prun

    logged = (_ap("E1", "INV-71", "PO-71", "2025-03-10", received="p-26", logged="p-22")
              + _ap("E2", "INV-75", "PO-75", "2025-03-19", received="p-23", logged="p-22"))
    assert prun(logged, "invoice_billed_twice")[0] == []
    other = _ap("E1", "INV-71", "PO-71", "2025-03-10", received="p-26", logged="p-22") + [
        f for f in _ap("E2", "INV-76", "PO-76", "2025-03-19", received="p-23", amount="4300.00")]
    assert prun(other, "invoice_billed_twice")[0] == []


def _lease(owner="Rhea S. Calloway", approver="p-25", contact=True, resolution=None):
    from test_crosschecks_purchasing import NAME as PN, F as PF

    wires = ("W1", "W2")
    facts = [PF("reg-1", "owner_of", "Name", kind_of="registry_extract", entries=wires, name=owner, cp="Calloway Estates LLC",
                value="100 percent", details={"Name": owner, "Holding": "100 percent", "Since": "2020-09-01"})]
    if resolution:
        facts[0].person_id, facts[0].resolution = resolution
    if contact:
        facts.append(PF("pf-25", "household_contact", "Contact", kind_of="personnel_file", entries=("E99",),
                        name="Rhea S. Calloway", cp="p-25", value="spouse"))
    for k, w in enumerate(wires):
        facts += [PF(f"wire-{w}", "amount", "Amount", kind_of="wire_instruction", entries=(w,), value="41000.00"),
                  PF(f"wire-{w}", "beneficiary", "Beneficiary name", kind_of="wire_instruction", entries=(w,),
                     name="Calloway Estates LLC"),
                  PF(f"wire-{w}", "approved_by", "Approved by", kind_of="wire_instruction", entries=(w,),
                     name=PN[approver], pid=approver)]
    return facts


def test_rent_to_the_spouses_company_approved_by_the_employee_undeclared():
    from test_crosschecks_purchasing import run as prun

    found, _ = prun(_lease(), "undisclosed_related_party")
    assert sorted(m.entry_ids[0] for m in found) == ["W1", "W2"]  # one finding per payment
    assert all(m.persons == ["p-25"] and m.severity_components["contradiction"] == 0.6 for m in found)
    assert all(not v["benefit"] and not v["knowledge"] for m in found for v in m.person_components.values())


def test_related_party_honest_twins():
    from test_crosschecks_purchasing import graph, run as prun

    declared = graph(disclosures=[{"filed_on": "2019-01-10", "employee": "Oskar J. Lunde (p-25)",
                                   "supplier": "Calloway Estates LLC", "supplier_id": "", "nature": "spouse owns it"}])
    assert prun(_lease(), "undisclosed_related_party", people=declared)[0] == []  # declared on time
    assert prun(_lease(approver="p-24"), "undisclosed_related_party")[0] == []  # no act of the employee
    # a namesake: the owner carries the employee's name but no ID and no household link
    namesake = _lease(owner="Oskar J. Lunde", contact=False, resolution=("p-25", "name"))
    assert prun(namesake, "undisclosed_related_party")[0] == []
