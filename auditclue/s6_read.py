"""S6 read: turn held documents into fields, roles, messages and interest links.

    doc_fields      every field of every readable document (section, row, field, value)
    doc_roles       every field whose value names a person "Name (p-00123)": the field label is the role
                    ("Account entered on that payment by", "Approved by", "Logged by", ...)
    doc_messages    correspondence messages (from, to, date, subject, body)
    doc_links       identifiers a document attaches to a party (accounts, addresses), per [read] links
    interest_links  an employee and a payee share an identifier (the payee's bank account or address is the
                    employee's own or their household's), or the employee or a household member appears in
                    the payee's company registry extract. These are document-sourced facts; deciding what
                    they mean for responsibility is S7's job.

No LLM here: message meaning is read by `auditclue.gemini` (key-gated) into `message_signals`.
"""

import re
from pathlib import Path

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.config import case_dir, load_settings
from auditclue.gemini import MessageReader
from auditclue.readers import read_document
from auditclue.s1_normalize import norm
from auditclue.sql import quote, rows

OUTPUT_TABLES = ("doc_fields", "doc_roles", "doc_messages", "doc_links", "interest_links", "message_signals")
PERSON = re.compile(r"(?P<name>[^,;()]+?)\s*\((?P<pid>p-\d+)\)")


def _name_key(expr: str) -> str:
    """Matching key of a party name: trailing '(supplier-00031)' style ids removed, then norm()."""
    return norm(f"replaceRegexpAll({expr}, '\\\\s*\\\\([^)]*\\\\)\\\\s*$', '')")


def _insert(db: chs.Session, table: str, values: list[str], chunk: int = 5000) -> None:
    for start in range(0, len(values), chunk):
        db.query(f"INSERT INTO {table} VALUES " + ", ".join(values[start : start + chunk]))


def read_documents(db: chs.Session, cfg: CaseConfig, dataset: str, reader: MessageReader | None = None) -> dict:
    checks = CheckList("S6")
    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE doc_fields (document_id String, entry_number String, kind LowCardinality(String), section String, "
        "row UInt32, field String, value String) ENGINE = MergeTree ORDER BY (document_id, section, row)"
    )
    db.query(
        "CREATE TABLE doc_roles (document_id String, entry_number String, kind LowCardinality(String), person_id String, "
        "person_name String, role String) ENGINE = MergeTree ORDER BY (person_id, document_id)"
    )
    db.query(
        "CREATE TABLE doc_messages (document_id String, entry_number String, row UInt32, from_name String, from_id String, "
        "to_name String, to_id String, sent_at String, subject String, body String) ENGINE = MergeTree ORDER BY (document_id, row)"
    )
    docs = rows(db, "SELECT document_id, any(entry_number) AS entry_number, any(kind) AS kind, any(content_type) AS content_type, "
                    "any(path) AS path, max(on_disk) AS on_disk FROM documents GROUP BY document_id ORDER BY document_id")
    fields, roles, messages = [], [], []
    status_count: dict[str, int] = {}
    needs_reader = []
    for d in docs:
        parsed = read_document(Path(d["path"]), d["content_type"]) if d["on_disk"] else None
        status = parsed.status if parsed else "not on disk"
        status_count[status] = status_count.get(status, 0) + 1
        if status != "parsed":
            needs_reader.append({"document_id": d["document_id"], "kind": d["kind"], "status": status})
            continue
        q = lambda s: quote(s)
        head = f"{q(d['document_id'])}, {q(d['entry_number'])}, {q(d['kind'])}"
        msg_rows: dict[int, dict] = {}
        for section, row, name, value in parsed.fields:
            fields.append(f"({head}, {q(section)}, {row}, {q(name)}, {q(value)})")
            if section == "message":
                msg_rows.setdefault(row, {})[name] = value
                continue
            for m in PERSON.finditer(value):
                role = f"{section}:{name}" if section and not section.startswith("table") else name
                roles.append(f"({head}, {q(m['pid'])}, {q(m['name'].strip())}, {q(role)})")
        for row, m in sorted(msg_rows.items()):
            sender, recipient = PERSON.search(m.get("from", "")), PERSON.search(m.get("to", ""))
            messages.append(
                f"({q(d['document_id'])}, {q(d['entry_number'])}, {row}, {q(m.get('from', ''))}, "
                f"{q(sender['pid'] if sender else '')}, {q(m.get('to', ''))}, {q(recipient['pid'] if recipient else '')}, "
                f"{q(m.get('date', ''))}, {q(m.get('subject', ''))}, {q(m.get('body', ''))})"
            )
            for who, match in (("message from", sender), ("message to", recipient)):
                if match:
                    roles.append(f"({head}, {q(match['pid'])}, {q(match['name'].strip())}, {q(who)})")
    _insert(db, "doc_fields", fields)
    _insert(db, "doc_roles", roles)
    _insert(db, "doc_messages", messages)

    _build_links(db, cfg)
    _build_interest_links(db, cfg)
    gemini = _read_messages(db, cfg, dataset, reader)

    summary: dict = {"status": "running", "tables": {t: rows(db, f"SELECT count() AS n FROM {t}")[0]["n"] for t in OUTPUT_TABLES}}
    dangling = rows(db, "SELECT count() AS n FROM doc_fields LEFT ANTI JOIN documents ON documents.document_id = doc_fields.document_id")[0]["n"]
    checks.error("fields_reference_documents", dangling == 0, f"{dangling} fields cite unknown documents")
    checks.warn("every_document_read", not needs_reader, f"{len(needs_reader)} documents not read (PDF or missing)", needs_reader)
    links = rows(
        db,
        "SELECT person_id, person_name, subject_name, link_type, value, household, in_subjects, payee_document, person_document "
        "FROM interest_links ORDER BY person_id, subject_name",
    )
    checks.warn("interest_links", not links, f"{len(links)} employee-payee interest links found in documents", links)
    unreadable_by_kind: dict[str, int] = {}
    for nr in needs_reader:
        unreadable_by_kind[nr["kind"]] = unreadable_by_kind.get(nr["kind"], 0) + 1
    summary["metrics"] = {
        "documents": len(docs),
        "read_status": status_count,
        "unreadable_by_kind": dict(sorted(unreadable_by_kind.items(), key=lambda kv: -kv[1])),
        "roles_by_label": {r["role"]: r["n"] for r in rows(db, "SELECT role, count() AS n FROM doc_roles GROUP BY role ORDER BY n DESC LIMIT 25")},
        "messages": summary["tables"]["doc_messages"],
        "interest_links": len(links),
        "gemini": gemini,
        "interest_links_touching_hypotheses": _touching(db, links),
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary


def _read_messages(db: chs.Session, cfg: CaseConfig, dataset: str, reader: MessageReader | None) -> dict:
    """Gemini reads the messages of the configured document kinds; signals are validated in code."""
    db.query(
        "CREATE TABLE message_signals (document_id String, entry_number String, row UInt32, label LowCardinality(String), "
        "quote String, persons Array(String), model LowCardinality(String)) ENGINE = MergeTree ORDER BY (document_id, row)"
    )
    kinds = cfg.read.get("gemini_kinds", [])
    model = cfg.read.get("gemini_model", "")
    if reader is None:
        reader = MessageReader(model, load_settings().gemini_keys, case_dir(dataset) / "state" / "gemini_cache.jsonl")
    if not kinds or not model:
        return {"status": "off (no gemini_kinds or gemini_model in [read])"}
    msgs = rows(
        db,
        "SELECT m.document_id AS document_id, m.entry_number AS entry_number, m.row AS row, m.from_name AS from_, "
        "m.to_name AS to, m.sent_at AS date, m.subject AS subject, m.body AS body FROM doc_messages AS m "
        f"INNER JOIN documents AS d ON d.document_id = m.document_id WHERE d.kind IN ({', '.join(quote(k) for k in kinds)}) "
        "ORDER BY m.document_id, m.row",
    )
    by_doc: dict[str, list[dict]] = {}
    for m in msgs:
        m["from"] = m.pop("from_")
        by_doc.setdefault(m["document_id"], []).append(m)
    values, errors = [], []
    for document_id, items in by_doc.items():
        try:
            signals = reader.read(items)
        except RuntimeError as exc:
            errors.append({"document_id": document_id, "error": str(exc)[:200]})
            continue
        for s in signals:
            values.append(
                f"({quote(document_id)}, {quote(items[0]['entry_number'])}, {s.row}, {quote(s.label)}, {quote(s.quote)}, "
                f"[{', '.join(quote(p) for p in s.persons)}], {quote(model)})"
            )
    _insert(db, "message_signals", values)
    status = "on" if reader.available else "skipped: no GEMINI_API_KEY (cached answers still used)"
    return {"status": status, "documents_with_messages": len(by_doc), "messages": len(msgs), "api_calls": reader.calls,
            "signals": len(values), "errors": errors}


def _touching(db: chs.Session, links: list[dict]) -> list[dict]:
    """For each interest link: is the employee, or the payee, already a flagged hypothesis?"""
    ids = {r["hypothesis_id"] for r in rows(db, "SELECT hypothesis_id FROM hypotheses")}
    keys = {r["person_id"]: r for r in rows(db, "SELECT person_id FROM persons")}
    out = []
    for link in links:
        subject = rows(db, f"SELECT any(subject_key) AS k FROM interest_links WHERE person_id = {quote(link['person_id'])} "
                           f"AND subject_name = {quote(link['subject_name'])}")[0]["k"]
        out.append({
            "person_id": link["person_id"], "subject_name": link["subject_name"], "link_type": link["link_type"],
            "person_flagged": f"person:{link['person_id']}" in ids, "payee_flagged": f"counterparty:{subject}" in ids,
            "person_known": link["person_id"] in keys,
        })
    return out


def _build_links(db: chs.Session, cfg: CaseConfig) -> None:
    db.query(
        "CREATE TABLE doc_links (document_id String, entry_number String, kind LowCardinality(String), "
        "link_type LowCardinality(String), value String, value_key String, name String, name_key String, "
        "party LowCardinality(String)) ENGINE = MergeTree ORDER BY (link_type, value_key)"
    )
    for link in cfg.read.get("links", []):
        value_field, name_field = link["value"], link["name"]
        v_section, v_name = value_field.split(":", 1) if ":" in value_field else ("", value_field)
        n_section, n_name = name_field.split(":", 1) if ":" in name_field else ("", name_field)
        same_row = "AND n.row = v.row" if v_section == n_section and v_section else ""
        db.query(
            "INSERT INTO doc_links SELECT v.document_id, v.entry_number, v.kind, "
            f"{quote(link['type'])}, v.value, {norm('v.value')}, n.value, {_name_key('n.value')}, {quote(link['party'])} "
            "FROM doc_fields AS v INNER JOIN doc_fields AS n ON n.document_id = v.document_id "
            f"WHERE v.kind = {quote(link['kind'])} AND v.section = {quote(v_section)} AND v.field = {quote(v_name)} "
            f"AND n.section = {quote(n_section)} AND n.field = {quote(n_name)} {same_row} "
            "AND lowerUTF8(trimBoth(v.value)) NOT IN ('', '-', 'none recorded', 'n/a') "
            "AND lowerUTF8(trimBoth(n.value)) NOT IN ('', '-', 'none recorded', 'n/a')"
        )


def _build_interest_links(db: chs.Session, cfg: CaseConfig) -> None:
    reg = cfg.read.get("registry", {})
    sections = reg.get("people_sections", [])
    household_contacts = (
        # (employee person_id, contact name key) from personnel files' household section
        "SELECT p.person_id AS person_id, " + _name_key("c.value") + " AS contact_key FROM doc_fields AS c "
        "INNER JOIN doc_fields AS e ON e.document_id = c.document_id AND e.section = '' AND e.field = 'Person ID' "
        "INNER JOIN persons AS p ON p.person_id = e.value "
        "WHERE c.kind = 'personnel_file' AND c.section = 'Emergency contacts and household' AND c.field = 'Contact'"
    )
    staff = (
        "SELECT l.document_id AS document_id, l.link_type AS link_type, l.value AS value, l.value_key AS value_key, "
        "p.person_id AS person_id, p.name AS person_name, toUInt8(l.party = 'household') AS household "
        f"FROM doc_links AS l INNER JOIN persons AS p ON ({norm('p.name')} = l.name_key OR lowerUTF8(p.person_id) = l.name_key) "
        "WHERE l.party IN ('staff', 'household')"
    )
    # 2-hop household account link: an external account_holder who lives at employee P's address or is P's
    # recorded household contact holds an account belonging to P's household.
    holder_accounts = (
        "SELECT a.document_id AS document_id, a.value AS value, a.value_key AS value_key, "
        "a.name_key AS holder_key, addr.value_key AS addr_key "
        "FROM doc_links AS a LEFT JOIN doc_links AS addr ON addr.document_id = a.document_id "
        "AND addr.kind = 'account_holder' AND addr.link_type = 'address' AND addr.party = 'staff' "
        "WHERE a.kind = 'account_holder' AND a.link_type = 'account' AND a.party = 'payee'"
    )
    household_accounts = (
        "SELECT ha.document_id AS document_id, 'account' AS link_type, ha.value AS value, ha.value_key AS value_key, "
        "s.person_id AS person_id, s.person_name AS person_name, toUInt8(1) AS household "
        f"FROM ({holder_accounts}) AS ha INNER JOIN ({staff}) AS s "
        "ON s.link_type = 'address' AND ha.addr_key != '' AND ha.addr_key = s.value_key "
        f"WHERE ha.holder_key != {norm('s.person_name')} "
        "UNION ALL "
        "SELECT ha.document_id, 'account', ha.value, ha.value_key, hc.person_id, p.name, toUInt8(1) "
        f"FROM ({holder_accounts}) AS ha INNER JOIN ({household_contacts}) AS hc ON hc.contact_key = ha.holder_key "
        "INNER JOIN persons AS p ON p.person_id = hc.person_id"
    )
    staff_all = f"{staff} UNION ALL {household_accounts}"
    payee = (
        "SELECT document_id, entry_number, link_type, value_key, name AS subject_name, name_key AS subject_key "
        "FROM doc_links WHERE party = 'payee' "
        "UNION ALL "
        "SELECT l.document_id, l.entry_number, l.link_type, l.value_key, "
        "if(p.name != '', p.name, l.name) AS subject_name, "
        f"if(p.name != '', {norm('p.name')}, l.name_key) AS subject_key "
        "FROM doc_links AS l LEFT ANY JOIN persons AS p ON lowerUTF8(p.person_id) = l.name_key "
        "WHERE l.kind IN ('personnel_file', 'payslip') AND l.link_type = 'account' AND l.party = 'staff'"
    )
    registry = (
        "SELECT '' AS person_id, '' AS person_name, '' AS subject_key, '' AS subject_name, '' AS link_type, '' AS value, "
        "toUInt8(0) AS household, '' AS payee_document, '' AS entry_number, '' AS person_document WHERE 0"
    )
    if reg and sections:
        people = (
            f"SELECT n.document_id AS document_id, n.entry_number AS entry_number, {_name_key('n.value')} AS person_key, "
            f"{_name_key('ent.value')} AS subject_key, ent.value AS subject_name, n.section AS section "
            "FROM doc_fields AS n INNER JOIN doc_fields AS ent ON ent.document_id = n.document_id AND ent.section = '' "
            f"AND ent.field = {quote(reg['entity'])} WHERE n.kind = {quote(reg['kind'])} "
            f"AND n.section IN ({', '.join(quote(s) for s in sections)}) AND n.field = {quote(reg['people_field'])}"
        )
        registry = (
            f"SELECT p.person_id AS person_id, p.name AS person_name, rp.subject_key AS subject_key, rp.subject_name AS subject_name, "
            "'registry' AS link_type, rp.section AS value, 0 AS household, rp.document_id AS payee_document, "
            "rp.entry_number AS entry_number, '' AS person_document "
            f"FROM ({people}) AS rp INNER JOIN persons AS p ON {norm('p.name')} = rp.person_key "
            "UNION ALL "
            "SELECT hc.person_id, p2.name, rp.subject_key, rp.subject_name, 'registry', rp.section, 1, rp.document_id, "
            f"rp.entry_number, '' FROM ({people}) AS rp INNER JOIN ({household_contacts}) AS hc ON hc.contact_key = rp.person_key "
            "INNER JOIN persons AS p2 ON p2.person_id = hc.person_id"
        )
    db.query(
        "CREATE TABLE interest_links ENGINE = MergeTree ORDER BY (person_id, subject_key) AS "
        "WITH x AS ("
        f"  SELECT s.person_id AS person_id, s.person_name AS person_name, y.subject_key AS subject_key, y.subject_name AS subject_name, "
        "  s.link_type AS link_type, s.value AS value, s.household AS household, y.document_id AS payee_document, "
        "  y.entry_number AS entry_number, s.document_id AS person_document "
        f"  FROM ({staff_all}) AS s INNER JOIN ({payee}) AS y ON s.link_type = y.link_type AND s.value_key = y.value_key "
        f"  WHERE y.subject_key != {norm('s.person_name')} "
        f"  UNION ALL {registry}) "
        "SELECT person_id, any(person_name) AS person_name, subject_key, any(subject_name) AS subject_name, link_type, "
        "any(value) AS value, max(household) AS household, any(payee_document) AS payee_document, "
        "any(entry_number) AS entry_number, any(person_document) AS person_document, "
        "toUInt8(subject_key IN (SELECT subject_key FROM subjects)) AS in_subjects "
        "FROM x GROUP BY person_id, subject_key, link_type"
    )
