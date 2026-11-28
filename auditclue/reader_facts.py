"""Facts from a parsed document: the generic builder shared by every format, and person resolution.

Person resolution never guesses:
- `Name (p-x)` resolves by the written ID, checked against the staff list (`id`, or `id_unknown` /
  `id_name_mismatch` when the list disagrees; the written ID is kept either way);
- the employee a document is about (its header `Person ID` row) applies only to the first header
  field naming that employee (`Employee`, `Claimant`, `Name`), never to table cells;
- any other bare name resolves only by an exact match (case/whitespace-normalised) on the staff list
  (`name`); otherwise `person_id` stays None and the name is kept in `subject_name`.
Staff-list checks run in `apply_people`, after extraction and again after loading from cache, so a
changed staff list is never hidden by a cache.
"""

import re
from pathlib import Path
from typing import Protocol

from auditclue.facts import ACTOR_KINDS, FACT_KINDS, Fact
from auditclue.models import Document
from auditclue.reader_common import (
    AMOUNT_HINTS,
    ID_LIKE,
    LINE_PARTY_COLUMNS,
    PRIMARY_ID_LABEL,
    PRIMARY_NAME_LABELS,
    ROW_COUNTERPARTY_COLUMN,
    ROW_DATE_COLUMN,
    SIGNATORY_KEY,
    Message,
    Pair,
    Parsed,
    clean,
    column_kind,
    is_empty,
    is_registry_kind,
    label_kind,
    norm_label,
    normalise_amount,
    normalise_date,
    normalise_value,
    signatory_for,
)

PERSON_REF = re.compile(r"^(?P<name>.*?)\s*\((?P<id>[^()]+)\)$")
PERSON_ID = re.compile(r"^p-\d+$")
ACCOUNT_KINDS = ("bank_account", "payee_account")
ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)\S+$")  # one token with a digit: ACCT-1, an IBAN
# A written person ID. The person is detected on the ID alone; the name is the text written before it.
PERSON_MENTION = re.compile(r"\(\s*(p-\d+)\s*\)")
TITLE_REF = re.compile(r"^(?:[A-Za-z]+-[\w.-]*\d[\w.-]*|[A-Za-z]+\d[\w.-]*)$")  # PO-60186, R8034601
REFERENCE_LABEL = re.compile(r"(?:\bno\.?|\bnumber|\breference|\bref\.?)$")
ID_RESOLUTIONS = {"id", "id_unknown", "id_name_mismatch"}


def looks_like_name(text: str) -> bool:
    """2-4 capitalised words of letters (an initial like "B." allowed): "Ann B. Example", "Élodie Martin"."""
    tokens = clean(text).split()
    return 2 <= len(tokens) <= 4 and all(t[:1].isupper() and t.replace(".", "").replace("-", "").replace("'", "")
                                         .isalpha() for t in tokens)
NAME_COLUMNS = {"name", "contact", "employee", "person", "dependant", "dependent", "claimant", "payee"}
NAME_PARTICLES = {"de", "la", "le", "da", "di", "du", "del", "della", "des", "dos", "das", "van", "von", "der", "den",
                  "ter", "ten", "bin", "ibn", "al", "el", "y", "e", "st.", "mc"}
HONORIFICS = {"dr", "mr", "mrs", "ms", "miss", "mx", "prof", "sir", "dame", "rev", "hon", "fr", "sr", "sra"}
SEPARATORS = re.compile(r"^(?:[\s;,/&+]|and\b|und\b|et\b)+", re.IGNORECASE)


class Ref:
    """One written person reference: `name` (the text before the ID; may be empty) and `person_id`."""

    __slots__ = ("name", "person_id", "start", "end")

    def __init__(self, name: str, person_id: str, start: int, end: int):
        self.name, self.person_id, self.start, self.end = name, person_id, start, end

    @property
    def text(self) -> str:
        return f"{self.name} ({self.person_id})".strip()


def _name_before(segment: str) -> str:
    """The name at the end of `segment`: capitalised words (any script) and name particles."""
    tokens = segment.split()
    taken: list[str] = []
    for token in reversed(tokens):
        word = token.strip(",;:")
        if token != word and taken:  # a separator after this word: the name started after it
            break
        if word[:1].isupper() or (taken and word.casefold() in NAME_PARTICLES):
            taken.insert(0, word)
            if token != word:
                break
        else:
            break
    while taken and taken[0].casefold() in NAME_PARTICLES:
        taken.pop(0)
    return " ".join(taken)


def find_refs(text: str) -> list[Ref]:
    refs = []
    previous = 0
    for match in PERSON_MENTION.finditer(text or ""):
        segment = SEPARATORS.sub("", text[previous:match.start()])
        name = _name_before(segment)
        start = text.rfind(name, previous, match.start()) if name else match.start()
        refs.append(Ref(name, match.group(1), max(start, previous), match.end()))
        previous = match.end()
    return refs


def _leftover(text: str, refs: list[Ref]) -> str:
    """The text of `text` outside its references, without separators."""
    pieces, previous = [], 0
    for ref in refs:
        pieces.append(text[previous:ref.start])
        previous = ref.end
    pieces.append(text[previous:])
    return " ".join(SEPARATORS.sub("", piece).strip(" ;,/&") for piece in pieces).strip()


def _plain_name(name: str) -> str:
    words = [w for w in _squash(name).split()]
    while words and words[0].strip(".") in HONORIFICS:
        words.pop(0)
    return " ".join(words)


def same_name(written: str, on_file: str, *, suffix: bool = False) -> bool:
    """Exact after case/whitespace normalisation, ignoring a leading title (Dr., Mrs., ...).
    `suffix=True` (free-text mentions): the written text may carry words before the name."""
    a, b = _plain_name(written), _plain_name(on_file)
    return a == b or (suffix and a.endswith(" " + b))


def _squash(text: str) -> str:
    return " ".join((text or "").split()).casefold()


class PersonLike(Protocol):
    person_id: str
    name: str


class PeopleLike(Protocol):
    def by_id(self, person_id: str) -> PersonLike | None: ...

    def by_name(self, name: str) -> PersonLike | None: ...


class PersonResolver:
    """`resolve(text) -> (name, person_id | None, resolution)`. Never guesses (see module doc)."""

    def __init__(self, people: PeopleLike | None):
        self.people = people

    def __call__(self, text: str) -> tuple[str, str | None, str | None]:
        value = clean(text)
        refs = find_refs(value)
        if len(refs) > 1 or (refs and _leftover(value, refs)):
            return value, None, None  # several people, or other words beside a written ID: never pick one
        if refs:
            return self.check_id(refs[0].name, refs[0].person_id)
        return self.by_name(value)

    def check_id(self, name: str, person_id: str, *, suffix: bool = False) -> tuple[str, str, str]:
        if self.people is None:
            return name, person_id, "id"
        person = self.people.by_id(person_id)
        if person is None:
            return name, person_id, "id_unknown"
        if name and not same_name(name, person.name, suffix=suffix):
            return name, person_id, "id_name_mismatch"
        return name, person_id, "id"

    def by_name(self, value: str) -> tuple[str, str | None, str | None]:
        if self.people is not None and value:
            person = self.people.by_name(value)
            if person is not None and _squash(person.name) == _squash(value):
                return clean(person.name), person.person_id, "name"
        return value, None, None


def apply_people(facts: list[Fact], people: PeopleLike | None) -> list[Fact]:
    """Staff-list checks: confirm written IDs, resolve bare actor names by exact name. Idempotent."""
    resolver = PersonResolver(people)
    result = []
    for fact in facts:
        update: dict = {}
        if fact.person_id and fact.resolution in ID_RESOLUTIONS:
            _, _, resolution = resolver.check_id(fact.subject_name or "", fact.person_id,
                                                 suffix=fact.kind == "person_mention")
            update = {"resolution": resolution}
        elif fact.kind in ACTOR_KINDS and fact.subject_name and fact.resolution in (None, "name"):
            name, person_id, resolution = resolver.by_name(fact.subject_name)
            update = {"subject_name": name, "person_id": person_id, "resolution": resolution}
        changed = {k: v for k, v in update.items() if getattr(fact, k) != v}
        result.append(fact.model_copy(update=changed) if changed else fact)
    return result


# --- facts from the parsed structure --------------------------------------------------------


def doc_kind(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("-", 1)[0] if "-" in stem else stem


def _filename_subject(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("-", 1)[1] if "-" in stem else stem


def _row_date(headers: list[str], row: list[str], kind: str | None) -> str | None:
    wanted = ROW_DATE_COLUMN.get(kind or "")
    if wanted:
        for header, cell in zip(headers, row, strict=False):
            if norm_label(header) == wanted and normalise_date(cell):
                return normalise_date(cell)[:10]
    dates = [normalise_date(cell) for cell in row]
    stamp = next((d for d in dates if d and "T" in d), None)
    first = stamp or next((d for d in dates if d), None)
    return first[:10] if first else None


class _Builder:
    def __init__(self, doc: Document, parsed: Parsed, resolve: PersonResolver | None = None):
        self.doc, self.parsed = doc, parsed
        self.resolve = PersonResolver(None)  # staff-list checks happen later, in apply_people
        self.kind = doc_kind(doc.filename)
        self.facts: list[Fact] = []
        self.warnings: list[str] = []
        self.unsure = False
        self.reviewing = False  # facts added now come from a spot the parser was unsure about
        values = {norm_label(p.label): p.raw for p in parsed.pairs if not is_empty(p.raw)}
        self.entity = values.get("entity")
        # every entity row, with its (page, line) when the format has lines: owner/director rows attach to
        # the nearest entity row above their table (see `entity_for`)
        self.entities = [(_position(p.locator), p.raw) for p in parsed.pairs
                         if norm_label(p.label) == "entity" and not is_empty(p.raw)]
        primary_id = values.get(PRIMARY_ID_LABEL, "")
        self.primary_id = primary_id if PERSON_ID.match(primary_id) else None
        self.primary_pair = next(
            (p for p in parsed.pairs if norm_label(p.label) in PRIMARY_NAME_LABELS and p.lines
             and not is_empty(p.raw) and not PERSON_REF.match(p.lines[0])), None) if self.primary_id else None
        self.primary_name = self.primary_pair.lines[0] if self.primary_pair else None
        self.reference = self._reference(doc, parsed)

    @staticmethod
    def _reference(doc: Document, parsed: Parsed) -> str:
        title_ids = [token for token in (parsed.title or "").split() if TITLE_REF.match(token)]
        if title_ids:
            return title_ids[-1]
        for pair in parsed.pairs:
            label = norm_label(pair.label)
            if REFERENCE_LABEL.search(label) and label not in ("employee number",) and re.search(r"\d", pair.raw) \
                    and " " not in pair.raw.strip():
                return pair.raw.strip()
        pair_ids = [p.raw for p in parsed.pairs if ID_LIKE.match(p.raw) and norm_label(p.label) != "issuer"]
        return pair_ids[0] if pair_ids else _filename_subject(doc.filename)

    def warn(self, message: str, unsure: bool = False) -> None:
        self.warnings.append(message)
        self.unsure = self.unsure or unsure

    def add(self, kind: str, label: str | None, text: str, locator: str, quote: str, *, counterparty=None,
            value=None, date=None, details=None, source="parser", primary=True, primary_name=False,
            unverified=False, needs_review=False) -> Fact | None:
        """Add one fact. `primary=False`: do not attribute a non-person fact to the document's employee.
        `primary_name=True`: this is the header field naming the employee the document is about."""
        text = text or ""
        refs = find_refs(text)
        whole_ref = len(refs) == 1 and not _leftover(text, refs)
        if refs and not whole_ref and kind != "person_mention":
            if kind in ACTOR_KINDS and re.search(r"\b[A-Z][a-z]+\b", _leftover(text, refs)):
                self.warn(f"{locator}: a name without an ID next to written IDs in {clean(text)!r}", unsure=True)
                needs_review = True
            if kind in ACTOR_KINDS or len(refs) > 1:
                last = None
                for number, ref in enumerate(refs, start=1):
                    last = self.add(kind, label, ref.text, f"{locator} person {number}" if len(refs) > 1
                                    else locator, quote, counterparty=counterparty, value=value, date=date,
                                    details=details, source=source, unverified=unverified,
                                    needs_review=needs_review)
                return last
        subject = person_id = resolution = None
        if kind in ACTOR_KINDS:
            match = PERSON_REF.match(clean(text))
            if primary_name and self.primary_id and not match:
                # the header field naming the employee the document is about takes its `Person ID` row
                subject, person_id, resolution = clean(text), self.primary_id, "id"
            else:
                subject, person_id, resolution = self.resolve(text)
            if person_id is None and match and not PERSON_ID.match(match.group("id").strip()):
                subject = clean(match.group("name"))  # "Company (supplier-00040)"
                value = value or match.group("id").strip()
        else:
            value = normalise_value(kind, text) if value is None else value
            if refs:  # a value naming a person "(p-x)" carries that person, whatever its label
                subject, person_id, resolution = self.resolve.check_id(refs[0].name, refs[0].person_id)
            elif self.primary_id and primary and not looks_like_name(text):
                # (a value shaped like someone's name is that person's, not the document's employee's)
                subject, person_id, resolution = self.primary_name, self.primary_id, "id"
        if date is None and kind == "date" and value:
            date = value[:10]
        fact = Fact(
            document_id=self.doc.document_id, doc_kind=self.kind, entry_ids=list(self.doc.entry_ids),
            kind=kind if kind in FACT_KINDS else "field", label=label, subject_name=subject or None,
            person_id=person_id, resolution=resolution, counterparty=counterparty or self.reference,
            value=value, date=date, quote=quote, locator=locator, details=details or {}, source=source,
            unverified_quote=unverified, needs_review=needs_review,
        )
        if self.reviewing:
            fact.needs_review = True
        self.facts.append(fact)
        return fact

    def pair(self, pair: Pair, primary: bool = True, header: bool = True) -> None:
        """`header=False`: the pair is a cell of a one-row table, not a header field."""
        if is_empty(pair.raw):
            return
        kind = label_kind(pair.label, pair.raw)
        if kind in ACCOUNT_KINDS and not ACCOUNT_LIKE.match(pair.raw):
            kind = "field"  # a ledger account name ("PROF FEES 001 ..."), not a bank account
        if kind == "field" and norm_label(pair.label).endswith("address"):
            kind = "address"
        is_primary = header and pair is self.primary_pair
        if kind == "field" and is_primary:
            kind = "employee"
        text = pair.lines[0] if kind in ACTOR_KINDS and len(pair.lines) > 1 and not any(
            PERSON_MENTION.search(line) for line in pair.lines[1:]) else pair.raw
        details = {"Lines": pair.raw} if kind in ACTOR_KINDS and len(pair.lines) > 1 else None
        if kind == "party" and (org := signatory_for(pair.label)):
            details = {**(details or {}), SIGNATORY_KEY: org}
        reviewing, self.reviewing = self.reviewing, self.reviewing or pair.uncertain
        self.add(kind, pair.label, text, pair.locator, f"{pair.label}: {pair.raw}", details=details,
                 primary=primary, primary_name=is_primary)
        self.reviewing = reviewing

    def entity_for(self, table) -> tuple[str | None, bool]:
        """(entity, unclear) for an owner/director table: the one entity of the document, or the nearest
        entity row above the table. With several entities and no entity row above it, it is unclear."""
        names = list(dict.fromkeys(name for _, name in self.entities))
        if len(names) <= 1:
            return (names[0] if names else None), False
        above = [(position, name) for position, name in self.entities
                 if position is not None and table.position is not None and position < table.position]
        if above:
            return max(above)[1], False
        self.warn(f"{table.locator}: owner/director rows with several entities in the document "
                  f"({', '.join(repr(n) for n in names)}) and none above the table", unsure=True)
        return None, True

    def table(self, table) -> None:
        rows = [(index, row) for index, row in enumerate(table.rows) if row and not all(is_empty(c) for c in row)]
        single = len(rows) == 1
        party_column = next((h for h in table.headers if norm_label(h) in LINE_PARTY_COLUMNS), None)
        first_header = table.headers[0] if table.headers else None
        registry = is_registry_kind(self.kind)
        entity: str | None = None
        unclear = False
        if any(column_kind(table.title, h, headers=table.headers, registry=registry)[0] in ("owner_of", "director")
               for h in table.headers):
            entity, unclear = self.entity_for(table)
        for number, (index, row) in enumerate(rows, start=1):
            self.reviewing = index in table.uncertain_rows
            cells = dict(zip(table.headers, row, strict=False))
            details = {h: ("" if is_empty(c) else normalise_value("field", c)) for h, c in cells.items()}
            quote = " | ".join(row)
            row_key = row[0] if row and ID_LIKE.match(row[0]) else None
            emitted = False
            # a row that names its own person is not attributed to the employee the document is about
            own_person = any((column_kind(table.title, h, headers=table.headers, registry=registry)[0] in ACTOR_KINDS or PERSON_MENTION.search(c)
                              or norm_label(h) in NAME_COLUMNS or norm_label(h).endswith(" name"))
                             for h, c in cells.items() if not is_empty(c))
            for column, cell in cells.items():
                if is_empty(cell):
                    continue
                locator = f'{table.locator} row {number} col "{column}"'
                kind, value_column = column_kind(table.title, column, headers=table.headers, registry=registry)
                if kind in ACCOUNT_KINDS and not ACCOUNT_LIKE.match(cell):
                    kind = None
                if kind is None:
                    if PERSON_MENTION.search(cell):  # a person under a column the reader does not know
                        self.add("field", column, cell, locator, quote, counterparty=row_key if column !=
                                 first_header else None, date=_row_date(table.headers, row, None), details=details)
                        emitted = True
                    elif single:  # a one-row table is a record: its columns read like labelled values
                        self.pair(Pair(column, [cell], locator, table.title), primary=not own_person, header=False)
                    if party_column and column != party_column and not is_empty(cells.get(party_column, "")) \
                            and any(h in norm_label(column) for h in AMOUNT_HINTS) and normalise_amount(cell):
                        self.add("amount", column, cell, locator, quote, counterparty=cells[party_column],
                                 date=_row_date(table.headers, row, None), details=details, primary=not own_person)
                    continue
                value = None
                if value_column:
                    value = next((details[h] or None for h in cells if norm_label(h) == value_column), None)
                if kind in ("owner_of", "director"):
                    counterparty = entity
                elif kind in ROW_COUNTERPARTY_COLUMN:
                    counterparty = next((c for h, c in cells.items() if norm_label(h) == ROW_COUNTERPARTY_COLUMN[kind]
                                         and not is_empty(c)), None) or (row_key if column != first_header else None)
                else:
                    counterparty = row_key if column != first_header else None
                if kind in ACTOR_KINDS:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, value=value,
                             date=_row_date(table.headers, row, kind), details=details,
                             needs_review=unclear and kind in ("owner_of", "director"))
                    emitted = True  # an actor fact carries the whole row in `details`
                else:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, details=details,
                             primary=not own_person)
            if not emitted:
                self.add("line", table.title or first_header, row[0], f"{table.locator} row {number}", quote,
                         value=details.get(first_header, row[0]) if first_header else row[0],
                         date=_row_date(table.headers, row, None), details=details, primary=not own_person)
        self.reviewing = False

    def message(self, message: Message) -> None:
        at = normalise_date(message.at) or message.at
        details = {"Subject": message.subject, "At": at, "From": message.sender, "To": message.to}
        quote = message.body or message.subject
        date = at[:10] if normalise_date(message.at) else None
        locator = f"msg {message.index}"
        if message.sender:
            self.add("sent_message", "From", message.sender, locator, quote, counterparty=message.to or None,
                     value=message.subject, date=date, details=details)
        if message.to:
            self.add("received_message", "To", message.to, locator, quote, counterparty=message.sender or None,
                     value=message.subject, date=date, details=details)

    def mentions(self) -> None:
        """A written person ID `(p-x)` that occurs more often than the facts above cover becomes a
        `person_mention` (counted per ID, so a label glued before the name cannot hide it)."""
        covered: dict[str, set[str]] = {}
        for fact in self.facts:
            base = re.sub(r" person \d+$", "", fact.locator)
            texts = [fact.quote or "", fact.counterparty or "", fact.value or "", *fact.details.values()]
            for text in texts:
                for ref in find_refs(text):
                    covered.setdefault(ref.person_id, set()).add(base)
        found: dict[str, list[Ref]] = {}
        for ref in find_refs(self.parsed.text):
            found.setdefault(ref.person_id, []).append(ref)
        for person_id, refs in found.items():
            for number in range(len(covered.get(person_id, ())), len(refs)):
                self.add("person_mention", None, refs[number].text, f"text {person_id} #{number + 1}",
                         refs[number].text)


def _position(locator: str) -> tuple[int, int] | None:
    match = re.match(r"page (\d+) line (\d+)", locator or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _demote_unknown_signatories(builder: "_Builder") -> None:
    """A signatory needs an organisation that is also a party of the document (a party, the issuer or
    the entity): "Signed for Warehouse" with no party "Warehouse" is a plain field, not a signatory."""
    parties = {_squash(f.subject_name or "") for f in builder.facts
               if f.kind in ("party", "issuer") and f.subject_name and not f.details.get(SIGNATORY_KEY)}
    parties |= {_squash(name) for _, name in builder.entities}
    facts = []
    for fact in builder.facts:
        org = fact.details.get(SIGNATORY_KEY) if fact.kind == "party" else None
        if org and _squash(org) not in parties:
            data = fact.model_dump()
            data.update(fact_id="", kind="field", subject_name=None, person_id=None, resolution=None,
                        value=fact.subject_name, counterparty=builder.reference,
                        details={k: v for k, v in fact.details.items() if k != SIGNATORY_KEY})
            fact = Fact(**data)
        facts.append(fact)
    builder.facts = facts


def build(doc: Document, parsed: Parsed) -> _Builder:
    builder = _Builder(doc, parsed)
    for pair in parsed.pairs:
        builder.pair(pair)
    for table in parsed.tables:
        builder.table(table)
    for message in parsed.messages:
        builder.message(message)
    builder.mentions()
    _demote_unknown_signatories(builder)
    return builder


def build_facts(doc: Document, parsed: Parsed, resolve: PersonResolver | None = None) -> list[Fact]:
    """Facts with written-ID resolution only; staff-list checks are `apply_people`'s job."""
    facts = build(doc, parsed).facts
    return apply_people(facts, resolve.people) if resolve is not None else facts
