"""The people graph: staff, their disclosed interests, delegations and approval limits.

Built from the record tables `staff`, `disclosures`, `delegations` and `authority_matrix`.
Any of them may be missing; the graph is then simply emptier. Lookups never guess: a name
matches only after whitespace/case normalisation, and a "Name (id)" reference resolves by id.
"""

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from chdb import session as chs

from auditclue.models import Person

REF = re.compile(r"^\s*(?P<name>.*?)\s*\((?P<id>[^()]+)\)\s*$")
UNLIMITED = {"unlimited", "no limit", "none (unlimited)"}


def normalise(text: str) -> str:
    """Casefold and collapse whitespace."""
    return " ".join(text.split()).casefold()


def ref_id(ref: str) -> str | None:
    """The id inside a "Name (id)" reference, or None."""
    match = REF.match(ref or "")
    return match.group("id").strip() if match else None


def table_columns(db: chs.Session) -> dict[str, set[str]]:
    """Map table name -> column names for the current database."""
    rows = db.query(
        "SELECT table, name FROM system.columns WHERE database = currentDatabase()", "JSONEachRow"
    ).data()
    columns: dict[str, set[str]] = {}
    for line in rows.splitlines():
        row = json.loads(line)
        columns.setdefault(row["table"], set()).add(row["name"])
    return columns


FILE_ORDER = (" ORDER BY _part, _part_offset"  # the order the rows were loaded in (the record file's order)
              " SETTINGS query_plan_optimize_lazy_materialization = 0")  # avoids a chDB lazy-column bug


def file_order(db: chs.Session, sql: str, fmt: str = "JSONEachRow") -> str:
    """The result of `sql` (a plain SELECT ... FROM one record table) in the record file's row order, explicitly:
    MergeTree tables (as ingested) by part and offset; a table without those columns (Memory, in tests) reads in
    insertion order already, so `sql` runs as it is."""
    try:
        return db.query(sql + FILE_ORDER, fmt).data()
    except Exception:  # noqa: BLE001 - no _part/_part_offset: an engine that reads in insertion order
        return db.query(sql, fmt).data()


def _rows(db: chs.Session, table: str, columns: dict[str, set[str]]) -> list[dict[str, str]]:
    if table not in columns:
        return []
    data = file_order(db, f"SELECT * FROM `{table}`")
    return [json.loads(line) for line in data.splitlines()]


def _parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip())
    except (ValueError, AttributeError):
        return None


def parse_limit(text: str) -> Decimal | None:
    """'250000.00' -> Decimal, 'Unlimited' -> Infinity, anything else -> None."""
    cleaned = (text or "").replace(",", "").replace("$", "").strip()
    if cleaned.casefold() in UNLIMITED:
        return Decimal("Infinity")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value >= 0 else None


class PeopleGraph:
    def __init__(self, persons: list[Person], disclosures: list[dict], delegations: list[dict],
                 authority: list[dict]):
        self._by_id = {p.person_id: p for p in persons}
        self._by_name: dict[str, list[Person]] = {}
        for person in persons:
            self._by_name.setdefault(normalise(person.name), []).append(person)
        self.disclosures = disclosures
        self.delegations = delegations
        self._limits: dict[str, Decimal | None] = {}
        for row in authority:
            title = normalise(row.get("title", ""))
            if title:
                self._limits[title] = parse_limit(row.get("approval_limit", ""))

    @classmethod
    def load(cls, db: chs.Session) -> "PeopleGraph":
        columns = table_columns(db)
        persons = [
            Person(
                person_id=row.get("person_id", "").strip(),
                employee_no=row.get("employee_no", ""),
                name=row.get("name", ""),
                title=row.get("title", ""),
                department=row.get("department", ""),
                manager_id=row.get("manager", "").strip(),
            )
            for row in _rows(db, "staff", columns)
            if row.get("person_id", "").strip()
        ]
        return cls(persons, _rows(db, "disclosures", columns), _rows(db, "delegations", columns),
                   _rows(db, "authority_matrix", columns))

    def persons(self) -> list[Person]:
        return list(self._by_id.values())

    def by_id(self, person_id: str) -> Person | None:
        return self._by_id.get((person_id or "").strip())

    def by_name(self, name: str) -> Person | None:
        """Exact match after whitespace/case normalisation; None if unknown or ambiguous."""
        found = self._by_name.get(normalise(name or ""), [])
        return found[0] if len(found) == 1 else None

    def parse_ref(self, ref: str) -> Person | None:
        """Resolve "Ann B. Example (p-00001)" by its id; None if there is no known id."""
        person_id = ref_id(ref)
        return self.by_id(person_id) if person_id else None

    def disclosures_of(self, person_id: str) -> list[dict]:
        return [row for row in self.disclosures if ref_id(row.get("employee", "")) == person_id]

    def disclosures_on_supplier(self, supplier_id: str, supplier_name: str = "") -> list[dict]:
        """Disclosures naming this supplier by id (or, when the id column is blank, by exact name)."""
        name = normalise(supplier_name)
        return [
            row for row in self.disclosures
            if (row.get("supplier_id", "").strip() == supplier_id)
            or (name and not row.get("supplier_id", "").strip() and normalise(row.get("supplier", "")) == name)
        ]

    def delegations_to(self, person_id: str, on: date) -> list[dict]:
        """Delegations to this person valid on the given day (both ends inclusive)."""
        result = []
        for row in self.delegations:
            if ref_id(row.get("to", "")) != person_id:
                continue
            start, end = _parse_date(row.get("valid_from", "")), _parse_date(row.get("valid_to", ""))
            if (start is None or start <= on) and (end is None or on <= end):
                result.append(row)
        return result

    def delegations_mentioning(self, *needles: str) -> list[dict]:
        """Delegations whose scope mentions any of the given texts (e.g. a supplier id or name)."""
        wanted = [normalise(n) for n in needles if n and n.strip()]
        return [row for row in self.delegations if any(w in normalise(row.get("scope", "")) for w in wanted)]

    def approval_limit(self, title: str) -> Decimal | None:
        """The authority-matrix limit for a title: None if unknown, Infinity if unlimited."""
        return self._limits.get(normalise(title or ""))

    def limits(self) -> list[Decimal]:
        """Distinct finite positive approval limits, ascending."""
        return sorted({v for v in self._limits.values() if v is not None and v.is_finite() and v > 0})

    def describe(self, person_id: str) -> str:
        person = self.by_id(person_id)
        if person is None:
            return person_id
        return f"{person_id} {person.name} ({person.title})" if person.title else f"{person_id} {person.name}"
