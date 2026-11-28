"""Facts from a parsed document: the generic builder shared by every format, and person resolution.

Person resolution never guesses: `Name (p-x)` resolves by the written ID; a bare name only by an exact
match (case/whitespace-normalised) on the staff list; otherwise `person_id` stays None and the name
is kept in `subject_name`.
"""

import re
from pathlib import Path
from typing import Protocol

from auditclue.facts import ACTOR_KINDS, FACT_KINDS, Fact
from auditclue.models import Document
from auditclue.reader_common import (
    ID_LIKE,
    PRIMARY_ID_LABEL,
    PRIMARY_NAME_LABELS,
    Message,
    Pair,
    Parsed,
    clean,
    column_kind,
    is_empty,
    label_kind,
    norm_label,
    normalise_date,
    normalise_value,
)

PERSON_REF = re.compile(r"^(?P<name>.*?)\s*\((?P<id>[^()]+)\)$")
PERSON_ID = re.compile(r"^p-\d+$")
ACCOUNT_KINDS = ("bank_account", "payee_account")
ACCOUNT_LIKE = re.compile(r"^(?=\S*\d)\S+$")  # one token with a digit: ACCT-1, an IBAN
PERSON_MENTION = re.compile(r"([A-Z][\w'.-]*(?: [A-Z][\w'.-]*)+) \((p-\d+)\)")


class PersonLike(Protocol):
    person_id: str
    name: str


class PeopleLike(Protocol):
    def by_id(self, person_id: str) -> PersonLike | None: ...

    def by_name(self, name: str) -> PersonLike | None: ...


class PersonResolver:
    """`resolve(text) -> (name, person_id | None, "id" | "name" | None)`. Never guesses."""

    def __init__(self, people: PeopleLike | None):
        self.people = people

    def __call__(self, text: str) -> tuple[str, str | None, str | None]:
        value = clean(text)
        match = PERSON_REF.match(value)
        if match and PERSON_ID.match(match.group("id").strip()):
            return clean(match.group("name")), match.group("id").strip(), "id"
        if self.people is not None and value:
            person = self.people.by_name(value)
            if person is not None and clean(person.name).casefold() == value.casefold():
                return clean(person.name), person.person_id, "name"
        return value, None, None


# --- facts from the parsed structure --------------------------------------------------------


def doc_kind(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("-", 1)[0] if "-" in stem else stem


def _filename_subject(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("-", 1)[1] if "-" in stem else stem


class _Builder:
    def __init__(self, doc: Document, parsed: Parsed, resolve: PersonResolver):
        self.doc, self.parsed, self.resolve = doc, parsed, resolve
        self.kind = doc_kind(doc.filename)
        self.facts: list[Fact] = []
        values = {norm_label(p.label): p.raw for p in parsed.pairs if not is_empty(p.raw)}
        self.entity = values.get("entity")
        primary_id = values.get(PRIMARY_ID_LABEL, "")
        self.primary_id = primary_id if PERSON_ID.match(primary_id) else None
        self.primary_name = next(
            (p.lines[0] for p in parsed.pairs if norm_label(p.label) in PRIMARY_NAME_LABELS and p.lines and
             not is_empty(p.raw)), None) if self.primary_id else None
        title_ids = [token for token in (parsed.title or "").split() if ID_LIKE.match(token)]
        pair_ids = [p.raw for p in parsed.pairs if ID_LIKE.match(p.raw) and norm_label(p.label) != "issuer"]
        self.reference = (title_ids or pair_ids or [_filename_subject(doc.filename)])[-1 if title_ids else 0]

    def add(self, kind: str, label: str | None, text: str, locator: str, quote: str, *, counterparty=None,
            value=None, date=None, details=None, source="parser", primary=True) -> Fact:
        """`primary=False`: do not attribute a non-person fact to the document's employee (used for
        table rows that name their own person, e.g. a household contact's address)."""
        subject = person_id = resolution = None
        if kind in ACTOR_KINDS:
            match = PERSON_REF.match(clean(text))
            if kind in ("employee", "claimed_by") and self.primary_id and not match:
                # the document's own `Person ID` row identifies the employee it is about
                subject, person_id, resolution = clean(text), self.primary_id, "id"
            else:
                subject, person_id, resolution = self.resolve(text)
            if person_id is None and match and not PERSON_ID.match(match.group("id")):
                subject = clean(match.group("name"))  # "Company (supplier-00040)"
                value = value or match.group("id").strip()
        else:
            value = normalise_value(kind, text) if value is None else value
            if self.primary_id and primary:
                subject, person_id, resolution = self.primary_name, self.primary_id, "id"
        if date is None and kind == "date" and value:
            date = value[:10]
        fact = Fact(
            document_id=self.doc.document_id, doc_kind=self.kind, entry_ids=list(self.doc.entry_ids),
            kind=kind if kind in FACT_KINDS else "field", label=label, subject_name=subject or None,
            person_id=person_id, resolution=resolution, counterparty=counterparty or self.reference,
            value=value, date=date, quote=quote, locator=locator, details=details or {}, source=source,
        )
        self.facts.append(fact)
        return fact

    def pair(self, pair: Pair, primary: bool = True) -> None:
        if is_empty(pair.raw):
            return
        kind = label_kind(pair.label, pair.raw)
        if kind in ACCOUNT_KINDS and not ACCOUNT_LIKE.match(pair.raw):
            kind = "field"  # a ledger account name ("PROF FEES 001 ..."), not a bank account
        if kind == "field" and norm_label(pair.label).endswith("address"):
            kind = "address"
        if kind == "field" and norm_label(pair.label) in PRIMARY_NAME_LABELS and self.primary_id:
            kind = "employee"
        text = pair.lines[0] if kind in ACTOR_KINDS else pair.raw
        details = {"Lines": pair.raw} if kind in ACTOR_KINDS and len(pair.lines) > 1 else None
        self.add(kind, pair.label, text, pair.locator, f"{pair.label}: {pair.raw}", details=details,
                 primary=primary)

    def table(self, table) -> None:
        rows = [row for row in table.rows if row and not all(is_empty(cell) for cell in row)]
        single = len(rows) == 1
        for number, row in enumerate(rows, start=1):
            cells = dict(zip(table.headers, row, strict=False))
            details = {h: ("" if is_empty(c) else normalise_value("field", c)) for h, c in cells.items()}
            date = next((normalise_date(c)[:10] for c in row if normalise_date(c)), None)
            quote = " | ".join(row)
            emitted = False
            own_person = any(column_kind(table.title, h)[0] in ACTOR_KINDS for h, c in cells.items()
                             if not is_empty(c))
            for column, cell in cells.items():
                if is_empty(cell):
                    continue
                locator = f'{table.locator} row {number} col "{column}"'
                kind, value_column = column_kind(table.title, column)
                if kind in ACCOUNT_KINDS and not ACCOUNT_LIKE.match(cell):
                    kind = None
                if kind is None:
                    if single:  # a one-row table is a record: its columns read like labelled values
                        self.pair(Pair(column, [cell], locator, table.title), primary=not own_person)
                    continue
                value = None
                if value_column:
                    value = next((details[h] or None for h in cells if norm_label(h) == value_column), None)
                counterparty = self.entity if kind in ("owner_of", "director") else next(
                    (c for h, c in cells.items() if h != column and ID_LIKE.match(c)), None)
                if kind in ACTOR_KINDS:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, value=value, date=date,
                             details=details)
                    emitted = True  # an actor fact carries the whole row in `details`
                else:
                    self.add(kind, column, cell, locator, quote, counterparty=counterparty, details=details,
                             primary=not own_person)
            if not emitted:
                self.add("line", table.title, row[0], f"{table.locator} row {number}", quote, value=details.get(
                    table.headers[0], row[0]) if table.headers else row[0], date=date, details=details)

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
        seen = {fact.person_id for fact in self.facts if fact.person_id}
        for match in PERSON_MENTION.finditer(self.parsed.text):
            if match.group(2) not in seen:
                seen.add(match.group(2))
                self.add("person_mention", None, match.group(0), "text", match.group(0))


def build_facts(doc: Document, parsed: Parsed, resolve: PersonResolver) -> list[Fact]:
    builder = _Builder(doc, parsed, resolve)
    for pair in parsed.pairs:
        builder.pair(pair)
    for table in parsed.tables:
        builder.table(table)
    for message in parsed.messages:
        builder.message(message)
    builder.mentions()
    return builder.facts
