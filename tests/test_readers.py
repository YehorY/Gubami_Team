import json
import sys
from pathlib import Path

import pytest

from auditclue.gemini import MessageReader, Reading, redact, validate
from auditclue.readers import _parse_pdf_pages, read_csv, read_document, read_html, read_pdf


def test_redact_masks_keys_in_error_text():
    assert redact("401 for key AIza-secret on request", ["AIza-secret", ""]) == "401 for key *** on request"

DOCS = Path(__file__).parent / "fixtures" / "s2" / "documents"


def fields(doc):
    return {(s, r, f): v for s, r, f, v in doc.fields}


def test_html_label_value_pairs_tables_and_footer_ignored():
    doc = read_document(DOCS / "doc-a1__personnel_file-p-005.html", "text/html")
    got = fields(doc)
    assert doc.title == "Personnel file"
    assert got[("", 0, "Payroll account")] == "ACCT-111"
    assert got[("Emergency contacts and household", 0, "Contact")] == "Sam Payee"
    assert got[("Emergency contacts and household", 0, "Address")] == "1 Elm Road; Tolland"
    assert not any("Synthetic" in v for v in got.values())  # page footer table skipped


def test_html_div_cells_and_messages():
    setup = fields(read_document(DOCS / "doc-a2__payee_setup-ACCT-111.html", "text/html"))
    assert setup[("", 0, "Payee name as keyed")] == "Shadow Agency"
    msgs = fields(read_document(DOCS / "doc-a4__entry_correspondence-22.html", "text/html"))
    assert msgs[("message", 0, "from")] == "Dana Payee (p-005)"
    assert msgs[("message", 0, "to")] == "Ann Clerk (p-001)"
    assert msgs[("message", 1, "body")] == "It is in the next run."


def test_csv_preamble_and_titled_sections():
    doc = read_csv("Record,Incentive statement\nEmployee number,541303\n\nPeriod,Payout\n2025-Q4,137.50\n\n"
                   "Invoices credited after the period\nInvoice,Net amount\nINV-1,10.00\n")
    got = fields(doc)
    assert doc.title == "Incentive statement"
    assert got[("", 0, "Employee number")] == "541303"
    assert got[("table1", 0, "Payout")] == "137.50"
    assert got[("Invoices credited after the period", 0, "Invoice")] == "INV-1"


def test_pdf_is_left_for_a_reader_not_guessed():
    assert read_document(DOCS / "doc-a6__payslip-p-005.pdf", "application/pdf").status == "needs_reader"
    assert read_html("<html></html>").fields == []


def test_real_practice_pdfs_are_parsed_by_pypdf():
    practice_docs = Path(__file__).parents[1] / "data" / "practice" / "documents"
    payslip = practice_docs / "doc-8f818be65b94edd1e6c8__payslip-12322.pdf"
    reg = practice_docs / "doc-694792b5b1e5a271c1c3__registry_extract-REG-12480740.pdf"
    if not payslip.is_file() and not reg.is_file():
        pytest.skip("practice PDF documents not present in data/practice/documents")
    if payslip.is_file():
        doc = read_document(payslip, "application/pdf")
        assert doc.status == "parsed"
        got = fields(doc)
        assert any(k[2].lower() == "paid to account" for k in got)
    if reg.is_file():
        doc = read_document(reg, "application/pdf")
        assert doc.status == "parsed"
        assert len(doc.fields) >= 3


def test_read_pdf_raises_loudly_when_pypdf_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(RuntimeError, match="pypdf"):
        read_pdf(DOCS / "doc-a6__payslip-p-005.pdf")


def test_pdf_prefix_matching_does_not_split_compound_labels():
    # "Date of birth 1990-01-01" must NOT be falsely split into ("Date", "of birth 1990-01-01")
    text = "Date of birth 1990-01-01\nDate 2025-04-05\nPaid to account: US12-3456\nEntity: Acme Corp\n"
    pairs = {k: v for _, _, k, v in _parse_pdf_pages([text]).fields}
    assert pairs.get("Date") == "2025-04-05"
    assert pairs.get("Paid to account") == "US12-3456"
    assert pairs.get("Entity") == "Acme Corp"


def test_html_receipt_two_td_tables_are_parsed():
    html = (
        "<html><body class='g-receipt'><div class='pfoot'><table class='pfrow'><tr><td class='pf'>Synthetic</td><td></td></tr></table></div>"
        "<table><tr><td>Receipt No.</td><td class='a'>R8034601</td></tr>"
        "<tr><td>Date</td><td class='a'>April 5, 2025</td></tr></table>"
        "<table><tr class='tot'><td>Tax</td><td class='a'>4.03</td></tr>"
        "<tr class='tot grand'><td>Total</td><td class='a'>USD 71.36</td></tr></table></body></html>"
    )
    got = fields(read_html(html))
    assert got[("", 0, "Receipt No.")] == "R8034601"
    assert got[("", 0, "Total")] == "USD 71.36"
    assert not any("Synthetic" in v for v in got.values())


def test_html_non_receipt_two_td_layout_table_is_ignored():
    html = "<html><body><table><tr><td>Left layout</td><td>Right layout</td></tr></table></body></html>"
    assert read_html(html).fields == []


MESSAGES = [
    {"row": 0, "from": "Dana Payee (p-005)", "to": "Ann Clerk (p-001)", "date": "2025-01-19", "subject": "Claim",
     "body": "I signed the receipts myself, please pay it today."},
    {"row": 1, "from": "Ann Clerk (p-001)", "to": "Dana Payee (p-005)", "date": "2025-01-19", "subject": "Re",
     "body": "It is in the next run."},
]


def test_validation_keeps_only_quotes_and_persons_found_in_the_message():
    reading = Reading.model_validate({"signals": [
        # Packed string with one real ID and one hallucinated ID: must NEVER leak p-999!
        {"row": 0, "label": "admission", "quote": "I signed the  receipts myself",
         "persons": ["Dana Payee (p-005)", "Dana (p-005) and Ghost (p-999)", "Hallucinated Person (p-999)", "Ann Clerk (p-001)"]},
        {"row": 0, "label": "pressure", "quote": "pay it immediately or else"},   # not in the text: dropped
        {"row": 1, "label": "routine", "quote": "It is in the next run."},       # routine: dropped
        {"row": 7, "label": "admission", "quote": "I signed"},                   # no such message: dropped
    ]})
    kept = validate(reading, MESSAGES)
    # p-001 is ONLY in the `to` header of row 0 -> excluded for `admission`; p-999 is hallucinated -> dropped!
    assert len(kept) == 1
    assert kept[0].row == 0 and kept[0].label == "admission"
    assert all("p-999" not in p and "p-001" not in p for p in kept[0].persons)
    assert any("p-005" in p for p in kept[0].persons)


def test_read_pdf_catches_corrupt_internal_errors(monkeypatch, tmp_path):
    import zlib
    import pypdf

    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"%PDF-1.4 broken")

    def boom(*args, **kwargs):
        raise zlib.error("bad stream")

    monkeypatch.setattr(pypdf, "PdfReader", boom)
    assert read_pdf(pdf).status == "needs_reader"


def test_reader_caches_answers_and_skips_without_key(tmp_path):
    calls = []

    def fake(prompt):
        calls.append(prompt)
        return json.dumps({"signals": [{"row": 0, "label": "pressure", "quote": "please pay it today", "persons": []}]})

    cache = tmp_path / "cache.jsonl"
    reader = MessageReader("m", [], cache, generate=fake)
    assert [s.label for s in reader.read(MESSAGES)] == ["pressure"]
    assert [s.label for s in reader.read(MESSAGES)] == ["pressure"]
    assert len(calls) == 1  # second read came from the cache

    offline = MessageReader("m", [], cache)  # no key, no generator: only cached answers
    assert not offline.available
    assert [s.label for s in offline.read(MESSAGES)] == ["pressure"]
    assert offline.read(MESSAGES[1:]) == []
