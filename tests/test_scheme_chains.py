"""Task 26: the field guide's other schemes travel the whole chain on small synthetic cases.

leads (free ledger finders) -> cross-checks (on held documents) -> case files and gate -> for a strong candidate an
auditor's promotion -> payload, reasoning text and approval fingerprint. Nothing is sent and nothing leaves the
machine. Every name, number and account is invented. Each scheme has an honest twin that must not move up.

The ledgers are `tests/minicase.py` (duplicate payment, split orders, receipt claimed twice) and
`tests/statement_case.py` (revenue before year end, costs booked as assets). The documents are written as facts the
way the reader gives them for the organiser's document kinds (ap_voucher "Duplicate check overridden by",
sales_order "Billing release overridden by", incentive_statement "Credited after the period", ...).
"""

import itertools
import re
from datetime import date, timedelta

import pytest

import minicase
import statement_case as sc
from auditclue import accuse
from auditclue.cases import build_cases, load_entry_people, load_ledger_rows
from auditclue.crosschecks import run_crosschecks
from auditclue.facts import Fact
from auditclue.leads import run_all
from auditclue.motives import link_leads, load_motives
from auditclue.people import PeopleGraph

_n = itertools.count()
REASON = "Interviewed the person with the department head present; the booking was made to reach the target."


def F(doc, doc_kind, kind, label=None, *, entries=(), value=None, day=None, pid=None, name=None, cp=None,
      details=None, quote=None, loc=None):
    return Fact(document_id=doc, doc_kind=doc_kind, entry_ids=list(entries), kind=kind, label=label,
                subject_name=name, person_id=pid, resolution="id" if pid else None, counterparty=cp, value=value,
                date=day, quote=quote if quote is not None else f"{label}: {name + f' ({pid})' if pid else value}",
                locator=loc or f"loc {next(_n)}", details=details or {})


# ------------------------------------------------------------------ the chain


def chain(db, facts, *, motives=(), patterns=None):
    people = PeopleGraph.load(db)
    leads, _ = run_all(db, people)
    if patterns is not None:
        leads = [lead for lead in leads if lead.pattern in patterns]
    mismatches = run_crosschecks(facts, db, people)
    links, _ = link_leads(leads, list(motives), db) if motives else ([], [])
    entries = sorted({e for lead in leads for e in lead.entry_ids} | {e for m in mismatches for e in m.entry_ids})
    cases = build_cases(leads, facts, people, mismatches=mismatches, received={f.document_id for f in facts},
                        entry_people=load_entry_people(db, entries), ledger_rows=load_ledger_rows(db),
                        motives=list(motives), motive_links=links)
    return people, leads, mismatches, cases


def finish(db, people, cases, case, facts):
    """Promotion (for a strong candidate), payload, reasoning, preview record and approval fingerprint."""
    out = {"status": case.status, "promotion": None}
    promotion = None
    if case.status == "strong_candidate":
        promotion = accuse.Promotion(hypothesis_id=case.hypothesis_id, person_id=case.person_id,
                                     case_fingerprint=accuse.case_fingerprint(case), promoted_by="Avery Q. Ledgerwood",
                                     reason=REASON, acknowledged_checks=accuse.promotion_checks(case),
                                     at="2026-11-29T09:00:00Z")
        out["refusals"] = accuse.promotion_refusals(case, people)
        promotion = accuse.promotion_for(case, {(case.hypothesis_id, case.person_id): promotion}, people)
        out["promotion"] = promotion
        if promotion is None:
            return out
    elif case.status != "ready":
        return out
    ledger = accuse.DbLedger(db)
    around = [c for c in cases if c.hypothesis_id == case.hypothesis_id]
    text = accuse.write_reasoning(case, people, facts=facts, around=around, ledger=ledger, promotion=promotion)
    payload = accuse.build_payload(case, people, text, facts=facts, received=set(case.received), ledger=ledger,
                                   promotion=promotion)
    out.update(text=text, payload=payload, preview=accuse.preview_record(case, payload),
               fingerprint=accuse.approval_fingerprint(case.hypothesis_id, case.person_id, payload),
               unrendered=accuse.unrendered_facts(case, people, facts=facts, ledger=ledger))
    return out


def best(cases, pid, check=None):
    """The person's highest case (ready > strong_candidate > held > open > cleared), optionally on one check."""
    order = {"ready": 0, "strong_candidate": 1, "held": 2, "open": 3, "cleared": 4}
    mine = [c for c in cases if c.person_id == pid
            and (check is None or check in {m.check for m in c.hypothesis.mismatches})]
    return min(mine, key=lambda c: (order[c.status], c.hypothesis_id)) if mine else None


PLACEHOLDER = re.compile(r"\bNone\b|\[\s*\]|\(\s*\)|\{|\}|\bnan\b|\?\?|\s,|\s\.(?!\d)|  ")
CASH_WORDS = re.compile(r"money went|paid into|owed to|payments? for .* to ACCT|kept the money|their own account|"
                        r"arranging the payments|gaining from",
                        re.IGNORECASE)


def assert_clean(text, people, *, no_cash=False):
    assert not PLACEHOLDER.search(text), PLACEHOLDER.search(text)
    assert not accuse.FORBIDDEN.search(text), accuse.FORBIDDEN.search(text)
    prose = re.sub(r" \[[^\]]*\]", "", text.split("The auditor's stated reason")[0])  # citations may name files
    assert not accuse.SNAKE.search(prose), accuse.SNAKE.search(prose)
    for m in re.finditer(r"(?<![\w(-])(p-\d+)\b(?!\))", text):  # every staff id right after its name
        raise AssertionError(f"raw id without a name: {m.group(1)}")
    for pid in set(re.findall(r"\((p-\d+)\)", text)):
        person = people.by_id(pid)
        assert person and f"{person.name} ({pid})" in text, pid
    if no_cash:
        assert not CASH_WORDS.search(text), CASH_WORDS.search(text)


# ------------------------------------------------------------------ minicase: duplicate payment, split, receipt twice

CEDAR = ("Cedar Tools Ltd", "supplier-003")
OWN_ACCT, SUP_ACCT, OTHER_ACCT = "ACCT-771200440001", "ACCT-551100010009", "ACCT-883300220005"
CLAIM_1, CLAIM_2 = "79101", "79102"  # two claims of p-101 (employee 2101) for one restaurant receipt


def duplicate_facts(*, bank_change=True, override_by="p-002", returned=False, account=OWN_ACCT, instructed=False,
                    keyed=None):
    """Cedar Tools Ltd invoice INV-1001 (AP-0301) paid on CD-0301 and again on CD-0302 under INV-1001-1."""
    out = [
        F("doc-pi0301", "payment_instruction", "payee_account", "Beneficiary account", entries=["CD-0301"],
          value=SUP_ACCT, cp="PAYREF-CD-0301"),
        F("doc-pi0301", "payment_instruction", "party", "Supplier", entries=["CD-0301"], value=CEDAR[1],
          name=CEDAR[0], cp="PAYREF-CD-0301", quote=f"Supplier: {CEDAR[0]} ({CEDAR[1]})"),
        F("doc-pi0301", "payment_instruction", "amount", "Amount", entries=["CD-0301"], value="5000.00",
          cp="PAYREF-CD-0301"),
        F("doc-pi0301", "payment_instruction", "date", "Payment date", entries=["CD-0301"], value="2025-02-10",
          day="2025-02-10", cp="PAYREF-CD-0301"),
        F("doc-pi0302", "payment_instruction", "payee_account", "Beneficiary account", entries=["CD-0302"],
          value=account, cp="PAYREF-CD-0302"),
        F("doc-pi0302", "payment_instruction", "party", "Supplier", entries=["CD-0302"], value=CEDAR[1],
          name=CEDAR[0], cp="PAYREF-CD-0302", quote=f"Supplier: {CEDAR[0]} ({CEDAR[1]})"),
        F("doc-pi0302", "payment_instruction", "amount", "Amount", entries=["CD-0302"], value="5000.00",
          cp="PAYREF-CD-0302"),
        F("doc-pi0302", "payment_instruction", "date", "Payment date", entries=["CD-0302"], value="2025-02-17",
          day="2025-02-17", cp="PAYREF-CD-0302"),
        F("doc-pi0302", "payment_instruction", "field", "Supplier invoice", entries=["CD-0302"], value="INV-1001-1",
          cp="PAYREF-CD-0302"),
        # the voucher of the second payment: the duplicate check flagged it and someone overrode it
        F("doc-apv0302", "ap_voucher", "field", "Supplier invoice", entries=["CD-0302"], value="INV-1001-1",
          cp="APV-0302"),
        F("doc-apv0302", "ap_voucher", "field", "Duplicate check result", entries=["CD-0302"],
          value="Possible duplicate of INV-1001", cp="APV-0302"),
        # Ben R. Clerk's own personnel file lists the account as his
        F("doc-pf002", "personnel_file", "bank_account", "Bank account", entries=["CD-0302"], value=OWN_ACCT,
          pid="p-002", name="Ben R. Clerk", cp="p-002"),
        F("doc-pf002", "personnel_file", "address", "Home address", entries=["CD-0302"], value="4 Mill Lane; Town",
          pid="p-002", name="Ben R. Clerk", cp="p-002"),
    ]
    if override_by:
        who = {"p-002": "Ben R. Clerk", "p-001": "Ann Q. Clerk"}[override_by]
        out.append(F("doc-apv0302", "ap_voucher", "overridden_by", "Duplicate check overridden by",
                     entries=["CD-0302"], pid=override_by, name=who, cp="APV-0302"))
    if bank_change:  # he changed the supplier record's bank account to his own two days before the second payment
        out.append(F("doc-ch003", "entry_change_history", "changed_by", "Changed by", entries=["CD-0302"],
                     pid="p-002", name="Ben R. Clerk", cp=CEDAR[1], value="bank_account", day="2025-02-15",
                     quote=f"2025-02-15 | Ben R. Clerk (p-002) | {CEDAR[1]} | bank_account | {SUP_ACCT} | {account}",
                     details={"Changed by": "Ben R. Clerk (p-002)", "Record": CEDAR[1], "Field": "bank_account",
                              "Old value": SUP_ACCT, "New value": account}))
    if keyed:  # payment_instruction "Beneficiary account keyed manually by"
        who = {"p-002": "Ben R. Clerk", "p-001": "Ann Q. Clerk"}[keyed]
        out.append(F("doc-pi0302", "payment_instruction", "entered_by", "Beneficiary account keyed manually by",
                     entries=["CD-0302"], pid=keyed, name=who, cp="PAYREF-CD-0302"))
    if returned:
        out.append(F("doc-pi0302", "payment_instruction", "field", "Status", entries=["CD-0302"],
                     value="Returned by bank, duplicate voided", cp="PAYREF-CD-0302"))
    if instructed:  # the clerk's manager asked for the override in writing
        out.append(F("doc-co0302", "entry_correspondence", "sent_message", "From", entries=["CD-0302"], pid="p-003",
                     name="Cara S. Super", cp="Ann Q. Clerk (p-001)", day="2025-02-16",
                     quote="Please override the duplicate check on INV-1001-1 and pay it in this run."))
    return out


def order(ref, entry, item, price, qty, *, requester="p-005", approver="p-003", day="2025-05-01"):
    po = f"doc-po{ref.replace('-', '')}"
    names = {"p-005": "Yuki Y. Blackford", "p-003": "Cara S. Super"}
    return [
        F(po, "purchase_order", "field", "No.", entries=[entry], cp=ref, value=ref),
        F(po, "purchase_order", "date", "Order date", entries=[entry], cp=ref, value=day, day=day),
        F(po, "purchase_order", "party", "Supplier", entries=[entry], name="Elm Consulting Co", cp=ref,
          value="supplier-005", quote="Supplier: Elm Consulting Co (supplier-005)"),
        F(po, "purchase_order", "requested_by", "Requested by", entries=[entry], name=names[requester],
          pid=requester, cp=ref),
        F(po, "purchase_order", "approved_by", "Approved by", entries=[entry], name=names[approver], pid=approver,
          cp=ref),
        F(po, "purchase_order", "amount", "Order total", entries=[entry], cp=ref, value=f"{qty * float(price):.2f}"),
        F(po, "purchase_order", "line", "Item", entries=[entry], cp=ref, value=item, loc=f"{po} lines 1 row 1",
          details={"Item": item, "Description": "Process review day", "Quantity": f"{qty} day", "Unit price": price}),
    ]


def split_facts(goods=("EC-7", "EC-7", "EC-7")):
    days = ("2025-05-01", "2025-05-03", "2025-05-07")
    rows = (("PO-501", "AP-0501", "2300.00"), ("PO-502", "AP-0502", "2375.00"), ("PO-503", "AP-0503", "2450.00"))
    out = []
    for (ref, entry, price), item, day in zip(rows, goods, days):
        out += order(ref, entry, item, price, 4, day=day)
    for k in range(4):  # other buyers' orders also carry freight lines: freight is not "the goods"
        out += [F(f"doc-pox{k}", "purchase_order", "requested_by", "Requested by", entries=[f"AP-010{k + 1}"],
                  name="Ann Q. Clerk", pid="p-001", cp=f"PO-9{k}")]
    return out


def claim(ref, entry, day_submitted, *, paid=True, status=None):
    doc = f"doc-cl{entry}"
    out = [F(doc, "claim_form", "claimed_by", "Claimant", entries=[entry], name="Op 1 Machinist", pid="p-101", cp=ref),
           F(doc, "claim_form", "date", "Submitted on", entries=[entry], cp=ref, value=day_submitted,
             day=day_submitted),
           F(doc, "claim_form", "approved_by", "Approved by", entries=[entry], name="Dev T. Money", pid="p-004", cp=ref),
           F(doc, "claim_form", "amount", "Claimed", entries=[entry], name="Op 1 Machinist", pid="p-101",
             cp="Corran Grill", value="86.40", day="2025-04-11", loc=f"{doc} lines 1 row 1 col Claimed",
             details={"Line": "1", "Merchant": "Corran Grill", "Expense date": "2025-04-11", "Claimed": "86.40"})]
    if paid:
        out.append(F(doc, "claim_form", "date", "Reimbursed on", entries=[entry], cp=ref, value="2025-05-09",
                     day="2025-05-09"))
    if status:
        out.append(F(doc, "claim_form", "field", "Status", entries=[entry], cp=ref, value=status))
    return out


def receipt(doc, entry, details_mark=None):
    return [F(doc, "expense_receipt", "issuer", "Issuer", entries=[entry], name="Corran Grill", cp="R-5501"),
            F(doc, "expense_receipt", "date", "Date", entries=[entry], cp="R-5501", value="2025-04-11",
              day="2025-04-11"),
            F(doc, "expense_receipt", "amount", "Total", entries=[entry], cp="R-5501", value="86.40",
              details=details_mark),
            F(doc, "expense_receipt", "field", "Receipt No.", entries=[entry], cp="R-5501", value="R-5501")]


def twice_facts(*, repaid=False):
    out = claim("EC-79101", CLAIM_1, "2025-04-15") + receipt("doc-rc79101", CLAIM_1)
    out += claim("EC-79102", CLAIM_2, "2025-05-20") + receipt("doc-rc79102", CLAIM_2)
    if repaid:
        out += [F("doc-adj1", "claim_adjustment_note", "field", "Claim", entries=["79103"], cp="ADJ-1",
                  value="EC-79102"),
                F("doc-adj1", "claim_adjustment_note", "amount", "Repaid by claimant", entries=["79103"], cp="ADJ-1",
                  value="86.40")]
    return out


def claims_sql():
    def build(led):
        led.claim(CLAIM_1, 104, "2101", "p-101", 86.40)
        led.claim(CLAIM_2, 139, "2101", "p-101", 86.40)
        led.entry(COUNT_ENTRY, 89, "General", COUNT_ENTRY, "Stock count adjustment BAY-3", "1200.00",
                  "STOCK 001 Stock on hand", "COUNTADJ 001 Count differences", preparer="p-001")
    return minicase.insert_entries(build)


COUNT_ENTRY = "GJ-0901"


def count_facts(*, own_change=True):
    """stock_count_sheet SC-1 'Counted by' Op 2 Machinist: 160 of KB-3 against a book of 100; the complete stock
    movement listing shows no receipt around the count. With `own_change` the counter also changed the adjustment."""
    sheet, e = "doc-sc1", [COUNT_ENTRY]
    out = [F(sheet, "stock_count_sheet", "date", "Counted on", entries=e, cp="SC-1", value="2025-03-31",
             day="2025-03-31"),
           F(sheet, "stock_count_sheet", "field", "Site", entries=e, cp="SC-1", value="North bay (BAY-3), 1 Mill Lane"),
           F(sheet, "stock_count_sheet", "counted_by", "Counted by", entries=e, cp="SC-1", pid="p-102",
             name="Op 2 Machinist")]
    rows = [(f"NB-{k}", 1000, 1000 + (k % 5) - 2, "10.00") for k in range(12)] + [("KB-3", 100, 160, "20.00")]
    for i, (item, book, counted, cost) in enumerate(rows, 1):
        out.append(F(sheet, "stock_count_sheet", "line", "Item", entries=e, cp="SC-1", value=item,
                     loc=f"lines 1 row {i}", details={"Item": item, "Book quantity": str(book),
                                                      "Counted quantity": str(counted), "Unit cost": cost}))
    mv = "doc-mv1"
    out += [F(mv, "stock_movements", "field", "Filter", entries=e, cp="MV-1", value="item=KB-3"),
            F(mv, "stock_movements", "field", "Further pages", entries=e, cp="MV-1", value="no")]
    for i, (day, kind, qty, ref) in enumerate([("2025-02-01", "receipt", 40, "PO-41"),
                                               ("2025-05-20", "shipment", 30, "SO-9")]):
        out.append(F(mv, "stock_movements", "line", "Date", entries=e, cp="MV-1", value=day, day=day,
                     loc=f"table 1 row {i}", details={"Date": day, "Movement": kind, "Site": "BAY-3", "Item": "KB-3",
                                                      "Quantity": str(qty), "Document": ref}))
    if own_change:
        out.append(F("doc-ch901", "entry_change_history", "changed_by", "Changed by", entries=e, pid="p-102",
                     name="Op 2 Machinist", cp=COUNT_ENTRY, value="amount", day="2025-04-01",
                     quote=f"2025-04-01 | Op 2 Machinist (p-102) | {COUNT_ENTRY} | amount | 0.00 | 1200.00",
                     details={"Changed by": "Op 2 Machinist (p-102)", "Record": COUNT_ENTRY, "Field": "amount",
                              "Old value": "0.00", "New value": "1200.00"}))
    return out


@pytest.fixture(scope="module")
def mini(tmp_path_factory):
    scenarios = {
        "dup_ready": (duplicate_facts(), "p-002"),
        "dup_override_only": (duplicate_facts(bank_change=False), "p-002"),
        "dup_returned": (duplicate_facts(returned=True), "p-002"),
        "dup_clerk_on_instruction": (duplicate_facts(bank_change=False, override_by="p-001", account=OTHER_ACCT,
                                                     instructed=True), "p-001"),
        "split": (split_facts(), "p-005"),
        "split_other_goods": (split_facts(goods=("EC-7", "EC-8", "EC-9")), "p-005"),
        "dup_keyed": (duplicate_facts(bank_change=False, override_by=None, keyed="p-002"), "p-002"),
        "dup_keyed_supplier_account": (duplicate_facts(bank_change=False, override_by=None, keyed="p-001",
                                                       account=SUP_ACCT), "p-001"),
        "count": (count_facts(), "p-102"),
        "count_no_own_act": (count_facts(own_change=False), "p-102"),
        "twice": (twice_facts(), "p-101"),
        "twice_repaid": (twice_facts(repaid=True), "p-101"),
    }
    out = {}
    with minicase.session(tmp_path_factory, *claims_sql()) as db:
        for name, (facts, pid) in scenarios.items():
            people, leads, mismatches, cases = chain(db, facts)
            case = best(cases, pid)
            out[name] = {"case": case, "cases": cases, "mismatches": mismatches, "leads": leads, "people": people,
                         **(finish(db, people, cases, case, facts) if case else {"status": None})}
    return out


# ------------------------------------------------------------------ (1) invoice paid twice into an employee's account


def test_duplicate_paid_into_the_clerks_own_account_is_ready(mini):
    r = mini["dup_ready"]
    assert any(lead.pattern == "duplicate_payment" for lead in r["leads"])
    case = r["case"]
    assert case.status == "ready", case.reasons
    assert {c.route for c in case.components if c.name == "contradiction"} >= {"routed_account"}
    assert "CD-0302" in case.scheme_entry_ids and "CD-0301" not in case.scheme_entry_ids
    text = r["text"]
    assert "Ben R. Clerk (p-002)" in text and OWN_ACCT in text
    assert "doc-pi0302" in text and "doc-pf002" in text
    assert "overrode the duplicate check" in text and "doc-apv0302" in text
    assert_clean(text, r["people"])
    assert r["payload"]["entry_ids"] == ["CD-0302"] if "entry_ids" in r["payload"] else True
    assert re.fullmatch(r"[0-9a-f]{64}", r["fingerprint"])


def test_duplicate_override_into_own_account_without_a_bank_change_is_a_strong_candidate(mini):
    """The override is the person's own act: with the account tied to them it is own benefit, never knowledge."""
    r = mini["dup_override_only"]
    case = r["case"]
    assert case.status == "strong_candidate", case.reasons
    assert "knowledge" not in {c.name for c in case.components}
    assert r["promotion"] is not None, r.get("refusals")
    assert "overrode the duplicate check" in r["text"]
    assert r["text"].rstrip().endswith(accuse.own_words(REASON))
    assert_clean(r["text"], r["people"])


def test_honest_twin_duplicate_returned_by_the_bank_is_cleared(mini):
    r = mini["dup_returned"]
    mine = [c for c in r["cases"] if c.person_id == "p-002"]
    assert any(c.status == "cleared" and any(k.kind == "reversal" for k in c.counter) for c in mine)
    assert not [c for c in mine if c.status in ("ready", "strong_candidate", "held")]


def test_honest_twin_clerk_overriding_on_a_managers_written_instruction_is_not_the_actor(mini):
    r = mini["dup_clerk_on_instruction"]
    assert r["case"] is None or r["case"].status in ("open", "cleared")
    assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate")]


def test_beneficiary_account_keyed_manually_into_own_account_is_ready(mini):
    """payment_instruction 'Beneficiary account keyed manually by': the account is read from the same document."""
    r = mini["dup_keyed"]
    case = r["case"]
    assert case.status == "ready", case.reasons
    assert {c.route for c in case.components if c.name == "knowledge"} == {"self_dealing"}
    assert "Ben R. Clerk entered" in r["text"] and "doc-pi0302" in r["text"]
    assert_clean(r["text"], r["people"])


def test_honest_twin_supplier_account_keyed_manually_by_a_clerk_is_nothing(mini):
    r = mini["dup_keyed_supplier_account"]
    assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate", "held")]


# ------------------------------------------------------------------ (6) stock counted that is not there


def test_count_above_book_by_a_counter_who_changed_the_adjustment_is_a_judgement_strong_candidate(mini):
    r = mini["count"]
    (m,) = [m for m in r["mismatches"] if m.check == "count_not_supported"]
    assert m.persons == ["p-102"] and "doc-mv1" in m.document_ids
    case = r["case"]
    assert case.hypothesis.no_cash
    assert case.status == "strong_candidate", case.reasons
    assert "knowledge" not in {c.name for c in case.components}  # the count sheet is the disputed record
    assert r["promotion"] is not None, r.get("refusals")
    text = r["text"]
    assert "Op 2 Machinist (p-102)" in text and "doc-sc1" in text and "doc-mv1" in text
    assert_clean(text, r["people"], no_cash=True)


def test_honest_twin_counter_without_an_own_act_is_context_only(mini):
    r = mini["count_no_own_act"]
    assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate")]


# ------------------------------------------------------------------ (4) orders split under an approval limit


def test_split_orders_by_one_requester_are_at_most_a_strong_candidate(mini):
    r = mini["split"]
    assert any(m.check == "split_orders_under_limit" for m in r["mismatches"])
    case = r["case"]
    assert case.status == "strong_candidate", case.reasons
    assert not any(c.name in ("own_benefit", "knowledge") for c in case.components)
    assert r["promotion"] is not None, r.get("refusals")
    text = r["text"]
    assert "Yuki Y. Blackford (p-005)" in text
    assert all(doc in text for doc in ("doc-poPO501", "doc-poPO502", "doc-poPO503"))
    assert "10000" in text.replace(",", "") or "limit" in text
    assert_clean(text, r["people"], no_cash=True)
    assert not [c for c in r["cases"] if c.status == "ready"]


def test_honest_twin_orders_for_different_goods_stay_open(mini):
    r = mini["split_other_goods"]
    assert not any(m.check == "split_orders_under_limit" for m in r["mismatches"])
    assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate")]


# ------------------------------------------------------------------ (5) one receipt claimed twice


def test_one_receipt_on_two_own_claims_is_a_judgement_strong_candidate(mini):
    r = mini["twice"]
    assert any(m.check == "receipt_claimed_twice" for m in r["mismatches"])
    case = r["case"]
    assert case.status == "strong_candidate", case.reasons
    assert not any(c.name == "own_benefit" for c in case.components)  # the gate's route A is per claim line
    assert not any("rounding" in g for g in case.gaps), case.gaps
    assert sorted(case.scheme_entry_ids) == [CLAIM_1, CLAIM_2]
    assert r["promotion"] is not None, r.get("refusals")
    text = r["text"]
    assert "Op 1 Machinist (p-101)" in text and "R-5501" in text
    assert "doc-cl79101" in text and "doc-cl79102" in text and "doc-rc79101" in text and "doc-rc79102" in text
    assert "Claims EC-79101 and EC-79102 each ask for 86.40" in text
    assert "more on their own expense claim than the receipt" not in text
    assert_clean(text, r["people"], no_cash=True)


def test_honest_twin_repaid_second_claim_is_not_moved_up(mini):
    r = mini["twice_repaid"]
    assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate")]


def test_no_component_fact_is_left_out_of_the_text(mini):
    for name in ("dup_ready", "dup_override_only", "dup_keyed", "split", "twice", "count"):
        assert mini[name]["unrendered"] == [], (name, mini[name]["unrendered"])


# ------------------------------------------------------------------ statement case: revenue before year end, costs


def statement_book():
    book = sc.Book(date(2025, 1, 1), days=420)
    book.opening()
    book.background_sales([c for _, c in sc.CUSTOMERS[:4]], ["9101", "9102", "9103", "9104"], per_week=1,
                          returns=0.0, until=date(2026, 2, 15))
    book.background_costs(until=date(2026, 1, 31))
    e = {}
    e["late"] = book.sale(date(2025, 12, 30), "Tamber Rigs Co", "9101", 64000.0)
    e["late_credit"] = book.credit(date(2026, 1, 12), "Tamber Rigs Co", 64000.0, ref="INV-late")
    e["told"] = book.sale(date(2025, 12, 29), "Varrow Mining Inc", "9102", 52000.0)
    e["told_credit"] = book.credit(date(2026, 1, 14), "Varrow Mining Inc", 52000.0)
    e["asset"] = book.invoice(date(2025, 11, 27), "Brightmop Cleaning Co", 6200.0, "equip")
    e["install"] = book.invoice(date(2025, 11, 25), "Elsby Facilities LLC", 7400.0, "equip")
    return book, e


def doc_number(book, entry):
    return next(r["Document number"] for r in book.led.rows if r["Entry number"] == entry)


def revenue_facts(book, e, *, override_by="p-201", instruction=None):
    inv = doc_number(book, e["late"])
    cn = doc_number(book, e["late_credit"])
    names = {"p-201": "Ira B. Quell", "p-210": "Ned G. Ledger", "p-220": "Sam K. Chief"}
    out = [
        F("doc-so1", "sales_order", "sales_rep", "Sales representative", entries=[e["late"]], pid="p-201",
          name="Ira B. Quell", cp="SO-1"),
        F("doc-so1", "sales_order", "field", "Customer invoice", entries=[e["late"]], cp="SO-1", value=inv),
        F("doc-dn1", "delivery_note", "date", "Shipped on", entries=[e["late"]], cp="DN-1", value="2026-01-08",
          day="2026-01-08"),
        F("doc-dn1", "delivery_note", "field", "Customer invoice", entries=[e["late"]], cp="DN-1", value=inv),
        F("doc-cn1", "credit_note", "field", "Customer invoice", entries=[e["late_credit"]], cp=cn, value=e["late"]),
        F("doc-cn1", "credit_note", "date", "Credited on", entries=[e["late_credit"]], cp=cn, value="2026-01-12",
          day="2026-01-12"),
    ]
    if override_by:
        out.append(F("doc-so1", "sales_order", "overridden_by", "Billing release overridden by", entries=[e["late"]],
                     pid=override_by, name=names[override_by], cp="SO-1"))
    if instruction:
        who, text = instruction
        out.append(F("doc-co1", "entry_correspondence", "sent_message", "From", entries=[e["late"]], pid=who,
                     name=names[who], cp="Ned G. Ledger (p-210)", day="2025-12-29", quote=text, value=text))
    return out


def incentive_records(tmp, book, e, booked=1_270_000.0, target=1_250_000.0):
    """incentive_statement-p-201.csv as the organiser lays it out: header, the period table with 'Credited after the
    period', and the table of invoices credited after the period."""
    inv, cn = doc_number(book, e["late"]), e["late_credit"]
    path = tmp / "incentive" / "incentive_statement-p-201.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "Record,Sales incentive statement\nPerson ID,p-201\nEmployee,Ira B. Quell\n\n"
        "Period,Prior year booked,Target,Booked,Payout,Paid in,Credited after the period,Clawback due,Clawback period\n"
        f"FY2025,1100000.00,{target:.2f},{booked:.2f},12700.00,2026-01,64000.00,640.00,2026-Q1\n\n"
        "Invoices credited after the period\nPeriod,Invoice,Net amount,Credit note journal,Credited on\n"
        f"FY2025,{inv},64000.00,{cn},2026-01-12\n", encoding="utf-8")
    motives, _ = load_motives(tmp)
    return motives


def asset_facts(book, e, *, coded=True, which="asset"):
    entry = e[which]
    ref = doc_number(book, entry)
    desc = "Office cleaning hours, November" if which == "asset" else "Installation and commissioning, press line 2"
    out = [F(f"doc-si{which}", "supplier_invoice", "line", "Description", entries=[entry], cp=ref, value=desc,
             details={"Description": desc, "Quantity": "62 hour", "Amount": "6200.00"}, loc="lines 1 row 1"),
           F(f"doc-si{which}", "supplier_invoice", "field", "Invoice number", entries=[entry], cp=ref, value=ref)]
    if coded:
        out += [F(f"doc-av{which}", "ap_voucher", "field", "Expense account", entries=[entry], cp="APV-9",
                  value="X200 Upkeep and cleaning"),
                F(f"doc-av{which}", "ap_voucher", "approved_by", "Coding approved and signed by", entries=[entry],
                  pid="p-210", name="Ned G. Ledger", cp="APV-9")]
    out.append(F("doc-co9", "entry_correspondence", "sent_message", "From", entries=[entry], pid="p-210",
                 name="Ned G. Ledger", cp="Ola H. Ledger (p-211)", day="2025-11-28",
                 quote=f"Please capitalise {ref} as plant this quarter.", value=f"Please capitalise {ref} as plant "
                                                                              f"this quarter."))
    return out


@pytest.fixture(scope="module")
def statements(tmp_path_factory):
    book, e = statement_book()
    out = {}
    with minicase.session(tmp_path_factory, *(sc.setup_sql() + book.sql())) as db:
        tmp = tmp_path_factory.mktemp("records")
        motives = incentive_records(tmp, book, e)
        inv = doc_number(book, e["late"])
        told = (f"Please book {inv} before the year end so it counts this year.")
        scenarios = {
            "rev_override": (revenue_facts(book, e), "p-201", motives),
            "rev_instruction": (revenue_facts(book, e, override_by=None, instruction=("p-201", told)), "p-201",
                                motives),
            "rev_no_target": (revenue_facts(book, e), "p-201", []),
            "rev_clerk_on_instruction": (revenue_facts(book, e, override_by="p-210",
                                                       instruction=("p-220", told)), "p-210", motives),
            "asset": (asset_facts(book, e), "p-210", []),
            "asset_uncoded": (asset_facts(book, e, coded=False), "p-210", []),
            "asset_install": (asset_facts(book, e, which="install"), "p-210", []),
        }
        for name, (facts, pid, mot) in scenarios.items():
            people, leads, mismatches, cases = chain(db, facts, motives=mot)
            case = best(cases, pid)
            out[name] = {"case": case, "cases": cases, "mismatches": mismatches, "leads": leads, "people": people,
                         **(finish(db, people, cases, case, facts) if case else {"status": None})}
        out["entries"] = e
        out["sales_rep_case_of_instructor"] = best(out["rev_clerk_on_instruction"]["cases"], "p-220")
    return out


def test_revenue_before_year_end_with_override_and_documented_target_is_a_promotable_strong_candidate(statements):
    r = statements["rev_override"]
    e = statements["entries"]
    assert any(m.check == "revenue_before_delivery" and m.entry_ids == [e["late"]] for m in r["mismatches"])
    case = r["case"]
    assert case.hypothesis.no_cash
    assert case.status == "strong_candidate", case.reasons
    assert {"contradiction", "motive", "decision"} <= {c.name for c in case.components}
    assert r["promotion"] is not None, r.get("refusals")
    text = r["text"]
    assert "Ira B. Quell (p-201)" in text and "doc-dn1" in text and "doc-so1" in text
    assert "overrode the billing release" in text
    assert "8 Jan 2026" in text
    assert "incentive_statement-p-201.csv" in text
    assert_clean(text, r["people"], no_cash=True)


def test_revenue_before_year_end_by_written_instruction_is_a_strong_candidate(statements):
    r = statements["rev_instruction"]
    case = r["case"]
    assert case.status == "strong_candidate", case.reasons
    assert r["promotion"] is not None, r.get("refusals")
    assert "Please book" in r["text"] and "doc-co1" in r["text"]
    assert_clean(r["text"], r["people"], no_cash=True)


def test_revenue_override_without_a_target_stays_below_strong_candidate(statements):
    case = statements["rev_no_target"]["case"]
    assert case is None or case.status in ("open", "held")


def test_honest_twin_clerk_overriding_on_the_directors_written_instruction_is_not_the_actor(statements):
    r = statements["rev_clerk_on_instruction"]
    assert r["case"] is None or r["case"].status in ("open", "cleared"), r["case"].reasons
    assert not any(c.name == "contradiction" for c in (r["case"].components if r["case"] else []))


def test_costs_booked_as_assets_against_the_vouchers_expense_coding_is_a_strong_candidate(statements):
    r = statements["asset"]
    e = statements["entries"]
    (m,) = [m for m in r["mismatches"] if m.check == "costs_booked_as_asset" and m.entry_ids == [e["asset"]]]
    assert m.severity_components["contradiction"] > 0 and "unresolved" not in m.severity_components
    case = r["case"]
    assert case.hypothesis.no_cash
    assert case.status == "strong_candidate", case.reasons
    assert r["promotion"] is not None, r.get("refusals")
    text = r["text"]
    assert "Ned G. Ledger (p-210)" in text and "doc-avasset" in text and "doc-siasset" in text
    assert "X200 Upkeep and cleaning" in text and "Please capitalise" in text
    assert_clean(text, r["people"], no_cash=True)


def test_honest_twins_uncoded_or_installation_invoice_are_not_moved_up(statements):
    for name in ("asset_uncoded", "asset_install"):
        r = statements[name]
        assert not [c for c in r["cases"] if c.status in ("ready", "strong_candidate")], name


def test_no_statement_case_is_ever_ready(statements):
    for name, r in statements.items():
        if isinstance(r, dict) and "cases" in r:
            assert not [c for c in r["cases"] if c.status == "ready"], name


def test_statement_texts_leave_no_component_fact_out(statements):
    for name in ("rev_override", "rev_instruction", "asset"):
        assert statements[name]["unrendered"] == [], (name, statements[name]["unrendered"])


def test_a_person_who_only_administers_a_target_is_not_tied_to_it():
    from auditclue.gate import _persons
    from auditclue.motives import MotivePerson

    persons = [MotivePerson(person_id="p-201", role="paid_on"), MotivePerson(person_id="p-220", role="administers")]
    assert _persons(persons) == {"p-201"}
    assert _persons(["p-9"]) == {"p-9"}


# ------------------------------------------------------------------ the quote_match mark is not a table row


def test_a_receipt_total_marked_quote_match_still_feeds_the_overclaim_check():
    from auditclue.crosschecks import run_crosschecks as rc

    facts = [F("doc-cla", "claim_form", "claimed_by", "Claimant", entries=["E1"], name="Ann Q. Clerk", pid="p-001",
               cp="EC-1"),
             F("doc-cla", "claim_form", "amount", "Claimed", entries=["E1"], cp="Corran Grill", value="96.58",
               pid="p-001", name="Ann Q. Clerk", loc="line 2",
               details={"Line": "2", "Merchant": "Corran Grill", "Claimed": "96.58"}),
             F("doc-rca", "expense_receipt", "issuer", "Issuer", entries=["E1"], name="Corran Grill", cp="R-1"),
             F("doc-rca", "expense_receipt", "amount", "Total", entries=["E1"], cp="R-1", value="71.36",
               details={"quote_match": "line"})]
    found = [m for m in rc(facts, None, None) if m.check == "claim_above_receipt"]
    assert found and found[0].severity_components["contradiction"] > 0
    assert "quote_match" not in facts[-1].details and getattr(facts[-1], "quote_match", None) == "line"
    # and the gate reads the same total: the claimant's overclaim is a contradiction and an own benefit
    from auditclue.cases import build_cases as bc
    from auditclue.models import Person

    people = PeopleGraph([Person(person_id="p-001", name="Ann Q. Clerk", title="Clerk")], [], [], [])
    (case,) = [c for c in bc([], facts, people, mismatches=found, received={f.document_id for f in facts})
               if c.person_id == "p-001"]
    assert {"contradiction", "own_benefit"} <= {c.name for c in case.components}, case.reasons


def test_dump_texts_for_review(mini, statements, request):
    """With TASK26_DUMP=<path> set, writes every scenario's status, reasons and text for a human to read."""
    import json
    import os

    path = os.environ.get("TASK26_DUMP")
    if not path:
        pytest.skip("set TASK26_DUMP to write the texts")
    rows = {}
    for group in (mini, statements):
        for name, r in group.items():
            if not isinstance(r, dict) or "cases" not in r:
                continue
            case = r["case"]
            rows[name] = {"status": case.status if case else None, "person": case.person_id if case else None,
                          "scheme": case.hypothesis.scheme if case else None,
                          "components": sorted(f"{c.name}:{c.route}" for c in case.components) if case else [],
                          "reasons": case.reasons if case else [], "gaps": case.gaps if case else [],
                          "refusals": r.get("refusals"), "text": r.get("text"),
                          "unrendered": [f"{f.kind} {f.label} {f.value} [{f.document_id}]" for f in r.get("unrendered") or []],
                          "checks": sorted({m.check for m in r["mismatches"]}),
                          "leads": sorted({lead.pattern for lead in r["leads"]}),
                          "statuses": sorted(f"{c.person_id}:{c.status}" for c in r["cases"]
                                             if c.status != "open")}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=1, ensure_ascii=False)
