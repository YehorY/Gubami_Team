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
    Message,
    Pair,
    Parsed,
    clean,
    column_kind,
    is_empty,
    label_kind,
    norm_label,
    normalise_amount,
    normalise_date,
    normalise_value,
)

PERSON_REF = re.compile(r"^(?P<name>.*?)\s*\((?P<id>[^()]+)\)$")
PERSON_ID = re.compile(r"^p-\d+$")
ACCOUNT_KINDS = ("bank_account", "payee_account")
ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)\S+$")  # one token with a digit: ACCT-1, an IBAN
PERSON_MENTION = re.compile(r"([A-Z][\w'.-]*(?: [A-Z][\w'.-]*)+) \((p-\d+)\)")
TITLE_REF = re.compile(r"^(?:[A-Za-z]+-[\w.-]*\d[\w.-]*|[A-Za-z]+\d[\w.-]*)$")  # PO-60186, R8034601
REFERENCE_LABEL = re.compile(r"(?:\bno\.?|\bnumber|\breference|\bref\.?)$")
ID_RESOLUTIONS = {"id", "id_unknown", "id_name_mismatch"}
NAME_COLUMNS = {"name", "contact", "employee", "person", "dependant", "dependent", "claimant", "payee"}


class PersonLike(Protocol):
    person_id: str
    name: str


class PeopleLike(Protocol):
    def by_id(self, person_id: str) -> PersonLike | None: ...

    def by_name(self, name: str) -> PersonLike | None: ...


def _squash(text: str) -> str:
    return " ".join((text or "").split()).casefold()


class PersonResolver:
    """`resolve(text) -> (name, person_id | None, resolution)`. Never guesses (see module doc)."""

    def __init__(self, people: PeopleLike | None):
        self.people = people

    def __call__(self, text: str) -> tuple[str, str | None, str | None]:
        value = clean(text)
        if len(PERSON_MENTION.findall(value)) > 1 or (PERSON_MENTION.search(value) and not PERSON_REF.match(value)):
            return value, None, None  # several people, or a name beside a written ID: never pick one
        match = PERSON_REF.match(value)
        if match and PERSON_ID.match(match.group("id").strip()):
            return self.check_id(clean(match.group("name")), match.group("id").strip())
        return self.by_name(value)

    def check_id(self, name: str, person_id: str) -> tuple[str, str, str]:
        if self.people is None:
            return name, person_id, "id"
        person = self.people.by_id(person_id)
        if person is None:
            return name, person_id, "id_unknown"
        if name and _squash(person.name) != _squash(name):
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
            _, _, resolution = resolver.check_id(fact.subject_name or "", fact.person_id)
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
        values = {norm_label(p.label): p.raw for p in parsed.pairs if not is_empty(p.raw)}
        self.entity = values.get("entity")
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
            unverified=False) -> Fact | None:
        """Add one fact. `primary=False`: do not attribute a non-person fact to the document's employee.
        `primary_name=True`: this is the header field naming the employee the document is about."""
        text = text or ""
        refs = list(PERSON_MENTION.finditer(text))
        whole_ref = len(refs) == 1 and clean(text) == clean(refs[0].group(0))
        if refs and not whole_ref and kind != "person_mention":
            leftover = re.sub(r"[;,/&]|\band\b", " ", PERSON_MENTION.sub(" ", text))
            if kind in ACTOR_KINDS and re.search(r"\b[A-Z][a-z]+\b", leftover):
                self.warn(f"{locator}: a name without an ID next to written IDs in {clean(text)!r}", unsure=True)
            if kind in ACTOR_KINDS or len(refs) > 1:
                last = None
                for number, ref in enumerate(refs, start=1):
                    last = self.add(kind, label, ref.group(0), f"{locator} person {number}" if len(refs) > 1
                                    else locator, quote, counterparty=counterparty, value=value, date=date,
                                    details=details, source=source, unverified=unverified)
                return last
        subject = person_id = resolution = None
        if kind in ACTOR_KINDS:
            match = PERSON_REF.match(clean(text))
            if primary_name and self.primary_id and not match:
                # the header field naming the employee the document is about takes its `Person ID` row
                subject, person_id, resolution = clean(text), self.primary_id, "id"
            else:
                subject, person_id, resolution = self.resolve(text)
            if person_id is None and match and not PERSON_ID.match(match.group("id")):
                subject = clean(match.group("name"))  # "Company (supplier-00040)"
                value = value or match.group("id").strip()
        else:
            value = normalise_value(kind, text) if value is None else value
            if refs:  # a value written "Name (p-x)" names that person, whatever its label
                subject, person_id, resolution = self.resolve(refs[0].group(0))
            elif self.primary_id and primary:
                subject, person_id, resolution = self.primary_name, self.primary_id, "id"
        if date is None and kind == "date" and value:
            date = value[:10]
        fact = Fact(
            document_id=self.doc.document_id, doc_kind=self.kind, entry_ids=list(self.doc.entry_ids),
            kind=kind if kind in FACT_KINDS else "field", label=label, subject_name=subject or None,
            person_id=person_id, resolution=resolution, counterparty=counterparty or self.reference,
            value=value, date=date, quote=quote, locator=locator, details=details or {}, source=source,
            unverified_quote=unverified,
        )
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
        self.add(kind, pair.label, text, pair.locator, f"{pair.label}: {pair.raw}", details=details,
                 primary=primary, primary_name=is_primary)

    def table(self, table) -> None:
        rows = [row for row in table.rows if row and not all(is_empty(cell) for cell in row)]
        single = len(rows) == 1
        party_column = next((h for h in table.headers if norm_label(h) in LINE_PARTY_COLUMNS), None)
        first_header = table.headers[0] if table.headers else None
        for number, row in enumerate(rows, start=1):
            cells = dict(zip(table.headers, row, strict=False))
            details = {h: ("" if is_empty(c) else normalise_value("field", c)) for h, c in cells.items()}
            quote = " | ".join(row)
            row_key = row[0] if row and ID_LIKE.match(row[0]) else None
            emitted = False
            # a row that names its own person is not attributed to the employee the document is about
            own_person = any((column_kind(table.title, h)[0] in ACTOR_KINDS or PERSON_MENTION.search(c)
                              or norm_label(h) in NAME_COLUMNS or norm_label(h).endswith(" name"))
                             for h, c in cells.items() if not is_empty(c))
            for column, cell in cells.items():
                if is_empty(cell):
                    continue
                locator = f'{table.locator} row {number} col "{column}"'
                kind, value_column = column_kind(table.title, column)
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
                    counterparty = self.entity
                elif kind in ROW_COUNTERPARTY_COLUMN:
                    counterparty = next((c for h, c in cells.items() if norm_label(h) == ROW_COUNTERPARTY_COLUMN[kind]
                                         and not is_empty(c)), None) or (row_key if column != first_header else None)
                else:
                    counterparty = row_key if column != first_header else None
                if kind in ACTOR_KINDS:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, value=value,
                             date=_row_date(table.headers, row, kind), details=details)
                    emitted = True  # an actor fact carries the whole row in `details`
                else:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, details=details,
                             primary=not own_person)
            if not emitted:
                self.add("line", table.title or first_header, row[0], f"{table.locator} row {number}", quote,
                         value=details.get(first_header, row[0]) if first_header else row[0],
                         date=_row_date(table.headers, row, None), details=details, primary=not own_person)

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
                for match in PERSON_MENTION.finditer(text):
                    covered.setdefault(match.group(2), set()).add(base)
        found: dict[str, list[str]] = {}
        for match in PERSON_MENTION.finditer(self.parsed.text):
            found.setdefault(match.group(2), []).append(match.group(0))
        for person_id, mentions in found.items():
            for number in range(len(covered.get(person_id, ())), len(mentions)):
                self.add("person_mention", None, mentions[number], f"text {person_id} #{number + 1}",
                         mentions[number])


def build(doc: Document, parsed: Parsed) -> _Builder:
    builder = _Builder(doc, parsed)
    for pair in parsed.pairs:
        builder.pair(pair)
    for table in parsed.tables:
        builder.table(table)
    for message in parsed.messages:
        builder.message(message)
    builder.mentions()
    return builder


def build_facts(doc: Document, parsed: Parsed, resolve: PersonResolver | None = None) -> list[Fact]:
    """Facts with written-ID resolution only; staff-list checks are `apply_people`'s job."""
    facts = build(doc, parsed).facts
    return apply_people(facts, resolve.people) if resolve is not None else facts
