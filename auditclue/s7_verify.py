"""S7 verify: evidence per hypothesis, who could be responsible, and whether an accusation would hold.

Evidence rows (table `evidence`), each with kind supporting | counter, a source and a level:
- rule flags (S2): source registry | history, level 1-3, one row per rule
- interest links (S6): source document, level 3. Employee P shares a bank account / address with payee S,
  or P (or P's household) is in S's company registry. If S is itself an employee Q, the money meant for P
  goes to Q: Q is the interested party and P gets counter-evidence ("paid into an account held by Q").
- document roles (S6): a person named in a control field of a held document ("Duplicate check overridden
  by", "Beneficiary account keyed manually by", ...): source document, level 2 (a documented control
  breach); other named roles ("Changed by", "Approved by") are level-0 context
- Gemini message signals (S6): level 0 context with an exact quote; never adds points
- declared interests (S3 disclosures): counter-evidence against the declaring employee
- unavailable documents (S5): recorded as gaps

A finding is (hypothesis, person). The responsibility gate passes on:
- `beneficiary`: the person is paid by the flagged entries (payroll, expense claims), unless the documents
  show the money went to an account held by someone else;
- `interested_party`: a document links the person to the payee;
- `approver_with_control_breach`: the person approved flagged entries and either a control rule flags them
  (self approval, over limit) or a held document names them in a control field.
`preparer` alone never passes.

Checks (all deterministic): a document of ours is cited, the gate passes, evidence comes from at least two
independent sources including a document, there is no unresolved counter-evidence against the person, and
the accusation payload fits the API schema. Passing findings are READY_FOR_REVIEW; nothing is sent here.
"""

from collections import defaultdict

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.feedback import by_person, load as load_feedback
from auditclue.sql import quote, rows, table_exists

OUTPUT_TABLES = ("evidence", "findings")
LEVEL_POINTS = {1: 1, 2: 3, 3: 9}
CAPS = {1: 2, 2: 6}


def _arr(values) -> str:
    return "[" + ", ".join(quote(str(v)) for v in values) + "]"


def _points(levels_by_rule: dict[str, int]) -> int:
    by_level = defaultdict(int)
    for level in levels_by_rule.values():
        if level in LEVEL_POINTS:
            by_level[level] += LEVEL_POINTS[level]
    return sum(min(v, CAPS.get(level, v)) for level, v in by_level.items())


def verify(db: chs.Session, cfg: CaseConfig, dataset: str = "practice") -> dict:
    checks = CheckList("S7")
    params = cfg.verify
    control_roles = set(params.get("control_roles", []))
    control_rules = set(params.get("control_rules", ["self_approval", "approval_over_limit"]))
    max_tx, max_docs = int(params.get("max_transactions", 100)), int(params.get("max_documents", 20))

    hyps = {h["hypothesis_id"]: h for h in rows(
        db, "SELECT hypothesis_id, subject_type, subject_id, subject_name, rules, declared_by, toFloat64(exposure) AS exposure FROM hypotheses")}
    h_entries = defaultdict(list)
    for r in rows(db, "SELECT hypothesis_id, entry_number FROM hypothesis_entries"):
        h_entries[r["hypothesis_id"]].append(r["entry_number"])
    entry_hyps = defaultdict(set)
    for h, es in h_entries.items():
        for e in es:
            entry_hyps[e].add(h)
    persons = {p["person_id"]: p for p in rows(db, "SELECT person_id, name, title, employee_no FROM persons")}
    person_entries = defaultdict(set)  # person -> entries they hold a ledger role on
    for r in rows(db, "SELECT person_id, entry_number FROM person_roles WHERE entry_number IN (SELECT entry_number FROM hypothesis_entries)"):
        person_entries[r["person_id"]].add(r["entry_number"])
    staff_by_key = {" ".join(p["name"].lower().split()): pid for pid, p in persons.items()}
    feedback = by_person(load_feedback(dataset), persons)  # practice answers: person -> accusations
    amounts = {r["entry_number"]: r["a"] for r in rows(
        db, "SELECT entry_number, toFloat64(amount) AS a FROM entries WHERE entry_number IN (SELECT entry_number FROM hypothesis_entries)")}
    docs_by_entry = defaultdict(list)
    doc_kind = {}
    for d in rows(db, "SELECT document_id, entry_number, kind FROM documents ORDER BY document_id"):
        docs_by_entry[d["entry_number"]].append(d["document_id"])
        doc_kind[d["document_id"]] = d["kind"]

    evidence: list[dict] = []

    def add(h, person, kind, source, level, summary, entry="", document="", field=""):
        evidence.append({"hypothesis_id": h, "person_id": person, "kind": kind, "source": source, "level": level,
                         "summary": summary, "entry_number": entry, "document_id": document, "field": field})

    # 1. Rule flags, one row per (hypothesis, rule)
    for f in rows(db, "SELECT concat(subject_type, ':', subject_id) AS h, rule_id, any(level) AS level, any(source) AS source, "
                      "count() AS n, any(detail) AS detail, any(entry_number) AS entry FROM flags GROUP BY h, rule_id"):
        add(f["h"], "", "supporting", f["source"], f["level"], f"{f['rule_id']}: {f['n']} entries, e.g. {f['detail']}", f["entry"])

    # Roles from the ledger (S1) and from documents (S6)
    roles = defaultdict(set)  # (hypothesis, person) -> roles
    for c in rows(db, "SELECT hypothesis_id, person_id, roles FROM candidates"):
        roles[(c["hypothesis_id"], c["person_id"])] |= set(c["roles"])
    doc_role_rows = rows(db, "SELECT document_id, entry_number, person_id, person_name, role FROM doc_roles")
    for r in doc_role_rows:
        for h in entry_hyps.get(r["entry_number"], ()):
            roles[(h, r["person_id"])].add(f"doc:{r['role']}")
            if r["role"] in control_roles:
                add(h, r["person_id"], "supporting", "document", 2, f"{r['person_name']} named as '{r['role']}' in {doc_kind.get(r['document_id'], 'document')}",
                    r["entry_number"], r["document_id"], r["role"])

    # 2. Interest links
    redirected = defaultdict(set)  # person P -> staff Q who holds P's account
    links = rows(db, "SELECT person_id, person_name, subject_key, subject_name, link_type, value, household, payee_document, "
                     "person_document, entry_number FROM interest_links")
    shares_home = {(l["person_id"], l["subject_key"]) for l in links if l["link_type"] == "address"}
    for link in links:
        p, s = link["person_id"], link["subject_key"]
        how = {"account": "shares bank account", "address": "shares address", "registry": "appears in the company registry of"}[link["link_type"]]
        who = f"{link['person_name']} ({p}){' via household' if link['household'] else ''}"
        q = staff_by_key.get(s)
        if q and q != p and (p, s) in shares_home:
            # Look-alike (practice feedback): the holder of P's pay account lives at P's own or household address,
            # i.e. a partner or household member. Context, not interest; P is not 'redirected' either.
            if link["link_type"] == "account":
                for h in (f"person:{p}", f"person:{q}"):
                    if h in hyps:
                        add(h, q, "counter", "document", 0, f"{link['subject_name']} ({q}) holds {who}'s pay account and shares "
                            f"{who}'s address: likely a household member or partner", link["entry_number"], link["payee_document"], "household")
            continue
        if q and q != p:  # the payee is another employee: P's payments go to Q
            for h in (f"person:{p}", f"person:{q}"):
                if h in hyps:
                    what = (f"pay for {who} goes to account {link['value']}, held by {link['subject_name']} ({q})"
                            if link["link_type"] == "account" else
                            f"the holder of {who}'s pay account, {link['subject_name']} ({q}), is registered at {who}'s address {link['value']}")
                    add(h, q, "supporting", "document", 3, what, link["entry_number"], link["payee_document"], link["link_type"])
                    roles[(h, q)].add("interested_party")
                    if link["link_type"] == "account":
                        add(h, p, "counter", "document", 3, f"{who}: pay goes to an account held by {link['subject_name']} ({q})",
                            link["entry_number"], link["payee_document"], link["link_type"])
                    redirected[p].add(q)
            continue
        h = f"counterparty:{s}"
        if h in hyps:
            add(h, p, "supporting", "document", 3, f"{who} {how} {link['subject_name']} ({link['value']})",
                link["entry_number"], link["payee_document"] or link["person_document"], link["link_type"])
            roles[(h, p)].add("interested_party")

    # 2b. Approvals made under a written delegation (look-alike for self approval / over limit)
    windows = defaultdict(list)
    if table_exists(db, "delegations"):
        for d in rows(db, "SELECT extract(`to`, 'p-[0-9]+') AS pid, toString(toDate(valid_from)) AS d1, "
                          "toString(toDate(valid_to)) AS d2, scope FROM delegations"):
            windows[d["pid"]].append((d["d1"], d["d2"], d["scope"]))
    ruled = defaultdict(list)
    for r in rows(db, "SELECT f.subject_id AS p, f.entry_number AS e, toString(en.posting_date) AS d FROM flags AS f "
                      "INNER JOIN entries AS en ON en.entry_number = f.entry_number WHERE f.subject_type = 'person' "
                      f"AND f.rule_id IN ({', '.join(quote(r) for r in sorted(control_rules)) or quote('')})"):
        ruled[r["p"]].append(r)
    for p, flagged in ruled.items():
        inside = [r for r in flagged if any(a <= r["d"] <= b for a, b, _ in windows.get(p, []))]
        if flagged and len(inside) == len(flagged):
            scopes = sorted({sc for a, b, sc in windows[p] if any(a <= r["d"] <= b for r in inside)})
            add(f"person:{p}", p, "counter", "registry", 0, f"all {len(flagged)} flagged approvals fall inside a written "
                f"delegation to {p} ({', '.join(scopes)}): approval authority was delegated")

    # 3. Gemini message signals: context only
    for m in rows(db, "SELECT document_id, entry_number, row, label, quote, persons FROM message_signals"):
        for h in entry_hyps.get(m["entry_number"], ()):
            add(h, "", "supporting", "document", 0, f"message ({m['label']}): \"{m['quote']}\"", m["entry_number"], m["document_id"], f"message {m['row']}")

    # 4. Declared interests and unavailable documents
    for h, hyp in hyps.items():
        for p in hyp["declared_by"]:
            add(h, p, "counter", "registry", 0, f"{p} declared an interest in {hyp['subject_name']} (disclosures register)")
    for g in rows(db, "SELECT entry_number, reference, status, reason FROM unavailable"):
        for h in entry_hyps.get(g["entry_number"], ()):
            add(h, "", "gap", "document", 0, f"{g['status']}: {g['reference']} ({g['reason']})", g["entry_number"])

    # Findings
    ev_by_h = defaultdict(list)
    for e in evidence:
        ev_by_h[e["hypothesis_id"]].append(e)
    findings = []
    for (h, p), rs in sorted(roles.items()):
        hyp = hyps.get(h)
        if hyp is None or p not in persons:
            continue
        ev = ev_by_h[h]
        entries = h_entries[h]
        held_docs = [d for e in entries for d in docs_by_entry.get(e, [])]
        cited = [e["document_id"] for e in ev if e["document_id"] and e["kind"] == "supporting" and (e["person_id"] in ("", p))]
        documents = list(dict.fromkeys(cited + held_docs))[:max_docs]
        if not documents:
            continue  # nothing of ours to cite yet: this lead still needs a document (S4/S5)
        rules_on_h = set(hyp["rules"])
        basis = []
        if "beneficiary" in rs and not redirected.get(p):
            basis.append("beneficiary")
        if "interested_party" in rs:
            basis.append("interested_party")
        is_subject = hyp["subject_type"] == "person" and hyp["subject_id"] == p
        ruled_breach = is_subject and bool(rules_on_h & control_rules)
        documented_breach = any(r.startswith("doc:") and r[4:] in control_roles for r in rs)
        if ("approver" in rs or is_subject) and (ruled_breach or documented_breach):
            basis.append("approver_with_control_breach")
        mine = [e for e in ev if e["person_id"] in ("", p)]
        support = [e for e in mine if e["kind"] == "supporting"]
        counter = [e for e in ev if e["kind"] == "counter" and e["person_id"] == p]
        sources = sorted({e["source"] for e in support if e["level"] > 0})
        points = _points({f"{e['source']}:{e['summary']}": e["level"] for e in support if e["level"] > 0})
        whole = is_subject or "interested_party" in rs
        own_entries = [e for e in entries if whole or e in person_entries[p]]
        tx = sorted(own_entries, key=lambda e: (e not in docs_by_entry, -amounts.get(e, 0.0), e))[:max_tx]
        person = persons[p]
        reasoning = _reasoning(person, p, hyp, basis, support, counter, documents)

        failed = []
        if not basis:
            failed.append("responsibility: " + ("keyed the entries only" if rs <= {"preparer"} else f"no qualifying role ({', '.join(sorted(rs))})"))
        if "document" not in sources:
            failed.append("no document evidence (level 1+) yet")
        if len(sources) < 2:
            failed.append(f"evidence from one source only ({', '.join(sources) or 'none'})")
        if counter:
            failed.append("unresolved counter-evidence: " + "; ".join(c["summary"] for c in counter)[:300])
        if not tx:
            failed.append("no transaction of theirs to cite")
        if not 50 <= len(reasoning) <= 4000:
            failed.append(f"reasoning length {len(reasoning)} outside 50-4000")
        answered = feedback.get(p, [])
        state = "READY_FOR_REVIEW" if not failed else "SUSPICION"
        if any(a.get("correct") for a in answered):
            failed.append("practice feedback: already found (an accusation of this person was correct)")
            state = "ALREADY_FOUND"
        else:
            cited_wrong = {t for a in answered if a.get("correct") is False for t in a.get("transaction_ids", [])}
            if cited_wrong and (set(tx) & cited_wrong or not set(tx) - cited_wrong):
                failed.append(f"practice feedback: accused before with these entries and answered wrong ({len(answered)} accusation(s))")
                state = "SHOWN_WRONG"
        findings.append({
            "finding_id": f"{h}|{p}", "hypothesis_id": h, "person_id": p, "name": person["name"], "title": person["title"],
            "roles": sorted(rs), "basis": basis, "points": points, "sources": sources,
            "verification_status": "passed" if not failed else "failed", "failed_checks": failed,
            "state": state,
            "transaction_ids": tx, "document_ids": documents, "reasoning": reasoning,
            "exposure": round(sum(amounts.get(e, 0.0) for e in own_entries), 2),
        })

    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE evidence (hypothesis_id String, person_id String, kind LowCardinality(String), source LowCardinality(String), "
        "level UInt8, summary String, entry_number String, document_id String, field String) ENGINE = MergeTree ORDER BY (hypothesis_id, kind)"
    )
    db.query(
        "CREATE TABLE findings (finding_id String, hypothesis_id String, person_id String, name String, title String, "
        "roles Array(String), basis Array(String), points UInt32, sources Array(String), verification_status LowCardinality(String), "
        "failed_checks Array(String), state LowCardinality(String), transaction_ids Array(String), document_ids Array(String), "
        "reasoning String, exposure Float64) ENGINE = MergeTree ORDER BY finding_id"
    )
    if evidence:
        db.query("INSERT INTO evidence VALUES " + ", ".join(
            f"({quote(e['hypothesis_id'])}, {quote(e['person_id'])}, {quote(e['kind'])}, {quote(e['source'])}, {int(e['level'])}, "
            f"{quote(e['summary'])}, {quote(e['entry_number'])}, {quote(e['document_id'])}, {quote(e['field'])})" for e in evidence))
    if findings:
        db.query("INSERT INTO findings VALUES " + ", ".join(
            f"({quote(f['finding_id'])}, {quote(f['hypothesis_id'])}, {quote(f['person_id'])}, {quote(f['name'])}, {quote(f['title'])}, "
            f"{_arr(f['roles'])}, {_arr(f['basis'])}, {f['points']}, {_arr(f['sources'])}, {quote(f['verification_status'])}, "
            f"{_arr(f['failed_checks'])}, {quote(f['state'])}, {_arr(f['transaction_ids'])}, {_arr(f['document_ids'])}, "
            f"{quote(f['reasoning'])}, {f['exposure']!r})" for f in findings))

    ready = [f for f in findings if f["state"] == "READY_FOR_REVIEW"]
    held_ids = {d for ds in docs_by_entry.values() for d in ds}
    foreign = [f["finding_id"] for f in ready if not set(f["document_ids"]) <= held_ids]
    checks.error("cited_documents_are_ours", not foreign, f"{len(foreign)} findings cite documents not in our PBC log", foreign)
    keyed = [f["finding_id"] for f in ready if set(f["roles"]) <= {"preparer"}]
    checks.error("no_keyed_only_person_ready", not keyed, f"{len(keyed)} keyed-only people passed the gate", keyed)
    covered = {f["hypothesis_id"] for f in findings}
    checks.warn("hypotheses_with_documents", True, f"{len(covered)} of {len(hyps)} hypotheses have a document of ours")
    summary = {
        "status": "running",
        "tables": {"evidence": len(evidence), "findings": len(findings)},
        "metrics": {
            "findings": len(findings),
            "ready_for_review": len(ready),
            "ready_persons": sorted({f["person_id"] for f in ready}),
            "hypotheses_with_findings": len(covered),
            "failed_checks": _count_failures(findings),
            "feedback": _evaluate(findings, feedback, persons),
            "ready": [{k: f[k] for k in ("finding_id", "name", "basis", "points", "sources", "transaction_ids", "document_ids")} for f in ready],
            "payloads": _payloads(ready, max_tx, max_docs),
        },
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary


def _payloads(ready: list[dict], max_tx: int, max_docs: int) -> list[dict]:
    """One accusation per person: their ready findings merged (strongest first), within the API limits."""
    by_person: dict[str, list[dict]] = defaultdict(list)
    for f in ready:
        by_person[f["person_id"]].append(f)
    out = []
    for pid, fs in sorted(by_person.items()):
        fs = sorted(fs, key=lambda f: (-f["points"], f["hypothesis_id"]))
        tx = list(dict.fromkeys(t for f in fs for t in f["transaction_ids"]))[:max_tx]
        docs = list(dict.fromkeys(d for f in fs for d in f["document_ids"]))[:max_docs]
        reasoning = " ".join(f["reasoning"] for f in fs)[:4000]
        out.append({"name": fs[0]["name"], "employee_id": pid, "transaction_ids": tx, "document_ids": docs,
                    "reasoning": reasoning, "findings": [f["finding_id"] for f in fs]})
    return out


def _evaluate(findings: list[dict], feedback: dict[str, list[dict]], persons: dict[str, dict]) -> dict:
    """Score our findings against practice answers: which answered people we draft, and with what state."""
    states: dict[str, set[str]] = defaultdict(set)
    for f in findings:
        states[f["person_id"]].add(f["state"])
    rows_ = []
    for pid, answers in sorted(feedback.items()):
        verdict = "correct" if any(a.get("correct") for a in answers) else "wrong"
        ours = sorted(states.get(pid, set())) or ["not a candidate"]
        rows_.append({"person_id": pid, "name": persons[pid]["name"], "answer": verdict, "our_states": ours})
    ready_wrong = [r["person_id"] for r in rows_ if r["answer"] == "wrong" and "READY_FOR_REVIEW" in r["our_states"]]
    return {"answered_people": len(rows_), "correct_people": sum(r["answer"] == "correct" for r in rows_),
            "correct_people_we_draft": sum(r["answer"] == "correct" and r["our_states"] != ["not a candidate"] for r in rows_),
            "wrong_people_we_would_still_send": ready_wrong, "people": rows_}


def _count_failures(findings: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for f in findings:
        for failure in f["failed_checks"]:
            counts[failure.split(":")[0].split(" (")[0]] += 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _reasoning(person: dict, pid: str, hyp: dict, basis: list[str], support: list[dict], counter: list[dict], documents: list[str]) -> str:
    """Plain-text accusation reasoning built only from evidence rows; every document is named by its id."""
    role_text = {"beneficiary": "received the payments", "interested_party": "is linked to the payee by documents",
                 "approver_with_control_breach": "approved the entries in breach of a control"}
    lines = [f"{person['name']} ({pid}), {person['title']}, {' and '.join(role_text[b] for b in basis) or 'role unclear'}"
             f" in relation to {hyp['subject_name'] or hyp['subject_id']}."]
    ledger = [e for e in support if e["source"] in ("history", "registry") and e["level"] > 0]
    docs = [e for e in support if e["source"] == "document"]
    if ledger:
        lines.append("Ledger and company records: " + "; ".join(e["summary"] for e in ledger[:4]) + ".")
    if docs:
        lines.append("Documents: " + "; ".join(f"{e['summary']} [{e['document_id']}]" for e in docs[:6]) + ".")
    if counter:
        lines.append("Counter-evidence: " + "; ".join(c["summary"] for c in counter[:3]) + ".")
    else:
        lines.append("No declared interest or other counter-evidence was found for this person.")
    lines.append("Cited documents: " + ", ".join(documents) + ".")
    return " ".join(lines)[:4000]
