"""Text PDFs: extract the layout text with pypdf, then find known labels and upper-case tables.

The layout text keeps columns apart with runs of two or more spaces. A line is cut into segments
(with their column offsets); a segment that is a known label pairs with the next segment, or with
the segment just below it when the label stands alone (`AMOUNT` over `USD 65,269.74`). A segment
that starts with a known label (`Registration number REG-1`, `Value date 2025-01-02`) splits after
the label. A line of upper-case column headers starts a table, titled by the upper-case line above.
"""

import re
from pathlib import Path

from auditclue.reader_common import Pair, Parsed, Table, norm_label

_SEGMENT = re.compile(r"\S+(?: \S+)*")
_GLUED = re.compile(r"(\d)([A-Z][a-z])")
_HEADING = re.compile(r"^[A-Z][A-Z &/()-]*$")  # a section title: upper-case words, no digits
_PAGE_FOOTER = re.compile(r"\bPage \d+ of \d+\b")
_HEADER_CELL = re.compile(r"^[A-Z][A-Z0-9 ()./&-]*$")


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


def parse_pdf_text(pages: list[str], known_labels: set[str]) -> Parsed:
    labels = sorted(known_labels, key=len, reverse=True)
    parsed = Parsed(text="\n".join(pages))
    for page_number, page in enumerate(pages, start=1):
        # columns the layout glued together ("4,374.83Tax and ...") are pulled apart
        lines = [_GLUED.sub(r"\1  \2", line) for line in page.splitlines()]
        segments = [_segments(line) for line in lines]
        table: Table | None = None
        table_column = 0  # where the table's first header starts; rows start there too
        pending: list[tuple[int, str, int]] = []  # (column, label, line number) of lone labels
        last_heading: str | None = None
        for number, segs in enumerate(segments, start=1):
            locator = f"page {page_number} line {number}"
            if not segs:
                continue
            texts = [text for _, text in segs]
            if table is not None:
                if len(texts) == len(table.headers) and abs(segs[0][0] - table_column) <= 3 and not any(
                        _PAGE_FOOTER.search(t) for t in texts):
                    table.rows.append(texts)
                    continue
                table = None
            if len(texts) >= 2 and all(_HEADER_CELL.match(t) for t in texts):
                title = last_heading
                base = f'page {page_number} table "{title}"' if title else f"page {page_number} table {number}"
                table = Table(texts, [], base, title)
                table_column = segs[0][0]
                parsed.tables.append(table)
                last_heading = None
                continue
            if len(texts) == 1 and _HEADING.match(texts[0]) and norm_label(texts[0]) not in known_labels:
                last_heading = texts[0]
            for column, label, line_number in pending:  # a lone label takes the value just below it
                below = next((t for start, t in segs if abs(start - column) <= 3), None)
                if below is not None and norm_label(below) not in known_labels:
                    parsed.pairs.append(Pair(label, [below], f"page {page_number} line {line_number}-{number}"))
            pending = []
            index = 0
            while index < len(segs):
                start, text = segs[index]
                key = norm_label(text)
                if key in known_labels:
                    following = segs[index + 1][1] if index + 1 < len(segs) else None
                    if following is not None and norm_label(following) not in known_labels:
                        parsed.pairs.append(Pair(text, [following], locator))
                        index += 2
                        continue
                    pending.append((start, text, number))
                else:
                    split = _split_label(text, labels)
                    if split:
                        parsed.pairs.append(Pair(split[0], [split[1]], locator))
                index += 1
    return parsed
