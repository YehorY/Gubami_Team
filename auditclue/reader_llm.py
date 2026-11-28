"""LLM path of the reader: documents the code cannot read, and free-text message bodies.

Every fact the LLM returns must quote the document; a quote that is not found in the document text
(or in the message body) is dropped. The prompts ask for statements only, never for judgement.

A call and its use are separate: `read_document_step` / `read_messages_step` make the call and return
Gemini's whole structured reading (stored in the cache as `llm_reading`); `document_reading_facts` /
`message_reading_facts` turn a stored reading into facts against the current parse, and `reconcile`
compares them with the parser's facts. So a new parser re-reconciles from the stored reading with no call.
"""

import hashlib
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from auditclue.facts import ACTOR_KINDS, FACT_KINDS, Fact
from auditclue.models import Document
from auditclue.reader_common import Parsed, clean, normalise_date, normalise_value
from auditclue.reader_facts import _Builder, find_refs, same_name


class LlmFact(BaseModel):
    kind: str
    subject_name: str | None = None
    label: str | None = None
    value: str | None = None
    counterparty: str | None = None
    date: str | None = None
    quote: str
    message_index: int | None = None


class LlmExtraction(BaseModel):
    facts: list[LlmFact]


DOCUMENT_TASK = """Document kind: {kind}. File name: {filename}.
List the facts this document states. Allowed kinds:
- requested_by, received_by (accepted or signed for goods), approved_by, prepared_by, released_by,
  counted_by, changed_by, onboarded_by, entered_by (keyed a bank account), claimed_by, employee:
  subject_name = the person exactly as written.
- owner_of (shareholder, member, partner; value = holding), director (value = role), account_holder,
  payee_name, beneficiary, payer, party (any company or person in a role; label = the role).
- bank_account, payee_account, address, payment_terms, amount, date: value as written, label as written.
- statement: something a person says in free text (value = one neutral sentence).
- field: any other labelled value (label = the label as written).
quote = the exact passage the fact comes from."""

MESSAGES_TASK = """These messages come from a company mail archive. For each message, extract the
statements its sender makes about actions or requests: who ordered, signed for, received, approved,
changed or paid something, requests to pay quickly or change bank details, confirmations, admissions
of errors. Use kind "statement". subject_name = the sender exactly as written. counterparty = the
person or company the statement is about, if named. value = one neutral sentence saying what is
stated. quote = the exact words from the message body. message_index = the message number.
Skip messages that state nothing about who did what."""


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


def _format(doc: Document) -> str:
    content_type = (doc.content_type or "").split(";")[0].strip().lower()
    suffix = doc.path.suffix.lower()
    if content_type == "text/html" or suffix in (".html", ".htm"):
        return "html"
    if content_type == "text/csv" or suffix == ".csv":
        return "csv"
    if content_type == "application/pdf" or suffix == ".pdf":
        return "pdf"
    if content_type.startswith("image/") or suffix in (".jpg", ".jpeg", ".png"):
        return "image"
    return "other"


def _mime(doc: Document) -> str:
    known = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}
    return known.get(doc.path.suffix.lower()) or (doc.content_type or "application/octet-stream")


def _reading(llm, result: "LlmExtraction", data: bytes, sent: str) -> dict:
    """Gemini's whole reading as stored in the cache: the model, when, a hash of the bytes the reading
    is of (the document file), what was sent, and every fact Gemini returned (before any filtering)."""
    return {"model": str(getattr(llm, "model", None) or type(llm).__name__),
            "read_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sha256": hashlib.sha256(data).hexdigest(), "sent": sent,
            "facts": [item.model_dump(mode="json") for item in result.facts]}


def read_document_step(doc, parsed, llm) -> dict:
    """One call: Gemini reads the whole document (PDF and image bytes as such, other types as text)
    against the fact schema. Returns the reading to store (see `_reading`)."""
    fmt = _format(doc)
    data = doc.path.read_bytes()
    if fmt in ("pdf", "image"):
        content: Any = (data, _mime(doc))
    else:
        content = data.decode("utf-8", errors="replace")
    task = DOCUMENT_TASK.format(kind=_Builder(doc, parsed or Parsed()).kind, filename=doc.filename)
    result = llm.extract([task, content], LlmExtraction)
    return _reading(llm, result, data, f"{fmt} bytes" if fmt in ("pdf", "image") else "document text")


def document_reading_facts(doc, parsed, reading: dict) -> list[Fact]:
    """Facts from a stored document reading. Quotes are checked against the extracted text when
    there is any; a quote not found there is dropped (never keep an unquoted claim)."""
    side = _Builder(doc, parsed or Parsed())
    haystack = _squash(parsed.text) if parsed is not None and len(clean(parsed.text)) >= 20 else None
    for raw in reading.get("facts", []):
        item = LlmFact.model_validate(raw)
        if haystack is not None and _squash(item.quote) not in haystack:
            continue
        _add_llm_fact(side, item, f"llm {item.label or item.kind}", unverified=haystack is None)
    return side.facts


def complement(parser_facts: list[Fact], llm_facts: list[Fact]) -> list[Fact]:
    """The code could not read the document: add the LLM's facts the parser does not already have."""
    known = {(f.kind, _squash(f.subject_name or ""), _squash(f.value or "")) for f in parser_facts}
    return parser_facts + [f for f in llm_facts
                           if (f.kind, _squash(f.subject_name or ""), _squash(f.value or "")) not in known]


def names_person(fact: Fact) -> bool:
    """A fact that names who did or owns something (the facts reconciliation is about)."""
    if fact.kind == "issuer" or fact.locator.startswith("msg "):
        return False
    return bool(fact.subject_name) and (fact.kind in ACTOR_KINDS or bool(find_refs(fact.value or "")))


def _agree(a: Fact, b: Fact) -> bool:
    """Strict: the same kind and the same person. A `field` agrees only with a `field` of the same label."""
    if a.kind != b.kind:
        return False
    if a.kind == "field" and _squash(a.label or "") != _squash(b.label or ""):
        return False
    if a.person_id and b.person_id:
        return a.person_id == b.person_id
    return same_name(a.subject_name or "", b.subject_name or "")


def attributed_to(fact: Fact, person_id: str | None) -> bool:
    """A non-person fact the parser attributed to the person the document is about (a payslip's amounts)."""
    return bool(person_id) and fact.source == "parser" and fact.person_id == person_id and not names_person(fact)


def reconcile(parser_facts: list[Fact], llm_facts: list[Fact], primary_id: str | None = None
              ) -> tuple[list[Fact], list[str]]:
    """Parser and Gemini read the same document. A person-naming fact is established only where both
    agree on (kind, person) (see `_agree`); otherwise both versions are kept with `needs_review=True` and
    the reason is returned. Non-person parser facts stay as they are (an uncertain one is confirmed when
    Gemini states the same value); facts only Gemini produced are kept with `needs_review=True`.

    `primary_id`: the person the document is about (its `Person ID` row). Facts attributed to that
    person (a payslip's amounts) are established only when a fact naming that person is established.
    A pure function: the same parser facts and the same Gemini facts always give the same result."""
    warnings: list[str] = []
    llm_people = [f for f in llm_facts if names_person(f)]
    matched: set[int] = set()
    result: list[Fact] = []
    for fact in parser_facts:
        if names_person(fact):
            partner = next((i for i, other in enumerate(llm_people) if i not in matched and _agree(fact, other)), None)
            if partner is not None:
                matched.add(partner)
                result.append(fact.model_copy(update={"needs_review": False}))
            else:
                warnings.append(f"review: the parser read {fact.kind} {fact.subject_name!r} at {fact.locator}; "
                                "Gemini did not confirm it")
                result.append(fact.model_copy(update={"needs_review": True}))
        elif fact.needs_review and any(_squash(o.value or "") == _squash(fact.value or "") and fact.value
                                       for o in llm_facts):
            result.append(fact.model_copy(update={"needs_review": False}))
        else:
            result.append(fact)
    for index, fact in enumerate(llm_people):
        if index not in matched:
            warnings.append(f"review: Gemini read {fact.kind} {fact.subject_name!r}; the parser did not")
            result.append(fact.model_copy(update={"needs_review": True}))
    if primary_id:
        confirmed = any(names_person(f) and f.person_id == primary_id and not f.needs_review for f in result)
        if not confirmed:
            flagged = [f for f in result if attributed_to(f, primary_id) and not f.needs_review]
            if flagged:
                warnings.append(f"review: Gemini did not confirm the person {primary_id} this document is about; "
                                f"{len(flagged)} fact(s) attributed to them need review")
            result = [f.model_copy(update={"needs_review": True}) if attributed_to(f, primary_id) else f
                      for f in result]
    extra = complement(result, [f for f in llm_facts if not names_person(f)])[len(result):]
    if extra:
        warnings.append(f"review: Gemini read {len(extra)} other fact(s) the parser did not")
    return result + [f.model_copy(update={"needs_review": True}) for f in extra], warnings


def read_messages_step(doc, parsed, llm) -> dict:
    """One call: Gemini reads the message bodies. Returns the reading to store (see `_reading`)."""
    lines = [MESSAGES_TASK]
    for m in parsed.messages:
        lines.append(f"\nMessage {m.index}\nFrom: {m.sender}\nTo: {m.to}\nDate: {m.at}\nSubject: {m.subject}\n"
                     f"Body: {m.body}")
    result = llm.extract(["\n".join(lines)], LlmExtraction)
    return _reading(llm, result, doc.path.read_bytes(), "message bodies")


def message_reading_facts(doc, parsed, reading: dict) -> list[Fact]:
    """Statements from a stored messages reading, each checked against its message body."""
    builder = _Builder(doc, parsed)
    _message_facts(parsed, builder, [LlmFact.model_validate(raw) for raw in reading.get("facts", [])])
    return builder.facts


def _message_facts(parsed, builder, items: list[LlmFact]) -> None:
    by_index = {m.index: m for m in parsed.messages}
    for item in items:
        message = by_index.get(item.message_index or 0)
        bodies = [message] if message else parsed.messages
        message = next((m for m in bodies if _squash(item.quote) in _squash(m.body)), None)
        if message is None or not item.quote.strip():
            continue
        item.kind = "statement"  # a message body holds what its sender says, nothing more
        item.subject_name = message.sender
        item.counterparty = item.counterparty or message.to
        item.date = item.date or message.at
        _add_llm_fact(builder, item, f"msg {message.index} body")


def _add_llm_fact(builder: _Builder, item: LlmFact, locator: str, unverified: bool = False) -> None:
    kind = item.kind if item.kind in FACT_KINDS else "field"
    date = normalise_date(item.date or "")
    value = item.value
    if kind not in ACTOR_KINDS and value is not None:
        value = normalise_value(kind, value) if kind != "field" else normalise_value("field", value)
    if kind in ACTOR_KINDS:
        builder.add(kind, item.label, item.subject_name or "", locator, item.quote, counterparty=item.counterparty,
                    value=value, date=date[:10] if date else None, source="llm", unverified=unverified)
    else:
        builder.add(kind, item.label, value or "", locator, item.quote, counterparty=item.counterparty,
                    value=value, date=date[:10] if date else None, source="llm", unverified=unverified)
