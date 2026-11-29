"""opening: one free report, read by three people at 09:15 before the first paid request, that says which world we
are in (cash taken, books cooked without cash, people acting together) and how to split the first units.

    uv run python -m auditclue.run opening <dataset>

Runs after ingest, spends nothing, never touches the network. Prints the report and writes it to
state/opening.md and state/opening.json. Every part prints one number or a small table and ONE interpretation line
that states its threshold; a part whose tables or columns are missing (or whose query fails) says
"not available: <reason>" and the rest of the report carries on.

Everything is computed from the shared building blocks the finders use, so the report sees the ledger the way the
leads do: account types and the fiscal calendar (`books`), supplier matching, source roles and the payment/payee
model (`leads`, `unregistered_payee`), employee sources (`employees`), the manual-journal source rule of
`manual_topside`, the write-off flow rule of `writeoffs`, the cut-off pairing tolerance of `period_shift`, the
authority-matrix limits and delegation windows (`people`), and the documented targets of `motives`. Own SQL is
labelled `opening:<part>` in the ClickHouse query journal.

Thresholds are rules of thumb stated in the line that uses them, never tuned on the practice company. The verdict
block does not weight anything: each world lists the signals that fed it, fired or not, and the recommended split of
the first 60 units follows from those counts by the rules printed with it. A recommendation for humans.

opening.json is deterministic for the same database and records: everything sorted, no timestamps except
`generated_at`, which `fingerprint` (sha256 of the rest) leaves out.
"""

from __future__ import annotations

import gc
import hashlib
import json
import math
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from auditclue import chlog
from auditclue.leads import books, chance, query_rows, sql_list

FIRST_UNITS = 60
REVERSAL_DAYS = 60          # as manual_topside.REVERSAL_DAYS: a mirror entry within this many days takes one back
REVERSAL_HIGH = 0.03        # above this share of entries reversed: many anomalies are corrected errors
SPIKE_RATIO = 2.0           # last fiscal month above this multiple of the median month ...
SPIKE_CHANCE = 0.01         # ... and its number of entries this unlikely by chance (Poisson, leads.chance)
LAST_DAYS = 5
LAST_DAYS_FACTOR = 3.0      # last-5-days share above this multiple of 5/365
CAPEX_JUMP = 1.8            # Q4 additions/repairs ratio above this multiple of Q1-Q3
CUTOFF_DAYS = 45            # credit notes this many days after a month end count against that month's sales
CUTOFF_FACTOR = 2.0         # year-end credited share above this multiple of the other months' median ...
CUTOFF_MIN_SHARE = 0.01     # ... and at least this share of the last month's revenue
PAYEE_SWEEP_MAX = 30        # more unexplained unregistered payees than this: do not sweep broadly
PAYEE_SIGNAL = 5
MANUAL_WIRE_SHARE = 0.15
DUPLICATE_DAYS = 14         # same supplier and amount, other document number, within this many days
DUPLICATE_RATIO = 2.0       # pairs within 14 days against pairs 15-28 days apart (a repeat price has no such peak)
DUPLICATE_MIN = 5
BAND_LOW, CONTROL_LOW = 0.85, 0.70   # just-below band [0.85 L, L) against the band below it [0.70 L, 0.85 L)
BAND_RATIO, BAND_MIN = 1.5, 10
CLUSTER_DAYS, CLUSTER_SIGNAL = 7, 3  # as split_under_limit.WINDOW_DAYS; clusters in the band below are the baseline
PAIR_MIN, PAIR_LIFT = 10, 5.0
PAIR_ANOMALIES = 3          # a preparer with this many entries that other parts flagged is tested for routing
SELF_SIGNAL = 5
SENIOR_SIGNAL = 3
HEADROOM_TIGHT = 0.10       # a documented target or covenant met by less than 10% of its threshold
SENIOR_WORDS = re.compile(r"\b(chief|ceo|cfo|coo|cto|president|vice president|vp|svp|evp|director|controller|"
                          r"head of|managing|treasurer|partner|owner)\b", re.I)
FIXED_ASSET_WORDS = re.compile(r"fixed asset|property|plant|equipment|machinery|vehicle|building|land|ppe|"
                               r"capital work|construction in progress|\bcip\b|capex|tooling|furniture|computer",
                               re.I)
REPAIR_WORDS = re.compile(r"repair|maint", re.I)
MEMO_REVERSAL = ("revers", "void", "cancel", "correct", "credit note")  # memo words, lower case
# task 52: an account NUMBER column, most specific first; a bank's name, branch, sort code or routing number is
# shared by many honest staff and never identifies one account
BANK_COLUMNS = (re.compile(r"iban"), re.compile(r"bank_?account|bank_?acct"),
                re.compile(r"account_?(no|number|nr)|acct_?(no|number)?$|^acct"))
BANK_NOT = re.compile(r"name|branch|sort|routing|bic|swift|holder|city|address|type|currency")
LEAVE_COLUMNS = (re.compile(r"(leave|leaving|left|terminat|exit|separat|leaver)\w*_(date|on|at)$|"
                            r"^(date|day)_(of_)?(leaving|leave|left|termination|exit|separation)"),
                 re.compile(r"end_date|termination|terminated|leaving|left|exit_date|separation"))
LEAVE_NOT = re.compile(r"days|balance|entitle|annual|type|reason|is_|flag|status")
REF_ENTRIES = 45_000        # task 52: the count thresholds below are for a company of this many entries (practice);
#                             smaller companies need fewer (never fewer than the floor), larger ones never more
CURRENCY_HEADER = re.compile(r"curr|ccy|fx|iso", re.I)
MOTIVE_WORDS = {
    "covenant": re.compile(r"covenant|leverage|ebitda|interest cover|headroom|breach|waiver", re.I),
    "bonus/incentive": re.compile(r"bonus|incentive|commission|payout|clawback", re.I),
    "target": re.compile(r"\btarget|budget|quota|forecast", re.I),
    "board minutes": re.compile(r"board of directors|board meeting|minutes of|board resolution|resolution of the "
                                r"board|^(?:board|meeting_minutes|minutes)[^/]*/", re.I | re.M),
    "financing": re.compile(r"\bloan\b|credit facility|revolving|term loan|\blender|refinanc|credit agreement|"
                            r"borrowing", re.I),
}
WORLDS = {"cash": "cash diversion", "books": "books cooked without cash", "group": "people acting together"}


# ---------------------------------------------------------------- report structure


@dataclass
class Signal:
    id: str
    world: str               # cash | books | group
    fired: bool | None       # None: not available
    text: str
    why: str = ""            # task 52: why it did not fire (too few rows to tell, or not present)


@dataclass
class Part:
    section: int
    key: str
    title: str
    available: bool = True
    reason: str = ""
    lines: list[str] = field(default_factory=list)
    interpretation: str = ""
    facts: dict = field(default_factory=dict)
    signals: list[Signal] = field(default_factory=list)


class Unavailable(Exception):
    """A part cannot be computed honestly; the message says why."""


def _scaled(base: int, floor: int, entries: int) -> int:
    """Task 52: a count threshold calibrated at REF_ENTRIES, scaled down with the company's size, never below
    `floor` and never above `base`."""
    return max(floor, min(base, math.ceil(base * entries / REF_ENTRIES)))


def _short(found: int, needed: int, what: str, entries: int) -> str:
    """Why a count signal did not fire: none present, or present but fewer than needed at this size."""
    if found == 0:
        return f"not present: no {what}"
    return f"too few: {found} {what}, needs >= {needed} at this size ({entries:,} entries)"


def _need(ok: bool, reason: str) -> None:
    if not ok:
        raise Unavailable(reason)


def _money(x: float) -> str:
    return f"{x:,.0f}"


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def _table(header: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return out


# ---------------------------------------------------------------- shared context (computed once, lazily)


class Context:
    def __init__(self, db, case: Path):
        from auditclue.people import PeopleGraph, table_columns

        self.db, self.case = db, case
        self.columns = table_columns(db)
        self.people = PeopleGraph.load(db)
        self._memo: dict = {}
        path = case / "state" / "ingest_summary.json"
        self.summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def rows(self, label: str, sql: str) -> list[dict]:
        if isinstance(self.db, chlog.JournaledSession):
            data = self.db.query(sql, "JSONEachRow", label=f"opening:{label}").data()
            return [json.loads(line) for line in data.splitlines()]
        return query_rows(self.db, sql)

    def lazy(self, key: str, compute):
        if key not in self._memo:
            try:
                self._memo[key] = (compute(), None)
            except Exception as exc:  # noqa: BLE001 - every part that needs it reports the same reason
                self._memo[key] = (None, exc)
        value, exc = self._memo[key]
        if exc is not None:
            raise exc
        return value

    def has(self, table: str, *cols: str) -> bool:
        return table in self.columns and set(cols) <= self.columns[table]

    def nonblank(self, column: str) -> bool:
        """The ledger column exists and holds a value on at least one line."""
        return self.lazy("nonblank", self._nonblank).get(column, False)

    def _nonblank(self) -> dict[str, bool]:
        cols = sorted(c for c in self.columns.get("ledger_lines", set())
                      if c not in ("debit", "credit", "posting_date", "line"))
        if not cols:
            return {}
        row = self.rows("columns", "SELECT " + ", ".join(f"countIf(toString(`{c}`) != '') AS `{c}`" for c in cols)
                        + " FROM ledger_lines")[0]
        return {c: int(row[c]) > 0 for c in cols}

    # --- building blocks shared with the finders
    def types(self):
        return self.lazy("types", lambda: books.account_types(self.db))

    def calendar(self):
        return self.lazy("calendar", lambda: books.fiscal_calendar(self.db))

    def entry_rows(self) -> list[dict]:
        def compute():
            opening = self.types().opening_entry
            return [r for r in books.entry_rows(self.db) if r["entry_number"] != opening]
        return self.lazy("entry_rows", compute)

    def size(self) -> int:
        """Entries besides the opening entry: the company's size for the scaled thresholds (task 52)."""
        return len(self.entry_rows())

    def roles(self):
        from auditclue.leads import COUNTERPARTY_REQUIRES, Roles, missing_requirements, source_roles
        return self.lazy("roles", lambda: Roles([], [], "none") if missing_requirements(COUNTERPARTY_REQUIRES,
                                                                                         self.columns)
                         else source_roles(self.db))

    def employee_roles(self):
        from auditclue.leads.employees import EMPLOYEE_REQUIRES, employee_roles
        from auditclue.leads import missing_requirements

        def compute():
            if missing_requirements(EMPLOYEE_REQUIRES, self.columns):
                return None
            return employee_roles(self.db)
        return self.lazy("employee_roles", compute)

    def suppliers(self) -> dict[str, tuple[str, str]]:
        from auditclue.leads import COUNTERPARTY_REQUIRES, counterparty_matches, missing_requirements
        return self.lazy("suppliers", lambda: {} if missing_requirements(COUNTERPARTY_REQUIRES, self.columns)
                         else counterparty_matches(self.db))

    def customers(self) -> dict[str, tuple[str, str]]:
        return self.lazy("customers", lambda: books.party_matches(self.db, "customers", "customer_id")
                         if self.has("customers", "customer_id", "name") else {})

    def manual_sources(self) -> set[str]:
        """manual_topside's rule: a source is a sub-ledger when at least SUBLEDGER_SHARE of its entries name a party
        (customer, supplier, memo employee number) or carry no preparer / SYSTEM; the other sources are manual."""
        from auditclue.leads.manual_topside import SUBLEDGER_SHARE

        def compute():
            customers, suppliers = self.customers(), self.suppliers()
            size, tied = Counter(), Counter()
            for r in self.entry_rows():
                size[r["source"]] += 1
                if (r["entry_number"] in customers or r["entry_number"] in suppliers or r["memo_person"]
                        or r["preparer_id"].upper() in ("", "SYSTEM")):
                    tied[r["source"]] += 1
            return {s for s, n in size.items() if tied[s] < SUBLEDGER_SHARE * n}
        return self.lazy("manual", compute)

    def fiscal_year(self) -> books.Period:
        """The fiscal year holding the most entries (the year under audit)."""
        def compute():
            years = self.calendar().periods("year")
            count = Counter()
            for r in self.entry_rows():
                for p in years:
                    if p.start <= r["date"] <= p.end:
                        count[p.label] += 1
                        break
            _need(bool(count), "no entries besides the opening entry")
            label = max(count, key=lambda k: (count[k], k))
            return next(p for p in years if p.label == label)
        return self.lazy("fy", compute)

    def reversed_entries(self) -> set[str]:
        return self.lazy("reversed", lambda: _reversal_pairs(self.entry_rows())[0])

    def sweep(self) -> list[dict]:
        from auditclue.leads.unregistered_payee import sweep_candidates
        return self.lazy("sweep", lambda: sweep_candidates(self.db, self.people))

    def payments(self) -> dict:
        from auditclue.leads.unregistered_payee import payments
        return self.lazy("payments", lambda: payments(self.db, self.people))

    def windows(self):
        from auditclue.leads.unregistered_payee import delegation_windows
        return self.lazy("windows", lambda: delegation_windows(self.db, self.people))

    def senior_ids(self) -> tuple[set[str], str]:
        """Staff whose title carries the highest authority (unlimited, or the highest finite limit in the authority
        matrix), plus titles that say chief/director/controller/... (with the rule used)."""
        def compute():
            persons = self.people.persons()
            _need(bool(persons), "no staff directory")
            finite = self.people.limits()
            top = finite[-1] if finite else None
            ids = set()
            for p in persons:
                limit = self.people.approval_limit(p.title)
                if limit is not None and (not limit.is_finite() or (top is not None and limit >= top)):
                    ids.add(p.person_id)
                elif SENIOR_WORDS.search(p.title or ""):
                    ids.add(p.person_id)
            rule = ("unlimited or highest authority-matrix limit" + (f" ({_money(float(top))})" if top else "")
                    + ", or a title saying chief/director/controller/president/head of")
            return ids, rule
        return self.lazy("senior", compute)


# ---------------------------------------------------------------- 1. schema and period


def part_columns(ctx: Context) -> Part:
    part = Part(1, "columns", "Columns found by meaning")
    blank = sorted(c for c, ok in ctx.lazy("nonblank", ctx._nonblank).items() if not ok)
    if ctx.summary:
        led = ctx.summary["ledger"]
        part.lines.append("mapped: " + ", ".join(f"{m}={h!r}" for m, h in sorted(led["columns"].items())))
        part.lines.append("absent: " + (", ".join(sorted(led["absent"])) or "none"))
        part.lines.append("ignored headers: " + (", ".join(repr(h) for h in sorted(led["ignored"])) or "none"))
        part.lines.append(f"dates: {led['date_format']} ({led['date_evidence']}); decimal {led['decimal']!r}")
        part.facts = {"mapped": dict(sorted(led["columns"].items())), "absent": sorted(led["absent"]),
                      "ignored": sorted(led["ignored"])}
        records = ctx.summary.get("records", {})
        missing = {t: info["missing"] for t, info in sorted(records.items()) if info.get("missing")}
        if missing:
            part.lines.append("record tables without a needed column: "
                              + "; ".join(f"{t}: {', '.join(m)}" for t, m in missing.items()))
        part.facts["record_missing"] = missing
    else:
        part.lines.append("no state/ingest_summary.json (re-run ingest to get the header mapping); ledger columns: "
                          + ", ".join(sorted(ctx.columns.get("ledger_lines", set()))))
    part.lines.append("blank on every line: " + (", ".join(blank) or "none"))
    part.facts["blank"] = blank
    governance = [c for c in ("preparer_id", "approver_id") if c in blank or c not in ctx.columns.get("ledger_lines",
                                                                                                         set())]
    part.interpretation = ("preparer/approver ids blank or absent: sections 5-6 cannot attribute entries to people"
                           if governance else
                           "threshold: any of preparer_id/approver_id blank -> sections 5-6 degrade; both present here")
    return part


def part_period(ctx: Context) -> Part:
    part = Part(1, "period", "Period and postings after year-end")
    r = ctx.rows("period", "SELECT count() AS lines, uniqExact(entry_number) AS entries, "
                           "toString(min(posting_date)) AS first, toString(max(posting_date)) AS last FROM ledger_lines")[0]
    cal = ctx.calendar()
    fy = ctx.fiscal_year()
    after = ctx.rows("after_ye", f"SELECT toString(source) AS source, uniqExact(entry_number) AS entries, count() AS lines "
                                 f"FROM ledger_lines WHERE posting_date > toDate('{fy.end}') GROUP BY source "
                                 f"ORDER BY entries DESC, source")
    n_after = sum(int(x["entries"]) for x in after)
    part.lines.append(f"{int(r['lines']):,} lines, {int(r['entries']):,} entries, {r['first']} .. {r['last']}; "
                      f"fiscal year {fy.label} = {fy.start} .. {fy.end} ({cal.method}: {cal.evidence})")
    part.lines.append(f"entries after year-end {fy.end}: {n_after:,}"
                      + (" (" + ", ".join(f"{x['source']} {int(x['entries']):,}" for x in after) + ")" if after else ""))
    part.facts = {"lines": int(r["lines"]), "entries": int(r["entries"]), "first": r["first"], "last": r["last"],
                  "fy": fy.label, "fy_start": str(fy.start), "fy_end": str(fy.end), "entries_after_ye": n_after,
                  "after_ye_by_source": {x["source"]: int(x["entries"]) for x in after}}
    part.interpretation = (f"threshold: more than 0 entries after year-end -> the cut-off check (section 3) can see "
                           f"what was credited after {fy.end}" if n_after else
                           f"no entry after {fy.end}: sales reversed after year-end cannot be seen in this ledger")
    return part


def part_entities(ctx: Context) -> Part:
    part = Part(1, "entities", "Entities, sites, currencies")
    bits, facts = [], {}
    for col in ("company", "company_code"):
        if ctx.nonblank(col):
            vals = [x["v"] for x in ctx.rows("entities", f"SELECT DISTINCT toString({col}) AS v FROM ledger_lines "
                                                         f"WHERE {col} != '' ORDER BY v LIMIT 21")]
            facts[col] = vals
            bits.append(f"{col}: {len(vals) if len(vals) <= 20 else '20+'} ({', '.join(vals[:5])})")
        else:
            bits.append(f"{col}: not in the ledger")
    if ctx.has("staff", "site"):
        sites = [x["v"] for x in ctx.rows("sites", "SELECT DISTINCT trimBoth(site) AS v FROM staff WHERE v != '' "
                                                   "ORDER BY v")]
        facts["sites"] = sites
        bits.append(f"staff sites: {len(sites)}")
    else:
        bits.append("staff sites: no site column")
    ignored = (ctx.summary or {}).get("ledger", {}).get("ignored", [])
    currency = sorted(h for h in ignored if CURRENCY_HEADER.search(h))
    facts["currency_headers_ignored"] = currency
    bits.append("currency: " + (f"header(s) {currency} ignored by ingest: amounts are summed as one currency"
                                if currency else "no currency column (one currency assumed)"))
    part.lines.append("; ".join(bits))
    part.facts = facts
    n_entities = max(len(facts.get("company", [])), len(facts.get("company_code", [])))
    part.interpretation = ("more than one entity: limits, intercompany flows and fiscal calendars may differ per "
                           "entity; read them per entity" if n_entities > 1 else
                           "threshold: more than one entity or a currency column -> split before comparing; "
                           "one entity here")
    if currency:
        part.interpretation += "; a currency column was ignored: amounts across currencies are NOT comparable"
    return part


def part_sources(ctx: Context) -> Part:
    part = Part(1, "sources", "Sources with volumes and the role the finders gave them")
    rows = ctx.rows("sources", "SELECT toString(source) AS source, uniqExact(entry_number) AS entries, count() AS lines, "
                               "toFloat64(sum(debit)) AS value FROM ledger_lines GROUP BY source "
                               "ORDER BY entries DESC, source")
    roles = ctx.roles()
    emp = ctx.employee_roles()
    manual = ctx.lazy("manual_or_none", lambda: _try(ctx.manual_sources))
    total = sum(float(r["value"]) for r in rows) or 1.0
    customers = ctx.lazy("customers_or_none", lambda: _try(ctx.customers)) or {}
    by_source = Counter(r["source"] for r in ctx.lazy("rows_or_none", lambda: _try(ctx.entry_rows)) or []
                        if r["entry_number"] in customers)
    size = {r["source"]: int(r["entries"]) for r in rows}

    def role(s):
        out = []
        if by_source[s] >= 0.5 * size[s]:
            out.append("customers")
        if s in roles.invoice_sources:
            out.append("invoices")
        if s in roles.payment_sources:
            out.append("payments")
        if emp and s in emp.payroll_sources:
            out.append("payroll")
        if emp and s in emp.expense_sources:
            out.append("expense claims")
        if manual and s in manual:
            out.append("manual journals")
        return ", ".join(out) or "-"

    table = [[r["source"], f"{int(r['entries']):,}", f"{int(r['lines']):,}", _money(float(r["value"])),
              _pct(float(r["value"]) / total), role(r["source"])] for r in rows]
    part.lines += _table(["source", "entries", "lines", "debit value", "share", "role"], table)
    unplaced = [r["source"] for r in rows if role(r["source"]) == "-"]
    part.facts = {"sources": {r["source"]: {"entries": int(r["entries"]), "lines": int(r["lines"]),
                                            "value": round(float(r["value"]), 2), "role": role(r["source"])}
                              for r in rows},
                  "roles_method": roles.method, "unplaced": unplaced}
    part.interpretation = (f"threshold: a source no finder role covers is read only by the statement finders - "
                           f"{len(unplaced)} here ({', '.join(unplaced) or 'none'}): read a page of their memos by hand")
    return part


def _try(fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - a role column only
        return None


# ---------------------------------------------------------------- 2. reversals


def _reversal_pairs(rows: list[dict]) -> tuple[set[str], int]:
    """Entries taken back by a mirror entry (same amount, debited and credited accounts swapped) within
    REVERSAL_DAYS, both sides; and the number of pairs."""
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        if r["amount"] > 0:
            by_key[(r["amount"], frozenset(r["debited"]), frozenset(r["credited"]))].append(r)
    paired: set[str] = set()
    pairs = 0
    for (amount, debited, credited), items in by_key.items():  # each key pair is matched on its own: order-free
        if debited == credited:
            continue
        mirrors = sorted(by_key.get((amount, credited, debited), []), key=lambda r: (r["date"], r["entry_number"]))
        if not mirrors or sorted(debited) > sorted(credited):
            continue  # each unordered pair of keys once
        i = 0  # both sides in date order: each entry takes the earliest mirror left within the window
        for r in sorted(items, key=lambda r: (r["date"], r["entry_number"])):
            while i < len(mirrors) and (r["date"] - mirrors[i]["date"]).days > REVERSAL_DAYS:
                i += 1
            if i < len(mirrors) and (mirrors[i]["date"] - r["date"]).days <= REVERSAL_DAYS:
                paired.update((r["entry_number"], mirrors[i]["entry_number"]))
                pairs += 1
                i += 1
    return paired, pairs


def part_reversals(ctx: Context) -> Part:
    part = Part(2, "reversals", "Reversal / void pairing rate")
    rows = ctx.entry_rows()
    _need(bool(rows), "no entries")
    paired, pairs = _reversal_pairs(rows)
    ctx._memo["reversed"] = (paired, None)
    value = sum(r["amount"] for r in rows if r["entry_number"] in paired)
    total = sum(r["amount"] for r in rows) or 1.0
    memo = sum(1 for r in rows if any(w in r["memo"].lower() for w in MEMO_REVERSAL))
    share = len(paired) / len(rows)
    by_source = Counter(r["source"] for r in rows if r["entry_number"] in paired)
    part.lines.append(f"{pairs:,} mirror pairs ({len(paired):,} entries, {_pct(share)} of entries, "
                      f"{_pct(value / total)} of value) within {REVERSAL_DAYS} days; {memo:,} memos say "
                      f"reversal/void/cancel/correction/credit note")
    if by_source:
        part.lines.append("paired entries by source: " + ", ".join(f"{s} {n:,}" for s, n in
                                                                    sorted(by_source.items(), key=lambda x: (-x[1], x[0]))))
    if ctx.nonblank("status"):
        statuses = ctx.rows("status", "SELECT toString(status) AS s, uniqExact(entry_number) AS n FROM ledger_lines "
                                      "GROUP BY s ORDER BY n DESC, s")
        part.lines.append("status values: " + ", ".join(f"{x['s'] or '(blank)'} {int(x['n']):,}" for x in statuses))
        part.facts["status"] = {x["s"]: int(x["n"]) for x in statuses}
    part.facts.update({"pairs": pairs, "entries": len(paired), "share": round(share, 4),
                       "value_share": round(value / total, 4), "memo_labelled": memo,
                       "by_source": dict(sorted(by_source.items()))})
    part.interpretation = (f"{_pct(share)} reversed (threshold {REVERSAL_HIGH:.0%}): "
                           + ("ABOVE - many anomalies are corrected errors; every lead must be checked for a "
                              "reversal before a unit is spent" if share > REVERSAL_HIGH else
                              "below - reversals are rare; an anomaly is less likely an honest corrected error, "
                              "but still check its entry for a reversal"))
    return part


# ---------------------------------------------------------------- 3. month by month


def _month(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _streams(ctx: Context) -> dict:
    """Per entry kind, per month: values of the statement streams (reversed entries left out)."""
    types = ctx.types()
    rows = ctx.entry_rows()
    reversed_ = ctx.reversed_entries()
    expenses = types.of("expense")
    assets = types.of("asset") - types.cash - types.receivable
    fixed = {a for a in assets if FIXED_ASSET_WORDS.search(a)}
    repairs = {a for a in expenses if REPAIR_WORDS.search(a)}
    # writeoffs' rule: (asset credited, expense debited) pairs, minus the routine one per asset
    from auditclue.leads.writeoffs import ROUTINE_SHARE
    assets_wo = types.of("asset") - types.cash
    credits, pair_count = Counter(), Counter()
    for r in rows:
        for a in r["credited"] & assets_wo:
            credits[a] += 1
            for e in r["debited"] & expenses:
                pair_count[(a, e)] += 1
    flows = {p for p, n in pair_count.items() if n < ROUTINE_SHARE * credits[p[0]]}
    manual = ctx.lazy("manual_or_none", lambda: _try(ctx.manual_sources)) or set()
    out = {k: defaultdict(float) for k in ("revenue", "credit_notes", "fa_additions", "repairs", "writeoffs",
                                           "stock_gains", "manual")}
    daily = {k: defaultdict(float) for k in out}
    counts = {k: defaultdict(int) for k in out}  # entries per day
    for r in rows:
        if r["entry_number"] in reversed_:
            continue
        m = r["date"]
        vals = {}
        if r["revenue_net"] > 0:
            vals["revenue"] = r["revenue_net"]
        elif r["revenue_net"] < 0:
            vals["credit_notes"] = -r["revenue_net"]
        fa = sum(d for a, d, _ in r["legs"] if a in fixed)
        if fa > 0:
            vals["fa_additions"] = fa
        rm = sum(d - c for a, d, c in r["legs"] if a in repairs)
        if rm > 0:
            vals["repairs"] = rm
        hit = {e for a in r["credited"] & assets_wo for e in r["debited"] & expenses if (a, e) in flows}
        if hit:
            wo = sum(d - c for a, d, c in r["legs"] if a in hit)
            if wo > 0:
                vals["writeoffs"] = wo
        back = {e for a in r["debited"] & assets_wo for e in r["credited"] & expenses if (a, e) in flows}
        if back:  # the same flow the other way: a count gain or a write-off taken back raises profit
            gain = sum(c - d for a, d, c in r["legs"] if a in back)
            if gain > 0:
                vals["stock_gains"] = gain
        if r["source"] in manual and r["preparer_id"].upper() not in ("", "SYSTEM"):
            vals["manual"] = r["amount"]
        for k, v in vals.items():
            out[k][_month(m)] += v
            daily[k][m] += v
            counts[k][m] += 1
    return {"months": out, "daily": daily, "counts": counts, "fixed": sorted(fixed), "repairs": sorted(repairs),
            "flows": sorted(flows), "manual_sources": sorted(manual)}


STREAM_NAMES = {"revenue": "revenue", "credit_notes": "credit notes", "fa_additions": "fixed-asset additions",
                "repairs": "repairs/maintenance", "writeoffs": "inventory/asset write-offs",
                "stock_gains": "stock/asset gains on write-off accounts",
                "manual": "manual journals"}
# what rises when books are cooked at year-end; write-off LOSSES are not among them (a year-end stock count produces
# them honestly, and they lower profit) - they are shown in the table only
STREAM_SIGNALS = ("revenue", "fa_additions", "stock_gains", "manual")


def part_months(ctx: Context) -> Part:
    part = Part(3, "months", "Month by month")
    types = ctx.types()
    _need(bool(types.of("revenue") or types.of("expense")), "no revenue or expense account could be typed")
    fy = ctx.fiscal_year()
    s = ctx.lazy("streams", lambda: _streams(ctx))
    months = sorted({_month(r["date"]) for r in ctx.entry_rows()})
    header = ["month"] + [STREAM_NAMES[k] for k in s["months"]]
    table = [[m] + [_money(s["months"][k].get(m, 0.0)) for k in s["months"]] for m in months]
    part.lines += _table(header, table)
    part.lines.append(f"accounts: fixed assets {s['fixed'] or 'none by name'}; repairs {s['repairs'] or 'none by name'}; "
                      f"write-off flows {len(s['flows'])}; manual-journal sources {s['manual_sources'] or 'none found'}"
                      f" (account types: {types.method})")
    # concentration in the last fiscal month and in its last five days
    fy_months = [p for p in ctx.calendar().periods("month") if fy.start <= p.start <= fy.end]
    last = fy_months[-1]
    cut = fy.end - timedelta(days=LAST_DAYS - 1)
    expected = LAST_DAYS / ((fy.end - fy.start).days + 1)
    conc, fired = [], []
    facts = {}
    for k in s["months"]:
        per = [s["months"][k].get(p.label, 0.0) for p in fy_months]
        total = sum(per)
        if total <= 0:
            conc.append([STREAM_NAMES[k], "0", "-", "-"])
            facts[k] = None
            continue
        others = [v for v in per[:-1]]
        med = statistics.median(others) if others else 0.0
        ratio = per[-1] / med if med > 0 else None
        tail = sum(v for d, v in s["daily"][k].items() if cut <= d <= fy.end) / total
        # a value spike counts only when the number of entries behind it is itself unlikely by chance: one large
        # entry is a lead for the finders, not a world
        n_fy = sum(n for d, n in s["counts"][k].items() if fy.start <= d <= fy.end)
        n_last = sum(n for d, n in s["counts"][k].items() if last.start <= d <= last.end)
        n_tail = sum(n for d, n in s["counts"][k].items() if cut <= d <= fy.end)
        p_last = chance(n_last, n_fy * last.days / ((fy.end - fy.start).days + 1))
        p_tail = chance(n_tail, n_fy * expected)
        flag = ((ratio is not None and ratio > SPIKE_RATIO and p_last < SPIKE_CHANCE)
                or (tail > LAST_DAYS_FACTOR * expected and p_tail < SPIKE_CHANCE))
        if flag and k in STREAM_SIGNALS:
            fired.append(STREAM_NAMES[k])
        facts[k] = {"fy_total": round(total, 2), "last_month_vs_median": None if ratio is None else round(ratio, 3),
                    "last5_share": round(tail, 4), "entries": n_fy, "entries_last_month": n_last,
                    "entries_last5": n_tail, "chance_last_month": round(p_last, 6), "chance_last5": round(p_tail, 6)}
        conc.append([STREAM_NAMES[k], _money(total), f"{n_fy:,}",
                     ("-" if ratio is None else f"{ratio:.2f}x") + f" ({n_last} entries, p={p_last:.2g})",
                     f"{tail:.1%} (x{tail / expected:.1f}; {n_tail} entries, p={p_tail:.2g})"])
    part.lines.append("")
    part.lines += _table(["stream", f"{fy.label} total", "entries", f"{last.label} vs median month",
                          f"last {LAST_DAYS} days share (x expected)"], conc)
    part.facts = {"months": {k: {m: round(v, 2) for m, v in sorted(s["months"][k].items())} for k in s["months"]},
                  "concentration": facts, "fired": fired, "fixed_accounts": s["fixed"],
                  "repair_accounts": s["repairs"], "manual_sources": s["manual_sources"]}
    part.interpretation = (f"threshold: last month > {SPIKE_RATIO:g}x the median month or last-{LAST_DAYS}-days share "
                           f"> {LAST_DAYS_FACTOR:g}x {expected:.1%}, with the entry count behind it at p < "
                           f"{SPIKE_CHANCE:g}: "
                           + (f"FIRED for {', '.join(fired)} - year-end statement pressure" if fired
                              else "no year-end spike in revenue, asset additions, stock gains or manual journals")
                           + "; write-off losses are shown only (a year-end count produces them honestly)")
    for k in STREAM_SIGNALS:
        if facts.get(k) is None:
            part.signals.append(Signal(f"s3.{k}_year_end", "books", None, f"{STREAM_NAMES[k]}: none in the ledger"))
        else:
            part.signals.append(Signal(f"s3.{k}_year_end", "books", STREAM_NAMES[k] in fired,
                                       f"{STREAM_NAMES[k]} concentrated at year-end"))
    return part


def part_capex(ctx: Context) -> Part:
    part = Part(3, "capex", "Fixed-asset additions against repairs (Q4 vs Q1-Q3)")
    s = ctx.lazy("streams", lambda: _streams(ctx))
    _need(bool(s["fixed"]) and bool(s["repairs"]), "no account named as fixed assets and/or repairs/maintenance "
                                                   f"(fixed: {s['fixed'] or 'none'}; repairs: {s['repairs'] or 'none'})")
    fy = ctx.fiscal_year()
    quarters = [p for p in ctx.calendar().periods("quarter") if fy.start <= p.start <= fy.end]
    _need(len(quarters) == 4, f"fiscal year {fy.label} has {len(quarters)} quarters in the ledger")

    def total(k, ps):
        return sum(v for d, v in s["daily"][k].items() if any(p.start <= d <= p.end for p in ps))

    fa_q4, rm_q4 = total("fa_additions", quarters[3:]), total("repairs", quarters[3:])
    fa_q13, rm_q13 = total("fa_additions", quarters[:3]), total("repairs", quarters[:3])
    _need(rm_q4 > 0 and rm_q13 > 0, "no repairs booked in Q4 or in Q1-Q3")
    q4, q13 = fa_q4 / rm_q4, fa_q13 / rm_q13
    jump = q4 / q13 if q13 > 0 else None
    part.lines.append(f"additions/repairs: Q4 {q4:.2f} ({_money(fa_q4)} / {_money(rm_q4)}), Q1-Q3 {q13:.2f} "
                      f"({_money(fa_q13)} / {_money(rm_q13)})" + (f"; jump {jump:.2f}x" if jump else ""))
    fired = (jump is None and fa_q4 > 0) or (jump is not None and jump > CAPEX_JUMP)
    part.facts = {"q4": round(q4, 4), "q1_q3": round(q13, 4), "jump": None if jump is None else round(jump, 4)}
    part.interpretation = (f"threshold: Q4 ratio > {CAPEX_JUMP:g}x the Q1-Q3 ratio -> costs may be booked as assets "
                           f"at year-end: {'FIRED' if fired else 'not reached'}")
    part.signals.append(Signal("s3.capex_vs_repairs", "books", bool(fired), "Q4 additions jump against repairs"))
    return part


def part_cutoff(ctx: Context) -> Part:
    part = Part(3, "cutoff", "Year-end sales credited in the following month")
    from auditclue.leads.period_shift import AMOUNT_TOL
    customers = ctx.customers()
    _need(bool(customers), "no customer list, or no memo names a customer")
    fy = ctx.fiscal_year()
    rows = [r for r in ctx.entry_rows() if r["entry_number"] in customers and r["revenue_net"] != 0]
    sales: dict[str, list[dict]] = defaultdict(list)
    notes: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        (sales if r["revenue_net"] > 0 else notes)[customers[r["entry_number"]][0]].append(r)
    months = [p for p in ctx.calendar().periods("month") if fy.start <= p.start <= fy.end]
    last_day = max(r["date"] for r in ctx.entry_rows())

    def credited(p: books.Period) -> tuple[float, float, int, list]:
        """(month's revenue, credit notes within CUTOFF_DAYS after it matching a sale of that month, count, top)."""
        revenue = sum(r["revenue_net"] for rs in sales.values() for r in rs if p.start <= r["date"] <= p.end)
        matched, n, who = 0.0, 0, Counter()
        for cust, cns in notes.items():
            month_sales = [r["revenue_net"] for r in sales.get(cust, []) if p.start <= r["date"] <= p.end]
            if not month_sales:
                continue
            for cn in cns:
                if p.end < cn["date"] <= p.end + timedelta(days=CUTOFF_DAYS):
                    v = -cn["revenue_net"]
                    if any(abs(v - s) <= AMOUNT_TOL * s for s in month_sales):
                        matched += v
                        n += 1
                        who[customers[cn["entry_number"]][1]] += v
        return revenue, matched, n, who.most_common(3)

    _need(last_day > fy.end, f"no entry after {fy.end}: what was credited after year-end is not in this ledger")
    rev, matched, n, top = credited(months[-1])
    _need(rev > 0, f"no customer revenue in {months[-1].label}")
    share = matched / rev
    base = [credited(p) for p in months[:-1]]
    base_shares = [m / r for r, m, _, _ in base if r > 0]
    med = statistics.median(base_shares) if base_shares else 0.0
    part.lines.append(f"{n} credit note(s) within {CUTOFF_DAYS} days after {fy.end} match a {months[-1].label} sale of "
                      f"the same customer (amount within {AMOUNT_TOL:.0%}): {_money(matched)} = {_pct(share)} of "
                      f"{months[-1].label} revenue; other months' median {_pct(med)}"
                      + ("; top: " + ", ".join(f"{c} {_money(v)}" for c, v in top) if top else ""))
    fired = share >= CUTOFF_MIN_SHARE and share > CUTOFF_FACTOR * med
    part.facts = {"matched": round(matched, 2), "count": n, "share": round(share, 4), "median_other": round(med, 4)}
    part.interpretation = (f"threshold: share > {CUTOFF_FACTOR:g}x the other months' median and >= "
                           f"{CUTOFF_MIN_SHARE:.0%}: {'FIRED - sales pulled into the year and taken back' if fired else 'not reached'}")
    part.signals.append(Signal("s3.yearend_credited", "books", fired, "year-end sales credited after year-end"))
    return part


# ---------------------------------------------------------------- 4. payees in no list


def part_payees(ctx: Context) -> Part:
    part = Part(4, "payees", "Payees in no master list")
    _need(ctx.has("entries", "entry_number", "memo", "source") and ctx.has("ledger_lines", "account", "credit"),
          "no entries/ledger lines with memo and accounts")
    data = ctx.payments()
    _need(bool(data["rows"]), "no payment (cash-crediting entry) found" + (f": {data['notes'][0]}" if data["notes"]
                                                                           else ""))
    from auditclue.leads.unregistered_payee import norm
    sweep = ctx.sweep()
    unexplained = [r for r in sweep if r["lookalike"] is None]
    person = [r for r in unexplained if r["preparers"] and any(p.upper() != "SYSTEM" for p in r["preparers"])]
    # task 52: unregistered payees already a lead (self-approved outside delegation, or above the approver's limit)
    # are left out of the sweep but are the strongest cash evidence: they count for the signal
    groups = {norm(r["payee"]) for r in data["rows"] if r["payee"] and r["registered"] is None}
    flagged = len(groups) - len(sweep)
    roles = ctx.roles()
    emp = ctx.employee_roles()
    # task 52: payroll and expense claims are no wires: they would dilute the share with the whole company's pay
    routine = {*roles.payment_sources, *(emp.payroll_sources if emp else []), *(emp.expense_sources if emp else [])}
    manual = [r for r in data["rows"] if r["source"] not in routine]
    manual_value = sum(float(r["amount"]) for r in manual)
    to_unreg = sum(float(r["amount"]) for r in manual
                   if r.get("payee") and r.get("registered") is None and r.get("explained") is None)
    share = to_unreg / manual_value if manual_value else None
    value = sum(r["total"] for r in unexplained)
    part.lines.append(f"{len(sweep)} unregistered payee(s) that are no lead; {len(unexplained)} unexplained by the "
                      f"records ({_money(value)}, {len(person)} with a person preparer); {flagged} already a lead "
                      f"(self-approved or above the limit); share of the payments outside the invoice-settling, "
                      f"payroll and expense-claim sources that goes to unregistered payees the records do not explain: "
                      f"{_pct(share)} of {_money(manual_value)}")
    if unexplained:
        part.lines += _table(["payee", "payments", "total", "preparers", "first entry"],
                             [[r["name"], r["payments"], _money(r["total"]), ", ".join(r["preparers"]) or "-",
                               r["first_entry_id"]] for r in unexplained[:5]])
    part.facts = {"sweep": len(sweep), "unexplained": len(unexplained), "unexplained_value": round(value, 2),
                  "person_prepared": len(person), "already_leads": flagged,
                  "manual_wire_value": round(manual_value, 2),
                  "manual_wire_unregistered_share": None if share is None else round(share, 4),
                  "top": [r["name"] for r in unexplained[:5]]}
    ctx._memo.setdefault("anomalies", ({}, None))[0]["unregistered_payee"] = {e for r in unexplained
                                                                              for e in r["entry_ids"]}
    broad = len(unexplained) > PAYEE_SWEEP_MAX
    part.interpretation = (f"{len(unexplained)} unexplained (threshold: more than {PAYEE_SWEEP_MAX}: do not sweep "
                           f"broadly) - " + ("MORE than 30: do not sweep broadly; sweep only person-prepared, repeat "
                                             "payees" if broad else "a T4 sweep of all of them fits a budget"))
    n, need = ctx.size(), _scaled(PAYEE_SIGNAL, 2, ctx.size())
    count = len(unexplained) + flagged
    part.signals.append(Signal("s4.unexplained_payees", "cash", count >= need,
                               f">= {need} unregistered payees unexplained or already a lead",
                               "" if count >= need else _short(count, need, "unregistered payee(s)", n)))
    wire_why = "" if share is None or share >= MANUAL_WIRE_SHARE else (
        f"not present: no payment outside the invoice, payroll and expense sources goes to an unexplained "
        f"unregistered payee" if not to_unreg else f"{_pct(share)} of {_money(manual_value)}, below "
                                                   f"{MANUAL_WIRE_SHARE:.0%}")
    part.signals.append(Signal("s4.manual_wire_share", "cash", None if share is None else share >= MANUAL_WIRE_SHARE,
                               f">= {MANUAL_WIRE_SHARE:.0%} of non-invoice, non-payroll payments to unregistered "
                               f"payees", wire_why))
    return part


# ---------------------------------------------------------------- 5. duplicates and limits


def part_duplicates(ctx: Context) -> Part:
    from auditclue.leads import counterparty_cte
    part = Part(5, "duplicates", "Duplicate invoice amounts per supplier")
    roles = ctx.roles()
    _need(bool(roles.invoice_sources), "no invoice source identified (no supplier list, or no payment links)")
    rows = ctx.rows("duplicates", f"""
WITH {counterparty_cte(ctx.db)}
SELECT supplier_id, any(supplier_name) AS name, toFloat64(amount) AS amount,
       arraySort(groupArray((toString(posting_date), entry_number, document_number))) AS items
FROM cp_entries WHERE source IN {sql_list(roles.invoice_sources)} AND amount > 0
GROUP BY supplier_id, amount HAVING count() >= 2 ORDER BY supplier_id, amount""")
    reversed_ = ctx.lazy("reversed_or_empty", lambda: _try(ctx.reversed_entries) or set())
    groups, control, same_doc = [], 0, 0
    flagged: set[str] = set()
    for r in rows:
        items = [(date.fromisoformat(d), e, doc) for d, e, doc in r["items"] if e not in reversed_]
        gaps = [((b[0] - a[0]).days, a, b) for a, b in zip(items, items[1:])]
        close = [(a, b) for g, a, b in gaps if g <= DUPLICATE_DAYS]
        control += sum(1 for g, _, _ in gaps if DUPLICATE_DAYS < g <= 2 * DUPLICATE_DAYS)
        if not close:
            continue
        same_doc += sum(1 for a, b in close if a[2] and a[2] == b[2])
        flagged.update(x[1] for pair in close for x in pair)
        groups.append({"supplier": f"{r['name']} ({r['supplier_id']})", "amount": r["amount"], "pairs": len(close),
                       "first": close[0][0][1]})
    pairs = sum(g["pairs"] for g in groups)
    excess = sum(g["amount"] * g["pairs"] for g in groups)
    ratio = pairs / control if control else None
    part.lines.append(f"{pairs} same-supplier same-amount invoice pair(s) within {DUPLICATE_DAYS} days ({same_doc} with "
                      f"the same document number; excess {_money(excess)}), against {control} pair(s) "
                      f"{DUPLICATE_DAYS + 1}-{2 * DUPLICATE_DAYS} days apart; ratio "
                      f"{('%.2f' % ratio) if ratio is not None else 'n/a'} (reversed entries left out)")
    if groups:
        top = sorted(groups, key=lambda g: (-g["amount"] * g["pairs"], g["supplier"]))[:5]
        part.lines += _table(["supplier", "amount", "pairs", "first entry"],
                             [[g["supplier"], _money(g["amount"]), g["pairs"], g["first"]] for g in top])
    need = _scaled(DUPLICATE_MIN, 2, ctx.size())
    fired = pairs >= need and (ratio is None or ratio >= DUPLICATE_RATIO)
    part.facts = {"pairs": pairs, "control_pairs": control, "same_document": same_doc, "excess": round(excess, 2),
                  "ratio": None if ratio is None else round(ratio, 4)}
    part.interpretation = (f"threshold: {need}+ close pairs (scaled to {ctx.size():,} entries) and at least {DUPLICATE_RATIO:g}x the pairs one "
                           f"window later (a repeat price has no peak at short gaps): "
                           f"{'FIRED - invoices entered twice' if fired else 'not reached'}; the duplicate_payment "
                           f"finder checks which were paid twice")
    dup_why = "" if fired else (_short(pairs, need, "close same-amount pair(s)", ctx.size()) if pairs < need else
                                f"{pairs} close pairs but only {ratio:.2f}x the pairs one window later "
                                f"(needs {DUPLICATE_RATIO:g}x): a repeat price, not a peak")
    part.signals.append(Signal("s5.duplicates", "cash", fired, "same-amount invoices of one supplier bunch at short gaps",
                               dup_why))
    ctx._memo.setdefault("anomalies", ({}, None))[0]["duplicate"] = flagged
    return part


def part_limits(ctx: Context) -> Part:
    from auditclue.leads import approver_limits, ids_literal
    part = Part(5, "limits", "Orders and claims just below approval limits")
    _need(ctx.has("entries", "approver_id"), "no approver id in the ledger")
    _need(ctx.has("authority_matrix", "title", "approval_limit") and ctx.has("staff", "person_id", "title"),
          "no authority matrix or staff titles")
    ids, limits = approver_limits(ctx.people)
    _need(bool(ids), "no approver has a finite positive limit in the authority matrix")
    roles = ctx.roles()
    lim = f"transform(approver_id, {ids_literal(ids)}, CAST([{', '.join(repr(x) for x in limits)}] AS Array(Float64)), 0.)"
    rows = ctx.rows("limits", f"""
SELECT toString(source) AS source,
       countIf(toFloat64(amount) >= {BAND_LOW} * L AND toFloat64(amount) < L) AS band,
       countIf(toFloat64(amount) >= {CONTROL_LOW} * L AND toFloat64(amount) < {BAND_LOW} * L) AS control
FROM (SELECT source, amount, {lim} AS L FROM entries WHERE source NOT IN {sql_list(roles.payment_sources)})
WHERE L > 0 GROUP BY source ORDER BY band DESC, source""")
    band = sum(int(r["band"]) for r in rows)
    control = sum(int(r["control"]) for r in rows)
    ratio = band / control if control else None
    clusters = {"band": 0, "control": 0}
    in_band: set[str] = set()
    sup = ctx.suppliers()
    if sup:
        banded = ctx.rows("limit_band", f"""
SELECT entry_number, toString(posting_date) AS d, approver_id,
       if(toFloat64(amount) >= {BAND_LOW} * L, 'band', 'control') AS which FROM
  (SELECT entry_number, posting_date, approver_id, amount, {lim} AS L FROM entries
   WHERE source NOT IN {sql_list(roles.payment_sources)})
WHERE L > 0 AND toFloat64(amount) >= {CONTROL_LOW} * L AND toFloat64(amount) < L ORDER BY d, entry_number""")
        reversed_ = ctx.lazy("reversed_or_empty", lambda: _try(ctx.reversed_entries) or set())
        groups = defaultdict(list)
        for b in banded:
            if b["entry_number"] in sup and b["entry_number"] not in reversed_:
                groups[(b["which"], sup[b["entry_number"]][0], b["approver_id"])].append(
                    (date.fromisoformat(b["d"]), b["entry_number"]))
        for (which, _, _), items in groups.items():
            close = [(a, b) for a, b in zip(items, items[1:]) if (b[0] - a[0]).days <= CLUSTER_DAYS]
            if close:
                clusters[which] += 1
                if which == "band":
                    in_band.update(x[1] for pair in close for x in pair)
    ctx._memo.setdefault("anomalies", ({}, None))[0]["near_limit"] = in_band
    part.lines.append(f"entries in [{BAND_LOW:.0%}, 100%) of the approver's limit: {band:,}; in [{CONTROL_LOW:.0%}, "
                      f"{BAND_LOW:.0%}): {control:,}; ratio {('%.2f' % ratio) if ratio is not None else 'n/a'}; "
                      f"supplier/approver clusters within {CLUSTER_DAYS} days: {clusters['band']} just below, "
                      f"{clusters['control']} in the band below")
    if rows:
        part.lines += _table(["source", "just below", "band below"],
                             [[r["source"], int(r["band"]), int(r["control"])] for r in rows[:6]])
    band_min = _scaled(BAND_MIN, 3, ctx.size())
    fired = ((ratio is not None and ratio >= BAND_RATIO and band >= band_min)
             or (clusters["band"] >= CLUSTER_SIGNAL and clusters["band"] >= BAND_RATIO * max(1, clusters["control"])))
    part.facts = {"band": band, "control": control, "ratio": None if ratio is None else round(ratio, 4),
                  "clusters": clusters["band"], "control_clusters": clusters["control"]}
    part.interpretation = (f"threshold: just-below / band-below >= {BAND_RATIO:g} with {band_min}+ entries, or "
                           f"{CLUSTER_SIGNAL}+ clusters and {BAND_RATIO:g}x the clusters in the band below -> splitting "
                           f"under limits: {'FIRED' if fired else 'not reached'}; claim caps written only in a policy "
                           f"text are not covered here (expense_claims finds them)")
    lim_why = "" if fired else (_short(band, band_min, "entries just below a limit", ctx.size()) if band < band_min
                                else "too few rows to compare: no entry in the band below" if ratio is None else
                                f"{band} just below against {control} in the band below (ratio {ratio:.2f}, needs "
                                f"{BAND_RATIO:g}): no pile-up")
    part.signals.append(Signal("s5.near_limit", "cash", fired, "entries pile up just below approval limits", lim_why))
    return part


# ---------------------------------------------------------------- 6. people


def part_pairs(ctx: Context) -> Part:
    part = Part(6, "pairs", "Preparer-approver pairs far above expectation")
    _need(ctx.nonblank("preparer_id") and ctx.nonblank("approver_id"), "preparer or approver id blank in the ledger")
    rows = ctx.rows("pairs", """
SELECT toString(source) AS source, preparer_id AS p, approver_id AS a, count() AS n
FROM entries WHERE preparer_id != '' AND approver_id != '' AND preparer_id != approver_id
  AND upper(preparer_id) != 'SYSTEM' AND upper(approver_id) != 'SYSTEM'
GROUP BY source, p, a ORDER BY source, p, a""")
    _need(bool(rows), "no entry has a person preparer and a different person approver")
    # expected per source: n(p, s) * n(a, s) / N(s) - routine clerk/supervisor pairs inside one source are expected
    np_, na, ns = Counter(), Counter(), Counter()
    for r in rows:
        np_[(r["source"], r["p"])] += int(r["n"])
        na[(r["source"], r["a"])] += int(r["n"])
        ns[r["source"]] += int(r["n"])
    pairs = defaultdict(lambda: [0, 0.0])
    for r in rows:
        k = (r["p"], r["a"])
        pairs[k][0] += int(r["n"])
        pairs[k][1] += np_[(r["source"], r["p"])] * na[(r["source"], r["a"])] / ns[r["source"]]
    table, hot = [], []
    for (p, a), (n, exp) in pairs.items():
        lift = n / exp if exp else 0.0
        person = ctx.people.by_id(p)
        line = bool(person and person.manager_id == a)
        if n >= PAIR_MIN and lift >= PAIR_LIFT and not line:
            hot.append((p, a))
        table.append((lift, n, p, a, exp, line))
    table.sort(key=lambda t: (-t[0], -t[1], t[2], t[3]))
    routed = _routed_pairs(ctx)
    part.lines.append(f"{len(pairs):,} preparer/approver pairs; {len(hot)} with {PAIR_MIN}+ entries and lift >= "
                      f"{PAIR_LIFT:g} against the same sources' volumes, approver not the preparer's line manager "
                      f"(lift grows with company size: listed, not scored)")
    part.lines += _table(["preparer", "approver", "entries", "expected", "lift", "line manager"],
                         [[ctx.people.describe(p), ctx.people.describe(a), n, f"{e:.1f}", f"{lf:.1f}",
                           "yes" if ln else "no"] for lf, n, p, a, e, ln in [t for t in table if t[1] >= PAIR_MIN][:5]])
    if routed is None:
        part.lines.append("routing of flagged entries: not available (no entries flagged in sections 4-6)")
    else:
        part.lines.append(f"routing: {len(routed['tested'])} preparer(s) with {PAIR_ANOMALIES}+ entries flagged in "
                          f"sections 4-6; {len(routed['fired'])} route them to one approver beyond that preparer's own "
                          f"routine in the same sources (p < {SPIKE_CHANCE:g})")
        if routed["fired"]:
            part.lines += _table(["preparer", "approver", "flagged", "expected", "p"],
                                 [[ctx.people.describe(p), ctx.people.describe(a), k, f"{e:.1f}", f"{pv:.2g}"]
                                  for p, a, k, e, pv in routed["fired"][:5]])
    part.facts = {"pairs": len(pairs), "hot": [list(h) for h in sorted(hot)],
                  "routed": None if routed is None else [[p, a, k] for p, a, k, _, _ in routed["fired"]]}
    fired = bool(routed and routed["fired"])
    part.interpretation = (f"threshold: a preparer's flagged entries ({PAIR_ANOMALIES}+) going to one approver at "
                           f"p < {SPIKE_CHANCE:g} given where that preparer's other entries of the same source and amount tier "
                           f"go -> "
                           f"two people acting together: "
                           + ("not available" if routed is None else
                              f"FIRED ({len(routed['fired'])}); look at both people" if fired else "not reached"))
    if routed is None:
        part.signals.append(Signal("s6.pair_routing", "group", None, "not available: nothing flagged in sections 4-6"))
    else:
        part.signals.append(Signal("s6.pair_routing", "group", fired,
                                   "a preparer routes flagged entries to one approver"))
    return part


def _routed_pairs(ctx: Context) -> dict | None:
    """For each preparer with PAIR_ANOMALIES+ entries flagged by sections 4-6 (unexplained payees, close duplicates,
    clusters just below a limit, self-approval outside delegation - self-approved entries themselves left out), the
    approver who got k of them against the expectation from where the preparer's entries go in each entry's own
    source and amount tier (above how many authority-matrix limits; all their entries there, flagged included:
    conservative). Fired when chance(k, expected) < SPIKE_CHANCE."""
    flagged_sets: dict[str, set[str]] = ctx._memo.get("anomalies", ({}, None))[0]
    flagged = set().union(*flagged_sets.values()) if flagged_sets else set()
    if not flagged:
        return None
    rows = ctx.rows("pair_routing", "SELECT entry_number, toString(source) AS source, preparer_id AS p, "
                                    "approver_id AS a, toFloat64(amount) AS amount FROM entries WHERE preparer_id != '' AND approver_id != '' "
                                    "AND preparer_id != approver_id AND upper(preparer_id) != 'SYSTEM' "
                                    "AND upper(approver_id) != 'SYSTEM' ORDER BY entry_number")
    per_prep = Counter(r["p"] for r in rows if r["entry_number"] in flagged)
    tested = sorted(p for p, n in per_prep.items() if n >= PAIR_ANOMALIES)
    if not tested:
        return {"tested": [], "fired": []}
    keep = set(tested)
    # approvals are routed by amount: the tier is the number of authority-matrix limits the amount exceeds
    limits = [float(x) for x in ctx.people.limits()]

    def cell(r):
        return r["p"], r["source"], sum(1 for x in limits if r["amount"] > x)

    route: dict[tuple, Counter] = defaultdict(Counter)
    for r in rows:
        if r["p"] in keep:
            route[cell(r)][r["a"]] += 1
    got: dict[tuple, int] = Counter()
    expected: dict[tuple, float] = defaultdict(float)
    for r in rows:
        if r["p"] in keep and r["entry_number"] in flagged:
            got[(r["p"], r["a"])] += 1
            dist = route[cell(r)]
            total = sum(dist.values())
            for a, n in dist.items():
                expected[(r["p"], a)] += n / total
    fired = []
    for (p, a), k in sorted(got.items()):
        if k >= PAIR_ANOMALIES:
            pv = chance(k, expected[(p, a)])
            if pv < SPIKE_CHANCE:
                fired.append((p, a, k, expected[(p, a)], pv))
    fired.sort(key=lambda x: (x[4], -x[2], x[0], x[1]))
    return {"tested": tested, "fired": fired}


def part_self(ctx: Context) -> Part:
    from auditclue.leads.unregistered_payee import covered, is_person
    part = Part(6, "self", "Self-approvals outside delegation")
    _need(ctx.nonblank("preparer_id") and ctx.nonblank("approver_id"), "preparer or approver id blank in the ledger")
    windows, why = ctx.windows()
    rows = ctx.rows("self_approval", "SELECT entry_number, toString(posting_date) AS posting_date, "
                                     "toString(source) AS source, preparer_id, toFloat64(amount) AS amount FROM entries "
                                     "WHERE preparer_id != '' AND preparer_id = approver_id ORDER BY entry_number")
    outside = [r for r in rows if is_person(ctx.people, r["preparer_id"])
               and not covered(windows, r["preparer_id"], r["posting_date"])]
    by = defaultdict(lambda: [0, 0.0])
    for r in outside:
        by[r["preparer_id"]][0] += 1
        by[r["preparer_id"]][1] += r["amount"]
    part.lines.append(f"{len(rows):,} self-approved entries; {len(outside):,} outside every delegation "
                      f"({_money(sum(r['amount'] for r in outside))}) by {len(by)} person(s)"
                      + (f" - {why}, so none is covered" if why else ""))
    top = sorted(by.items(), key=lambda kv: (-kv[1][1], kv[0]))[:5]
    if top:
        part.lines += _table(["person", "entries", "value"], [[ctx.people.describe(p), n, _money(v)]
                                                             for p, (n, v) in top])
    part.facts = {"self_approved": len(rows), "outside": len(outside), "people": sorted(by)}
    ctx._memo.setdefault("anomalies", ({}, None))[0]["self_approval"] = {r["entry_number"] for r in outside}
    need = _scaled(SELF_SIGNAL, 2, ctx.size())
    part.interpretation = (f"threshold: {need}+ entries outside delegation (scaled to {ctx.size():,} entries) -> a "
                           f"control is bypassed: {'FIRED' if len(outside) >= need else 'not reached'}"
                           + ("; the delegation register is missing or unreadable, so routine covered "
                              "self-approval is counted too" if why else ""))
    part.signals.append(Signal("s6.self_approval", "cash", len(outside) >= need,
                               f">= {need} self-approvals outside delegation",
                               "" if len(outside) >= need else _short(len(outside), need,
                                                                      "self-approval(s) outside delegation", ctx.size())))
    return part


def part_senior(ctx: Context) -> Part:
    part = Part(6, "senior", "Senior titles preparing manual journals")
    _need(ctx.nonblank("preparer_id"), "preparer id blank in the ledger")
    senior, rule = ctx.senior_ids()
    manual = ctx.manual_sources()
    _need(bool(manual), "no manual-journal source (every source names parties or a system preparer)")
    fy = ctx.fiscal_year()
    months = [p for p in ctx.calendar().periods("month") if fy.start <= p.start <= fy.end]
    last = months[-1]
    rows = [r for r in ctx.entry_rows() if r["source"] in manual and r["preparer_id"].upper() not in ("", "SYSTEM")]
    mine = [r for r in rows if r["preparer_id"] in senior]
    by = defaultdict(lambda: [0, 0.0, 0])
    for r in mine:
        b = by[r["preparer_id"]]
        b[0] += 1
        b[1] += r["amount"]
        b[2] += int(last.start <= r["date"] <= last.end)
    value_all = sum(r["amount"] for r in rows) or 1.0
    value = sum(r["amount"] for r in mine)
    part.lines.append(f"{len(mine)} of {len(rows):,} manual journals ({_pct(value / value_all)} of their value) "
                      f"prepared by {len(by)} senior person(s) [{rule}]")
    if by:
        part.lines += _table(["person", "journals", "value", f"in {last.label}"],
                             [[ctx.people.describe(p), n, _money(v), d]
                              for p, (n, v, d) in sorted(by.items(), key=lambda kv: (-kv[1][1], kv[0]))[:5]])
    part.facts = {"senior_journals": len(mine), "value_share": round(value / value_all, 4), "people": sorted(by)}
    fired = len(mine) >= SENIOR_SIGNAL
    part.interpretation = (f"threshold: {SENIOR_SIGNAL}+ manual journals keyed by senior people -> management "
                           f"override possible: {'FIRED' if fired else 'not reached'} ({len(mine)})")
    part.signals.append(Signal("s6.senior_journals", "books", fired, "senior people key manual journals"))
    part.signals.append(Signal("s6.senior_journals", "group", fired, "senior people key manual journals"))
    return part


# ---------------------------------------------------------------- 7. payroll


def _staff_columns(ctx: Context, patterns: tuple[re.Pattern, ...], exclude: re.Pattern) -> list[str]:
    """Task 52: staff columns that mean it, the most specific pattern first (then by name), never one that only
    names something next to it (a bank's name, a leave balance)."""
    cols = sorted(ctx.columns.get("staff", set()))
    out: list[str] = []
    for pattern in patterns:
        out += [c for c in cols if pattern.search(c) and not exclude.search(c) and c not in out]
    return out


def part_shared_bank(ctx: Context) -> Part:
    part = Part(7, "shared_bank", "Payroll: shared bank accounts")
    _need("staff" in ctx.columns, "no staff directory")
    cols = _staff_columns(ctx, BANK_COLUMNS, BANK_NOT)
    col = cols[0] if cols else None
    _need(col is not None, "the staff directory has no bank-account column (columns: "
                           f"{', '.join(sorted(ctx.columns['staff']))}); bank details come only with a payslip request")
    rows = ctx.rows("shared_bank", f"SELECT replaceRegexpAll(upper(`{col}`), '[^A-Z0-9]', '') AS acct, "
                                   f"arraySort(groupUniqArray(person_id)) AS ids FROM staff WHERE acct != '' "
                                   f"GROUP BY acct HAVING length(ids) > 1 ORDER BY acct")
    people = sorted({i for r in rows for i in r["ids"]})
    part.lines.append(f"{len(rows)} bank account(s) shared by {len(people)} staff (column {col!r})")
    part.facts = {"shared": len(rows), "people": people}
    part.interpretation = (f"threshold: any shared account -> pay may be routed to one person: "
                           f"{'FIRED' if rows else 'none'}")
    part.signals.append(Signal("s7.shared_bank", "cash", bool(rows), "staff share a bank account",
                               "" if rows else f"not present: every account in {col!r} is one person's"))
    return part


def part_after_leave(ctx: Context) -> Part:
    from auditclue.registers import day_order, parse_date
    part = Part(7, "after_leave", "Payroll: pay after the leave date")
    _need("staff" in ctx.columns, "no staff directory")
    # task 52: the first leave column (most specific first) whose values are dates, read in their own day/month
    # order (the ledger's when they do not show it), never a leave balance or a yes/no flag
    col, values = None, []
    for c in _staff_columns(ctx, LEAVE_COLUMNS, LEAVE_NOT):
        rows = ctx.rows("leave_dates", f"SELECT person_id, toString(`{c}`) AS d FROM staff WHERE d != '' "
                                       f"ORDER BY person_id")
        if any(parse_date(r["d"], day_first=True) or parse_date(r["d"]) for r in rows):
            col, values = c, rows
            break
    _need(col is not None, "the staff directory has no leave/termination date column (columns: "
                           f"{', '.join(sorted(ctx.columns['staff']))})")
    order = day_order([r["d"] for r in values])
    _need(order is not None, f"the leave dates in {col!r} contradict each other in day/month order")
    emp = ctx.employee_roles()
    _need(bool(emp and emp.payroll_sources), "no payroll source identified (no memo names a staff employee number)")
    left = {}
    for r in values:
        parsed = parse_date(r["d"], day_first=order)
        if parsed:
            left[r["person_id"]] = date.fromisoformat(str(parsed)[:10])
    late = [r for r in ctx.entry_rows() if r["source"] in emp.payroll_sources and r["memo_person"] in left
            and r["date"] > left[r["memo_person"]] + timedelta(days=31)]
    people = sorted({r["memo_person"] for r in late})
    part.lines.append(f"{len(late)} payslip(s) more than 31 days after the leave date ({col!r}) for {len(people)} "
                      f"person(s), {_money(sum(r['amount'] for r in late))}; {len(left)} staff have a leave date")
    part.facts = {"late": len(late), "people": people, "leavers": len(left)}
    part.interpretation = (f"threshold: any payslip more than a month after leaving -> pay to someone who is not "
                           f"there: {'FIRED' if late else 'none'}")
    part.signals.append(Signal("s7.after_leave", "cash", bool(late), "pay after the leave date",
                               "" if late else f"not present: no payslip a month after any of {len(left)} leave "
                                               f"date(s)"))
    return part


# ---------------------------------------------------------------- 8. motive files


def _file_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".html", ".htm"):
        from auditclue.motives import _Html
        parser = _Html()
        parser.feed(path.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(parser.text_lines())
    if suffix == ".pdf":
        from auditclue.motives import _pdf_text
        return _pdf_text(path)
    if suffix in (".csv", ".txt", ".md", ".json"):
        return path.read_text(encoding="utf-8", errors="replace")
    return ""


def part_motives(ctx: Context) -> Part:
    from auditclue.motives import load_motives
    part = Part(8, "motives", "Motive files in the records zip")
    records = ctx.case / "records"
    _need(records.is_dir() and any(records.iterdir()), "no records folder")
    found, unread = [], []
    for path in sorted(p for p in records.rglob("*") if p.is_file()):
        rel = path.relative_to(records).as_posix()
        if rel == "index.csv":  # the list of titles, not a record
            continue
        try:
            text = _file_text(path)
        except Exception:  # noqa: BLE001 - listed as unread
            text = ""
            unread.append(rel)
        hay = rel + "\n" + text[:200_000]
        hits = sorted(k for k, rx in MOTIVE_WORDS.items() if rx.search(hay))
        if hits:
            found.append((rel, hits))
    fy_start = ctx.lazy("fy_start", lambda: _try(lambda: ctx.calendar().fy_start_month) or 1)
    motives, _ = load_motives(records, None, fy_start_month=fy_start)
    # task 52: met by less than HEADROOM_TIGHT (0 <= headroom); a MISSED target or covenant (negative headroom) is
    # the strongest motive of all and fires too, listed apart
    rated = [m for m in motives if m.headroom is not None and m.threshold]
    tight = sorted((m for m in rated if 0 <= m.headroom / abs(m.threshold) < HEADROOM_TIGHT),
                   key=lambda m: (m.headroom / abs(m.threshold), m.motive_id))
    missed = sorted((m for m in rated if m.headroom < 0), key=lambda m: (m.headroom / abs(m.threshold), m.motive_id))
    kinds = Counter(m.kind for m in motives)
    part.lines.append(f"{len(found)} file(s) mention a motive word; {len(motives)} documented target(s) read in code "
                      f"({', '.join(f'{k} {n}' for k, n in sorted(kinds.items())) or 'none'}); "
                      f"{len(tight)} met by less than {HEADROOM_TIGHT:.0%} of the threshold, {len(missed)} missed")
    by_kind = defaultdict(list)
    for rel, hits in found:
        by_kind[", ".join(hits)].append(rel)
    part.lines += _table(["keywords", "files", "examples"],
                         [[k, len(v), ", ".join(v[:3]) + (" ..." if len(v) > 3 else "")]
                          for k, v in sorted(by_kind.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:8]])
    for label, items in (("missed", missed), ("tight", tight)):
        for m in items[:5]:
            part.lines.append(f"- {label}: {m.kind} {m.metric} {m.direction} {m.threshold:g}, reported "
                              f"{m.reported:g}, period {m.period or '?'} ({m.source_path})")
    if unread:
        part.lines.append(f"unreadable: {', '.join(unread[:5])}" + (" ..." if len(unread) > 5 else ""))
    part.facts = {"files": [[rel, hits] for rel, hits in found], "motives": len(motives),
                  "kinds": dict(sorted(kinds.items())),
                  "tight": [[m.motive_id, m.metric, m.period, round(m.headroom / abs(m.threshold), 4)] for m in tight],
                  "missed": [[m.motive_id, m.metric, m.period, round(m.headroom / abs(m.threshold), 4)]
                             for m in missed]}
    incentives = [m for m in motives if m.kind in ("incentive", "target") and m.persons]
    pressed = len(tight) + len(missed)
    part.interpretation = (f"threshold: a documented covenant or target missed, or met by less than "
                           f"{HEADROOM_TIGHT:.0%} -> a reason to cook the books: "
                           f"{f'FIRED ({len(missed)} missed, {len(tight)} narrow)' if pressed else 'none'}"
                           f"; read the board minutes and financing files listed first either way")
    part.signals.append(Signal("s8.tight_target", "books", bool(pressed),
                               "a documented target or covenant missed or met narrowly",
                               "" if pressed else (f"not present: {len(rated)} target(s) read, none met narrowly or "
                                                   f"missed" if rated else "not present: no documented target with a "
                                                                           "threshold and a reported value")))
    part.signals.append(Signal("s8.personal_targets", "books", bool(incentives),
                               "personal incentive or sales targets on file",
                               "" if incentives else "not present: no incentive or target naming a person"))
    return part


# ---------------------------------------------------------------- 9. verdict and 10. caveats


def verdict(parts: list[Part], ctx: Context) -> tuple[Part, dict]:
    signals = [s for p in parts for s in p.signals]
    for p in parts:  # task 52: every signal that did not fire says why; by default its part's threshold line
        for s in p.signals:
            if s.fired is False and not s.why:
                s.why = p.interpretation
    part = Part(9, "verdict", "Verdict: which world, and the first 60 units")
    worlds = {}
    for w, name in WORLDS.items():
        mine = [s for s in signals if s.world == w]
        fired = [s for s in mine if s.fired]
        avail = [s for s in mine if s.fired is not None]
        worlds[w] = {"fired": len(fired), "available": len(avail), "of": len(mine),
                     "signals": [{"id": s.id, "fired": s.fired, "text": s.text, "why": s.why} for s in mine]}
        part.lines.append(f"**{name}**: {len(fired)} of {len(avail)} available signals fired "
                          f"({len(mine) - len(avail)} not available)")
        for s in mine:
            mark = "FIRED" if s.fired else ("n/a" if s.fired is None else "no")
            part.lines.append(f"  - [{mark}] {s.id}: {s.text}" + (f" - why: {s.why}" if s.why else ""))
    share = {w: (v["fired"] / v["available"] if v["available"] else 0.0) for w, v in worlds.items()}
    unexplained = next((p.facts.get("unexplained") for p in parts if p.key == "payees" and p.available), None)
    split, why = recommend(share, unexplained)
    part.lines.append("")
    part.lines.append("recommended split of the first 60 units (a recommendation for the humans, not a setting): "
                      + ", ".join(f"{t} {n}" for t, n in split.items()))
    for line in why:
        part.lines.append(f"  - {line}")
    lead = max(share, key=lambda w: (share[w], w))
    part.interpretation = ("no world stands out: keep the default split and decide at the 11:00 checkpoint"
                           if share[lead] == 0 or sorted(share.values())[-1] == sorted(share.values())[-2]
                           else f"leaning to {WORLDS[lead]} ({share[lead]:.0%} of its available signals); the rules "
                                f"above say how that moves the units")
    part.facts = {"worlds": worlds, "split": split, "rules": why}
    return part, {"worlds": worlds, "split": split}


def recommend(share: dict[str, float], unexplained: int | None) -> tuple[dict[str, int], list[str]]:
    """The first 60 units over the selector's tiers, by rules printed next to the result. A world moves units when at
    least half of its available signals fired, or when it leads (at least a third fired and 20 points ahead of the
    next world)."""
    split = {"T1": 10, "T2": 25, "T3": 15, "T4": 10}
    why = ["start: T1 intersection 10, T2 single strong signal 25, T3 gap closing 15, T4 payee sweep 10"]
    ranked = sorted(share, key=lambda w: (-share[w], w))
    leader = ranked[0] if share[ranked[0]] >= 1 / 3 and share[ranked[0]] - share[ranked[1]] >= 0.2 else None
    active = {w for w in share if share[w] >= 0.5} | ({leader} if leader else set())

    def reason(w):
        return f"{WORLDS[w]} {share[w]:.0%} of its signals" + (" (leads)" if w == leader and share[w] < 0.5 else "")

    if "cash" in active:
        move = min(10, split["T2"] - 10)
        split["T2"] -= move
        split["T4"] += move
        why.append(f"{reason('cash')}: +{move} T4 from T2")
    elif share["cash"] < 0.25 and not (share["cash"] > 0 and all(share["cash"] > v for w, v in share.items()
                                                                  if w != "cash")):
        # (task 52: not when cash, though below a quarter, is the one world ahead: the verdict leans to it)
        why.append(f"cash diversion < 25% of its signals: T4 sweep 0 (RUNBOOK: no sweep unless cash diversion), "
                   f"its {split['T4']} to T2")
        split["T2"] += split["T4"]
        split["T4"] = 0
    if unexplained is not None and split["T4"]:
        if unexplained > PAYEE_SWEEP_MAX:
            cap = min(split["T4"], 10)
            why.append(f"{unexplained} unexplained payees > {PAYEE_SWEEP_MAX}: T4 capped at {cap}, person-prepared "
                       f"repeat payees only")
        else:
            cap = min(split["T4"], unexplained)
            why.append(f"{unexplained} unexplained payees: T4 at most {cap} (one request per payee)")
        split["T2"] += split["T4"] - cap
        split["T4"] = cap
    if "books" in active:
        move = min(5, split["T4"])
        split["T4"] -= move
        split["T2"] += move
        why.append(f"{reason('books')}: statement finders (T2) +{move} from T4; their cases end as strong candidates "
                   f"for a human, so keep reviewer time free")
    if "group" in active:
        move = min(10, split["T2"] - 10)
        split["T2"] -= move
        split["T3"] += move
        why.append(f"{reason('group')}: +{move} T3 from T2, to follow the second person of each case")
    if not active:
        why.append("no world has half of its signals or a clear lead: default split")
    split["T2"] += FIRST_UNITS - sum(split.values())
    return split, why


CAVEATS = [
    "Nobody is named by this report: a preparer or approver on a ledger line is usually the clerk who keyed it; who "
    "did it is settled by documents (requested by, accepted by, registry, correspondence).",
    "An unregistered payee, a fast payment or a near-limit order is no fraud by itself: one-off suppliers, refunds "
    "and weekly deliveries look the same.",
    "A high reversal rate or a missing column is no wrongdoing; it changes how much the other numbers can be trusted.",
    "A world with few fired signals is not clean: price drift, padded receipts, hidden owners of LISTED suppliers and "
    "invented stock counts are invisible at this level.",
    "One person per signal is not one culprit per case: accomplices often sit off the ledger (logged by, released "
    "by, accepted by in the documents), and one world never excludes the other two.",
]


# ---------------------------------------------------------------- assembly


PARTS = [part_columns, part_period, part_entities, part_sources, part_reversals, part_months, part_capex, part_cutoff,
         part_payees, part_duplicates, part_limits, part_self, part_pairs, part_senior, part_shared_bank,
         part_after_leave, part_motives]
SECTION_TITLES = {1: "Schema and period", 2: "Reversals and voids", 3: "Month by month", 4: "Payees in no master list",
                  5: "Duplicates and approval limits", 6: "People", 7: "Payroll", 8: "Motive files",
                  9: "Verdict", 10: "What must not be concluded from this report alone"}


def build(db, case: Path, timings: dict | None = None) -> dict:
    """The report as a dict (deterministic; no timestamps)."""
    start = time.perf_counter()
    # hundreds of thousands of small containers (entry rows, pairing keys): the cyclic collector would rescan them all
    # again and again while they are built (as in books.entry_rows)
    enabled = gc.isenabled()
    gc.disable()
    try:
        return _build(db, case, timings, start)
    finally:
        if enabled:
            gc.enable()


def _build(db, case: Path, timings: dict | None, start: float) -> dict:
    from auditclue.leads import prepared
    ctx = Context(db, case)
    parts: list[Part] = []
    with books.pinned(db), prepared(db):
        if timings is not None:
            timings["prepare"] = round(time.perf_counter() - start, 2)
        for fn in PARTS:
            start = time.perf_counter()
            try:
                parts.append(fn(ctx))
            except Unavailable as exc:
                parts.append(_unavailable(fn, str(exc)))
            except Exception as exc:  # noqa: BLE001 - one part must never cost the others
                parts.append(_unavailable(fn, f"query error ({type(exc).__name__}: {str(exc).splitlines()[0][:200]})"))
            if timings is not None:
                timings[fn.__name__] = round(time.perf_counter() - start, 2)
        part9, summary = verdict(parts, ctx)
    parts.append(part9)
    return {
        "dataset_case": case.name,
        "parts": [_part_json(p) for p in parts],
        "verdict": summary,
        "caveats": CAVEATS,
    }


def _unavailable(fn, reason: str) -> Part:
    # section number, key and title as the part itself would have set them
    meta = PART_META.get(fn.__name__, (0, fn.__name__.removeprefix("part_"), fn.__name__))
    part = Part(meta[0], meta[1], meta[2], available=False, reason=reason,
                interpretation=f"not available: {reason}")
    for sid, world in PART_SIGNALS.get(fn.__name__, []):
        part.signals.append(Signal(sid, world, None, f"not available: {reason}"))
    return part


PART_META = {
    "part_columns": (1, "columns", "Columns found by meaning"),
    "part_period": (1, "period", "Period and postings after year-end"),
    "part_entities": (1, "entities", "Entities, sites, currencies"),
    "part_sources": (1, "sources", "Sources with volumes and the role the finders gave them"),
    "part_reversals": (2, "reversals", "Reversal / void pairing rate"),
    "part_months": (3, "months", "Month by month"),
    "part_capex": (3, "capex", "Fixed-asset additions against repairs (Q4 vs Q1-Q3)"),
    "part_cutoff": (3, "cutoff", "Year-end sales credited in the following month"),
    "part_payees": (4, "payees", "Payees in no master list"),
    "part_duplicates": (5, "duplicates", "Duplicate invoice amounts per supplier"),
    "part_limits": (5, "limits", "Orders and claims just below approval limits"),
    "part_pairs": (6, "pairs", "Preparer-approver pairs far above expectation"),
    "part_self": (6, "self", "Self-approvals outside delegation"),
    "part_senior": (6, "senior", "Senior titles preparing manual journals"),
    "part_shared_bank": (7, "shared_bank", "Payroll: shared bank accounts"),
    "part_after_leave": (7, "after_leave", "Payroll: pay after the leave date"),
    "part_motives": (8, "motives", "Motive files in the records zip"),
}
PART_SIGNALS = {
    "part_months": [(f"s3.{k}_year_end", "books") for k in STREAM_SIGNALS],
    "part_capex": [("s3.capex_vs_repairs", "books")],
    "part_cutoff": [("s3.yearend_credited", "books")],
    "part_payees": [("s4.unexplained_payees", "cash"), ("s4.manual_wire_share", "cash")],
    "part_duplicates": [("s5.duplicates", "cash")],
    "part_limits": [("s5.near_limit", "cash")],
    "part_pairs": [("s6.pair_routing", "group")],
    "part_self": [("s6.self_approval", "cash")],
    "part_senior": [("s6.senior_journals", "books"), ("s6.senior_journals", "group")],
    "part_shared_bank": [("s7.shared_bank", "cash")],
    "part_after_leave": [("s7.after_leave", "cash")],
    "part_motives": [("s8.tight_target", "books"), ("s8.personal_targets", "books")],
}


def _part_json(p: Part) -> dict:
    return {"section": p.section, "key": p.key, "title": p.title, "available": p.available, "reason": p.reason,
            "lines": p.lines, "interpretation": p.interpretation, "facts": p.facts,
            "signals": [{"id": s.id, "world": s.world, "fired": s.fired, "text": s.text, "why": s.why}
                        for s in p.signals]}


def fingerprint(report: dict) -> str:
    body = {k: v for k, v in report.items() if k not in ("generated_at", "fingerprint")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def render(report: dict) -> str:
    out = [f"# Opening report: {report['dataset_case']}", "",
           "Free, offline, before the first paid request. Each part: a number or a table, then -> one interpretation "
           "with its threshold.", ""]
    section = None
    for p in report["parts"]:
        if p["section"] != section:
            section = p["section"]
            out += [f"## {section}. {SECTION_TITLES[section]}", ""]
        out.append(f"### {p['title']}")
        if not p["available"]:
            out += [f"not available: {p['reason']}", ""]
            continue
        out += p["lines"]
        out += [f"-> {p['interpretation']}", ""]
    out += [f"## 10. {SECTION_TITLES[10]}", ""]
    out += [f"{i}. {c}" for i, c in enumerate(report["caveats"], 1)]
    out += ["", f"fingerprint {report['fingerprint']}"]
    return "\n".join(out) + "\n"


def run(dataset: str) -> dict:
    from auditclue.config import case_dir
    from auditclue.ingest import open_db

    case = case_dir(dataset)
    db = open_db(dataset)
    timings: dict = {}
    start = time.perf_counter()
    try:
        report = build(db, case, timings)
    finally:
        db.close()
    report["fingerprint"] = fingerprint(report)
    report["generated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    text = render(report)
    state = case / "state"
    (state / "opening.md").write_text(text, encoding="utf-8")
    (state / "opening.json").write_text(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False, default=str)
                                        + "\n", encoding="utf-8")
    print(text)
    slow = ", ".join(f"{k.removeprefix('part_')} {v:.1f}s" for k, v in sorted(timings.items(), key=lambda kv: -kv[1])[:6])
    print(f"opening: {time.perf_counter() - start:.1f}s (slowest: {slow}); wrote {state / 'opening.md'} and "
          f"opening.json", file=sys.stderr)
    return report
