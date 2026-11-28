"""Task 38: documents no parser reads are read twice (two models); the LLM pass is concurrent, capped and exact.

No network: every test runs with sockets blocked; Gemini is a fake (or GeminiClient over a fake SDK client)."""

import json
import random
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from auditclue import reader
from auditclue.models import Document
from auditclue.reader import document_states, read_all, read_document

FIXTURES = Path(__file__).parent / "fixtures" / "documents"


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(reader, "_sleep", lambda seconds: None)


class Person:
    def __init__(self, person_id, name):
        self.person_id, self.name = person_id, name


class Staff:
    def __init__(self, *people):
        self.people = [Person(*p) for p in people]

    def by_id(self, person_id):
        return next((p for p in self.people if p.person_id == person_id), None)

    def by_name(self, name):
        return next((p for p in self.people if " ".join(name.split()).casefold() == p.name.casefold()), None)


STAFF = Staff(("p-00001", "Ann B. Example"), ("p-00002", "Bob C. Sample"))


class Http429(Exception):
    code = 429


class Http503(Exception):
    code = 503


class TwoModels:
    """A fake Gemini with a primary, a second and a spare model. `answers[model]`: that model's facts;
    `failing[model]`: the error it raises on every call. Thread-safe log of the models called."""

    def __init__(self, answers, failing=None):
        self.answers, self.failing = answers, dict(failing or {})
        self.model, self.second_model, self.fallback_models = "fake-pro", "fake-flash", ["fake-spare"]
        self.calls: list[str] = []
        self.lock = threading.Lock()

    def extract(self, parts, schema, model=None):
        name = model or self.model
        with self.lock:
            self.calls.append(name)
        if name in self.failing:
            raise self.failing[name]
        return schema.model_validate({"facts": self.answers.get(name, [])})


def write_doc(tmp_path: Path, name: str, text: str, content_type: str) -> Document:
    path = tmp_path / name
    path.write_text(text)
    return Document(document_id="doc-" + name.split(".")[0].replace("_", "-"), filename=name, path=path,
                    content_type=content_type, entry_ids=["E1"])


def settled(fact) -> bool:  # the gate's and the cross-checks' rule
    return not fact.needs_review and not fact.unverified_quote


def cached(cache_dir: Path, doc: Document) -> dict:
    return json.loads((cache_dir / f"{doc.document_id}.json").read_text())


# a kind no parser was built for: its person label ("Countersigned by") is in no label table
NEW_KIND = """<html><head><title>Lease assignment LA-5</title></head><body><div class="lk-name">Holwick Estates LLC</div>
<table class="kv"><tr><th>Assignment</th><td>LA-5</td></tr><tr><th>Assigned on</th><td>2025-03-01</td></tr>
<tr><th>Assignor</th><td>Holwick Estates LLC</td></tr><tr><th>Countersigned by</th><td>Ann B. Example</td></tr>
</table></body></html>"""

# a known kind whose layout changed: the parser finds no labelled values in it
CHANGED_LAYOUT = """<html><head><title>Journal voucher</title></head><body>
<p>Voucher JV-9 for the March rent was approved by Ann B. Example on 2025-03-02.</p></body></html>"""

COUNTERSIGNED = {"kind": "approved_by", "label": "Countersigned by", "subject_name": "Ann B. Example",
                 "quote": "Ann B. Example"}
APPROVED = {"kind": "approved_by", "subject_name": "Ann B. Example", "quote": "approved by Ann B. Example"}


def people_named(facts, name="Ann B. Example"):
    return [f for f in facts if f.kind == "approved_by" and f.subject_name == name]


# --- A: no parser for the kind, or the parser reads nothing: two readings ------------------------------


def test_a_new_kind_read_twice_with_agreeing_readings_establishes_the_person_with_the_mark(tmp_path):
    doc = write_doc(tmp_path, "lease_assignment-5.html", NEW_KIND, "text/html")
    llm = TwoModels({"fake-pro": [COUNTERSIGNED], "fake-flash": [COUNTERSIGNED]})
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro", "fake-flash"]
    person = people_named(facts)
    assert len(person) == 1 and settled(person[0]) and person[0].person_id == "p-00001"
    assert "two readings" in person[0].locator and not person[0].details
    stored = cached(tmp_path / "facts", doc)
    assert stored["read_without_parser"] is True and stored["llm_pending"] is False
    assert {s: r["model"] for s, r in stored["llm_reading"].items()} == {"document": "fake-pro",
                                                                         "second_reading": "fake-flash"}
    assert any(f.kind == "field" and f.source == "parser" for f in facts)  # the parser's own facts stay


def test_a_known_kind_whose_parser_reads_nothing_is_read_twice(tmp_path):
    doc = write_doc(tmp_path, "journal_voucher-9.html", CHANGED_LAYOUT, "text/html")
    llm = TwoModels({"fake-pro": [APPROVED], "fake-flash": [APPROVED]})
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro", "fake-flash"]
    assert [settled(f) for f in people_named(facts)] == [True]


def test_a_pdf_whose_parser_reads_nothing_is_read_twice(tmp_path, monkeypatch):
    text = "Voucher JV-9 for the March rent was approved by Ann B. Example on 2025-03-02."
    monkeypatch.setattr(reader, "pdf_pages", lambda path: [text])
    path = tmp_path / "journal_voucher-9.pdf"
    path.write_bytes(b"%PDF-1.4 probe")
    doc = Document(document_id="doc-jv-9", filename=path.name, path=path, content_type="application/pdf",
                   entry_ids=["E1"])
    llm = TwoModels({"fake-pro": [APPROVED], "fake-flash": [APPROVED]})
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-pro", "fake-flash"]
    assert [settled(f) for f in people_named(facts)] == [True]


def test_a_text_file_of_a_format_with_no_parser_is_checked_against_its_text(tmp_path):
    doc = write_doc(tmp_path, "board_minutes-3.txt",
                    "Minutes of 2 March 2025. The rent increase was approved by Ann B. Example.", "text/plain")
    llm = TwoModels({"fake-pro": [APPROVED], "fake-flash": [APPROVED]})
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert [settled(f) for f in people_named(facts)] == [True]
    invented = {"kind": "approved_by", "subject_name": "Carl X. Gone", "quote": "approved by Carl X. Gone"}
    other = write_doc(tmp_path, "board_minutes-4.txt", "Minutes of 3 March 2025. Nothing was approved.", "")
    facts = read_document(other, STAFF, TwoModels({"fake-pro": [invented], "fake-flash": [invented]}))
    assert not [f for f in facts if f.subject_name == "Carl X. Gone"]


def test_disagreeing_readings_need_review(tmp_path):
    doc = write_doc(tmp_path, "lease_assignment-5.html", NEW_KIND + "<p>Bob C. Sample</p>", "text/html")
    bob = {**COUNTERSIGNED, "subject_name": "Bob C. Sample", "quote": "Bob C. Sample"}
    facts = read_document(doc, STAFF, TwoModels({"fake-pro": [COUNTERSIGNED], "fake-flash": [bob]}),
                          cache_dir=tmp_path / "facts")
    people = [f for f in facts if f.kind == "approved_by"]
    assert people and not any(settled(f) for f in people)
    assert any("only one of the two readings" in w for w in cached(tmp_path / "facts", doc)["parse_warnings"])


def test_one_reading_failing_leaves_the_document_pending_and_nothing_established(tmp_path):
    doc = write_doc(tmp_path, "journal_voucher-9.html", CHANGED_LAYOUT, "text/html")
    broken = TwoModels({"fake-pro": [APPROVED]},
                       failing={"fake-flash": ValueError("400 bad"), "fake-spare": ValueError("400 bad")})
    facts = read_document(doc, STAFF, broken, cache_dir=tmp_path / "facts")
    stored = cached(tmp_path / "facts", doc)
    assert stored["llm_pending"] is True and set(stored["llm_reading"]) == {"document"}
    assert people_named(facts) and not any(settled(f) for f in people_named(facts))
    llm = TwoModels({"fake-pro": [APPROVED], "fake-flash": [APPROVED]})
    facts = read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == ["fake-flash"] and [settled(f) for f in people_named(facts)] == [True]


def test_agreeing_readings_whose_quote_is_not_in_the_text_establish_nothing(tmp_path):
    doc = write_doc(tmp_path, "lease_assignment-5.html", NEW_KIND, "text/html")
    invented = {**COUNTERSIGNED, "subject_name": "Bob C. Sample", "quote": "Countersigned by Bob C. Sample"}
    facts = read_document(doc, STAFF, TwoModels({"fake-pro": [invented], "fake-flash": [invented]}))
    assert not [f for f in facts if f.subject_name == "Bob C. Sample"]


def test_a_known_kind_the_parser_reads_is_unchanged_and_needs_no_call(tmp_path):
    doc = next(FIXTURES.glob("*__purchase_order-6*"))
    document_id, filename = doc.name.split("__", 1)
    doc = Document(document_id=document_id, filename=filename, content_type="text/html", entry_ids=["E1"], path=doc)
    llm = TwoModels({})
    read_document(doc, STAFF, llm, cache_dir=tmp_path / "facts")
    assert llm.calls == [] and cached(tmp_path / "facts", doc)["read_without_parser"] is False


def dataset(tmp_path, monkeypatch, files: dict[str, tuple[str, str]]):
    """A practice dataset in tmp_path: {filename: (text or fixture name part, content type)}."""
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    documents = tmp_path / "practice" / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    log = []
    for number, (filename, (text, content_type)) in enumerate(files.items()):
        document_id = f"doc-{number:020d}"
        fixture = next(FIXTURES.glob(f"*__{text}*"), None) if "<" not in text and " " not in text else None
        target = documents / f"{document_id}__{filename}"
        if fixture is not None:
            target.write_bytes(fixture.read_bytes())
        else:
            target.write_text(text)
        log.append({"entry_ids": [f"E{number}"], "units": 1, "status": "ready", "documents": [
            {"document_id": document_id, "filename": filename, "content_type": content_type,
             "download_path": "/x", "sha256": None}]})
    state = tmp_path / "practice" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "pbc.jsonl").write_text("".join(json.dumps(line) + "\n" for line in log))
    return state


def test_each_run_lists_the_documents_read_without_a_parser_by_kind(tmp_path, monkeypatch, capsys):
    state = dataset(tmp_path, monkeypatch, {
        "lease_assignment-5.html": (NEW_KIND, "text/html"),
        "lease_assignment-6.html": (NEW_KIND.replace("LA-5", "LA-6"), "text/html"),
        "journal_voucher-9.html": (CHANGED_LAYOUT, "text/html"),
        "purchase_order-6.html": ("purchase_order-6", "text/html")})
    read_all("practice", STAFF, TwoModels({"fake-pro": [COUNTERSIGNED], "fake-flash": [COUNTERSIGNED]}))
    err = capsys.readouterr().err
    assert "documents read without a parser: 3 (journal_voucher 1, lease_assignment 2)" in err
    record = json.loads((state / "documents_without_parser.json").read_text())
    assert record["kinds"] == {"journal_voucher": 1, "lease_assignment": 2}
    assert [d["filename"] for d in record["documents"]] == ["journal_voucher-9.html", "lease_assignment-5.html",
                                                            "lease_assignment-6.html"]


# --- B: concurrent reading ------------------------------------------------------------------------------

PARTS = ("registry_extract-REG-12480740", "registry_extract-REG-99242942", "registry_extract-REG-56196554",
         "contract_file-customer-000389", "supplier_invoice-28949", "supplier_invoice-14650", "payslip-12322",
         "rent_invoice-17", "wire_instruction-24", "entry_correspondence-21317", "purchase_order-6")


def fixture_dataset(tmp_path, monkeypatch, extra=None):
    files = {}
    for part in PARTS:
        path = next(FIXTURES.glob(f"*__{part}*"))
        files[path.name.split("__", 1)[1]] = (part, {".pdf": "application/pdf", ".html": "text/html",
                                                      ".csv": "text/csv"}[path.suffix])
    files.update(extra or {})
    return dataset(tmp_path, monkeypatch, files) / "facts"


class Scrambled:
    """Answers each call with the names written in the request, after a per-document delay drawn from a
    seeded shuffle, so documents finish in an order unrelated to the order they were submitted in."""

    model, second_model, fallback_models = "fake-pro", "fake-flash", ["fake-spare"]

    def __init__(self, seed=0, poison=None, error=None):
        self.random = random.Random(seed)
        self.lock = threading.Lock()
        self.calls, self.poison, self.error = [], poison, error
        self.finished: list[str] = []

    def extract(self, parts, schema, model=None):
        task = next(p for p in parts if isinstance(p, str))
        with self.lock:
            self.calls.append(model or self.model)
            delay = self.random.random() * 0.03
        time.sleep(delay)
        if self.poison and self.poison in task:
            raise self.error or ValueError("400 this document breaks the model")
        with self.lock:
            self.finished.append(task[:60])
        facts = [{"kind": "owner_of", "subject_name": n, "quote": n}
                 for n in ("Laura C. Halby", "Diego J. Elmstead", "Ann B. Example")]
        return schema.model_validate({"facts": facts})


def snapshot(cache_dir: Path) -> dict[str, str]:
    """Every cache file as written, with Gemini's reading time taken out (the one thing that differs)."""
    files = {}
    for path in sorted(cache_dir.glob("*.json")):
        data = json.loads(path.read_text())
        for reading in data.get("llm_reading", {}).values():
            reading.pop("read_at", None)
        files[path.name] = json.dumps(data, indent=1, ensure_ascii=False)
    return files


def test_results_are_identical_whatever_order_the_documents_finish_in(tmp_path, monkeypatch):
    extra = {"lease_assignment-5.html": (NEW_KIND, "text/html")}
    runs = []
    for name, workers, seed in (("one", 1, 0), ("six", 6, 1), ("six-again", 6, 7)):
        cache = fixture_dataset(tmp_path / name, monkeypatch, extra)
        llm = Scrambled(seed)
        facts = read_all("practice", STAFF, llm, llm_workers=workers)
        runs.append(([f.model_dump_json() for f in facts], snapshot(cache), sorted(llm.calls), llm.finished))
    assert runs[0][0] == runs[1][0] == runs[2][0]  # the same facts in the same order
    assert runs[0][1] == runs[1][1] == runs[2][1]  # byte-identical cache files
    assert runs[0][2] == runs[1][2] == runs[2][2]
    assert runs[1][3] != runs[0][3]  # the concurrent run really did finish in another order


def test_the_call_budget_is_exact_under_concurrency(tmp_path, monkeypatch):
    for limit in (0, 1, 5, 7):
        cache = fixture_dataset(tmp_path / f"limit-{limit}", monkeypatch)
        llm = Scrambled()
        read_all("practice", STAFF, llm, llm_limit=limit, llm_workers=6)
        assert len(llm.calls) == limit
        states = [json.loads(p.read_text()) for p in cache.glob("*.json")]
        assert sum(1 for s in states if s.get("llm_reading")) == limit  # one call per text document here
    flaky = fixture_dataset(tmp_path / "flaky", monkeypatch)
    llm = Scrambled(poison="Document kind", error=Http503("503 UNAVAILABLE"))  # every call fails and is retried
    read_all("practice", STAFF, llm, llm_limit=8, llm_workers=6)
    assert len(llm.calls) == 8  # retries and fallback models count too
    states = [json.loads(p.read_text()) for p in flaky.glob("*.json")]
    assert sum(1 for s in states if s["llm_pending"]) == 10 and not any(s.get("llm_reading") for s in states)


def test_a_document_that_fails_n_batches_becomes_unreadable_and_is_not_retried(tmp_path, monkeypatch, capsys):
    cache = fixture_dataset(tmp_path, monkeypatch)
    for batch in range(3):
        llm = Scrambled(poison="supplier_invoice-14650", error=Http503("503 UNAVAILABLE"))
        read_all("practice", STAFF, llm, llm_workers=6, llm_max_attempts=3)
        stored = json.loads(next(p for p in cache.glob("*.json")
                                 if json.loads(p.read_text())["filename"] == "supplier_invoice-14650.pdf").read_text())
        assert stored["llm_attempts"] == batch + 1
    assert stored["llm_pending"] is False and "3 batches" in stored["llm_unreadable"] and "Http503" in \
        stored["llm_unreadable"]
    states = document_states("practice")
    assert [doc.filename for doc, _ in states["unreadable"]] == ["supplier_invoice-14650.pdf"]
    assert not states["llm_pending"]
    llm = Scrambled()
    read_all("practice", STAFF, llm, llm_workers=6, llm_max_attempts=3)
    assert llm.calls == []  # it is not retried, and the batch is not held up by it
    assert "unreadable: 1" in capsys.readouterr().err
    read_all("practice", STAFF, llm, llm_workers=6, llm_max_attempts=3, retry_unreadable=True)
    assert len(llm.calls) == 1 and not document_states("practice")["unreadable"]  # read again on request


def test_a_spent_budget_is_not_a_failed_attempt(tmp_path, monkeypatch):
    cache = fixture_dataset(tmp_path, monkeypatch)
    for _ in range(4):
        read_all("practice", STAFF, Scrambled(), llm_limit=0, llm_workers=6, llm_max_attempts=3)
    states = [json.loads(p.read_text()) for p in cache.glob("*.json")]
    assert not any(s.get("llm_unreadable") for s in states)
    assert all(s.get("llm_attempts", 0) == 0 for s in states)


def test_a_429_on_one_key_moves_to_the_next_in_a_concurrent_run(tmp_path, monkeypatch):
    from auditclue.config import Settings
    from auditclue.gemini import GeminiClient

    cache = fixture_dataset(tmp_path, monkeypatch)
    used, lock = [], threading.Lock()

    def make(api_key):
        class Models:
            def generate_content(self, **kwargs):
                with lock:
                    used.append(api_key)
                if api_key == "key-one":
                    raise Http429("429 RESOURCE_EXHAUSTED")
                return type("R", (), {"parsed": None, "text": '{"facts": []}'})()

        return type("FakeClient", (), {"models": Models()})()

    llm = GeminiClient(Settings(token="t", gemini_keys=["key-one", "key-two"]), client_factory=make)
    read_all("practice", STAFF, llm, llm_workers=6)
    assert used.count("key-two") == 10 and "key-one" in used  # 10 documents read, each once, on the second key
    assert all(not json.loads(p.read_text())["llm_pending"] for p in cache.glob("*.json"))


def test_one_poisoned_document_does_not_stop_the_batch(tmp_path, monkeypatch, capsys):
    cache = fixture_dataset(tmp_path, monkeypatch, {"poison-1.html": (NEW_KIND, "text/html")})
    original = reader._extract

    def explode(doc, llm, readings=None):
        if doc.filename == "poison-1.html" and llm is not None:
            raise RuntimeError("the reader itself breaks on this file")
        return original(doc, llm, readings)

    monkeypatch.setattr(reader, "_extract", explode)
    llm = Scrambled(poison="supplier_invoice-28949")  # a model error on another document
    failures = []
    facts = read_all("practice", STAFF, llm, llm_workers=6, failures=failures)
    states = {json.loads(p.read_text())["filename"]: json.loads(p.read_text()) for p in cache.glob("*.json")}
    assert [doc.filename for doc, _ in failures] == ["poison-1.html"]
    assert states["supplier_invoice-28949.pdf"]["llm_pending"] is True
    done = [s for name, s in states.items() if name not in ("poison-1.html", "supplier_invoice-28949.pdf")]
    assert len(done) == 10 and not any(s["llm_pending"] for s in done)
    assert facts


def test_workers_and_attempts_come_from_settings_and_the_environment(tmp_path, monkeypatch):
    from auditclue.config import Settings, load_settings

    assert Settings(token="", gemini_keys=[]).llm_workers == 6
    assert Settings(token="", gemini_keys=[]).llm_max_attempts == 3
    env = tmp_path / ".env"
    env.write_text("AUDIT_CLUE_LLM_WORKERS=3\nAUDIT_CLUE_LLM_MAX_ATTEMPTS=5\n")
    settings = load_settings(env)
    assert (settings.llm_workers, settings.llm_max_attempts) == (3, 5)
    fixture_dataset(tmp_path / "data", monkeypatch)
    monkeypatch.setenv("AUDIT_CLUE_LLM_WORKERS", "2")
    seen = []
    original = reader.ThreadPoolExecutor

    def pool(max_workers, **kwargs):
        seen.append(max_workers)
        return original(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(reader, "ThreadPoolExecutor", pool)
    read_all("practice", STAFF, Scrambled())
    assert seen == [2]


def test_the_reader_never_loads_the_database_module():
    code = ("import sys, auditclue.reader, auditclue.reader_llm, auditclue.gemini; "
            "print('chdb' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "False"


def test_every_kind_of_the_test_fixtures_is_a_parsed_kind():
    kinds = {reader.doc_kind(p.name.split("__", 1)[1]) for p in FIXTURES.iterdir() if "__" in p.name}
    assert kinds <= reader.PARSED_KINDS, kinds - reader.PARSED_KINDS
