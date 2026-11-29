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

import json
import os
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

from auditclue.reader_common import fallback_day_first, normalise_date

LEDGER_DAY_FIRST = False  # without an ingest summary: month first, as ingest read the practice ledger
# task 44: the ledger's day/month order as ingest detected it (state/ingest_summary.json, `adopt_ledger_order`)
_LEDGER = {"day_first": None}
OVERRIDE_REGISTER_COLUMNS = "AUDIT_CLUE_REGISTER_COLUMNS"  # '{"delegations": {"grantee": "<header>", ...}}'
OVERRIDE_DATE_ORDER = "AUDIT_CLUE_DATE_ORDER"  # ingest's setting: dmy | mdy when the data does not show it
NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\s*$")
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
END = re.compile(r"(^|_)(to|end|ends|until|till|expir\w*|through|thru|termin\w*|stop\w*|revok\w*|ceas\w*|"
                 r"cancel\w*|withdrawn|last)($|_)")
SCOPE = re.compile(r"scope|purpose|remit|area|authority|description|limit|reason|note|detail")
# disclosures
EMPLOYEE = re.compile(r"employee|staff|person|declar|filer|name|(^|_)by($|_)")
FILED = re.compile(r"filed|filing|date|declared_on|submitted|signed|dated|(^|_)on($|_)")
PARTY = re.compile(r"supplier|vendor|party|company|entity|counterpart|business|organi[sz]ation|firm|customer")
PARTY_ID = re.compile(r"(^|_)(id|no|number|code|ref)($|_)")
NATURE = re.compile(r"nature|interest|type|description|detail|relationship|kind")
ID_VALUE = re.compile(r"^[A-Za-z]+-[\w.-]*\d[\w.-]*$")
# task 44: an id column of the register's own rows (a disclosure or form number), never the party's id
OWN_ID = re.compile(r"disclos|declar|form|case|record|filing|entry|request|ticket|referen|serial|row|line")
# authority matrix
TITLE = re.compile(r"(^|_)(title|position|job|job_title|designation|grade)($|_)")
LIMIT = re.compile(r"limit|threshold|ceiling|max|authority|amount")


# ---------------------------------------------------------------- dates


def use_ledger_order(day_first: bool | None) -> None:
    """The ledger's day/month order for numeric dates whose own values do not show it (None: not known)."""
    _LEDGER["day_first"] = day_first


def ledger_order_of(db) -> bool | None:
    """The day/month order ingest detected for this case's ledger (`date_format` dmy / mdy in
    <case>/state/ingest_summary.json, next to the session's <case>/db), else ingest's AUDIT_CLUE_DATE_ORDER
    setting; None when neither says (an ISO or written ledger shows no order)."""
    session = getattr(db, "_session", db)
    path = getattr(session, "_path", None)
    fmt = None
    if path:
        try:
            summary = json.loads((Path(path).parent / "state" / "ingest_summary.json").read_text(encoding="utf-8"))
            fmt = (summary.get("ledger") or {}).get("date_format")
        except (OSError, ValueError, AttributeError):
            fmt = None
    if fmt not in ("dmy", "mdy"):
        fmt = (os.environ.get(OVERRIDE_DATE_ORDER) or "").strip().lower() or fmt
    return {"dmy": True, "mdy": False}.get(fmt)


def adopt_ledger_order(db) -> bool | None:
    """Read the case's ledger order (`ledger_order_of`) and use it from now on; returns it. Called where a case's
    session is opened for reading people and cross-checks (`PeopleGraph.load`, the cross-check Context)."""
    order = ledger_order_of(db)
    use_ledger_order(order)
    return order


def day_order(values) -> bool | None:
    """How a file writes numeric d/m/y dates: True day first, False month first, None when its values contradict
    each other (a first part above 12 in one value and a second part above 12 in another). When its values do not
    show it: the ledger's detected order (task 44), else dotted dates are day first, else month first."""
    parts = [m for v in values if (m := NUMERIC_DATE.match(str(v or "")))]
    first = any(int(m.group(1)) > 12 for m in parts)
    second = any(int(m.group(2)) > 12 for m in parts)
    if first and second:
        return None
    if first or second:
        return first
    # task 49 (review 2): one precedence with the readers (reader_common.fallback_day_first): dotted day first, else the
    # ledger's order, else month first
    return fallback_day_first(any("." in m.group(0) for m in parts))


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
        y += 2000 if y < 100 else 0  # a two-digit year, as ingest reads one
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


def doc_day_order(values) -> bool | None:
    """The order a whole document writes its numeric dates in, from all its values (`day_order`); None when the
    document shows none or contradicts itself (then each value is read alone, `to_day`)."""
    parts = [m for v in values if (m := NUMERIC_DATE.match(str(v or "")))]
    first = any(int(m.group(1)) > 12 for m in parts)
    second = any(int(m.group(2)) > 12 for m in parts)
    return first if first != second else None


def to_day_in(text, day_first: bool | None) -> date | None:
    """`to_day`, but a numeric date that does not show its own order follows `day_first` (its document's order,
    `doc_day_order`) when that is known."""
    if day_first is None or isinstance(text, date) or text is None:
        return to_day(text)
    value = str(text).strip()
    if ISO_PREFIX.match(value) or not NUMERIC_DATE.match(value):
        return to_day(text)
    own = doc_day_order([value])
    return parse_date(value, day_first if own is None else own)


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
    return text if not pid or f"({pid})" in text else f"{text} ({pid})"  # a bare id or number gets its "(id)" too


def _order(rows, cols) -> bool | None:
    return day_order([v for c in cols for v in _values(rows, c)])


HINT = (f"; name its columns with {OVERRIDE_REGISTER_COLUMNS}, e.g. "
        '\'{"delegations": {"grantee": "<header>", "grantor": "<header>", "start": "<header>", "end": "<header>"}, '
        '"disclosures": {"employee": "<header>", "filed": "<header>", "party": "<header>", "party_id": "<header>"}}\'')


def _forced(register: str, columns: list[str]) -> tuple[dict[str, str | None], str | None]:
    """The operator's column names for this register (`AUDIT_CLUE_REGISTER_COLUMNS`, task 44): role -> the column
    as the register has it ("" or null: the register has no such column); (roles, problem)."""
    text = os.environ.get(OVERRIDE_REGISTER_COLUMNS) or ""
    if not text.strip():
        return {}, None
    try:
        given = (json.loads(text) or {}).get(register) or {}
        if not isinstance(given, dict):
            raise ValueError
    except (ValueError, AttributeError):
        return {}, f"{OVERRIDE_REGISTER_COLUMNS} is not a JSON object of register -> {{role: column}}"
    by_key = {key(c): c for c in columns}
    out: dict[str, str | None] = {}
    for role, header in given.items():
        if header in (None, ""):
            out[str(role)] = None
            continue
        col = header if header in columns else by_key.get(key(str(header)))
        if col is None:
            return {}, (f"{OVERRIDE_REGISTER_COLUMNS} names column '{header}' for {role}, which the {register} "
                        f"register does not have (columns: {', '.join(columns)})")
        out[str(role)] = col
    return out, None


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
    forced, problem = _forced("delegations", columns)
    if problem:
        return rows, [], problem
    person_cols = [c for c in columns if _share(rows, c, lambda v: person_of(v) is not None) >= 0.8]
    person_cols = list(dict.fromkeys([*person_cols, *(forced[r] for r in ("grantee", "grantor") if forced.get(r))]))
    grantees = [c for c in person_cols if GRANTEE.search(key(c)) and not GRANTOR.search(key(c))]
    grantors = [c for c in person_cols if GRANTOR.search(key(c))]
    if "grantee" in forced:
        grantee = forced["grantee"]
    elif len(grantees) == 1:
        grantee = grantees[0]
    elif len(person_cols) == 2 and len(grantors) == 1:
        grantee = next(c for c in person_cols if c != grantors[0])
    elif len(person_cols) == 1 and not grantors:
        grantee = person_cols[0]
    else:
        return rows, [], f"cannot tell who received each delegation (the grantee column) (columns: {names}){HINT}"
    if grantee is None:
        return rows, [], f"{OVERRIDE_REGISTER_COLUMNS} names no grantee column (columns: {names})"
    others = [c for c in columns if c not in person_cols]
    # task 44: a column naming people (a grantor column with a former employee in it) is never a date column
    naming = [c for c in others if c not in forced.values() and _share(rows, c, lambda v: person_of(v) is not None) > 0]
    grantor = forced.get("grantor", next((c for c in person_cols if c != grantee), None)
                         or next((c for c in naming if GRANTOR.search(key(c))), None))
    others = [c for c in others if c not in naming]
    order = _order(rows, others)
    if order is None:
        return rows, [], f"its dates are written both day-first and month-first (columns: {names}){HINT}"
    dated = [c for c in others if _share(rows, c, lambda v: parse_date(v, order) is not None) >= 0.8]
    start = forced["start"] if "start" in forced else next((c for c in others if START.search(key(c))), None)
    end = forced["end"] if "end" in forced else next(
        (c for c in others if c != start and END.search(key(c))), None)
    if start is None and end is None and not ({"start", "end"} & set(forced)):
        start, end = (dated + [None, None])[:2]
    if start is None and end is None:
        return rows, [], f"no column gives when a delegation is valid (columns: {names}){HINT}"
    unexplained = [c for c in dated if c not in (start, end)]
    if (start is None or end is None) and unexplained and not ({"start", "end"} <= set(forced)):
        # task 44: one bound by its header and another date column whose meaning is unknown: never an open end
        return rows, [], (f"column '{unexplained[0]}' holds dates, but whether it is where a delegation starts or ends "
                          f"is not clear (columns: {names}){HINT}")
    for col, allowed in ((start, EMPTY | {"open"}), (end, OPEN_END)):
        bad = _bad_dates(rows, col, order, allowed) if col else []
        if bad:
            return rows, [], f"column '{col}' has dates that cannot be read (e.g. '{bad[0]}'){HINT}"
    scope = forced["scope"] if "scope" in forced else next(
        (c for c in others if c not in (start, end) and SCOPE.search(key(c))), None)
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
    forced, problem = _forced("disclosures", columns)
    if problem:
        return rows, problem
    person_cols = [c for c in columns if _share(rows, c, lambda v: person_of(v) is not None) >= 0.8]
    named = [c for c in person_cols if EMPLOYEE.search(key(c))]
    employee = forced["employee"] if "employee" in forced else (
        person_cols[0] if len(person_cols) == 1 else (named[0] if len(named) == 1 else None))
    if employee is None:
        return rows, f"cannot tell which column names the declaring employee (columns: {names}){HINT}"
    others = [c for c in columns if c not in person_cols and c != employee]
    order = _order(rows, others)
    if order is None:
        return rows, f"its dates are written both day-first and month-first (columns: {names}){HINT}"
    filed = forced["filed"] if "filed" in forced else next((c for c in others if FILED.search(key(c))), None) or next(
        (c for c in others if _share(rows, c, lambda v: parse_date(v, order) is not None) >= 0.8), None)
    if filed is None:
        return rows, f"no column gives when a disclosure was filed (columns: {names}){HINT}"
    bad = _bad_dates(rows, filed, order, EMPTY)
    if bad:
        return rows, f"column '{filed}' has dates that cannot be read (e.g. '{bad[0]}'){HINT}"
    rest = [c for c in others if c != filed]
    # task 44: an id-shaped column is the party's id only when its header names no id of the register's own rows
    # (disclosure_id, form_no, case_ref: never the supplier)
    party_id = forced["party_id"] if "party_id" in forced else (
        next((c for c in rest if PARTY.search(key(c)) and PARTY_ID.search(key(c))), None) or next(
            (c for c in rest if _share(rows, c, ID_VALUE.match) >= 0.8 and not PARTY_ID.search(key(c))
             and not OWN_ID.search(key(c))), None))
    party = forced["party"] if "party" in forced else next(
        (c for c in rest if c != party_id and PARTY.search(key(c))), None)
    if party is None and party_id is None:
        return rows, f"no column names the party the interest is in (columns: {names}){HINT}"
    nature = forced["nature"] if "nature" in forced else next(
        (c for c in rest if c not in (party, party_id) and NATURE.search(key(c))), None)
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


__all__ = ["LEDGER_DAY_FIRST", "OVERRIDE_REGISTER_COLUMNS", "access_rights_problem", "adopt_ledger_order", "day_order",
           "doc_day_order", "ledger_order_of", "parse_date", "read_authority", "read_delegations", "read_disclosures",
           "to_day", "to_day_in", "use_ledger_order"]
