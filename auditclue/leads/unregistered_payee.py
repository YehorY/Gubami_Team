"""unregistered_payee: money paid to a name in none of the supplier, customer or staff lists, approved by a
person who was not allowed to approve it.

Also the shared building blocks of the approval finders (`self_approval`, `approval_over_limit`): payments with
their payee as written, the delegation windows of the free records, and the payees the free records explain.

Payments are entries that credit a cash account: the accounts the payment sources (see `source_roles`) credit
in most of their entries; without payment sources, the account credited in the most distinct sources (said in
a note). An entry that also debits a cash account is a transfer, not a payment.

Payee names come from the memo, split on spaces and on / | ; and brackets. The template is derived per source
from the data, never from a list of wordings:
- prefix: the leading words (up to four, digits read as '#') shared by at least TEMPLATE_MIN memos and followed
  by at least TEMPLATE_MIN distinct words: the slot where a name varies ("Wire payment - <name> ...");
- the name: the run of capitalised words after the prefix (inner connectors such as "of" and "&" allowed),
  ending at the first lower-case or digit-bearing word ("<name> monthly retainer", "<name> inv 123");
  when a source writes its memos in one letter case, the run ends at the shortest trailing phrase shared by
  at least TEMPLATE_MIN different names instead (said in a note);
- purpose words learnt from the source: a last word that is followed by a number for TEMPLATE_MIN different
  names ("<name> Invoice 900"), or a last word that varies for one name in TEMPLATE_MIN ways ("<name> Retainer
  March / April / May"), is cut, unless it is a usual last word of registered names (Ltd, LLC: learnt from the
  supplier, customer and staff lists);
- with no prefix the slot counts only when at least TEMPLATE_MIN distinct names share the same trailing
  phrase, so "Bank service charge" is no payee called "Bank".
A source whose payments yield no slot is reported as "no payee name could be isolated for source X", one where
fewer than half of the payments yield a name with a note.

A payee is registered when a supplier, customer or staff name (normalised: lower case, punctuation as
spaces) equals the payee name or starts it at a word break, or when the memo names a staff employee number.

Explained payees (look-alikes that cap a lead at EXPLAINED_CAP even with the intersection): named in a
statutory, tax, lease, loan, insurance or agreement record (the text of such a record in the records index,
a record table whose name says so, or a records-index id cited in the memo), or intercompany (its first word is
the first word of the ledger's own company name).

A LEAD needs an approval the person was not allowed to give: payments to the payee prepared and approved by the
same person outside every delegation to them (needs a readable delegation register), or approved by someone
above their authority-matrix limit with no delegation covering the date. Strength = strength(extremity, total,
median payment, number of payments), extremity = 0.6 + 0.4 x the share of such payments (+ 0.05 for a regular
recurrence: fixed cadence or near-constant amounts); over-limit only: capped at OVER_LIMIT_CAP; explained:
capped at EXPLAINED_CAP, with the reason in the summary. Caps and order use the unclipped score; ties go to the
larger total, then more payments. At most MAX_LEADS leads.

Every other unregistered payee is no lead: `sweep_candidates()` lists them (name, payments, total, preparers,
first entry id, look-alike reason), unexplained ones first by total, as the population of a budgeted payee-file
sweep (one request per payee returns its payee setup and account holder). They carry no candidate persons.
"""

import difflib
import functools
import re
import statistics
from datetime import date
from pathlib import Path

from auditclue.leads import finder, make_lead, money, query_rows, source_roles, sql_list, strength
from auditclue.models import Lead
from auditclue.people import PeopleGraph, ref_id, table_columns
from auditclue.reader_common import normalise_date

PATTERN = "unregistered_payee"
TEMPLATE_MIN = 3
PREFIX_MAX = 4
EXPLAINED_CAP = 0.3
OVER_LIMIT_CAP = 0.5
MAX_LEADS = 40
SWEEP_NOTE_TOP = 10
CADENCE_CV = 0.35          # gaps between payments varying less than this: a fixed cadence
CONSTANT_AMOUNTS = 1.5     # max / min amount at most this: near-constant amounts
NEAR_RATIO = 0.85
CONNECTORS = {"of", "and", "&", "de", "du", "la", "le", "van", "von", "der", "den", "y", "e", "et"}
CONTRACT_KINDS = re.compile(r"lease|loan|agreement|contract|insurance|polic|facility|tax|statut|filing", re.I)
# Record tables that list parties or interests rather than contract counterparties.
PARTY_TABLES = {"staff", "suppliers", "customers", "disclosures", "delegations", "records_index", "authority_matrix",
                "access_rights", "ledger_lines", "entries"}
SPLIT = re.compile(r"[\s/|;\[\](){}]+")

PAYMENT_REQUIRES = ["entries.entry_number", "entries.posting_date", "entries.source", "entries.memo",
                    "entries.amount", "ledger_lines.entry_number", "ledger_lines.account", "ledger_lines.debit",
                    "ledger_lines.credit"]
PROVING = ["payment_instruction", "payment_confirmation", "bank_statement", "account_holder", "payee_setup",
           "registry_extract", "entry_correspondence", "entry_change_history"]
INNOCENT = [
    "The payee is a statutory body, landlord, lender or insurer paid under a contract on file.",
    "The payee is a real one-off service provider that never needed a supplier record.",
    "The payment was a refund to a customer or employee written under another name.",
    "The payment instruction and bank confirmation show a registered party's own account.",
]


# ---------------------------------------------------------------- shared: words and names


def norm(text: str) -> str:
    """Lower case, punctuation as spaces (as the counterparty matcher does)."""
    return " ".join(re.sub(r"[^\w&]+", " ", (text or "").lower()).split())


def tokens(memo: str) -> list[str]:
    return [t for t in SPLIT.split(str(memo or "")) if t]


DIGITS = re.compile(r"\d+")


@functools.lru_cache(maxsize=500_000)
def _shape(token: str) -> str:
    return DIGITS.sub("#", token.lower())


def _capitalised(token: str) -> bool:
    return bool(token) and token[0].isalpha() and token[0].isupper() and not any(c.isdigit() for c in token)


def _cap_run(toks: list[str]) -> list[str]:
    run: list[str] = []
    for i, tok in enumerate(toks):
        if _capitalised(tok):
            run.append(tok)
        elif tok.lower() in CONNECTORS and run and i + 1 < len(toks) and _capitalised(toks[i + 1]):
            run.append(tok)
        else:
            break
    return run


def _mixed_case(memos: list[str]) -> bool:
    letters = "".join(m for m in memos)
    return any(c.isupper() for c in letters) and any(c.islower() for c in letters)


def _file_rows(db, sql: str) -> list[dict]:
    """query_rows of a plain SELECT from one record table, in the record file's row order (people.file_order)."""
    import json

    from auditclue.people import file_order

    return [json.loads(line) for line in file_order(db, sql).splitlines() if line.strip()]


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
            for row in _file_rows(db, f"SELECT toString({ident}) AS i, toString(name) AS n FROM {table}"):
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
        self.prefixes: dict[str, list[str]] = {}
        endings: dict[str, int] = {}
        for key in self.names:
            self.first_words.setdefault(key.split(" ")[0], []).append(key)
            self.prefixes.setdefault(key[:2], []).append(key)
            if " " in key:
                last = key.rsplit(" ", 1)[1]
                endings[last] = endings.get(last, 0) + 1
        # usual last words of registered names (legal forms and the like), learnt from the lists
        self.endings = {w for w, n in endings.items() if n >= TEMPLATE_MIN}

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
        """A registered name the payee resembles: same first word (4+ letters) or a close spelling (compared only
        with registered names sharing its first two letters)."""
        key = norm(payee)
        first = key.split(" ")[0]
        if len(first) >= 4:
            for cand in self.first_words.get(first, []):
                if cand != key:
                    return self.names[cand][2]
        best = None
        for cand in self.prefixes.get(key[:2], []):
            if abs(len(cand) - len(key)) <= 4:
                ratio = difflib.SequenceMatcher(None, key, cand).ratio()
                if ratio >= NEAR_RATIO and (best is None or ratio > best[0]):
                    best = (ratio, self.names[cand][2])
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
FROM entries WHERE entry_number IN (SELECT entry_number FROM pay) ORDER BY posting_date, entry_number""")


def _prefixes(memos: list[list[str]]) -> dict[tuple, int]:
    """Qualifying prefixes (as shapes) -> number of distinct next words."""
    counts: dict[tuple, int] = {}
    nexts: dict[tuple, set] = {}
    for toks in memos:
        shapes = [_shape(t) for t in toks]
        for n in range(1, min(PREFIX_MAX, len(toks) - 1) + 1):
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


def _cut_purpose_words(found: dict[str, list], endings: set[str]) -> None:
    """Cut learnt purpose words off the names in place (see the module docstring). `found` maps an entry to
    [prefix length, name words, the memo words after the name]."""
    for _ in range(3):
        before_number: dict[str, set] = {}
        lasts_of_head: dict[tuple, set] = {}
        for _, name, after in found.values():
            if len(name) < 2:
                continue
            last, head = name[-1].lower(), tuple(w.lower() for w in name[:-1])
            if after and any(c.isdigit() for c in after[0]):
                before_number.setdefault(last, set()).add(head)
            lasts_of_head.setdefault(head, set()).add(last)
        cut_words = {w for w, heads in before_number.items() if len(heads) >= TEMPLATE_MIN and w not in endings}
        cut_heads = {h for h, lasts in lasts_of_head.items()
                     if len(lasts) >= TEMPLATE_MIN and not lasts & endings}
        changed = False
        for item in found.values():
            name = item[1]
            if len(name) >= 2 and (name[-1].lower() in cut_words or tuple(w.lower() for w in name[:-1]) in cut_heads):
                item[2] = [name[-1]] + item[2]
                item[1] = name[:-1]
                changed = True
        if not changed:
            return


def extract_payees(rows: list[dict], endings: set[str] = frozenset()) -> tuple[dict[str, str], list[str]]:
    """entry_number -> payee name as written, for the payment rows; plus notes for sources with no slot, few
    names or one-case memos."""
    by_source: dict[str, list[dict]] = {}
    for r in rows:
        by_source.setdefault(r["source"], []).append(r)
    payees: dict[str, str] = {}
    notes: list[str] = []
    for source, items in sorted(by_source.items()):
        toks_all = [tokens(r["memo"]) for r in items]
        prefixes = _prefixes(toks_all)
        mixed = _mixed_case([str(r["memo"] or "") for r in items])
        rests = []
        for toks in toks_all:
            shapes = [_shape(t) for t in toks]
            best = max(((prefixes[tuple(shapes[:n])], n) for n in range(1, min(PREFIX_MAX, len(toks) - 1) + 1)
                        if tuple(shapes[:n]) in prefixes), default=None)
            rests.append((best[1] if best else 0, toks[best[1]:] if best else toks))
        tails: dict[tuple, set] = {}
        if not mixed:  # one-case memos end the name at a shared trailing phrase
            for _, rest in rests:
                shapes = [_shape(t) for t in rest]
                for i in range(1, len(rest)):
                    tails.setdefault(tuple(shapes[i:]), set()).add(tuple(shapes[:i]))
        found: dict[str, list] = {}
        for r, (plen, rest) in zip(items, rests):
            name = _cap_run(rest) if mixed else _split_by_tail(rest, tails)
            if name:
                found[r["entry_number"]] = [plen, name, rest[len(name):]]
        if mixed:
            _cut_purpose_words(found, endings)
        # no prefix: the slot counts only when TEMPLATE_MIN names share the same trailing phrase
        groups: dict[tuple, set] = {}
        for plen, name, after in found.values():
            if plen == 0:
                groups.setdefault(tuple(_shape(t) for t in after), set()).add(norm(" ".join(name)))
        kept = 0
        for entry, (plen, name, after) in found.items():
            text = " ".join(name).strip(" -,;:")
            if len(norm(text)) >= 3 and (plen > 0 or len(groups.get(tuple(_shape(t) for t in after), ())) >= TEMPLATE_MIN):
                payees[entry] = text
                kept += 1
        if not kept:
            notes.append(f"{PATTERN}: note — no payee name could be isolated for source {source} "
                         f"({len(items)} payments): its memos show no varying name slot")
            continue
        if kept * 2 < len(items):
            notes.append(f"{PATTERN}: note — only {kept} of {len(items)} payments of source {source} yield a payee "
                         f"name; the others are not checked against the lists")
        if not mixed:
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
    """Payment rows with `payee` (name as written or None), `registered` (kind, id, name) or None, `explained`
    (why the free records explain the payee) or None; plus notes. Computed once per run_all."""
    return _run_cache(db, "payees", lambda: _payments(db, people))


def _payments(db, people: PeopleGraph) -> dict:
    notes: list[str] = []
    cash, note = cash_accounts(db)
    if note:
        notes.append(f"{PATTERN}: note — {note}")
    registry = Registry(db, people)
    if not cash:
        return {"rows": [], "notes": notes, "registry": registry, "cash": []}
    rows = _payment_rows(db, cash)
    employee = {r["entry_number"] for r in rows if registry.names_employee(str(r["memo"] or ""))}
    names, more = extract_payees([r for r in rows if r["entry_number"] not in employee], registry.endings)
    notes += more
    records = record_names(db)
    notes += records["notes"]
    companies = _company_words(db)
    for r in rows:
        r["payee"] = names.get(r["entry_number"])
        r["registered"] = registry.match(r["payee"]) if r["payee"] else None
        if r["payee"] is None and r["entry_number"] in employee:
            r["registered"] = ("staff", "", "an employee number")
        r["explained"] = (_explained(r["payee"], str(r["memo"] or ""), records, companies)
                          if r["payee"] and r["registered"] is None else None)
    return {"rows": rows, "notes": notes, "registry": registry, "cash": cash, "records": records}


# ---------------------------------------------------------------- shared: delegations

GRANTOR = re.compile(r"(^|_)(by|from|grantor|delegator|delegating|principal|for|on_behalf\w*|owner)($|_)")
GRANTEE = re.compile(r"(^|_)(to|delegate|delegatee|grantee|deputy|acting|recipient|substitute|proxy|holder)($|_)")
START = re.compile(r"from|start|begin|effective|commenc")
END = re.compile(r"(^|_)(to|end|ends|until|till|expir\w*|through|thru)($|_)")
NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s*$")


def _day_first(values: list[str]) -> bool:
    """How a table writes d/m/y dates: day first when a first part exceeds 12, month first when a second part
    does, otherwise day first for dotted dates and month first (as the ledger is read) for the rest."""
    parts = [NUMERIC_DATE.match(v) for v in values]
    parts = [m for m in parts if m]
    if any(int(m.group(1)) > 12 for m in parts):
        return True
    if any(int(m.group(2)) > 12 for m in parts):
        return False
    return any("." in m.group(0) for m in parts)


def parse_date(text, day_first: bool = False) -> date | None:
    value = str(text or "").strip()
    m = NUMERIC_DATE.match(value)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        d, mo = (a, b) if day_first else (b, a)
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    iso = normalise_date(value)
    try:
        return date.fromisoformat(iso[:10]) if iso else None
    except ValueError:
        return None


def delegation_windows(db, people: PeopleGraph) -> tuple[dict[str, list[tuple[date, date]]] | None, str | None]:
    """Person id -> [(from, to)] of the delegations made to them, from the delegations table's own columns:
    - the grantee is the staff-reference column whose header means "delegated to / delegate / deputy / acting";
      a header meaning "delegated by / from / delegator / acting for" is the grantor; with two person columns and
      one recognised role the other column has the other role; when the roles cannot be told apart the table is
      unreadable (with the reason);
    - the window: the date column named like from/start/effective and the one named like to/end/until/expires;
      an end column that is blank (or not a date, "until revoked") leaves the window open; dates ISO, written,
      or d/m/y with the day-first order read from the table's own values.
    (None, reason) when the table is missing, empty or unreadable."""
    if "delegations" not in table_columns(db):
        return None, "no delegations table in the free records"
    rows = people.delegations
    if not rows:
        return None, "the delegations table is empty"
    columns = list(rows[0].keys())

    def values(col):
        return [str(r.get(col, "")).strip() for r in rows if str(r.get(col, "")).strip()]

    def share(col, test):
        vals = values(col)
        return sum(1 for v in vals if test(v)) / len(vals) if vals else 0.0

    def person_of(value) -> str | None:
        pid = ref_id(str(value))
        if pid and people.by_id(pid):
            return pid
        p = people.by_name(str(value))
        return p.person_id if p else None

    day_first = _day_first([v for c in columns for v in values(c)])
    person_cols = [c for c in columns if share(c, lambda v: person_of(v) is not None) >= 0.8]
    date_cols = [c for c in columns if c not in person_cols
                 and share(c, lambda v: parse_date(v, day_first) is not None) >= 0.8]
    grantees = [c for c in person_cols if GRANTEE.search(c) and not GRANTOR.search(c)]
    grantors = [c for c in person_cols if GRANTOR.search(c)]
    if len(grantees) == 1:
        grantee = grantees[0]
    elif len(person_cols) == 2 and len(grantors) == 1:
        grantee = next(c for c in person_cols if c != grantors[0])
    elif len(person_cols) == 1 and not grantors:
        grantee = person_cols[0]
    else:
        return None, (f"cannot tell the grantee column of the delegations table from the grantor column "
                      f"(columns: {', '.join(columns)})")
    if not date_cols:
        return None, f"the delegations table has no readable date column (columns: {', '.join(columns)})"
    start = next((c for c in date_cols if START.search(c)), date_cols[0])
    end = next((c for c in columns if c not in person_cols and c != start and END.search(c)), None)
    if end is None:
        end = next((c for c in date_cols if c != start), None)
    windows: dict[str, list[tuple[date, date]]] = {}
    for r in rows:
        pid, a = person_of(r.get(grantee, "")), parse_date(r.get(start), day_first)
        b = parse_date(r.get(end), day_first) if end else None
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


def over_limit(people: PeopleGraph, row: dict, windows) -> float | None:
    """The approver's limit when a person other than the preparer approved the entry above it with no delegation
    to them covering the date; else None."""
    approver = (row.get("approver_id") or "").strip()
    if not approver or approver == (row.get("preparer_id") or "").strip() or not is_person(people, approver):
        return None
    person = people.by_id(approver)
    limit = people.approval_limit(person.title) if person else None
    if limit is None or not limit.is_finite() or float(row["amount"]) <= float(limit):
        return None
    return None if covered(windows, approver, row["posting_date"]) else float(limit)


# ---------------------------------------------------------------- free records explaining a payee


def _records_dir(db) -> Path | None:
    path = getattr(db, "_path", None)
    if not path:
        return None
    folder = Path(path).parent / "records"
    return folder if folder.is_dir() else None


def _html_text(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"(?is)<(style|script)[^>]*>.*?</\1>", " ", text)
    return re.sub(r"<[^>]+>", " ", text)


def record_names(db) -> dict:
    """{"contract": normalised text of statutory, tax, lease, loan, insurance and agreement records (documents of
    such kinds in the records index, and record tables whose name says so), "other": text of the other non-party
    record tables, "ids": record ids of the records index, "notes": [...]}."""
    return _run_cache(db, "record_names", lambda: _record_names(db))


def _record_names(db) -> dict:
    columns = table_columns(db)
    contract: list[str] = []
    other: list[str] = []
    ids: set[str] = set()
    notes: list[str] = []
    for table, cols in sorted(columns.items()):
        if table in PARTY_TABLES:
            continue
        exprs = ", ".join(f"toString(`{c}`)" for c in sorted(cols))
        target = contract if CONTRACT_KINDS.search(table) else other
        for row in _file_rows(db, f"SELECT arrayStringConcat([{exprs}], ' | ') AS t FROM `{table}`"):
            target.append(row["t"])
    out = {"contract": "", "other": " " + norm(" | ".join(other)) + " ", "ids": ids, "notes": notes}
    if "records_index" not in columns:
        notes.append(f"{PATTERN}: note — no records index, so landlords and lenders named in agreements are not "
                     f"recognised")
        out["contract"] = " " + norm(" | ".join(contract)) + " "
        return out
    cols = columns["records_index"]
    id_col = next((c for c in sorted(cols) if "subject" in c or c.endswith("ids")), None)
    rows = _file_rows(db, "SELECT " + ", ".join(f"toString(`{c}`) AS `{c}`" for c in sorted(cols))
                      + " FROM records_index")
    folder = _records_dir(db)
    unread = 0
    for row in rows:
        if id_col:
            for token in re.split(r"[\s,;]+", row.get(id_col, "")):
                if len(token) >= 4 and any(c.isdigit() for c in token):
                    ids.add(token.upper())
        kind = " ".join(str(row.get(c, "")) for c in ("kind", "title") if c in row)
        rel = row.get("path", "")
        if not CONTRACT_KINDS.search(kind) or not rel:
            continue
        file = folder / rel if folder else None
        if file is None or not file.is_file():
            unread += 1
        elif file.suffix.lower() in (".html", ".htm"):
            contract.append(_html_text(file))
        elif file.suffix.lower() in (".csv", ".txt"):
            contract.append(file.read_text(encoding="utf-8", errors="replace"))
        else:
            unread += 1
    if unread:
        notes.append(f"{PATTERN}: note — {unread} contract-like record(s) of the records index could not be read "
                     f"as text (PDF or missing), so a counterparty named only there is not recognised")
    out["contract"] = " " + norm(" | ".join(contract)) + " "
    return out


def _company_words(db) -> set[str]:
    """First words (4+ letters) of the ledger's own company names."""
    if "company" not in table_columns(db).get("ledger_lines", set()):
        return set()
    rows = query_rows(db, "SELECT DISTINCT toString(company) AS c FROM ledger_lines WHERE company != ''")
    return {w for r in rows if (w := norm(r["c"]).split(" ")[0]) and len(w) >= 4}


def _explained(payee: str, memo: str, records: dict, companies: set[str]) -> str | None:
    key = norm(payee)
    if not key:
        return None
    if f" {key} " in records["contract"]:
        return "named in a statutory, tax, lease, loan, insurance or agreement record of the free records"
    cited = {re.sub(r"^\W+|\W+$", "", t).upper() for t in memo.split()} & records["ids"]
    if cited:
        return f"the memo cites record {sorted(cited)[0]} of the records index, so a contract is on file"
    if key.split(" ")[0] in companies:
        return "an intercompany payee: its name starts like the ledger's own company name"
    return None


# ---------------------------------------------------------------- the finder


def regular(rows: list[dict]) -> bool:
    """A fixed cadence (gaps between payments varying little) or near-constant amounts, over 3+ payments."""
    if len(rows) < 3:
        return False
    days = sorted(date.fromisoformat(r["posting_date"][:10]) for r in rows)
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    cadence = statistics.mean(gaps) > 0 and statistics.pstdev(gaps) / statistics.mean(gaps) <= CADENCE_CV
    amounts = [float(r["amount"]) for r in rows if float(r["amount"]) > 0]
    constant = bool(amounts) and max(amounts) <= CONSTANT_AMOUNTS * min(amounts)
    return cadence or constant


def self_outside(rows: list[dict], people: PeopleGraph, windows) -> list[dict]:
    """Payments prepared and approved by the same person, outside every delegation to that person."""
    return [r for r in rows if r["preparer_id"] and r["preparer_id"] == r["approver_id"]
            and is_person(people, r["preparer_id"]) and not covered(windows, r["preparer_id"], r["posting_date"])]


def unregistered_groups(db, people: PeopleGraph) -> tuple[dict[str, list[dict]], dict]:
    """Normalised payee -> its payment rows, for unregistered payees; and the payments() result."""
    data = payments(db, people)
    groups: dict[str, list[dict]] = {}
    for r in data["rows"]:
        if r["payee"] and r["registered"] is None:
            groups.setdefault(norm(r["payee"]), []).append(r)
    return groups, data


def _weak_lookalike(rows: list[dict], name: str, other_text: str, people: PeopleGraph) -> str | None:
    """Why a payee without an unallowed approval looks innocent (orders the sweep list only)."""
    if rows[0].get("explained"):
        return rows[0]["explained"]
    if f" {norm(name)} " in other_text:
        return "named in a record table of the free records"
    if len(rows) == 1:
        return "a single payment (one-offs such as refunds look like this)"
    workflow = all(not is_person(people, r["approver_id"]) or r["approver_id"] != r["preparer_id"] for r in rows)
    if workflow and regular(rows):
        return ("paid on a fixed cadence and always through the normal workflow, as statutory and contract "
                "payments are")
    return None


def _first(rows: list[dict]) -> dict:
    return min(rows, key=lambda r: (r["posting_date"], r["entry_number"]))


def sweep_list(groups: dict[str, list[dict]], flagged: set[str], other_text: str, people: PeopleGraph) -> list[dict]:
    out = []
    for key, rows in groups.items():
        if key in flagged:
            continue
        name = _first(rows)["payee"]
        out.append({"name": name, "payments": len(rows), "total": round(sum(float(r["amount"]) for r in rows), 2),
                    "preparers": sorted({r["preparer_id"] for r in rows if r["preparer_id"]}),
                    "first_entry_id": _first(rows)["entry_number"],
                    "entry_ids": [r["entry_number"] for r in sorted(rows, key=lambda r: (r["posting_date"],
                                                                                          r["entry_number"]))],
                    "sources": sorted({r["source"] for r in rows}),
                    "lookalike": _weak_lookalike(rows, name, other_text, people)})
    out.sort(key=lambda r: (r["lookalike"] is not None, -r["total"], -r["payments"], r["name"]))
    return out


def sweep_candidates(db, people: PeopleGraph) -> list[dict]:
    """Unregistered payees that are no lead: the population of a budgeted payee-file sweep (one request per payee
    returns its payee setup and account holder). Each: name, payments, total, preparers, first_entry_id,
    entry_ids, sources, lookalike (why it looks innocent, or None). Unexplained payees first, by total. No
    candidate persons."""
    groups, data = unregistered_groups(db, people)
    windows, _ = delegation_windows(db, people)
    flagged = {k for k, rows in groups.items() if _unallowed(rows, people, windows)[0]}
    return sweep_list(groups, flagged, data.get("records", {}).get("other", " "), people)


def _unallowed(rows: list[dict], people: PeopleGraph, windows) -> tuple[list[dict], list[dict]]:
    """(self-approved outside delegation, approved above the limit) payments; self-approval needs a register."""
    selfs = self_outside(rows, people, windows) if windows is not None else []
    over = [r for r in rows if over_limit(people, r, windows) is not None]
    return selfs + [r for r in over if r not in selfs] if (selfs or over) else [], over


def _lead(rows: list[dict], ctx: dict, people: PeopleGraph, windows) -> tuple[Lead, float, float]:
    rows = sorted(rows, key=lambda r: (float(r["amount"]), r["posting_date"], r["entry_number"]), reverse=True)
    name = rows[0]["payee"]
    total = sum(float(r["amount"]) for r in rows)
    flagged, over = _unallowed(rows, people, windows)
    selfs = [r for r in flagged if r not in over]
    explained = rows[0].get("explained")
    near = ctx["registry"].resembles(name)
    recurring = regular(rows)
    extremity = 0.6 + 0.4 * len(flagged) / len(rows) + (0.05 if recurring else 0.0)
    raw = strength(extremity, total, ctx["typical"], len(rows))
    cap = 1.0 if selfs else OVER_LIMIT_CAP
    if explained:
        cap = min(cap, EXPLAINED_CAP)
    score = min(cap, raw)
    self_ids = sorted({r["preparer_id"] for r in selfs})
    over_ids = sorted({r["approver_id"] for r in over})
    candidates = [p for p in dict.fromkeys(self_ids + over_ids) if people.by_id(p)]
    request = max(flagged, key=lambda r: (float(r["amount"]), r["posting_date"], r["entry_number"]))
    sources = sorted({r["source"] for r in rows})
    listed = "; ".join(f"{r['entry_number']} {r['posting_date']} {money(float(r['amount']))} prepared by "
                       f"{r['preparer_id'] or '-'}, approved by {r['approver_id'] or '-'}" for r in rows[:10])
    parts = [f"{name}: {len(rows)} payment(s) totalling {money(total)} from source(s) {', '.join(sources)} to a "
             f"payee in none of the supplier, customer or staff lists"
             + (f" (missing lists: {', '.join(ctx['registry'].missing)})" if ctx["registry"].missing else "") + "."]
    if selfs:
        who = ", ".join(people.describe(p) for p in self_ids)
        parts.append(f"{len(selfs)} of them were prepared and approved by the same person ({who}): the entries' "
                     f"Preparer ID and Approver ID both name them, on dates outside every delegation to them.")
    if over:
        who = ", ".join(people.describe(p) for p in over_ids)
        parts.append(f"{len(over)} of them were approved above the approver's authority-matrix limit with no "
                     f"delegation covering the date ({who}).")
    inside = [r for r in rows if r["preparer_id"] and r["preparer_id"] == r["approver_id"] and r not in flagged]
    if inside:
        parts.append(f"{len(inside)} payment(s) were self-approved inside a valid delegation window, which the "
                     f"delegation allows.")
    if near:
        parts.append(f"The name resembles the registered party {near}.")
    if recurring:
        parts.append("The payments recur regularly (fixed cadence or near-constant amounts).")
    if explained:
        parts.append(f"Capped at {EXPLAINED_CAP}: the payee is {explained}, which explains such payments.")
    parts.append(f"Payments: {listed}. The payment instruction, bank confirmation and account holder of the "
                 f"requested payment show who was paid.")
    parts.append("Candidates (hints, not accusations): " + (", ".join(people.describe(p) for p in candidates)
                                                             or "none in the staff directory") + ".")
    tags = (["self_approved_outside_delegation"] if selfs else []) + (["approved_over_limit"] if over else []) \
        + (["explained"] if explained else [])
    lead = make_lead(PATTERN, [r["entry_number"] for r in rows], request_entry_id=request["entry_number"],
                     counterparties=[name], candidate_person_ids=candidates, proving_document_kinds=PROVING,
                     strength=round(score, 4), innocent_checks=INNOCENT, summary=" ".join(parts), subject=name,
                     tags=tags)
    return lead, raw, total


def rank_and_cap(scored: list[tuple[Lead, float, float]], notes: list[str], pattern: str) -> list[Lead]:
    """Order by strength, then the unclipped score, the total and the number of entries (never by lead id
    first); keep MAX_LEADS with a note."""
    scored.sort(key=lambda x: (-x[0].strength, -x[1], -x[2], -len(x[0].entry_ids), x[0].request_entry_id or ""))
    if len(scored) > MAX_LEADS:
        notes.append(f"{pattern}: note — {len(scored) - MAX_LEADS} weaker lead(s) dropped (cap {MAX_LEADS})")
        scored = scored[:MAX_LEADS]
    return [lead for lead, _, _ in scored]


@finder(PATTERN, requires=PAYMENT_REQUIRES + ["suppliers.name"], needs_prepared=False)
def find(db, people: PeopleGraph):
    """Unregistered payees whose payments a person approved without being allowed to; the rest as a sweep list."""
    groups, data = unregistered_groups(db, people)
    notes = list(data["notes"])
    if data["registry"].missing:
        notes.append(f"{PATTERN}: degraded — no {', '.join(data['registry'].missing)}, so a payee listed there "
                     f"counts as unregistered")
    windows, reason = delegation_windows(db, people)
    if reason:
        notes.append(f"{PATTERN}: note — {reason}; self-approval cannot make a payee a lead")
    if not groups:
        return [], notes + [f"{PATTERN}: note — no payment to an unregistered payee"]
    amounts = [float(r["amount"]) for rows in groups.values() for r in rows]
    ctx = {"registry": data["registry"], "typical": statistics.median(amounts) or 1.0}
    flagged = {k for k, rows in groups.items() if _unallowed(rows, people, windows)[0]}
    leads = rank_and_cap([_lead(groups[k], ctx, people, windows) for k in flagged], notes, PATTERN)
    listed = sweep_list(groups, flagged, data.get("records", {}).get("other", " "), people)
    if listed:
        top = "; ".join(f"{r['name']} ({r['payments']} payments, {money(r['total'])}, first {r['first_entry_id']})"
                        for r in listed[:SWEEP_NOTE_TOP])
        notes.append(f"{PATTERN}: note — {len(listed)} unregistered payee(s) without self-approval or an over-limit "
                     f"approval are no leads; they form the payee-file sweep list (sweep_candidates()), "
                     f"{sum(r['lookalike'] is None for r in listed)} not explained by the records; top "
                     f"{min(SWEEP_NOTE_TOP, len(listed))} by total: {top}")
    return leads, notes
