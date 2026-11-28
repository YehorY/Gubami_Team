"""Document readers: turn a purchased document into long-format field rows, without any LLM.

Every reader returns `ParsedDocument.fields`: (section, row, field, value) tuples.

- HTML: label/value pairs (`div.lb` + `div.vl`, `table.kv` th/td) go to section "", row 0; data tables
  (`table.lines`, other tables with a header row) go to their heading (`h3`) or "table<n>", one row per
  record; messages (`div.msg`) go to section "message" with fields from/date/to/subject/body.
- CSV: the key/value preamble goes to section ""; each following table goes to its title line (a one-cell
  line before the header) or "table<n>".
- PDF: no reader yet (`status = "needs_reader"`), so S6 records it as a gap rather than guessing.

The reader never decides anything; S6 turns fields into facts.
"""

import csv
import io
import re
import struct
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

NONE_VALUES = {"", "-", "none recorded", "n/a"}


@dataclass
class ParsedDocument:
    title: str = ""
    status: str = "parsed"  # parsed | needs_reader | unreadable
    fields: list[tuple[str, int, str, str]] = field(default_factory=list)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _Html(HTMLParser):
    """A small state machine over the challenge's document markup."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.doc = ParsedDocument()
        self.stack: list[tuple[str, str]] = []  # (tag, class)
        self.buf: list[str] | None = None
        self.capture: str | None = None  # what the current text buffer is for
        self.pending_label: str | None = None
        self.heading = ""
        self.tables = 0
        self.table: dict | None = None
        self.msg: dict | None = None
        self.msgs = 0
        self.skip = 0  # inside <style>/<script>
        self.is_receipt = False

    # -- helpers -------------------------------------------------------------------------------
    def _start(self, what: str):
        self.capture, self.buf = what, []

    def _end(self) -> str:
        text = _clean("".join(self.buf or []))
        self.capture, self.buf = None, None
        return text

    def _add(self, section: str, row: int, name: str, value: str):
        if name:
            self.doc.fields.append((section, row, name, value))

    # -- parser callbacks ----------------------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        cls = dict(attrs).get("class", "") or ""
        self.stack.append((tag, cls))
        classes = set(cls.split())
        if tag == "body" and ({"g-receipt", "t-expense_receipt"} & classes):
            self.is_receipt = True
        if tag in ("style", "script"):
            self.skip += 1
        elif tag == "h1" and not self.doc.title:
            self._start("title")
        elif tag == "h3":
            self._start("heading")
        elif tag == "div" and "lb" in classes:
            self._start("label")
        elif tag == "div" and "vl" in classes and self.pending_label is not None:
            self._start("value")
        elif tag == "table":
            kind = "kv" if "kv" in classes else ("skip" if "pfrow" in classes else "data")
            if kind == "data":
                self.tables += 1
            self.table = {"kind": kind, "header": [], "row": [], "rows": 0, "in_head": False, "cell": None}
        elif self.table is not None and tag == "thead":
            self.table["in_head"] = True
        elif self.table is not None and tag == "tr":
            self.table["row"] = []
        elif self.table is not None and tag in ("th", "td"):
            self._start("cell")
        elif tag == "div" and "msg" in classes:
            self.msg = {"from": "", "date": "", "to": "", "subject": "", "body": ""}
        elif self.msg is not None and tag == "span" and "f" in classes:
            self._start("msg_from")
        elif self.msg is not None and tag == "span" and "d" in classes:
            self._start("msg_date")
        elif self.msg is not None and tag == "div" and "to" in classes:
            self._start("msg_to")
        elif self.msg is not None and tag == "div" and "subj" in classes:
            self._start("msg_subject")
        elif self.msg is not None and tag == "div" and "b" in classes:
            self._start("msg_body")

    def handle_endtag(self, tag):
        cls = self.stack.pop()[1] if self.stack else ""
        classes = set(cls.split())
        if tag in ("style", "script"):
            self.skip = max(0, self.skip - 1)
            return
        if self.capture == "title" and tag == "h1":
            self.doc.title = self._end()
        elif self.capture == "heading" and tag == "h3":
            self.heading = self._end()
        elif self.capture == "label" and tag == "div":
            self.pending_label = self._end()
        elif self.capture == "value" and tag == "div":
            self._add("", 0, self.pending_label or "", self._end())
            self.pending_label = None
        elif self.capture == "cell" and tag in ("th", "td") and self.table is not None:
            self.table["row"].append((tag, self._end()))
        elif self.table is not None and tag == "tr":
            self._row_done()
        elif self.table is not None and tag == "thead":
            self.table["in_head"] = False
        elif tag == "table" and self.table is not None:
            self.table = None
            self.heading = ""
        elif self.msg is not None and self.capture and self.capture.startswith("msg_") and tag in ("span", "div"):
            key = self.capture[4:]
            text = self._end()
            self.msg[key] = text[4:].strip() if key == "to" and text.lower().startswith("to:") else text
        elif self.msg is not None and tag == "div" and "msg" in classes:
            for key, value in self.msg.items():
                self._add("message", self.msgs, key, value)
            self.msgs += 1
            self.msg = None

    def _row_done(self):
        t = self.table
        cells = t["row"]
        if t["kind"] == "skip" or not cells:
            return
        if t["kind"] == "kv" or (
            len(cells) == 2
            and not t["header"]
            and ((cells[0][0] == "th" and cells[1][0] == "td") or (self.is_receipt and cells[0][0] == "td" and cells[1][0] == "td"))
            and cells[0][1]
        ):
            self._add("", 0, cells[0][1], cells[1][1])
        elif t["in_head"] or (not t["header"] and all(kind == "th" for kind, _ in cells)):
            t["header"] = [text for _, text in cells]
        elif t["header"]:
            section = self.heading or f"table{self.tables}"
            for name, (_, value) in zip(t["header"], cells):
                self._add(section, t["rows"], name, value)
            t["rows"] += 1

    def handle_data(self, data):
        if not self.skip and self.buf is not None:
            self.buf.append(data)


def read_html(text: str) -> ParsedDocument:
    parser = _Html()
    parser.feed(text)
    parser.close()
    return parser.doc


def read_csv(text: str) -> ParsedDocument:
    doc = ParsedDocument()
    blocks: list[list[list[str]]] = [[]]
    for row in csv.reader(io.StringIO(text)):
        if any(cell.strip() for cell in row):
            blocks[-1].append([cell.strip() for cell in row])
        elif blocks[-1]:
            blocks.append([])
    blocks = [b for b in blocks if b]
    if not blocks:
        return ParsedDocument(status="unreadable")
    first = blocks[0]
    if all(len(r) <= 2 for r in first):  # key/value preamble
        for r in first:
            if r[0] == "Record" and not doc.title:
                doc.title = r[1] if len(r) > 1 else ""
            else:
                doc.fields.append(("", 0, r[0], r[1] if len(r) > 1 else ""))
        blocks = blocks[1:]
    for n, block in enumerate(blocks, start=1):
        title = ""
        if len(block[0]) == 1 and len(block) > 1:
            title, block = block[0][0], block[1:]
        header, body = block[0], block[1:]
        section = title or f"table{n}"
        for i, r in enumerate(body):
            for name, value in zip(header, r):
                doc.fields.append((section, i, name, value))
    return doc


PDF_LABELS = {
    "entity", "registration number", "registered address", "account", "account holder", "holder address",
    "beneficiary account", "beneficiary name", "debit account", "debited account", "credited account",
    "payer account", "paid to account", "payroll account", "expense reimbursement account", "home address",
    "remittance account", "bank account", "supplier", "customer", "employee", "claimant", "person id",
    "employee number", "manager", "department", "title", "site", "payment terms", "terms (days)",
    "total", "total claimed", "subtotal", "tax", "amount", "receipt no.", "invoice", "invoice number",
    "date", "paid by", "payee name as keyed", "address as keyed", "requested by", "accepted by",
    "approved by", "prepared by", "approval recorded by", "account entered on that payment by",
    "duplicate check overridden by", "beneficiary account keyed manually by", "billing release overridden by",
    "supplier onboarded by", "changed by", "logged by", "reason", "purpose",
}
_PDF_SEG = re.compile(r"\S+(?: \S+)*")
_PDF_GLUED = re.compile(r"(\d)([A-Z][a-z])")
_PDF_HEADING = re.compile(r"^[A-Z][A-Za-z &/()-]{2,45}$")
_PDF_TABLE_SECTIONS = {
    "shareholders", "members", "partners", "directors and officers", "managers and officers",
    "earnings", "deductions", "emergency contacts and household", "hr actions", "items", "lines",
}


def _norm_pdf_label(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(":").lower()


_PDF_CONTINUATION = re.compile(r"^(?:of|to|for|by|on|in|at|from|with|and|or)\b", re.IGNORECASE)
_PDF_VALUE_START = re.compile(r"^(?:\d|USD|EUR|GBP|ACCT-|REGX?-|INV-|EC-|p-\d)", re.IGNORECASE)


def read_pdf(path: Path) -> ParsedDocument:
    """Lightweight text-layer PDF parser via pypdf.

    Raises RuntimeError loudly if `pypdf` is not installed (never silently falls back to needs_reader).
    Returns status='needs_reader' only when the file itself is malformed or has no extractable text layer.
    """
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:
        raise RuntimeError("pypdf is required to read PDF documents; run `uv sync`") from exc
    try:
        reader = PdfReader(str(path))
        pages = [(page.extract_text(extraction_mode="layout") or "") for page in reader.pages]
    except (PdfReadError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, zlib.error, struct.error, UnicodeDecodeError):
        return ParsedDocument(status="needs_reader")

    return _parse_pdf_pages(pages)


def _parse_pdf_pages(pages: list[str]) -> ParsedDocument:
    doc = ParsedDocument()
    labels_sorted = sorted(PDF_LABELS, key=len, reverse=True)
    section = ""
    table_header: list[str] = []
    table_row = 0

    for page in pages:
        lines = [_PDF_GLUED.sub(r"\1  \2", ln) for ln in page.splitlines()]
        pending: list[tuple[int, str]] = []  # (col, label) for stacked label/value pairs
        for raw_line in lines:
            segs = [(m.start(), m.group(0).strip()) for m in _PDF_SEG.finditer(raw_line) if m.group(0).strip()]
            if not segs:
                table_header = []
                continue
            texts = [t for _, t in segs]
            # Flush stacked label -> value on next line at similar column
            if pending:
                for col, lbl in pending:
                    val = next((t for c, t in segs if abs(c - col) <= 4 and _norm_pdf_label(t) not in PDF_LABELS), None)
                    if val:
                        doc.fields.append(("", 0, lbl, val))
                pending = []

            # Known section heading (e.g. "Shareholders", "Directors and officers", "Partners")
            if len(texts) == 1 and _norm_pdf_label(texts[0]) in _PDF_TABLE_SECTIONS:
                section = texts[0].strip()
                table_header = []
                table_row = 0
                continue

            # Inside a titled table section: header line (e.g. Name / Holding / Role) followed by rows
            if section:
                if not table_header and len(texts) >= 2 and all(len(t) <= 30 and not re.search(r"\d", t) for t in texts):
                    table_header = [t.strip() for t in texts]
                    continue
                if table_header:
                    if len(texts) == len(table_header):
                        for h_name, val in zip(table_header, texts):
                            doc.fields.append((section, table_row, h_name, val))
                        table_row += 1
                        continue
                    table_header = []
                    section = ""

            # Inline pairs on the same line: [label, value] or "Label value"
            i = 0
            while i < len(segs):
                col, txt = segs[i]
                key = _norm_pdf_label(txt)
                if key in PDF_LABELS:
                    if i + 1 < len(segs) and _norm_pdf_label(segs[i + 1][1]) not in PDF_LABELS:
                        doc.fields.append(("", 0, txt.rstrip(":"), segs[i + 1][1]))
                        i += 2
                        continue
                    pending.append((col, txt.rstrip(":")))
                else:
                    lowered = txt.lower()
                    for lbl in labels_sorted:
                        if lowered.startswith(lbl + ":") or (lowered.startswith(lbl + " ") and len(txt) > len(lbl) + 1):
                            has_colon = lowered.startswith(lbl + ":")
                            val = txt[len(lbl):].strip().lstrip(":").strip()
                            if not val or _PDF_CONTINUATION.match(val):
                                break
                            # Single-word labels without a colon only split when the value looks like a concrete value
                            if has_colon or " " in lbl or _PDF_VALUE_START.match(val):
                                doc.fields.append(("", 0, txt[:len(lbl)].rstrip(":"), val))
                            break
                i += 1

    if len(doc.fields) < 2:
        return ParsedDocument(status="needs_reader")
    return doc


def read_document(path: Path, content_type: str) -> ParsedDocument:
    if not path.is_file():
        return ParsedDocument(status="unreadable")
    if content_type == "application/pdf" or path.suffix.lower() == ".pdf":
        return read_pdf(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if content_type == "text/csv" or path.suffix.lower() == ".csv":
        return read_csv(text)
    if content_type == "text/html" or path.suffix.lower() in (".html", ".htm"):
        return read_html(text)
    return ParsedDocument(status="needs_reader")


def is_empty(value: str) -> bool:
    return value.strip().lower() in NONE_VALUES
