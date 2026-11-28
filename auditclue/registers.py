"""Dates and clearing registers, read one way for every module (task 23).

The clearing registers (delegations, disclosures, authority matrix, access rights) can clear a case, so the gate,
the cross-checks and the lead finders must read them alike, and a register that is present but cannot be read must
never pass for "no delegation" or "no disclosure". Here:

- `to_day` / `parse_date`: a date as ISO, written ("13 Feb 2025", "February 13, 2025") or numeric d/m/y or m/d/y;
  the day/month order of numeric dates is read per file from its own values (a part above 12), else dotted dates
  are day first (no one writes month.day.year), else the ledger's order (ingest reads the ledger month first);
- `read_delegations`, `read_disclosures`, `read_authority`: the register's columns by the meaning of their headers
  (and, for people, by their values), dates as ISO, rows in the file's order; with the problem when the register is
  present but unreadable (unknown columns, unparseable dates, a day/month order the file contradicts).
"""

import re
from collections.abc import Callable
from datetime import date

from auditclue.reader_common import normalise_date

LEDGER_DAY_FIRST = False  # auditclue.ingest reads ledger dates with parseDateTimeBestEffortUS: month first
NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s*$")
ISO_PREFIX = re.compile(r"^\s*\d{4}-\d{2}-\d{2}")
EXTRA_FORMATS = ("%d-%b-%Y", "%d-%B-%Y", "%d %B, %Y", "%d %b, %Y", "%b %d %Y", "%B %d %Y", "%d. %B %Y", "%d. %b %Y",
                 "%Y/%m/%d", "%Y.%m.%d")
EMPTY = {"", "-", "--", "–", "—", "n/a", "na", "none", "null", "nil", "not given", "unknown", "?"}
OPEN_END = EMPTY | {"open", "open-ended", "open ended", "ongoing", "until revoked", "until further notice", "indefinite",
                    "indefinitely", "no end", "no end date", "permanent", "standing", "revoked on notice"}

# delegations: the grantor, the grantee, the window
GRANTOR = re.compile(r"(^|_)(by|from|grantor|delegator|delegating|principal|for|on_behalf\w*|owner)($|_)")
GRANTEE = re.compile(r"(^|_)(to|delegate|delegatee|grantee|deputy|acting|recipient|substitute|proxy|holder)($|_)")
START = re.compile(r"from|start|begin|effective|commenc")
END = re.compile(r"(^|_)(to|end|ends|until|till|expir\w*|through|thru)($|_)")
SCOPE = re.compile(r"scope|purpose|remit|area|authority|description|limit|reason|note|detail")
# disclosures
EMPLOYEE = re.compile(r"employee|staff|person|declar|filer|name|(^|_)by($|_)")
FILED = re.compile(r"filed|filing|date|declared_on|submitted|signed|dated|(^|_)on($|_)")
PARTY = re.compile(r"supplier|vendor|party|company|entity|counterpart|business|organi[sz]ation|firm|customer")
PARTY_ID = re.compile(r"(^|_)(id|no|number|code|ref)($|_)")
NATURE = re.compile(r"nature|interest|type|description|detail|relationship|kind")
ID_VALUE = re.compile(r"^[A-Za-z]+-[\w.-]*\d[\w.-]*$")
# authority matrix
TITLE = re.compile(r"(^|_)(title|position|job|job_title|designation|grade)($|_)")
LIMIT = re.compile(r"limit|threshold|ceiling|max|authority|amount")


# ---------------------------------------------------------------- dates


def day_order(values) -> bool | None:
    """How a file writes numeric d/m/y dates: True day first, False month first, None when its values contradict
    each other (a first part above 12 in one value and a second part above 12 in another)."""
    parts = [m for v in values if (m := NUMERIC_DATE.match(str(v or "")))]
    first = any(int(m.group(1)) > 12 for m in parts)
    second = any(int(m.group(2)) > 12 for m in parts)
    if first and second:
        return None
    if first or second:
        return first
    if any("." in m.group(0) for m in parts):
        return True
    return LEDGER_DAY_FIRST


def parse_date(text, day_first: bool = False) -> date | None:
    """A date written ISO, in words, or numeric with the given day/month order; None when it is none of these."""
    if isinstance(text, date):
        return text
    value = " ".join(str(text or "").split())
    if not value:
        return None
    if ISO_PREFIX.match(value):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    m = NUMERIC_DATE.match(value)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        d, mo = (a, b) if day_first else (b, a)
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    iso = normalise_date(value)
    if iso:
        try:
            return date.fromisoformat(iso[:10])
        except ValueError:
            return None
    from datetime import datetime

    for fmt in EXTRA_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def to_day(text) -> date | None:
    """One date from a document or register cell, alone: ISO first (as every reader writes it), else any form
    `parse_date` reads, with the day/month order its own value shows (see `day_order`)."""
    if isinstance(text, date):
        return text
    if text is None:
        return None
    value = str(text).strip()
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        pass
    order = day_order([value])
    return parse_date(value, LEDGER_DAY_FIRST if order is None else order)


# ---------------------------------------------------------------- registers


def key(header: str) -> str:
    """A header as a lower-case snake word (as ingest names columns)."""
    return re.sub(r"[^0-9a-z]+", "_", str(header).strip().lower()).strip("_")


def _columns(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(c for r in rows for c in r))


def _values(rows: list[dict], col: str) -> list[str]:
    return [str(r.get(col, "") or "").strip() for r in rows if str(r.get(col, "") or "").strip()]


def _share(rows, col, test) -> float:
    vals = [v for v in _values(rows, col) if v.casefold() not in EMPTY]
    return sum(1 for v in vals if test(v)) / len(vals) if vals else 0.0


def _bad_dates(rows, col, day_first, allowed) -> list[str]:
    return [v for v in _values(rows, col) if v.casefold() not in allowed and parse_date(v, day_first) is None]


def _iso(value, day_first) -> str:
    day = parse_date(value, day_first)
    return day.isoformat() if day else ""


def _with_id(value, pid) -> str:
    """The cell as a "Name (id)" reference when it named a staff member by name only."""
    text = str(value or "").strip()
    return text if not pid or pid in text else f"{text} ({pid})"


def _order(rows, cols) -> bool | None:
    return day_order([v for c in cols for v in _values(rows, c)])


def read_delegations(rows: list[dict], person_of: Callable[[str], str | None]
                     ) -> tuple[list[dict], list[tuple[int, str, date, date]], str | None]:
    """(rows as {from, to, valid_from, valid_to, scope, ...other columns} with ISO dates, windows
    [(row index, grantee id, from, to)], problem). The grantee is the person column whose header means "to / delegate /
    deputy / acting"; "by / from / delegator / acting for" is the grantor; with two person columns and one recognised
    role the other has the other role. A blank start or end (or "until revoked") leaves that end open. On a problem
    the rows are returned as they are, with no windows."""
    if not rows:
        return [], [], None
    columns = _columns(rows)
    names = ", ".join(columns)
    person_cols = [c for c in columns if _share(rows, c, lambda v: person_of(v) is not None) >= 0.8]
    grantees = [c for c in person_cols if GRANTEE.search(key(c)) and not GRANTOR.search(key(c))]
    grantors = [c for c in person_cols if GRANTOR.search(key(c))]
    if len(grantees) == 1:
        grantee = grantees[0]
    elif len(person_cols) == 2 and len(grantors) == 1:
        grantee = next(c for c in person_cols if c != grantors[0])
    elif len(person_cols) == 1 and not grantors:
        grantee = person_cols[0]
    else:
        return rows, [], f"cannot tell who received each delegation (the grantee column) (columns: {names})"
    grantor = next((c for c in person_cols if c != grantee), None)
    others = [c for c in columns if c not in person_cols]
    order = _order(rows, others)
    if order is None:
        return rows, [], f"its dates are written both day-first and month-first (columns: {names})"
    dated = [c for c in others if _share(rows, c, lambda v: parse_date(v, order) is not None) >= 0.8]
    start = next((c for c in others if START.search(key(c))), None)
    end = next((c for c in others if c != start and END.search(key(c))), None)
    if start is None and end is None:
        start, end = (dated + [None, None])[:2]
    if start is None and end is None:
        return rows, [], f"no column gives when a delegation is valid (columns: {names})"
    for col, allowed in ((start, EMPTY | {"open"}), (end, OPEN_END)):
        bad = _bad_dates(rows, col, order, allowed) if col else []
        if bad:
            return rows, [], f"column '{col}' has dates that cannot be read (e.g. '{bad[0]}')"
    scope = next((c for c in others if c not in (start, end) and SCOPE.search(key(c))), None)
    out, windows = [], []
    for index, r in enumerate(rows):
        pid = person_of(str(r.get(grantee, "") or ""))
        by = str(r.get(grantor, "") or "") if grantor else ""
        a = parse_date(r.get(start), order) if start else None
        b = parse_date(r.get(end), order) if end else None
        mapped = {grantee, grantor, start, end, scope}
        row = {c: v for c, v in r.items() if c not in mapped}
        row.update({"from": _with_id(by, person_of(by)) if by else "", "to": _with_id(r.get(grantee), pid),
                    "valid_from": a.isoformat() if a else "", "valid_to": b.isoformat() if b else "",
                    "scope": str(r.get(scope, "") or "") if scope else ""})
        out.append(row)
        if pid:
            windows.append((index, pid, a or date.min, b or date.max))
    return out, windows, None


def read_disclosures(rows: list[dict], person_of: Callable[[str], str | None]) -> tuple[list[dict], str | None]:
    """(rows as {filed_on (ISO, or blank when undated), employee, supplier, supplier_id, nature, ...}, problem).
    The employee is the person column (by header when there are several); the filing date the column named like
    filed/date; the party by name and by id. On a problem the rows are returned as they are."""
    if not rows:
        return [], None
    columns = _columns(rows)
    names = ", ".join(columns)
    person_cols = [c for c in columns if _share(rows, c, lambda v: person_of(v) is not None) >= 0.8]
    named = [c for c in person_cols if EMPLOYEE.search(key(c))]
    employee = person_cols[0] if len(person_cols) == 1 else (named[0] if len(named) == 1 else None)
    if employee is None:
        return rows, f"cannot tell which column names the declaring employee (columns: {names})"
    others = [c for c in columns if c not in person_cols]
    order = _order(rows, others)
    if order is None:
        return rows, f"its dates are written both day-first and month-first (columns: {names})"
    filed = next((c for c in others if FILED.search(key(c))), None) or next(
        (c for c in others if _share(rows, c, lambda v: parse_date(v, order) is not None) >= 0.8), None)
    if filed is None:
        return rows, f"no column gives when a disclosure was filed (columns: {names})"
    bad = _bad_dates(rows, filed, order, EMPTY)
    if bad:
        return rows, f"column '{filed}' has dates that cannot be read (e.g. '{bad[0]}')"
    rest = [c for c in others if c != filed]
    party_id = next((c for c in rest if PARTY.search(key(c)) and PARTY_ID.search(key(c))), None) or next(
        (c for c in rest if _share(rows, c, ID_VALUE.match) >= 0.8), None)
    party = next((c for c in rest if c != party_id and PARTY.search(key(c))), None)
    if party is None and party_id is None:
        return rows, f"no column names the party the interest is in (columns: {names})"
    nature = next((c for c in rest if c not in (party, party_id) and NATURE.search(key(c))), None)
    out = []
    for r in rows:
        who = str(r.get(employee, "") or "")
        mapped = {employee, filed, party, party_id, nature}
        row = {c: v for c, v in r.items() if c not in mapped}
        raw = str(r.get(filed, "") or "").strip()
        row.update({"filed_on": _iso(raw, order) or ("" if raw.casefold() in EMPTY else raw),
                    "employee": _with_id(who, person_of(who)),
                    "supplier": str(r.get(party, "") or "") if party else "",
                    "supplier_id": str(r.get(party_id, "") or "") if party_id else "",
                    "nature": str(r.get(nature, "") or "") if nature else ""})
        out.append(row)
    return out, None


def read_authority(rows: list[dict], parse_limit: Callable[[str], object]) -> tuple[list[dict], str | None]:
    """(rows as {title, approval_limit, ...}, problem): the title column (title / position / job, else role) and the
    limit column (limit / threshold / authority / maximum); every non-blank limit must read as an amount or
    'unlimited'."""
    if not rows:
        return [], None
    columns = _columns(rows)
    names = ", ".join(columns)
    title = next((c for c in columns if TITLE.search(key(c))), None) or next(
        (c for c in columns if re.search(r"(^|_)role($|_)", key(c))), None)
    limit = next((c for c in columns if c != title and LIMIT.search(key(c))), None)
    if title is None or limit is None:
        return rows, f"cannot tell the title and approval-limit columns (columns: {names})"
    bad = [v for v in _values(rows, limit) if parse_limit(v) is None]
    if bad:
        return rows, f"column '{limit}' has limits that cannot be read (e.g. '{bad[0]}')"
    out = []
    for r in rows:
        row = {c: v for c, v in r.items() if c not in (title, limit)}
        row.update({"title": str(r.get(title, "") or ""), "approval_limit": str(r.get(limit, "") or "")})
        out.append(row)
    return out, None


ACCESS_COLUMNS = ("title", "right")


def access_rights_problem(columns: set[str] | None) -> str | None:
    """The access-rights listing is read by its `title` and `right` columns; present without them it is unreadable."""
    if columns is None:
        return None
    missing = [c for c in ACCESS_COLUMNS if c not in columns]
    return (f"no {' or '.join(missing)} column (columns: {', '.join(sorted(columns))})" if missing else None)


__all__ = ["LEDGER_DAY_FIRST", "access_rights_problem", "day_order", "parse_date", "read_authority",
           "read_delegations", "read_disclosures", "to_day"]
