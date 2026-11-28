"""HTML documents: find labelled values, tables and messages by generic layout pattern.

Patterns (see docs/cortea/document_kinds.md): `.lb` + sibling `.vl`/`.big` cells, `.big` +
`.biglb`, `span.l` + `span.v`, `table.kv`/`table.totals` th/td rows, plain two-cell rows,
`.kvm` dotted lists, `table.lines` tables (titled by the section's `h3`), `.party` blocks,
`.addr` blocks with an `.a-name`, `.msg` messages, inline headers (`No. <b>x</b> · Date <b>y</b>`)
and the letterhead name. Nothing here knows which document kind it is reading.
"""

import re
from html.parser import HTMLParser

from auditclue.reader_common import Message, Pair, Parsed, Table, clean

VOID = {"br", "hr", "img", "meta", "link", "input", "col", "source", "wbr", "area", "base"}
SKIP = {"style", "script", "svg", "head"}
BLOCK = {"div", "p", "tr", "li", "h1", "h2", "h3", "h4", "table", "section", "header", "aside", "footer"}
INLINE_CLASSES = {"under", "sub", "ref", "num", "code"}


class Node:
    __slots__ = ("tag", "classes", "children", "parent")

    def __init__(self, tag: str, classes: list[str], parent: "Node | None"):
        self.tag, self.classes, self.children, self.parent = tag, classes, [], parent

    def has(self, cls: str) -> bool:
        return cls in self.classes

    @property
    def elements(self) -> list["Node"]:
        return [child for child in self.children if isinstance(child, Node)]

    def walk(self):
        for child in self.elements:
            yield child
            yield from child.walk()

    def find(self, cls: str) -> "Node | None":
        return next((node for node in self.walk() if node.has(cls)), None)

    def text(self, skip: str | None = None) -> str:
        parts: list[str] = []
        self._collect(parts, skip)
        return clean("".join(parts))

    def _collect(self, parts: list[str], skip: str | None) -> None:
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif not (skip and child.has(skip)):
                if child.tag in BLOCK:
                    parts.append(" ")
                child._collect(parts, skip)
                if child.tag in BLOCK:
                    parts.append(" ")

    def lines(self) -> list[str]:
        """One line per child `div` (multi-line values), else the whole text."""
        divs = [child for child in self.elements if child.tag == "div"]
        if divs and all(not isinstance(c, str) or not c.strip() for c in self.children):
            return [line for line in (div.text() for div in divs) if line]
        return [self.text()]

    def next_element(self) -> "Node | None":
        if self.parent is None:
            return None
        siblings = self.parent.elements
        index = siblings.index(self)
        return siblings[index + 1] if index + 1 < len(siblings) else None

    def previous_element(self) -> "Node | None":
        if self.parent is None:
            return None
        siblings = self.parent.elements
        index = siblings.index(self)
        return siblings[index - 1] if index > 0 else None

    def ancestor(self, tag: str | None = None, cls: str | None = None) -> "Node | None":
        node = self.parent
        while node is not None:
            if (tag is None or node.tag == tag) and (cls is None or node.has(cls)):
                return node
            node = node.parent
        return None


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", [], None)
        self.current = self.root
        self.skip_depth = 0
        self.title_parts: list[str] = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if self.skip_depth or tag in SKIP:
            if tag not in VOID:
                self.skip_depth += 1
            return
        node = Node(tag, (dict(attrs).get("class") or "").split(), self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        if not self.skip_depth and tag not in SKIP:
            self.current.children.append(Node(tag, (dict(attrs).get("class") or "").split(), self.current))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if self.skip_depth:
            if tag not in VOID:
                self.skip_depth -= 1
            return
        node = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        elif not self.skip_depth:
            self.current.children.append(data)


def _section_title(node: Node) -> str | None:
    section = node.ancestor(tag="section")
    if section is None:
        return None
    heading = next((child for child in section.elements if child.tag in ("h2", "h3")), None)
    return heading.text() if heading else None


def _qualify(locator: str, section: str | None) -> str:
    return f'section "{section}" {locator}' if section else locator


def _inline_pairs(node: Node) -> list[tuple[str, str]]:
    """`No. <b>690409</b> · Date <b>December 31, 2024</b>` or `No. PAYSLIP-1 · Pay date 2025-01-27`."""
    pairs: list[tuple[str, str]] = []
    bolds = [child for child in node.walk() if child.tag == "b"]
    if bolds:
        label: list[str] = []
        for child in node.children:
            if isinstance(child, str):
                label.append(child)
            elif child.tag == "b":
                name = clean("".join(label)).strip(" ·:")
                if name:
                    pairs.append((name, child.text()))
                label = []
            else:
                label.append(child.text())
        return pairs
    for part in node.text().split("·"):
        tokens = part.split()
        cut = next((i for i, token in enumerate(tokens) if i > 0 and re.search(r"\d", token)), None)
        if cut:
            pairs.append((" ".join(tokens[:cut]).rstrip(":"), " ".join(tokens[cut:])))
    return pairs


def parse_html(content: str) -> Parsed:
    builder = _TreeBuilder()
    builder.feed(content)
    builder.close()
    root = builder.root
    parsed = Parsed(title=clean("".join(builder.title_parts)) or None, text=root.text())
    pairs = parsed.pairs
    used: set[int] = set()  # ids of label nodes already consumed by a more specific pattern

    letterhead = root.find("lk-name") or root.find("name") or root.find("rname")
    if letterhead is not None and letterhead.text():
        pairs.append(Pair("Issuer", [letterhead.text()], "letterhead"))

    for node in root.walk():
        section = _section_title(node)
        if node.has("party"):
            role = next((c for c in node.elements if c.has("lb")), None)
            address = next((c for c in node.elements if c.has("addr")), None)
            if role is not None and address is not None:
                used.add(id(role))
                name = address.find("a-name")
                rest = [c.text() for c in address.elements if c is not name and c.text()]
                if name is not None and name.text():
                    pairs.append(Pair(role.text(), [name.text()], f'party "{role.text()}"', section))
                if rest:
                    pairs.append(Pair(f"{role.text()} address", rest, f'party "{role.text()}" address', section))
        elif node.has("addr") and node.ancestor(cls="party") is None:
            name = node.find("a-name")
            if name is not None and name.text():
                rest = [c.text() for c in node.elements if c is not name and c.text()]
                pairs.append(Pair("Party", [name.text()], f'addr "{name.text()}"', section))
                if rest:
                    pairs.append(Pair("Party address", rest, f'addr "{name.text()}" address', section))
        elif node.has("lb") and id(node) not in used:
            sibling = node.next_element()
            container = node.parent.classes[0] if node.parent is not None and node.parent.classes else "div"
            if sibling is not None and (sibling.has("vl") or sibling.has("big")):
                pairs.append(Pair(node.text(), sibling.lines(), _qualify(f'{container} "{node.text()}"', section),
                                  section))
            elif node.tag == "span" and node.parent is not None:
                value = node.parent.text(skip="lb")
                if value:
                    pairs.append(Pair(node.text(), [value], _qualify(f'{container} "{node.text()}"', section), section))
        elif node.has("biglb"):
            big = node.previous_element()
            if big is not None and big.has("big"):
                pairs.append(Pair(node.text(), big.lines(), f'big "{node.text()}"', section))
        elif node.tag == "span" and node.has("l"):
            value = node.next_element()
            if value is not None and value.has("v"):
                container = node.parent.classes[0] if node.parent is not None and node.parent.classes else "span"
                pairs.append(Pair(node.text(), [value.text()], f'{container} "{node.text()}"', section))
        elif node.has("kvm"):
            for row in node.elements:
                key = next((c for c in row.elements if c.has("k")), None)
                value = next((c for c in row.elements if c.tag == "b"), None)
                if key is not None and value is not None:
                    label = key.text(skip="dots").rstrip(":").strip()
                    pairs.append(Pair(label, value.lines(), _qualify(f'kvm "{label}"', section), section))
        elif node.tag == "table":
            _table(node, section, parsed)
        elif node.has("msg"):
            _message(node, parsed)
        elif node.classes and INLINE_CLASSES & set(node.classes) and node.find("lb") is None:
            for label, value in _inline_pairs(node):
                pairs.append(Pair(label, [value], f'inline "{label}"', section))
    return parsed


def _table(node: Node, section: str | None, parsed: Parsed) -> None:
    rows = [tr for tr in node.walk() if tr.tag == "tr" and tr.ancestor(tag="table") is node]
    if node.has("lines"):
        headers = [th.text() for tr in rows for th in tr.elements if th.tag == "th"]
        body = [[td.text() for td in tr.elements if td.tag == "td"] for tr in rows]
        body = [cells for cells in body if cells]
        title = section if section else None
        count = sum(1 for t in parsed.tables if t.title == title)
        base = f'lines "{title}"' if title else f"lines {len(parsed.tables) + 1}"
        if title and count:
            base += f" {count + 1}"
        parsed.tables.append(Table(headers, body, base, title))
        return
    kind = "table.kv" if node.has("kv") else "table.totals" if node.has("totals") else "table"
    for tr in rows:
        cells = tr.elements
        heads = [c for c in cells if c.tag == "th"]
        datas = [c for c in cells if c.tag == "td"]
        if heads and datas:
            label, value = heads[0].text(), datas[0]
        elif len(datas) == 2:
            label, value = datas[0].text(), datas[1]
        else:
            continue
        if label:
            parsed.pairs.append(Pair(label, value.lines(), _qualify(f'{kind} row "{label}"', section), section))


def _message(node: Node, parsed: Parsed) -> None:
    def part(cls: str) -> str:
        found = node.find(cls)
        return found.text() if found is not None else ""

    to = re.sub(r"^To:\s*", "", part("to"))
    body = node.find("b")
    paragraphs = [p.text() for p in body.walk() if p.tag == "p"] if body is not None else []
    text = " ".join(paragraphs) if paragraphs else (body.text() if body is not None else "")
    parsed.messages.append(Message(len(parsed.messages) + 1, part("f"), part("d"), to, part("subj"), text))
