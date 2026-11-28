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
            and ((cells[0][0] == "th" and cells[1][0] == "td") or (cells[0][0] == "td" and cells[1][0] == "td"))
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


def read_document(path: Path, content_type: str) -> ParsedDocument:
    if not path.is_file():
        return ParsedDocument(status="unreadable")
    if content_type == "application/pdf" or path.suffix.lower() == ".pdf":
        return ParsedDocument(status="needs_reader")
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if content_type == "text/csv" or path.suffix.lower() == ".csv":
        return read_csv(text)
    if content_type == "text/html" or path.suffix.lower() in (".html", ".htm"):
        return read_html(text)
    return ParsedDocument(status="needs_reader")


def is_empty(value: str) -> bool:
    return value.strip().lower() in NONE_VALUES
