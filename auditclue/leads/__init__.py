"""Lead finders: free SQL over the ledger that decides which documents are worth paying for.

A finder is a function `(db, people) -> list[Lead]` registered with `@finder(name, requires=[...])`.
`requires` lists the `table.column`s it cannot work without; `run_all` skips (and reports) any
finder whose requirements are missing instead of crashing. Finders compute with SELECTs only and
never create tables (ingest drops every table in the dataset database).

Shared pieces live here: the counterparty CTE (memo -> supplier), the strength formula, and the
candidate-person hints. A lead never accuses anyone.
"""

import hashlib
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from chdb import session as chs

from auditclue.models import Lead
from auditclue.people import PeopleGraph, ref_id, table_columns

# Ledger source systems for supplier invoices and the payments that settle them.
INVOICE_SOURCES = ("Accounts Payable",)
PAYMENT_SOURCES = ("Cash Disbursements",)

# Columns every counterparty-based finder needs.
COUNTERPARTY_REQUIRES = [
    "entries.entry_number", "entries.posting_date", "entries.source", "entries.document_number",
    "entries.memo", "entries.amount", "suppliers.supplier_id", "suppliers.name",
]


@dataclass
class Finder:
    name: str
    requires: list[str]
    run: Callable[[chs.Session, PeopleGraph], list[Lead]]
    doc: str = field(default="")


FINDERS: dict[str, Finder] = {}


def finder(name: str, requires: Iterable[str] = ()):
    """Register a finder under `name`; `requires` are `table.column` names."""

    def register(fn):
        FINDERS[name] = Finder(name, list(requires), fn, fn.__doc__ or "")
        return fn

    return register


def missing_requirements(requires: Iterable[str], columns: dict[str, set[str]]) -> list[str]:
    missing = []
    for req in requires:
        table, _, column = req.partition(".")
        if table not in columns or (column and column not in columns[table]):
            missing.append(req)
    return missing


def run_all(db: chs.Session, people: PeopleGraph) -> tuple[list[Lead], list[str]]:
    """Run every registered finder whose inputs exist. Returns (leads by strength desc, skipped names)."""
    columns = table_columns(db)
    leads: list[Lead] = []
    skipped: list[str] = []
    for name, spec in FINDERS.items():
        if missing_requirements(spec.requires, columns):
            skipped.append(name)
            continue
        leads.extend(spec.run(db, people))
    leads.sort(key=lambda lead: (-lead.strength, lead.pattern, lead.lead_id))
    return leads, skipped


# ---------------------------------------------------------------- SQL helpers


def sql_str(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def sql_list(values: Iterable[str]) -> str:
    return "(" + ", ".join(sql_str(v) for v in values) + ")"


def query_rows(db: chs.Session, sql: str) -> list[dict]:
    data = db.query(sql, "JSONEachRow").data()
    return [json.loads(line) for line in data.splitlines()]


def counterparty_cte(db: chs.Session) -> str:
    """CTE text ending in `cp_entries`: entries whose memo names exactly one known supplier.

    The memo is split on " - " (e.g. "AP pymt - <name> inv 123", "Refund - <name> duplicate ...");
    a segment matches a supplier when it starts with the supplier's full name followed by a word
    break (case and whitespace normalised). The longest matching name wins; a tie between
    different suppliers, or no match at all, keeps the entry out (no guessing).

    cp_entries columns: entry_number, posting_date, source, document_number (upper-cased),
    memo, amount (Decimal), preparer_id, approver_id ('' when the column is missing),
    supplier_id, supplier_name, inv (memo "inv <number>", upper-cased, or ''), inv_core (the
    longest digit run of inv, so INV-1001, INV-1001-1 and R-INV-1001 share a core).
    """
    present = table_columns(db).get("entries", set())
    preparer = "e.preparer_id" if "preparer_id" in present else "''"
    approver = "e.approver_id" if "approver_id" in present else "''"
    return rf"""
cp_suppliers AS (
    SELECT supplier_id, any(name) AS supplier_name, norm, splitByChar(' ', norm)[1] AS first_word
    FROM (
        SELECT trimBoth(supplier_id) AS supplier_id, trimBoth(name) AS name,
               lowerUTF8(trimBoth(replaceRegexpAll(name, '\\s+', ' '))) AS norm
        FROM suppliers
    )
    WHERE norm != '' AND supplier_id != ''
    GROUP BY supplier_id, norm
),
cp_segments AS (
    SELECT entry_number, seg, splitByChar(' ', seg)[1] AS first_word
    FROM entries
    ARRAY JOIN splitByString(' - ', lowerUTF8(trimBoth(replaceRegexpAll(memo, '\\s+', ' ')))) AS seg
),
cp_match AS (
    SELECT g.entry_number AS entry_number,
           groupUniqArray((length(s.norm), s.supplier_id, s.supplier_name)) AS cands,
           arrayMax(arrayMap(c -> tupleElement(c, 1), cands)) AS best_len,
           arrayFilter(c -> tupleElement(c, 1) = best_len, cands) AS best
    FROM cp_segments AS g
    INNER JOIN cp_suppliers AS s ON g.first_word = s.first_word
    WHERE startsWith(concat(g.seg, ' '), concat(s.norm, ' '))
    GROUP BY g.entry_number
    HAVING length(arrayDistinct(arrayMap(c -> tupleElement(c, 2), best))) = 1
),
cp_entries AS (
    SELECT e.entry_number AS entry_number, e.posting_date AS posting_date, toString(e.source) AS source,
           upper(trimBoth(e.document_number)) AS document_number, e.memo AS memo, e.amount AS amount,
           {preparer} AS preparer_id, {approver} AS approver_id,
           tupleElement(m.best[1], 2) AS supplier_id, tupleElement(m.best[1], 3) AS supplier_name,
           upper(extract(e.memo, '(?i)\\binv\\s+(\\S+)')) AS inv,
           extractAll(inv, '[0-9]+') AS inv_digits,
           if(empty(inv_digits), inv,
              arrayFirst(x -> length(x) = arrayMax(arrayMap(y -> length(y), inv_digits)), inv_digits)) AS inv_core
    FROM entries AS e
    INNER JOIN cp_match AS m ON e.entry_number = m.entry_number
)"""


def counterparty_matches(db: chs.Session) -> dict[str, tuple[str, str]]:
    """entry_number -> (supplier_id, supplier name) for every entry the counterparty CTE matches."""
    rows = query_rows(db, f"WITH {counterparty_cte(db)} SELECT entry_number, supplier_id, supplier_name FROM cp_entries")
    return {row["entry_number"]: (row["supplier_id"], row["supplier_name"]) for row in rows}


# ---------------------------------------------------------------- scoring and lead assembly


def strength(extremity: float, total: float, typical: float, count: int) -> float:
    """Common strength in 0..1, comparable across finders.

        strength = 0.5 * extremity + 0.3 * money + 0.2 * repetition

    - extremity in 0..1 is finder-specific (how far past its data-derived threshold the case is);
    - money = min(1, log10(1 + total / typical) / 2): 0 for nothing, about 0.15 at the typical
      amount of the population the finder looks at, 1 at 100x typical;
    - repetition = 1 - 1 / count: 0 for a single occurrence, 0.5 for two, 0.75 for four.
    """
    money = 0.0
    if total > 0:
        money = min(1.0, math.log10(1 + total / typical) / 2) if typical > 0 else 1.0
    repetition = 1 - 1 / count if count > 0 else 0.0
    value = 0.5 * max(0.0, min(1.0, extremity)) + 0.3 * money + 0.2 * repetition
    return round(max(0.0, min(1.0, value)), 4)


def chance(k: int, expected: float) -> float:
    """P(X >= k) for X ~ Poisson(expected): how likely the observed count is by chance alone."""
    if k <= 0:
        return 1.0
    if expected <= 0:
        return 0.0
    term = total = math.exp(-expected)
    for i in range(1, k):
        term *= expected / i
        total += term
    return max(0.0, min(1.0, 1.0 - total))


def candidate_hints(people: PeopleGraph, supplier_id: str, supplier_name: str,
                    roles: dict[str, Iterable[str]]) -> tuple[list[str], str]:
    """Candidate person ids and a sentence saying who they are and why they are listed.

    `roles` maps a role description ("prepared the payments") to person ids from the ledger.
    Persons who filed a disclosure about the supplier, or appear in a delegation whose scope
    mentions it, are added. These are hints for investigation only.
    """
    ids: list[str] = []
    parts: list[str] = []
    for role, persons in roles.items():
        persons = sorted({p for p in persons if p})
        if persons:
            ids.extend(p for p in persons if p not in ids)
            parts.append(f"{role}: " + ", ".join(people.describe(p) for p in persons))
    for row in people.disclosures_on_supplier(supplier_id, supplier_name):
        pid = ref_id(row.get("employee", ""))
        if pid and pid not in ids:
            ids.append(pid)
        who = people.describe(pid) if pid else row.get("employee", "") or "unnamed employee"
        parts.append(f"disclosed an interest in this supplier: {who} "
                     f"('{row.get('nature', '')}', filed {row.get('filed_on', '?')})")
    for row in people.delegations_mentioning(supplier_id, supplier_name):
        for side in ("from", "to"):
            person = people.parse_ref(row.get(side, ""))
            if person and person.person_id not in ids:
                ids.append(person.person_id)
        parts.append(f"delegation mentioning this supplier: {row.get('from', '')} -> {row.get('to', '')} "
                     f"({row.get('scope', '')})")
    if not parts:
        return ids, "No candidate persons recorded on these entries."
    return ids, ("Candidate persons (hints for investigation, not accusations; the preparer or approver "
                 "is often an innocent clerk): " + "; ".join(parts) + ".")


def make_lead(pattern: str, entry_ids: list[str], **fields) -> Lead:
    entry_ids = list(dict.fromkeys(entry_ids))
    digest = hashlib.sha1(",".join(sorted(entry_ids)).encode()).hexdigest()[:10]
    return Lead(lead_id=f"{pattern}-{digest}", pattern=pattern, entry_ids=entry_ids, **fields)


def money(value: float) -> str:
    return f"{value:,.2f}"


def counterparty_label(supplier_id: str, supplier_name: str) -> str:
    return f"{supplier_name} ({supplier_id})"


# Register the finders (imported last: they use the helpers above).
from auditclue.leads import duplicate_payment, fast_payment, split_under_limit  # noqa: E402,F401
