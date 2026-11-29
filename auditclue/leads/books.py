"""Shared building blocks for the finders of schemes that make the books look better.

Nothing here names the practice company's accounts or sources. Everything is inferred from the data:

Account types (`account_types`), in order of preference:
1. a type/class column in `chart_of_accounts` (values such as asset, liability, equity, revenue,
   income, expense, cost);
2. the ledger's opening entry (the entry on the first posting date with the most lines, holding at
   least OPENING_MIN_LINES lines): its accounts are balance-sheet accounts, the others are profit and
   loss accounts. An account that first appears later is balance sheet when it is settled (net under
   SETTLED_SHARE of turnover), profit and loss when ONE_SIDED of its lines are on one side, and placed
   by standard accounting words in its name only in between;
3. standard accounting words in the account names only.
A balance-sheet account is an asset when its net balance over the ledger is a debit, otherwise a
liability/equity; a profit and loss account is revenue when its net is a credit, otherwise expense.
Methods 2 and 3 add a note. Roles are derived from flows: receivable = asset most debited in
revenue entries; cash = asset most debited in entries that credit a receivable and are not credit notes (or, without
receivables, the asset credited by the most entries that debit a liability).

Fiscal calendar (`fiscal_calendar`): the fiscal year starts in the month of the opening entry; without
one, in the first month of the ledger (with a note). Quarters are three-month blocks from that month.

Entry rows (`entry_rows`): one dict per entry with its profit and loss effect (revenue_net = credits
- debits on revenue accounts, expense_net = debits - credits on expense accounts, profit = revenue_net
- expense_net), its debited/credited accounts and their types, memo family (digit runs replaced) and
the person a memo names by employee number (`memo_person`).
"""

from __future__ import annotations

import calendar
import gc
import json
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta

from chdb import session as chs

from auditclue.leads import query_rows, sql_str
from auditclue.people import table_columns

OPENING_MIN_LINES = 5
SETTLED_SHARE = 0.05
ONE_SIDED = 0.75
# Standard accounting vocabulary, used only when the data cannot tell (method 2 for late accounts, 3).
BS_WORDS = re.compile(r"\b(payable|receivable|loan|borrowing|asset|assets|inventory|stock|cash|bank|accrued|"
                      r"accrual|prepaid|prepayment|deposit|equipment|property|plant|building|buildings|land|"
                      r"capital|equity|retained|reserve|premium|dividends? payable|depreciation accumulated|"
                      r"accumulated|provision|deferred|tax payable|withholding|withholdings|vat|debtors|"
                      r"creditors|wip|work in progress|project|projects)\b", re.I)
REVENUE_WORDS = re.compile(r"\b(revenue|revenues|sales|income|turnover|fees earned)\b", re.I)
LIABILITY_WORDS = re.compile(r"\b(payable|loan|borrowing|accrued|accrual|provision|deferred|creditors|"
                             r"withholding|withholdings|capital|equity|retained|reserve|premium|accumulated)\b", re.I)
TYPE_VOCAB = [
    (re.compile(r"contra|accumulated", re.I), "liability"),
    (re.compile(r"asset", re.I), "asset"),
    (re.compile(r"liabilit|payable", re.I), "liability"),
    (re.compile(r"equity|capital", re.I), "equity"),
    (re.compile(r"revenue|income|sales", re.I), "revenue"),
    (re.compile(r"expense|cost|expenditure", re.I), "expense"),
]
TYPE_COLUMNS = ("type", "account_type", "class", "account_class", "category", "group", "kind", "nature")
BALANCE_SHEET = {"asset", "liability", "equity"}


@dataclass
class AccountTypes:
    types: dict[str, str]                  # ledger account string -> asset|liability|equity|revenue|expense
    method: str                            # chart_type | opening_entry | names
    notes: list[str] = field(default_factory=list)
    receivable: set[str] = field(default_factory=set)
    cash: set[str] = field(default_factory=set)
    opening_entry: str | None = None
    opening_date: date | None = None

    def of(self, *kinds: str) -> set[str]:
        return {a for a, t in self.types.items() if t in kinds}


def _db_key(db: chs.Session) -> tuple:
    """The identity of the data (not of the session): table row counts and columns, plus a checksum of the
    ledger, so a new session on the same case reuses the cached account types and entry rows."""
    tables = query_rows(db, "SELECT name, toString(total_rows) AS n FROM system.tables "
                            "WHERE database = currentDatabase() ORDER BY name")
    columns = table_columns(db)
    shape = tuple((t["name"], t["n"]) for t in tables)
    cols = tuple(sorted((t, tuple(sorted(c))) for t, c in columns.items()))
    check = ()
    if {"entry_number", "debit", "posting_date"} <= columns.get("ledger_lines", set()):
        # the checksum reads the whole ledger; parts are immutable (an insert or mutation makes new ones, at new
        # paths), so the same active parts are the same data and their checksum is computed once per process
        parts = tuple((p["path"], p["m"]) for p in query_rows(
            db, "SELECT path, toString(modification_time) AS m FROM system.parts WHERE database = currentDatabase() "
                "AND table = 'ledger_lines' AND active ORDER BY path"))
        memo = (shape, cols, parts) if parts else None
        if memo is not None and memo in _CHECKS:
            check = _CHECKS[memo]
        else:
            r = query_rows(db, "SELECT count() AS n, toString(sum(debit)) AS s, max(entry_number) AS e, "
                               "toString(min(posting_date)) AS a, toString(max(posting_date)) AS b, "
                               "toString(sum(cityHash64(account, memo))) AS h FROM ledger_lines")[0]
            check = tuple(r.values())
            if memo is not None:
                if len(_CHECKS) > 16:
                    _CHECKS.clear()
                _CHECKS[memo] = check
    return (shape, cols, check)


_CHECKS: dict[tuple, tuple] = {}  # (shape, columns, ledger parts) -> ledger checksum


_CACHE: dict[tuple, dict] = {}


_PIN: tuple | None = None


@contextmanager
def pinned(db: chs.Session):
    """Within the block the data identity of `db` is computed once (callers that make many lookups)."""
    global _PIN
    if _PIN is not None and _PIN[0] is db:
        yield
        return
    store = _cache(db)
    _PIN = (db, store)
    try:
        yield
    finally:
        _PIN = None


def _cache(db: chs.Session) -> dict:
    if _PIN is not None and _PIN[0] is db:
        return _PIN[1]
    key = _db_key(db)
    if key not in _CACHE:
        _CACHE.clear()
        _CACHE[key] = {}
    return _CACHE[key]


def _chart_types(db: chs.Session, accounts: list[str], columns: dict[str, set[str]]) -> dict[str, str] | None:
    chart = columns.get("chart_of_accounts")
    if not chart:
        return None
    type_col = next((c for c in TYPE_COLUMNS if c in chart), None)
    if type_col is None:
        return None
    code_col = "account" if "account" in chart else next((c for c in sorted(chart) if "account" in c or "code" in c), None)
    if code_col is None:
        return None
    if not re.match(r'^[a-zA-Z0-9_]+$', str(code_col)):
        return None
    if not re.match(r'^[a-zA-Z0-9_]+$', str(type_col)):
        return None
    from auditclue.people import file_order

    rows = [json.loads(line) for line in file_order(
        db, f"SELECT toString(`{code_col}`) AS code, toString(`{type_col}`) AS t FROM chart_of_accounts").splitlines()
        if line.strip()]
    chart_types = {}
    for row in rows:
        kind = next((k for rx, k in TYPE_VOCAB if rx.search(row["t"] or "")), None)
        if row["code"].strip() and kind:
            chart_types[row["code"].strip()] = kind
    if not chart_types:
        return None
    out = {}
    for account in accounts:
        code = chart_code(account, chart_types)
        if code is not None:
            out[account] = chart_types[code]
    return out or None


def chart_code(account: str, codes) -> str | None:
    """The longest chart code that appears in the ledger account string on word boundaries."""
    best = None
    for code in sorted(codes):
        if re.search(r"(?:^|\s)" + re.escape(code) + r"(?:\s|$)", account) and (best is None or len(code) > len(best)):
            best = code
    return best


def _by_words(account: str) -> str:
    if REVENUE_WORDS.search(account) and not BS_WORDS.search(account):
        return "revenue"
    if BS_WORDS.search(account):
        return "liability" if LIABILITY_WORDS.search(account) else "asset"
    return "expense"


def _late_balance_sheet(flow: dict, account: str) -> bool:
    """An account first used after the opening entry: balance sheet when it is settled (net balance
    under SETTLED_SHARE of its turnover) or two-sided; profit and loss when at least ONE_SIDED of its
    lines are on one side; names decide only in between."""
    turnover = float(flow["turnover"]) or 1.0
    if abs(float(flow["net"])) <= SETTLED_SHARE * turnover:
        return True
    nd, nc = int(flow["nd"]), int(flow["nc"])
    if max(nd, nc) >= ONE_SIDED * (nd + nc):
        return False
    return bool(BS_WORDS.search(account)) and not REVENUE_WORDS.search(account)


def account_types(db: chs.Session) -> AccountTypes:
    cache = _cache(db)
    if "types" in cache:
        return cache["types"]
    columns = table_columns(db)
    rows = query_rows(db, """
SELECT toString(account) AS account, toFloat64(sum(debit)) - toFloat64(sum(credit)) AS net, count() AS n,
       toFloat64(sum(debit)) + toFloat64(sum(credit)) AS turnover, countIf(debit > 0) AS nd, countIf(credit > 0) AS nc
FROM ledger_lines GROUP BY account""")
    flows = {r["account"]: r for r in rows}
    accounts = [r["account"] for r in rows]
    net = {r["account"]: float(r["net"]) for r in rows}
    notes: list[str] = []
    opening = query_rows(db, f"""
SELECT entry_number, min(posting_date) AS d, count() AS lines, arraySort(groupUniqArray(toString(account))) AS accounts
FROM ledger_lines WHERE posting_date = (SELECT min(posting_date) FROM ledger_lines)
GROUP BY entry_number ORDER BY lines DESC, entry_number LIMIT 1""")
    opening_row = opening[0] if opening and int(opening[0]["lines"]) >= OPENING_MIN_LINES else None
    opening_net: dict[str, float] = {}
    if opening_row:
        for r in query_rows(db, f"""
SELECT toString(account) AS account, toFloat64(sum(debit)) - toFloat64(sum(credit)) AS net FROM ledger_lines
WHERE entry_number = {sql_str(opening_row['entry_number'])} GROUP BY account"""):
            opening_net[r["account"]] = float(r["net"])
    types = _chart_types(db, accounts, columns)
    method = "chart_type"
    if types is not None:
        missing = [a for a in accounts if a not in types]
        for a in missing:
            types[a] = _by_words(a)
        if missing:
            notes.append(f"account types: {len(missing)} ledger account(s) not in the chart's type column, placed by "
                         f"their names")
    elif opening_row:
        method = "opening_entry"
        types = {}
        late = 0
        for a in accounts:
            if a in opening_row["accounts"]:
                bal = opening_net.get(a, 0.0) or net[a]
                types[a] = "asset" if bal > 0 else "liability"
            elif _late_balance_sheet(flows[a], a):
                late += 1
                types[a] = "asset" if net[a] > 0 else "liability"
            else:
                types[a] = "revenue" if net[a] < 0 else "expense"
        notes.append(f"account types inferred from the opening entry {opening_row['entry_number']} "
                     f"(no type column in the chart of accounts)"
                     + (f"; {late} account(s) first used later were placed as balance-sheet accounts by their flows" if late else ""))
    else:
        method = "names"
        types = {}
        for a in accounts:
            kind = _by_words(a)
            if kind in ("revenue", "expense"):
                kind = "revenue" if net[a] < 0 and REVENUE_WORDS.search(a) else "expense" if net[a] >= 0 else kind
            types[a] = kind
        notes.append("account types inferred from account names only (no chart type column and no opening entry): "
                     "results on statement schemes are less reliable")
    result = AccountTypes(types=types, method=method, notes=notes,
                          opening_entry=opening_row["entry_number"] if opening_row else None,
                          opening_date=date.fromisoformat(opening_row["d"]) if opening_row else None)
    _roles(db, result)
    cache["types"] = result
    return result


def _in(accounts) -> str:
    return "(" + ", ".join(sql_str(a) for a in sorted(accounts)) + ")" if accounts else "('')"


def _roles(db: chs.Session, types: AccountTypes) -> None:
    revenue, assets, liabilities = types.of("revenue"), types.of("asset"), types.of("liability")
    if revenue and assets:
        rows = query_rows(db, f"""
SELECT toString(account) AS account, uniqExact(entry_number) AS n FROM ledger_lines
WHERE debit > 0 AND account IN {_in(assets)}
  AND entry_number IN (SELECT entry_number FROM ledger_lines WHERE credit > 0 AND account IN {_in(revenue)})
  AND entry_number != {sql_str(types.opening_entry or '')}
GROUP BY account ORDER BY n DESC, account LIMIT 1""")
        types.receivable = {rows[0]["account"]} if rows else set()
    if types.receivable:
        rows = query_rows(db, f"""
SELECT toString(account) AS account, uniqExact(entry_number) AS n FROM ledger_lines
WHERE debit > 0 AND account IN {_in(assets - types.receivable)}
  AND entry_number IN (SELECT entry_number FROM ledger_lines WHERE credit > 0 AND account IN {_in(types.receivable)})
  AND entry_number NOT IN (SELECT entry_number FROM ledger_lines WHERE debit > 0 AND account IN {_in(revenue)})
GROUP BY account ORDER BY n DESC, account LIMIT 1""")
        types.cash = {rows[0]["account"]} if rows else set()
    if liabilities and assets:
        rows = query_rows(db, f"""
SELECT toString(account) AS account, uniqExact(entry_number) AS n FROM ledger_lines
WHERE credit > 0 AND account IN {_in(assets - types.receivable)}
  AND entry_number IN (SELECT entry_number FROM ledger_lines WHERE debit > 0 AND account IN {_in(liabilities)})
  AND entry_number != {sql_str(types.opening_entry or '')}
GROUP BY account ORDER BY n DESC""")
        if rows:
            top = int(rows[0]["n"])
            # every asset paid out of as often as the main one (at least a fifth) is a cash account
            types.cash |= {r["account"] for r in rows if int(r["n"]) * 5 >= top}


# ---------------------------------------------------------------- fiscal calendar


@dataclass
class Period:
    kind: str      # month | quarter | year
    label: str
    start: date
    end: date      # inclusive

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


@dataclass
class Calendar:
    fy_start_month: int
    first: date
    last: date
    method: str
    notes: list[str] = field(default_factory=list)
    evidence: str = ""  # what the detection saw, in words (for the prepare summary)

    def _add_months(self, d: date, months: int) -> date:
        m = d.month - 1 + months
        return date(d.year + m // 12, m % 12 + 1, 1)

    def periods(self, kind: str) -> list[Period]:
        step = {"month": 1, "quarter": 3, "year": 12}[kind]
        # align to the fiscal year start on or before the first posting date
        start = date(self.first.year, self.fy_start_month, 1)
        while start > self.first:
            start = date(start.year - 1, self.fy_start_month, 1)
        out = []
        while start <= self.last:
            nxt = self._add_months(start, step)
            end = nxt - timedelta(days=1)
            if end >= self.first:
                out.append(Period(kind, self.label(kind, start), start, end))
            start = nxt
        return out

    def label(self, kind: str, start: date) -> str:
        if kind == "month":
            return f"{start.year}-{start.month:02d}"
        fy_start_year = start.year if start.month >= self.fy_start_month else start.year - 1
        fy_end_year = fy_start_year + (1 if self.fy_start_month != 1 else 0)
        if kind == "year":
            return f"FY{fy_end_year}" if self.fy_start_month != 1 else str(start.year)
        q = ((start.month - self.fy_start_month) % 12) // 3 + 1
        return f"FY{fy_end_year}-Q{q}" if self.fy_start_month != 1 else f"{start.year}-Q{q}"

    def period_of(self, d: date, kind: str) -> Period:
        for p in self.periods(kind):
            if p.start <= d <= p.end:
                return p
        raise ValueError(f"{d} outside the ledger")

    def ends(self, kind: str) -> list[date]:
        return [p.end for p in self.periods(kind)]


def fiscal_calendar(db: chs.Session) -> Calendar:
    cache = _cache(db)
    if "calendar" in cache:
        return cache["calendar"]
    row = query_rows(db, "SELECT min(posting_date) AS a, max(posting_date) AS b FROM ledger_lines")[0]
    first, last = date.fromisoformat(row["a"]), date.fromisoformat(row["b"])
    types = account_types(db)
    if types.opening_date is not None:
        cal = Calendar(types.opening_date.month, first, last, "opening_entry")
        cal.evidence = (f"fiscal year starts in {calendar.month_name[cal.fy_start_month]}: the opening entry "
                        f"{types.opening_entry} on {types.opening_date} (the largest entry on the first posting date) "
                        f"carries the opening balances; ledger {first} to {last}")
    else:
        cal = Calendar(first.month, first, last, "first_month",
                       [f"fiscal year start not evident (no opening entry): assumed to be the ledger's first month "
                        f"({calendar.month_name[first.month]})"])
        cal.evidence = (f"fiscal year start assumed {calendar.month_name[first.month]} (the ledger's first month): no "
                        f"entry on the first posting date {first} has {OPENING_MIN_LINES}+ lines of opening balances; "
                        f"ledger {first} to {last}")
    cache["calendar"] = cal
    return cal


def calendar_report(db: chs.Session) -> dict:
    """The detected fiscal calendar and its evidence, for a human to check (prepare summary)."""
    cal = fiscal_calendar(db)
    return {"fy_start_month": cal.fy_start_month, "method": cal.method, "first": str(cal.first),
            "last": str(cal.last), "evidence": cal.evidence, "notes": list(cal.notes)}


# ---------------------------------------------------------------- entry rows


_REFERENCE_TOKEN = re.compile(r"[A-Za-z]*\d[\w/.-]*")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")


def memo_family(memo: str) -> str:
    """The memo with digit runs and reference-like tokens collapsed: 'Acme inv 12-3' -> 'acme inv #'."""
    text = _REFERENCE_TOKEN.sub("#", memo.lower())
    return " ".join(text.split())


def _query_compact(db: chs.Session, sql: str) -> list[dict]:
    """`query_rows` read in one JSON document (JSONCompact: the same values, one parse instead of one per row)."""
    data = db.query(sql, "JSONCompact").data()
    if not data.strip():
        return []
    parsed = json.loads(data)
    names = [m["name"] for m in parsed["meta"]]
    return [dict(zip(names, row)) for row in parsed["data"]]


def _staff_numbers(db: chs.Session, columns: dict[str, set[str]]) -> dict[str, str]:
    staff = columns.get("staff", set())
    if not {"employee_no", "person_id"} <= staff:
        return {}
    rows = query_rows(db, "SELECT trimBoth(employee_no) AS no, arraySort(groupUniqArray(person_id)) AS ids FROM staff "
                          "WHERE trimBoth(employee_no) != '' GROUP BY no ORDER BY no")
    return {r["no"]: r["ids"][0] for r in rows if len(r["ids"]) == 1 and len(r["no"]) >= 3}


def entry_rows(db: chs.Session) -> list[dict]:
    """Per-entry rows (see module doc). Cached per database state."""
    cache = _cache(db)
    if "rows" in cache:
        return cache["rows"]
    # a million small containers: the cyclic collector would rescan them all again and again while they are built
    enabled = gc.isenabled()
    gc.disable()
    try:
        return _build_entry_rows(db, cache)
    finally:
        if enabled:
            gc.enable()


def _build_entry_rows(db: chs.Session, cache: dict) -> list[dict]:
    types = account_types(db)
    columns = table_columns(db)
    rev, exp = types.of("revenue"), types.of("expense")
    line_cols = columns.get("ledger_lines", set())
    source_expr = "min(toString(source))" if "source" in line_cols else "''"
    lines = _query_compact(db, f"""
SELECT entry_number, min(posting_date) AS d, {source_expr} AS source,
       toFloat64(sumIf(credit, account IN {_in(rev)}) - sumIf(debit, account IN {_in(rev)})) AS revenue_net,
       toFloat64(sumIf(debit, account IN {_in(exp)}) - sumIf(credit, account IN {_in(exp)})) AS expense_net,
       toFloat64(sum(debit)) AS amount,
       arraySort(groupUniqArrayIf(toString(account), debit > 0)) AS debited,
       arraySort(groupUniqArrayIf(toString(account), credit > 0)) AS credited,
       arraySort(groupArray((toString(account), toFloat64(debit), toFloat64(credit)))) AS legs
FROM ledger_lines GROUP BY entry_number ORDER BY entry_number""")
    ent_cols = columns.get("entries", set())
    pick = [c for c in ("memo", "document_number", "preparer_id", "approver_id", "source") if c in ent_cols]
    meta = {}
    if "entries" in columns and pick:
        for r in _query_compact(db, f"SELECT entry_number, {', '.join(pick)} FROM entries ORDER BY entry_number"):
            meta[r["entry_number"]] = r
    numbers = _staff_numbers(db, columns)
    out = []
    for r in lines:
        m = meta.get(r["entry_number"], {})
        memo = m.get("memo", "") or ""
        row = {
            "entry_number": r["entry_number"], "date": date.fromisoformat(r["d"]),
            "source": r["source"] or m.get("source", ""),
            "memo": memo, "document_number": (m.get("document_number") or "").strip(),
            "preparer_id": (m.get("preparer_id") or "").strip(), "approver_id": (m.get("approver_id") or "").strip(),
            "revenue_net": round(r["revenue_net"], 2), "expense_net": round(r["expense_net"], 2),
            "amount": round(r["amount"], 2), "debited": set(r["debited"]), "credited": set(r["credited"]),
            "legs": [(a, d, c) for a, d, c in r["legs"]],
            "family": memo_family(memo),
        }
        row["profit"] = round(row["revenue_net"] - row["expense_net"], 2)
        row["memo_tokens"] = [t for t in _NON_ALNUM.split(memo) if t]
        out.append(row)
    _memo_persons(out, numbers)
    cache["rows"] = out
    cache["by_id"] = {r["entry_number"]: r for r in out}
    return out


def _memo_persons(rows: list[dict], numbers: dict[str, str]) -> None:
    """memo_person: the staff member whose employee number is a memo token, ignoring tokens printed on
    most entries of a source (a year) and date components."""
    if not numbers:
        for r in rows:
            r["memo_person"] = ""
        return
    by_source: dict[str, Counter] = defaultdict(Counter)
    size: Counter = Counter()
    for r in rows:
        size[r["source"]] += 1
        for t in set(r["memo_tokens"]):
            if t in numbers:
                by_source[r["source"]][t] += 1
    date_part: dict[str, re.Pattern] = {}  # compiled once per employee number (the re cache holds only 512)
    for r in rows:
        r["memo_person"] = ""
        common = by_source[r["source"]]
        for t in r["memo_tokens"]:
            if t in numbers and common[t] * 2 <= size[r["source"]]:
                pattern = date_part.get(t)
                if pattern is None:
                    pattern = date_part[t] = re.compile(rf"(?:^|\D)(?:{t}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]{t})(?:\D|$)")
                if not pattern.search(r["memo"]):
                    r["memo_person"] = numbers[t]
                    break


def rows_by_id(db: chs.Session) -> dict[str, dict]:
    entry_rows(db)
    return _cache(db)["by_id"]


def party_matches(db: chs.Session, table: str, id_column: str) -> dict[str, tuple[str, str]]:
    """entry_number -> (party id, name) for entries whose memo names exactly one party of `table`."""
    from auditclue.leads import party_cte
    columns = table_columns(db)
    if not {id_column, "name"} <= columns.get(table, set()) or "entries" not in columns:
        return {}
    cache = _cache(db)
    key = f"party_{table}"
    if key not in cache:
        cte = party_cte("pm", table, id_column, columns.get("entries", set()))
        rows = query_rows(db, f"WITH {cte} SELECT entry_number, party_id, party_name FROM pm_entries")
        cache[key] = {r["entry_number"]: (r["party_id"], r["party_name"]) for r in rows}
    return cache[key]


def median(values) -> float:
    values = sorted(values)
    if not values:
        return 0.0
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


MAX_LEADS = 40


def cap_leads(leads: list, notes: list[str], pattern: str, limit: int = MAX_LEADS) -> list:
    """Keep the `limit` strongest leads (sorted by strength) and say in a note how many were dropped."""
    leads = sorted(leads, key=lambda lead: (-lead.strength, lead.lead_id))
    if len(leads) > limit:
        notes.append(f"{pattern}: {len(leads) - limit} weaker lead(s) dropped (kept the {limit} strongest, "
                     f"down to strength {leads[limit - 1].strength:.2f})")
    return leads[:limit]
