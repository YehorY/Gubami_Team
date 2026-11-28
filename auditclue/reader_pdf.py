"""Text PDFs: extract the layout text with pypdf, then find labelled values, tables and parties.

The layout text keeps columns apart with runs of two or more spaces. Each line is cut into
segments with their column offsets. Rules, in order, for each line:
- a line of upper-case column headers starts a table (titled by the upper-case heading above it);
  each later line is placed cell by cell under the nearest header; a row must fill the first column;
  a single cell directly under a row is a wrapped continuation of that row's cell (joined, and the
  document is flagged `unsure` so the LLM checks it); a line that fits no column ends the table;
- a known label standing alone takes the value just below it (same left or right edge, or
  overlapping): `AMOUNT` over `USD 65,269.74`, `DATE` over `01/02/2025`;
- a segment directly under a labelled value, at the same column, continues that value;
- a known label pairs with the next segment, or splits off a value it starts (`Value date 2025-01-02`);
- any other short label-like segment followed by a value is kept as a pair too (no label is dropped);
- the letterhead organisation (with its registry ID just below, when present) is the issuer, and a
  line made only of organisation names (contract title blocks) names the parties.
"""

import re
from pathlib import Path

from auditclue.facts import ACTOR_KINDS
from auditclue.reader_common import LABEL_KINDS, Pair, Parsed, Table, norm_label

_SEGMENT = re.compile(r"\S+(?: \S+)*")
_GLUED = re.compile(r"(\d)([A-Z][a-z])")
_HEADING = re.compile(r"^[A-Z][A-Z &/()-]*$")  # a section title: upper-case words, no digits
_PAGE_FOOTER = re.compile(r"\bPage \d+ of \d+\b")
_HEADER_CELL = re.compile(r"^[A-Z][A-Z0-9 ()./&-]*$")
_LABEL_LIKE = re.compile(r"^[A-Z][A-Za-z'/&().-]*(?: [A-Za-z'/&().-]+){0,5}:?$")
_ORG = re.compile(r"\b(?:Inc|LLC|Ltd|Limited|Co|Corp|Corporation|Company|Bank|plc|LLP|GmbH|AG|Trust|Registrar)\b",
                  re.IGNORECASE)
_REGISTRY_ID = re.compile(r"^[A-Z]{2,}-\d{4,}$")
_LETTERHEAD_LINES = 8
_TABLE_GAP = 4  # more blank lines than this between rows ends a table


def pdf_pages(path: Path) -> list[str]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text(extraction_mode="layout") or "")
        except Exception:  # noqa: BLE001 - a broken page reads as empty; the LLM path takes over
            pages.append("")
    return pages


def _segments(line: str) -> list[tuple[int, str]]:
    found = []
    for match in _SEGMENT.finditer(line):
        start = match.start()
        for piece in re.split(r"\s+·\s+", match.group(0)):
            if piece:
                found.append((start, piece))
            start += len(piece) + 3
    return found


def _split_label(text: str, labels: list[str]) -> tuple[str, str] | None:
    lowered = text.casefold()
    for label in labels:  # longest first
        if lowered.startswith(label + " ") and len(text) > len(label) + 1:
            value = text[len(label) :].strip()
            # a one-word label only splits off a value with a digit ("No. INV-1", not "Customer contract file")
            if " " in label or re.search(r"\d", value):
                return text[: len(label)], value
    return None


def _below(start: int, end: int, segment: tuple[int, str]) -> bool:
    s, text = segment
    e = s + len(text)
    return abs(s - start) <= 3 or abs(e - end) <= 6 or (s < end and start < e)


def _distance(span: tuple[int, int], start: int, end: int) -> int:
    return 0 if start < span[1] and span[0] < end else min(abs(start - span[1]), abs(span[0] - end))


def _columns(spans: list[tuple[int, int]], segs: list[tuple[int, str]]) -> list[int]:
    """Column of each segment: order-preserving, one segment per column, least total distance to the
    headers (right-aligned numbers sit nearer the next header than their own). With more segments
    than columns, each takes its nearest column (the caller then sees two pieces in one column)."""
    boxes = [(s, s + len(t)) for s, t in segs]
    if len(boxes) > len(spans):
        return [min(range(len(spans)), key=lambda j: (_distance(spans[j], *box), j)) for box in boxes]
    inf = float("inf")
    best = [[inf] * len(spans) for _ in boxes]
    back = [[-1] * len(spans) for _ in boxes]
    for j in range(len(spans)):
        best[0][j] = _distance(spans[j], *boxes[0])
    for i in range(1, len(boxes)):
        for j in range(i, len(spans)):
            k = min(range(j), key=lambda k: best[i - 1][k])
            if best[i - 1][k] < inf:
                best[i][j], back[i][j] = best[i - 1][k] + _distance(spans[j], *boxes[i]), k
    j = min(range(len(spans)), key=lambda j: best[-1][j])
    result = [j]
    for i in range(len(boxes) - 1, 0, -1):
        j = back[i][j]
        result.append(j)
    return result[::-1]


class _Page:
    def __init__(self, parsed: Parsed, page_number: int, known: set[str], labels: list[str]):
        self.parsed, self.page, self.known, self.labels = parsed, page_number, known, labels
        self.table: Table | None = None
        self.spans: list[tuple[int, int]] = []
        self.last_row_line = -10
        self.last_row_cells = 0
        self.header_line = -10
        self.heading: str | None = None
        self.pending: list[tuple[int, int, str, int]] = []  # lone labels: start, end, label, line
        self.previous_pairs: list[tuple[int, int, Pair, int]] = []  # value start, end, pair, line

    def warn(self, message: str, unsure: bool = False) -> None:
        self.parsed.warnings.append(f"page {self.page} {message}")
        self.parsed.unsure = self.parsed.unsure or unsure

    def is_label(self, text: str) -> bool:
        return norm_label(text) in self.known

    # --- tables ------------------------------------------------------------------------------

    def start_table(self, number: int, segs: list[tuple[int, str]]) -> None:
        texts = [t for _, t in segs]
        title = self.heading
        base = f'page {self.page} table "{title}"' if title else f"page {self.page} table {number}"
        self.table = Table(texts, [], base, title)
        self.spans = [(s, s + len(t)) for s, t in segs]
        self.parsed.tables.append(self.table)
        self.heading = None
        self.last_row_line = -10
        self.header_line = number

    def table_line(self, number: int, segs: list[tuple[int, str]]) -> bool:
        """Place a line in the open table; False when the line does not belong to it."""
        assert self.table is not None
        if number - max(self.last_row_line, self.header_line) > _TABLE_GAP:
            return False  # a wide vertical gap ends the table
        cells: list[list[str]] = [[] for _ in self.spans]
        for column, (_, text) in zip(_columns(self.spans, segs), segs, strict=True):
            cells[column].append(text)
        filled = [i for i, c in enumerate(cells) if c]
        values = [" ".join(c) for c in cells]
        single_text = len(segs) == 1 and not self.is_label(segs[0][1]) and not _HEADING.match(segs[0][1])
        if (single_text and self.table.rows and number == self.last_row_line + 1 and self.last_row_cells >= 2
                and not re.search(r"\d", segs[0][1])):
            row = self.table.rows[-1]
            column = filled[0]
            row[column] = f"{row[column]} {values[column]}".strip()
            self.last_row_line, self.last_row_cells = number, 1
            self.warn(f"line {number}: joined a wrapped cell into {row[column]!r} (table {self.table.title!r})",
                      unsure=True)
            return True
        first = next((start for column, (start, _) in zip(_columns(self.spans, segs), segs, strict=True)
                      if column == 0), None)
        if first is None or abs(first - self.spans[0][0]) > 4:
            return False  # a row starts under the first header (the first column is left-aligned)
        if any(len(c) > 1 for c in cells):
            self.warn(f"line {number}: two pieces of text under one column of table {self.table.title!r}",
                      unsure=True)
        self.table.rows.append(values)
        self.last_row_line, self.last_row_cells = number, len(filled)
        return True

    # --- one line ----------------------------------------------------------------------------

    def line(self, number: int, segs: list[tuple[int, str]], consumed: set[int]) -> None:
        texts = [t for _, t in segs]
        locator = f"page {self.page} line {number}"
        if len(texts) >= 2 and all(_HEADER_CELL.match(t) for t in texts):
            self.start_table(number, segs)
            self.pending, self.previous_pairs = [], []
            return
        if self.table is not None:
            if self.table_line(number, segs):
                return
            self.table = None
        if len(texts) == 1 and _HEADING.match(texts[0]) and not self.is_label(texts[0]):
            self.heading = texts[0]
        # lone labels from the line above take their value from this line
        for start, end, label, line_number in self.pending:
            index = next((i for i, seg in enumerate(segs) if i not in consumed and _below(start, end, seg)), None)
            if index is not None and not self.is_label(segs[index][1]):
                consumed.add(index)
                self.parsed.pairs.append(Pair(label, [segs[index][1]], f"page {self.page} line {line_number}-{number}"))
            elif LABEL_KINDS.get(norm_label(label)) in ACTOR_KINDS:
                self.warn(f"line {line_number}: no value found for {label!r}", unsure=True)
        self.pending = []
        # a segment straight under a labelled value continues it (a wrapped value)
        continued: list[tuple[int, int, Pair, int]] = []
        for value_start, value_end, pair, line_number in self.previous_pairs:
            if number != line_number + 1:
                continue
            for index, (start, text) in enumerate(segs):
                before = segs[index - 1][1] if index > 0 else None
                aligned = abs(start - value_start) <= 8 and start < value_end
                if (index not in consumed and aligned and not self.is_label(text)
                        and not (before and self.is_label(before))):
                    consumed.add(index)
                    pair.lines[-1] = f"{pair.lines[-1]} {text}"
                    self.warn(f"line {number}: joined a wrapped value of {pair.label!r}")
                    continued.append((value_start, max(value_end, start + len(text)), pair, number))
        self.previous_pairs = continued
        # an all-organisation line (contract title block) names the parties
        if (len(texts) >= 2 and len(set(texts)) == len(texts)
                and all(_ORG.search(t) and not re.search(r"\d", t) and not self.is_label(t) for t in texts)):
            for index, text in enumerate(texts):
                consumed.add(index)
                self.parsed.pairs.append(Pair("Party", [text], f"{locator} party {index + 1}"))
            return
        index = 0
        while index < len(segs):
            if index in consumed:
                index += 1
                continue
            start, text = segs[index]
            following = segs[index + 1] if index + 1 < len(segs) and index + 1 not in consumed else None
            if self.is_label(text):
                if following is not None and not self.is_label(following[1]):
                    pair = Pair(text, [following[1]], locator)
                    self.parsed.pairs.append(pair)
                    self.previous_pairs.append((following[0], following[0] + len(following[1]), pair, number))
                    index += 2
                    continue
                self.pending.append((start, start + len(text), text, number))
            elif (split := _split_label(text, self.labels)) is not None:
                pair = Pair(split[0], [split[1]], locator)
                self.parsed.pairs.append(pair)
                self.previous_pairs.append((start + len(text) - len(split[1]), start + len(text), pair, number))
            elif (following is not None and _LABEL_LIKE.match(text) and not self.is_label(following[1])
                  and not (_LABEL_LIKE.match(following[1]) and " " not in following[1])):
                pair = Pair(text.rstrip(":"), [following[1]], locator)
                self.parsed.pairs.append(pair)
                self.previous_pairs.append((following[0], following[0] + len(following[1]), pair, number))
                index += 2
                continue
            index += 1


def _letterhead(segments: list[list[tuple[int, str]]], parsed: Parsed) -> dict[int, set[int]]:
    """The first organisation name on page 1 (and a registry ID alone on a line just below it)."""
    consumed: dict[int, set[int]] = {}
    seen = 0
    for number, segs in enumerate(segments):
        if not segs:
            continue
        seen += 1
        if seen > _LETTERHEAD_LINES:
            break
        for index, (_, text) in enumerate(segs):
            if _ORG.search(text) and not re.search(r"\d", text):
                registry = None
                for later in range(number + 1, min(len(segments), number + 15)):
                    if len(segments[later]) == 1 and _REGISTRY_ID.match(segments[later][0][1]):
                        registry = segments[later][0][1]
                        break
                name = f"{text} ({registry})" if registry else text
                parsed.pairs.append(Pair("Issuer", [name], f"page 1 line {number + 1} letterhead"))
                consumed.setdefault(number, set()).add(index)
                return consumed
    return consumed


def parse_pdf_text(pages: list[str], known_labels: set[str]) -> Parsed:
    labels = sorted(known_labels, key=len, reverse=True)
    parsed = Parsed(text="\n".join(pages))
    for page_number, page in enumerate(pages, start=1):
        # columns the layout glued together ("4,374.83Tax and ...") are pulled apart
        lines = [_GLUED.sub(r"\1  \2", line) for line in page.splitlines()]
        segments = [[seg for seg in _segments(line) if not _PAGE_FOOTER.search(seg[1])] for line in lines]
        segments = [[] if any(_PAGE_FOOTER.search(t) for _, t in _segments(line)) else segs
                    for line, segs in zip(lines, segments, strict=True)]
        consumed = _letterhead(segments, parsed) if page_number == 1 else {}
        state = _Page(parsed, page_number, known_labels, labels)
        for number, segs in enumerate(segments, start=1):
            if segs:
                state.line(number, segs, set(consumed.get(number - 1, set())))
        for _start, _end, label, line_number in state.pending:
            if LABEL_KINDS.get(norm_label(label)) in ACTOR_KINDS:
                state.warn(f"line {line_number}: no value found for {label!r}", unsure=True)
    return parsed
