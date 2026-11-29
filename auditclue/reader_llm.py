"""LLM path of the reader: documents the code cannot read, and free-text message bodies.

Every fact the LLM returns must quote the document; a quote that is not found in the document text
(or in the message body) is dropped. The prompts ask for statements only, never for judgement.

A call and its use are separate: `read_document_step` / `read_messages_step` make the call and return
Gemini's whole structured reading (stored in the cache as `llm_reading`); `document_reading_facts` /
`message_reading_facts` turn a stored reading into facts against the current parse, and `reconcile`
compares them with the parser's facts. So a new parser re-reconciles from the stored reading with no call.

A document with no usable text layer (an image, or a PDF whose extracted text is under 20 characters)
has no text to check Gemini's quotes against. It is read twice, by two different models with the same
schema and prompt (`SECOND_STEP`); `two_readings_facts` establishes a fact only when both readings give
it (see `_same_reading`). Text documents keep the parser + Gemini rule above.
"""

import hashlib
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from auditclue.facts import ACTOR_KINDS, FACT_KINDS, Fact
from auditclue.gemini import LlmUnavailable
from auditclue.models import Document
from auditclue.reader_common import (
    SENDER_LABELS,
    SIGNATORY_KEY,
    Parsed,
    clean,
    is_signatory,
    norm_label,
    normalise_amount,
    normalise_date,
    normalise_value,
    signatory_for,
)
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
- issuer: the company or person that issued or sent this document (its letterhead or sender block).
  Give it as ONE fact: subject_name = the name exactly as written, value = its registry ID exactly as
  written (e.g. a registration or company number printed in the sender's own block), or null when the
  document prints none for the sender. Never take a number from the addressee's block.
- requested_by, received_by (accepted or signed for goods), approved_by, prepared_by, released_by,
  counted_by, changed_by, onboarded_by, entered_by (keyed a bank account), claimed_by, employee:
  subject_name = the person exactly as written.
- owner_of (shareholder, member, partner; value = holding), director (value = role), account_holder,
  payee_name, beneficiary, payer, party (any company or person in a role; label = the role).
- the registered entity of a registry extract: ONE fact of kind party, label "Entity", subject_name =
  the entity's name exactly as written, value = its registry ID exactly as written.
- bank_account, payee_account, address, payment_terms, amount, date: value as written, label as written.
- statement: something a person says in free text (value = one neutral sentence).
- field: any other labelled value (label = the label as written).
quote = the exact passage the fact comes from."""

# Changes when DOCUMENT_TASK changes; stored with each new reading (`prompt`). Older readings have no
# such key and stay valid: a reading is reused for the bytes it was made of, whatever prompt it had.
PROMPT_VERSION = "document-2"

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


SECOND_STEP = "second_reading"  # the cache key of the second, independent reading of a document with no text
MIN_TEXT = 20  # extracted text shorter than this (after `clean`) is no text layer


class NoIndependentModel(LlmUnavailable):
    """No model is left for this reading (every configured model was used or excluded). Not transient."""


def no_text_layer(doc, parsed) -> bool:
    """An image, or a PDF whose extracted text is too short to check a quote against (a scan)."""
    fmt = _format(doc)
    return fmt == "image" or (fmt == "pdf" and (parsed is None or len(clean(parsed.text)) < MIN_TEXT))


def model_name(llm) -> str:
    return str(getattr(llm, "model", None) or type(llm).__name__)


def model_chain(llm, first: str | None = None, avoid=()) -> list[str]:
    """The models to try for one reading, in order: `first` (default: the primary), then the primary, the
    second and the fallback models the LLM declares; never one in `avoid`, never one twice."""
    names = [first or model_name(llm), model_name(llm), getattr(llm, "second_model", None),
             *(getattr(llm, "fallback_models", None) or ())]
    return [name for name in dict.fromkeys(n for n in names if n) if name not in set(avoid)]


def model_kwargs(llm, name: str) -> dict:
    """Name a model in the call only when it is not the LLM's own (a single-model LLM takes no `model`)."""
    return {} if name == model_name(llm) else {"model": name}


def ask(llm, parts: list, schema, model: str | None = None, avoid=()) -> tuple[Any, str]:
    """One reading: (result, the model that produced it). A `RetryingLlm` retries and falls back to the
    next model (`extract_reading`); any other LLM is asked once, on the first model of the chain."""
    if hasattr(llm, "extract_reading"):
        return llm.extract_reading(parts, schema, model=model, avoid=avoid)
    names = model_chain(llm, model, avoid)
    if not names:
        raise NoIndependentModel("no model left for an independent reading")
    return llm.extract(parts, schema, **model_kwargs(llm, names[0])), names[0]


def _reading(llm, result: "LlmExtraction", data: bytes, sent: str, prompt: str | None = None,
             model: str | None = None) -> dict:
    """Gemini's whole reading as stored in the cache: the model that produced it, when, a hash of the bytes
    the reading is of (the document file), what was sent, and every fact Gemini returned (unfiltered)."""
    return {"model": model or model_name(llm),
            "read_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sha256": hashlib.sha256(data).hexdigest(), "sent": sent,
            **({"prompt": prompt} if prompt else {}),
            "facts": [item.model_dump(mode="json") for item in result.facts]}


def read_document_step(doc, parsed, llm, *, model: str | None = None, avoid=()) -> dict:
    """One reading: Gemini reads the whole document (PDF and image bytes as such, other types as text)
    against the fact schema. Returns the reading to store (see `_reading`). `model`: the model to start
    with (default: the primary); `avoid`: models that must not produce this reading."""
    fmt = _format(doc)
    data = doc.path.read_bytes()
    if fmt in ("pdf", "image"):
        content: Any = (data, _mime(doc))
    else:
        content = data.decode("utf-8", errors="replace")
    task = DOCUMENT_TASK.format(kind=_Builder(doc, parsed or Parsed()).kind, filename=doc.filename)
    result, used = ask(llm, [task, content], LlmExtraction, model=model, avoid=avoid)
    return _reading(llm, result, data, f"{fmt} bytes" if fmt in ("pdf", "image") else "document text",
                    prompt=PROMPT_VERSION, model=used)


def read_second_step(doc, parsed, llm, first: dict) -> dict:
    """The independent second reading of a document with no text layer: the same schema and prompt, by a
    model other than the one that made `first` (the second model, else the next fallback)."""
    return read_document_step(doc, parsed, llm, model=getattr(llm, "second_model", None),
                              avoid={first.get("model")} - {None})


def document_reading_facts(doc, parsed, reading: dict, *, verify: bool = True) -> list[Fact]:
    """Facts from a stored document reading. Quotes are checked against the extracted text when
    there is any; a quote not found there is dropped (never keep an unquoted claim).
    `verify=False`: every fact of the reading, for confirming what the parser read (never kept as facts)."""
    side = _Builder(doc, parsed or Parsed())
    haystack = (_squash(parsed.text) if verify and parsed is not None and len(clean(parsed.text)) >= 20
                else None)
    lines = [line.casefold().split() for line in parsed.text.splitlines()] if haystack is not None else []
    # "<label> <value>" of every labelled value the parser itself read, in whatever layout it read it
    pairs = {_tokens(f"{p.label} {' '.join(p.lines)}") for p in parsed.pairs} if haystack is not None else set()
    for raw in reading.get("facts", []):
        try:
            item = LlmFact.model_validate(raw)
        except ValueError:
            continue  # a malformed stored item is no fact
        match = None
        if haystack is not None and _squash(item.quote) not in haystack:
            if _on_one_line(item.quote, lines):
                match = "line"
            elif _tokens(item.quote) in pairs:
                match = "pair"  # e.g. a label with its value on the line below, as the parser read it
            else:
                continue
        before = len(side.facts)
        _add_llm_fact(side, item, f"llm {item.label or item.kind}", unverified=haystack is None)
        if match:  # the stored quote stays as Gemini wrote it; the mark shows how it was found
            for fact in side.facts[before:]:
                fact.quote_match = match
    return side.facts


QUOTE_MATCH_KEY = "quote_match"


def _tokens(text: str) -> tuple[str, ...]:
    """Normalised tokens: case-folded, a label's trailing colon and pure punctuation dropped."""
    found = (token.strip(":;") for token in (text or "").casefold().split())
    return tuple(token for token in found if token)


def _on_one_line(quote: str, lines: list[list[str]]) -> bool:
    """Every token of `quote`, in order, on ONE layout line (another column's text may sit between
    them: "EMPLOYEE   Employee number 481815   Ann B. Example"). Never across lines, never out of order,
    never only some of the tokens."""
    tokens = quote.casefold().split()
    if not tokens:
        return False
    for line in lines:
        position = 0
        for word in line:
            if word == tokens[position]:
                position += 1
                if position == len(tokens):
                    return True
    return False


TWO_READINGS = "two readings"  # the locator mark of a fact both readings of a text-less document gave


def amount_number(text: str | None) -> Decimal | None:
    """The number an amount is written as ("1,200", "1200.00", "USD 1,200.00" are one), else None."""
    raw = clean(text or "")
    for candidate in (normalise_amount(raw), raw.replace(",", "")):
        if not candidate:
            continue  # the next spelling may still be a number ("100" has no normalised form)
        try:
            return Decimal(candidate)
        except InvalidOperation:
            continue
    return None


def value_key(kind: str, value: str | None):
    """What two facts' values are compared by: an amount by its number (task 56 review), else the squashed text."""
    if kind == "amount":
        number = amount_number(value)
        if number is not None:
            return ("amount", number)  # Decimal: 1200 == 1200.00, and their hashes agree
    return _squash(value or "")


def _same_value(a: Fact, b: Fact) -> bool:
    """The same normalised value; amounts by their number ("100" and "100.00" are one amount)."""
    if a.kind == "amount" and b.kind == "amount":
        return value_key("amount", a.value) == value_key("amount", b.value)
    return _squash(a.value or "") == _squash(b.value or "")


def _same_reading(a: Fact, b: Fact) -> bool:
    """Two readings give the same fact: the same kind and person (`_agree`: names by the name rule, a
    `field` only under the same label) and exactly the same normalised value and date (a date one reading
    gives and the other does not is no disagreement: the established fact then carries no date). Task 44: a
    value, a date or a party also only under the same label (a Subtotal is no Total, a Bill-to no Supplier), and
    two readings that give nothing (no value, no name) never agree."""
    if not _agree(a, b):
        return False
    if (a.kind not in ACTOR_KINDS or a.kind == "party") and norm_label(a.label or "") != norm_label(b.label or ""):
        return False
    if not ((a.value or "").strip() or (a.subject_name or "").strip()):
        return False
    return _same_value(a, b) and (a.date is None or b.date is None or a.date == b.date)


def _entity_links(doc, parsed, agreed: list[tuple[Fact, Fact]]) -> dict[int, str | None]:
    """Task 44: the registered entity each agreed owner/director link of a text-less document is attached to, or
    None (then it needs review). With one entity row both readings give, every link the readings do not attach
    elsewhere is that entity's; with none, both readings must name the same entity on the link itself (a link
    whose entity a reading left out carries the file's reference, which is no entity)."""
    reference = _Builder(doc, parsed or Parsed()).reference
    entities = {_squash(f.subject_name or f.value or ""): clean(f.subject_name or f.value or "")
                for f, _ in agreed if _is_entity_row(f) and (f.subject_name or f.value)}
    out: dict[int, str | None] = {}
    for i, (fact, other) in enumerate(agreed):
        if fact.kind not in ENTITY_KINDS:
            continue
        given = [c for c in (fact.counterparty, other.counterparty) if c and c != reference]
        if len(entities) == 1:
            entity = next(iter(entities.values()))
            out[i] = entity if all(same_name(c, entity) for c in given) else None
        elif not entities and len(given) == 2 and same_name(given[0], given[1]):
            out[i] = given[0]
        else:
            out[i] = None
    return out


def two_readings_facts(doc, parsed, first: dict, second: dict) -> tuple[list[Fact], list[str]]:
    """Facts of a document with no text layer from its two stored readings. A fact both give (one-to-one,
    in reading order) is established (not unverified, not on review; its locator carries `TWO_READINGS`);
    a counterparty or date only one reading gives is dropped from it. A fact only one reading gives is
    kept with `needs_review=True`. A pure function of the two readings."""
    a = document_reading_facts(doc, parsed, first)
    b = document_reading_facts(doc, parsed, second)
    used: set[int] = set()
    pairs, only_one, warnings = [], [], []
    for fact in a:
        partner = next((i for i, other in enumerate(b) if i not in used and _same_reading(fact, other)), None)
        if partner is None:
            only_one.append(fact)
            continue
        used.add(partner)
        pairs.append((fact, b[partner]))
    entity_of = _entity_links(doc, parsed, pairs)
    agreed = []
    for i, (fact, other) in enumerate(pairs):
        counterparty = fact.counterparty if same_name(fact.counterparty or "", other.counterparty or "") else None
        review = False
        if i in entity_of:  # an owner/director link: only on the entity both readings give (task 44)
            counterparty, review = entity_of[i] or fact.counterparty, entity_of[i] is None
            if review:
                warnings.append(f"review: {fact.kind} {fact.subject_name!r}: the two readings do not give one "
                                f"registered entity for it")
        data = {**fact.model_dump(), "fact_id": "", "locator": f"{fact.locator} ({TWO_READINGS})",
                "counterparty": counterparty, "date": fact.date if fact.date == other.date else None,
                "unverified_quote": False, "needs_review": review}
        agreed.append(Fact.model_validate(data))
    only_one += [fact for i, fact in enumerate(b) if i not in used]
    for fact in only_one:
        warnings.append(f"review: only one of the two readings gives {fact.kind} "
                        f"{fact.subject_name or fact.value!r}")
    return agreed + [f.model_copy(update={"needs_review": True}) for f in only_one], warnings


def complement(parser_facts: list[Fact], llm_facts: list[Fact]) -> list[Fact]:
    """The code could not read the document: add the LLM's facts the parser does not already have."""
    known = {(f.kind, _squash(f.subject_name or ""), value_key(f.kind, f.value)) for f in parser_facts}
    return parser_facts + [f for f in llm_facts
                           if (f.kind, _squash(f.subject_name or ""), value_key(f.kind, f.value)) not in known]


def names_person(fact: Fact) -> bool:
    """A fact that names who did or owns something (the facts reconciliation is about)."""
    if fact.kind == "issuer" or fact.locator.startswith("msg "):
        return False
    return bool(fact.subject_name) and (fact.kind in ACTOR_KINDS or bool(find_refs(fact.value or "")))


ENTITY_KINDS = ("owner_of", "director")  # facts that link a person to the registered entity (counterparty)
ENTITY_LABEL = "entity"  # the label of the registered entity's own row (see `_Builder.entity`)


def _agree(a: Fact, b: Fact) -> bool:
    """Strict: the same kind and the same person. A `field` agrees only with a `field` of the same label;
    a signatory only with a signatory for the same organisation."""
    if a.kind != b.kind:
        return False
    if a.kind == "field" and _squash(a.label or "") != _squash(b.label or ""):
        return False
    if (is_signatory(a) or is_signatory(b)) and not (
            is_signatory(a) and is_signatory(b)
            and same_name(a.details[SIGNATORY_KEY], b.details[SIGNATORY_KEY])):
        return False
    if a.person_id and b.person_id:
        return a.person_id == b.person_id
    return same_name(a.subject_name or "", b.subject_name or "")


def attributed_to(fact: Fact, person_id: str | None) -> bool:
    """A non-person fact the parser attributed to the person the document is about (a payslip's amounts)."""
    return bool(person_id) and fact.source == "parser" and fact.person_id == person_id and not names_person(fact)


def _is_entity_row(fact: Fact) -> bool:
    return fact.kind == "party" and norm_label(fact.label or "") == ENTITY_LABEL


def _names_written(llm_facts: list[Fact], label: str | None = None) -> set[str]:
    """Every name or value Gemini wrote (optionally only in facts with this label), normalised."""
    names = set()
    for fact in llm_facts:
        if label is None or norm_label(fact.label or "") == label:
            names |= {_squash(text) for text in (fact.subject_name, fact.value, fact.counterparty) if text}
    return names


def _registry_digits(text: str) -> str:
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits if len(digits) >= 6 else ""


def _sender_role(fact: Fact) -> bool:
    """A Gemini fact naming the document's issuer, seller or sender (never an addressee role)."""
    return fact.kind == "issuer" or norm_label(fact.label or "") in SENDER_LABELS


def _has_number(texts, value: str) -> bool:
    wanted = _registry_digits(value)
    return any(_squash(token) == _squash(value) or (wanted and _registry_digits(token) == wanted)
               for text in texts if text for token in re.findall(r"[\w-]*\d[\w-]*", text))


def _issuer_confirmed(fact: Fact, llm_facts: list[Fact]) -> bool:
    """ONE Gemini fact in an issuer/seller/sender role gives the issuer's name and, when the parser attached
    one, its registry number: in that same fact, or in a fact with the very same quote. A name in an
    addressee role, or a name and a number found in unrelated facts, is not agreement."""
    for other in llm_facts:
        if not _sender_role(other) or not same_name(other.subject_name or "", fact.subject_name or ""):
            continue
        if not fact.value:
            return True
        texts = [other.value, other.counterparty, other.quote]
        texts += [t for g in llm_facts if g.quote and g.quote == other.quote for t in (g.value, g.subject_name)]
        if _has_number(texts, fact.value):
            return True
    return False


def _entity_checks(result: list[Fact], llm_facts: list[Fact], warnings: list[str], text: str | None
                   ) -> list[Fact]:
    """An owner/director link is established only on an established entity.

    - With entity rows: the link's entity must be one of them, established (Gemini named the same
      entity under the same label). An entity Gemini read that the parser did not puts every link on review.
    - With no entity row: never by default. Only when Gemini names exactly one entity explicitly (a fact
      labelled `entity`) and that name is in the document text; the link is then attached to that name.
    A signatory's organisation is checked by `_agree`."""
    rows = {_squash(f.subject_name or ""): f for f in result if _is_entity_row(f) and f.source == "parser"}
    named: dict[str, str] = {}
    for other in llm_facts:
        name = other.subject_name or other.value
        if norm_label(other.label or "") == ENTITY_LABEL and name:
            named.setdefault(_squash(name), clean(name))
    unknown = [name for key, name in named.items() if rows and key not in rows]
    if unknown:
        warnings.append(f"review: Gemini read the entity {', '.join(repr(n) for n in unknown)} that the parser did "
                        f"not ({', '.join(repr(f.subject_name) for f in rows.values())}); owner/director links "
                        "need review")
    sole = next(iter(named.values())) if len(named) == 1 and not rows else None
    sole_found = sole is not None and text is not None and _squash(sole) in text
    checked = []
    for fact in result:
        if fact.kind in ENTITY_KINDS and fact.source == "parser" and not fact.needs_review:
            row = rows.get(_squash(fact.counterparty or ""))
            if not rows and sole_found:
                fact = fact.model_copy(update={"counterparty": sole})
            elif row is None or row.needs_review or unknown:
                warnings.append(f"review: {fact.kind} {fact.subject_name!r} is attached to {fact.counterparty!r}, "
                                "an entity Gemini did not confirm")
                fact = fact.model_copy(update={"needs_review": True})
        checked.append(fact)
    return checked


def reconcile(parser_facts: list[Fact], llm_facts: list[Fact], primary_id: str | None = None, *,
              pdf: bool = False, reading: list[Fact] | None = None, text: str | None = None
              ) -> tuple[list[Fact], list[str]]:
    """Parser and Gemini read the same document. A person-naming fact is established only where both
    agree on (kind, person) (see `_agree`); otherwise both versions are kept with `needs_review=True` and
    the reason is returned. Non-person parser facts stay as they are (an uncertain one is confirmed when
    Gemini states the same value); facts only Gemini produced are kept with `needs_review=True`.

    `primary_id`: the person the document is about (its `Person ID` row). Facts attributed to that
    person (a payslip's amounts) are established only when a fact naming that person is established.
    Owner/director links are established only on an established entity (see `_entity_checks`); the
    registered entity's own row agrees with a Gemini fact of the same label naming the same entity.
    `pdf=True`: the letterhead issuer (name and registry number) is established only when Gemini gives
    the same name and number.
    `reading`: all of Gemini's facts, also those whose quote spans columns of the layout text and so
    is not kept; the names Gemini wrote there confirm the issuer and the entity (never added as facts).
    A pure function: the same parser facts and the same Gemini facts always give the same result."""
    warnings: list[str] = []
    written = reading if reading is not None else llm_facts
    llm_people = [f for f in llm_facts if names_person(f)]
    matched: set[int] = set()
    result: list[Fact] = []
    for fact in parser_facts:
        if names_person(fact):
            partner = next((i for i, other in enumerate(llm_people) if i not in matched and _agree(fact, other)), None)
            if partner is not None:
                matched.add(partner)
                result.append(fact.model_copy(update={"needs_review": False}))
            elif _is_entity_row(fact) and _squash(fact.subject_name or "") in _names_written(written, ENTITY_LABEL):
                result.append(fact.model_copy(update={"needs_review": False}))  # Gemini: "ENTITY" = the same name
            else:
                warnings.append(f"review: the parser read {fact.kind} {fact.subject_name!r} at {fact.locator}; "
                                "Gemini did not confirm it")
                result.append(fact.model_copy(update={"needs_review": True}))
        elif pdf and fact.kind == "issuer" and fact.source == "parser":
            confirmed = _issuer_confirmed(fact, written) and not fact.needs_review
            if not confirmed:
                warnings.append(f"review: Gemini did not give the issuer {fact.subject_name!r} "
                                f"with registry number {fact.value!r}")
            result.append(fact.model_copy(update={"needs_review": not confirmed}))
        elif fact.needs_review and any(value_key(fact.kind, o.value) == value_key(fact.kind, fact.value) and fact.value
                                       and (o.kind == fact.kind or fact.kind != "amount") for o in llm_facts):
            result.append(fact.model_copy(update={"needs_review": False}))
        else:
            result.append(fact)
    for index, fact in enumerate(llm_people):
        if index not in matched:
            warnings.append(f"review: Gemini read {fact.kind} {fact.subject_name!r}; the parser did not")
            result.append(fact.model_copy(update={"needs_review": True}))
    result = _entity_checks(result, written, warnings, _squash(text) if text is not None else None)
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
    org = signatory_for(item.label) if kind == "party" else None
    if kind in ACTOR_KINDS:
        builder.add(kind, item.label, item.subject_name or "", locator, item.quote, counterparty=item.counterparty,
                    value=value, date=date[:10] if date else None, source="llm", unverified=unverified,
                    details={SIGNATORY_KEY: org} if org else None)
    else:
        builder.add(kind, item.label, value or "", locator, item.quote, counterparty=item.counterparty,
                    value=value, date=date[:10] if date else None, source="llm", unverified=unverified)
