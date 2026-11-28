"""Motives: documented targets a booking could be made to reach, read in code from the free records.

`load_motives(records_dir, documents_dir=None)` walks every CSV and HTML file (PDFs are listed as unread
in a note: no LLM here) and extracts:
- covenants: a table with a "required/threshold/limit" column and a "reported/actual" column, each
  row a metric ("at most 3.5", "at least 4.0", "max", "min", "<=", ">=" ...); label/value pairs such as
  "Leverage max | 3.50" (a loan agreement: threshold only, no reported value);
- incentive, bonus and target registers: a CSV table with a target/threshold/budget/quota column and
  a booked/actual/achieved/reported column, one motive per row, the person from the row or the
  file's header block ("Person ID", "Employee"), the period from a period column or the header.
Every motive keeps the file path relative to the root it was read from (the records zip layout) and
the row or passage it came from.

headroom: for a lower limit (min) reported - threshold, for an upper limit (max) threshold - reported,
so a positive headroom is always room to spare.

`link_leads(leads, motives, db)` computes, for each lead and each motive whose period holds lead
entries, what the metric would have been without the lead's entries:
- revenue-driven metrics (sales booked, revenue): reported - the lead's revenue in the period (only
  the entries of the motive's person when the motive belongs to a person: memo employee number,
  else the lead's candidate persons);
- profit-driven ratios (interest cover, margin: proportional to profit; leverage, debt/EBITDA:
  inverse): reported * (P - d) / P or reported * P / (P - d), with P the ledger profit of the period
  before non-cash charges (revenue - expenses + expenses booked against accounts that only accumulate,
  such as accumulated depreciation, never debited and never credited by an entry naming a party or a
  person; these entries included) and d the lead's profit effect in it; when P
  is not at least BASE_MIN_MULTIPLE times d the ratio is not recomputed (the reason goes in the summary);
- absolute profit metrics (EBITDA, profit): reported - d.
A link is attached when the entries move the metric toward the threshold and, without them, the
threshold would be missed or at least MATERIAL of the headroom would be gone. Attached links add a
tag `motive: <motive_id>` and a sentence to the lead's summary; a lead with none says
"No computed link to a target" and why.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

MATERIAL = 0.5
BASE_MIN_MULTIPLE = 2.0  # a ratio is recomputed only when the period's profit is at least twice the effect
PERSON_REF = re.compile(r"\(([A-Za-z]{1,3}-?\d{2,})\)")
BARE_PERSON_ID = re.compile(r"^[A-Za-z]{1,3}-\d{2,}$")  # a cell that is a person ID alone ("p-00019")
NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
REQUIRED_HEAD = re.compile(r"required|threshold|limit|covenant level|minimum|maximum|test", re.I)
REPORTED_HEAD = re.compile(r"reported|actual|achieved|result|value at|measured", re.I)
TARGET_HEAD = re.compile(r"^(target|threshold|budget|quota|goal|required|limit)\b", re.I)
ACHIEVED_HEAD = re.compile(r"^(booked|actual|achieved|reported|result|sales|revenue)\b", re.I)
PERIOD_LABEL = re.compile(r"^(quarter|period|year|month|financial year|fiscal year|test date|as at|plan period)$",
                          re.I)
CERTIFIER_LABEL = re.compile(r"certified by|signed by|attested by", re.I)
ADMIN_LABEL = re.compile(r"prepared by|submitted by|approved by|administ\w*|reviewed by|checked by", re.I)
# columns that hold the person whose target or payout the row states
OWN_COLUMN = re.compile(r"^(rep|sales ?rep\w*|sales ?person|employee|owner|person|participant|account "
                        r"(exec\w*|manager)|staff|name|payee|holder)\b", re.I)
STATEMENT_FILE = re.compile(r"incentive|bonus|commission|target|quota|covenant|plan_statement", re.I)
SUBJECT_LABEL = re.compile(r"^(facility|plan|loan|agreement|scheme|department)$", re.I)
INVERSE = re.compile(r"leverage|debt\s*(to|/)|gearing|net debt", re.I)
PROFIT = re.compile(r"cover|coverage|ebitda|ebit|profit|margin|income|earnings|dscr|debt service", re.I)
REVENUE = re.compile(r"revenue|sales|booked|turnover|orders|billing", re.I)
RATIO = re.compile(r"cover|coverage|ratio|margin|leverage|gearing|times|dscr", re.I)
KV_THRESHOLD = re.compile(r"^(?P<metric>.+?)\s+(?P<dir>max|min|maximum|minimum|ceiling|floor)$", re.I)


class MotivePerson(BaseModel):
    person_id: str
    name: str = ""
    role: Literal["certifies", "measured_by", "paid_on", "administers"]  # administers: never a motive


class Motive(BaseModel):
    motive_id: str
    kind: Literal["covenant", "incentive", "target", "budget"]
    metric: str
    direction: Literal["min", "max"]
    threshold: float
    reported: float | None = None
    headroom: float | None = None
    period: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    subject: str = ""
    persons: list[MotivePerson] = Field(default_factory=list)
    driver: Literal["profit", "revenue", "unknown"] = "unknown"
    form: Literal["proportional", "inverse", "absolute"] = "absolute"
    source_path: str
    location: str
    origin: Literal["records", "documents"] = "records"
    # incentive statements that list sales credited after the period (the documented cut-off test)
    credited_after: float | None = None
    missed_without: bool | None = None  # Booked >= Target > Booked - credited_after
    entry_ids: list[str] = Field(default_factory=list)  # the credit (and invoice) references listed


class MotiveLink(BaseModel):
    lead_id: str
    motive_id: str
    kind: str
    metric: str
    period: str | None
    effect: float              # the lead's revenue or profit effect in the motive's period
    base: float | None         # ledger profit of the period for profit ratios, else the reported value
    reported: float
    reported_without: float
    threshold: float
    direction: str
    missed_without: bool
    headroom_used: float | None
    attached: bool
    reasoning: str


# ---------------------------------------------------------------- parsing helpers


class _Html(HTMLParser):
    """Rows of cells (<tr>), label/value pairs (div.lb/.vl, dt/dd) and text lines."""

    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self.pairs: list[tuple[str, str]] = []
        self.lines: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._grab: list | None = None
        self._grab_kind = ""
        self._grab_depth = 0
        self._depth = 0
        self._pending_label: str | None = None
        self._skip = 0
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self._depth += 1
        cls = dict(attrs).get("class", "") or ""
        if tag in ("style", "script"):
            self._skip += 1
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif self._grab is None and ((tag == "div" and re.search(r"\b(lb|vl)\b", cls)) or tag in ("dt", "dd")):
            self._grab, self._grab_kind, self._grab_depth = [], ("lb" if ("lb" in cls.split() or tag == "dt")
                                                                 else "vl"), self._depth
        if tag in ("div", "p", "br", "li", "tr", "h1", "h2", "h3", "td", "th"):
            self._text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script") and self._skip:
            self._skip -= 1
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self.rows.append(self._row)
            self._row = None
        if self._grab is not None and self._depth == self._grab_depth:
            text = " ".join("".join(self._grab).split())
            if self._grab_kind == "lb":
                self._pending_label = text
            elif self._pending_label is not None:
                self.pairs.append((self._pending_label, text))
                self._pending_label = None
            self._grab = None
        self._depth -= 1

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        if self._grab is not None:
            self._grab.append(data)
        self._text.append(data)

    def text_lines(self) -> list[str]:
        return [" ".join(line.split()) for line in "".join(self._text).split("\n") if line.strip()]


def _num(text: str) -> float | None:
    m = NUMBER.search((text or "").replace("−", "-"))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _requirement(text: str) -> tuple[str, float] | None:
    t = (text or "").lower()
    value = _num(t)
    if value is None:
        return None
    if re.search(r"at most|not more than|no more than|maximum|max\b|<=|≤|below|under|not exceed", t):
        return "max", value
    if re.search(r"at least|not less than|no less than|minimum|min\b|>=|≥|above|over", t):
        return "min", value
    return None


def parse_period(label: str | None, fy_start_month: int = 1) -> tuple[str | None, date | None, date | None]:
    """'2025-Q4' / 'FY2025-Q1' -> quarter, '2025-01' -> month, '2025' / 'financial year 2025' -> year.
    Quarters and years follow the fiscal year (fy_start_month; a fiscal year is named by the year it ends)."""
    if not label:
        return None, None, None
    text = label.strip()

    def month_start(y, m):
        return date(y + (m - 1) // 12, (m - 1) % 12 + 1, 1)

    def fy_start(year_label: int) -> date:
        return date(year_label, 1, 1) if fy_start_month == 1 else date(year_label - 1, fy_start_month, 1)

    m = re.search(r"(?:FY\s?)?(\d{4})\s*[-/ ]?\s*Q([1-4])", text, re.I)
    m2 = None if m else re.search(r"\bQ([1-4])\s*[-/ ]?\s*(?:FY\s?)?(\d{4})\b", text, re.I)
    if m or m2:
        year, q = (int(m.group(1)), int(m.group(2))) if m else (int(m2.group(2)), int(m2.group(1)))
        start = month_start(fy_start(year).year, fy_start(year).month + 3 * (q - 1))
        end = month_start(start.year, start.month + 3) - timedelta(days=1)
        return f"{year}-Q{q}", start, end
    d = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if d:  # a test date: the quarter it ends, else its month
        day = date(int(d.group(1)), int(d.group(2)), int(d.group(3)))
        for q in range(4):
            for year in (day.year, day.year + 1):
                start = month_start(fy_start(year).year, fy_start(year).month + 3 * q)
                end = month_start(start.year, start.month + 3) - timedelta(days=1)
                if end == day:
                    return f"{year}-Q{q + 1}", start, end
        start = date(day.year, day.month, 1)
        return f"{day.year}-{day.month:02d}", start, month_start(day.year, day.month + 1) - timedelta(days=1)
    m = re.search(r"\b(\d{4})-(\d{2})\b", text)
    if m and 1 <= int(m.group(2)) <= 12:
        start = date(int(m.group(1)), int(m.group(2)), 1)
        return m.group(0), start, month_start(start.year, start.month + 1) - timedelta(days=1)
    m = re.search(r"\b(?:FY\s?)?(\d{4})\b", text, re.I)
    if m:
        start = fy_start(int(m.group(1)))
        return m.group(1), start, month_start(start.year, start.month + 12) - timedelta(days=1)
    return None, None, None


def _driver(metric: str, kind: str) -> tuple[str, str]:
    if INVERSE.search(metric):
        return "profit", "inverse"
    if REVENUE.search(metric) and not PROFIT.search(metric):
        return "revenue", "absolute"
    if PROFIT.search(metric):
        return "profit", "proportional" if RATIO.search(metric) else "absolute"
    if kind == "incentive":
        return "revenue", "absolute"
    return "unknown", "absolute"


def _headroom(direction: str, threshold: float, reported: float | None) -> float | None:
    if reported is None:
        return None
    return round(reported - threshold if direction == "min" else threshold - reported, 6)


def _persons_in(text: str, role: str) -> list[MotivePerson]:
    out = []
    for m in PERSON_REF.finditer(text or ""):
        name = text[:m.start()].split(",")[-1].strip()
        out.append(MotivePerson(person_id=m.group(1), name=name, role=role))
    return out


def _make(kind, metric, direction, threshold, reported, period_label, fy, subject, persons, path, location,
          origin) -> Motive:
    period, start, end = parse_period(period_label, fy)
    driver, form = _driver(metric, kind)
    mid = ":".join(x for x in (kind, subject or Path(path).stem, period or "", metric.lower()) if x)
    return Motive(motive_id=mid, kind=kind, metric=metric, direction=direction, threshold=threshold,
                  reported=reported, headroom=_headroom(direction, threshold, reported), period=period,
                  period_start=start, period_end=end, subject=subject, persons=persons, driver=driver, form=form,
                  source_path=path, location=location, origin=origin)


# ---------------------------------------------------------------- per file


def _from_html(text: str, rel: str, fy: int, origin: str) -> list[Motive]:
    parser = _Html()
    parser.feed(text)
    kv = {}
    for row in parser.rows:
        if len(row) == 2 and row[0]:
            kv.setdefault(row[0], row[1])
    for label, value in parser.pairs:
        kv.setdefault(label, value)
    whole = " ".join(parser.text_lines())
    kind = "covenant" if re.search(r"covenant|facility|loan|lender", whole, re.I) else (
        "budget" if re.search(r"budget", whole, re.I) else "target")
    period_label = next((v for k, v in kv.items() if PERIOD_LABEL.match(k.strip())), None)
    if period_label is None:
        period_label = parse_period(Path(rel).stem, fy)[0]
    subject = next((v for k, v in kv.items() if SUBJECT_LABEL.match(k.strip())), "") or Path(rel).stem
    persons = [p for k, v in kv.items() if CERTIFIER_LABEL.search(k) for p in _persons_in(v, "certifies")]
    persons += [p for k, v in kv.items() if ADMIN_LABEL.search(k) and not CERTIFIER_LABEL.search(k)
                for p in _persons_in(v, "administers")]
    out: list[Motive] = []
    header = None
    for i, row in enumerate(parser.rows):
        if header is None:
            req = next((j for j, c in enumerate(row) if REQUIRED_HEAD.search(c)), None)
            rep = next((j for j, c in enumerate(row) if REPORTED_HEAD.search(c)), None)
            if req is not None and rep is not None and len(row) >= 3:
                header = (req, rep)
            continue
        req, rep = header
        if len(row) <= max(req, rep):
            header = None
            continue
        need = _requirement(row[req])
        if need is None:
            continue
        metric = row[0] if req != 0 else row[1]
        out.append(_make(kind, metric, need[0], need[1], _num(row[rep]), period_label, fy, subject, persons, rel,
                         f"table row {i + 1}: " + " | ".join(row), origin))
    have = {m.metric.lower() for m in out}
    for label, value in kv.items():
        m = KV_THRESHOLD.match(label.strip())
        if not m or _num(value) is None:
            continue
        metric = m.group("metric").strip()
        direction = "max" if m.group("dir").lower() in ("max", "maximum", "ceiling") else "min"
        if metric.lower() in have:
            continue
        out.append(_make(kind, metric, direction, _num(value), None, period_label, fy, subject, persons, rel,
                         f"{label}: {value}", origin))
    return out


def _csv_blocks(text: str) -> tuple[dict[str, str], list[tuple[str, list[str], list[list[str]], int]]]:
    rows = list(csv.reader(io.StringIO(text)))
    blocks, current, start = [], [], 0
    for i, row in enumerate(rows):
        if not any(c.strip() for c in row):
            if current:
                blocks.append((start, current))
            current = []
            continue
        if not current:
            start = i
        current.append(row)
    if current:
        blocks.append((start, current))
    header: dict[str, str] = {}
    tables = []
    for n, (start, block) in enumerate(blocks):
        if n == 0 and all(len([c for c in r if c.strip()]) <= 2 for r in block):
            header = {r[0].strip(): (r[1].strip() if len(r) > 1 else "") for r in block}
            continue
        title = ""
        if len([c for c in block[0] if c.strip()]) == 1 and len(block) > 1:
            title, block, start = block[0][0], block[1:], start + 1
        tables.append((title, [c.strip() for c in block[0]], block[1:], start + 2))
    return header, tables


def _from_csv(text: str, rel: str, fy: int, origin: str) -> list[Motive]:
    header, tables = _csv_blocks(text)
    return _from_tables(header, tables, rel, fy, origin)


def _from_tables(header: dict[str, str], tables, rel: str, fy: int, origin: str) -> list[Motive]:
    """Target/achieved tables (CSV, HTML or PDF text). The person whose target the row states is the one in a
    rep/employee/owner column or the file's own Person ID; anyone else named (approver, administrator) only
    `administers` it."""
    record = " ".join([header.get("Record", ""), rel])
    incentive = bool(re.search(r"incentive|bonus|commission|plan", record, re.I))
    credited_refs = []  # references in a table of invoices credited after the period
    for title, cols, rows, _ in tables:
        if re.search(r"credited", title or "", re.I) or any(re.search(r"credit note|journal", c, re.I) for c in cols):
            for row in rows:
                for j, c in enumerate(cols):
                    if j < len(row) and re.search(r"journal|invoice|credit note", c, re.I) and re.search(r"\d", row[j]):
                        credited_refs.append(row[j].strip())
    out = []
    for title, cols, rows, first_line in tables:
        t = next((j for j, c in enumerate(cols) if TARGET_HEAD.match(c)), None)
        a = next((j for j, c in enumerate(cols) if ACHIEVED_HEAD.match(c) and j != t), None)
        if t is None or a is None:
            continue
        pcol = next((j for j, c in enumerate(cols) if PERIOD_LABEL.match(c)), None)
        mcol = next((j for j, c in enumerate(cols) if c.lower() in ("metric", "measure", "kpi")), None)
        has_payout = any(re.match(r"payout|bonus|commission|incentive", c, re.I) for c in cols)
        kind = "incentive" if (incentive or has_payout) else ("budget" if re.search("budget", cols[t], re.I)
                                                              else "target")
        own_role = "paid_on" if kind == "incentive" else "measured_by"
        for k, row in enumerate(rows):
            row = row + [""] * (len(cols) - len(row))
            threshold = _num(row[t])
            if threshold is None:
                continue
            persons = []
            for j, cell in enumerate(row):
                role = own_role if OWN_COLUMN.match(cols[j] or "") else "administers"
                persons += _persons_in(cell, role)
                if role == own_role and BARE_PERSON_ID.match((cell or "").strip()):  # task 48: a Person ID column
                    persons.append(MotivePerson(person_id=cell.strip(), name="", role=role))
            pid = header.get("Person ID", "").strip()
            if pid and not any(p.person_id == pid for p in persons):
                persons.append(MotivePerson(person_id=pid, name=header.get("Employee", ""), role=own_role))
            metric = (row[mcol] if mcol is not None and row[mcol] else cols[a]).strip()
            if kind == "incentive" and not REVENUE.search(metric) and not PROFIT.search(metric):
                metric = f"{cols[a]} sales"
            period_label = row[pcol] if pcol is not None else next(
                (v for kk, v in header.items() if PERIOD_LABEL.match(kk)), None)
            subject = header.get("Person ID") or next((row[j] for j, c in enumerate(cols)
                                                       if SUBJECT_LABEL.match(c) and row[j]), "") or title
            motive = _make(kind, metric, "min", threshold, _num(row[a]), period_label, fy, subject, persons, rel,
                           f"line {first_line + k}: " + ",".join(row), origin)
            ccol = next((j for j, c in enumerate(cols) if re.match(r"credited after", c, re.I)), None)
            if ccol is not None and _num(row[ccol]) is not None:
                credited = _num(row[ccol])
                booked = motive.reported
                motive.credited_after = credited
                if booked is not None:
                    motive.missed_without = booked >= threshold > booked - credited
                motive.entry_ids = list(dict.fromkeys(credited_refs)) if credited else []
            out.append(motive)
    return out


def _html_tables(parser: "_Html") -> tuple[dict[str, str], list]:
    """Header key/values (two-cell rows, label/value pairs) and target tables from an HTML statement."""
    header = {r[0]: r[1] for r in parser.rows if len(r) == 2 and r[0]}
    header.update({k: v for k, v in parser.pairs if k not in header})
    tables, i = [], 0
    while i < len(parser.rows):
        row = parser.rows[i]
        if any(TARGET_HEAD.match(c) for c in row) and any(ACHIEVED_HEAD.match(c) for c in row):
            body, j = [], i + 1
            while j < len(parser.rows) and len(parser.rows[j]) == len(row):
                body.append(parser.rows[j])
                j += 1
            tables.append(("", row, body, i + 2))
            i = j
        else:
            i += 1
    return header, tables


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)


def _from_pdf_text(text: str, rel: str, fy: int, origin: str) -> list[Motive]:
    """A statement's text layout: 'Person ID p-1' style header lines, a header line naming Target and Booked
    (or Actual), then value lines whose numbers follow the numeric columns in order."""
    lines = [" ".join(ln.split()) for ln in text.splitlines() if ln.strip()]
    header = {}
    for ln in lines:
        m = re.match(r"^(Person ID|Employee number|Employee|Title|Department|Record)\s+(.+)$", ln)
        if m:
            header.setdefault(m.group(1), m.group(2))
    if lines and "Record" not in header:
        header["Record"] = lines[0]
    out = []
    for i, ln in enumerate(lines):
        words = ln.split()
        if not any(TARGET_HEAD.match(w) for w in words) or not any(ACHIEVED_HEAD.match(w) for w in words):
            continue
        numeric_cols = [w for w in words if TARGET_HEAD.match(w) or ACHIEVED_HEAD.match(w)
                        or re.match(r"^(payout|bonus|commission|prior|credited|clawback)", w, re.I)]
        for k, value_line in enumerate(lines[i + 1:i + 6], start=i + 2):
            period = re.search(r"\b(?:FY\s?)?\d{4}[- ]?Q[1-4]\b|\bQ[1-4][- ]\d{4}\b|\b\d{4}-\d{2}\b", value_line)
            nums = [n for n in re.findall(r"-?\d[\d,]*\.\d+", value_line)]
            if not period or len(nums) < 2:
                continue
            cols = ["Period"] + numeric_cols[:len(nums)]
            row = [period.group(0)] + nums[:len(cols) - 1]
            out += _from_tables(header, [("", cols, [row], k)], rel, fy, origin)
    return out


def load_motives(records_dir: Path, documents_dir: Path | None = None,
                 fy_start_month: int = 1) -> tuple[list[Motive], list[str]]:
    """All motives in the records (and in documents already held, e.g. incentive statements)."""
    motives: list[Motive] = []
    notes: list[str] = []
    unread: list[str] = []
    seen: set[tuple] = set()
    for root, origin in ((records_dir, "records"), (documents_dir, "documents")):
        if root is None or not Path(root).is_dir():
            continue
        root = Path(root)
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(root).as_posix()
            suffix = path.suffix.lower()
            try:
                if suffix == ".pdf":
                    if origin == "records" and not STATEMENT_FILE.search(rel):
                        unread.append(rel)
                        continue
                    if origin == "documents" and not STATEMENT_FILE.search(rel):
                        continue
                    try:
                        found = _from_pdf_text(_pdf_text(path), rel, fy_start_month, origin)
                    except Exception:  # noqa: BLE001 - a PDF the parser cannot read is listed below
                        found = []
                    if not found:
                        unread.append(rel)
                elif suffix in (".html", ".htm"):
                    text = path.read_text(encoding="utf-8", errors="replace")
                    found = _from_html(text, rel, fy_start_month, origin)
                    parser = _Html()
                    parser.feed(text)
                    if not found:  # no covenant table: a target statement (Target / Booked) in HTML
                        found = _from_tables(*_html_tables(parser), rel, fy_start_month, origin)
                    if not found and origin == "documents" and STATEMENT_FILE.search(rel):
                        unread.append(rel)
                elif suffix == ".csv":
                    found = _from_csv(path.read_text(encoding="utf-8-sig", errors="replace"), rel, fy_start_month,
                                      origin)
                else:
                    continue
            except Exception as exc:  # one malformed file must not cost the others
                notes.append(f"motives: could not read {rel}: {type(exc).__name__}: {exc}")
                continue
            for m in found:
                key = (m.kind, m.subject, m.period, m.metric.lower(), m.threshold, m.reported,
                       tuple(p.person_id for p in m.persons))
                if key not in seen:
                    seen.add(key)
                    motives.append(m)
    if unread:
        notes.append(f"motives: {len(unread)} file(s) unread (PDF without a parsable target table, or a held "
                     f"statement-like file with none; no LLM in this step): " + ", ".join(unread))
    return motives, notes


def motives_for(motives: list[Motive], person_id: str | None = None, account: str | None = None,
                period: date | str | None = None) -> list[Motive]:
    """Motives of a person (certifies, measured by, paid on), of an account (a type word such as
    'revenue'/'expense'/'asset' or an account name), and/or covering a date or period label."""
    out = []
    for m in motives:
        if person_id and person_id not in {p.person_id for p in m.persons if p.role != "administers"}:
            continue
        if account:
            kind = account.lower() if account.lower() in ("revenue", "expense", "asset", "liability", "equity") else (
                "revenue" if REVENUE.search(account) else "expense")
            drivers = {"revenue": {"revenue", "profit"}, "expense": {"profit"}, "asset": {"profit"}}.get(kind, set())
            if m.driver not in drivers:
                continue
        if period is not None:
            if m.period_start is None:
                continue
            if isinstance(period, date):
                if not m.period_start <= period <= m.period_end:
                    continue
            else:
                _, s, e = parse_period(period)
                if s is None or e < m.period_start or s > m.period_end:
                    continue
        out.append(m)
    return out


# ---------------------------------------------------------------- links to leads


def _fails(direction: str, value: float, threshold: float) -> bool:
    return value < threshold if direction == "min" else value > threshold


def link_leads(leads, motives: list[Motive], db) -> tuple[list[MotiveLink], list[str]]:
    """Compute each lead's links to motives (see module doc); tag and annotate the leads in place."""
    from auditclue.leads import books
    rows = books.entry_rows(db)
    by_id = books.rows_by_id(db)
    types = books.account_types(db)
    notes = []
    usable = [m for m in motives if m.reported is not None and m.period_start is not None]
    if not usable:
        notes.append("motives: no target with a reported value and a period; no lead can be linked")
    profit_cache: dict[tuple, float] = {}

    # liabilities that only ever accumulate (never debited after the opening entry): contra accounts
    # such as accumulated depreciation; expenses booked against them are non-cash and added back.
    debited_ever, credited_ever = set(), set()
    for r in rows:
        if r["entry_number"] != types.opening_entry:
            debited_ever |= r["debited"]
            credited_ever |= r["credited"]
    accumulating = (types.of("liability") & credited_ever) - debited_ever
    named = set()
    for table, col in (("suppliers", "supplier_id"), ("customers", "customer_id")):
        named |= set(books.party_matches(db, table, col))
    for r in rows:  # an account credited by bills that name a party or a person is a payable, not a contra
        if r["entry_number"] in named or r["memo_person"]:
            accumulating -= r["credited"]

    def period_profit(m: Motive) -> float:
        """Operating profit before non-cash charges (an EBITDA-like base) of the motive's period."""
        key = (m.period_start, m.period_end)
        if key not in profit_cache:
            total = 0.0
            for r in rows:
                if m.period_start <= r["date"] <= m.period_end and r["entry_number"] != types.opening_entry:
                    total += r["profit"]
                    if r["credited"] and r["credited"] <= accumulating:
                        total += r["expense_net"]
            profit_cache[key] = total
        return profit_cache[key]

    links: list[MotiveLink] = []
    for lead in leads:
        entries = [by_id[e] for e in lead.entry_ids if e in by_id]
        reasons = []
        attached_any = False
        refs = set(lead.entry_ids) | {r["document_number"] for r in entries if r["document_number"]}
        for m in usable:
            if m.missed_without and refs & set(m.entry_ids):  # the statement's own cut-off test names these
                reasoning = (f"{m.kind} {m.metric} ({m.period}, {m.source_path}): booked {m.reported:,.2f} against a "
                             f"target of {m.threshold:,.2f}; {m.credited_after:,.2f} of it was credited after the period "
                             f"({', '.join(sorted(refs & set(m.entry_ids)))} among them), so without those sales "
                             f"the target would have been missed")
                links.append(MotiveLink(lead_id=lead.lead_id, motive_id=m.motive_id, kind=m.kind, metric=m.metric,
                                        period=m.period, effect=m.credited_after, base=m.reported, reported=m.reported,
                                        reported_without=m.reported - m.credited_after, threshold=m.threshold,
                                        direction=m.direction, missed_without=True, headroom_used=None, attached=True,
                                        reasoning=reasoning))
                attached_any = True
                lead.tags = [*lead.tags, f"motive: {m.motive_id}"]
                who = ", ".join(f"{p.person_id} ({p.role})" for p in m.persons if p.role != "administers")
                lead.summary = f"{lead.summary} Motive: {reasoning}; persons on it: {who or 'nobody named'}."
                continue
            inside = [r for r in entries if m.period_start <= r["date"] <= m.period_end]
            if not inside:
                continue
            if m.driver == "unknown":
                reasons.append(f"{m.metric} ({m.period}): metric not computable from the ledger")
                continue
            persons = {p.person_id for p in m.persons if p.role in ("paid_on", "measured_by")}
            if m.driver == "revenue":
                if persons:
                    mine = [r for r in inside if r["memo_person"] in persons]
                    if not mine and not any(r["memo_person"] for r in inside) and persons & set(lead.candidate_person_ids):
                        mine = inside
                    inside = mine
                    if not inside:
                        continue
                effect = sum(r["revenue_net"] for r in inside)
                base = m.reported
                without = m.reported - effect
            else:
                effect = sum(r["profit"] for r in inside)
                base = period_profit(m)
                if m.form == "absolute":
                    without = m.reported - effect
                elif base <= 0 or base < BASE_MIN_MULTIPLE * abs(effect):
                    reasons.append(f"{m.metric} ({m.period}): the ledger profit of the period ({base:,.2f}) is too "
                                   f"small against the entries' effect ({effect:,.2f}) to recompute the ratio")
                    continue
                else:
                    without = m.reported * ((base - effect) / base if m.form == "proportional"
                                            else base / (base - effect))
            if abs(effect) < 0.005:
                continue
            missed = _fails(m.direction, without, m.threshold) and not _fails(m.direction, m.reported, m.threshold)
            toward = (m.reported - without > 0) if m.direction == "min" else (without - m.reported > 0)
            used = None
            if m.headroom and m.headroom > 0 and abs(without) != float("inf"):
                used = abs(m.reported - without) / m.headroom
            attached = toward and (missed or (used is not None and used >= MATERIAL))
            fmt = (lambda v: f"{v:,.2f}") if abs(m.threshold) >= 1000 else (lambda v: f"{v:.3g}")
            reasoning = (f"{m.kind} {m.metric} ({m.period}, {m.source_path}): reported {fmt(m.reported)} against "
                         f"{'at least' if m.direction == 'min' else 'at most'} {fmt(m.threshold)}; the lead's "
                         f"{'revenue' if m.driver == 'revenue' else 'profit'} effect in the period is "
                         f"{effect:,.2f}"
                         + (f" of a ledger profit of {base:,.2f}" if m.driver == "profit" and m.form != "absolute"
                            else "")
                         + f"; without these entries it would be {fmt(without) if abs(without) != float('inf') else 'undefined'}"
                         + (" — the threshold would have been missed" if missed else
                            f" — {used:.0%} of the headroom" if used is not None else ""))
            links.append(MotiveLink(lead_id=lead.lead_id, motive_id=m.motive_id, kind=m.kind, metric=m.metric,
                                    period=m.period, effect=round(effect, 2), base=base, reported=m.reported,
                                    reported_without=without, threshold=m.threshold, direction=m.direction,
                                    missed_without=missed, headroom_used=used, attached=attached,
                                    reasoning=reasoning))
            if attached:
                attached_any = True
                lead.tags = [*lead.tags, f"motive: {m.motive_id}"]
                who = ", ".join(f"{p.person_id} ({p.role})" for p in m.persons) or "nobody named"
                lead.summary = f"{lead.summary} Motive: {reasoning}; persons on it: {who}."
            else:
                reasons.append(reasoning)
        if not attached_any:
            why = ("; ".join(reasons[:3]) if reasons else "no documented target covers the period of its entries")
            lead.summary = f"{lead.summary} No computed link to a target: {why}."
    return links, notes


def case_motives(db, case: Path) -> tuple[list[Motive], list[str]]:
    """Motives of a case directory (records/ and the documents already held), periods read on the
    ledger's own fiscal calendar."""
    from auditclue.leads import books
    fy = books.fiscal_calendar(db).fy_start_month
    return load_motives(Path(case) / "records", Path(case) / "documents", fy_start_month=fy)
