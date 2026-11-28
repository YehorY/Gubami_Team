"""CSV documents: a key/value header block, then tables separated by blank lines.

A table block may start with a one-cell title line (`HR actions on the employee record`).
"""

import csv
import io

from auditclue.reader_common import Pair, Parsed, Table, clean


def parse_csv(content: str) -> Parsed:
    blocks: list[list[list[str]]] = [[]]
    for row in csv.reader(io.StringIO(content)):
        cells = [clean(cell) for cell in row]
        if not any(cells):
            if blocks[-1]:
                blocks.append([])
            continue
        blocks[-1].append(cells)
    blocks = [block for block in blocks if block]
    parsed = Parsed(text=content)
    for number, block in enumerate(blocks):
        if number == 0 and all(len(row) <= 2 for row in block):
            for row in block:
                label, value = row[0], row[1] if len(row) > 1 else ""
                if label.casefold() == "record":
                    parsed.title = value
                    continue
                parsed.pairs.append(Pair(label, [value], f'header "{label}"'))
            continue
        title = None
        if len(block) > 1 and len([cell for cell in block[0] if cell]) == 1 and len(block[1]) > 1:
            title = block[0][0]
            block = block[1:]
        base = f'table "{title}"' if title else f"table {len(parsed.tables) + 1}"
        parsed.tables.append(Table(block[0], block[1:], base, title))
    return parsed
