"""The people graph: staff, their disclosed interests, delegations and approval limits.

Built from the record tables `staff`, `disclosures`, `delegations` and `authority_matrix`.
Any of them may be missing; the graph is then simply emptier. Lookups never guess: a name
matches only after whitespace/case normalisation, and a "Name (id)" reference resolves by id.
The clearing registers are read by `auditclue.registers` (columns by header meaning, dates in any common
form, as ISO); one that is present but unreadable is listed in `register_problems`, never read as empty.
"""

import json
import re
import sys
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from chdb import session as chs

from auditclue.models import Person
from auditclue.registers import access_rights_problem, read_authority, read_delegations, read_disclosures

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


def _register_paths(db: chs.Session, columns: dict[str, set[str]]) -> dict[str, str]:
    """Task 63: register -> its path in the records zip, as the records index lists it (`disclosures` ->
    `disclosures/all.csv`), only for a register table that was loaded; {} when there is no index."""
    out: dict[str, str] = {}
    if "records_index" not in columns:
        return out
    for row in _rows(db, "records_index", columns):
        path, kind = str(row.get("path") or "").strip(), str(row.get("kind") or "").strip()
        if not path or not re.fullmatch(r"[\w./-]+\.\w+", path) or ".." in path:
            continue
        for register in ("disclosures", "delegations", "authority_matrix"):
            if register in columns and (kind == register or path.split("/", 1)[0] == register):
                best = out.get(register)
                key = (not path.endswith("/all.csv"), not path.endswith(".csv"), path)
                if best is None or key < (not best.endswith("/all.csv"), not best.endswith(".csv"), best):
                    out[register] = path
    return out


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
        numbers = [(p.employee_no.strip(), p.person_id) for p in persons if (p.employee_no or "").strip()]
        counts = Counter(n for n, _ in numbers)
        self._by_number = {n: pid for n, pid in numbers if counts[n] == 1}  # an ambiguous number names no one
        for person in persons:
            self._by_name.setdefault(normalise(person.name), []).append(person)
        self.register_problems: dict[str, str] = {}  # register -> why it is present but cannot be read
        self.register_paths: dict[str, str] = {}  # task 63: register -> the records-zip path it was read from
        self.disclosures, problem = read_disclosures(list(disclosures), self._person_of)
        if problem:
            self.register_problems["disclosures"] = problem
        self.delegations, self._windows, problem = read_delegations(list(delegations), self._person_of)
        if problem:
            self.register_problems["delegations"] = problem
        authority, problem = read_authority(list(authority), parse_limit)
        if problem:
            self.register_problems["authority_matrix"] = problem
        self._limits: dict[str, Decimal | None] = {}
        for row in authority:
            title = normalise(row.get("title", ""))
            if title:
                self._limits[title] = parse_limit(row.get("approval_limit", ""))

    @classmethod
    def load(cls, db: chs.Session) -> "PeopleGraph":
        from auditclue.registers import adopt_ledger_order

        adopt_ledger_order(db)  # task 44: register dates follow the ledger's day/month order as ingest detected it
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
        graph = cls(persons, _rows(db, "disclosures", columns), _rows(db, "delegations", columns),
                    _rows(db, "authority_matrix", columns))
        problem = access_rights_problem(columns.get("access_rights"))
        if problem:
            graph.register_problems["access_rights"] = problem
        graph.register_paths = _register_paths(db, columns)
        for register, why in sorted(graph.register_problems.items()):
            print(f"WARNING: the {register} register is present but cannot be read ({why}); it is NOT read as "
                  f"empty: every case it could clear is HELD until someone reads it", file=sys.stderr)
        return graph

    def _person_of(self, value: str) -> str | None:
        """The staff id a register cell names: its "(id)" reference, else an exact staff name, else (task 44) a bare
        staff id or employee number."""
        pid = ref_id(value or "")
        if pid:
            return pid
        bare = (value or "").strip()
        if bare in self._by_id:
            return bare
        if bare and bare in self._by_number:
            return self._by_number[bare]
        person = self.by_name(value or "") if (value or "").strip() else None
        return person.person_id if person else None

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
        """Disclosures naming this supplier by id, or by exact name unless the row names another supplier id (task 44:
        a row with both name and id still matches a supplier known by name only)."""
        name = normalise(supplier_name)
        wanted = (supplier_id or "").strip()

        def other_id(row) -> bool:
            given = row.get("supplier_id", "").strip()
            return bool(given.strip("-") and wanted and given != wanted and re.match(r"^[A-Za-z]+-[\w.-]*\d", wanted))

        return [
            row for row in self.disclosures
            if (wanted and row.get("supplier_id", "").strip() == wanted)
            or (name and not other_id(row) and normalise(row.get("supplier", "")) == name)
        ]

    def delegations_to(self, person_id: str, on: date) -> list[dict]:
        """Delegations to this person valid on the given day (both ends inclusive)."""
        return [self.delegations[index] for index, pid, start, end in self._windows
                if pid == person_id and start <= on <= end]

    def delegation_windows(self) -> dict[str, list[tuple[date, date]]]:
        """Grantee id -> [(from, to)] of the delegations made to them (open ends as date.min / date.max)."""
        out: dict[str, list[tuple[date, date]]] = {}
        for _, pid, start, end in self._windows:
            out.setdefault(pid, []).append((start, end))
        return out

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
