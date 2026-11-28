"""Document reader: deterministic HTML/CSV/PDF parsing, LLM fallback, person resolution, cache."""

import io
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from pypdf import PdfWriter

from auditclue import reader
from auditclue.facts import Fact
from auditclue.models import Document
from auditclue.reader import normalise_amount, normalise_date, read_all, read_document

FIXTURES = Path(__file__).parent / "fixtures" / "documents"


@dataclass
class Person:
    person_id: str
    name: str


class FakePeople:
    """A tiny staff list. by_name is deliberately sloppy (substring) to prove the reader re-checks."""

    def __init__(self, *people: tuple[str, str]):
        self.people = [Person(pid, name) for pid, name in people]

    def by_id(self, person_id):
        return next((p for p in self.people if p.person_id == person_id), None)

    def by_name(self, name):
        return next((p for p in self.people if name.lower() in p.name.lower()), None)


PEOPLE = FakePeople(
    ("p-00294", "Bruno L. Caldworth"),
    ("p-00184", "Freya B. Winley"),
    ("p-00202", "Nico D. Garfield"),
    ("p-00169", "Mei P. Hartson"),
    ("p-00326", "Cyrus C. Halworth"),
)


class ExplodingLlm:
    def extract(self, parts, schema):
        raise AssertionError("the LLM must not be called for a document that parses in code")


class FakeLlm:
    def __init__(self, facts: list[dict]):
        self.facts = facts
        self.calls: list[list] = []

    def extract(self, parts, schema):
        self.calls.append(parts)
        return schema.model_validate({"facts": self.facts})


def fixture_doc(name_part: str, entry_ids=("GJ-2025-0000006",)) -> Document:
    path = next(FIXTURES.glob(f"*__{name_part}*"))
    document_id, filename = path.name.split("__", 1)
    content_type = {".html": "text/html", ".csv": "text/csv", ".pdf": "application/pdf"}[path.suffix]
    return Document(
        document_id=document_id, filename=filename, content_type=content_type, entry_ids=list(entry_ids), path=path
    )


def blank_pdf_doc(tmp_path: Path) -> Document:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    path = tmp_path / "doc-0000000000000000blank__rent_invoice-99.pdf"
    path.write_bytes(buffer.getvalue())
    return Document(
        document_id="doc-0000000000000000blank",
        filename="rent_invoice-99.pdf",
        content_type="application/pdf",
        entry_ids=["GJ-2025-0000099"],
        path=path,
    )


def only(facts: list[Fact], kind: str, **match) -> Fact:
    found = [f for f in facts if f.kind == kind and all(getattr(f, k) == v for k, v in match.items())]
    assert len(found) == 1, f"expected one {kind} {match}, got {found}"
    return found[0]


# --- normalisation --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, iso",
    [
        ("2025-01-02", "2025-01-02"),
        ("January 2, 2025", "2025-01-02"),
        ("2 January 2025", "2025-01-02"),
        ("24 April 2025", "2025-04-24"),
        ("09 Jul 1997", "1997-07-09"),
        ("02/05/2025", "2025-02-05"),
        ("2025-09-18 17:41", "2025-09-18T17:41"),
        ("2025-01", None),
        ("supplier-00040", None),
    ],
)
def test_normalise_date(text, iso):
    assert normalise_date(text) == iso


@pytest.mark.parametrize(
    "text, amount",
    [("3,229.20", "3229.20"), ("USD 3,229.20", "3229.20"), ("3229.20", "3229.20"), ("USD -3,407.13", "-3407.13"),
     ("30 days", None), ("100 percent", None)],
)
def test_normalise_amount(text, amount):
    assert normalise_amount(text) == amount


# --- HTML and CSV: deterministic, never the LLM ---------------------------------------------


def test_csv_and_html_parsed_without_llm(tmp_path):
    for part in ("purchase_order-6", "goods_receipt-6", "ap_voucher-6", "entry_change_history-12322",
                 "payee_setup", "journal_voucher-2033", "customer_master"):
        facts = read_document(fixture_doc(part), PEOPLE, ExplodingLlm(), cache_dir=tmp_path)
        assert facts, part
        assert all(f.source == "parser" for f in facts)


def test_purchase_order_facts():
    doc = fixture_doc("purchase_order-6")
    facts = read_document(doc, PEOPLE, None)
    requested = only(facts, "requested_by")
    assert (requested.subject_name, requested.person_id, requested.resolution) == (
        "Bruno L. Caldworth", "p-00294", "id")
    assert requested.label == "Requested by"
    assert requested.document_id == doc.document_id
    assert requested.doc_kind == "purchase_order"
    assert requested.entry_ids == ["GJ-2025-0000006"]
    assert requested.counterparty == "PO-60186"
    assert "Requested by" in requested.locator and "Bruno L. Caldworth (p-00294)" in requested.quote
    assert only(facts, "payment_terms").value == "30 days"
    assert only(facts, "amount", label="Order total").value == "3229.20"
    assert only(facts, "date", label="Order date").value == "2024-12-28"
    supplier = only(facts, "party", label="Supplier")
    assert supplier.subject_name == "Fenridge Legal Services Ltd"
    assert not [f for f in facts if f.label == "Delivery terms"]  # "None recorded" is empty
    line = only(facts, "line")
    assert line.details["Amount"] == "3229.20" and line.details["Item"] == "S00040-03"


def test_goods_receipt_dotted_list_and_empty_log():
    facts = read_document(fixture_doc("goods_receipt-6"), PEOPLE, None)
    accepted = only(facts, "received_by")
    assert accepted.person_id == "p-00294" and accepted.label == "Accepted by"
    assert only(facts, "date", label="Accepted on").value == "2025-01-02"
    assert not [f for f in facts if f.kind in ("logged_by", "line")]  # empty stores log


def test_ap_voucher_cells():
    facts = read_document(fixture_doc("ap_voucher-6"), PEOPLE, None)
    supplier = only(facts, "party", label="Supplier")
    assert (supplier.subject_name, supplier.value) == ("Fenridge Legal Services Ltd", "supplier-00040")
    assert only(facts, "amount", label="Invoice amount").value == "3229.20"
    assert not [f for f in facts if f.kind == "overridden_by"]
    assert only(facts, "field", label="Duplicate check result").value == "clear"


def test_registry_owners_and_directors():
    facts = read_document(fixture_doc("registry_extract-REG-98965561"), PEOPLE, None)
    owners = [f for f in facts if f.kind == "owner_of"]
    assert sorted((f.subject_name, f.value) for f in owners) == [
        ("Anton W. Caldley", "33 percent"), ("Leslie C. Marlwood", "34 percent"), ("Lucas T. Halby", "33 percent")]
    assert all(f.counterparty == "Fenridge Legal Services Ltd" and f.person_id is None for f in owners)
    assert owners[0].label == "Name" and "Shareholders" in owners[0].locator
    assert owners[0].date == "2016-01-31"
    director = only(facts, "director")
    assert (director.subject_name, director.value) == ("Anton W. Caldley", "director")

    boxed = read_document(fixture_doc("registry_extract-REGX-78720684"), PEOPLE, None)
    assert only(boxed, "date", label="Incorporated on").value == "2008-09-29"
    assert only(boxed, "field", label="Registration number").value == "REGX-78720684"
    assert only(boxed, "owner_of").counterparty == "Fenford Bank Corp"


def test_change_history_csv():
    facts = read_document(fixture_doc("entry_change_history-12322"), PEOPLE, None)
    change = only(facts, "changed_by", value="payroll_status")
    assert (change.subject_name, change.person_id, change.resolution) == ("Jonas W. Caldfield", "p-00151", "id")
    assert change.counterparty == "p-00317"
    assert change.date == "2025-03-31"
    assert change.details["Old value"] == "leaver" and change.details["New value"] == "active"
    assert change.details["Changed at"] == "2025-03-31T16:32"
    approvals = [f for f in facts if f.kind == "approved_by"]
    assert sorted(f.subject_name for f in approvals) == ["Aisha T. Pemson", "Rafael B. Radson"]
    assert all("HR actions on the employee record" in f.locator for f in approvals)
    assert only(facts, "field", label="Records").value == "GJ-2025-0012322, p-00317"


def test_journal_voucher_system_preparer():
    facts = read_document(fixture_doc("journal_voucher-2033"), PEOPLE, None)
    assert only(facts, "prepared_by").subject_name == "SYSTEM"
    assert not [f for f in facts if f.kind in ("approved_by", "approval_recorded_by")]


def test_customer_master_single_row_table():
    facts = read_document(fixture_doc("customer_master"), PEOPLE, None)
    rep = only(facts, "sales_rep")
    assert rep.subject_name == "Dev B. Greenley" and rep.counterparty == "customer-000561"
    assert only(facts, "bank_account").value == "ACCT-153797469321"
    assert only(facts, "payment_terms").value == "30"


def test_payslip_primary_person_and_inline_header():
    facts = read_document(fixture_doc("payslip-2034"), PEOPLE, None)
    employee = only(facts, "employee", locator='party "Employee"')
    assert (employee.subject_name, employee.person_id, employee.resolution) == ("Alex N. Blackton", "p-00023", "id")
    paid_to = only(facts, "payee_account")
    assert paid_to.value == "ACCT-381911530995" and paid_to.person_id == "p-00023"
    assert only(facts, "date", label="Pay date").value == "2025-01-27"
    assert only(facts, "amount", label="Net pay").value == "3157.63"


def test_supplier_invoice_inline_header_and_receipt():
    facts = read_document(fixture_doc("supplier_invoice-328"), PEOPLE, None)
    assert only(facts, "field", label="No.").value == "690409"
    assert only(facts, "date", label="Date").value == "2024-12-31"
    assert only(facts, "issuer").subject_name == "Belley Seals Co"
    receipt = read_document(fixture_doc("expense_receipt-12954.2"), PEOPLE, None)
    assert only(receipt, "amount", label="Total").value == "71.36"
    assert only(receipt, "issuer").subject_name == "Drivewell Car Rental"


# --- person resolution ----------------------------------------------------------------------


def test_unknown_person_kept_unmatched():
    holder = only(read_document(fixture_doc("account_holder"), PEOPLE, None), "account_holder")
    assert (holder.subject_name, holder.person_id, holder.resolution) == ("Freya B. Winley", "p-00184", "name")
    assert holder.counterparty == "ACCT-630742710076"

    owners = [f for f in read_document(fixture_doc("registry_extract-REG-98965561"), PEOPLE, None)
              if f.kind == "owner_of"]
    assert all(f.person_id is None and f.resolution is None for f in owners)

    resolve = reader.PersonResolver(PEOPLE)
    assert resolve("  freya   b. WINLEY ") == ("Freya B. Winley", "p-00184", "name")
    assert resolve("Freya Winley") == ("Freya Winley", None, None)  # no fuzzy matching
    assert resolve("Winley") == ("Winley", None, None)  # the sloppy by_name is re-checked
    assert resolve("Someone Else (p-99999)") == ("Someone Else", "p-99999", "id")  # written ID wins


# --- correspondence -------------------------------------------------------------------------


def test_correspondence_messages_without_llm(tmp_path):
    doc = fixture_doc("entry_correspondence-21317")
    facts = read_document(doc, PEOPLE, None, cache_dir=tmp_path)
    sent = [f for f in facts if f.kind == "sent_message"]
    assert len(sent) == 3
    first = sent[0]
    assert (first.subject_name, first.person_id, first.counterparty) == ("Mei P. Hartson", "p-00169",
                                                                          "Nico D. Garfield (p-00202)")
    assert first.date == "2025-06-19" and first.details["Subject"] == "Claim query employee 452148"
    assert "One receipt total differs" in first.quote
    received = [f for f in facts if f.kind == "received_message"]
    assert received[0].person_id == "p-00202"
    cached = json.loads((tmp_path / f"{doc.document_id}.json").read_text())
    assert cached["llm_pending"] is True


def test_correspondence_statements_via_llm(tmp_path):
    llm = FakeLlm([
        {"kind": "statement", "subject_name": "Nico D. Garfield", "quote": "Keyed in error on my side.",
         "value": "admits keying error and offers to repay", "message_index": 2},
        {"kind": "statement", "subject_name": "Nico D. Garfield", "quote": "I signed for all of it.",
         "value": "invented", "message_index": 2},
    ])
    facts = read_document(fixture_doc("entry_correspondence-21317"), PEOPLE, llm, cache_dir=tmp_path)
    statements = [f for f in facts if f.kind == "statement"]
    assert len(statements) == 1  # the quote not found in the document is dropped
    statement = statements[0]
    assert statement.source == "llm" and statement.person_id == "p-00202" and statement.resolution == "id"
    assert statement.locator == "msg 2 body" and statement.date == "2025-06-20"
    assert len(llm.calls) == 1
    prompt_text = " ".join(str(part) for part in llm.calls[0])
    assert "Keyed in error on my side." in prompt_text


# --- PDF ------------------------------------------------------------------------------------


def test_text_pdf_parsed_without_llm():
    facts = read_document(fixture_doc("wire_instruction-24"), PEOPLE, ExplodingLlm())
    prepared = only(facts, "prepared_by")
    assert (prepared.subject_name, prepared.person_id) == ("Cyrus C. Halworth", "p-00326")
    assert prepared.locator.startswith("page 1")
    assert only(facts, "approved_by").subject_name == "Jordan G. Thornbrook"
    assert only(facts, "payee_account").value == "ACCT-707238105919"
    assert only(facts, "beneficiary").subject_name == "Havford Security Inc"
    assert only(facts, "date", label="Value date").value == "2025-01-02"
    assert only(facts, "amount", label="AMOUNT").value == "65269.74"


def test_registry_pdf_tables():
    facts = read_document(fixture_doc("registry_extract-REG-12480740"), PEOPLE, ExplodingLlm())
    owners = [f for f in facts if f.kind == "owner_of"]
    assert sorted(f.subject_name for f in owners) == ["Laura C. Halby", "Maria J. Winmore", "Tariq W. Cromworth"]
    assert all(f.counterparty == "Wexley Consulting Co" for f in owners)
    assert not [f for f in facts if f.kind == "director"]
    assert only(facts, "date", label="INCORPORATED ON").value == "2021-03-23"


def test_pdf_goes_to_llm_and_facts_get_document_id(tmp_path):
    doc = blank_pdf_doc(tmp_path)
    llm = FakeLlm([
        {"kind": "approved_by", "subject_name": "Bruno L. Caldworth", "label": "Approved by",
         "quote": "Approved by Bruno L. Caldworth", "value": None},
        {"kind": "not_a_kind", "subject_name": None, "quote": "Total due USD 1,000.00", "label": "Total due",
         "value": "USD 1,000.00"},
    ])
    facts = read_document(doc, PEOPLE, llm, cache_dir=tmp_path / "facts")
    assert len(llm.calls) == 1
    assert {f.document_id for f in facts} == {doc.document_id}
    assert {f.doc_kind for f in facts} == {"rent_invoice"}
    assert all(f.entry_ids == ["GJ-2025-0000099"] and f.source == "llm" for f in facts)
    approved = only(facts, "approved_by")
    assert approved.person_id == "p-00294" and approved.resolution == "name"
    assert only(facts, "field").value == "1000.00"  # unknown kinds fall back to field, values normalised


def test_unparsed_pdf_without_llm_is_pending(tmp_path):
    doc = blank_pdf_doc(tmp_path)
    assert read_document(doc, PEOPLE, None, cache_dir=tmp_path / "facts") == []
    cached = json.loads((tmp_path / "facts" / f"{doc.document_id}.json").read_text())
    assert cached["llm_pending"] is True


# --- cache and read_all ---------------------------------------------------------------------


def test_facts_are_cached(tmp_path, monkeypatch):
    doc = blank_pdf_doc(tmp_path)
    cache = tmp_path / "facts"
    llm = FakeLlm([{"kind": "amount", "label": "Total", "quote": "Total 5.00", "value": "5.00"}])
    first = read_document(doc, PEOPLE, llm, cache_dir=cache)
    second = read_document(doc, PEOPLE, llm, cache_dir=cache)
    assert len(llm.calls) == 1
    assert first == second
    stored = json.loads((cache / f"{doc.document_id}.json").read_text())
    assert stored["reader_version"] == reader.READER_VERSION
    assert not list(cache.glob("*.tmp"))

    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    read_document(doc, PEOPLE, llm, cache_dir=cache)
    assert len(llm.calls) == 2  # a new reader version invalidates the cache

    # entry_ids come from the current document, not the cache
    later = doc.model_copy(update={"entry_ids": ["GJ-2025-0000099", "GJ-2025-0000100"]})
    assert read_document(later, PEOPLE, llm, cache_dir=cache)[0].entry_ids == later.entry_ids


def test_read_all_uses_log_without_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    documents = tmp_path / "practice" / "documents"
    documents.mkdir(parents=True)
    log = []
    for part, entry in (("purchase_order-6", "GJ-2025-0000006"), ("account_holder", "GJ-2025-0000006"),
                        ("account_holder", "GJ-2025-0012322")):
        doc = fixture_doc(part)
        (documents / doc.path.name).write_bytes(doc.path.read_bytes())
        log.append({"entry_ids": [entry], "units": 1, "status": "ready", "documents": [
            {"document_id": doc.document_id, "filename": doc.filename, "content_type": doc.content_type,
             "download_path": f"/api/practice/documents/{doc.document_id}", "sha256": None}]})
    state = tmp_path / "practice" / "state"
    state.mkdir()
    (state / "pbc.jsonl").write_text("".join(json.dumps(line) + "\n" for line in log))

    facts = read_all("practice", PEOPLE)
    holder = only(facts, "account_holder")
    assert holder.entry_ids == ["GJ-2025-0000006", "GJ-2025-0012322"]
    assert len(list((state / "facts").glob("*.json"))) == 2

    reader.main(["practice", "--no-llm"])
    out = capsys.readouterr().out
    assert "purchase_order" in out and "requested_by" in out


def test_household_row_is_not_attributed_to_the_employee():
    facts = read_document(fixture_doc("personnel_file-p-00317"), PEOPLE, None)
    contact = only(facts, "household_contact")
    assert contact.subject_name == "Leslie G. Carrworth" and contact.value == "spouse"
    assert contact.details["Address"] == "7723 Granary Street; Brightwater"
    contact_address = only(facts, "address", label="Address")
    assert contact_address.person_id is None  # the contact's address, not the employee's
    home = only(facts, "address", label="Home address")
    assert (home.person_id, home.value) == ("p-00317", "9067 Weaver Road; Wexcombe")


def test_stores_log_row_and_identifiers_are_not_amounts():
    facts = read_document(fixture_doc("goods_receipt-328"), PEOPLE, None)
    logged = only(facts, "logged_by")
    assert logged.subject_name == "Tara C. Hartwood" and logged.details["Bay"] == "BAY-20"
    assert only(facts, "field", label="Bay").value == "BAY-20"


def test_pdf_glued_columns_are_split():
    facts = read_document(fixture_doc("payslip-12322"), PEOPLE, ExplodingLlm())
    assert only(facts, "amount", label="Gross pay").value == "4374.83"
    assert only(facts, "employee").person_id == "p-00317"


def test_ledger_account_names_are_not_bank_accounts():
    facts = read_document(fixture_doc("journal_voucher-2033"), PEOPLE, None)
    assert not [f for f in facts if f.kind == "bank_account"]
    assert [f.details["Account"] for f in facts if f.kind == "line"][0] == "CASH 002 Payroll bank account"


def test_llm_failure_keeps_parsed_facts_and_leaves_document_pending(tmp_path, capsys):
    class BrokenLlm:
        def extract(self, parts, schema):
            raise ValueError("404 model not found")

    doc = fixture_doc("entry_correspondence-21317")
    facts = read_document(doc, PEOPLE, BrokenLlm(), cache_dir=tmp_path)
    assert len([f for f in facts if f.kind == "sent_message"]) == 3
    assert json.loads((tmp_path / f"{doc.document_id}.json").read_text())["llm_pending"] is True
    assert "ValueError" in capsys.readouterr().err
