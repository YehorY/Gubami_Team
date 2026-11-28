"""Document reader: turns PBC documents into Facts (who did what, with source and quote).

HTML, CSV and text PDFs are parsed in code (reader_html / reader_csv / reader_pdf find labelled
values, tables and messages; reader_common maps labels to fact kinds). Gemini reads a document the
code cannot read (no usable labels: scanned or unknown PDF, images, unknown types), one the parser
was unsure about, every PDF (reconciled with the parser under strict agreement), and free-text
message bodies. A document with no text layer (an image, a scanned PDF) is read twice, by two
different models, and a fact is established only where the two readings agree (reader_llm.
two_readings_facts). Facts are cached per document in `data/<dataset>/state/facts/<document_id>.json`,
together with Gemini's whole reading (`llm_reading`: model, time, sha256 of the bytes read, every
fact returned); facts are a pure function of the parser's output and that reading, so a new reader
version re-reconciles with no call. LLM steps run concurrently (`--llm-workers`, default 6).

The reader never judges anyone. Person resolution: `Name (p-x)` resolves by the written ID; a bare
name only by exact match (case/whitespace-normalised) on the staff list; otherwise it is kept as
`subject_name` with `person_id=None`.

    python -m auditclue.reader practice [--no-llm] [--llm-limit N] [--llm-workers N]
"""

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from auditclue.config import Settings, case_dir
from auditclue.facts import ACTOR_KINDS, Fact
from auditclue.gemini import LlmUnavailable, is_transient
from auditclue.models import Document
from auditclue.reader_common import (
    KNOWN_FIELD_LABELS,
    LABEL_KINDS,
    Parsed,
    is_signatory,
    norm_label,
    normalise_amount,
    normalise_date,
)
from auditclue.reader_csv import parse_csv
from auditclue.reader_facts import (
    PeopleLike,
    PersonLike,
    PersonResolver,
    _Builder,
    apply_people,
    build,
    build_facts,  # noqa: F401 - re-exported
    doc_kind,
)
from auditclue.reader_html import parse_html
from auditclue.reader_llm import (
    SECOND_STEP,
    LlmFact,
    NoIndependentModel,
    _format,
    _squash,
    attributed_to,
    complement,
    document_reading_facts,
    message_reading_facts,
    model_chain,
    model_kwargs,
    names_person,
    no_text_layer,
    read_document_step,
    read_messages_step,
    read_second_step,
    reconcile,
    two_readings_facts,
)
from auditclue.reader_pdf import parse_pdf_text, pdf_pages

__all__ = ["READER_VERSION", "Fact", "PeopleLike", "PersonLike", "PersonResolver", "doc_kind", "is_signatory",
           "normalise_amount", "normalise_date", "read_all", "read_document"]

READER_VERSION = 10
LLM_STEPS = ("document", SECOND_STEP, "messages")
DEFAULT_LLM_WORKERS = 6
LLM_RETRIES = 2  # more tries per document after a 429, a 5xx or a timeout
LLM_BACKOFF_SECONDS = 5.0
PROGRESS_EVERY = 10
USABLE_MIN_PAIRS = 3  # fewer labelled values than this (and no table rows) = the code could not read it


# --- orchestration and cache ----------------------------------------------------------------


def _parse(doc: Document) -> Parsed | None:
    fmt = _format(doc)
    if fmt == "html":
        return parse_html(doc.path.read_text(encoding="utf-8", errors="replace"))
    if fmt == "csv":
        return parse_csv(doc.path.read_text(encoding="utf-8-sig", errors="replace"))
    if fmt == "pdf":
        return parse_pdf_text(pdf_pages(doc.path), set(LABEL_KINDS) | KNOWN_FIELD_LABELS)
    return None


def _usable(parsed: Parsed | None) -> bool:
    if parsed is None:
        return False
    pairs = [p for p in parsed.pairs if norm_label(p.label) != "issuer"]
    return len(pairs) >= USABLE_MIN_PAIRS or any(t.rows for t in parsed.tables) or bool(parsed.messages)


class _Result:
    def __init__(self, facts, pending=False, used=False, warnings=(), parsed=None, steps=(), readings=None,
                 error=None):
        self.facts, self.pending, self.used, self.warnings, self.parsed = facts, pending, used, list(warnings), parsed
        self.steps = list(steps)  # LLM steps whose reading was used for this file: "document", "messages"
        self.readings = dict(readings or {})  # step -> Gemini's stored reading (see reader_llm._reading)
        self.error = error  # class name of the error that left an LLM step undone, if any


def _combine(doc: Document, parsed: Parsed | None, builder: _Builder, readings: dict, needed: set[str],
             reconciling: bool, is_pdf: bool) -> tuple[list[Fact], list[str]]:
    """The document's facts from the parser's facts and Gemini's stored readings. A pure function: a new
    parser (or reader version) gives its facts again from the same stored readings, with no call."""
    facts, notes = builder.facts, []
    if SECOND_STEP in needed and _paired(readings):
        # no text layer: the two independent readings establish what both give
        both, notes = two_readings_facts(doc, parsed, readings["document"], readings[SECOND_STEP])
        facts = complement(facts, both)
    elif "document" in needed and "document" in readings:
        document_facts = document_reading_facts(doc, parsed, readings["document"])
        if reconciling:
            whole = document_reading_facts(doc, parsed, readings["document"], verify=False)
            facts, notes = reconcile(facts, document_facts, primary_id=builder.primary_id if is_pdf else None,
                                     pdf=is_pdf, reading=whole, text=parsed.text if parsed is not None else None)
        else:
            facts = complement(facts, document_facts)
    elif "document" in needed and is_pdf:
        # not reconciled yet: no person named by a PDF is established, nor what it attributes to one,
        # nor its letterhead issuer
        facts = [f.model_copy(update={"needs_review": True})
                 if names_person(f) or attributed_to(f, builder.primary_id) or f.kind == "issuer" else f
                 for f in facts]
    message_facts = (message_reading_facts(doc, parsed, readings["messages"])
                     if "messages" in needed and "messages" in readings and parsed is not None else [])
    return facts + message_facts, notes


def _paired(readings: dict) -> bool:
    """Both readings of a document with no text layer are stored, made with the same prompt (the same
    schema and system prompt are sent on every call). A first reading made with an older prompt is
    read again before the two count."""
    return ("document" in readings and SECOND_STEP in readings
            and readings["document"].get("prompt") == readings[SECOND_STEP].get("prompt"))


def _extract(doc: Document, llm, readings: dict | None = None) -> _Result:
    """Facts with written-ID resolution only (staff-list checks follow in `apply_people`).

    The LLM reads the whole document when the code cannot read it (its facts complement the parser's),
    when the parser was unsure, and for every PDF (its facts are reconciled with the parser's, see
    `reconcile`); it also reads message bodies. `readings`: Gemini's readings stored for these very bytes;
    a step with a stored reading needs no call. A failing call leaves its step undone (pending).
    """
    parsed = _parse(doc)
    usable = _usable(parsed)
    # whatever the parser found is kept, even when it is too little to call the document read
    builder = build(doc, parsed) if parsed is not None else _Builder(doc, Parsed())
    warnings = list(parsed.warnings if parsed else []) + builder.warnings
    unsure = bool(parsed and parsed.unsure) or builder.unsure
    is_pdf = _format(doc) == "pdf"
    # controller ruling: every PDF is read by the parser AND Gemini, and the two are reconciled
    reconciling = unsure or is_pdf
    needed = {"document"} if not usable or reconciling else set()
    needed |= {"document", SECOND_STEP} if no_text_layer(doc, parsed) else set()
    needed |= {"messages"} if parsed is not None and any(m.body for m in parsed.messages) else set()
    readings = dict(readings or {})
    error = None
    stale = None
    if SECOND_STEP in needed and "document" in readings and SECOND_STEP in readings and not _paired(readings) \
            and llm is not None:
        stale = readings.pop("document")  # made with another prompt than the second reading: read it again
    missing = [step for step in LLM_STEPS if step in needed and step not in readings]
    if missing and llm is not None:
        try:
            for step in missing:
                if step == SECOND_STEP:
                    readings[step] = read_second_step(doc, parsed, llm, readings["document"])
                elif step == "document" and SECOND_STEP in readings:
                    readings[step] = read_document_step(doc, parsed, llm,
                                                        avoid={readings[SECOND_STEP].get("model")} - {None})
                else:
                    reader_step = read_document_step if step == "document" else read_messages_step
                    readings[step] = reader_step(doc, parsed, llm)
        except LlmUnavailable as failure:
            error = type(failure).__name__
        except Exception as failure:  # noqa: BLE001 - one failing call must not stop a run over thousands of documents
            error = type(failure).__name__
            print(f"LLM failed on {doc.document_id} ({error}: {str(failure)[:200]}); left pending", file=sys.stderr)
    if stale is not None and "document" not in readings:
        readings["document"] = stale  # the new reading failed: keep the old one
    facts, notes = _combine(doc, parsed, builder, readings, needed, reconciling, is_pdf)
    done = needed & set(readings)
    unpaired = SECOND_STEP in needed and not _paired(readings)
    return _Result(facts, pending=not needed <= done or unpaired, used=bool(done), warnings=warnings + notes,
                   parsed=parsed, steps=sorted(done), readings=readings, error=error)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_cache(cache_path: Path, payload: dict) -> None:
    """Atomic: a reader killed mid-write leaves the old file or the new one, never half of one."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, cache_path)


def _migrated_messages(cached: dict, sha256: str) -> dict:
    """A reader-v4 cache kept Gemini's message statements as facts (all of them that verified, which
    is all a reading gives). They are turned back into a stored messages reading."""
    items = []
    for raw in cached.get("facts", []):
        locator = raw.get("locator", "")
        if raw.get("source") == "llm" and locator.startswith("msg "):
            number = locator.split()[1]
            items.append(LlmFact(kind="statement", subject_name=raw.get("subject_name"), label=raw.get("label"),
                                 value=raw.get("value"), counterparty=raw.get("counterparty"), date=raw.get("date"),
                                 quote=raw.get("quote") or "", message_index=int(number) if number.isdigit() else None
                                 ).model_dump(mode="json"))
    return {"model": None, "read_at": None, "sha256": sha256, "sent": "message bodies", "reconstructed": True,
            "facts": items}


def _stored_readings(cached: dict, sha256: str) -> dict:
    """Gemini's readings stored for these very bytes (none when the file changed).

    Migration of reader-v4 caches (no `llm_reading`): their message statements are rebuilt into a
    reading; a v4 document reading cannot be rebuilt (Gemini's side of the facts it agreed on was not
    kept), so such a document needs one new call."""
    if cached.get("sha256") != sha256:
        return {}
    if "llm_reading" in cached:
        stored = cached["llm_reading"] if isinstance(cached["llm_reading"], dict) else {}
        return {step: reading for step, reading in stored.items()  # a malformed reading counts as none
                if step in LLM_STEPS and isinstance(reading, dict) and reading.get("sha256") == sha256
                and isinstance(reading.get("facts"), list)}
    if "messages" in cached.get("llm_steps", []):
        return {"messages": _migrated_messages(cached, sha256)}
    return {}


def read_document(doc: Document, people: PeopleLike | None, llm=None, *, cache_dir: Path | None = None) -> list[Fact]:
    """Facts stated by one document. With `cache_dir`, reuse/write `<cache_dir>/<document_id>.json`.

    Staff-list checks (`apply_people`) run on every call, also on cached facts, so a cache never hides
    a changed staff list. The cache file is rewritten when those checks change a fact. Gemini's readings
    are kept in the cache (`llm_reading`); a new reader version reconciles again from them, and a new
    call is made only for a step with no stored reading of these bytes.
    """
    sha256 = _sha256(doc.path)
    cache_path = cache_dir / f"{doc.document_id}.json" if cache_dir is not None else None
    cached: dict = {}
    if cache_path is not None and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = {}
    if not isinstance(cached, dict):
        cached = {}
    same_file = cached.get("sha256") == sha256
    if (cached.get("reader_version") == READER_VERSION and same_file
            and not (cached.get("llm_pending") and llm is not None)):
        try:
            stored = [Fact.model_validate({**raw, "entry_ids": list(doc.entry_ids)}) for raw in cached["facts"]]
        except (KeyError, TypeError, ValueError):  # a malformed cache file: read the document again
            stored = None
        if stored is not None:
            facts = apply_people(stored, people)
            if facts != stored and cache_path is not None:
                _write_cache(cache_path, {**cached, "facts": [f.model_dump(mode="json") for f in facts]})
            return facts
    result = _extract(doc, llm, _stored_readings(cached, sha256))
    facts = apply_people(result.facts, people)
    if cache_path is not None:
        _write_cache(cache_path, {
            "reader_version": READER_VERSION, "document_id": doc.document_id, "filename": doc.filename,
            "sha256": sha256, "llm_pending": result.pending, "llm_used": result.used, "llm_steps": result.steps,
            "llm_error": result.error, "parse_warnings": result.warnings,
            "facts": [fact.model_dump(mode="json") for fact in facts], "llm_reading": result.readings,
        })
    return facts


class _Wrapper:
    """Passes the wrapped LLM's models through (`model`, `second_model`, `fallback_models`)."""

    llm = None

    @property
    def model(self):
        return getattr(self.llm, "model", None) or type(self.llm).__name__

    @property
    def second_model(self):
        return getattr(self.llm, "second_model", None)

    @property
    def fallback_models(self):
        return list(getattr(self.llm, "fallback_models", None) or ())


class _LlmBudget(_Wrapper):
    """Counts LLM calls (thread-safe) and lets at most `limit` through, then reports the LLM unavailable.
    Every try counts, also a retry and a try on a fallback model."""

    def __init__(self, llm, limit: float):
        self.llm, self.limit, self.calls = llm, limit, 0
        self._lock = threading.Lock()

    def extract(self, parts, schema, **kwargs):
        with self._lock:
            if self.calls >= self.limit:
                raise LlmUnavailable("LLM call budget for this run is spent")
            self.calls += 1
        return self.llm.extract(parts, schema, **kwargs)


_sleep = time.sleep


class RetryingLlm(_Wrapper):
    """One reading of one document: at most `retries` more tries on a model after a 429, a 5xx or a
    timeout, with a short backoff; then the next model of the chain (primary, second, fallbacks; see
    `reader_llm.model_chain`) with the same retries. The client's own key rotation on 429 happens inside
    each try. Any other error, or a spent call budget, ends the reading at once. A model that failed
    after its retries is not tried again for this document (its second reading goes straight on)."""

    def __init__(self, llm, retries: int = LLM_RETRIES, backoff: float = LLM_BACKOFF_SECONDS):
        self.llm, self.retries, self.backoff = llm, retries, backoff
        self.failed_models: set[str] = set()

    def extract(self, parts, schema, model: str | None = None):
        return self.extract_reading(parts, schema, model=model)[0]

    def extract_reading(self, parts, schema, *, model: str | None = None, avoid=()):
        """(result, the model that produced it)."""
        names = model_chain(self.llm, model, set(avoid) | self.failed_models)
        if not names:
            raise NoIndependentModel("no model left for an independent reading")
        for position, name in enumerate(names):
            tries = 0
            while True:
                try:
                    return self.llm.extract(parts, schema, **model_kwargs(self.llm, name)), name
                except Exception as error:
                    if not is_transient(error):
                        raise
                    if tries >= self.retries:
                        self.failed_models.add(name)
                        if position == len(names) - 1:
                            raise
                        break  # the next model
                    _sleep(self.backoff * 2 ** tries)
                    tries += 1


def held_documents(dataset: str) -> list[Document]:
    """Every document in the PBC log (entry_ids merged over requests), without any API call."""
    from auditclue.pbc import PbcGateway

    gateway = PbcGateway(dataset, Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    documents: dict[str, Document] = {}
    for entry in gateway.log():
        for entry_id in entry["entry_ids"]:
            for doc in gateway.documents_for(entry_id):
                known = documents.get(doc.document_id)
                if known is None:
                    documents[doc.document_id] = doc
                else:
                    known.entry_ids.extend(e for e in doc.entry_ids if e not in known.entry_ids)
    return list(documents.values())


def _cached(cache_dir: Path, doc: Document) -> dict:
    path = cache_dir / f"{doc.document_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _read_with_llm(documents: list[Document], people, llm: _LlmBudget, cache_dir: Path, workers: int,
                   progress_every: int = PROGRESS_EVERY, failures: list | None = None) -> dict[str, list[Fact]]:
    """The LLM steps of `documents`, on a bounded thread pool. Each document is isolated: its failure
    leaves only it pending (with the error class in its cache), and its cache file is written as soon as
    it is done, so an interrupted run loses nothing already finished."""
    results: dict[str, list[Fact]] = {}
    started, failed = time.monotonic(), 0

    def work(doc: Document) -> list[Fact]:
        try:
            return read_document(doc, people, RetryingLlm(llm), cache_dir=cache_dir)
        except Exception as error:  # noqa: BLE001 - one broken document must not stop the run
            _failed(doc, error, failures)
            return []

    pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="llm")
    try:
        futures = {pool.submit(work, doc): doc for doc in documents}
        for done, future in enumerate(as_completed(futures), start=1):
            doc = futures[future]
            results[doc.document_id] = future.result()
            failed += bool(_cached(cache_dir, doc).get("llm_pending"))
            if done % progress_every == 0 or done == len(documents):
                elapsed = time.monotonic() - started
                print(f"llm: {done}/{len(documents)} documents done, {failed} still pending, {llm.calls} calls, "
                      f"{elapsed:.0f} s", file=sys.stderr, flush=True)
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)  # running documents finish and write their cache
        raise
    pool.shutdown(wait=True)
    elapsed = time.monotonic() - started
    rate = len(documents) / elapsed * 60 if elapsed else 0.0
    print(f"llm run: {len(documents)} documents, {llm.calls} calls, {failed} left pending, {elapsed:.0f} s, "
          f"{rate:.1f} documents/min, {workers} workers", file=sys.stderr, flush=True)
    return results


def _failed(doc: Document, error: Exception, failures: list | None) -> None:
    """A document whose reading raised: no facts from it this run, its old cache file stays as it was."""
    print(f"reader failed on {doc.document_id} ({type(error).__name__}: {str(error)[:200]}); no facts from it",
          file=sys.stderr)
    if failures is not None:
        failures.append((doc, type(error).__name__))


def read_all(dataset: str, people: PeopleLike | None, llm=None, *, llm_limit: int | None = None,
             llm_workers: int = DEFAULT_LLM_WORKERS, failures: list | None = None) -> list[Fact]:
    """Facts from every locally held document of `dataset` (cached in state/facts/).

    The code reads every document first (sequentially; a new reader version reconciles again from the
    stored Gemini readings here, with no call). The documents that still need the LLM are then read
    concurrently by `llm_workers` threads, at most `llm_limit` calls in total.
    """
    cache_dir = case_dir(dataset) / "state" / "facts"
    if people is None:
        print("WARNING: read_all without a staff list: written IDs are not checked, no name resolves",
              file=sys.stderr)
    documents = [doc for doc in held_documents(dataset) if doc.path.exists()]
    facts_by_doc: dict[str, list[Fact]] = {}
    for doc in documents:
        try:
            facts_by_doc[doc.document_id] = read_document(doc, people, None, cache_dir=cache_dir)
        except Exception as error:  # noqa: BLE001 - one broken document must not stop the run
            _failed(doc, error, failures)
            facts_by_doc[doc.document_id] = []
    if llm is not None:
        waiting = [doc for doc in documents if _cached(cache_dir, doc).get("llm_pending")]
        if waiting:
            budget = _LlmBudget(llm, llm_limit if llm_limit is not None else float("inf"))
            facts_by_doc.update(_read_with_llm(waiting, people, budget, cache_dir, llm_workers, failures=failures))
    return [fact for doc in documents for fact in facts_by_doc[doc.document_id]]


class StaffDirectory:
    """Minimal staff list from `records/company/staff-directory.csv` (Person ID, Name)."""

    def __init__(self, people: list[tuple[str, str]]):
        from types import SimpleNamespace

        self._by_id = {pid: SimpleNamespace(person_id=pid, name=name) for pid, name in people}
        self._by_name: dict[str, list] = {}
        for person in self._by_id.values():
            self._by_name.setdefault(_squash(person.name), []).append(person)

    @classmethod
    def load(cls, path: Path) -> "StaffDirectory":
        """The staff list; warns loudly when it is missing or empty (no bare name can then resolve)."""
        if not path.exists():
            print(f"WARNING: staff list {path} not found: no name will resolve to an employee", file=sys.stderr)
            return cls([])
        parsed = parse_csv(path.read_text(encoding="utf-8-sig"))
        people = []
        for table in parsed.tables:
            heads = [norm_label(h) for h in table.headers]
            if "person id" in heads and "name" in heads:
                people += [(row[heads.index("person id")], row[heads.index("name")]) for row in table.rows]
        if not people:
            print(f"WARNING: staff list {path} has no Person ID/Name rows: no name will resolve", file=sys.stderr)
        return cls(people)

    def by_id(self, person_id: str):
        return self._by_id.get(person_id)

    def by_name(self, name: str):
        found = self._by_name.get(_squash(name), [])
        return found[0] if len(found) == 1 else None


def document_states(dataset: str, documents: list[Document] | None = None) -> dict[str, list[tuple[Document, dict]]]:
    """Documents by state of their cache file: `parsed` (no LLM step needed), `reconciled` (every
    needed LLM step done), `llm_pending` (an LLM step still to do), `unread` (no cache file)."""
    cache_dir = case_dir(dataset) / "state" / "facts"
    states: dict[str, list[tuple[Document, dict]]] = {"parsed": [], "reconciled": [], "llm_pending": [], "unread": []}
    for doc in documents if documents is not None else held_documents(dataset):
        cached = _cached(cache_dir, doc)
        state = ("unread" if not cached else "llm_pending" if cached.get("llm_pending")
                 else "reconciled" if cached.get("llm_steps") else "parsed")
        states[state].append((doc, cached))
    return states


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auditclue.reader", description=__doc__.splitlines()[0])
    parser.add_argument("dataset")
    parser.add_argument("--no-llm", action="store_true", help="never call the LLM (documents needing it stay pending)")
    parser.add_argument("--llm-limit", type=int, default=None, help="at most N LLM calls in this run")
    parser.add_argument("--llm-workers", type=int, default=DEFAULT_LLM_WORKERS,
                        help=f"LLM steps run concurrently on N threads (default {DEFAULT_LLM_WORKERS})")
    args = parser.parse_args(argv)
    root = case_dir(args.dataset)
    people = StaffDirectory.load(root / "records" / "company" / "staff-directory.csv")
    llm = None
    if not args.no_llm:
        from auditclue.config import load_settings
        from auditclue.gemini import GeminiClient

        settings = load_settings()
        if settings.gemini_keys:
            llm = GeminiClient(settings)
        else:
            print("no Gemini key configured: running without the LLM", file=sys.stderr)
    documents = [doc for doc in held_documents(args.dataset) if doc.path.exists()]
    failures: list = []
    facts = read_all(args.dataset, people, llm, llm_limit=args.llm_limit, llm_workers=args.llm_workers,
                     failures=failures)
    by_doc = Counter(fact.document_id for fact in facts)
    print(f"{len(documents)} documents, {len(facts)} facts")
    print("\nfacts per document kind:")
    for kind, count in sorted(Counter(fact.doc_kind for fact in facts).items()):
        print(f"  {kind:28} {count}")
    print("\nfacts per fact kind:")
    for kind, count in sorted(Counter(fact.kind for fact in facts).items()):
        print(f"  {kind:28} {count}")
    actors = [f for f in facts if f.kind in ACTOR_KINDS and f.subject_name and f.kind != "issuer"]
    resolution = Counter(f.resolution or "unresolved" for f in actors)
    print(f"\nperson/party references: {len(actors)} (by id {resolution['id']}, by exact name {resolution['name']}, "
          f"unresolved {resolution['unresolved']})")
    print(f"facts from the LLM: {sum(1 for f in facts if f.source == 'llm')}")
    review = [f for f in facts if f.needs_review]
    print(f"facts with needs_review: {len(review)} (person-naming: {sum(1 for f in review if names_person(f))})")
    empty = [doc for doc in documents if not by_doc[doc.document_id]]
    print(f"\ndocuments with zero facts: {len(empty)}")
    for doc in empty:
        print(f"  {doc.document_id} {doc.filename}")
    states = document_states(args.dataset, documents)
    print(f"\ndocuments by state: parsed {len(states['parsed'])}, reconciled {len(states['reconciled'])}, "
          f"llm_pending {len(states['llm_pending'])}" + (f", unread {len(states['unread'])}" if states["unread"] else ""))
    pending = states["llm_pending"]
    pdfs = [doc for doc, _ in pending if _format(doc) == "pdf"]
    print(f"{len(pdfs)} PDFs awaiting Gemini (their person facts need review until reconciled)")
    print(f"documents waiting for the LLM: {len(pending)}")
    for doc, cached in pending:
        error = f"  [{cached['llm_error']}]" if cached.get("llm_error") else ""
        print(f"  {doc.document_id} {doc.filename}{error}")
    print(f"documents that failed to read: {len(failures)} (their old cache file, if any, is unchanged)")
    for doc, error in failures:
        print(f"  {doc.document_id} {doc.filename}  [{error}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
