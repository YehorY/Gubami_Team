"""Lead finders: free SQL over the ledger that decides which documents are worth paying for.

A finder is a function `(db, people) -> list[Lead]` (or `(leads, notes)`) registered with
`@finder(name, requires=[...], health=..., needs_prepared=...)`. `requires` lists the
`table.column`s it cannot work without. `run_all` skips (and reports) any finder whose
requirements are missing, reports a finder as degraded when its `health(coverage)` check finds too
little parsable input, and reports one that raises as failed, without losing the other finders'
leads. A failure of the shared preparation step fails only the finders that need it.

Finders never create persistent tables (ingest drops every table in the dataset database). While
`run_all` runs, the shared building blocks are computed once into session TEMPORARY tables, which
are dropped at the end of the run.

Nothing here assumes the practice company's wording:
- counterparties are found by supplier name anywhere in the memo, on word boundaries;
- invoice numbers are read from `inv`, `inv.`, `invoice`, `invoice no`, `#` ..., with a fallback
  to any memo token equal to an invoice document number of the same supplier (and, for
  duplicates, to a token that `same_invoice` matches to one);
- invoice and payment source roles are inferred from which source's supplier entries reference
  another source's document numbers (the practice source names are only a fallback).
`coverage(db)` reports parse rates per source so a run on an unseen ledger can say how much it saw.
A lead never accuses anyone.
"""

import hashlib
import json
import math
import uuid
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass

from chdb import session as chs

from auditclue.models import Lead
from auditclue.people import PeopleGraph, ref_id, table_columns

# Fallback ledger source names, used only when roles cannot be inferred from the data.
FALLBACK_INVOICE_SOURCES = ("Accounts Payable",)
FALLBACK_PAYMENT_SOURCES = ("Cash Disbursements",)
# A source is a payment source when at least this share of its supplier-matched entries (and at
# least ROLE_MIN_LINKS entries) reference an earlier document number of the same supplier in
# another source.
ROLE_MIN_SHARE = 0.2
ROLE_MIN_LINKS = 5
# Below this share of parsable input a finder is reported as degraded.
DEGRADED_BELOW = 0.05

# Columns every counterparty-based finder needs.
COUNTERPARTY_REQUIRES = [
    "entries.entry_number", "entries.posting_date", "entries.source", "entries.document_number",
    "entries.memo", "entries.amount", "suppliers.supplier_id", "suppliers.name",
]
LEDGER_SIDES_REQUIRES = [
    "ledger_lines.entry_number", "ledger_lines.account", "ledger_lines.debit", "ledger_lines.credit",
]


@dataclass
class Finder:
    name: str
    requires: list[str]
    run: Callable[[chs.Session, PeopleGraph], list[Lead] | tuple[list[Lead], list[str]]]
    health: Callable[[dict], str | None] | None = None
    needs_prepared: bool = True  # uses the shared prepared tables (supplier matches, links, sides)


FINDERS: dict[str, Finder] = {}


def finder(name: str, requires: Iterable[str] = (), health: Callable[[dict], str | None] | None = None,
           needs_prepared: bool = True):
    """Register a finder under `name`; `requires` are `table.column` names; `health(coverage)`
    returns a reason string when the finder's input is too thin to trust an empty result."""

    def register(fn):
        FINDERS[name] = Finder(name, list(requires), fn, health, needs_prepared)
        return fn

    return register


def missing_requirements(requires: Iterable[str], columns: dict[str, set[str]]) -> list[str]:
    missing = []
    for req in requires:
        table, _, column = req.partition(".")
        if table not in columns or (column and column not in columns[table]):
            missing.append(req)
    return missing


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def run_all(db: chs.Session, people: PeopleGraph,
            coverage_report: dict | None = None) -> tuple[list[Lead], list[str]]:
    """Run every registered finder. Returns (leads by strength desc, notes).

    Notes hold the bare name of a finder skipped for missing inputs, `"<name>: degraded — <reason>"`
    for one whose input is too thin (its leads, if any, are kept), `"<name>: failed — <Error>: <msg>"`
    for one that raised, and `"<name>: failed — preparation: <Error>: <msg>"` when the shared
    preparation failed and the finder needs it. `coverage_report` avoids recomputing coverage.
    """
    columns = table_columns(db)
    leads: list[Lead] = []
    notes: list[str] = []
    with prepared(db) as prep_error:
        state = {"report": coverage_report, "error": None}
        for name, spec in FINDERS.items():
            if missing_requirements(spec.requires, columns):
                notes.append(name)
                continue
            if prep_error is not None and spec.needs_prepared:
                notes.append(f"{name}: failed — preparation: {_error(prep_error)}")
                continue
            try:
                if spec.health is not None:
                    reason = spec.health(_report(db, state))
                    if reason:
                        notes.append(f"{name}: degraded — {reason}")
                result = spec.run(db, people)
                found, extra = result if isinstance(result, tuple) else (result, [])
                leads.extend(found)
                notes.extend(extra)
            except Exception as exc:  # one broken finder must not cost the others' leads
                notes.append(f"{name}: failed — {_error(exc)}")
    leads.sort(key=lambda lead: (-lead.strength, lead.pattern, lead.lead_id, lead.request_entry_id or "", lead.summary))
    return leads, notes


def _report(db: chs.Session, state: dict) -> dict:
    if state["report"] is None:
        if state["error"] is not None:
            raise state["error"]
        try:
            state["report"] = coverage(db)
        except Exception as exc:
            state["error"] = exc
            raise
    return state["report"]


# ---------------------------------------------------------------- per-run cache

# While run_all is active, the shared building blocks (supplier-matched entries, payment links,
# ledger sides, source roles) are computed once into session TEMPORARY tables (never persisted,
# dropped at the end) instead of being re-derived inside every query.
_RUN: dict | None = None


@contextmanager
def prepared(db: chs.Session):
    """Build the per-run temporary tables; yields None, or the exception if preparation failed
    (the caller then runs only finders that do not need them)."""
    global _RUN
    if _RUN is not None:
        yield None
        return
    created: list[str] = []
    error: Exception | None = None
    try:
        _prepare(db, created)
    except Exception as exc:
        error = exc
        _RUN = None
        _drop(db, created)
        created = []
    _prepare_employees(db, created)
    try:
        yield error
    finally:
        _RUN = None
        _drop(db, created)


def _drop(db: chs.Session, tables: list[str]) -> None:
    for name in tables:
        try:
            db.query(f"DROP TEMPORARY TABLE IF EXISTS {name}")
        except Exception:  # nosec B110 # best-effort cleanup of this run's own temporary tables
            pass


def _prepare(db: chs.Session, created: list[str]) -> None:
    global _RUN
    columns = table_columns(db)
    if missing_requirements(COUNTERPARTY_REQUIRES, columns):
        return
    suffix = uuid.uuid4().hex[:8]
    roles = source_roles(db)
    tables = {"cp": f"ac_cp_{suffix}", "links": f"ac_links_{suffix}", "sides": f"ac_sides_{suffix}"}
    db.query(f"CREATE TEMPORARY TABLE {tables['cp']} ENGINE = Memory AS "
             f"WITH {counterparty_cte(db)} SELECT * FROM cp_entries")
    created.append(tables["cp"])
    run = {"db": db, "roles": roles, **tables}
    _RUN = run
    db.query(f"CREATE TEMPORARY TABLE {tables['links']} ENGINE = Memory AS "
             f"WITH {counterparty_cte(db)}, {links_cte(roles.invoice_sources, roles.payment_sources)} "
             f"SELECT * FROM cp_links")
    created.append(tables["links"])
    if not missing_requirements(LEDGER_SIDES_REQUIRES, columns):
        cp_table = tables["cp"]
        db.query(f"CREATE TEMPORARY TABLE {tables['sides']} ENGINE = Memory AS "
                 f"WITH {sides_cte(f'SELECT entry_number FROM {cp_table}')} SELECT * FROM sides")
        created.append(tables["sides"])
    else:
        run.pop("sides")
    run["links_roles"] = (tuple(roles.invoice_sources), tuple(roles.payment_sources))


def _prepare_employees(db: chs.Session, created: list[str]) -> None:
    """Employee-matched entries as a run temporary table; on failure the finders recompute them."""
    global _RUN
    from auditclue.leads.employees import EMPLOYEE_REQUIRES, prepare_employee_table
    if missing_requirements(EMPLOYEE_REQUIRES, table_columns(db)):
        return
    name = f"ac_emp_{uuid.uuid4().hex[:8]}"
    try:
        prepare_employee_table(db, name)
    except Exception:
        return
    created.append(name)
    if _RUN is None:
        _RUN = {"db": db}
    _RUN["emp"] = name


def _cached(db: chs.Session, key: str):
    return _RUN.get(key) if _RUN is not None and _RUN["db"] is db else None


# ---------------------------------------------------------------- SQL helpers


def sql_str(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def sql_list(values: Iterable[str]) -> str:
    values = list(values)
    return "(" + ", ".join(sql_str(v) for v in values) + ")" if values else "('')"


def query_rows(db: chs.Session, sql: str) -> list[dict]:
    data = db.query(sql, "JSONEachRow").data()
    return [json.loads(line) for line in data.splitlines()]


NORMALISE = r"trimBoth(replaceRegexpAll(lowerUTF8({x}), '[^\\p{{L}}\\p{{N}}&]+', ' '))"
# "inv 123", "Inv. 123", "invoice no. 123", "invoice #123", "#123"; the number must hold a digit.
INV_PATTERN = (r"(?i)(?:\binv(?:oice)?\b\.?(?:\s*(?:no|nr|number)\b\.?)?|#)\s*[:#]?\s*"
               r"([A-Za-z0-9][A-Za-z0-9/_.-]*)")


def party_cte(prefix: str, table: str, id_column: str, entry_columns: set[str]) -> str:
    """CTE text ending in `{prefix}_entries`: entries whose memo names exactly one party of `table`.

    Memo and names are lower-cased with punctuation turned into spaces. A party matches when its
    full name appears in the memo starting at a word and ending at a word break (equi-join on the
    first word, then a prefix test on each memo suffix, so it scales). The longest matching name
    wins; a tie between different parties, or no match, keeps the entry out (no guessing).

    `{prefix}_entries` columns: entry_number, posting_date, source, document_number (upper-cased),
    memo, amount (Decimal), preparer_id, approver_id ('' when missing), party_id, party_name,
    inv (explicit invoice number, upper-cased, or ''), tokens (upper-cased memo tokens holding a
    digit; split on whitespace, and again on / ; , ( ) so "Name/INV-110" yields INV-110).
    For prefix "cp" the party columns are also exposed as supplier_id / supplier_name.
    """
    preparer = "e.preparer_id" if "preparer_id" in entry_columns else "''"
    approver = "e.approver_id" if "approver_id" in entry_columns else "''"
    p = prefix
    return rf"""
{p}_parties AS (
    SELECT party_id, min(name) AS party_name, norm, splitByChar(' ', norm)[1] AS first_word
    FROM (
        SELECT trimBoth(toString({id_column})) AS party_id, trimBoth(name) AS name,
               {NORMALISE.format(x="name")} AS norm
        FROM {table}
    )
    WHERE norm != '' AND party_id != ''
    GROUP BY party_id, norm
),
{p}_suffixes AS (
    SELECT entry_number, arrayStringConcat(arraySlice(words, i), ' ') AS suffix, words[i] AS first_word
    FROM (SELECT entry_number, splitByChar(' ', {NORMALISE.format(x="memo")}) AS words FROM entries)
    ARRAY JOIN arrayEnumerate(words) AS i
),
{p}_match AS (
    SELECT g.entry_number AS entry_number,
           groupUniqArray((length(s.norm), s.party_id, s.party_name)) AS cands,
           arrayMax(arrayMap(c -> tupleElement(c, 1), cands)) AS best_len,
           arrayFilter(c -> tupleElement(c, 1) = best_len, cands) AS best
    FROM {p}_suffixes AS g
    INNER JOIN {p}_parties AS s ON g.first_word = s.first_word
    WHERE startsWith(concat(g.suffix, ' '), concat(s.norm, ' '))
    GROUP BY g.entry_number
    HAVING length(arrayDistinct(arrayMap(c -> tupleElement(c, 2), best))) = 1
),
{p}_entries AS (
    SELECT e.entry_number AS entry_number, e.posting_date AS posting_date, toString(e.source) AS source,
           upper(trimBoth(e.document_number)) AS document_number, e.memo AS memo, e.amount AS amount,
           {preparer} AS preparer_id, {approver} AS approver_id,
           tupleElement(arraySort(m.best)[1], 2) AS party_id, tupleElement(arraySort(m.best)[1], 3) AS party_name,
           party_id AS supplier_id, party_name AS supplier_name,
           upper(replaceRegexpAll(extract(e.memo, {sql_str(INV_PATTERN)}), '[^A-Za-z0-9]+$', '')) AS inv_raw,
           if(match(inv_raw, '[0-9]'), inv_raw, '') AS inv,
           arrayFilter(t -> length(t) >= 3 AND match(t, '[0-9]'),
                       arrayMap(t -> upper(replaceRegexpAll(t, '^[^A-Za-z0-9]+|[^A-Za-z0-9]+$', '')),
                                arrayDistinct(arrayConcat(splitByWhitespace(e.memo),
                                                          splitByRegexp('[\\s/;,()]+', e.memo))))) AS tokens
    FROM entries AS e
    INNER JOIN {p}_match AS m ON e.entry_number = m.entry_number
)"""


def counterparty_cte(db: chs.Session) -> str:
    """CTE text ending in `cp_entries`: entries matched to exactly one supplier (see party_cte)."""
    if table := _cached(db, "cp"):
        return f"cp_entries AS (SELECT * FROM {table})"
    return party_cte("cp", "suppliers", "supplier_id", table_columns(db).get("entries", set()))


def links_cte(invoice_sources: Iterable[str], payment_sources: Iterable[str],
              db: chs.Session | None = None) -> str:
    """CTE text (after counterparty_cte) ending in `cp_links`: each payment-source entry joined to
    the invoice-source entry of the same supplier whose document number its memo references.

    The explicit invoice number is preferred; otherwise any memo token equal to such a document
    number. Only invoices posted on or before the payment count.
    cp_invoices: supplier_id, invoice_no, invoice_date, invoice_entry, invoice_preparer, invoice_approver.
    cp_links: entry_number, invoice_no, invoice_date, invoice_entry, invoice_preparer, invoice_approver.
    """
    invoice_sources, payment_sources = list(invoice_sources), list(payment_sources)
    table = _cached(db, "links") if db is not None else None
    if table and _cached(db, "links_roles") == (tuple(invoice_sources), tuple(payment_sources)):
        return f"cp_links AS (SELECT * FROM {table})"
    return f"""
cp_invoices AS (
    SELECT supplier_id, document_number AS invoice_no, min(posting_date) AS invoice_date,
           argMin(entry_number, (posting_date, entry_number)) AS invoice_entry,
           argMin(preparer_id, (posting_date, entry_number)) AS invoice_preparer,
           argMin(approver_id, (posting_date, entry_number)) AS invoice_approver
    FROM cp_entries
    WHERE source IN {sql_list(invoice_sources)} AND document_number != ''
    GROUP BY supplier_id, document_number
),
cp_pay_tokens AS (
    SELECT entry_number, posting_date, supplier_id, tok, pos
    FROM cp_entries
    ARRAY JOIN arrayConcat([inv], tokens) AS tok, arrayEnumerate(arrayConcat([inv], tokens)) AS pos
    WHERE source IN {sql_list(payment_sources)} AND tok != ''
),
cp_links AS (
    SELECT t.entry_number AS entry_number,
           argMin(i.invoice_no, t.pos) AS invoice_no, argMin(i.invoice_date, t.pos) AS invoice_date,
           argMin(i.invoice_entry, t.pos) AS invoice_entry,
           argMin(i.invoice_preparer, t.pos) AS invoice_preparer,
           argMin(i.invoice_approver, t.pos) AS invoice_approver
    FROM cp_pay_tokens AS t
    INNER JOIN cp_invoices AS i ON i.supplier_id = t.supplier_id AND i.invoice_no = t.tok
    WHERE i.invoice_date <= t.posting_date
    GROUP BY t.entry_number
)"""


def sides_cte(entry_filter: str, db: chs.Session | None = None) -> str:
    """CTE text `sides`: entry_number -> accounts credited / debited, for entries in entry_filter
    (a SELECT of entry numbers)."""
    if db is not None and (table := _cached(db, "sides")):
        return f"sides AS (SELECT * FROM {table} WHERE entry_number IN ({entry_filter}))"
    return f"""
sides AS (
    SELECT entry_number,
           arraySort(groupUniqArrayIf(toString(account), credit > 0)) AS credited,
           arraySort(groupUniqArrayIf(toString(account), debit > 0)) AS debited
    FROM ledger_lines
    WHERE entry_number IN ({entry_filter})
    GROUP BY entry_number
)"""


def counterparty_matches(db: chs.Session) -> dict[str, tuple[str, str]]:
    """entry_number -> (supplier_id, supplier name) for every entry the counterparty CTE matches."""
    rows = query_rows(db, f"WITH {counterparty_cte(db)} SELECT entry_number, supplier_id, supplier_name FROM cp_entries")
    return {row["entry_number"]: (row["supplier_id"], row["supplier_name"]) for row in rows}


# ---------------------------------------------------------------- source roles and coverage


@dataclass
class Roles:
    invoice_sources: list[str]
    payment_sources: list[str]
    method: str  # "inferred", "fallback" or "none"


def source_roles(db: chs.Session) -> Roles:
    """Infer which ledger sources hold supplier invoices and which hold the payments settling them.

    A payment source is one where at least ROLE_MIN_SHARE of its supplier-matched entries (and at least
    ROLE_MIN_LINKS) reference, by a memo token or invoice number, the document number of an earlier
    entry of the same supplier in another source; the sources referenced are invoice sources. A
    source that is both (an invoice referencing a purchase order) counts as an invoice source.
    Falls back to the FALLBACK_* names present in `entries.source`.
    """
    if roles := _cached(db, "roles"):
        return roles
    sql = f"""
WITH {counterparty_cte(db)},
docs AS (
    SELECT supplier_id, document_number, source, min(posting_date) AS doc_date
    FROM cp_entries WHERE document_number != '' GROUP BY supplier_id, document_number, source
),
refs AS (
    SELECT entry_number, posting_date, supplier_id, source, tok
    FROM cp_entries ARRAY JOIN arrayDistinct(arrayConcat([inv], tokens)) AS tok WHERE tok != ''
),
links AS (
    SELECT r.source AS source, d.source AS target, uniqExact(r.entry_number) AS links
    FROM refs AS r
    INNER JOIN docs AS d ON d.supplier_id = r.supplier_id AND d.document_number = r.tok
    WHERE d.source != r.source AND d.doc_date <= r.posting_date
    GROUP BY r.source, d.source
),
totals AS (SELECT source, count() AS total FROM cp_entries GROUP BY source)
SELECT l.source AS source, l.target AS target, l.links AS links, t.total AS total
FROM links AS l INNER JOIN totals AS t ON t.source = l.source
ORDER BY links DESC
"""
    rows = query_rows(db, sql)
    by_source: dict[str, int] = {}
    for row in rows:
        by_source[row["source"]] = by_source.get(row["source"], 0) + int(row["links"])
    payment = sorted({r["source"] for r in rows
                      if int(r["links"]) >= ROLE_MIN_LINKS and int(r["links"]) >= ROLE_MIN_SHARE * int(r["total"])})
    invoice = sorted({r["target"] for r in rows
                      if r["source"] in payment and int(r["links"]) >= ROLE_MIN_SHARE * by_source[r["source"]]})
    payment = [s for s in payment if s not in invoice]
    if payment and invoice:
        return Roles(invoice, payment, "inferred")
    present = set(query_rows(db, "SELECT groupUniqArray(toString(source)) AS s FROM entries")[0]["s"])
    invoice = [s for s in FALLBACK_INVOICE_SOURCES if s in present]
    payment = [s for s in FALLBACK_PAYMENT_SOURCES if s in present]
    if payment and invoice:
        return Roles(invoice, payment, "fallback")
    return Roles([], [], "none")


def _share(part, whole) -> float | None:
    return round(int(part) / int(whole), 4) if whole else None


CORE = "arraySort(r -> -length(r), extractAll({x}, '[0-9]+'))[1]"


def coverage(db: chs.Session) -> dict:
    """Stage-0 parse rates for an unseen ledger. Never raises for missing tables or columns.

    {"roles": {"invoice_sources", "payment_sources", "method"},
     "sources": {source: {"entries", "supplier_matched", "customer_matched", "employee_no_matched",
                          "invoice_number", "documents_numbered", "payments_linked",
                          "payments_referenced"}},   # shares 0..1, None if not applicable
     "approver_with_limit": share of non-payment supplier entries whose approver has a finite
                            positive approval limit (None without staff/authority data)}

    payments_linked: payment entries linked to an invoice entry; payments_referenced: payment
    entries that carry any invoice reference (explicit number, exact link, or a token sharing its
    main digit run with one of the supplier's invoice numbers).
    """
    columns = table_columns(db)
    entry_columns = columns.get("entries", set())
    if missing_requirements(["entries.entry_number", "entries.source", "entries.memo"], columns):
        return {"roles": {"invoice_sources": [], "payment_sources": [], "method": "none"}, "sources": {},
                "approver_with_limit": None}
    cp_ok = not missing_requirements(COUNTERPARTY_REQUIRES, columns)
    roles = source_roles(db) if cp_ok else Roles([], [], "none")
    has_customers = {"customer_id", "name"} <= columns.get("customers", set())
    has_staff_no = "employee_no" in columns.get("staff", set())
    has_docs = "document_number" in entry_columns
    ctes, joins, selects = [], [], []
    if cp_ok:
        pay, inv = sql_list(roles.payment_sources), sql_list(roles.invoice_sources)
        ctes += [counterparty_cte(db), links_cte(roles.invoice_sources, roles.payment_sources, db), f"""
pay_refs AS (
    SELECT DISTINCT entry_number FROM cp_entries ARRAY JOIN arrayConcat([inv], tokens) AS tok
    WHERE source IN {pay}
      AND (inv != '' OR (supplier_id, {CORE.format(x="tok")}) IN (
          SELECT supplier_id, {CORE.format(x="document_number")} AS core FROM cp_entries
          WHERE source IN {inv} AND length(core) >= 3))
)"""]
        joins += ["LEFT JOIN cp_entries AS cp ON cp.entry_number = e.entry_number",
                  "LEFT JOIN cp_links AS l ON l.entry_number = e.entry_number",
                  "LEFT JOIN pay_refs AS pr ON pr.entry_number = e.entry_number"]
        selects += ["uniqExactIf(e.entry_number, cp.entry_number != '') AS supplier_matched",
                    "uniqExactIf(e.entry_number, cp.inv != '') AS invoice_number",
                    "uniqExactIf(e.entry_number, l.entry_number != '') AS payments_linked",
                    "uniqExactIf(e.entry_number, l.entry_number != '' OR pr.entry_number != '') AS payments_referenced"]
    if has_customers:
        ctes.append(party_cte("cu", "customers", "customer_id", entry_columns))
        joins.append("LEFT JOIN cu_entries AS cu ON cu.entry_number = e.entry_number")
        selects.append("uniqExactIf(e.entry_number, cu.entry_number != '') AS customer_matched")
    if has_staff_no:
        ctes.append("""
staff_refs AS (
    SELECT DISTINCT entry_number FROM entries ARRAY JOIN splitByWhitespace(memo) AS tok
    WHERE replaceRegexpAll(tok, '^[^A-Za-z0-9]+|[^A-Za-z0-9]+$', '') IN
          (SELECT trimBoth(employee_no) FROM staff WHERE trimBoth(employee_no) != '')
)""")
        joins.append("LEFT JOIN staff_refs AS sr ON sr.entry_number = e.entry_number")
        selects.append("uniqExactIf(e.entry_number, sr.entry_number != '') AS employee_no_matched")
    if has_docs:
        selects.append("uniqExactIf(e.entry_number, trimBoth(e.document_number) != '') AS documents_numbered")
    sql = f"""
{"WITH " + ", ".join(ctes) if ctes else ""}
SELECT toString(e.source) AS source, uniqExact(e.entry_number) AS entries
       {"".join(", " + x for x in selects)}
FROM entries AS e
{chr(10).join(joins)}
GROUP BY source ORDER BY entries DESC, source
"""
    sources = {}
    for row in query_rows(db, sql):
        n = int(row["entries"])
        is_pay = row["source"] in roles.payment_sources

        def share(key, applies=True):
            return _share(row[key], n) if applies and key in row else None

        sources[row["source"]] = {
            "entries": n,
            "supplier_matched": share("supplier_matched"),
            "customer_matched": share("customer_matched"),
            "employee_no_matched": share("employee_no_matched"),
            "invoice_number": share("invoice_number"),
            "documents_numbered": share("documents_numbered"),
            "payments_linked": share("payments_linked", is_pay),
            "payments_referenced": share("payments_referenced", is_pay),
        }
    return {
        "roles": {"invoice_sources": roles.invoice_sources, "payment_sources": roles.payment_sources,
                  "method": roles.method},
        "sources": sources,
        "approver_with_limit": _approver_coverage(db, roles, columns) if cp_ok else None,
    }


def _approver_coverage(db: chs.Session, roles: Roles, columns: dict[str, set[str]]) -> float | None:
    if missing_requirements(["entries.approver_id", "staff.person_id", "staff.title",
                             "authority_matrix.title", "authority_matrix.approval_limit"], columns):
        return None
    ids, limits = approver_limits(PeopleGraph.load(db))
    row = query_rows(db, f"""
WITH {counterparty_cte(db)}
SELECT count() AS n, countIf(has({ids_literal(ids)}, approver_id)) AS with_limit
FROM cp_entries WHERE source NOT IN {sql_list(roles.payment_sources)}""")[0]
    return _share(row["with_limit"], row["n"])


def approver_limits(people: PeopleGraph) -> tuple[list[str], list[float]]:
    """Staff ids whose title has a finite positive approval limit, and those limits."""
    pairs = []
    for person in people.persons():
        limit = people.approval_limit(person.title)
        if limit is not None and limit.is_finite() and limit > 0:
            pairs.append((person.person_id, float(limit)))
    return [p for p, _ in pairs], [v for _, v in pairs]


def ids_literal(ids: list[str]) -> str:
    return "CAST([" + ", ".join(sql_str(i) for i in ids) + "] AS Array(String))"


def _weighted(report: dict, sources: list[str], key: str) -> tuple[float, int]:
    rows = [report["sources"][s] for s in sources if s in report["sources"]]
    total = sum(r["entries"] for r in rows)
    part = sum(r["entries"] * (r.get(key) or 0) for r in rows)
    return (part / total if total else 0.0), total


def payments_health(report: dict) -> str | None:
    """Degraded when no invoice/payment roles were found, when payments rarely link to invoices
    (< DEGRADED_BELOW), or when supplier-matched payment entries carry an invoice reference far less
    often than invoices carry a document number (< half that share): re-keyed numbers then go unseen."""
    roles = report["roles"]
    if not roles["payment_sources"] or not roles["invoice_sources"]:
        return "no invoice or payment ledger source could be identified"
    linked, total = _weighted(report, roles["payment_sources"], "payments_linked")
    if linked < DEGRADED_BELOW:
        return (f"only {linked:.0%} of {total} entries in payment sources {roles['payment_sources']} "
                f"could be linked to an invoice entry")
    referenced_all, _ = _weighted(report, roles["payment_sources"], "payments_referenced")
    matched, _ = _weighted(report, roles["payment_sources"], "supplier_matched")
    referenced = referenced_all / matched if matched else 0.0  # among supplier payments only
    numbered, _ = _weighted(report, roles["invoice_sources"], "documents_numbered")
    if referenced < 0.5 * numbered:
        return (f"only {referenced:.0%} of supplier payment entries carry an invoice reference, while {numbered:.0%} "
                f"of invoice entries carry a document number")
    return None


# ---------------------------------------------------------------- scoring and lead assembly


def strength(extremity: float, total: float, typical: float, count: int) -> float:
    """Common strength in 0..1, comparable across finders.

        strength = 0.5 * extremity + 0.3 * money + 0.2 * repetition

    - extremity in 0..1 is finder-specific (how far past its data-derived threshold the case is);
    - money = min(1, log10(1 + total / typical) / 2): 0 for nothing, about 0.15 at the typical
      amount of the population the finder looks at, 1 at 100x typical;
    - repetition = 1 - 1 / count: 0 for a single occurrence, 0.5 for two, 0.75 for four.
    Finders may then scale it down (by the chance the pattern occurs anyway) or cap it (weak
    single-occurrence evidence); each finder documents how.
    """
    money = 0.0
    if total > 0:
        money = min(1.0, math.log10(1 + total / typical) / 2) if typical > 0 else 1.0
    repetition = 1 - 1 / count if count > 0 else 0.0
    value = 0.5 * max(0.0, min(1.0, extremity)) + 0.3 * money + 0.2 * repetition
    return round(max(0.0, min(1.0, value)), 4)


def chance(k: int, expected: float) -> float:
    """P(X >= k) for X ~ Poisson(expected): how likely the observed count is by chance alone.

    Summed in log space (lgamma) so it stays exact for expected counts in the millions: the upper
    tail is summed directly when k lies above the mean, otherwise 1 - the lower tail.
    """
    if k <= 0:
        return 1.0
    if expected <= 0:
        return 0.0
    k = int(k)
    log_lam = math.log(expected)

    def log_term(i: int) -> float:
        return i * log_lam - expected - math.lgamma(i + 1)

    def log_sum(indices) -> float:
        peak, total = None, 0.0
        for i in indices:
            t = log_term(i)
            if peak is None:
                peak = t
            elif t > peak:
                total, peak = total * math.exp(peak - t), t
            if total > 0 and t - peak < -40:  # remaining terms are negligible (terms shrink monotonically)
                break
            total += math.exp(t - peak)
        return peak + math.log(total) if peak is not None else -math.inf

    if k > expected:
        upper = log_sum(range(k, k + 50 + int(20 * math.sqrt(expected + 1)) + k))
        return max(0.0, min(1.0, math.exp(upper)))
    lower = log_sum(range(k - 1, -1, -1))
    return max(0.0, min(1.0, 1.0 - math.exp(lower)))


def candidate_hints(people: PeopleGraph, supplier_id: str, supplier_name: str,
                    roles: dict[str, Iterable[str]]) -> tuple[list[str], str]:
    """Candidate person ids and a sentence saying who they are and why they are listed.

    `roles` maps a role description ("prepared the payments") to person ids from the ledger.
    Persons who filed a disclosure about the supplier, or appear in a delegation whose scope
    mentions it, are added. Only ids present in the staff directory become candidates; unknown
    ids are mentioned in the text. These are hints for investigation only.
    """
    ids: list[str] = []
    parts: list[str] = []

    def add(pid: str | None) -> str:
        if pid and people.by_id(pid) is not None:
            if pid not in ids:
                ids.append(pid)
            return people.describe(pid)
        return f"{pid or 'unnamed person'} (not in the staff directory)"

    for role, persons in roles.items():
        persons = sorted({p for p in persons if p})
        if persons:
            parts.append(f"{role}: " + ", ".join(add(p) for p in persons))
    for row in people.disclosures_on_supplier(supplier_id, supplier_name):
        who = add(ref_id(row.get("employee", ""))) if ref_id(row.get("employee", "")) else (
            row.get("employee", "") or "unnamed employee")
        parts.append(f"disclosed an interest in this supplier: {who} "
                     f"('{row.get('nature', '')}', filed {row.get('filed_on', '?')})")
    for row in people.delegations_mentioning(supplier_id, supplier_name):
        for side in ("from", "to"):
            if ref_id(row.get(side, "")):
                add(ref_id(row.get(side, "")))
        parts.append(f"delegation mentioning this supplier: {row.get('from', '')} -> {row.get('to', '')} "
                     f"({row.get('scope', '')})")
    if not parts:
        return ids, "No candidate persons recorded on these entries."
    return ids, ("Candidate persons (hints for investigation, not accusations; the preparer or approver "
                 "is often an innocent clerk): " + "; ".join(parts) + ".")


def make_lead(pattern: str, entry_ids: list[str], request_entry_id: str | None = None, **fields) -> Lead:
    """Build a Lead; `request_entry_id` (the single best entry to request) is put first in entry_ids."""
    entry_ids = [e for e in dict.fromkeys(entry_ids) if e]
    if request_entry_id:
        entry_ids = [request_entry_id] + [e for e in entry_ids if e != request_entry_id]
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 (content id, not security)
    digest = hashlib.sha1(",".join(sorted(entry_ids)).encode(), usedforsecurity=False).hexdigest()[:10]
    return Lead(lead_id=f"{pattern}-{digest}", pattern=pattern, entry_ids=entry_ids,
                request_entry_id=request_entry_id or (entry_ids[0] if entry_ids else None), **fields)


def money(value: float) -> str:
    return f"{value:,.2f}"


def counterparty_label(supplier_id: str, supplier_name: str) -> str:
    return f"{supplier_name} ({supplier_id})"


# Register the finders (imported last: they use the helpers above).
from auditclue.leads import (  # noqa: E402,F401
    duplicate_payment, expense_claims, fast_payment, payroll_outliers, split_under_limit,
)
# Statement schemes (books made to look better, no money taken): task 16.
from auditclue.leads import (  # noqa: E402,F401
    costs_as_assets, manual_topside, period_shift, self_funded_customer, writeoffs,
)
# Person-approved invoices where the system normally approves (from the practice coverage sweep).
from auditclue.leads import manual_approval_band  # noqa: E402,F401
# Approvals the person was not allowed to give, and payees in no list (task 18).
from auditclue.leads import self_approval, unregistered_payee  # noqa: E402,F401
# Price drift per supplier and item where the ledger carries item and quantity (task 19b).
from auditclue.leads import price_drift  # noqa: E402,F401
