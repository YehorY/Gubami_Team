"""Document reader: turns PBC documents into Facts (who did what, with source and quote).

HTML, CSV and text PDFs are parsed in code (reader_html / reader_csv / reader_pdf find labelled
values, tables and messages; reader_common maps labels to fact kinds). The LLM is used only for
a document the code cannot read (no usable labels: scanned or unknown PDF, images, unknown types)
and for free-text message bodies in correspondence. Facts are cached per document in
`data/<dataset>/state/facts/<document_id>.json`.

The reader never judges anyone. Person resolution: `Name (p-x)` resolves by the written ID; a bare
name only by exact match (case/whitespace-normalised) on the staff list; otherwise it is kept as
`subject_name` with `person_id=None`.

    python -m auditclue.reader practice [--no-llm] [--llm-limit N]
"""

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

from auditclue.config import Settings, case_dir
from auditclue.facts import ACTOR_KINDS, Fact
from auditclue.gemini import LlmUnavailable
from auditclue.models import Document
from auditclue.reader_common import (
    KNOWN_FIELD_LABELS,
    LABEL_KINDS,
    Parsed,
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
    _format,
    _squash,
    complement,
    llm_document_facts,
    llm_messages,
    names_person,
    reconcile,
)
from auditclue.reader_pdf import parse_pdf_text, pdf_pages

__all__ = ["READER_VERSION", "Fact", "PeopleLike", "PersonLike", "PersonResolver", "doc_kind", "normalise_amount",
           "normalise_date", "read_all", "read_document"]

READER_VERSION = 4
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
    def __init__(self, facts, pending=False, used=False, warnings=(), parsed=None, steps=()):
        self.facts, self.pending, self.used, self.warnings, self.parsed = facts, pending, used, list(warnings), parsed
        self.steps = list(steps)  # LLM steps done for this file: "document", "messages"


def _extract(doc: Document, llm, reuse_llm: list[Fact] | None = None, reuse_steps: set[str] | None = None) -> _Result:
    """Facts with written-ID resolution only (staff-list checks follow in `apply_people`).

    The LLM reads the whole document when the code cannot read it (its facts complement the parser's)
    or when the parser was unsure (its facts are reconciled with the parser's, see `reconcile`), and
    it reads message bodies. `reuse_llm`/`reuse_steps`: LLM facts and steps cached for this very file
    by an older reader version; they stand in for a call when their quotes still verify.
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
    needs_document = not usable or reconciling
    needs_messages = parsed is not None and any(m.body for m in parsed.messages)
    needed = {"document"} if needs_document else set()
    needed |= {"messages"} if needs_messages else set()
    if not needed:
        return _Result(builder.facts, warnings=warnings, parsed=parsed)

    def combine(document_facts: list[Fact] | None, message_facts: list[Fact]) -> list[Fact]:
        facts = builder.facts
        if document_facts is not None:
            if reconciling:
                facts, notes = reconcile(facts, document_facts)
                warnings.extend(notes)
            else:
                facts = complement(facts, document_facts)
        elif is_pdf:  # not reconciled yet: no person named by a PDF is established
            facts = [f.model_copy(update={"needs_review": True}) if names_person(f) else f for f in facts]
        return facts + message_facts

    if reuse_llm is not None:
        steps = reuse_steps or set()  # an old cache without `llm_steps` counts as not reconciled
        text = _squash(parsed.text) if parsed is not None and len(parsed.text.strip()) >= 20 else None
        kept = [f.model_copy(update={"needs_review": False}) for f in reuse_llm
                if text is None or _squash(f.quote) in text]
        lost = len(kept) < len(reuse_llm)
        if lost:
            warnings.append("a cached LLM fact no longer matches the document text; the LLM must read it again")
        document_facts = [f for f in kept if not f.locator.startswith("msg ")] if "document" in steps else None
        message_facts = [f for f in kept if f.locator.startswith("msg ")]
        pending = lost or not needed <= set(steps)
        return _Result(combine(document_facts, message_facts), pending=pending, used=True, warnings=warnings,
                       parsed=parsed, steps=sorted(set(steps) & needed))
    if llm is None:
        return _Result(combine(None, []), pending=True, warnings=warnings, parsed=parsed)
    try:
        document_facts = llm_document_facts(doc, parsed, llm) if needs_document else None
        message_facts: list[Fact] = []
        if needs_messages:
            side = _Builder(doc, parsed)
            llm_messages(parsed, side, llm)
            message_facts = side.facts
    except LlmUnavailable:
        return _Result(combine(None, []), pending=True, warnings=warnings, parsed=parsed)
    except Exception as error:  # noqa: BLE001 - one failing call must not stop a run over thousands of documents
        print(f"LLM failed on {doc.document_id} ({type(error).__name__}: {str(error)[:200]}); left pending",
              file=sys.stderr)
        return _Result(combine(None, []), pending=True, warnings=warnings, parsed=parsed)
    return _Result(combine(document_facts, message_facts), used=True, warnings=warnings, parsed=parsed,
                   steps=sorted(needed))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_cache(cache_path: Path, payload: dict) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, cache_path)


def read_document(doc: Document, people: PeopleLike | None, llm=None, *, cache_dir: Path | None = None) -> list[Fact]:
    """Facts stated by one document. With `cache_dir`, reuse/write `<cache_dir>/<document_id>.json`.

    Staff-list checks (`apply_people`) run on every call, also on cached facts, so a cache never hides
    a changed staff list. The cache file is rewritten when those checks change a fact.
    """
    sha256 = _sha256(doc.path)
    cache_path = cache_dir / f"{doc.document_id}.json" if cache_dir is not None else None
    cached: dict = {}
    if cache_path is not None and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = {}
    same_file = cached.get("sha256") == sha256
    if (cached.get("reader_version") == READER_VERSION and same_file
            and not (cached.get("llm_pending") and llm is not None)):
        stored = [Fact.model_validate({**raw, "entry_ids": list(doc.entry_ids)}) for raw in cached["facts"]]
        facts = apply_people(stored, people)
        if facts != stored and cache_path is not None:
            _write_cache(cache_path, {**cached, "facts": [f.model_dump(mode="json") for f in facts]})
        return facts
    reuse = steps = None
    if same_file and cached.get("llm_used") and (llm is None or not cached.get("llm_pending")):
        reuse = [Fact.model_validate({**raw, "entry_ids": list(doc.entry_ids)}) for raw in cached.get("facts", [])
                 if raw.get("source") == "llm"]
        steps = set(cached["llm_steps"]) if "llm_steps" in cached else None
    result = _extract(doc, llm, reuse_llm=reuse, reuse_steps=steps)
    facts = apply_people(result.facts, people)
    if cache_path is not None:
        _write_cache(cache_path, {
            "reader_version": READER_VERSION, "document_id": doc.document_id, "filename": doc.filename,
            "sha256": sha256, "llm_pending": result.pending, "llm_used": result.used, "llm_steps": result.steps,
            "parse_warnings": result.warnings, "facts": [fact.model_dump(mode="json") for fact in facts],
        })
    return facts


class _LlmBudget:
    """Lets at most `limit` LLM calls through, then reports the LLM as unavailable."""

    def __init__(self, llm, limit: int):
        self.llm, self.limit, self.calls = llm, limit, 0

    def extract(self, parts, schema):
        if self.calls >= self.limit:
            raise LlmUnavailable("LLM call budget for this run is spent")
        self.calls += 1
        return self.llm.extract(parts, schema)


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


def read_all(dataset: str, people: PeopleLike | None, llm=None, *, llm_limit: int | None = None) -> list[Fact]:
    """Facts from every locally held document of `dataset` (cached in state/facts/)."""
    cache_dir = case_dir(dataset) / "state" / "facts"
    if people is None:
        print("WARNING: read_all without a staff list: written IDs are not checked, no name resolves",
              file=sys.stderr)
    if llm is not None and llm_limit is not None:
        llm = _LlmBudget(llm, llm_limit)
    facts: list[Fact] = []
    for doc in held_documents(dataset):
        if doc.path.exists():
            facts.extend(read_document(doc, people, llm, cache_dir=cache_dir))
    return facts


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m auditclue.reader", description=__doc__.splitlines()[0])
    parser.add_argument("dataset")
    parser.add_argument("--no-llm", action="store_true", help="never call the LLM (documents needing it stay pending)")
    parser.add_argument("--llm-limit", type=int, default=None, help="at most N LLM calls in this run")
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
    facts = read_all(args.dataset, people, llm, llm_limit=args.llm_limit)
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
    empty = [doc for doc in documents if not by_doc[doc.document_id]]
    print(f"\ndocuments with zero facts: {len(empty)}")
    for doc in empty:
        print(f"  {doc.document_id} {doc.filename}")
    cache_dir = root / "state" / "facts"
    pending = []
    for doc in documents:
        path = cache_dir / f"{doc.document_id}.json"
        if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("llm_pending"):
            pending.append(doc)
    pdfs = [doc for doc in pending if _format(doc) == "pdf"]
    print(f"\n{len(pdfs)} PDFs awaiting Gemini (their person facts need review until reconciled)")
    print(f"documents waiting for the LLM: {len(pending)}")
    for doc in pending:
        print(f"  {doc.document_id} {doc.filename}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
