"""Task 52: outside review round 2 on the reader: read_all takes the case's ledger date order itself (the reader and
cross-check CLIs never load the people graph that used to set it), and a cached pair of readings whose SECOND
reading is the stale one is read again instead of staying pending forever."""

import json

from auditclue import reader, registers
from auditclue.reader import read_all, read_document
from test_reader import STAFF, TwoModelLlm, image_doc, only, read_cached, receipt_reading


def _case_with(tmp_path, monkeypatch, name, html, order):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(registers._LEDGER, "day_first", None)
    documents, state = tmp_path / "practice" / "documents", tmp_path / "practice" / "state"
    documents.mkdir(parents=True)
    state.mkdir()
    doc_id = "doc-0a1b2c3d4e5f60718293"
    (documents / f"{doc_id}__{name}").write_text(html)
    (state / "pbc.jsonl").write_text(json.dumps({"entry_ids": ["E1"], "units": 1, "status": "ready", "documents": [
        {"document_id": doc_id, "filename": name, "content_type": "text/html",
         "download_path": f"/api/practice/documents/{doc_id}", "sha256": None}]}) + "\n")
    (state / "ingest_summary.json").write_text(json.dumps({"ledger": {"date_format": order}}))


LOAN = "<html><body><table class='kv'><tr><th>Due on</th><td>04/03/2025</td></tr></table></body></html>"


def test_read_all_reads_ambiguous_document_dates_in_the_ledgers_detected_order(tmp_path, monkeypatch):
    _case_with(tmp_path, monkeypatch, "loan_notice-1.html", LOAN, "dmy")
    facts = read_all("practice", STAFF)
    assert [f.value for f in facts if f.kind == "date"] == ["2025-03-04"]
    cached = json.loads(next((tmp_path / "practice" / "state" / "facts").glob("*.json")).read_text())
    assert cached["ledger_day_first"] is True


def test_a_cache_written_under_another_ledger_order_is_reconciled_again(tmp_path, monkeypatch):
    _case_with(tmp_path, monkeypatch, "loan_notice-1.html", LOAN, "mdy")
    assert [f.value for f in read_all("practice", STAFF) if f.kind == "date"] == ["2025-04-03"]
    (tmp_path / "practice" / "state" / "ingest_summary.json").write_text(json.dumps({"ledger": {"date_format": "dmy"}}))
    registers._LEDGER["day_first"] = None
    assert [f.value for f in read_all("practice", STAFF) if f.kind == "date"] == ["2025-03-04"]


def test_a_stale_second_reading_is_read_again_and_the_document_completes(tmp_path, monkeypatch):
    receipt = image_doc(tmp_path)
    read_document(receipt, STAFF, TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()}),
                  cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["document"]["prompt"] = "v1"
    cached["llm_reading"]["second_reading"]["prompt"] = "v2"
    cached["reader_version"] = 0
    path.write_text(json.dumps(cached))
    monkeypatch.setattr(reader, "PROMPT_VERSION", "v3")
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    facts = read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    stored = read_cached(tmp_path, receipt)
    assert sorted(llm.calls) == ["fake-flash", "fake-pro"]
    assert stored["llm_pending"] is False and not only(facts, "amount").needs_review


def test_a_second_reading_without_a_model_is_read_again(tmp_path, monkeypatch):
    receipt = image_doc(tmp_path)
    read_document(receipt, STAFF, TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()}),
                  cache_dir=tmp_path / "facts")
    path = tmp_path / "facts" / f"{receipt.document_id}.json"
    cached = json.loads(path.read_text())
    cached["llm_reading"]["second_reading"]["model"] = None
    cached["reader_version"] = 0
    path.write_text(json.dumps(cached))
    llm = TwoModelLlm({"fake-pro": receipt_reading(), "fake-flash": receipt_reading()})
    read_document(receipt, STAFF, llm, cache_dir=tmp_path / "facts")
    assert read_cached(tmp_path, receipt)["llm_pending"] is False and llm.calls == ["fake-flash"]


def test_a_worker_that_raises_keeps_the_documents_code_facts(tmp_path, monkeypatch):
    _case_with(tmp_path, monkeypatch, "loan_notice-1.html", LOAN, "mdy")
    facts_dir = tmp_path / "practice" / "state" / "facts"
    real = reader.read_document

    def flaky(doc, people, llm=None, **kw):
        if llm is not None:
            raise RuntimeError("worker broke")
        out = real(doc, people, llm, **kw)
        path = facts_dir / f"{doc.document_id}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "llm_pending": True}))  # wants the LLM
        return out

    monkeypatch.setattr(reader, "read_document", flaky)
    failures = []
    facts = read_all("practice", STAFF, TwoModelLlm({}), failures=failures)
    assert [f.value for f in facts if f.kind == "date"] == ["2025-04-03"] and failures
