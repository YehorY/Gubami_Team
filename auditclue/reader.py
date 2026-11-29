"""Document reader: turns PBC documents into Facts (who did what, with source and quote).

HTML, CSV and text PDFs are parsed in code (reader_html / reader_csv / reader_pdf find labelled
values, tables and messages; reader_common maps labels to fact kinds). Gemini reads a document the
code cannot read (no usable labels: scanned or unknown PDF, images, unknown types), one the parser
was unsure about, every PDF (reconciled with the parser under strict agreement), and free-text
message bodies. A document with no text layer (an image, a scanned PDF) is read twice, by two
different models, and a fact is established only where the two readings agree (reader_llm.
two_readings_facts). So is a text document no parser reads (`without_parser`: a kind the label tables
were not built for, a layout the parser finds too little in, a format with no parser): there Gemini's
quotes must also be found in the document text. Each run lists those documents by kind
(`state/documents_without_parser.json`). Facts are cached per document in `data/<dataset>/state/facts/<document_id>.json`,
together with Gemini's whole reading (`llm_reading`: model, time, sha256 of the bytes read, every
fact returned); facts are a pure function of the parser's output and that reading, so a new reader
version re-reconciles with no call. LLM steps run concurrently (`--llm-workers`, Settings.llm_workers /
AUDIT_CLUE_LLM_WORKERS, default 6), at most `--llm-limit` calls (exact under concurrency). A document whose
LLM steps fail in `llm_max_attempts` batches (default 3) is marked `llm_unreadable` and not retried.

The reader never judges anyone. Person resolution: `Name (p-x)` resolves by the written ID; a bare
name only by exact match (case/whitespace-normalised) on the staff list; otherwise it is kept as
`subject_name` with `person_id=None`.

    python -m auditclue.reader practice [--no-llm] [--llm-limit N] [--llm-workers N] [--retry-unreadable]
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
    document_day_order,
    is_signatory,
    norm_label,
    normalise_amount,
    normalise_date,
    reading_order,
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
    PROMPT_VERSION,
    SECOND_STEP,
    TWO_READINGS,
    LlmFact,
    NoIndependentModel,
    _format,
    _squash,
    value_key,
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

READER_VERSION = 12
LLM_STEPS = ("document", SECOND_STEP, "messages")
DEFAULT_LLM_WORKERS = 6
DEFAULT_LLM_MAX_ATTEMPTS = 3  # batches whose LLM steps failed before a document is marked unreadable
LLM_RETRIES = 2  # more tries per document after a 429, a 5xx or a timeout
LLM_BACKOFF_SECONDS = 5.0
PROGRESS_EVERY = 10
USABLE_MIN_PAIRS = 3  # fewer labelled values than this (and no table rows) = the code could not read it
WITHOUT_PARSER_FILE = "documents_without_parser.json"  # per run, in state/: documents read without a parser
# The document kinds the label tables (reader_common) were built and checked against: every kind of the
# practice dataset (docs/cortea/document_kinds.md). A text document of any other kind is read twice by
# Gemini, as if no parser read it (`without_parser`); its parser facts are kept as well.
PARSED_KINDS = frozenset({
    "account_holder", "ap_adjustment_note", "ap_voucher", "approval_record", "asset_record",
    "bank_change_history", "bank_statement", "bonus_plan_statement", "claim_adjustment_note", "claim_form",
    "contract_file", "credit_note", "customer_invoice", "customer_master", "delivery_note", "dispatch_record",
    "entry_change_history", "entry_correspondence", "expense_claims_list", "expense_receipt", "goods_receipt",
    "incentive_statement", "journal_voucher", "loan_notice", "payee_setup", "payment_confirmation",
    "payment_instruction", "payroll_register", "payslip", "personnel_file", "premium_notice",
    "property_purchase_file", "purchase_order", "receipt_advice", "registry_extract", "rent_invoice",
    "sales_order", "stock_count_sheet", "stock_movements", "supplier_contract_file", "supplier_invoice",
    "timesheet", "vendor_change_history", "vendor_master", "wire_instruction",
})


# --- orchestration and cache ----------------------------------------------------------------


def _parse(doc: Document) -> Parsed | None:
    fmt = _format(doc)
    if fmt == "html":
        return parse_html(doc.path.read_text(encoding="utf-8", errors="replace"))
    if fmt == "csv":
        return parse_csv(doc.path.read_text(encoding="utf-8-sig", errors="replace"))
    if fmt == "pdf":
        return parse_pdf_text(pdf_pages(doc.path), set(LABEL_KINDS) | KNOWN_FIELD_LABELS)
    try:  # a format with no parser: its text, if it is text, is still what Gemini's quotes are checked against
        text = doc.path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None
    return Parsed(text=text) if "\x00" not in text else None


def _usable(parsed: Parsed | None) -> bool:
    if parsed is None:
        return False
    pairs = [p for p in parsed.pairs if norm_label(p.label) != "issuer"]
    return len(pairs) >= USABLE_MIN_PAIRS or any(t.rows for t in parsed.tables) or bool(parsed.messages)


def without_parser(doc: Document, parsed: Parsed | None) -> bool:
    """A document with a text layer that no parser reads: its kind is not one the label tables were built
    for (`PARSED_KINDS`), or the parser found too little in it (`_usable`: a changed layout, a format with
    no parser). It is read twice, like a document with no text layer (`two_readings_facts`)."""
    if no_text_layer(doc, parsed):
        return False
    return not _usable(parsed) or doc_kind(doc.filename) not in PARSED_KINDS


class _Result:
    def __init__(self, facts, pending=False, used=False, warnings=(), parsed=None, steps=(), readings=None,
                 error=None, parserless=False):
        self.facts, self.pending, self.used, self.warnings, self.parsed = facts, pending, used, list(warnings), parsed
        self.steps = list(steps)  # LLM steps whose reading was used for this file: "document", "messages"
        self.readings = dict(readings or {})  # step -> Gemini's stored reading (see reader_llm._reading)
        self.error = error  # class name of the error that left an LLM step undone, if any
        self.parserless = parserless  # read without a parser (`without_parser`)


def _combine(doc: Document, parsed: Parsed | None, builder: _Builder, readings: dict, needed: set[str],
             reconciling: bool, is_pdf: bool, parserless: bool = False) -> tuple[list[Fact], list[str]]:
    """The document's facts from the parser's facts and Gemini's stored readings. A pure function: a new
    parser (or reader version) gives its facts again from the same stored readings, with no call.

    `parserless` (`without_parser`): what Gemini alone reads is established only by the two readings; the
    parser's own facts follow their usual rule (a PDF's are reconciled with the first reading)."""
    facts, notes = builder.facts, []
    scan = SECOND_STEP in needed and not parserless  # no text layer: what the parser read is a few stray words
    if scan:  # task 44: never established by the parser alone; the two readings decide
        facts = [f.model_copy(update={"needs_review": True}) for f in facts]
    if SECOND_STEP in needed and _paired(readings):
        # no text layer, or no parser: the two independent readings establish what both give
        both, notes = two_readings_facts(doc, parsed, readings["document"], readings[SECOND_STEP])
        if parserless and reconciling and facts:
            whole = document_reading_facts(doc, parsed, readings["document"], verify=False)
            first = document_reading_facts(doc, parsed, readings["document"])
            checked, more = reconcile(facts, first, primary_id=builder.primary_id if is_pdf else None, pdf=is_pdf,
                                      reading=whole, text=parsed.text if parsed is not None else None)
            facts, notes = [f for f in checked if f.source != "llm"], more + notes
        if scan:  # an agreed fact replaces the parser's copy of it (which is on review)
            agreed = {(f.kind, _squash(f.subject_name or ""), value_key(f.kind, f.value)) for f in both}
            facts = [f for f in facts if (f.kind, _squash(f.subject_name or ""), value_key(f.kind, f.value)) not in agreed]
            facts = facts + both
        else:
            facts = complement(facts, both)
    elif scan and "document" in readings:  # one reading of a scan establishes nothing (task 44)
        first = document_reading_facts(doc, parsed, readings["document"])
        facts = complement(facts, [f.model_copy(update={"needs_review": True}) for f in first])
    elif "document" in needed and "document" in readings:
        document_facts = document_reading_facts(doc, parsed, readings["document"])
        if parserless:  # one reading of a document no parser reads establishes nothing on its own
            document_facts = [f.model_copy(update={"needs_review": True}) for f in document_facts]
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
    first, second = readings.get("document"), readings.get(SECOND_STEP)
    return (first is not None and second is not None and first.get("prompt") == second.get("prompt")
            # task 44: two readings by two models, both named (one model read twice is one reading)
            and bool(first.get("model")) and bool(second.get("model")) and first.get("model") != second.get("model"))


def _extract(doc: Document, llm, readings: dict | None = None) -> _Result:
    """`_extract_from` with the document's numeric dates read in the day/month order the document itself shows
    (task 44: `reader_common.document_day_order`, else the ledger's, else month first)."""
    parsed = _parse(doc)
    order = document_day_order(parsed.text if parsed is not None else "")
    with reading_order(order):
        if order is not None and order != _fallback_day_first():
            parsed = _parse(doc)  # parsed again: its numeric dates read in the document's own order
        return _extract_from(doc, parsed, llm, readings)


def _fallback_day_first() -> bool:
    """The order an ambiguous slashed date takes outside any document: the ledger's, else month first."""
    from auditclue.registers import _LEDGER

    return bool(_LEDGER["day_first"])


def _extract_from(doc: Document, parsed: Parsed | None, llm, readings: dict | None = None) -> _Result:
    """Facts with written-ID resolution only (staff-list checks follow in `apply_people`).

    The LLM reads the whole document when the code cannot read it (its facts complement the parser's),
    when the parser was unsure, and for every PDF (its facts are reconciled with the parser's, see
    `reconcile`); it also reads message bodies. `readings`: Gemini's readings stored for these very bytes;
    a step with a stored reading needs no call. A failing call leaves its step undone (pending).
    """
    usable = _usable(parsed)
    # whatever the parser found is kept, even when it is too little to call the document read
    builder = build(doc, parsed) if parsed is not None else _Builder(doc, Parsed())
    warnings = list(parsed.warnings if parsed else []) + builder.warnings
    unsure = bool(parsed and parsed.unsure) or builder.unsure
    is_pdf = _format(doc) == "pdf"
    # controller ruling: every PDF is read by the parser AND Gemini, and the two are reconciled
    reconciling = unsure or is_pdf
    parserless = without_parser(doc, parsed)
    needed = {"document"} if not usable or reconciling else set()
    needed |= {"document", SECOND_STEP} if no_text_layer(doc, parsed) or parserless else set()
    needed |= {"messages"} if parsed is not None and any(m.body for m in parsed.messages) else set()
    readings = dict(readings or {})
    error = None
    stale = stale_second = None
    second = readings.get(SECOND_STEP)
    if SECOND_STEP in needed and second is not None and llm is not None and not _paired(readings) and (
            second.get("prompt") != PROMPT_VERSION or not second.get("model")):
        # task 52: the second reading itself is stale (older prompt, or no model named): re-reading only the first
        # would never pair them, and the document would stay pending, a call spent every batch; read both again
        stale_second = readings.pop(SECOND_STEP)
    if SECOND_STEP in needed and "document" in readings and llm is not None and (
            (SECOND_STEP in readings and not _paired(readings))
            or (SECOND_STEP not in readings and readings["document"].get("prompt") != PROMPT_VERSION)):
        # made with another prompt (or model) than the second reading, or with an older prompt than the second would
        # be made with (task 44): read it again
        stale = readings.pop("document")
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
    if stale_second is not None and SECOND_STEP not in readings:
        readings[SECOND_STEP] = stale_second
    facts, notes = _combine(doc, parsed, builder, readings, needed, reconciling, is_pdf, parserless)
    if parserless:
        notes = [f"read without a parser (kind {doc_kind(doc.filename)}): Gemini's facts need two agreeing "
                 f"readings (locator mark '{TWO_READINGS}')", *notes]
    done = needed & set(readings)
    unpaired = SECOND_STEP in needed and not _paired(readings)
    return _Result(facts, pending=not needed <= done or unpaired, used=bool(done), warnings=warnings + notes,
                   parsed=parsed, steps=sorted(done), readings=readings, error=error, parserless=parserless)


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


def _failed_attempt(result: _Result, llm) -> bool:
    """This batch tried the document's LLM steps and they failed. A spent call budget is no failure of the
    document; neither is "no model left" when no model failed on it (a single-model configuration)."""
    if llm is None or not result.pending or not result.error or result.error == BudgetSpent.__name__:
        return False
    return result.error != NoIndependentModel.__name__ or bool(getattr(llm, "failed_models", None))


def _ledger_order() -> bool | None:
    """The ledger day/month order numeric document dates fall back to (`registers._LEDGER`)."""
    from auditclue.registers import _LEDGER

    return _LEDGER["day_first"]


def _adopt_case_order(dataset: str) -> None:
    """Task 52: the case's detected ledger order (state/ingest_summary.json, else AUDIT_CLUE_DATE_ORDER), as
    `registers.adopt_ledger_order` sets it for the loop: the reader and cross-check CLIs never load the people graph
    that sets it, and their facts are cached for the loop. Left as it is when the case does not say."""
    from auditclue.registers import OVERRIDE_DATE_ORDER, use_ledger_order

    fmt = None
    try:
        summary = json.loads((case_dir(dataset) / "state" / "ingest_summary.json").read_text(encoding="utf-8"))
        fmt = (summary.get("ledger") or {}).get("date_format")
    except (OSError, ValueError, AttributeError):
        fmt = None
    if fmt not in ("dmy", "mdy"):
        fmt = (os.environ.get(OVERRIDE_DATE_ORDER) or "").strip().lower()
    if fmt in ("dmy", "mdy"):
        use_ledger_order(fmt == "dmy")


def read_document(doc: Document, people: PeopleLike | None, llm=None, *, cache_dir: Path | None = None,
                  max_attempts: int = DEFAULT_LLM_MAX_ATTEMPTS) -> list[Fact]:
    """Facts stated by one document. With `cache_dir`, reuse/write `<cache_dir>/<document_id>.json`.

    Staff-list checks (`apply_people`) run on every call, also on cached facts, so a cache never hides
    a changed staff list. The cache file is rewritten when those checks change a fact. Gemini's readings
    are kept in the cache (`llm_reading`); a new reader version reconciles again from them, and a new
    call is made only for a step with no stored reading of these bytes.

    `llm_attempts` counts the batches whose LLM steps failed on these bytes; at `max_attempts` the document
    is marked `llm_unreadable` (with the reason) and is no longer pending, so no later batch retries it.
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
    order = _ledger_order()
    if (cached.get("reader_version") == READER_VERSION and same_file
            and cached.get("ledger_day_first", order) == order  # task 52: dates read in another ledger order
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
    attempts = int(cached.get("llm_attempts") or 0) if same_file else 0
    unreadable = cached.get("llm_unreadable") if same_file and result.pending else None
    if _failed_attempt(result, llm):
        attempts += 1
        if attempts >= max_attempts:
            unreadable = f"no reading after {attempts} batches with failed LLM calls (last error: {result.error})"
    if cache_path is not None:
        _write_cache(cache_path, {
            "reader_version": READER_VERSION, "document_id": doc.document_id, "filename": doc.filename,
            "sha256": sha256, "ledger_day_first": order,
            "llm_pending": result.pending and not unreadable, "llm_used": result.used,
            "llm_steps": result.steps, "llm_error": result.error, "llm_attempts": attempts,
            "llm_unreadable": unreadable, "read_without_parser": result.parserless,
            "parse_warnings": result.warnings,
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


class BudgetSpent(LlmUnavailable):
    """The run's LLM call budget is spent. Not transient, and no failure of the document being read."""


class _LlmBudget(_Wrapper):
    """Counts LLM calls (thread-safe) and lets at most `limit` through, then reports the LLM unavailable.
    Every try counts, also a retry and a try on a fallback model. The check and the count are one step
    under the lock, so concurrent readers never make more than `limit` calls."""

    def __init__(self, llm, limit: float):
        self.llm, self.limit, self.calls = llm, limit, 0
        self._lock = threading.Lock()

    def extract(self, parts, schema, **kwargs):
        with self._lock:
            if self.calls >= self.limit:
                raise BudgetSpent("LLM call budget for this run is spent")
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

    gateway = PbcGateway(dataset, Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)  # nosec B106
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
                   progress_every: int = PROGRESS_EVERY, failures: list | None = None,
                   max_attempts: int = DEFAULT_LLM_MAX_ATTEMPTS) -> dict[str, list[Fact]]:
    """The LLM steps of `documents`, on a bounded thread pool. Each document is isolated: its failure
    leaves only it pending (with the error class in its cache), and its cache file is written as soon as
    it is done, so an interrupted run loses nothing already finished.

    Thread safety: a worker shares only the budget (locked counter), the LLM client (locked key rotation)
    and `people` (read only). It has its own RetryingLlm and writes only its own document's cache file
    (atomically). No worker touches the database: the reader is never given one."""
    results: dict[str, list[Fact]] = {}
    started, failed = time.monotonic(), 0

    def work(doc: Document) -> list[Fact] | None:
        try:
            return read_document(doc, people, RetryingLlm(llm), cache_dir=cache_dir, max_attempts=max_attempts)
        except Exception as error:  # noqa: BLE001 - one broken document must not stop the run
            _failed(doc, error, failures)
            return None  # task 52: the caller keeps the facts the code read (an empty list would replace them)

    pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="llm")
    try:
        futures = {pool.submit(work, doc): doc for doc in documents}
        for done, future in enumerate(as_completed(futures), start=1):
            doc = futures[future]
            facts = future.result()
            if facts is not None:
                results[doc.document_id] = facts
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


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        return default


def _report(state_dir: Path, documents: list[Document], cache_dir: Path) -> None:
    """Per run: the documents read without a parser, by kind (stderr and `state/documents_without_parser.json`,
    sorted, written atomically), and the documents left unreadable."""
    without, unreadable = [], []
    for doc in documents:
        cached = _cached(cache_dir, doc)
        if cached.get("read_without_parser"):
            state = "unreadable" if cached.get("llm_unreadable") else "pending" if cached.get("llm_pending") else "read"
            without.append({"kind": doc_kind(doc.filename), "filename": doc.filename,
                            "document_id": doc.document_id, "state": state})
        if cached.get("llm_unreadable"):
            unreadable.append((doc.filename, cached["llm_unreadable"]))
    without.sort(key=lambda d: (d["kind"], d["filename"], d["document_id"]))
    kinds = dict(sorted(Counter(d["kind"] for d in without).items()))
    listed = ", ".join(f"{kind} {count}" for kind, count in kinds.items())
    print(f"documents read without a parser: {len(without)}" + (f" ({listed})" if listed else ""),
          file=sys.stderr, flush=True)
    if unreadable:
        print(f"documents unreadable: {len(unreadable)} (open checks; not retried, see --retry-unreadable): "
              + "; ".join(f"{name} [{why}]" for name, why in sorted(unreadable)[:10]), file=sys.stderr, flush=True)
    _write_cache(state_dir / WITHOUT_PARSER_FILE, {"kinds": kinds, "documents": without})


def read_all(dataset: str, people: PeopleLike | None, llm=None, *, llm_limit: int | None = None,
             llm_workers: int | None = None, failures: list | None = None, llm_max_attempts: int | None = None,
             retry_unreadable: bool = False) -> list[Fact]:
    """Facts from every locally held document of `dataset` (cached in state/facts/).

    The code reads every document first (sequentially; a new reader version reconciles again from the
    stored Gemini readings here, with no call). The documents that still need the LLM are then read
    concurrently by `llm_workers` threads (default: AUDIT_CLUE_LLM_WORKERS, else 6), at most `llm_limit`
    calls in total. A document whose LLM steps failed in `llm_max_attempts` batches (default:
    AUDIT_CLUE_LLM_MAX_ATTEMPTS, else 3) is unreadable and skipped, unless `retry_unreadable`.
    The facts come in document order, whatever order the threads finish in.
    """
    workers = llm_workers if llm_workers is not None else _env_int("AUDIT_CLUE_LLM_WORKERS", DEFAULT_LLM_WORKERS)
    max_attempts = (llm_max_attempts if llm_max_attempts is not None
                    else _env_int("AUDIT_CLUE_LLM_MAX_ATTEMPTS", DEFAULT_LLM_MAX_ATTEMPTS))
    cache_dir = case_dir(dataset) / "state" / "facts"
    _adopt_case_order(dataset)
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
        waiting = []
        for doc in documents:
            cached = _cached(cache_dir, doc)
            if retry_unreadable and cached.get("llm_unreadable"):
                cached = {**cached, "llm_pending": True, "llm_unreadable": None, "llm_attempts": 0}
                _write_cache(cache_dir / f"{doc.document_id}.json", cached)
            if cached.get("llm_pending"):
                waiting.append(doc)
        if waiting:
            budget = _LlmBudget(llm, llm_limit if llm_limit is not None else float("inf"))
            facts_by_doc.update(_read_with_llm(waiting, people, budget, cache_dir, workers, failures=failures,
                                               max_attempts=max_attempts))
    _report(case_dir(dataset) / "state", documents, cache_dir)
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
    needed LLM step done), `llm_pending` (an LLM step still to do), `unreadable` (its LLM steps failed in
    too many batches: an open check, no longer retried), `unread` (no cache file)."""
    cache_dir = case_dir(dataset) / "state" / "facts"
    states: dict[str, list[tuple[Document, dict]]] = {"parsed": [], "reconciled": [], "llm_pending": [],
                                                      "unreadable": [], "unread": []}
    for doc in documents if documents is not None else held_documents(dataset):
        cached = _cached(cache_dir, doc)
        state = ("unread" if not cached else "unreadable" if cached.get("llm_unreadable")
                 else "llm_pending" if cached.get("llm_pending")
                 else "reconciled" if cached.get("llm_steps") else "parsed")
        states[state].append((doc, cached))
    return states


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auditclue.reader", description=__doc__.splitlines()[0])
    parser.add_argument("dataset")
    parser.add_argument("--no-llm", action="store_true", help="never call the LLM (documents needing it stay pending)")
    parser.add_argument("--llm-limit", type=int, default=None, help="at most N LLM calls in this run")
    parser.add_argument("--llm-workers", type=int, default=None,
                        help="LLM steps run concurrently on N threads (default: Settings.llm_workers, "
                             f"AUDIT_CLUE_LLM_WORKERS, else {DEFAULT_LLM_WORKERS})")
    parser.add_argument("--retry-unreadable", action="store_true",
                        help="read again the documents marked unreadable after too many failed batches")
    args = parser.parse_args(argv)
    from auditclue.config import load_env_file

    load_env_file()  # task 56: the AUDIT_CLUE_* overrides of .env (e.g. AUDIT_CLUE_LLM_*), unless the shell sets them
    from auditclue.ingest import SettingsChanged, check_settings

    try:
        check_settings(args.dataset)  # the date order and register columns the facts are read with
    except SettingsChanged as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 2
    root = case_dir(args.dataset)
    people = StaffDirectory.load(root / "records" / "company" / "staff-directory.csv")
    llm = None
    workers, max_attempts = args.llm_workers, None
    if not args.no_llm:
        from auditclue.config import load_settings
        from auditclue.gemini import GeminiClient

        settings = load_settings()
        workers = workers if workers is not None else settings.llm_workers
        max_attempts = settings.llm_max_attempts
        if settings.gemini_keys:
            llm = GeminiClient(settings)
        else:
            print("no Gemini key configured: running without the LLM", file=sys.stderr)
    documents = [doc for doc in held_documents(args.dataset) if doc.path.exists()]
    failures: list = []
    facts = read_all(args.dataset, people, llm, llm_limit=args.llm_limit, llm_workers=workers,
                     failures=failures, llm_max_attempts=max_attempts, retry_unreadable=args.retry_unreadable)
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
          f"llm_pending {len(states['llm_pending'])}"
          + (f", unreadable {len(states['unreadable'])}" if states["unreadable"] else "")
          + (f", unread {len(states['unread'])}" if states["unread"] else ""))
    pending = states["llm_pending"]
    pdfs = [doc for doc, _ in pending if _format(doc) == "pdf"]
    print(f"{len(pdfs)} PDFs awaiting Gemini (their person facts need review until reconciled)")
    print(f"documents waiting for the LLM: {len(pending)}")
    for doc, cached in pending:
        error = f"  [{cached['llm_error']}]" if cached.get("llm_error") else ""
        print(f"  {doc.document_id} {doc.filename}{error}")
    print(f"documents unreadable (open checks, not retried): {len(states['unreadable'])}")
    for doc, cached in states["unreadable"]:
        print(f"  {doc.document_id} {doc.filename}  [{cached['llm_unreadable']}]")
    without = Counter(doc_kind(doc.filename) for doc in documents if _cached(root / "state" / "facts", doc)
                      .get("read_without_parser"))
    print(f"documents read without a parser: {sum(without.values())}")
    for kind, count in sorted(without.items()):
        print(f"  {kind:28} {count}")
    print(f"documents that failed to read: {len(failures)} (their old cache file, if any, is unchanged)")
    for doc, error in failures:
        print(f"  {doc.document_id} {doc.filename}  [{error}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
