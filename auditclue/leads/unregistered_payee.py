"""Payments with their payee as written, and the delegation windows of the free records.

The shared building blocks of the approval finders (`self_approval`, `approval_over_limit`).

Payments are entries that credit a cash account: the accounts the payment sources (see `source_roles`) credit
in most of their entries; without payment sources, the account credited in the most distinct sources (said in
a note). An entry that also debits a cash account is a transfer, not a payment.

Payee names come from the memo. The template is derived per source from the data, never from a list of
wordings:
- prefix: the leading words (up to four, digits read as '#') shared by at least TEMPLATE_MIN memos and followed
  by at least TEMPLATE_MIN distinct words: the slot where a name varies ("Wire payment - <name> ...");
- the name: the run of capitalised words after the prefix (inner connectors such as "of" and "&" allowed),
  ending at the first lower-case or digit-bearing word ("<name> monthly retainer", "<name> inv 123");
  when a source writes its memos in one letter case, the run ends at the shortest trailing phrase shared by
  at least TEMPLATE_MIN different names instead (said in a note);
- with no prefix the slot counts only when at least TEMPLATE_MIN distinct names share the same trailing
  phrase, so "Bank service charge" is no payee called "Bank".
A source whose payments yield no slot at all is reported as "no payee name could be isolated for source X".

A payee is registered when a supplier, customer or staff name (normalised: lower case, punctuation as
spaces) equals the payee name or starts it at a word break, or when the memo names a staff employee number.
"""

import difflib
import re
from datetime import date

from auditclue.leads import query_rows, source_roles, sql_list
from auditclue.people import PeopleGraph, ref_id, table_columns
from auditclue.reader_common import normalise_date

PATTERN = "unregistered_payee"
TEMPLATE_MIN = 3
PREFIX_MAX = 4
NEAR_RATIO = 0.85
CONNECTORS = {"of", "and", "&", "de", "du", "la", "le", "van", "von", "der", "den", "y", "e", "et"}
PAYMENT_REQUIRES = ["entries.entry_number", "entries.posting_date", "entries.source", "entries.memo",
                    "entries.amount", "ledger_lines.entry_number", "ledger_lines.account", "ledger_lines.debit",
                    "ledger_lines.credit"]

# ---------------------------------------------------------------- shared: words and names


def norm(text: str) -> str:
    """Lower case, punctuation as spaces (as the counterparty matcher does)."""
    return " ".join(re.sub(r"[^\w&]+", " ", (text or "").lower()).split())


def _shape(token: str) -> str:
    return re.sub(r"\d+", "#", token.lower())


def _capitalised(token: str) -> bool:
    return bool(token) and token[0].isalpha() and token[0].isupper() and not any(c.isdigit() for c in token)


def _cap_run(tokens: list[str]) -> list[str]:
    run: list[str] = []
    for i, tok in enumerate(tokens):
        if _capitalised(tok):
            run.append(tok)
        elif tok.lower() in CONNECTORS and run and i + 1 < len(tokens) and _capitalised(tokens[i + 1]):
            run.append(tok)
        else:
            break
    return run


def _mixed_case(memos: list[str]) -> bool:
    letters = "".join(m for m in memos)
    return any(c.isupper() for c in letters) and any(c.islower() for c in letters)


class Registry:
    """Supplier, customer and staff names (normalised) and staff employee numbers."""

    def __init__(self, db, people: PeopleGraph):
        columns = table_columns(db)
        self.names: dict[str, tuple[str, str, str]] = {}  # norm -> (kind, id, name as written)
        self.missing: list[str] = []
        for table, id_col, kind in (("suppliers", "supplier_id", "supplier"), ("customers", "customer_id", "customer")):
            cols = columns.get(table, set())
            if "name" not in cols:
                self.missing.append(f"{table} list")
                continue
            ident = id_col if id_col in cols else "name"
            for row in query_rows(db, f"SELECT toString({ident}) AS i, toString(name) AS n FROM {table}"):
                if norm(row["n"]):
                    self.names.setdefault(norm(row["n"]), (kind, row["i"].strip(), row["n"].strip()))
        persons = people.persons()
        if not persons:
            self.missing.append("staff directory")
        for p in persons:
            if norm(p.name):
                self.names.setdefault(norm(p.name), ("staff", p.person_id, p.name))
        self.employee_nos = {p.employee_no.strip() for p in persons if p.employee_no and p.employee_no.strip()}
        self.first_words: dict[str, list[str]] = {}
        for key in self.names:
            self.first_words.setdefault(key.split(" ")[0], []).append(key)

    def match(self, payee: str) -> tuple[str, str, str] | None:
        """The registered party a payee name is (equal, or the registered name starts it at a word break)."""
        key = norm(payee)
        words = key.split(" ")
        for cand in self.first_words.get(words[0], []):
            if key == cand or key.startswith(cand + " "):
                return self.names[cand]
        return None

    def find_in(self, memo: str) -> tuple[str, str, str] | None:
        """The longest registered name the memo contains at word breaks, or None."""
        words = norm(memo).split(" ")
        best = None
        for i, word in enumerate(words):
            for cand in self.first_words.get(word, []):
                if " ".join(words[i:i + cand.count(" ") + 1]) == cand and (best is None or len(cand) > len(best)):
                    best = cand
        return self.names[best] if best else None

    def names_employee(self, memo: str) -> bool:
        return any(re.sub(r"^\W+|\W+$", "", t) in self.employee_nos for t in memo.split()) if self.employee_nos else False

    def resembles(self, payee: str) -> str | None:
        """A registered name the payee resembles: same first word (4+ letters) or a close spelling."""
        key = norm(payee)
        first = key.split(" ")[0]
        if len(first) >= 4:
            for cand in self.first_words.get(first, []):
                if cand != key:
                    return self.names[cand][2]
        best = None
        for cand, row in self.names.items():
            if abs(len(cand) - len(key)) <= 4 and cand[:1] == key[:1]:
                ratio = difflib.SequenceMatcher(None, key, cand).ratio()
                if ratio >= NEAR_RATIO and (best is None or ratio > best[0]):
                    best = (ratio, row[2])
        return best[1] if best else None


# ---------------------------------------------------------------- shared: payments and payees


def cash_accounts(db) -> tuple[list[str], str | None]:
    """Accounts credited by most entries of the payment sources; fallback (with a note) the account credited in
    the most distinct sources."""
    roles = source_roles(db)
    if roles.payment_sources:
        rows = query_rows(db, f"""
SELECT toString(account) AS account, uniqExact(entry_number) AS n,
       (SELECT uniqExact(entry_number) FROM ledger_lines WHERE source IN {sql_list(roles.payment_sources)}) AS total
FROM ledger_lines WHERE source IN {sql_list(roles.payment_sources)} AND credit > 0 GROUP BY account""")
        found = [r["account"] for r in rows if int(r["n"]) * 2 >= int(r["total"])]
        if found:
            return found, None
    rows = query_rows(db, "SELECT toString(account) AS account, uniqExact(source) AS s FROM ledger_lines "
                          "WHERE credit > 0 GROUP BY account ORDER BY s DESC, account LIMIT 1")
    if not rows:
        return [], "no ledger account is credited, so no payment could be found"
    return [rows[0]["account"]], (f"no payment source identified; the cash account is taken to be "
                                  f"'{rows[0]['account']}', credited in the most sources")


def _payment_rows(db, cash: list[str]) -> list[dict]:
    cols = table_columns(db).get("entries", set())
    prep = "preparer_id" if "preparer_id" in cols else "''"
    appr = "approver_id" if "approver_id" in cols else "''"
    return query_rows(db, f"""
WITH pay AS (
    SELECT entry_number FROM ledger_lines GROUP BY entry_number
    HAVING countIf(account IN {sql_list(cash)} AND credit > 0) > 0 AND countIf(account IN {sql_list(cash)} AND debit > 0) = 0
)
SELECT entry_number, toString(posting_date) AS posting_date, toString(source) AS source, memo,
       toFloat64(amount) AS amount, {prep} AS preparer_id, {appr} AS approver_id
FROM entries WHERE entry_number IN (SELECT entry_number FROM pay)""")


def _prefixes(memos: list[list[str]]) -> dict[tuple, int]:
    """Qualifying prefixes (as shapes) -> number of distinct next words."""
    counts: dict[tuple, int] = {}
    nexts: dict[tuple, set] = {}
    for tokens in memos:
        shapes = [_shape(t) for t in tokens]
        for n in range(1, min(PREFIX_MAX, len(tokens) - 1) + 1):
            key = tuple(shapes[:n])
            counts[key] = counts.get(key, 0) + 1
            nexts.setdefault(key, set()).add(shapes[n])
    return {k: len(nexts[k]) for k, c in counts.items() if c >= TEMPLATE_MIN and len(nexts[k]) >= TEMPLATE_MIN}


def _split_by_tail(rest: list[str], tails: dict[tuple, set]) -> list[str]:
    """One-case memos: the name ends where the shortest trailing phrase shared by TEMPLATE_MIN names begins."""
    for i in range(len(rest) - 1, 0, -1):
        if len(tails.get(tuple(_shape(t) for t in rest[i:]), ())) >= TEMPLATE_MIN:
            return [t for t in rest[:i] if not any(c.isdigit() for c in t)]
    return []


def extract_payees(rows: list[dict]) -> tuple[dict[str, str], list[str]]:
    """entry_number -> payee name as written, for the payment rows; plus notes for sources with no slot or with
    one-case memos."""
    by_source: dict[str, list[dict]] = {}
    for r in rows:
        by_source.setdefault(r["source"], []).append(r)
    payees: dict[str, str] = {}
    notes: list[str] = []
    for source, items in sorted(by_source.items()):
        tokens = [str(r["memo"] or "").split() for r in items]
        prefixes = _prefixes(tokens)
        mixed = _mixed_case([str(r["memo"] or "") for r in items])
        rests = []
        for toks in tokens:
            shapes = [_shape(t) for t in toks]
            best = max(((prefixes[tuple(shapes[:n])], n) for n in range(1, min(PREFIX_MAX, len(toks) - 1) + 1)
                        if tuple(shapes[:n]) in prefixes), default=None)
            rests.append((best[1] if best else 0, toks[best[1]:] if best else toks))
        tails: dict[tuple, set] = {}
        for _, rest in rests:
            for i in range(1, len(rest)):
                tails.setdefault(tuple(_shape(t) for t in rest[i:]), set()).add(tuple(_shape(t) for t in rest[:i]))
        found: dict[str, tuple[int, str, tuple]] = {}
        for r, (plen, rest) in zip(items, rests):
            name = _cap_run(rest) if mixed else _split_by_tail(rest, tails)
            if not name:
                continue
            tail = tuple(_shape(t) for t in rest[len(name):])
            found[r["entry_number"]] = (plen, " ".join(name).strip(" -,;:"), tail)
        # no prefix: the slot counts only when TEMPLATE_MIN names share the same trailing phrase
        groups: dict[tuple, set] = {}
        for plen, name, tail in found.values():
            if plen == 0:
                groups.setdefault(tail, set()).add(norm(name))
        kept = 0
        for entry, (plen, name, tail) in found.items():
            if len(norm(name)) >= 3 and (plen > 0 or len(groups.get(tail, ())) >= TEMPLATE_MIN):
                payees[entry] = name
                kept += 1
        if not kept:
            notes.append(f"{PATTERN}: note — no payee name could be isolated for source {source} "
                         f"({len(items)} payments): its memos show no varying name slot")
        elif not mixed:
            notes.append(f"{PATTERN}: note — memos of source {source} are in one letter case, so payee names end "
                         f"at a trailing phrase shared by several names and may carry extra words")
    return payees, notes


def _run_cache(db, key: str, compute):
    from auditclue import leads as pkg

    run = pkg._RUN
    if run is not None and run.get("db") is db:
        if key not in run:
            run[key] = compute()
        return run[key]
    return compute()


def payments(db, people: PeopleGraph) -> dict:
    """Payment rows with `payee` (name as written or None), `registered` (kind, id, name) or None; plus notes.
    Computed once per run_all."""
    return _run_cache(db, "payees", lambda: _payments(db, people))


def _payments(db, people: PeopleGraph) -> dict:
    notes: list[str] = []
    cash, note = cash_accounts(db)
    if note:
        notes.append(f"{PATTERN}: note — {note}")
    if not cash:
        return {"rows": [], "notes": notes, "registry": Registry(db, people), "cash": []}
    rows = _payment_rows(db, cash)
    registry = Registry(db, people)
    names, more = extract_payees([r for r in rows if not registry.names_employee(str(r["memo"] or ""))])
    notes += more
    for r in rows:
        r["payee"] = names.get(r["entry_number"])
        r["registered"] = registry.match(r["payee"]) if r["payee"] else None
        if r["payee"] is None and registry.names_employee(str(r["memo"] or "")):
            r["registered"] = ("staff", "", "an employee number")
    return {"rows": rows, "notes": notes, "registry": registry, "cash": cash}


# ---------------------------------------------------------------- shared: delegations


def _date(text) -> date | None:
    iso = normalise_date(str(text or ""))
    try:
        return date.fromisoformat(iso[:10]) if iso else None
    except ValueError:
        return None


def delegation_windows(db, people: PeopleGraph) -> tuple[dict[str, list[tuple[date, date]]] | None, str | None]:
    """Person id -> [(from, to)] of the delegations made to them, from the delegations table's own columns:
    the grantee is the column of staff references named like 'to'/'delegate' (else the last such column), the
    window the date columns named like from/start and to/end/until (else the first two date columns).
    (None, reason) when the table is missing, empty or unreadable."""
    if "delegations" not in table_columns(db):
        return None, "no delegations table in the free records"
    rows = people.delegations
    if not rows:
        return None, "the delegations table is empty"
    columns = list(rows[0].keys())

    def share(col, test):
        values = [r.get(col, "") for r in rows if str(r.get(col, "")).strip()]
        return sum(1 for v in values if test(v)) / len(values) if values else 0.0

    def person_of(value) -> str | None:
        pid = ref_id(str(value))
        if pid and people.by_id(pid):
            return pid
        p = people.by_name(str(value))
        return p.person_id if p else None

    person_cols = [c for c in columns if share(c, lambda v: person_of(v) is not None) >= 0.8]
    date_cols = [c for c in columns if share(c, lambda v: _date(v) is not None) >= 0.8]
    if not person_cols or len(date_cols) < 2:
        return None, (f"the delegations table has no readable grantee and date columns (columns: "
                      f"{', '.join(columns)})")
    grantee = next((c for c in person_cols if re.search(r"(^|_)(to|delegate[ed]*|grantee|recipient)($|_)", c)),
                   person_cols[-1])
    start = next((c for c in date_cols if re.search(r"from|start|begin", c)), date_cols[0])
    end = next((c for c in date_cols if c != start and re.search(r"(^|_)(to|end|until|expir\w*)($|_)", c)),
               next(c for c in date_cols if c != start))
    windows: dict[str, list[tuple[date, date]]] = {}
    for r in rows:
        pid, a, b = person_of(r.get(grantee, "")), _date(r.get(start)), _date(r.get(end))
        if pid and (a or b):
            windows.setdefault(pid, []).append((a or date.min, b or date.max))
    if not windows:
        return None, "no row of the delegations table names a staff member with a validity window"
    return windows, None


def covered(windows: dict | None, person_id: str, on: str) -> bool:
    if not windows:
        return False
    day = date.fromisoformat(on[:10])
    return any(a <= day <= b for a, b in windows.get(person_id, []))


def is_person(people: PeopleGraph, person_id: str) -> bool:
    """A staff member (with a staff list); without one, any id that is not one upper-case word like SYSTEM."""
    pid = (person_id or "").strip()
    if not pid:
        return False
    if people.persons():
        return people.by_id(pid) is not None
    return not re.fullmatch(r"[A-Z_]+", pid)
