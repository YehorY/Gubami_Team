"""S3 hypotheses: group flags by subject, score them on the capped scale, attach candidate people.

A hypothesis is "something is wrong with this subject": one counterparty (supplier, customer, payee) or one
person (approver, payroll employee, claimant). All rules that flag the subject feed it, so independent rules
corroborate each other. Points use the capped scale, counted per distinct rule (a rule firing on 300 entries
counts once):

    points = min(2, 1 x level-1 rules) + min(6, 3 x level-2 rules) + 9 x level-3 rules

Levels 1 and 2 together can never exceed 8 points, so no amount of oddities adds up to an accusation; only
documents (level 4, later stages) can make a review candidate.

Look-alikes are recorded, not removed: a counterparty that an employee declared an interest in (disclosures
register) keeps its flags, with `declared_by` set, so S4 can lower its priority and the reviewer sees why.

Candidates are the people on the hypothesis's entries with their roles. `keyed_only` marks people whose only
role is preparer: keying entries is not responsibility.
"""

from chdb import session as chs

from auditclue.checks import CheckList
from auditclue.sql import rows, table_exists

OUTPUT_TABLES = ("hypotheses", "hypothesis_entries", "candidates")


def _declared() -> str:
    return (
        "SELECT s.subject_key AS subject_id, groupUniqArray(extract(d.employee, 'p-[0-9]+')) AS declared_by "
        "FROM (SELECT subject_key, any(subject_name) AS subject_name, any(registry_id) AS registry_id FROM subjects GROUP BY subject_key) AS s "
        "CROSS JOIN disclosures AS d "
        "WHERE (s.registry_id != '' AND d.supplier_id = s.registry_id) OR positionCaseInsensitiveUTF8(d.nature, s.subject_name) > 0 "
        "GROUP BY s.subject_key"
    )


def build_hypotheses(db: chs.Session) -> dict:
    checks = CheckList("S3")
    summary: dict = {"status": "running", "tables": {}, "metrics": {}}
    for table in (*OUTPUT_TABLES, "evidence", "findings"):
        db.query(f"DROP TABLE IF EXISTS {table}")

    db.query(
        "CREATE TABLE hypothesis_entries ENGINE = MergeTree ORDER BY (hypothesis_id, entry_number) AS "
        "SELECT DISTINCT concat(subject_type, ':', subject_id) AS hypothesis_id, entry_number FROM flags"
    )
    declared = _declared() if table_exists(db, "disclosures") else "SELECT '' AS subject_id, [''] AS declared_by WHERE 0"
    db.query(
        "CREATE TABLE hypotheses ENGINE = MergeTree ORDER BY hypothesis_id AS "
        "WITH r AS (SELECT subject_type, subject_id, rule_id, any(level) AS lvl, any(source) AS src, any(scheme) AS sch, "
        "  count() AS n FROM flags GROUP BY subject_type, subject_id, rule_id), "
        "h AS (SELECT concat(subject_type, ':', subject_id) AS hypothesis_id, subject_type, subject_id, "
        "  arraySort(groupArray(rule_id)) AS rules, arraySort(groupUniqArray(sch)) AS schemes, "
        "  arraySort(groupUniqArray(toString(src))) AS sources, "
        "  countIf(lvl = 1) AS l1_rules, countIf(lvl = 2) AS l2_rules, countIf(lvl = 3) AS l3_rules, "
        "  least(2, countIf(lvl = 1)) + least(6, 3 * countIf(lvl = 2)) + 9 * countIf(lvl = 3) AS points, "
        "  max(lvl) AS max_level, sum(n) AS flags FROM r GROUP BY subject_type, subject_id), "
        "size AS (SELECT he.hypothesis_id AS hypothesis_id, count() AS entries, sum(e.amount) AS exposure, "
        "  min(e.posting_date) AS first_date, max(e.posting_date) AS last_date "
        "  FROM hypothesis_entries AS he INNER JOIN entries AS e ON e.entry_number = he.entry_number GROUP BY he.hypothesis_id), "
        "links AS (SELECT a.hypothesis_id AS hypothesis_id, uniqExact(b.hypothesis_id) AS linked "
        "  FROM hypothesis_entries AS a INNER JOIN hypothesis_entries AS b ON a.entry_number = b.entry_number "
        "  WHERE a.hypothesis_id != b.hypothesis_id GROUP BY a.hypothesis_id), "
        "names AS (SELECT 'person' AS t, person_id AS id, name FROM persons "
        "  UNION ALL SELECT 'counterparty', subject_key, any(subject_name) FROM subjects GROUP BY subject_key) "
        "SELECT h.hypothesis_id AS hypothesis_id, h.subject_type AS subject_type, h.subject_id AS subject_id, "
        "  nm.name AS subject_name, h.rules AS rules, h.schemes AS schemes, h.sources AS sources, "
        "  h.l1_rules AS l1_rules, h.l2_rules AS l2_rules, h.l3_rules AS l3_rules, h.points AS points, "
        "  h.max_level AS max_level, toUInt8(h.l3_rules > 0 AND length(h.sources) > 1) AS corroborated, "
        "  h.flags AS flags, size.entries AS entries, size.exposure AS exposure, size.first_date AS first_date, "
        "  size.last_date AS last_date, links.linked AS linked, "
        "  if(h.subject_type = 'counterparty', arrayFilter(x -> x != '', dc.declared_by), []) AS declared_by, "
        "  'SUSPICION' AS state "
        "FROM h INNER JOIN size ON size.hypothesis_id = h.hypothesis_id "
        "LEFT ANY JOIN links ON links.hypothesis_id = h.hypothesis_id "
        "LEFT ANY JOIN names AS nm ON nm.t = h.subject_type AND nm.id = h.subject_id "
        f"LEFT ANY JOIN ({declared}) AS dc ON dc.subject_id = h.subject_id"
    )
    db.query(
        "CREATE TABLE candidates ENGINE = MergeTree ORDER BY (hypothesis_id, person_id) AS "
        "WITH c AS ("
        "  SELECT he.hypothesis_id AS hypothesis_id, r.person_id AS person_id, groupUniqArray(toString(r.role)) AS roles, "
        "  uniqExact(he.entry_number) AS entries FROM hypothesis_entries AS he "
        "  INNER JOIN person_roles AS r ON r.entry_number = he.entry_number GROUP BY he.hypothesis_id, r.person_id "
        "  UNION ALL SELECT hypothesis_id, subject_id, ['subject'], entries FROM hypotheses WHERE subject_type = 'person') "
        "SELECT c.hypothesis_id AS hypothesis_id, c.person_id AS person_id, "
        "  arraySort(arrayDistinct(arrayFlatten(groupArray(c.roles)))) AS roles, max(c.entries) AS entries, "
        "  round(max(c.entries) / any(h.entries), 4) AS share, "
        "  toUInt8(arraySort(arrayDistinct(arrayFlatten(groupArray(c.roles)))) = ['preparer']) AS keyed_only, "
        "  any(p.name) AS name, any(p.title) AS title "
        "FROM c INNER JOIN hypotheses AS h ON h.hypothesis_id = c.hypothesis_id "
        "LEFT ANY JOIN persons AS p ON p.person_id = c.person_id GROUP BY c.hypothesis_id, c.person_id"
    )

    summary["tables"] = {table: rows(db, f"SELECT count() AS n FROM {table}")[0]["n"] for table in OUTPUT_TABLES}
    flag_total = rows(db, "SELECT count() AS n FROM flags")[0]["n"]
    grouped = rows(db, "SELECT sum(flags) AS n FROM hypotheses")[0]["n"] or 0
    checks.error("every_flag_in_one_hypothesis", flag_total == grouped, f"{flag_total} flags, {grouped} grouped")
    over_cap = rows(db, "SELECT count() AS n FROM hypotheses WHERE points - 9 * l3_rules > 8")[0]["n"]
    checks.error("levels_1_and_2_capped_at_8", over_cap == 0, f"{over_cap} hypotheses exceed the cap")
    no_people = rows(
        db, "SELECT hypothesis_id FROM hypotheses LEFT ANTI JOIN candidates ON candidates.hypothesis_id = hypotheses.hypothesis_id"
    )
    checks.warn("every_hypothesis_has_people", not no_people, f"{len(no_people)} hypotheses with no person on their entries",
                [r["hypothesis_id"] for r in no_people])
    declared = rows(
        db,
        "SELECT hypothesis_id, subject_name, declared_by, rules, points FROM hypotheses WHERE length(declared_by) > 0 ORDER BY points DESC",
    )
    checks.warn("declared_interests", not declared, f"{len(declared)} flagged counterparties have a declared interest (look-alikes?)", declared)

    summary["metrics"] = {
        "hypotheses_by_type": {r["subject_type"]: r["n"] for r in rows(db, "SELECT subject_type, count() AS n FROM hypotheses GROUP BY subject_type")},
        "hypotheses_by_max_level": {str(r["max_level"]): r["n"] for r in rows(db, "SELECT max_level, count() AS n FROM hypotheses GROUP BY max_level ORDER BY max_level")},
        "corroborated": rows(db, "SELECT countIf(corroborated = 1) AS n FROM hypotheses")[0]["n"],
        "points_histogram": {str(r["points"]): r["n"] for r in rows(db, "SELECT points, count() AS n FROM hypotheses GROUP BY points ORDER BY points")},
        "top_by_points": rows(
            db,
            "SELECT hypothesis_id, subject_name, points, rules, entries, toFloat64(exposure) AS exposure, linked, declared_by "
            "FROM hypotheses ORDER BY points DESC, exposure DESC LIMIT 15",
        ),
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary
