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
    # written ID kept; the small fake staff list does not know p-00151, so it is flagged, not accepted
    assert (change.subject_name, change.person_id, change.resolution) == ("Jonas W. Caldfield", "p-00151",
                                                                           "id_unknown")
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
    assert (employee.subject_name, employee.person_id, employee.resolution) == ("Alex N. Blackton", "p-00023",
                                                                                 "id_unknown")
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
    assert resolve("Someone Else (p-99999)") == ("Someone Else", "p-99999", "id_unknown")  # kept, flagged
    assert resolve("Freya B. Winley (p-00294)") == ("Freya B. Winley", "p-00294", "id_name_mismatch")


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
    # the wrapped `Purpose` makes this PDF pending for the LLM (controller ruling); read it offline here
    facts = read_document(fixture_doc("wire_instruction-24"), PEOPLE, None)
    prepared = only(facts, "prepared_by")
    assert (prepared.subject_name, prepared.person_id) == ("Cyrus C. Halworth", "p-00326")
    assert prepared.locator.startswith("page 1")
    assert only(facts, "approved_by").subject_name == "Jordan G. Thornbrook"
    assert only(facts, "payee_account").value == "ACCT-707238105919"
    assert only(facts, "beneficiary").subject_name == "Havford Security Inc"
    assert only(facts, "date", label="Value date").value == "2025-01-02"
    assert only(facts, "amount", label="AMOUNT").value == "65269.74"


def test_registry_pdf_tables():
    facts = read_document(fixture_doc("registry_extract-REG-12480740"), PEOPLE, None)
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
    assert read_document(doc, PEOPLE, llm, cache_dir=cache) == first  # LLM facts of the same file are reused
    assert len(llm.calls) == 1
    assert json.loads((cache / f"{doc.document_id}.json").read_text())["reader_version"] == reader.READER_VERSION
    doc.path.write_bytes(doc.path.read_bytes() + b"\n%changed")
    read_document(doc, PEOPLE, llm, cache_dir=cache)
    assert len(llm.calls) == 2  # a changed file is read again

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
    facts = read_document(fixture_doc("payslip-12322"), PEOPLE, None)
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


# --- fix round 1: reviewer probes as regression tests ---------------------------------------

STAFF = FakePeople(("p-00001", "Ann B. Example"), ("p-00002", "Bob C. Sample"))


def make_doc(tmp_path: Path, name: str, text: str, content_type: str = "") -> Document:
    path = tmp_path / name
    path.write_text(text)
    return Document(document_id="doc-" + name.split(".")[0], filename=name, path=path, content_type=content_type,
                    entry_ids=["E1"])


PERSONNEL_PROBE = """<html><head><title>Personnel file 1</title></head><body><table class="kv">
<tr><th>Employee</th><td>Ann B. Example</td></tr><tr><th>Person ID</th><td>p-00001</td></tr></table>
<section><h3>Dependants</h3><table class="lines"><tr><th>Name</th><th>Relationship</th></tr>
<tr><td>John Q. Other</td><td>son</td></tr></table></section>
<section><h3>Previous employees in role</h3><table class="lines"><tr><th>Employee</th><th>Until</th></tr>
<tr><td>Bob C. Sample</td><td>2024-01-01</td></tr><tr><td>Carl X. Gone</td><td>2023-01-01</td></tr></table></section>
</body></html>"""


def test_bare_names_in_tables_never_inherit_the_document_person_id(tmp_path):
    facts = read_document(make_doc(tmp_path, "personnel_file-p-00001.html", PERSONNEL_PROBE), STAFF, None)
    header = only(facts, "employee", label="Employee", locator='table.kv row "Employee"')
    assert (header.person_id, header.resolution) == ("p-00001", "id")
    in_table = {f.subject_name: f for f in facts if f.kind == "employee" and f.locator.startswith("lines")}
    assert (in_table["Bob C. Sample"].person_id, in_table["Bob C. Sample"].resolution) == ("p-00002", "name")
    assert (in_table["Carl X. Gone"].person_id, in_table["Carl X. Gone"].resolution) == (None, None)
    assert not [f for f in facts if f.person_id == "p-00001" and "John Q. Other" in (f.quote or "")
                and f.kind in ("employee", "field") and f.subject_name == "John Q. Other"]
    assert all(f.subject_name != "John Q. Other" or f.person_id is None for f in facts)


THING_PROBE = """<html><head><title>Thing T-1</title></head><body><table class="kv">
<tr><th>Requested by</th><td>Ann B. Example (p-00001)</td></tr>
<tr><th>Reviewed by</th><td>Ann B. Example (p-00001)</td></tr>
<tr><th>Second approver</th><td>Bob C. Sample (p-00002)</td></tr>
<tr><th>Approved by</th><td>Ann Example</td></tr>
<tr><th>Released by</th><td>Zed Q. Nobody (p-77777)</td></tr>
<tr><th>Prepared by</th><td>Ann B. Example (p-00001); Bob C. Sample (p-00002)</td></tr>
</table></body></html>"""


def test_unlisted_labels_keep_the_person_link_and_multiple_people_split(tmp_path):
    facts = read_document(make_doc(tmp_path, "thing-1.html", THING_PROBE), STAFF, None)
    reviewed = only(facts, "field", label="Reviewed by")
    assert (reviewed.subject_name, reviewed.person_id, reviewed.resolution) == ("Ann B. Example", "p-00001", "id")
    assert only(facts, "field", label="Second approver").person_id == "p-00002"
    assert only(facts, "approved_by").person_id is None  # "Ann Example" is not an exact staff name
    released = only(facts, "released_by")
    assert (released.person_id, released.resolution) == ("p-77777", "id_unknown")
    prepared = sorted((f.subject_name, f.person_id) for f in facts if f.kind == "prepared_by")
    assert prepared == [("Ann B. Example", "p-00001"), ("Bob C. Sample", "p-00002")]


def test_csv_unlisted_person_column_gives_a_fact_per_cell(tmp_path):
    text = """Record,Review log\nSource,Co\nJournal entry,GJ-2025-0000009\n\nStep,Reviewed by,Approved by,On
1,Ann B. Example (p-00001),Bob C. Sample (p-00002),2025-01-02
2,Bob C. Sample (p-00002),Ann B. Example (p-00001),2025-01-03
"""
    facts = read_document(make_doc(tmp_path, "review_log-9.csv", text), STAFF, None)
    reviewed = sorted((f.person_id, f.date) for f in facts if f.label == "Reviewed by")
    assert reviewed == [("p-00001", "2025-01-02"), ("p-00002", "2025-01-03")]
    assert len([f for f in facts if f.kind == "approved_by"]) == 2


def test_change_columns_in_any_order(tmp_path):
    vendor = """Record,Supplier bank detail change notices\nSource,Co\nSupplier ID,supplier-00001\nSupplier,Acme Ltd

Effective on,New remittance account,Reason given,Changed by
2025-02-03,ACCT-111,Supplier letter,Ann B. Example (p-00001)\n2025-03-04,ACCT-222,Phone call,Bob C. Sample
"""
    facts = read_document(make_doc(tmp_path, "vendor_change_history-supplier-1.csv", vendor), STAFF, None)
    changes = sorted((f.person_id, f.resolution) for f in facts if f.kind == "changed_by")
    assert changes == [("p-00001", "id"), ("p-00002", "name")]
    history = """Record,Change history\nSource,Co\nJournal entry,GJ-2025-0000009

Record,Record type,Field,Old value,New value,Changed by,Changed at
p-00002,people,leave_date,2025-03-30,2025-04-30,Ann B. Example (p-00001),2025-05-01 10:00
"""
    change = only(read_document(make_doc(tmp_path, "entry_change_history-9.csv", history), STAFF, None),
                  "changed_by")
    assert (change.date, change.counterparty, change.value) == ("2025-05-01", "p-00002", "leave_date")


REGISTRY_PDF_PROBE = """            REGISTRAR
                                                            Registration number REG-1
ENTITY                                                         Acme Co
LEGAL FORM                                               Corporation
                                                                            SHAREHOLDERS
  NAME                                                                          HOLDING                     SINCE
  Laura C. Halby                                                                33 percent                  23 Mar 2021
  Maria J. Winmore-Castellanos de la                                            33 percent                  23 Mar 2021
  Fuente
  Tariq W. Cromworth                                                            34 percent                  23 Mar 2021
  Ann B. Example                                                                                            23 Mar 2021
  Bob C. Sample                                                                 10 percent                  23 Mar 2021
"""

WIRE_PDF_PROBE = """   Bank                                Wire instruction
   Prepared by          Ann B. Example (p-00001)                Approved by         Bob C. Sample (p-00002)
   Released by
   Bob C. Sample (p-00002)
   Value date 03/04/2025        Beneficiary name     Acme Holdings
   AMOUNT
   USD 65,269.74
   Reviewed by      Ann B. Example (p-00001)
"""


def fake_pdf(tmp_path, monkeypatch, name, text):
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [text])
    path = tmp_path / name
    path.write_bytes(b"%PDF-1.4 probe " + name.encode())
    return Document(document_id="doc-" + name.split(".")[0], filename=name, path=path,
                    content_type="application/pdf", entry_ids=["E1"])


def test_pdf_table_keeps_every_row_and_joins_wrapped_cells(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-1.pdf", REGISTRY_PDF_PROBE)
    facts = read_document(doc, STAFF, None, cache_dir=tmp_path / "facts")
    owners = {f.subject_name: f.value for f in facts if f.kind == "owner_of"}
    assert owners == {"Laura C. Halby": "33 percent", "Maria J. Winmore-Castellanos de la Fuente": "33 percent",
                      "Tariq W. Cromworth": "34 percent", "Ann B. Example": None, "Bob C. Sample": "10 percent"}
    assert all(f.counterparty == "Acme Co" for f in facts if f.kind == "owner_of")
    cached = json.loads((tmp_path / "facts" / f"{doc.document_id}.json").read_text())
    assert cached["parse_warnings"] and cached["llm_pending"] is True  # a joined cell is checked by the LLM


def test_pdf_unlisted_label_lone_label_and_person_link(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "wire_instruction-1.pdf", WIRE_PDF_PROBE)
    facts = read_document(doc, STAFF, None)
    assert only(facts, "field", label="Reviewed by").person_id == "p-00001"
    assert only(facts, "released_by").person_id == "p-00002"
    assert only(facts, "prepared_by").person_id == "p-00001"
    assert only(facts, "approved_by").person_id == "p-00002"
    assert only(facts, "date", label="Value date").value == "2025-03-04"
    assert only(facts, "amount", label="AMOUNT").value == "65269.74"


def test_rent_invoice_pdf_issuer_and_date():
    facts = read_document(fixture_doc("rent_invoice-17"), PEOPLE, None)  # pending: the wrapped `Premises`
    issuer = only(facts, "issuer")
    assert issuer.subject_name == "Braxington Properties LLC" and issuer.value == "REGX-54612258"
    assert only(facts, "date", label="DATE").value == "2025-01-02"
    assert only(facts, "field", label="Premises").value == "Vacuum test facility (SITE-04), 664 Station Lane, Dunmore"
    assert only(facts, "amount", label="Total due").value == "17000.00"


def test_contract_file_pdfs_name_the_counterparty():
    for part, name in (("supplier_contract_file-supplier-00243", "Wexley Consulting Co"),
                       ("contract_file-customer-000641", "Quorridge Mining Consortium Inc")):
        facts = read_document(fixture_doc(part), PEOPLE, None)
        assert name in {f.subject_name for f in facts if f.kind == "party"}, part


def test_payslip_pdf_earnings_lines_are_kept():
    facts = read_document(fixture_doc("payslip-12322"), PEOPLE, None)
    assert only(facts, "amount", label="Severance pay").value == "4374.83"
    assert only(facts, "amount", label="Tax and contributions withheld").value == "962.46"
    assert only(facts, "issuer").subject_name == "Anron Manufacturing, Inc."


def test_staff_list_change_is_not_hidden_by_the_cache(tmp_path, capsys):
    text = ('<html><head><title>Account holder ACCT-1</title></head><body><table class="kv">'
            '<tr><th>Account</th><td>ACCT-1</td></tr><tr><th>Account holder</th><td>Ann B. Example</td></tr>'
            '<tr><th>Bank</th><td>X Bank</td></tr></table></body></html>')
    doc = make_doc(tmp_path, "account_holder-ACCT-1.html", text, "text/html")
    cache = tmp_path / "cache"
    empty = reader.StaffDirectory.load(tmp_path / "missing.csv")
    assert "staff" in capsys.readouterr().err.lower()
    assert only(read_document(doc, empty, None, cache_dir=cache), "account_holder").person_id is None
    holder = only(read_document(doc, STAFF, None, cache_dir=cache), "account_holder")
    assert (holder.person_id, holder.resolution) == ("p-00001", "name")


def test_logged_by_counterparty_is_the_document_reference():
    logged = only(read_document(fixture_doc("goods_receipt-328"), PEOPLE, None), "logged_by")
    assert logged.counterparty == "PO-60252"


def test_receipt_counterparty_is_the_receipt_number():
    facts = read_document(fixture_doc("expense_receipt-12954.2"), PEOPLE, None)
    assert {f.counterparty for f in facts} == {"R8034601"}


def test_claim_lines_give_amounts_per_merchant():
    facts = read_document(fixture_doc("claim_form-12954"), PEOPLE, None)
    lines = {f.counterparty: f for f in facts if f.kind == "amount" and f.label == "Claimed"}
    assert lines["Drivewell Car Rental"].value == "96.58" and lines["Drivewell Car Rental"].date == "2025-04-05"
    assert set(lines) == {"Paper and Ink", "Drivewell Car Rental", "Skyline Air"}
    assert all(f.label for f in facts if f.kind == "line")


def test_message_statements_are_statements_by_the_sender(tmp_path):
    llm = FakeLlm([{"kind": "approved_by", "subject_name": "Someone Else", "quote": "Keyed in error on my side.",
                    "value": "x", "message_index": 2}])
    facts = read_document(fixture_doc("entry_correspondence-21317"), PEOPLE, llm, cache_dir=tmp_path)
    statement = only(facts, "statement")
    assert (statement.subject_name, statement.person_id) == ("Nico D. Garfield", "p-00202")


def test_textless_document_llm_facts_are_marked_unverified(tmp_path):
    llm = FakeLlm([{"kind": "amount", "label": "Total", "quote": "Total 5.00", "value": "5.00"}])
    facts = read_document(blank_pdf_doc(tmp_path), PEOPLE, llm)
    assert only(facts, "amount").unverified_quote is True


def test_new_reader_version_keeps_llm_facts_without_a_call(tmp_path, monkeypatch):
    doc = fixture_doc("entry_correspondence-21317")
    llm = FakeLlm([{"kind": "statement", "subject_name": "Nico D. Garfield", "quote": "Keyed in error on my side.",
                    "value": "admits a keying error", "message_index": 2}])
    read_document(doc, PEOPLE, llm, cache_dir=tmp_path)
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    facts = read_document(doc, PEOPLE, None, cache_dir=tmp_path)
    assert only(facts, "statement").quote == "Keyed in error on my side."
    cached = json.loads((tmp_path / f"{doc.document_id}.json").read_text())
    assert cached["reader_version"] == reader.READER_VERSION and cached["llm_pending"] is False
    assert len(llm.calls) == 1


def test_person_mention_counts_occurrences_not_ids(tmp_path):
    text = ('<html><head><title>Note N-1</title></head><body><table class="kv"><tr><th>Requested by</th>'
            '<td>Ann B. Example (p-00001)</td></tr></table><p>Countersigned: Ann B. Example (p-00001) and'
            ' Bob C. Sample (p-00002)</p></body></html>')
    facts = read_document(make_doc(tmp_path, "note-1.html", text, "text/html"), STAFF, None)
    assert sorted(f.person_id for f in facts if f.kind == "person_mention") == ["p-00001", "p-00002"]


def test_resolver_never_returns_an_id_for_text_with_several_people():
    resolve = reader.PersonResolver(STAFF)
    assert resolve("Ann B. Example (p-00001); Bob C. Sample (p-00002)")[1:] == (None, None)
    assert resolve("Ann B. Example (p-00001) and Bob C. Sample")[1:] == (None, None)


def test_one_row_table_naming_someone_is_not_attributed_to_the_employee(tmp_path):
    facts = read_document(make_doc(tmp_path, "personnel_file-p-00001.html", PERSONNEL_PROBE), STAFF, None)
    dependant = [f for f in facts if "Dependants" in f.locator]
    assert dependant and all(f.person_id is None for f in dependant)


# --- fix round 2: PDF continuation, tables across pages, reconciliation ----------------------

from auditclue.reader_pdf import pdf_pages as real_pdf_pages  # noqa: E402

STAFF2 = FakePeople(("p-00001", "Ann B. Example"), ("p-00002", "Bob C. Sample"), ("p-00005", "Maria de la Fuente"),
                    ("p-00006", "Élodie Martin"))


CLERK_BOB = "Payroll clerk" + " " * 15 + "Bob C. Sample (p-00002)"


def payslip_text(*subs):
    text = real_pdf_pages(next(FIXTURES.glob("*__payslip-12322.pdf")))[0]
    for old, new in subs:
        assert old in text, old
        text = text.replace(old, new)
    return text


def read_cached(tmp_path, doc):
    return json.loads((tmp_path / "facts" / f"{doc.document_id}.json").read_text())


def test_pdf_unlisted_label_row_is_not_glued_under_an_actor_value(tmp_path, monkeypatch):
    text = payslip_text(("Pay period                  2025-04", "Approved by                 Ann B. Example (p-00001)"),
                        ("Pay type                    severance", CLERK_BOB))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-2.pdf", text), STAFF, None)
    assert [(f.subject_name, f.person_id) for f in facts if f.kind == "approved_by"] == [("Ann B. Example", "p-00001")]
    clerk = only(facts, "field", label="Payroll clerk")
    assert (clerk.subject_name, clerk.person_id) == ("Bob C. Sample", "p-00002")


def test_pdf_bare_names_in_a_label_grid_stay_separate(tmp_path, monkeypatch):
    text = payslip_text(("Pay period                  2025-04", "Approved by                 Ann B. Example"),
                        ("Pay type                    severance", "Payroll clerk               Bob C. Sample"))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-4.pdf", text), STAFF, None)
    approved = only(facts, "approved_by")
    assert (approved.subject_name, approved.person_id, approved.resolution) == ("Ann B. Example", "p-00001", "name")
    assert only(facts, "field", label="Payroll clerk").value == "Bob C. Sample"


def test_pdf_value_is_not_continued_by_a_labelled_row(tmp_path, monkeypatch):
    text = payslip_text(("Pay type                    severance", CLERK_BOB))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-3.pdf", text), STAFF, None)
    period = only(facts, "field", label="Pay period")
    assert (period.value, period.person_id) == ("2025-04", "p-00317")  # the payslip's employee, not Bob
    assert only(facts, "field", label="Payroll clerk").person_id == "p-00002"


def test_warned_pdf_is_pending_and_its_joined_value_needs_review(tmp_path):
    doc = fixture_doc("rent_invoice-17")
    facts = read_document(doc, PEOPLE, None, cache_dir=tmp_path / "facts")
    premises = only(facts, "field", label="Premises")
    assert premises.value == "Vacuum test facility (SITE-04), 664 Station Lane, Dunmore" and premises.needs_review
    assert only(facts, "issuer").needs_review  # fix round 1 (R2): a letterhead issuer waits for Gemini too
    cached = read_cached(tmp_path, doc)
    assert cached["llm_pending"] is True and cached["parse_warnings"]


REG_HEAD = """            REGISTRAR OF COMPANIES
                                                            Registration number REG-1

ENTITY                                                         Acme Co

STATUS                                                        active

                                                                            SHAREHOLDERS

""" + "  " + "NAME".ljust(60) + "ROLE".ljust(34) + "HOLDING".ljust(49) + "SINCE\n"


def reg_row(name, role, holding, since):
    return "  " + name.ljust(60) + role.ljust(34) + holding.ljust(49) + since + "\n"


FOOT = "\n\nSynthetic challenge record                                                         Page {} of 2\n"


def owners_of(facts):
    return {f.subject_name: f for f in facts if f.kind == "owner_of"}


def test_pdf_table_continues_across_a_page_break(tmp_path, monkeypatch):
    page1 = (REG_HEAD + "\n" + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021") + "\n"
             + reg_row("Maria J. Winmore-Castellanos de la", "Senior managing", "33 percent", "23 Mar 2021")
             + reg_row("Fuente", "clerk", "", "") + "\n"
             + reg_row("Ann B. Example", "Treasurer", "10 percent", "23 Mar 2021") + FOOT.format(1))
    page2 = ("\n\n" + reg_row("Bob C. Sample (p-00002)", "Treasurer", "14 percent", "23 Mar 2021") + "\n"
             + reg_row("Carl X. Gone", "Treasurer", "10 percent", "23 Mar 2021") + FOOT.format(2))
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [page1, page2])
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-1.pdf", "")
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [page1, page2])
    facts = read_document(doc, STAFF, None, cache_dir=tmp_path / "facts")
    owners = owners_of(facts)
    assert set(owners) == {"Laura C. Halby", "Maria J. Winmore-Castellanos de la Fuente", "Ann B. Example",
                           "Bob C. Sample", "Carl X. Gone"}
    assert (owners["Bob C. Sample"].person_id, owners["Bob C. Sample"].resolution) == ("p-00002", "id")
    assert owners["Bob C. Sample"].counterparty == "Acme Co" and owners["Bob C. Sample"].needs_review
    assert owners["Maria J. Winmore-Castellanos de la Fuente"].needs_review
    assert owners["Laura C. Halby"].needs_review  # round 3: no PDF person is established before Gemini agrees
    maria_role = owners["Maria J. Winmore-Castellanos de la Fuente"].details["ROLE"]
    assert maria_role == "Senior managing clerk"
    assert read_cached(tmp_path, doc)["llm_pending"] is True


def test_pdf_repeated_header_keeps_the_section_title(tmp_path, monkeypatch):
    page1 = REG_HEAD + "\n" + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021") + FOOT.format(1)
    page2 = (REG_HEAD.splitlines()[-1] + "\n\n" + reg_row("Bob C. Sample (p-00002)", "Treasurer", "14 percent",
             "23 Mar 2021") + "\n" + reg_row("Carl X. Gone", "Treasurer", "10 percent", "23 Mar 2021"))
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-2.pdf", "")
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [page1, page2])
    owners = owners_of(read_document(doc, STAFF, None))
    assert set(owners) == {"Laura C. Halby", "Bob C. Sample", "Carl X. Gone"}
    assert all(f.counterparty == "Acme Co" for f in owners.values())


def test_pdf_id_on_a_continuation_line_and_a_one_cell_person_row(tmp_path, monkeypatch):
    text = (REG_HEAD + "\n" + reg_row("Maria J. Winmore-Castellanos de la", "Treasurer", "33 percent", "23 Mar 2021")
            + reg_row("Fuente (p-00005)", "", "", "") + "\n"
            + reg_row("Ann B. Example (p-00001)", "Treasurer", "10 percent", "23 Mar 2021")
            + reg_row("Bob C. Sample (p-00002)", "", "", ""))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-3.pdf", text), STAFF, None)
    owners = owners_of(facts)
    assert owners["Maria J. Winmore-Castellanos de la Fuente"].person_id == "p-00005"
    assert "Fuente" not in owners
    assert owners["Ann B. Example"].person_id == "p-00001" and owners["Ann B. Example"].value == "10 percent"
    assert owners["Bob C. Sample"].person_id == "p-00002" and owners["Bob C. Sample"].needs_review


def test_pdf_single_spaced_wrapped_cell_and_empty_first_cell(tmp_path, monkeypatch):
    text = (REG_HEAD + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021")
            + reg_row("Ann B. Example", "Senior managing", "33 percent", "23 Mar 2021") + reg_row("", "clerk", "", "")
            + reg_row("Bob C. Sample", "Treasurer", "34 percent", "23 Mar 2021"))
    owners = owners_of(read_document(fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-4.pdf", text), STAFF,
                                     None))
    assert set(owners) == {"Laura C. Halby", "Ann B. Example", "Bob C. Sample"}
    assert owners["Ann B. Example"].details["ROLE"] == "Senior managing clerk"
    text = (REG_HEAD + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021") + "\n"
            + reg_row("", "Treasurer", "33 percent", "23 Mar 2021") + "\n"
            + reg_row("Bob C. Sample", "Treasurer", "34 percent", "23 Mar 2021"))
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-5.pdf", text)
    owners = owners_of(read_document(doc, STAFF, None, cache_dir=tmp_path / "facts"))
    assert owners["Bob C. Sample"].person_id == "p-00002"
    cached = read_cached(tmp_path, doc)
    assert cached["llm_pending"] is True and any("first column" in w for w in cached["parse_warnings"])


ACME_ENTITY = {"kind": "party", "label": "ENTITY", "subject_name": "Acme Co", "quote": "Acme Co"}
WEXLEY_ENTITY = {"kind": "party", "label": "ENTITY", "subject_name": "Wexley Consulting Co",
                 "quote": "Wexley Consulting Co"}


def warned_registry(tmp_path, monkeypatch):
    text = (REG_HEAD + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021")
            + reg_row("Ann B. Example", "Senior managing", "33 percent", "23 Mar 2021") + reg_row("", "clerk", "", "")
            + reg_row("Bob C. Sample", "Treasurer", "34 percent", "23 Mar 2021"))
    return fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-6.pdf", text)


def test_reconcile_agreement_confirms_and_gemini_gets_the_pdf_bytes(tmp_path, monkeypatch):
    doc = warned_registry(tmp_path, monkeypatch)
    llm = FakeLlm([{"kind": "owner_of", "subject_name": name, "quote": name, "value": None}
                   for name in ("Laura C. Halby", "Ann B. Example", "Bob C. Sample")] + [ACME_ENTITY])
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert any(isinstance(part, tuple) and part[1] == "application/pdf" and part[0] == doc.path.read_bytes()
               for part in llm.calls[0])
    owners = [f for f in facts if f.kind == "owner_of"]
    assert len(owners) == 3 and all(f.source == "parser" and not f.needs_review for f in owners)
    cached = read_cached(tmp_path, doc)
    assert cached["llm_pending"] is False and cached["llm_used"] is True


def test_reconcile_disagreement_keeps_both_for_review(tmp_path, monkeypatch):
    doc = warned_registry(tmp_path, monkeypatch)
    llm = FakeLlm([{"kind": "owner_of", "subject_name": name, "quote": quote, "value": None}
                   for name, quote in (("Laura C. Halby", "Laura C. Halby"), ("Ann B. Example", "Ann B. Example"),
                                       ("Carl X. Gone", "Bob C. Sample"))] + [ACME_ENTITY])  # Bob read otherwise
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    owners = {(f.subject_name, f.source): f for f in facts if f.kind == "owner_of"}
    assert not owners[("Laura C. Halby", "parser")].needs_review
    assert owners[("Bob C. Sample", "parser")].needs_review
    assert owners[("Carl X. Gone", "llm")].needs_review
    warnings = read_cached(tmp_path, doc)["parse_warnings"]
    assert any("Bob C. Sample" in w for w in warnings) and any("Carl X. Gone" in w for w in warnings)


def test_reconcile_without_llm_flags_every_pdf_person(tmp_path, monkeypatch):
    doc = warned_registry(tmp_path, monkeypatch)
    facts = read_document(doc, STAFF, None, cache_dir=tmp_path / "facts")
    owners = owners_of(facts)
    assert owners["Ann B. Example"].needs_review and owners["Laura C. Halby"].needs_review
    assert not only(facts, "field", label="STATUS").needs_review
    assert read_cached(tmp_path, doc)["llm_pending"] is True


def test_person_reference_names_of_any_shape(tmp_path):
    rows = [("Reviewed by", "Maria de la Fuente (p-00005)"), ("Checked by", "Élodie Martin (p-00006)"),
            ("Witness", "Cher (p-00002)"), ("Notes", "Discussed with Ann B. Example (p-00001) on site"),
            ("Sign-off", "Dr. Ann B. Example (p-00001)"), ("Second approver", "Bob C. Sample (p-00001)")]
    html = ('<html><head><title>Thing T-2</title></head><body><table class="kv">'
            + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows) + "</table></body></html>")
    facts = read_document(make_doc(tmp_path, "thing-2.html", html, "text/html"), STAFF2, None)
    got = {f.label: (f.subject_name, f.person_id, f.resolution) for f in facts if f.kind == "field"}
    assert got["Reviewed by"] == ("Maria de la Fuente", "p-00005", "id")
    assert got["Checked by"] == ("Élodie Martin", "p-00006", "id")
    assert got["Witness"][1:] == ("p-00002", "id_name_mismatch")  # Cher is not the name on file for p-00002
    assert got["Notes"] == ("Ann B. Example", "p-00001", "id")
    assert got["Sign-off"][1:] == ("p-00001", "id")  # a title is not a mismatch
    assert got["Second approver"][1:] == ("p-00001", "id_name_mismatch")
    csv_text = ("Record,Review log\nSource,Co\nJournal entry,GJ-2025-0000010\n\nStep,Reviewed by,On\n"
                "1,Maria de la Fuente (p-00005),2025-01-02\n2,Cher (p-00002),2025-01-03\n")
    csv_facts = read_document(make_doc(tmp_path, "review_log-10.csv", csv_text), STAFF2, None)
    assert sorted(f.person_id for f in csv_facts if f.label == "Reviewed by") == ["p-00002", "p-00005"]


# --- fix round 3: every PDF reconciled under strict agreement; parser fixes -------------------

PAY_P = " " * 67
PAY_A = PAY_P + "Pay period                  2025-04"
PAY_B = PAY_P + "Pay type                    severance"


def facts_and_cache(tmp_path, doc, llm=None, people=STAFF):
    facts = read_document(doc, people, llm, cache_dir=tmp_path / "facts")
    return facts, read_cached(tmp_path, doc)


def established(fact):
    return not fact.needs_review and not fact.unverified_quote and fact.resolution in ("id", "name")


def test_gemini_field_does_not_confirm_a_parser_actor_link(tmp_path, monkeypatch):
    text = payslip_text((PAY_A, PAY_P + "          Approved by       -"),
                        (PAY_B, PAY_P + "Payroll administrator       Bob C. Sample (p-00002)"))
    llm = FakeLlm([{"kind": "field", "label": "Payroll administrator", "value": "Bob C. Sample (p-00002)",
                    "quote": "Bob C. Sample (p-00002)"},
                   {"kind": "employee", "subject_name": "Elena D. Halwood", "quote": "Elena D. Halwood"}])
    facts, cached = facts_and_cache(tmp_path, fake_pdf(tmp_path, monkeypatch, "payslip-9.pdf", text), llm)
    assert not [f for f in facts if f.kind == "approved_by" and established(f)]
    admin = [f for f in facts if f.label == "Payroll administrator" and f.source == "parser"]
    assert admin and admin[0].person_id == "p-00002" and admin[0].kind == "field" and not admin[0].needs_review


def test_strict_agreement_on_the_table_path(tmp_path, monkeypatch):
    text = (REG_HEAD + "\n" + reg_row("Ann B. Example (p-00001)", "Treasurer", "10 percent", "23 Mar 2021")
            + reg_row("Bob C. Sample (p-00002)", "", "", ""))
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-9.pdf", text)
    ann = "Ann B. Example (p-00001)"
    llm = FakeLlm([{"kind": "owner_of", "subject_name": ann, "quote": ann},
                   {"kind": "field", "label": "Nominee for", "value": "Bob C. Sample (p-00002)",
                    "quote": "Bob C. Sample (p-00002)"}])
    facts, cached = facts_and_cache(tmp_path, doc, llm)
    bob = [f for f in facts if f.subject_name == "Bob C. Sample"]
    assert bob and all(f.needs_review for f in bob)
    assert any(w.startswith("review:") and "Bob C. Sample" in w for w in cached["parse_warnings"])


def test_every_pdf_is_reconciled_when_an_llm_is_available(tmp_path):
    doc = fixture_doc("registry_extract-REG-12480740")  # parses cleanly, no warning
    names = ("Laura C. Halby", "Maria J. Winmore", "Tariq W. Cromworth")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in names[:2]] + [WEXLEY_ENTITY])
    facts, cached = facts_and_cache(tmp_path, doc, llm)
    assert len(llm.calls) == 1 and any(isinstance(p, tuple) and p[1] == "application/pdf" for p in llm.calls[0])
    owners = {f.subject_name: f for f in facts if f.kind == "owner_of"}
    assert not owners["Laura C. Halby"].needs_review and owners["Tariq W. Cromworth"].needs_review
    assert not only(facts, "date", label="INCORPORATED ON").needs_review  # non-person facts stay established
    assert cached["llm_pending"] is False and cached["llm_steps"] == ["document"]


def test_without_an_llm_every_pdf_is_pending_and_its_people_need_review(tmp_path):
    facts, cached = facts_and_cache(tmp_path, fixture_doc("registry_extract-REG-12480740"))
    assert cached["llm_pending"] is True
    assert all(f.needs_review for f in facts if f.kind == "owner_of")
    assert not only(facts, "date", label="INCORPORATED ON").needs_review


REG_TOP = REG_HEAD.rsplit("SHAREHOLDERS", 1)[0].rsplit("\n", 1)[0] + "\n"


def test_page_two_letterhead_shape_is_flagged_then_reconciled(tmp_path, monkeypatch):
    page1 = REG_HEAD + "\n" + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021") + FOOT.format(1)
    page2 = ("           Acme Registry Services\n\n\n" + reg_row("Bob C. Sample (p-00002)", "Treasurer", "14 percent",
             "23 Mar 2021") + "\n" + reg_row("Carl X. Gone", "Treasurer", "10 percent", "23 Mar 2021"))
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-7.pdf", "")
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [page1, page2])
    facts, cached = facts_and_cache(tmp_path, doc)
    assert cached["llm_pending"] is True and all(f.needs_review for f in facts if f.kind == "owner_of")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": q} for n, q in
                   (("Laura C. Halby", "Laura C. Halby"), ("Bob C. Sample (p-00002)", "Bob C. Sample (p-00002)"),
                    ("Carl X. Gone", "Carl X. Gone"))] + [ACME_ENTITY])
    facts, cached = facts_and_cache(tmp_path, doc, llm)
    owners = {f.subject_name: f for f in facts if f.kind == "owner_of"}
    assert not owners["Laura C. Halby"].needs_review
    assert {"Bob C. Sample", "Carl X. Gone"} <= set(owners) and cached["llm_pending"] is False


def test_page_two_first_line_is_not_glued_into_the_last_row(tmp_path, monkeypatch):
    page1 = (REG_HEAD + "\n" + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021")
             + reg_row("Ann B. Example", "Treasurer", "10 percent", "23 Mar 2021") + FOOT.format(1))
    page2 = reg_row("Tariq W. Cromworth", "", "", "") + "\n" + reg_row("Carl X. Gone", "Treasurer", "10 percent", "")
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-8.pdf", "")
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [page1, page2])
    owners = {f.subject_name for f in read_document(doc, STAFF, None) if f.kind == "owner_of"}
    assert {"Laura C. Halby", "Ann B. Example", "Tariq W. Cromworth", "Carl X. Gone"} <= owners


def test_pdf_colon_label_digit_label_and_empty_actor_value(tmp_path, monkeypatch):
    text = payslip_text((PAY_A, PAY_P + "Approved by: Ann B. Example"),
                        (PAY_B, PAY_P + "Payroll clerk: Bob C. Sample (p-00002)"))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-10.pdf", text), STAFF, None)
    assert only(facts, "approved_by").subject_name == "Ann B. Example"
    assert only(facts, "field", label="Payroll clerk").person_id == "p-00002"
    text = payslip_text((PAY_A, PAY_P + "Approved by                 Ann B. Example"),
                        (PAY_B, PAY_P + "Approver 2                  Bob C. Sample"))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-11.pdf", text), STAFF, None)
    assert only(facts, "approved_by").subject_name == "Ann B. Example"
    assert only(facts, "field", label="Approver 2").value == "Bob C. Sample"
    text = payslip_text((PAY_A, PAY_P + "Approved by"), (PAY_B, PAY_P + "Payroll clerk               Bob C. Sample"))
    doc = fake_pdf(tmp_path, monkeypatch, "payslip-12.pdf", text)
    facts, cached = facts_and_cache(tmp_path, doc)
    assert not [f for f in facts if f.kind == "approved_by"]
    assert only(facts, "field", label="Payroll clerk").value == "Bob C. Sample"
    assert any("no value found for 'Approved by'" in w for w in cached["parse_warnings"])


def test_old_cache_without_llm_steps_counts_as_not_reconciled(tmp_path):
    doc = fixture_doc("registry_extract-REG-12480740")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": "Laura C. Halby", "quote": "Laura C. Halby"}])
    facts_and_cache(tmp_path, doc, llm)
    path = tmp_path / "facts" / f"{doc.document_id}.json"
    cached = json.loads(path.read_text())
    cached["reader_version"] = 2
    cached.pop("llm_steps")
    cached.pop("llm_reading")  # caches older than v5 had no stored reading
    path.write_text(json.dumps(cached))
    facts, cached = facts_and_cache(tmp_path, doc)
    assert cached["llm_pending"] is True


def test_cli_reports_pdfs_awaiting_gemini(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    documents = tmp_path / "practice" / "documents"
    documents.mkdir(parents=True)
    doc = fixture_doc("wire_instruction-24")
    (documents / doc.path.name).write_bytes(doc.path.read_bytes())
    state = tmp_path / "practice" / "state"
    state.mkdir()
    (state / "pbc.jsonl").write_text(json.dumps({"entry_ids": ["E1"], "units": 1, "status": "ready", "documents": [
        {"document_id": doc.document_id, "filename": doc.filename, "content_type": doc.content_type,
         "download_path": "/x", "sha256": None}]}) + "\n")
    reader.main(["practice", "--no-llm"])
    assert "1 PDFs awaiting Gemini" in capsys.readouterr().out


def test_a_bare_name_under_an_unlisted_label_is_not_attributed_to_the_employee(tmp_path, monkeypatch):
    text = payslip_text((PAY_A, PAY_P + "Approved by                 Ann B. Example"),
                        (PAY_B, PAY_P + "Approver 2                  Bob C. Sample"))
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "payslip-13.pdf", text), STAFF, None)
    approver = only(facts, "field", label="Approver 2")
    assert approver.value == "Bob C. Sample" and approver.person_id is None and approver.subject_name is None


# --- task 6b: mixed-case owner tables, issuer blocks, stored Gemini readings, concurrency -----

def test_mixed_case_registry_headings_give_owners_and_directors():
    for part, entity, name, role in (
            ("registry_extract-REG-99242942", "Ostside Realty", "Diego J. Elmstead", "manager"),
            ("registry_extract-REG-56196554", "Braxway Resources Co", "Fatima R. Radcombe", "director")):
        facts = read_document(fixture_doc(part), PEOPLE, None)
        owner = only(facts, "owner_of", subject_name=name)
        assert (owner.value, owner.counterparty) == ("100 percent", entity), part
        director = only(facts, "director", subject_name=name)
        assert (director.value, director.counterparty) == (role, entity), part


def test_mixed_case_heading_is_found_by_layout_not_by_word_list(tmp_path, monkeypatch):
    text = ("            REGISTRAR OF COMPANIES\n\nENTITY                                    Acme Co\n\n"
            "STATUS                                    active\n\n"
            "Persons holding shares\n\n"  # not a word the old upper-case rule knew, and mixed case
            + "  " + "NAME".ljust(60) + "HOLDING".ljust(40) + "SINCE\n\n"
            + "  " + "Ann B. Example".ljust(60) + "60 percent".ljust(40) + "23 Mar 2021\n\n"
            "Board of directors\n\n"
            + "  " + "NAME".ljust(60) + "ROLE".ljust(40) + "APPOINTED ON\n\n"
            + "  " + "Bob C. Sample".ljust(60) + "director".ljust(40) + "23 Mar 2021\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-20.pdf", text), STAFF, None)
    assert only(facts, "director", subject_name="Bob C. Sample").value == "director"
    # "Persons holding shares" titles the table; no ownership word list knows "shares", so no owner
    # is invented, but the title is kept on the rows
    assert any('"Persons holding shares"' in f.locator for f in facts)


def test_contract_signatories_under_labels_with_a_comma():
    facts = read_document(fixture_doc("contract_file-customer-000389"), PEOPLE, None)
    signed = {f.label: f.subject_name for f in facts if f.kind == "party" and (f.label or "").startswith("Signed")}
    assert signed == {"Signed for Anron Manufacturing, Inc.": "Mateo Y. Thornley",
                      "Signed for Monstone Deep Space Mining Corp": "Nico R. Bradman"}
    assert only(facts, "field", label="Billing").value == "in advance of delivery"
    assert only(facts, "date", label="SIGNED ON").value == "2024-09-17"
    assert not [f for f in facts if f.kind == "line" and "Signed" in (f.value or "")]


def test_signatories_and_mixed_case_owners_agree_with_the_recorded_gemini_reading(tmp_path):
    cases = [
        ("registry_extract-REG-99242942", [
            {"kind": "owner_of", "subject_name": "Diego J. Elmstead", "value": "100 percent",
             "quote": "Diego J. Elmstead 100 percent 23 Sep 2016"},
            {"kind": "director", "subject_name": "Diego J. Elmstead", "value": "manager",
             "quote": "Diego J. Elmstead manager 23 Sep 2016"},
            {"kind": "party", "label": "Entity", "subject_name": "Ostside Realty", "quote": "Entity Ostside Realty"}]),
        ("contract_file-customer-000389", [
            {"kind": "party", "label": "Signed for Anron Manufacturing, Inc.", "subject_name": "Mateo Y. Thornley",
             "quote": "Signed for Anron Manufacturing, Inc. Mateo Y. Thornley"},
            {"kind": "party", "label": "Signed for Monstone Deep Space Mining Corp", "subject_name": "Nico R. Bradman",
             "quote": "Signed for Monstone Deep Space Mining Corp Nico R. Bradman"}]),
    ]
    for part, reading in cases:
        facts = read_document(fixture_doc(part), PEOPLE, FakeLlm(reading), cache_dir=tmp_path / part)
        for item in reading[:2]:
            agreed = [f for f in facts if f.kind == item["kind"] and f.subject_name == item["subject_name"]
                      and not f.needs_review]
            assert len(agreed) == 1 and agreed[0].source == "parser", (part, item)
            assert not [f for f in facts if f.source == "llm" and f.subject_name == item["subject_name"]]


def test_issuer_registry_number_comes_from_the_sender_block_never_the_buyer():
    issuer = only(read_document(fixture_doc("supplier_invoice-28949"), PEOPLE, None), "issuer")
    assert (issuer.subject_name, issuer.value) == ("Paxbridge Legal Services Co", "REG-33565915")
    issuer = only(read_document(fixture_doc("supplier_invoice-14650"), PEOPLE, None), "issuer")
    assert (issuer.subject_name, issuer.value) == ("Corbridge Actuators Co", "REG-31070918")


SWAPPED_INVOICE = (
    " " * 50 + "Swanfield Tools Ltd\n"
    + " " * 50 + "INVOICE R-1\n\n"
    + "BILL TO".ljust(50) + "FROM\n"
    + "Buyer Holdings Inc".ljust(50) + "12 Mill Road\n"
    + "1 High Street".ljust(50) + "Tolland\n"
    + "REG-22222222".ljust(50) + "REG-11111111\n\n"
    + "Date".ljust(20) + "2025-09-01\n"
    + "Purchase order".ljust(20) + "PO-1\n")


def test_issuer_block_found_when_the_blocks_are_swapped(tmp_path, monkeypatch):
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "supplier_invoice-1.pdf", SWAPPED_INVOICE), STAFF, None)
    issuer = only(facts, "issuer")
    assert (issuer.subject_name, issuer.value) == ("Swanfield Tools Ltd", "REG-11111111")


def test_buyer_registry_number_is_never_attached_to_the_issuer(tmp_path, monkeypatch):
    text = ("Swanfield Tools Ltd\n\n"
            + "BILL TO\nBuyer Holdings Inc\n1 High Street\n\nREG-22222222\n\n"
            + "Date".ljust(20) + "2025-09-01\n" + "Purchase order".ljust(20) + "PO-1\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "supplier_invoice-2.pdf", text), STAFF, None)
    issuer = only(facts, "issuer")
    assert issuer.subject_name == "Swanfield Tools Ltd" and issuer.value != "REG-22222222"
    # the same number written again under the letterhead: never the supplier's; the block is unclear
    text = ("Swanfield Tools Ltd".ljust(50) + "BILL TO\n" + "REG-22222222".ljust(50) + "Buyer Holdings Inc\n"
            + " " * 50 + "REG-22222222\n\n" + "Date".ljust(20) + "2025-09-01\n" + "Purchase order".ljust(20) + "PO-1\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "supplier_invoice-3.pdf", text), STAFF, None)
    issuer = only(facts, "issuer")
    assert issuer.subject_name == "Swanfield Tools Ltd" and issuer.value != "REG-22222222" and issuer.needs_review


def test_pending_payslip_fields_need_review_until_the_employee_is_confirmed(tmp_path):
    doc = fixture_doc("payslip-12322")
    facts = read_document(doc, PEOPLE, None, cache_dir=tmp_path / "a")
    attributed = [f for f in facts if f.person_id == "p-00317" and f.kind != "employee"]
    assert len(attributed) >= 10 and all(f.needs_review for f in attributed)
    confirmed = FakeLlm([{"kind": "employee", "subject_name": "Elena D. Halwood", "quote": "Elena D. Halwood"}])
    facts = read_document(doc, PEOPLE, confirmed, cache_dir=tmp_path / "b")
    assert not only(facts, "employee", source="parser").needs_review
    gross = only(facts, "amount", label="Gross pay")
    assert gross.person_id == "p-00317" and not gross.needs_review
    unconfirmed = FakeLlm([{"kind": "employee", "subject_name": "Someone Else", "quote": "Elena D. Halwood"}])
    facts = read_document(doc, PEOPLE, unconfirmed, cache_dir=tmp_path / "c")
    assert only(facts, "amount", label="Gross pay").needs_review


# item 4: Gemini's reading is stored; reconciliation is a pure function of parser output and reading

REG_NAMES = ("Laura C. Halby", "Maria J. Winmore", "Tariq W. Cromworth")


def test_version_bump_keeps_established_facts_without_an_llm_call(tmp_path, monkeypatch):
    doc = fixture_doc("registry_extract-REG-12480740")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in REG_NAMES] + [WEXLEY_ENTITY])
    llm.model = "fake-model-1"
    first, cached = facts_and_cache(tmp_path, doc, llm)
    reading = cached["llm_reading"]["document"]
    assert reading["model"] == "fake-model-1" and reading["read_at"] and reading["sha256"] == reader._sha256(doc.path)
    assert len(reading["facts"]) == 4
    assert all(not f.needs_review for f in first if f.kind == "owner_of")
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    again, cached = facts_and_cache(tmp_path, doc, ExplodingLlm())
    assert again == first and cached["reader_version"] == reader.READER_VERSION and not cached["llm_pending"]
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    offline, cached = facts_and_cache(tmp_path, doc, None)
    assert offline == first and len(llm.calls) == 1


def test_changed_parser_output_is_reconciled_again_against_the_stored_reading(tmp_path, monkeypatch):
    two = REG_HEAD + "\n" + reg_row("Laura C. Halby", "Treasurer", "33 percent", "23 Mar 2021") + "\n"
    three = two + reg_row("Bob C. Sample", "Treasurer", "34 percent", "23 Mar 2021") + "\n"
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-30.pdf", two)  # an older parser misses Bob's row
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in ("Laura C. Halby", "Bob C. Sample")]
                  + [ACME_ENTITY])
    facts, _ = facts_and_cache(tmp_path, doc, llm)
    assert [f.source for f in facts if f.subject_name == "Bob C. Sample"] == []  # quote not in this text: dropped
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [three])  # the parser improves
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    facts, cached = facts_and_cache(tmp_path, doc, ExplodingLlm())
    bob = only(facts, "owner_of", subject_name="Bob C. Sample")
    assert bob.source == "parser" and not bob.needs_review and not cached["llm_pending"]
    assert len(llm.calls) == 1


def test_changed_bytes_need_a_new_reading(tmp_path):
    doc = blank_pdf_doc(tmp_path)
    llm = FakeLlm([{"kind": "amount", "label": "Total", "quote": "Total 5.00", "value": "5.00"}])
    read_document(doc, PEOPLE, llm, cache_dir=tmp_path / "facts")
    doc.path.write_bytes(doc.path.read_bytes() + b"\n%changed")
    _, cached = facts_and_cache(tmp_path, doc, None)
    assert cached["llm_pending"] is True and "document" not in cached.get("llm_reading", {})


def v4_cache(tmp_path, doc, llm, people=STAFF):
    """A reader-v4 cache: facts and llm_steps, no stored reading."""
    _, cached = facts_and_cache(tmp_path, doc, llm, people=people)
    cached.pop("llm_reading")
    cached.pop("llm_error", None)
    cached["reader_version"] = 4
    (tmp_path / "facts" / f"{doc.document_id}.json").write_text(json.dumps(cached))
    return cached


def test_v4_cache_of_a_reconciled_pdf_is_marked_for_one_new_reading(tmp_path):
    doc = fixture_doc("registry_extract-REG-12480740")
    v4_cache(tmp_path, doc, FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in REG_NAMES]))
    facts, cached = facts_and_cache(tmp_path, doc, None)
    assert cached["llm_pending"] is True and all(f.needs_review for f in facts if f.kind == "owner_of")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in REG_NAMES])
    facts, cached = facts_and_cache(tmp_path, doc, llm)
    assert len(llm.calls) == 1 and not cached["llm_pending"] and "document" in cached["llm_reading"]


def test_v4_cache_of_message_statements_is_migrated_without_a_call(tmp_path):
    doc = fixture_doc("entry_correspondence-21317")
    statement = {"kind": "statement", "subject_name": "Nico D. Garfield", "quote": "Keyed in error on my side.",
                 "value": "admits a keying error", "message_index": 2}
    before = v4_cache(tmp_path, doc, FakeLlm([statement]), people=PEOPLE)
    facts, cached = facts_and_cache(tmp_path, doc, ExplodingLlm(), people=PEOPLE)
    assert only(facts, "statement").quote == "Keyed in error on my side." and not cached["llm_pending"]
    assert cached["llm_reading"]["messages"]["reconstructed"] is True
    assert [f for f in cached["facts"] if f["source"] == "llm"] == [f for f in before["facts"] if f["source"] == "llm"]


def test_stored_reading_quote_not_in_the_text_is_dropped_without_a_call(tmp_path, monkeypatch):
    doc = fixture_doc("entry_correspondence-21317")
    llm = FakeLlm([{"kind": "statement", "subject_name": "Nico D. Garfield", "quote": "Keyed in error on my side.",
                    "value": "admits a keying error", "message_index": 2}])
    read_document(doc, PEOPLE, llm, cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{doc.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["messages"]["facts"][0]["quote"] = "words that are not in the document"
    path.write_text(json.dumps(cached))
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    facts, cached = facts_and_cache(tmp_path, doc, ExplodingLlm(), people=PEOPLE)
    assert not [f for f in facts if f.kind == "statement"] and len(llm.calls) == 1


# item 2: concurrent LLM steps


def make_dataset(tmp_path, monkeypatch, parts):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    documents = tmp_path / "practice" / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    log = []
    for number, part in enumerate(parts):
        doc = fixture_doc(part)
        (documents / doc.path.name).write_bytes(doc.path.read_bytes())
        log.append({"entry_ids": [f"E{number}"], "units": 1, "status": "ready", "documents": [
            {"document_id": doc.document_id, "filename": doc.filename, "content_type": doc.content_type,
             "download_path": "/x", "sha256": None}]})
    state = tmp_path / "practice" / "state"
    state.mkdir(exist_ok=True)
    (state / "pbc.jsonl").write_text("".join(json.dumps(line) + "\n" for line in log))
    return state / "facts"


LLM_PARTS = ("registry_extract-REG-12480740", "registry_extract-REG-99242942", "registry_extract-REG-56196554",
             "contract_file-customer-000389", "supplier_invoice-28949", "supplier_invoice-14650", "payslip-12322",
             "rent_invoice-17", "wire_instruction-24", "entry_correspondence-21317", "purchase_order-6")


class ReadingLlm:
    """Answers every call with the names written in the document (thread-safe call log)."""

    model = "fake-model"

    def __init__(self, fail_on: str | None = None):
        import threading

        self.lock = threading.Lock()
        self.calls = []
        self.fail_on = fail_on

    def extract(self, parts, schema):
        task = " ".join(p for p in parts if isinstance(p, str))
        with self.lock:
            self.calls.append(task[:80])
        if self.fail_on and self.fail_on in task:
            raise ValueError("400 bad document")
        facts = [{"kind": "owner_of", "subject_name": n, "quote": n} for n in
                 ("Laura C. Halby", "Diego J. Elmstead", "Fatima R. Radcombe")]
        return schema.model_validate({"facts": facts})


def facts_by_id(facts):
    return sorted(f.model_dump_json() for f in facts)


def test_concurrent_run_equals_the_sequential_run(tmp_path, monkeypatch):
    make_dataset(tmp_path / "seq", monkeypatch, LLM_PARTS)
    sequential = read_all("practice", PEOPLE, ReadingLlm(), llm_workers=1)
    make_dataset(tmp_path / "par", monkeypatch, LLM_PARTS)
    llm = ReadingLlm()
    concurrent = read_all("practice", PEOPLE, llm, llm_workers=4)
    assert facts_by_id(concurrent) == facts_by_id(sequential)
    assert len(llm.calls) == 10  # 9 PDFs and one correspondence file; the HTML purchase order needs none


def test_one_failing_document_does_not_affect_the_others(tmp_path, monkeypatch, capsys):
    cache = make_dataset(tmp_path, monkeypatch, LLM_PARTS)
    read_all("practice", PEOPLE, ReadingLlm(fail_on="supplier_invoice-14650"), llm_workers=3)
    states = {json.loads(p.read_text())["filename"]: json.loads(p.read_text()) for p in cache.glob("*.json")}
    failed = states.pop("supplier_invoice-14650.pdf")
    assert failed["llm_pending"] is True and failed["llm_error"] == "ValueError"
    assert all(not s["llm_pending"] for s in states.values())


class Http429(Exception):
    code = 429


class Http503(Exception):
    code = 503


def test_429_moves_to_the_fallback_key_in_a_concurrent_run(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.gemini import GeminiClient

    cache = make_dataset(tmp_path, monkeypatch, LLM_PARTS[:4])
    used = []

    def make(api_key):
        client = type("FakeClient", (), {})()

        class Models:
            def generate_content(self, **kwargs):
                used.append(api_key)
                if api_key == "key-one":
                    raise Http429("RESOURCE_EXHAUSTED")
                return type("R", (), {"parsed": None, "text": '{"facts": []}'})()

        client.models = Models()
        return client

    llm = GeminiClient(Settings(token="t", gemini_keys=["key-one", "key-two"]), client_factory=make)
    read_all("practice", PEOPLE, llm, llm_workers=2)
    assert "key-two" in used
    assert all(not json.loads(p.read_text())["llm_pending"] for p in cache.glob("*.json"))


def test_transient_errors_are_retried_at_most_twice(monkeypatch):
    monkeypatch.setattr(reader, "_sleep", lambda seconds: None)

    class Flaky:
        model = "fake"

        def __init__(self, failures, error):
            self.failures, self.error, self.calls = failures, error, 0

        def extract(self, parts, schema):
            self.calls += 1
            if self.calls <= self.failures:
                raise self.error
            return "ok"

    for error in (Http503("503 UNAVAILABLE"), Http429("429"), TimeoutError("read timed out")):
        flaky = Flaky(2, error)
        assert reader.RetryingLlm(flaky).extract([], None) == "ok" and flaky.calls == 3
    flaky = Flaky(3, Http503("503"))
    with pytest.raises(Http503):
        reader.RetryingLlm(flaky).extract([], None)
    assert flaky.calls == 3
    flaky = Flaky(1, ValueError("400 bad request"))  # not transient: no retry
    with pytest.raises(ValueError):
        reader.RetryingLlm(flaky).extract([], None)
    assert flaky.calls == 1


def test_interrupted_run_leaves_complete_cache_files(tmp_path, monkeypatch):
    cache = make_dataset(tmp_path, monkeypatch, LLM_PARTS)

    class Interrupting(ReadingLlm):
        def extract(self, parts, schema):
            with self.lock:
                if len(self.calls) >= 4:
                    raise KeyboardInterrupt
            return super().extract(parts, schema)

    with pytest.raises(KeyboardInterrupt):
        read_all("practice", PEOPLE, Interrupting(), llm_workers=1)
    states = [json.loads(p.read_text()) for p in cache.glob("*.json")]  # every file parses
    assert len(states) == len(LLM_PARTS)
    done = [s for s in states if s.get("llm_reading")]
    assert len(done) == 4 and all(not s["llm_pending"] for s in done)
    rest = ReadingLlm()
    read_all("practice", PEOPLE, rest, llm_workers=2)
    assert len(rest.calls) == 6
    assert all(not json.loads(p.read_text())["llm_pending"] for p in cache.glob("*.json"))


def test_llm_limit_still_caps_calls_in_a_concurrent_run(tmp_path, monkeypatch):
    cache = make_dataset(tmp_path, monkeypatch, LLM_PARTS)
    llm = ReadingLlm()
    read_all("practice", PEOPLE, llm, llm_limit=3, llm_workers=4)
    assert len(llm.calls) == 3
    pending = [json.loads(p.read_text()) for p in cache.glob("*.json")]
    assert sum(1 for s in pending if s["llm_pending"]) == 7


def test_cli_summary_counts_documents_by_state(tmp_path, monkeypatch, capsys):
    make_dataset(tmp_path, monkeypatch, ("purchase_order-6", "registry_extract-REG-12480740", "payslip-12322"))
    reader.main(["practice", "--no-llm"])
    out = capsys.readouterr().out
    assert "parsed 1, reconciled 0, llm_pending 2" in out
    assert "facts with needs_review:" in out
    assert "registry_extract-REG-12480740.pdf" in out and "payslip-12322.pdf" in out


# --- task 6b fix round 1: entity agreement, issuer agreement, title scope, signatory marker ----



def is_signatory(fact):
    return reader.is_signatory(fact)

MARKED_REGISTRY = (
    "                REGISTRAR OF COMPANIES, STATE OF NOWHERE" + " " * 60 + "REGISTRATION NUMBER\n"
    + " " * 120 + "REG-70000001\n\n"
    + "    Company registry extract\n\n"
    + "    " + "ENTITY".ljust(86) + "01".ljust(11) + "LEGAL FORM".ljust(86) + "02\n"
    + "    " + "Quillon Rivet Works Ltd".ljust(97) + "Corporation\n\n"
    + "    " + "STATUS".ljust(86) + "05".ljust(11) + "JURISDICTION".ljust(86) + "03\n"
    + "    " + "active".ljust(97) + "State of Nowhere\n\n"
    + "    SHAREHOLDERS\n\n"
    + "   " + "NAME".ljust(60) + "HOLDING".ljust(40) + "SINCE\n\n"
    + "   " + "Ann B. Example".ljust(60) + "100 percent".ljust(40) + "31 Dec 2010\n\n"
    + "    DIRECTORS AND OFFICERS\n\n"
    + "   " + "NAME".ljust(60) + "ROLE".ljust(40) + "APPOINTED ON\n\n"
    + "   " + "Ann B. Example".ljust(60) + "director".ljust(40) + "31 Dec 2010\n")

ANN_ROWS = [{"kind": "owner_of", "subject_name": "Ann B. Example", "value": "100 percent", "quote": "Ann B. Example"},
            {"kind": "director", "subject_name": "Ann B. Example", "value": "director", "quote": "Ann B. Example"}]


def test_field_number_markers_are_never_a_labels_value(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-70000001.pdf", MARKED_REGISTRY)
    facts = read_document(doc, STAFF, None)
    assert only(facts, "party", label="ENTITY").subject_name == "Quillon Rivet Works Ltd"
    assert {f.counterparty for f in facts if f.kind in ("owner_of", "director")} == {"Quillon Rivet Works Ltd"}
    assert not [f for f in facts if f.value in ("01", "02", "05") or f.subject_name in ("01", "02", "05")]


def test_owner_links_need_agreement_on_the_entity(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-70000001.pdf", MARKED_REGISTRY)
    entity_as_field = {"kind": "field", "label": "ENTITY", "value": "Quillon Rivet Works Ltd",
                       "quote": "Quillon Rivet Works Ltd"}
    facts = read_document(doc, STAFF, FakeLlm(ANN_ROWS + [entity_as_field]), cache_dir=tmp_path / "a")
    links = [f for f in facts if f.kind in ("owner_of", "director") and f.source == "parser"]
    assert len(links) == 2 and all(established(f) for f in links)
    assert not only(facts, "party", label="ENTITY", source="parser").needs_review
    # Gemini agrees on the people but reads another entity (or none): the links are not established
    other = {"kind": "party", "label": "ENTITY", "subject_name": "Quillon Holdings Ltd", "quote": "Quillon"}
    for reading in (ANN_ROWS + [other], ANN_ROWS):
        facts = read_document(doc, STAFF, FakeLlm(reading), cache_dir=tmp_path / str(len(reading)))
        links = [f for f in facts if f.kind in ("owner_of", "director") and f.source == "parser"]
        assert links and all(f.needs_review for f in links), reading


def test_owner_link_on_an_entity_gemini_did_not_confirm_needs_review(tmp_path, monkeypatch):
    text = (REG_HEAD + "\n" + reg_row("Ann B. Example", "Treasurer", "100 percent", "23 Mar 2021"))
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-70000002.pdf", text)
    agree = [{"kind": "owner_of", "subject_name": "Ann B. Example", "quote": "Ann B. Example"}]
    entity = {"kind": "party", "label": "ENTITY", "subject_name": "Acme Co", "quote": "Acme Co"}
    facts = read_document(doc, STAFF, FakeLlm(agree + [entity]), cache_dir=tmp_path / "a")
    assert established(only(facts, "owner_of", source="parser"))
    facts = read_document(doc, STAFF, FakeLlm(agree), cache_dir=tmp_path / "b")
    assert only(facts, "owner_of", source="parser").needs_review


INVENTED_INVOICE = (
    "Sellco Gear Works Ltd                                 INVOICE\n\n"
    "FROM                        BILL TO                       Date        2025-09-01\n"
    "1 Station Street            Buyer Corp\n"
    "Tolland                     7 Birch Road\n"
    "REG-11111111                REG-99999999\n\n"
    "ITEM            DESCRIPTION                 QUANTITY        AMOUNT\n\n"
    "S1              Widget                      2               100.00\n")


def test_issuer_is_established_only_when_gemini_gives_the_same_name_and_number(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "supplier_invoice-70.pdf", INVENTED_INVOICE)
    facts = read_document(doc, STAFF, None)
    issuer = only(facts, "issuer")
    assert (issuer.subject_name, issuer.value) == ("Sellco Gear Works Ltd", "REG-11111111") and issuer.needs_review
    same = [{"kind": "party", "label": "FROM", "subject_name": "Sellco Gear Works Ltd",
             "quote": "Sellco Gear Works Ltd REG-11111111"},  # round 2: name and number in one sender fact
            {"kind": "field", "label": "REG", "value": "REG-11111111", "quote": "REG-11111111"}]
    assert not only(read_document(doc, STAFF, FakeLlm(same), cache_dir=tmp_path / "a"), "issuer").needs_review
    other_number = [{"kind": "party", "label": "FROM", "subject_name": "Sellco Gear Works Ltd",
                     "quote": "Sellco Gear Works Ltd REG-99999999"}]
    assert only(read_document(doc, STAFF, FakeLlm(other_number), cache_dir=tmp_path / "b"), "issuer").needs_review
    no_name = [same[1]]
    assert only(read_document(doc, STAFF, FakeLlm(no_name), cache_dir=tmp_path / "c"), "issuer").needs_review


def test_ownership_from_a_title_only_on_registry_documents_or_holding_role_tables(tmp_path, monkeypatch):
    staff = ("Team members\n\n" + "   " + "NAME".ljust(40) + "DEPARTMENT\n\n" + "   " + "Ann B. Example".ljust(40)
             + "Finance\n\nThe owners are listed below\n\n" + "   " + "NAME".ljust(40) + "AMOUNT\n\n"
             + "   " + "Bob C. Sample".ljust(40) + "USD 10.00\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "team_sheet-1.pdf", staff), STAFF, None)
    assert not [f for f in facts if f.kind in ("owner_of", "director")]
    held = ("Business partners\n\n" + "   " + "NAME".ljust(40) + "HOLDING\n\n" + "   " + "Ann B. Example".ljust(40)
            + "10 percent\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "team_sheet-2.pdf", held), STAFF, None)
    assert only(facts, "owner_of").subject_name == "Ann B. Example"  # a holding column: an ownership table
    registry = ("Members\n\n" + "   " + "NAME".ljust(40) + "SINCE\n\n" + "   " + "Ann B. Example".ljust(40)
                + "23 Mar 2021\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-3.pdf", registry), STAFF, None)
    assert only(facts, "owner_of").subject_name == "Ann B. Example"


def test_signatories_carry_an_explicit_marker_and_the_prefix_rule_is_narrow(tmp_path, monkeypatch):
    rows = [("Customer", "Quillon Rivet Works Ltd"),  # round 2: the organisation signed for is a party
            ("Signed for Quillon Rivet Works Ltd", "Ann B. Example"), ("Signed for goods", "Bob C. Sample"),
            ("Signed for delivery by", "Bob C. Sample"), ("Signed for on", "2025-01-02")]
    html = ('<html><head><title>Contract file C-1</title></head><body><table class="kv">'
            + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows) + "</table></body></html>")
    facts = read_document(make_doc(tmp_path, "contract_file-c-1.html", html, "text/html"), STAFF, None)
    signed = [f for f in facts if is_signatory(f)]
    assert [(f.kind, f.subject_name, f.details["signatory_for"]) for f in signed] == [
        ("party", "Ann B. Example", "Quillon Rivet Works Ltd")]
    assert not [f for f in facts if f.kind == "party" and f.label not in ("Signed for Quillon Rivet Works Ltd",
                                                                           "Customer")]


def test_signatory_agreement_needs_the_same_organisation(tmp_path, monkeypatch):
    text = ("Quillon Rivet Works Ltd" + " " * 40 + "Party ID customer-1\n\nCustomer contract file\n\n"
            "Billing                                in advance of delivery\n"
            "Signed for Quillon Rivet Works Ltd     Ann B. Example\n")
    doc = fake_pdf(tmp_path, monkeypatch, "contract_file-customer-1.pdf", text)
    def gemini(label):
        return [{"kind": "party", "label": label, "subject_name": "Ann B. Example", "quote": "Ann B. Example"}]
    facts = read_document(doc, STAFF, FakeLlm(gemini("Signed for Quillon Rivet Works Ltd")), cache_dir=tmp_path / "a")
    signer = [f for f in facts if is_signatory(f) and f.source == "parser"]
    assert len(signer) == 1 and established(signer[0])
    assert all(is_signatory(f) for f in facts if f.source == "llm" and f.subject_name == "Ann B. Example")
    facts = read_document(doc, STAFF, FakeLlm(gemini("Signed for Other Holdings Ltd")), cache_dir=tmp_path / "b")
    assert all(f.needs_review for f in facts if is_signatory(f))


def test_malformed_cache_entry_leaves_only_that_document_pending(tmp_path, monkeypatch, capsys):
    cache = make_dataset(tmp_path, monkeypatch, ("registry_extract-REG-12480740", "purchase_order-6",
                                                 "supplier_invoice-28949"))
    read_all("practice", PEOPLE, ReadingLlm(), llm_workers=2)
    by_name = {json.loads(p.read_text())["filename"]: p for p in cache.glob("*.json")}
    bad = json.loads(by_name["registry_extract-REG-12480740.pdf"].read_text())
    bad["llm_reading"] = "not a reading"
    bad["reader_version"] = 1
    by_name["registry_extract-REG-12480740.pdf"].write_text(json.dumps(bad))
    worse = json.loads(by_name["supplier_invoice-28949.pdf"].read_text())
    worse["facts"] = "broken"
    worse["llm_reading"]["document"].pop("facts")
    by_name["supplier_invoice-28949.pdf"].write_text(json.dumps(worse))
    facts = read_all("practice", PEOPLE, None)
    assert {f.doc_kind for f in facts} >= {"purchase_order", "registry_extract", "supplier_invoice"}
    states = {name: json.loads(path.read_text()) for name, path in by_name.items()}
    assert states["registry_extract-REG-12480740.pdf"]["llm_pending"] is True
    assert states["supplier_invoice-28949.pdf"]["llm_pending"] is True
    assert states["purchase_order-6.html"]["llm_pending"] is False


# --- task 6b fix round 2: issuer in one Gemini fact, no vacuous entity, nearest entity, markers ------


def issuer_after(tmp_path, monkeypatch, name, text, reading):
    doc = fake_pdf(tmp_path, monkeypatch, name, text)
    return only(read_document(doc, STAFF, FakeLlm(reading), cache_dir=tmp_path / str(len(list(tmp_path.iterdir())))),
                "issuer")


def test_issuer_needs_one_gemini_fact_in_a_sender_role_with_name_and_number(tmp_path, monkeypatch):
    together = [{"kind": "party", "label": "Supplier", "subject_name": "Sellco Gear Works Ltd",
                 "quote": "Sellco Gear Works Ltd 1 Station Street Tolland REG-11111111"}]
    assert not issuer_after(tmp_path, monkeypatch, "supplier_invoice-71.pdf", INVENTED_INVOICE, together).needs_review
    apart = [{"kind": "party", "label": "Supplier", "subject_name": "Sellco Gear Works Ltd",
              "quote": "Sellco Gear Works Ltd"},
             {"kind": "field", "label": "REG", "value": "REG-11111111", "quote": "REG-11111111"}]
    assert issuer_after(tmp_path, monkeypatch, "supplier_invoice-72.pdf", INVENTED_INVOICE, apart).needs_review
    # the name and number together, but in the addressee role: not the issuer
    addressee = [{"kind": "party", "label": "BILL TO", "subject_name": "Sellco Gear Works Ltd",
                  "quote": "Sellco Gear Works Ltd REG-11111111"}]
    assert issuer_after(tmp_path, monkeypatch, "supplier_invoice-73.pdf", INVENTED_INVOICE, addressee).needs_review


def test_a_buyer_read_as_issuer_is_never_confirmed_by_its_addressee_role(tmp_path, monkeypatch):
    text = ("                                  BILL TO       Buyer Corp\n"
            "Sellwide Parts Ltd                                 INVOICE\n1 Station Street\nTolland\n\n"
            + "Date".ljust(20) + "2025-09-01\n" + "Purchase order".ljust(20) + "PO-1\n")
    reading = [{"kind": "party", "label": "BILL TO", "subject_name": "Buyer Corp", "quote": "BILL TO Buyer Corp"},
               {"kind": "party", "label": "Supplier", "subject_name": "Sellwide Parts Ltd",
                "quote": "Sellwide Parts Ltd"}]
    issuer = issuer_after(tmp_path, monkeypatch, "supplier_invoice-74.pdf", text, reading)
    assert not (issuer.subject_name == "Buyer Corp" and not issuer.needs_review)


NO_ENTITY_ROW = (
    "            REGISTRAR OF COMPANIES\n                                   Registration number REG-11111111\n\n"
    "Company name                          Acme Widgets Ltd\n\n"
    "STATUS                                active\n\n"
    "SHAREHOLDERS\n\n" + "  " + "NAME".ljust(60) + "HOLDING".ljust(40) + "SINCE\n\n"
    + "  " + "Ann B. Example".ljust(60) + "60 percent".ljust(40) + "23 Mar 2021\n")


def test_without_an_entity_row_the_entity_is_not_confirmed_by_default(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-11111111.pdf", NO_ENTITY_ROW)
    owner = [{"kind": "owner_of", "subject_name": "Ann B. Example", "value": "60 percent", "quote": "Ann B. Example"}]
    facts = read_document(doc, STAFF, FakeLlm(owner), cache_dir=tmp_path / "a")
    assert only(facts, "owner_of", source="parser").needs_review
    # Gemini names the entity explicitly and the parser finds that name in the text: established on it
    named = owner + [{"kind": "party", "label": "Entity", "subject_name": "Acme Widgets Ltd",
                      "quote": "Acme Widgets Ltd"}]
    facts = read_document(doc, STAFF, FakeLlm(named), cache_dir=tmp_path / "b")
    link = only(facts, "owner_of", source="parser")
    assert established(link) and link.counterparty == "Acme Widgets Ltd"
    # a name the document does not contain never confirms
    invented = owner + [{"kind": "party", "label": "Entity", "subject_name": "Nowhere Holdings Ltd",
                         "quote": "Ann B. Example"}]
    facts = read_document(doc, STAFF, FakeLlm(invented), cache_dir=tmp_path / "c")
    assert only(facts, "owner_of", source="parser").needs_review


def entity_page(entity, owner):
    return ("            REGISTRAR OF COMPANIES\n\n" + "ENTITY".ljust(38) + entity + "\n\n"
            + "STATUS".ljust(38) + "active\n\nSHAREHOLDERS\n\n" + "  " + "NAME".ljust(60) + "HOLDING".ljust(40)
            + "SINCE\n\n" + "  " + owner.ljust(60) + "100 percent".ljust(40) + "23 Mar 2021\n")


def two_entity_reading(*extra):
    return ([{"kind": "owner_of", "subject_name": n, "quote": n} for n in ("Ann B. Example", "Carl D. Sample")]
            + [{"kind": "party", "label": "ENTITY", "subject_name": e, "quote": e}
               for e in ("Realco Mining Ltd", "Otherco Trading Ltd", *extra)])


def test_owner_rows_attach_to_the_nearest_preceding_entity(tmp_path, monkeypatch):
    pages = [entity_page("Realco Mining Ltd", "Ann B. Example"), entity_page("Otherco Trading Ltd", "Carl D. Sample")]
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-80.pdf", "")
    monkeypatch.setattr(reader, "pdf_pages", lambda path: pages)
    facts = read_document(doc, STAFF, FakeLlm(two_entity_reading()), cache_dir=tmp_path / "a")
    owners = {f.subject_name: f for f in facts if f.kind == "owner_of" and f.source == "parser"}
    assert owners["Ann B. Example"].counterparty == "Realco Mining Ltd" and established(owners["Ann B. Example"])
    carl = owners["Carl D. Sample"]  # not on the staff list: no person link, but the fact is not on review
    assert carl.counterparty == "Otherco Trading Ltd" and not carl.needs_review
    # Gemini reads an entity the parser did not: every link goes to review
    facts, cached = facts_and_cache(tmp_path, doc, FakeLlm(two_entity_reading("Thirdco Ltd")))
    assert all(f.needs_review for f in facts if f.kind == "owner_of" and f.source == "parser")


def test_owner_table_with_no_unambiguous_entity_block_needs_review(tmp_path, monkeypatch):
    table = ("SHAREHOLDERS\n\n" + "  " + "NAME".ljust(60) + "HOLDING".ljust(40) + "SINCE\n\n"
             + "  " + "Ann B. Example".ljust(60) + "100 percent".ljust(40) + "23 Mar 2021\n\n\n\n\n\n")
    text = (table + "ENTITY".ljust(38) + "Realco Mining Ltd\n\n" + "ENTITY".ljust(38) + "Otherco Trading Ltd\n")
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-81.pdf", text)
    facts, cached = facts_and_cache(tmp_path, doc, FakeLlm(two_entity_reading()))
    assert only(facts, "owner_of", source="parser").needs_review
    assert any("Realco Mining Ltd" in w and "Otherco Trading Ltd" in w for w in cached["parse_warnings"])


def test_a_one_or_two_digit_value_is_kept_outside_the_marker_layout(tmp_path, monkeypatch):
    text = ("Sellco Gear Works Ltd\n\n" + "Terms (days)".ljust(30) + "30\n" + "Department".ljust(30) + "07\n"
            + "Order date".ljust(30) + "2025-01-02\n")
    facts = read_document(fake_pdf(tmp_path, monkeypatch, "purchase_order-82.pdf", text), STAFF, None)
    assert only(facts, "payment_terms").value == "30"
    assert only(facts, "field", label="Department").value == "07"


def test_registry_kind_is_exact_and_signatories_need_a_party_of_the_document(tmp_path):
    from auditclue.reader_common import is_registry_kind

    assert is_registry_kind("registry_extract") and not is_registry_kind("asset_register")
    rows = [("Supplier", "Quillon Rivet Works Ltd"), ("Signed for Quillon Rivet Works Ltd", "Ann B. Example"),
            ("Signed for Goods", "Bob C. Sample"), ("Signed for Warehouse", "Bob C. Sample")]
    html = ('<html><head><title>Contract file C-2</title></head><body><table class="kv">'
            + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows) + "</table></body></html>")
    facts = read_document(make_doc(tmp_path, "contract_file-c-2.html", html, "text/html"), STAFF, None)
    assert [(f.subject_name, f.details["signatory_for"]) for f in facts if is_signatory(f)] == [
        ("Ann B. Example", "Quillon Rivet Works Ltd")]
    assert not [f for f in facts if f.kind == "party" and f.subject_name == "Bob C. Sample"]


def test_a_document_that_raises_is_reported_as_failed(tmp_path, monkeypatch, capsys):
    make_dataset(tmp_path, monkeypatch, ("purchase_order-6", "registry_extract-REG-12480740"))
    real = reader.read_document

    def broken(doc, *args, **kwargs):
        if doc.filename.startswith("registry_extract"):
            raise RuntimeError("parser exploded")
        return real(doc, *args, **kwargs)

    monkeypatch.setattr(reader, "read_document", broken)
    reader.main(["practice", "--no-llm"])
    out = capsys.readouterr().out
    assert "documents that failed to read: 1" in out and "registry_extract-REG-12480740.pdf" in out


# --- task 6c: issuer and registry entity asked for as ONE fact with name and registry ID ----------


def test_prompt_asks_for_the_issuer_and_the_entity_as_one_fact_with_their_registry_id():
    task = reader_llm_module().DOCUMENT_TASK.lower()
    assert "issuer" in task and "one fact" in task and "registry id" in task
    assert "entity" in task


def reader_llm_module():
    from auditclue import reader_llm

    return reader_llm


def test_one_gemini_issuer_fact_with_name_and_number_establishes_the_issuer(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "supplier_invoice-90.pdf", INVENTED_INVOICE)
    issuer_fact = {"kind": "issuer", "subject_name": "Sellco Gear Works Ltd", "value": "REG-11111111",
                   "quote": "Sellco Gear Works Ltd"}
    facts, cached = facts_and_cache(tmp_path, doc, FakeLlm([issuer_fact]))
    assert [(f.source, f.needs_review) for f in facts if f.kind == "issuer"] == [("parser", False)]
    assert cached["llm_reading"]["document"]["prompt"] == reader_llm_module().PROMPT_VERSION
    buyer_number = {**issuer_fact, "value": "REG-99999999"}
    facts = read_document(doc, STAFF, FakeLlm([buyer_number]), cache_dir=tmp_path / "b")
    assert all(f.needs_review for f in facts if f.kind == "issuer")


def test_one_gemini_entity_fact_with_name_and_number_confirms_the_entity(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "registry_extract-REG-70000001.pdf", MARKED_REGISTRY)
    entity = {"kind": "party", "label": "Entity", "subject_name": "Quillon Rivet Works Ltd", "value": "REG-70000001",
              "quote": "Quillon Rivet Works Ltd"}
    facts = read_document(doc, STAFF, FakeLlm(ANN_ROWS + [entity]), cache_dir=tmp_path / "a")
    links = [f for f in facts if f.kind in ("owner_of", "director") and f.source == "parser"]
    assert len(links) == 2 and all(established(f) for f in links)


def test_a_stored_reading_without_the_prompt_key_stays_valid(tmp_path, monkeypatch):
    doc = fixture_doc("registry_extract-REG-12480740")
    llm = FakeLlm([{"kind": "owner_of", "subject_name": n, "quote": n} for n in REG_NAMES] + [WEXLEY_ENTITY])
    first, _ = facts_and_cache(tmp_path, doc, llm)
    path = tmp_path / "facts" / f"{doc.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["document"].pop("prompt")
    cached["reader_version"] = 1
    path.write_text(json.dumps(cached))
    again, cached = facts_and_cache(tmp_path, doc, ExplodingLlm())
    assert again == first and not cached["llm_pending"]


# --- task 6d: a quote whose tokens sit in order on ONE layout line (other column text between) ------

LINE_TEXT = ("Payslip P-1\n"
             "    EMPLOYEE        Employee number   481815        Ann B. Example\n"
             "    Department      Finance\n")


def line_quote_facts(quote, kind="field"):
    from auditclue.reader_common import Parsed
    from auditclue.reader_llm import document_reading_facts

    doc = Document(document_id="doc-line", filename="payslip-1.pdf", content_type="application/pdf",
                   entry_ids=[], path=Path("payslip-1.pdf"))
    reading = {"facts": [{"kind": kind, "label": "Employee", "value": "Ann B. Example", "quote": quote}]}
    return document_reading_facts(doc, Parsed(text=LINE_TEXT), reading)


def test_quote_with_its_tokens_in_order_on_one_line_is_kept_and_marked():
    facts = line_quote_facts("EMPLOYEE Ann B. Example")
    assert len(facts) == 1 and facts[0].quote == "EMPLOYEE Ann B. Example"
    assert facts[0].quote_match == "line" and "quote_match" not in facts[0].details
    plain = line_quote_facts("Department Finance")  # found as written: no mark
    assert len(plain) == 1 and plain[0].quote_match is None and "quote_match" not in plain[0].details


def test_line_quote_rule_is_not_looser_than_one_line_in_order_all_tokens():
    assert line_quote_facts("EMPLOYEE Ann B. Example Finance") == []  # in order, but across two lines
    assert line_quote_facts("Ann B. Example EMPLOYEE") == []  # out of order
    assert line_quote_facts("EMPLOYEE Ann Q. Example") == []  # a token not on the line


def test_a_person_beside_another_persons_label_is_not_established(tmp_path, monkeypatch):
    text = ("Sellco Gear Works Ltd\n\n"
            + "Employee".ljust(20) + "Ann B. Example".ljust(30) + "Manager".ljust(20) + "Bob C. Sample\n"
            + "Pay period".ljust(20) + "2025-04\n" + "Net pay".ljust(20) + "USD 10.00\n")
    doc = fake_pdf(tmp_path, monkeypatch, "payslip-91.pdf", text)
    wrong = [{"kind": "employee", "subject_name": "Bob C. Sample", "quote": "Employee Bob C. Sample"}]
    facts = read_document(doc, STAFF, FakeLlm(wrong), cache_dir=tmp_path / "facts")
    assert not [f for f in facts if f.kind == "employee" and not f.needs_review]
    bob = [f for f in facts if f.kind == "employee" and f.source == "llm"]
    assert bob and bob[0].quote_match == "line" and bob[0].needs_review


# --- task 6e: a quote equal to a label/value pair the parser itself read ---------------------------

PAIR_PAYSLIP = ("Sellco Gear Works Ltd" + " " * 60 + "Payslip\n"
                "1 Station Street" + " " * 40 + "No. PAYSLIP-2025-04-1\n\n"
                "    " + "EMPLOYEE".ljust(63) + "Employee number".ljust(28) + "481815\n"
                "    " + "Ann B. Example".ljust(63) + "Person ID".ljust(28) + "p-00001\n\n"
                + " " * 67 + "Pay period".ljust(28) + "2025-04\n"
                + " " * 67 + "Department".ljust(28) + "Finance\n\n"
                "  Gross pay" + " " * 40 + "USD 4,374.83\n")


def test_quote_equal_to_a_parser_pair_across_lines_is_kept_marked_and_established(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "payslip-95.pdf", PAIR_PAYSLIP)
    gemini = [{"kind": "employee", "subject_name": "Ann B. Example", "quote": "EMPLOYEE Ann B. Example"}]
    facts = read_document(doc, STAFF, FakeLlm(gemini), cache_dir=tmp_path / "facts")
    employee = only(facts, "employee", source="parser")
    assert established(employee) and employee.person_id == "p-00001"
    attributed = [f for f in facts if f.person_id == "p-00001" and f.kind != "employee" and f.source == "parser"]
    assert attributed and not any(f.needs_review for f in attributed)
    cached = read_cached(tmp_path, doc)
    reading_facts = reader.document_reading_facts(doc, reader._parse(doc), cached["llm_reading"]["document"])
    assert [f.quote_match for f in reading_facts] == ["pair"]


def test_quote_pairing_a_label_with_another_labels_value_is_rejected(tmp_path, monkeypatch):
    doc = fake_pdf(tmp_path, monkeypatch, "payslip-96.pdf", PAIR_PAYSLIP)
    parsed = reader._parse(doc)
    reading = {"facts": [{"kind": "field", "label": "Person ID", "value": "Ann B. Example",
                          "quote": "Person ID Ann B. Example"}]}
    assert reader.document_reading_facts(doc, parsed, reading) == []


def test_two_employees_in_two_columns_the_other_name_is_not_established(tmp_path, monkeypatch):
    text = ("Sellco Gear Works Ltd\n\n"
            "    " + "EMPLOYEE".ljust(40) + "MANAGER\n"
            "    " + "Ann B. Example".ljust(40) + "Bob C. Sample\n\n"
            + "Pay period".ljust(20) + "2025-04\n")
    doc = fake_pdf(tmp_path, monkeypatch, "payslip-97.pdf", text)
    wrong = [{"kind": "employee", "subject_name": "Bob C. Sample", "quote": "EMPLOYEE Bob C. Sample"}]
    facts = read_document(doc, STAFF, FakeLlm(wrong), cache_dir=tmp_path / "facts")
    assert not [f for f in facts if f.kind == "employee" and not f.needs_review]
    assert not [f for f in facts if f.subject_name == "Bob C. Sample" and f.kind == "employee"
                and f.source == "llm" and not f.needs_review]


# --- task 24: documents with no text layer are established by two independent readings ------------

from auditclue.crosschecks import run_crosschecks  # noqa: E402


class TwoModelLlm:
    """A fake Gemini with a primary, a second and fallback models. `answers[model]` is that model's reading;
    `failing[model]` is the error that model raises on every call. Thread-safe call log of model names."""

    def __init__(self, answers: dict[str, list[dict]], failing: dict | None = None, *, model="fake-pro",
                 second_model="fake-flash", fallback_models=("fake-spare",)):
        import threading

        self.answers, self.failing = answers, dict(failing or {})
        self.model, self.second_model, self.fallback_models = model, second_model, list(fallback_models)
        self.calls: list[str] = []
        self.lock = threading.Lock()

    def extract(self, parts, schema, model=None):
        name = model or self.model
        with self.lock:
            self.calls.append(name)
        if name in self.failing:
            raise self.failing[name]
        return schema.model_validate({"facts": self.answers.get(name, [])})


CLAIM_FORM = """<html><head><title>Expense claim form EC-77</title></head><body>
<div class="lk-name">Quillmere Tools Ltd</div>
<table class="kv"><tr><th>Claim</th><td>EC-77</td></tr><tr><th>Submitted on</th><td>2025-04-24</td></tr></table>
<table class="kv wide ruled"><tr><th>Claimant</th><td>Ann B. Example</td></tr><tr><th>Person ID</th><td>p-00001</td></tr>
<tr><th>Approved by</th><td>Bob C. Sample (p-00002)</td></tr><tr><th>Reimbursed on</th><td>2025-04-29</td></tr></table>
<table class="lines"><thead><tr><th>Line</th><th>Category</th><th>Merchant</th><th>Expense date</th><th>Claimed</th>
<th>Note</th></tr></thead><tbody>
<tr><td>1</td><td>Travel</td><td>Roadmile Rentals</td><td>2025-04-05</td><td>88.40</td><td>-</td></tr>
</tbody></table></body></html>"""


def receipt_reading(total="USD 63.25", merchant="Roadmile Rentals"):
    return [{"kind": "issuer", "subject_name": merchant, "quote": merchant},
            {"kind": "field", "label": "Receipt No.", "value": "R5550001", "quote": "Receipt No. R5550001"},
            {"kind": "date", "label": "Date", "value": "5 April 2025", "quote": "Date 5 April 2025"},
            {"kind": "amount", "label": "Total", "value": total, "quote": f"Total {total}"}]


def image_doc(tmp_path: Path, name="expense_receipt-77.1.jpg") -> Document:
    path = tmp_path / name
    path.write_bytes(b"\xff\xd8\xff\xe0 not really a photo of a receipt")
    return Document(document_id="doc-" + name.split(".")[0].replace("_", "-"), filename=name, path=path,
                    content_type="image/jpeg", entry_ids=["E1"])


def claim_doc(tmp_path: Path) -> Document:
    return make_doc(tmp_path, "claim_form-77.html", CLAIM_FORM, "text/html")


def settled(fact) -> bool:  # the gate's and the cross-checks' rule (no resolution needed)
    return not fact.needs_review and not fact.unverified_quote


def test_image_with_two_agreeing_readings_is_established_and_the_claim_check_fires(tmp_path):
    receipt = image_doc(tmp_path)
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    facts = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro", "fake-flash"]
    total = only(facts, "amount")
    assert settled(total) and total.value == "63.25" and "two readings" in total.locator
    assert settled(only(facts, "issuer")) and only(facts, "issuer").subject_name == "Roadmile Rentals"
    cached = read_cached(tmp_path, receipt)
    assert cached["llm_pending"] is False and cached["llm_steps"] == ["document", "second_reading"]
    assert {step: r["model"] for step, r in cached["llm_reading"].items()} == {"document": "fake-pro",
                                                                               "second_reading": "fake-flash"}
    claim = read_document(claim_doc(tmp_path), STAFF, None)
    found = [m for m in run_crosschecks(claim + facts, None, None) if m.check == "claim_above_receipt"]
    assert len(found) == 1 and "88.40" in found[0].description and "63.25" in found[0].description


def test_disagreeing_amount_needs_review_and_raises_no_mismatch(tmp_path):
    receipt = image_doc(tmp_path)
    llm = TwoModelLlm({"fake-pro": receipt_reading("USD 63.25"), "fake-flash": receipt_reading("USD 68.25")})
    facts = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    totals = [f for f in facts if f.kind == "amount"]
    assert totals and not any(settled(f) for f in totals)
    assert settled(only(facts, "issuer"))  # what the two readings agree on is still established
    claim = read_document(claim_doc(tmp_path), STAFF, None)
    assert not [m for m in run_crosschecks(claim + facts, None, None) if m.check == "claim_above_receipt"]


def test_readings_agree_on_names_by_the_name_rule_and_on_dates_exactly(tmp_path):
    receipt = image_doc(tmp_path)
    first = receipt_reading() + [{"kind": "claimed_by", "subject_name": "Ann B. Example", "quote": "Ann B. Example"}]
    second = receipt_reading() + [{"kind": "claimed_by", "subject_name": "ann b.  example", "quote": "ann b. example"}]
    second[2] = {**second[2], "value": "6 April 2025"}
    facts = read_document(receipt, STAFF, TwoModelLlm({"fake-pro": first, "fake-flash": second}))
    claimants = [f for f in facts if f.kind == "claimed_by"]
    assert len(claimants) == 1 and settled(claimants[0]) and claimants[0].person_id == "p-00001"
    assert not any(settled(f) for f in facts if f.kind == "date")


def test_one_reading_missing_leaves_the_image_pending_and_the_next_run_completes_it(tmp_path):
    receipt = image_doc(tmp_path)
    broken = TwoModelLlm({"fake-pro": receipt_reading()},
                         failing={"fake-flash": ValueError("400 bad"), "fake-spare": ValueError("400 bad")})
    facts = read_document(receipt, STAFF, broken, cache_dir=tmp_path / "facts")
    cached = read_cached(tmp_path, receipt)
    assert cached["llm_pending"] is True and set(cached["llm_reading"]) == {"document"}
    assert facts and not any(settled(f) for f in facts)
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    facts = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-flash"] and settled(only(facts, "amount"))
    assert read_cached(tmp_path, receipt)["llm_pending"] is False


def test_an_llm_with_a_single_model_gives_no_second_reading(tmp_path):
    receipt = image_doc(tmp_path)
    facts = read_document(receipt, STAFF, FakeLlm(receipt_reading()), cache_dir=tmp_path / "facts")
    cached = read_cached(tmp_path, receipt)
    assert cached["llm_pending"] is True and set(cached["llm_reading"]) == {"document"}
    assert only(facts, "amount").unverified_quote is True


def test_image_only_pdf_is_read_twice(tmp_path):
    doc = blank_pdf_doc(tmp_path)
    reading = [{"kind": "amount", "label": "Total", "quote": "Total 5.00", "value": "5.00"}]
    llm = TwoModelLlm({"fake-pro": reading, "fake-flash": reading})
    facts = read_document(doc, PEOPLE, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro", "fake-flash"] and settled(only(facts, "amount"))


def test_text_documents_keep_the_parser_and_gemini_rule(tmp_path):
    doc = fixture_doc("supplier_invoice-28949")
    gemini = [{"kind": "approved_by", "subject_name": "Someone Q. Invented", "quote": "Someone Q. Invented"}]
    two = TwoModelLlm({"fake-pro": gemini, "fake-flash": gemini})
    with_two = read_document(doc, PEOPLE, two, cache_dir=tmp_path / "two")
    with_one = read_document(doc, PEOPLE, FakeLlm(gemini), cache_dir=tmp_path / "one")
    assert two.calls == ["fake-pro"]
    assert set(json.loads((tmp_path / "two" / f"{doc.document_id}.json").read_text())["llm_reading"]) == {"document"}
    assert [f.model_dump() for f in with_two] == [f.model_dump() for f in with_one]


def test_a_429_after_the_retries_falls_back_to_the_next_model(tmp_path, monkeypatch):
    monkeypatch.setattr(reader, "_sleep", lambda seconds: None)
    receipt = image_doc(tmp_path)
    llm = TwoModelLlm({"fake-flash": receipt_reading(), "fake-spare": receipt_reading()},
                      failing={"fake-pro": Http429("429 RESOURCE_EXHAUSTED")})
    budget = reader._LlmBudget(llm, 100)
    facts = read_document(receipt, STAFF, reader.RetryingLlm(budget), cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro"] * 3 + ["fake-flash", "fake-spare"]  # two retries, then the next models
    models = {step: r["model"] for step, r in read_cached(tmp_path, receipt)["llm_reading"].items()}
    assert models == {"document": "fake-flash", "second_reading": "fake-spare"}  # never one model twice
    assert settled(only(facts, "amount")) and budget.calls == 5


def test_every_model_failing_leaves_the_document_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(reader, "_sleep", lambda seconds: None)
    receipt = image_doc(tmp_path)
    error = Http503("503 UNAVAILABLE")
    llm = TwoModelLlm({}, failing={"fake-pro": error, "fake-flash": error, "fake-spare": error})
    read_document(receipt, STAFF, reader.RetryingLlm(llm), cache_dir=tmp_path / "facts")
    cached = read_cached(tmp_path, receipt)
    assert cached["llm_pending"] is True and cached["llm_error"] == "Http503" and not cached["llm_reading"]
    assert len(llm.calls) == 9


def test_the_call_budget_also_caps_the_fallback_models(tmp_path, monkeypatch):
    monkeypatch.setattr(reader, "_sleep", lambda seconds: None)
    receipt = image_doc(tmp_path)
    llm = TwoModelLlm({}, failing={"fake-pro": Http429("429"), "fake-flash": Http429("429")})
    budget = reader._LlmBudget(llm, 4)
    read_document(receipt, STAFF, reader.RetryingLlm(budget), cache_dir=tmp_path / "facts")
    assert len(llm.calls) == 4 and read_cached(tmp_path, receipt)["llm_pending"] is True


def test_two_readings_reconcile_again_offline_with_the_same_result(tmp_path, monkeypatch):
    receipt = image_doc(tmp_path)
    second = receipt_reading("USD 68.25") + [{"kind": "address", "value": "1 Mill Lane", "quote": "1 Mill Lane"}]
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": second})
    first_run = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    monkeypatch.setattr(reader, "READER_VERSION", reader.READER_VERSION + 1)
    again = read_document(receipt, STAFF, ExplodingLlm(), cache_dir=tmp_path / "facts")
    assert [f.model_dump() for f in again] == [f.model_dump() for f in first_run] and len(llm.calls) == 2
    from auditclue.reader_llm import two_readings_facts

    cached = read_cached(tmp_path, receipt)
    runs = {json.dumps([f.model_dump() for f in two_readings_facts(
        receipt, None, cached["llm_reading"]["document"], cached["llm_reading"]["second_reading"])[0]])
        for _ in range(3)}
    assert len(runs) == 1


def test_image_reading_in_a_concurrent_run_counts_two_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    documents = tmp_path / "practice" / "documents"
    documents.mkdir(parents=True)
    receipt = image_doc(documents)
    stored = documents / f"{receipt.document_id}__{receipt.filename}"
    receipt.path.rename(stored)
    (tmp_path / "practice" / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "practice" / "state" / "pbc.jsonl").write_text(json.dumps(
        {"entry_ids": ["E1"], "units": 1, "status": "ready", "documents": [
            {"document_id": receipt.document_id, "filename": receipt.filename, "content_type": "image/jpeg",
             "download_path": "/x", "sha256": None}]}) + "\n")
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    facts = read_all("practice", STAFF, llm, llm_workers=2)
    assert sorted(llm.calls) == ["fake-flash", "fake-pro"] and settled(only(facts, "amount"))


def test_a_first_reading_made_with_an_older_prompt_is_read_again_before_the_two_count(tmp_path):
    receipt = image_doc(tmp_path)
    read_document(receipt, STAFF, TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()}),
                  cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    del cached["llm_reading"]["document"]["prompt"]  # as stored by an earlier reader
    cached["reader_version"] = 0
    path.write_text(json.dumps(cached))
    offline = read_document(receipt, STAFF, None, cache_dir=tmp_path / "facts")
    assert not any(settled(f) for f in offline) and read_cached(tmp_path, receipt)["llm_pending"] is True
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    facts = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro"] and settled(only(facts, "amount"))
    stored = read_cached(tmp_path, receipt)
    from auditclue.reader_llm import PROMPT_VERSION

    assert stored["llm_pending"] is False and stored["llm_reading"]["document"]["prompt"] == PROMPT_VERSION


def test_a_failed_re_reading_keeps_the_older_first_reading(tmp_path):
    receipt = image_doc(tmp_path)
    read_document(receipt, STAFF, TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()}),
                  cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    del cached["llm_reading"]["document"]["prompt"]
    cached["reader_version"] = 0
    path.write_text(json.dumps(cached))
    broken = TwoModelLlm({}, failing={"fake-pro": ValueError("400 bad"), "fake-spare": ValueError("400 bad")})
    read_document(receipt, STAFF, broken, cache_dir=tmp_path / "facts")
    stored = read_cached(tmp_path, receipt)
    assert stored["llm_pending"] is True and set(stored["llm_reading"]) == {"document", "second_reading"}
    assert "prompt" not in stored["llm_reading"]["document"]
