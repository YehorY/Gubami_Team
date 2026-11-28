"""S1 normalize: who is on the other side of each entry, and which people touch it.

Builds four tables from `entries`, `ledger_lines` and the free records:

    entry_parties  one row per entry: memo pattern, subject (counterparty or payee), invoice, employee numbers
    subjects       one row per (subject, kind): entries, amounts, dates, and whether the registry knows it
    persons        staff directory + approval authority from the authority matrix (joined by title)
    person_roles   (person, entry, role) with role in preparer | approver | beneficiary | sales_rep

A memo that no pattern parses is kept with pattern_id '' and kind 'unparsed', so no entry is lost.
A subject missing from the supplier, customer and staff lists is kept with in_registry = 0: that is a signal,
not a parsing error. Responsibility is decided later; here `preparer` is only "keyed the entry".
"""

from chdb import session as chs

from auditclue.case_config import GROUPS, CaseConfig, MemoPattern
from auditclue.checks import CheckList
from auditclue.sql import columns, count, quote, rows, table_exists

REQUIRED = {
    "entries": ("entry_number", "source", "memo", "amount", "posting_date"),
    "ledger_lines": ("entry_number", "preparer_id", "approver_id"),
    "staff": ("person_id", "employee_no", "name", "title"),
    "suppliers": ("supplier_id", "name"),
    "customers": ("customer_id", "name"),
}
OUTPUT_TABLES = ("entry_parties", "subjects", "persons", "person_roles")


def norm(expr: str) -> str:
    """SQL for the matching key of a name: lower case, single spaces, no outer spaces."""
    return rf"lowerUTF8(trimBoth(replaceRegexpAll({expr}, '\\s+', ' ')))"


def _group_sql(pattern: MemoPattern, group: str) -> str:
    position = pattern.group_index().get(group)
    if position is None:
        return "''"
    return f"trimBoth(regexpExtract(memo, {quote(pattern.sql_regex())}, {position}))"


def _check_inputs(db: chs.Session, checks: CheckList) -> None:
    for table, needed in REQUIRED.items():
        if not table_exists(db, table):
            checks.error(f"input_{table}", False, f"table {table} is missing (run ingest; is the records file there?)")
            continue
        missing = [c for c in needed if c not in columns(db, table)]
        checks.error(f"input_{table}", not missing, f"missing columns {missing}" if missing else "")


def _build_entry_parties(db: chs.Session, cfg: CaseConfig) -> None:
    group_columns = ", ".join(f"{group} String" for group in GROUPS[1:])  # subject is split into name + key
    db.query(
        "CREATE TABLE entry_parties (entry_number String, source LowCardinality(String), "
        "pattern_id LowCardinality(String), subject_kind LowCardinality(String), subject_name String, "
        f"subject_key String, {group_columns}) ENGINE = MergeTree ORDER BY entry_number"
    )
    for pattern in cfg.patterns:  # first match wins: each pass only takes entries not yet parsed
        source_filter = "" if pattern.source == "*" else f"source = {quote(pattern.source)} AND "
        groups = ", ".join(_group_sql(pattern, group) for group in GROUPS[1:])
        db.query(
            f"INSERT INTO entry_parties SELECT entry_number, source, {quote(pattern.id)}, {quote(pattern.kind)}, "
            f"{_group_sql(pattern, 'subject')} AS subject_name, {norm('subject_name')}, {groups} "
            f"FROM entries WHERE {source_filter}match(memo, {quote(pattern.sql_regex())}) "
            "AND entry_number NOT IN (SELECT entry_number FROM entry_parties)"
        )
    empty = ", ".join("''" for _ in GROUPS[1:])
    db.query(
        "INSERT INTO entry_parties SELECT entry_number, source, '', 'unparsed', '', '', "
        f"{empty} FROM entries WHERE entry_number NOT IN (SELECT entry_number FROM entry_parties)"
    )


def _build_subjects(db: chs.Session) -> None:
    db.query(
        "CREATE TABLE subjects ENGINE = MergeTree ORDER BY (subject_key, subject_kind) AS "
        "SELECT s.subject_key AS subject_key, s.subject_kind AS subject_kind, s.subject_name AS subject_name, "
        "s.entry_count AS entry_count, s.amount_total AS amount_total, s.sources AS sources, "
        "s.first_date AS first_date, s.last_date AS last_date, "
        "r.registry_kind AS registry_kind, r.registry_id AS registry_id, "
        "toUInt8(r.registry_id != '') AS in_registry "
        "FROM ("
        "  SELECT p.subject_key, p.subject_kind, any(p.subject_name) AS subject_name, count() AS entry_count, "
        "  sum(e.amount) AS amount_total, groupUniqArray(toString(p.source)) AS sources, "
        "  min(e.posting_date) AS first_date, max(e.posting_date) AS last_date "
        "  FROM entry_parties AS p INNER JOIN entries AS e ON p.entry_number = e.entry_number "
        "  WHERE p.subject_key != '' GROUP BY p.subject_key, p.subject_kind"
        ") AS s LEFT ANY JOIN ("
        f"  SELECT 'supplier' AS registry_kind, supplier_id AS registry_id, {norm('name')} AS registry_key FROM suppliers "
        f"  UNION ALL SELECT 'customer', customer_id, {norm('name')} FROM customers"
        f"  UNION ALL SELECT 'staff', person_id, {norm('name')} FROM staff"
        ") AS r ON s.subject_key = r.registry_key"
    )


def _build_persons(db: chs.Session) -> None:
    title_key = "lowerUTF8(trimBoth(title))"
    staff_columns = columns(db, "staff")
    optional = ", ".join(f"s.{c} AS {c}" if c in staff_columns else f"'' AS {c}" for c in ("department", "site", "manager"))
    if table_exists(db, "authority_matrix") and {"role", "title", "approval_limit"} <= set(columns(db, "authority_matrix")):
        authority = f"(SELECT role, approval_limit, {title_key} AS title_key FROM authority_matrix)"
    else:
        authority = "(SELECT '' AS role, '' AS approval_limit, '' AS title_key WHERE 0)"
    db.query(
        "CREATE TABLE persons ENGINE = MergeTree ORDER BY person_id AS "
        "SELECT s.person_id AS person_id, s.employee_no AS employee_no, s.name AS name, s.title AS title, "
        f"{optional}, a.role AS authority_role, a.approval_limit AS approval_limit "
        f"FROM (SELECT *, {title_key} AS title_key FROM staff) AS s "
        f"LEFT ANY JOIN {authority} AS a ON s.title_key = a.title_key"
    )


def _build_person_roles(db: chs.Session) -> None:
    db.query(
        "CREATE TABLE person_roles (person_id String, entry_number String, role LowCardinality(String)) "
        "ENGINE = MergeTree ORDER BY (person_id, entry_number, role)"
    )
    for role, column in (("preparer", "preparer_id"), ("approver", "approver_id")):
        db.query(
            f"INSERT INTO person_roles SELECT DISTINCT {column}, entry_number, '{role}' "
            f"FROM ledger_lines WHERE {column} != ''"
        )
    for role, column in (("beneficiary", "employee_no"), ("sales_rep", "rep_no")):
        db.query(
            f"INSERT INTO person_roles SELECT DISTINCT s.person_id, p.entry_number, '{role}' "
            f"FROM entry_parties AS p INNER JOIN persons AS s ON p.{column} = s.employee_no WHERE p.{column} != ''"
        )


def normalize(db: chs.Session, cfg: CaseConfig) -> dict:
    checks = CheckList("S1")
    summary: dict = {"status": "running", "case_config_hash": cfg.config_hash, "tables": {}, "metrics": {}}
    _check_inputs(db, checks)
    checks.raise_on_errors(summary)

    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    _build_entry_parties(db, cfg)
    _build_subjects(db)
    _build_persons(db)
    _build_person_roles(db)
    summary["tables"] = {table: count(db, table) for table in OUTPUT_TABLES}

    entries = count(db, "entries")
    parties = summary["tables"]["entry_parties"]
    distinct = rows(db, "SELECT uniqExact(entry_number) AS n FROM entry_parties")[0]["n"]
    checks.error("one_party_row_per_entry", parties == entries == distinct, f"{entries} entries, {parties} rows, {distinct} distinct")

    by_source = rows(
        db,
        "SELECT source, count() AS entries, countIf(pattern_id != '') AS parsed, "
        "round(parsed / entries, 4) AS parse_rate FROM entry_parties GROUP BY source ORDER BY source",
    )
    low = [row for row in by_source if row["parse_rate"] < cfg.min_parse_rate]
    unparsed_samples = rows(
        db,
        "SELECT e.source AS source, groupArray(3)(e.memo) AS memos FROM entry_parties AS p "
        "INNER JOIN entries AS e ON p.entry_number = e.entry_number WHERE p.pattern_id = '' "
        "GROUP BY e.source ORDER BY e.source",
    )
    checks.error(
        "parse_rate",
        not low,
        ", ".join(f"{r['source']} {r['parse_rate']:.1%}" for r in low) + f" below {cfg.min_parse_rate:.0%}" if low else "",
        unparsed_samples,
    )

    unknown_people = rows(
        db,
        "SELECT r.person_id AS person_id, r.role AS role, count() AS entries FROM person_roles AS r "
        "LEFT ANTI JOIN persons AS s ON r.person_id = s.person_id GROUP BY r.person_id, r.role ORDER BY entries DESC",
    )
    checks.warn("people_in_staff_directory", not unknown_people, f"{len(unknown_people)} unknown person IDs", unknown_people)

    unmatched_employees = rows(
        db,
        "SELECT p.source AS source, n AS employee_no, count() AS entries FROM entry_parties AS p "
        "ARRAY JOIN [p.employee_no, p.rep_no] AS n WHERE n != '' AND n NOT IN (SELECT employee_no FROM persons) "
        "GROUP BY p.source, n ORDER BY entries DESC",
    )
    checks.warn(
        "employee_numbers_in_staff_directory",
        not unmatched_employees,
        f"{len(unmatched_employees)} employee numbers in memos not in the staff directory",
        unmatched_employees,
    )

    not_in_registry = rows(
        db,
        "SELECT subject_kind, subject_name, entry_count, toFloat64(amount_total) AS amount_total, sources, "
        "toString(first_date) AS first_date FROM subjects "
        "WHERE in_registry = 0 AND subject_kind IN ('supplier', 'customer', 'payee') ORDER BY amount_total DESC",
    )
    checks.warn(
        "counterparties_in_registry",
        not not_in_registry,
        f"{len(not_in_registry)} supplier/customer/payee names not in the supplier, customer or staff list",
        not_in_registry,
    )

    paid_staff = rows(
        db,
        "SELECT registry_id AS person_id, subject_name, subject_kind, entry_count, "
        "toFloat64(amount_total) AS amount_total, sources FROM subjects "
        "WHERE registry_kind = 'staff' AND subject_kind != 'employee' ORDER BY amount_total DESC",
    )
    checks.warn(
        "staff_paid_outside_payroll",
        not paid_staff,
        f"{len(paid_staff)} staff members paid as a counterparty (not through payroll or expense claims)",
        paid_staff,
    )

    summary["metrics"] = {
        "parse_rate_by_source": {row["source"]: row["parse_rate"] for row in by_source},
        "entries_by_pattern": {
            row["pattern_id"] or "(unparsed)": row["n"]
            for row in rows(db, "SELECT pattern_id, count() AS n FROM entry_parties GROUP BY pattern_id ORDER BY n DESC")
        },
        "subjects_by_kind": {
            row["subject_kind"]: {"subjects": row["n"], "in_registry": row["in_registry"]}
            for row in rows(
                db,
                "SELECT subject_kind, count() AS n, sum(in_registry) AS in_registry FROM subjects "
                "GROUP BY subject_kind ORDER BY n DESC",
            )
        },
        "persons": summary["tables"]["persons"],
        "persons_with_approval_authority": rows(db, "SELECT countIf(authority_role != '') AS n FROM persons")[0]["n"],
        "roles": {
            row["role"]: {"links": row["n"], "persons": row["persons"]}
            for row in rows(
                db, "SELECT role, count() AS n, uniqExact(person_id) AS persons FROM person_roles GROUP BY role ORDER BY role"
            )
        },
        "unknown_person_ids": len(unknown_people),
        "unmatched_employee_numbers": len(unmatched_employees),
        "counterparties_not_in_registry": len(not_in_registry),
        "staff_paid_outside_payroll": len(paid_staff),
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary
