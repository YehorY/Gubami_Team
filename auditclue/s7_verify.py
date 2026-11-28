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

import re
from collections import defaultdict

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.actors import build_actor_groups
from auditclue.checks import CheckList
from auditclue.feedback import by_person, load as load_feedback
from auditclue.sql import quote, rows, table_exists

OUTPUT_TABLES = ("evidence", "findings")
LEVEL_POINTS = {1: 1, 2: 3, 3: 9}
CAPS = {1: 2, 2: 6}
PERSON_ID_RE = re.compile(r"\bp-\d+\b")
# Document evidence fields that establish an objective documentary contradiction (not merely a routine workflow role)
CONTRADICTION_FIELDS = {
    "account", "address", "registry", "off_master_account", "claim_above_receipt",
    "price_above_standard", "short_po_terms", "no_manager", "no_time_record", "self-acceptance",
}
# Ledger rules that themselves establish an objective factual contradiction (not statistical anomalies)
CONTRADICTION_RULES = {"payroll_after_final_pay"}
KNOWLEDGE_MSG_LABELS = {"admission", "bypass_instruction", "concealment", "personal_benefit"}
ACTIVE_ARRANGEMENT_ROLES = {
    "doc:Account entered on that payment by",
    "doc:Beneficiary account keyed manually by",
    "doc:Duplicate check overridden by",
    "doc:Approval recorded by",
    "doc:Supplier onboarded by",
    "doc:Requested by",
    "doc:Accepted by",
    "doc:Changed by",
    "doc:HR actions on the employee record:Approved by",
}
OWN_ACTION_ROLES = ACTIVE_ARRANGEMENT_ROLES | {
    "approver",
    "preparer",
    "doc:Prepared by",
    "doc:Approved by",
    "doc:Logged by",
    "doc:message from",
}
# Non-routine initiation / onboarding / acceptance roles (excludes routine finance/AP/stores processing roles
# like Prepared by, Approved by, Account entered on that payment by, Logged by, message from, or AP Changed by)
COUNTERPARTY_INITIATION_ROLES = {
    "doc:Requested by",
    "doc:Accepted by",
    "doc:Supplier onboarded by",
}
PERSON_INITIATION_ROLES = COUNTERPARTY_INITIATION_ROLES | {
    "doc:Changed by",
    "doc:HR actions on the employee record:Approved by",
}
# Routine AP/AR overrides explicitly authorised in company policy (POL-PAY / POL-REV) — never count as standalone breach for interest gate
ROUTINE_OVERRIDE_ROLES = {"Duplicate check overridden by", "Billing release overridden by"}
DEFAULT_BROAD_SCOPES = ("standing journal", "standing", "full authority", "all entries")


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
    role_basis = {rb["role"]: rb for rb in params.get("role_basis", [])}  # document role -> basis for some schemes

    hyps = {h["hypothesis_id"]: h for h in rows(
        db, "SELECT hypothesis_id, subject_type, subject_id, subject_name, rules, schemes, declared_by, toFloat64(exposure) AS exposure FROM hypotheses")}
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
    amounts = {}
    entry_dates = {}
    entry_kinds = {}
    entry_sources = {}
    for r in rows(db, "SELECT e.entry_number AS entry_number, toFloat64(e.amount) AS a, toString(e.posting_date) AS d, "
                      "e.source AS src, any(ep.subject_kind) AS k FROM entries AS e "
                      "LEFT JOIN entry_parties AS ep ON ep.entry_number = e.entry_number "
                      "WHERE e.entry_number IN (SELECT entry_number FROM hypothesis_entries) "
                      "OR e.entry_number IN (SELECT DISTINCT entry_number FROM documents) "
                      "GROUP BY e.entry_number, e.amount, e.posting_date, e.source"):
        amounts[r["entry_number"]] = r["a"]
        entry_dates[r["entry_number"]] = r["d"]
        entry_kinds[r["entry_number"]] = r["k"] or ""
        entry_sources[r["entry_number"]] = r["src"] or ""
    entry_flag_count: dict[str, int] = {}
    for r in rows(db, "SELECT entry_number, count() AS n FROM flags GROUP BY entry_number"):
        entry_flag_count[r["entry_number"]] = int(r["n"])
    approved_entries = defaultdict(set)  # (hypothesis, person) -> entries the person approved on that hypothesis
    for r in rows(db, "SELECT he.hypothesis_id AS h, pr.person_id AS p, he.entry_number AS e "
                      "FROM hypothesis_entries AS he INNER JOIN person_roles AS pr ON pr.entry_number = he.entry_number "
                      "WHERE pr.role = 'approver'"):
        approved_entries[(r["h"], r["p"])].add(r["e"])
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
    doc_entries = defaultdict(set)  # (hypothesis, person) -> entries whose documents name the person
    for r in doc_role_rows:
        for h in entry_hyps.get(r["entry_number"], ()):
            roles[(h, r["person_id"])].add(f"doc:{r['role']}")
            doc_entries[(h, r["person_id"])].add(r["entry_number"])
            if r["role"] in control_roles:
                add(h, r["person_id"], "supporting", "document", 2, f"{r['person_name']} named as '{r['role']}' in {doc_kind.get(r['document_id'], 'document')}",
                    r["entry_number"], r["document_id"], r["role"])

    # Subject-level non-routine actions on held documents of the same counterparty/employee.
    # Routine finance/AP/stores processing roles (preparer, approver, Prepared by, Approved by, Account entered on
    # that payment by, Logged by, message from, AP Changed by) NEVER count here so finance staff cannot be false-positived
    # by a coincidental/spoofed address or registry match.
    subject_action_docs: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    entry_subject_hyps = defaultdict(set)
    for r in rows(db, "SELECT entry_number, subject_key FROM entry_parties WHERE subject_key != ''"):
        h_cp = f"counterparty:{r['subject_key']}"
        if h_cp in hyps:
            entry_subject_hyps[r["entry_number"]].add(h_cp)
    for r in rows(db, "SELECT entry_number, person_id FROM person_roles WHERE role = 'beneficiary' AND person_id != ''"):
        h_p = f"person:{r['person_id']}"
        if h_p in hyps:
            entry_subject_hyps[r["entry_number"]].add(h_p)
    for r in doc_role_rows:
        drole = f"doc:{r['role']}"
        for h in entry_subject_hyps.get(r["entry_number"], ()):
            allowed = COUNTERPARTY_INITIATION_ROLES if h.startswith("counterparty:") else PERSON_INITIATION_ROLES
            if drole in allowed:
                subject_action_docs[(h, r["person_id"])].append((r["document_id"], r["entry_number"], r["role"]))

    # Unsegregated proxy approval recording: person P recorded an approval ('Approval recorded by') on a document
    # whose 'Approved by' names a DIFFERENT person (e.g. GL accountant entering their supervisor's approval).
    doc_approvers: dict[str, set[str]] = defaultdict(set)
    doc_recorders: list[dict] = []
    for r in doc_role_rows:
        if r["role"] == "Approved by" and r["person_id"]:
            doc_approvers[r["document_id"]].add(r["person_id"])
        elif r["role"] == "Approval recorded by" and r["person_id"]:
            doc_recorders.append(r)
    for r in doc_recorders:
        approvers_here = doc_approvers.get(r["document_id"], set())
        if approvers_here and r["person_id"] not in approvers_here:
            targets = set(entry_hyps.get(r["entry_number"], ())) | set(entry_subject_hyps.get(r["entry_number"], ()))
            for h in sorted(targets):
                roles[(h, r["person_id"])].add("doc:proxy_approval_recorded")
                doc_entries[(h, r["person_id"])].add(r["entry_number"])
                subject_action_docs[(h, r["person_id"])].append((r["document_id"], r["entry_number"], "proxy_approval_recorded"))
                add(h, r["person_id"], "supporting", "document", 2,
                    f"{r['person_name']} ({r['person_id']}) recorded approval on {doc_kind.get(r['document_id'], 'document')} "
                    f"for another approver ({', '.join(sorted(approvers_here))})",
                    r["entry_number"], r["document_id"], "proxy_approval_recorded")

    # Map each AP invoice entry <-> its paired Cash Disbursements payment entry(s) on the same (subject_key, invoice)
    paired_by_entry: dict[str, list[tuple[str, str]]] = defaultdict(list)
    inv_groups: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for r in rows(db, "SELECT ep.subject_key AS sk, ep.invoice AS inv, ep.entry_number AS en, ep.pattern_id AS pat, e.source AS src "
                      "FROM entry_parties AS ep INNER JOIN entries AS e ON e.entry_number = ep.entry_number "
                      "WHERE ep.subject_key != '' AND ep.invoice != '' AND e.source IN ('Accounts Payable', 'Cash Disbursements') "
                      "AND positionCaseInsensitiveUTF8(ep.pattern_id, 'void') = 0 ORDER BY ep.entry_number"):
        inv_groups[(r["sk"], r["inv"])].append((r["en"], r["src"]))
    for ens_grp in inv_groups.values():
        if len(ens_grp) > 1:
            for en, _src in ens_grp:
                paired_by_entry[en] = [(other_en, other_src) for other_en, other_src in ens_grp if other_en != en]

    # For `duplicate_amount`, identify ONLY the later duplicate copy/copies of each (subject_id, amount) cluster
    # (the earliest invoice in a cluster is the original purchase; only subsequent copies + their payments are duplicate payouts).
    from datetime import date as dt_date
    dup_window = int(cfg.rule("duplicate_amount").get("window_days", 30)) if "duplicate_amount" in (cfg.rules or {}) else 30
    later_dup_by_hyp: dict[str, list[str]] = defaultdict(list)
    dup_clusters: dict[tuple[str, float], list[tuple[str, str]]] = defaultdict(list)
    for r in rows(db, "SELECT f.subject_id AS sid, f.entry_number AS en, toFloat64(e.amount) AS amt, toString(e.posting_date) AS d "
                      "FROM flags AS f INNER JOIN entries AS e ON e.entry_number = f.entry_number "
                      "WHERE f.rule_id = 'duplicate_amount' ORDER BY sid, amt, d, en"):
        dup_clusters[(r["sid"], float(r["amt"]))].append((r["d"], r["en"]))
    for (sid, _amt), items in dup_clusters.items():
        cluster_anchor: dt_date | None = None
        for d_str, en in items:
            cur_d = dt_date.fromisoformat(d_str)
            if cluster_anchor is None or (cur_d - cluster_anchor).days > dup_window:
                cluster_anchor = cur_d  # first (legitimate) invoice of this window cluster
            else:
                later_dup_by_hyp[f"counterparty:{sid}"].append(en)
    other_non_dup_by_hyp: dict[str, list[str]] = defaultdict(list)
    for r in rows(db, "SELECT concat(subject_type, ':', subject_id) AS h, entry_number FROM flags "
                      "WHERE rule_id NOT IN ('duplicate_amount', 'split_purchases', 'fast_payment', 'off_cycle_payment') ORDER BY entry_number"):
        other_non_dup_by_hyp[r["h"]].append(r["entry_number"])

    # Effective date of supplier bank-account changes from vendor_change_history: (subject_key, acct_norm) -> YYYY-MM-DD
    vendor_change_eff: dict[tuple[str, str], str] = {}
    if table_exists(db, "doc_fields"):
        for r in rows(db, "SELECT s.value AS sup, a.value AS acct, ef.value AS eff "
                          "FROM doc_fields AS s "
                          "INNER JOIN doc_fields AS a ON a.document_id = s.document_id AND a.field = 'New remittance account' "
                          "INNER JOIN doc_fields AS ef ON ef.document_id = s.document_id AND ef.row = a.row AND ef.field = 'Effective on' "
                          "WHERE s.kind = 'vendor_change_history' AND s.section = '' AND s.field = 'Supplier'"):
            skey = " ".join(re.sub(r"\s*\([^)]*\)\s*$", "", r["sup"]).lower().split())
            akey = re.sub(r"[^a-z0-9]+", "", (r["acct"] or "").lower())
            eff = (r["eff"] or "").strip()
            if skey and akey and re.match(r"^\d{4}-\d{2}-\d{2}$", eff):
                vendor_change_eff[(skey, akey)] = eff

    # 2. Interest links
    redirected = defaultdict(set)  # person P -> staff Q who holds P's account
    interest_acct_eff: dict[tuple[str, str], str] = {}  # (h, p) -> earliest bank-change effective date for linked account
    # Verified staff account owners from account_holder / bank_change_history (resolves direction on symmetric staff links)
    account_owners: dict[str, set[str]] = defaultdict(set)
    if table_exists(db, "doc_links"):
        for r in rows(db, "SELECT value_key, name_key FROM doc_links WHERE kind IN ('account_holder', 'bank_change_history') "
                          "AND link_type = 'account' AND party = 'staff'"):
            owner_pid = staff_by_key.get(r["name_key"]) or (r["name_key"] if r["name_key"] in persons else None)
            vk = re.sub(r"[^a-z0-9]+", "", (r["value_key"] or "").lower())
            if owner_pid and vk:
                account_owners[vk].add(owner_pid)
    seen_emp_redirects: set[tuple[str, str, str, str]] = set()
    links = rows(db, "SELECT person_id, person_name, subject_key, subject_name, link_type, value, household, payee_document, "
                     "person_document, entry_number FROM interest_links")
    shares_home = set()
    for l in links:
        if l["link_type"] == "address":
            shares_home.add((l["person_id"], l["subject_key"]))
            q_addr = staff_by_key.get(l["subject_key"])
            if q_addr and l["person_id"] in persons:
                p_key = " ".join(persons[l["person_id"]]["name"].lower().split())
                shares_home.add((q_addr, p_key))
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
        if q and q != p:  # the payee is another employee: payroll of one goes into an account held by the other (or household)
            if link["household"] and link["link_type"] == "account":
                # 2-hop household routing: employee Q's payroll goes into an account held by employee P's household!
                for h in (f"person:{q}", f"person:{p}"):
                    if h in hyps:
                        add(h, p, "supporting", "document", 3,
                            f"pay for {link['subject_name']} ({q}) goes to account {link['value']}, held by a household member of {link['person_name']} ({p})",
                            link["entry_number"], link["payee_document"] or link["person_document"], "account")
                        roles[(h, p)].add("interested_party")
                        add(h, q, "counter", "document", 3,
                            f"{link['subject_name']} ({q}): pay goes to a household account of {link['person_name']} ({p})",
                            link["entry_number"], link["payee_document"] or link["person_document"], "account")
                        redirected[q].add(p)
                continue
            # Resolve true direction when symmetric staff links exist: who actually owns the account?
            v_key = re.sub(r"[^a-z0-9]+", "", link["value"].lower())
            owners = account_owners.get(v_key, set())
            if link["link_type"] == "account" and (p in owners) and (q not in owners):
                pay_emp, holder_emp = q, p
                pay_label = f"{link['subject_name']} ({q})"
                holder_label = f"{link['person_name']} ({p})"
                cite_doc = link["person_document"] or link["payee_document"]
            else:
                pay_emp, holder_emp = p, q
                pay_label = who
                holder_label = f"{link['subject_name']} ({q})"
                cite_doc = link["payee_document"] or link["person_document"]
            dedup_key = (pay_emp, holder_emp, link["link_type"], v_key)
            if dedup_key in seen_emp_redirects:
                continue
            seen_emp_redirects.add(dedup_key)
            for h in (f"person:{pay_emp}", f"person:{holder_emp}"):
                if h in hyps:
                    what = (f"pay for {pay_label} goes to account {link['value']}, held by {holder_label}"
                            if link["link_type"] == "account" else
                            f"the holder of {pay_label}'s pay account, {holder_label}, is registered at {pay_label}'s address {link['value']}")
                    add(h, holder_emp, "supporting", "document", 3, what, link["entry_number"], cite_doc, link["link_type"])
                    roles[(h, holder_emp)].add("interested_party")
                    if link["link_type"] == "account":
                        add(h, pay_emp, "counter", "document", 3, f"{pay_label}: pay goes to an account held by {holder_label}",
                            link["entry_number"], cite_doc, link["link_type"])
                    redirected[pay_emp].add(holder_emp)
            continue
        h = f"counterparty:{s}"
        if h in hyps:
            add(h, p, "supporting", "document", 3, f"{who} {how} {link['subject_name']} ({link['value']})",
                link["entry_number"], link["payee_document"] or link["person_document"], link["link_type"])
            roles[(h, p)].add("interested_party")
            if link["link_type"] == "account":
                akey = re.sub(r"[^a-z0-9]+", "", link["value"].lower())
                eff = vendor_change_eff.get((s, akey))
                if eff:
                    prev_eff = interest_acct_eff.get((h, p))
                    interest_acct_eff[(h, p)] = min(prev_eff, eff) if prev_eff else eff

    # 2b. Approvals made under a written delegation (look-alike for self approval / over limit)
    windows = defaultdict(list)
    if table_exists(db, "delegations"):
        for d in rows(db, "SELECT extract(`to`, 'p-[0-9]+') AS pid, toString(toDate(valid_from)) AS d1, "
                          "toString(toDate(valid_to)) AS d2, scope FROM delegations"):
            windows[d["pid"]].append((d["d1"], d["d2"], d["scope"]))
    ruled = defaultdict(list)
    control_flagged_entries: dict[str, set[str]] = defaultdict(set)
    for r in rows(db, "SELECT f.subject_id AS p, f.entry_number AS e, toString(en.posting_date) AS d FROM flags AS f "
                      "INNER JOIN entries AS en ON en.entry_number = f.entry_number WHERE f.subject_type = 'person' "
                      f"AND f.rule_id IN ({', '.join(quote(r) for r in sorted(control_rules)) or quote('')})"):
        ruled[r["p"]].append(r)
        control_flagged_entries[r["p"]].add(r["e"])
    broad_scopes = tuple(
        s.strip().lower() for s in cfg.rule("self_approval").get("broad_delegation_scopes", list(DEFAULT_BROAD_SCOPES)) if str(s).strip()
    )
    broad_re = re.compile(rf"(?<![a-z0-9])(?:{'|'.join(re.escape(t) for t in broad_scopes)})(?![a-z0-9])") if broad_scopes else None

    def _delegation_covers(entry_num: str, scope: str) -> bool:
        sc = scope.lower()
        return bool(broad_re and broad_re.search(sc)) or (entry_kinds.get(entry_num, "") == "internal")

    for p, flagged in ruled.items():
        inside = [
            r for r in flagged
            if any(a <= r["d"] <= b and _delegation_covers(r["e"], sc) for a, b, sc in windows.get(p, []))
        ]
        if flagged and len(inside) == len(flagged):
            scopes = sorted({
                sc for a, b, sc in windows[p]
                if any(a <= r["d"] <= b and _delegation_covers(r["e"], sc) for r in inside)
            })
            add(f"person:{p}", p, "counter", "registry", 0, f"all {len(flagged)} flagged approvals fall inside a written "
                f"delegation to {p} ({', '.join(scopes)}): approval authority was delegated")

    # 2c. Document facts (portal patterns): off-master account, short PO terms, price above standard, ghost signs
    for fact in _document_facts(db, params, entry_hyps, hyps):
        add(**fact)
    for (h, p), rs in list(roles.items()):
        if {f"doc:{r}" for r in params.get("requester_roles", ["Requested by"])} & rs and \
                {f"doc:{r}" for r in params.get("acceptor_roles", ["Accepted by"])} & rs:
            add(h, p, "supporting", "document", 2, f"{persons.get(p, {}).get('name', p)} ({p}) requested the order and accepted "
                "the goods themselves (no segregation of duties)", field="self-acceptance")

    # 2d. Common actor: the same person in a configured role across several hypotheses of one scheme
    actor_basis = {ab["scheme"]: set(ab["roles"]) for ab in params.get("actor_basis", [])}
    # Only a distinctive role (the person dominates it across the scheme, actors.py), and only on cases where
    # they hold that role themselves: a rota of HR staff each touching half the cases is not a common actor.
    for g in build_actor_groups(db, cfg):
        allowed = actor_basis.get(g["scheme"], set()) & set(g["distinctive_roles"])
        if not allowed:
            continue
        who = persons.get(g["person_id"], {}).get("name", g["person_id"])
        doc = any(r.startswith("doc:") for r in allowed)
        for h in g["hypotheses"]:
            if not allowed & roles.get((h, g["person_id"]), set()):
                continue
            roles[(h, g["person_id"])].add(f"common_actor:{g['scheme']}")
            add(h, g["person_id"], "supporting", "document" if doc else "history", 2,
                f"{who} ({g['person_id']}) is the common actor of {g['scheme']}: {g['why']} (actor pattern)", field="common_actor")

    # 3. Gemini message signals: exact-quote context (never adds points; feeds `knowledge` / `benefit_or_motive` ONLY
    # when attributed to a verified person_id from the message, never broadcast to every candidate on the hypothesis)
    msg_sender = {
        (r["document_id"], int(r["row"])): r["from_id"]
        for r in rows(db, "SELECT document_id, row, from_id FROM doc_messages WHERE from_id != ''")
    }
    for m in rows(db, "SELECT document_id, entry_number, row, label, quote, persons FROM message_signals"):
        pids = sorted({pid for text in (m.get("persons") or []) for pid in PERSON_ID_RE.findall(str(text))})
        if not pids and m["label"] in ("admission", "concealment"):
            sender = msg_sender.get((m["document_id"], int(m["row"])))
            if sender:
                pids = [sender]
        for h in entry_hyps.get(m["entry_number"], ()):
            if pids:
                for pid in pids:
                    add(h, pid, "supporting", "document", 0, f"message ({m['label']}): \"{m['quote']}\"",
                        m["entry_number"], m["document_id"], f"message:{m['label']}")
            else:
                add(h, "", "supporting", "document", 0, f"message ({m['label']}): \"{m['quote']}\"",
                    m["entry_number"], m["document_id"], "message_context")

    # 4. Declared interests and unavailable documents
    for h, hyp in hyps.items():
        for p in hyp["declared_by"]:
            add(h, p, "counter", "registry", 0, f"{p} declared an interest in {hyp['subject_name']} (disclosures register)")
    for g in rows(db, "SELECT entry_number, reference, status, reason FROM unavailable"):
        for h in entry_hyps.get(g["entry_number"], ()):
            add(h, "", "gap", "document", 0, f"{g['status']}: {g['reference']} ({g['reason']})", g["entry_number"])

    # Cite subject-level non-routine actions for interested parties so documents proving their active role are surfaced
    for (h, p), rs in list(roles.items()):
        if "interested_party" not in rs:
            continue
        allowed_here = COUNTERPARTY_INITIATION_ROLES if h.startswith("counterparty:") else PERSON_INITIATION_ROLES
        if rs & (allowed_here | {"doc:proxy_approval_recorded"}):
            continue
        acts = subject_action_docs.get((h, p), [])
        if not acts:
            continue
        who = persons.get(p, {}).get("name", p)
        unique_roles = sorted({role for _, _, role in acts})
        doc_id, entry_id, _ = next(((d, e, rl) for d, e, rl in acts if d), acts[0])
        add(h, p, "supporting", "document" if doc_id else "history", 0,
            f"{who} ({p}) acted on transactions with {hyps[h]['subject_name']} ({', '.join(unique_roles[:4])})",
            entry_id, doc_id, "own_action")

    # Map hypothesis -> bought document-packet entries of the same subject (>=2 held docs on that entry, never personal Payroll
    # on a counterparty/expense lead) so accusation transaction_ids always include document-backed entries first!
    subject_packet_entries: dict[str, list[str]] = defaultdict(list)
    for en, hs_subj in entry_subject_hyps.items():
        if len(set(docs_by_entry.get(en, ()))) < 2:
            continue
        for h_subj in hs_subj:
            if h_subj.startswith("counterparty:") and entry_sources.get(en) == "Payroll":
                continue
            subject_packet_entries[h_subj].append(en)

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
        mine_prelim = [e for e in ev if e["person_id"] in ("", p) and e["kind"] == "supporting"]
        # Proving entries of THIS subject cited in document evidence (never include unrelated personal Payroll entries!)
        ev_doc_entries = [
            e["entry_number"] for e in mine_prelim
            if e["source"] == "document" and e["entry_number"]
            and (e["entry_number"] in entries or h in entry_subject_hyps.get(e["entry_number"], set()))
            and not (h.startswith("counterparty:") and entry_sources.get(e["entry_number"]) == "Payroll")
        ]
        proving_entries = list(dict.fromkeys(
            ev_doc_entries + [en for en, _ in sorted(
                ((en, len(docs_by_entry.get(en, ()))) for en in subject_packet_entries.get(h, ())),
                key=lambda kv: (-kv[1], -amounts.get(kv[0], 0.0), kv[0]),
            )]
        ))
        held_docs = [d for e in list(dict.fromkeys(proving_entries + entries)) for d in docs_by_entry.get(e, [])]
        cited = [e["document_id"] for e in mine_prelim if e["document_id"]]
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
        ruled_breach = (is_subject and bool(rules_on_h & control_rules)) or bool(control_flagged_entries.get(p, set()) & set(entries))
        documented_breach = any(r.startswith("doc:") and r[4:] in control_roles for r in rs) or ("doc:proxy_approval_recorded" in rs)
        p_windows = windows.get(p, [])
        p_approved = approved_entries.get((h, p), set())
        approved_outside_delegation = any(
            not any(a <= entry_dates.get(e, "") <= b and _delegation_covers(e, sc) for a, b, sc in p_windows)
            for e in p_approved
        )
        if (approved_outside_delegation or is_subject or "doc:proxy_approval_recorded" in rs) and (ruled_breach or documented_breach):
            basis.append("approver_with_control_breach")
        if any(r.startswith("common_actor:") and r.split(":", 1)[1] in hyp["schemes"] for r in rs):
            basis.append("common_actor")
        for r in sorted(rs):
            rb = role_basis.get(r[4:]) if r.startswith("doc:") else None
            if rb and set(hyp["schemes"]) & set(rb["schemes"]) and rb["basis"] not in basis:
                basis.append(rb["basis"])
        mine = [e for e in ev if e["person_id"] in ("", p)]
        support = [e for e in mine if e["kind"] == "supporting"]
        counter = [e for e in ev if e["kind"] == "counter" and e["person_id"] == p]
        sources = sorted({e["source"] for e in support if e["level"] > 0})
        points = _points({f"{e['source']}:{e['summary']}": e["level"] for e in support if e["level"] > 0})
        whole = is_subject or "interested_party" in rs or "common_actor" in basis
        hyp_own_entries = [e for e in entries if whole or e in person_entries[p] or e in doc_entries[(h, p)]]
        doc_fields_here = {e["field"] for e in support if e["source"] == "document"}
        if "claim_above_receipt" in doc_fields_here:
            # Cite ONLY the specific expense claim(s) proven to exceed receipts (other claims of the employee may be valid!)
            claim_entries = list(dict.fromkeys(
                e["entry_number"] for e in support if e["field"] == "claim_above_receipt" and e["entry_number"]
            ))
            own_entries = claim_entries or hyp_own_entries
            tx = own_entries[:max_tx]
            # Restrict cited documents to those belonging to the proven overclaimed entry/entries
            claim_docs = [d for e in tx for d in docs_by_entry.get(e, [])]
            documents = list(dict.fromkeys([e["document_id"] for e in support if e["field"] == "claim_above_receipt" and e["document_id"]] + claim_docs))[:max_tx]
            documents = documents[:max_docs]
        elif hyp["subject_type"] == "counterparty" and "duplicate_amount" in rules_on_h:
            # Duplicate-payment scheme: cite ONLY the later duplicate copy of each cluster + its paired payment
            # (never the first original invoice, and never unrelated non-duplicate invoices of the same supplier!),
            # plus any explicit unsupported-payment flags (e.g. payment_without_invoice).
            eff_cutoff = interest_acct_eff.get((h, p))
            dup_seeds = list(dict.fromkeys(later_dup_by_hyp.get(h, []) + other_non_dup_by_hyp.get(h, [])))
            if eff_cutoff:
                after_eff = [e for e in dup_seeds if entry_dates.get(e, "9999-99-99") >= eff_cutoff]
                if after_eff:
                    dup_seeds = after_eff
            dup_sorted = sorted(dup_seeds, key=lambda e: (e not in docs_by_entry, -amounts.get(e, 0.0), e))
            expanded: list[str] = []
            seen_en: set[str] = set()
            for e in dup_sorted:
                if e not in seen_en:
                    expanded.append(e)
                    seen_en.add(e)
                for pe, pe_src in paired_by_entry.get(e, ()):
                    if pe not in seen_en and pe_src == "Cash Disbursements":
                        expanded.append(pe)
                        seen_en.add(pe)
            own_entries = expanded or hyp_own_entries
            tx = own_entries[:max_tx]
        elif hyp["subject_type"] == "counterparty" and "unregistered_payee" not in rules_on_h and proving_entries:
            # Registered supplier without duplicate_amount (e.g. split_purchases / fast_payment): cite ONLY the
            # entries directly backed by held documents so unverified ledger entries do not dilute the payload.
            proving_sorted = sorted(proving_entries, key=lambda e: (-len(docs_by_entry.get(e, ())), -amounts.get(e, 0.0), e))
            own_entries = proving_sorted
            tx = own_entries[:max_tx]
        else:
            # Unregistered phantom payees and employee payroll leads: put document-backed proving entries FIRST,
            # followed by the remaining flagged entries of the scheme.
            proving_sorted = sorted(proving_entries, key=lambda e: (-len(docs_by_entry.get(e, ())), -amounts.get(e, 0.0), e))
            rest_sorted = sorted(
                [e for e in hyp_own_entries if e not in set(proving_sorted)],
                key=lambda e: (e not in docs_by_entry, -entry_flag_count.get(e, 0), -amounts.get(e, 0.0), e),
            )
            own_entries = proving_sorted + rest_sorted
            tx = own_entries[:max_tx]

        # 3-component oracle-free gate (hardened against all 3 adversarial spoof paths):
        #   1. contradiction: objective documentary contradiction
        #   2. benefit_or_motive: own/household benefit, orchestrated scheme, or documented arrangement with contradiction
        #   3. knowledge: verified message quote, non-routine initiation/breach action, self-acceptance,
        #      claim_above_receipt, or >=2 personal non-interest contradictions (never supplier-wide unattributed facts!)
        msg_labels_here = {e["field"].split(":", 1)[1] for e in support if e["field"].startswith("message:")}
        personal_non_interest_contra = {
            e["field"] for e in support
            if e["source"] == "document" and e["person_id"] == p
            and e["field"] in (CONTRADICTION_FIELDS - {"account", "address", "registry"})
        }
        has_contradiction = (
            bool(doc_fields_here & CONTRADICTION_FIELDS)
            or bool(msg_labels_here & {"admission", "concealment"})
            or ("common_actor" in basis and bool(rules_on_h & CONTRADICTION_RULES))
        )
        require_benefit_actor = bool(params.get("require_benefit_for_common_actor", False))
        has_benefit = (
            ("interested_party" in basis)
            or ("common_actor" in basis and not require_benefit_actor)
            or ("beneficiary" in basis and has_contradiction)
            or (bool({"requester", "acceptor", "onboarded_supplier"} & set(basis)) and has_contradiction)
            or ("approver_with_control_breach" in basis and has_contradiction)
            or ("personal_benefit" in msg_labels_here)
        )
        min_repeat = int(params.get("min_repeat_entries", 2))
        require_action_interest = bool(params.get("require_action_for_interest", True))
        allowed_init = COUNTERPARTY_INITIATION_ROLES if hyp["subject_type"] == "counterparty" else PERSON_INITIATION_ROLES
        non_routine_doc_breach = any(
            r.startswith("doc:") and r[4:] in (control_roles - ROUTINE_OVERRIDE_ROLES) for r in rs
        )
        has_personal_breach = (
            ((approved_outside_delegation or is_subject) and (ruled_breach or non_routine_doc_breach))
            or ("doc:proxy_approval_recorded" in rs)
            or ("approver_with_control_breach" in basis and bool(personal_non_interest_contra))
        )
        has_non_routine_action = (
            bool(rs & (allowed_init | {"doc:proxy_approval_recorded"}))
            or bool(subject_action_docs.get((h, p)))
            or has_personal_breach
        )
        has_knowledge = (
            bool(msg_labels_here & KNOWLEDGE_MSG_LABELS)
            or ("interested_party" in basis and (has_non_routine_action or not require_action_interest))
            or ("common_actor" in basis)
            or ("self-acceptance" in doc_fields_here)
            or ("claim_above_receipt" in doc_fields_here and "beneficiary" in basis)
            or (len(personal_non_interest_contra) >= 2 and "interested_party" not in basis)
            or (bool(rs & ACTIVE_ARRANGEMENT_ROLES) and has_contradiction and len(own_entries) >= min_repeat and "interested_party" not in basis)
        )
        components = [
            name for name, ok in (
                ("contradiction", has_contradiction),
                ("benefit_or_motive", has_benefit),
                ("knowledge", has_knowledge),
            ) if ok
        ]
        missing_components = [
            name for name in ("contradiction", "benefit_or_motive", "knowledge") if name not in components
        ]

        person = persons[p]
        reasoning = _reasoning(person, p, hyp, basis, support, counter, documents)

        failed = []
        if not basis:
            failed.append("responsibility: " + ("keyed the entries only" if rs <= {"preparer"} else f"no qualifying role ({', '.join(sorted(rs))})"))
        if "document" not in sources:
            failed.append("no document evidence (level 1+) yet")
        if len(sources) < 2:
            failed.append(f"evidence from one source only ({', '.join(sources) or 'none'})")
        if basis and "document" in sources and missing_components:
            failed.append("gate missing component(s): " + ", ".join(missing_components))
        if counter:
            failed.append("unresolved counter-evidence: " + "; ".join(c["summary"] for c in counter)[:300])
        if not tx:
            failed.append("no transaction of theirs to cite")
        if not 50 <= len(reasoning) <= 4000:
            failed.append(f"reasoning length {len(reasoning)} outside 50-4000")
        answered = feedback.get(p, [])
        if not failed:
            state = "READY_FOR_REVIEW"
        elif basis and has_contradiction and (has_benefit or "common_actor" in basis) and not counter:
            state = "STRONG_CANDIDATE"
        else:
            state = "SUSPICION"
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
            "roles": sorted(rs), "basis": basis, "components": components, "points": points, "sources": sources,
            "verification_status": "passed" if not failed else "failed", "failed_checks": failed,
            "state": state,
            "transaction_ids": tx, "document_ids": documents, "reasoning": reasoning,
            "exposure": round(sum(amounts.get(e, 0.0) for e in own_entries), 2),
        })

    # "Be ready to show why the people around them are not to blame": add the ruled-out people to each ready finding.
    by_h = defaultdict(list)
    for f in findings:
        by_h[f["hypothesis_id"]].append(f)
    for f in findings:
        if f["state"] != "READY_FOR_REVIEW":
            continue
        others = [o for o in by_h[f["hypothesis_id"]] if o["person_id"] != f["person_id"] and o["state"] != "READY_FOR_REVIEW"]
        if others:
            why = "; ".join(f"{o['name']} ({o['person_id']}, {', '.join(r for r in o['roles'] if not r.startswith('doc:message'))}): "
                            f"{(o['failed_checks'] or ['not established'])[0].split(' (')[0]}" for o in others[:4])
            f["reasoning"] = (f["reasoning"] + f" Others considered and not accused: {why}.")[:4000]

    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE evidence (hypothesis_id String, person_id String, kind LowCardinality(String), source LowCardinality(String), "
        "level UInt8, summary String, entry_number String, document_id String, field String) ENGINE = MergeTree ORDER BY (hypothesis_id, kind)"
    )
    db.query(
        "CREATE TABLE findings (finding_id String, hypothesis_id String, person_id String, name String, title String, "
        "roles Array(String), basis Array(String), components Array(String), points UInt32, sources Array(String), "
        "verification_status LowCardinality(String), failed_checks Array(String), state LowCardinality(String), "
        "transaction_ids Array(String), document_ids Array(String), reasoning String, exposure Float64) "
        "ENGINE = MergeTree ORDER BY finding_id"
    )
    if evidence:
        db.query("INSERT INTO evidence VALUES " + ", ".join(
            f"({quote(e['hypothesis_id'])}, {quote(e['person_id'])}, {quote(e['kind'])}, {quote(e['source'])}, {int(e['level'])}, "
            f"{quote(e['summary'])}, {quote(e['entry_number'])}, {quote(e['document_id'])}, {quote(e['field'])})" for e in evidence))
    if findings:
        db.query("INSERT INTO findings VALUES " + ", ".join(
            f"({quote(f['finding_id'])}, {quote(f['hypothesis_id'])}, {quote(f['person_id'])}, {quote(f['name'])}, {quote(f['title'])}, "
            f"{_arr(f['roles'])}, {_arr(f['basis'])}, {_arr(f['components'])}, {f['points']}, {_arr(f['sources'])}, "
            f"{quote(f['verification_status'])}, {_arr(f['failed_checks'])}, {quote(f['state'])}, "
            f"{_arr(f['transaction_ids'])}, {_arr(f['document_ids'])}, {quote(f['reasoning'])}, {f['exposure']!r})" for f in findings))

    ready = [f for f in findings if f["state"] == "READY_FOR_REVIEW"]
    strong = [f for f in findings if f["state"] == "STRONG_CANDIDATE"]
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
            "strong_candidates": len(strong),
            "strong_persons": sorted({f["person_id"] for f in strong}),
            "hypotheses_with_findings": len(covered),
            "failed_checks": _count_failures(findings),
            "feedback": _evaluate(findings, feedback, persons),
            "ready": [{k: f[k] for k in ("finding_id", "name", "basis", "components", "points", "sources", "transaction_ids", "document_ids")} for f in ready],
            "strong": [{k: f[k] for k in ("finding_id", "name", "basis", "components", "points", "failed_checks")} for f in strong],
            "payloads": _payloads(ready, max_tx, max_docs),
        },
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary


def _days(text: str) -> int | None:
    import re
    m = re.search(r"(\d+)", text or "")
    return int(m.group(1)) if m else None


def _money(text: str) -> float | None:
    import re
    m = re.search(r"-?[\d,]+(?:\.\d+)?", (text or "").replace(" ", ""))
    try:
        return float(m.group(0).replace(",", "")) if m else None
    except ValueError:
        return None


def _document_facts(db: chs.Session, params: dict, entry_hyps: dict, hyps: dict) -> list[dict]:
    """Deterministic facts from held documents, each attached to the hypotheses of the entry it came with.

    - off_master_account: a payment document pays a supplier into an account that is not on its master record
      or change notices (portal: invoice paid twice "sometimes into a different account"; "bank details that match")
    - short_po_terms: the purchase order sets shorter payment terms than the supplier's own invoice
      (worked example: paid 5 days after entry against 30-day terms); attributed to the requester
    - price_above_standard: a PO line priced above the item master's standard cost by more than `price_tolerance`
      (portal: "prices drifting up for one supplier"); attributed to the requester
    - ghost signs: the personnel file names no manager, or held timesheets have no record for a paid month
      (portal: ghost "with no manager, no time records, or a shared bank account")
    """
    facts: list[dict] = []

    def fact(entry, person, level, summary, document, field):
        for h in entry_hyps.get(entry, ()):
            facts.append({"h": h, "person": person, "kind": "supporting", "source": "document", "level": level,
                          "summary": summary, "entry": entry, "document": document, "field": field})

    master = defaultdict(set)
    for r in rows(db, "SELECT name_key, value_key FROM doc_links WHERE party = 'payee' AND link_type = 'account' "
                      f"AND kind IN ({', '.join(quote(k) for k in params.get('master_account_kinds', ['vendor_master'])) })"):
        master[r["name_key"]].add(r["value_key"])
    paid_kinds = params.get("paid_account_kinds", ["payment_instruction", "payment_confirmation", "wire_instruction"])
    for r in rows(db, "SELECT document_id, entry_number, name, name_key, value, value_key FROM doc_links WHERE party = 'payee' "
                      f"AND link_type = 'account' AND kind IN ({', '.join(quote(k) for k in paid_kinds)})"):
        if master.get(r["name_key"]) and r["value_key"] not in master[r["name_key"]]:
            fact(r["entry_number"], "", 3, f"paid {r['name']} into {r['value']}, which is not on its supplier master record",
                 r["document_id"], "off_master_account")

    requesters = {r["document_id"]: (r["person_id"], r["person_name"]) for r in rows(
        db, "SELECT document_id, person_id, person_name FROM doc_roles WHERE role IN "
            f"({', '.join(quote(x) for x in params.get('requester_roles', ['Requested by']))})")}
    terms = defaultdict(dict)  # entry -> kind -> (days, document)
    for r in rows(db, "SELECT entry_number, kind, document_id, value FROM doc_fields WHERE section = '' AND field = 'Payment terms' "
                      "AND kind IN ('purchase_order', 'supplier_invoice')"):
        d = _days(r["value"])
        if d is not None:
            terms[r["entry_number"]][r["kind"]] = (d, r["document_id"])
    for entry, t in terms.items():
        if "purchase_order" in t and "supplier_invoice" in t and t["purchase_order"][0] < t["supplier_invoice"][0]:
            doc = t["purchase_order"][1]
            pid, pname = requesters.get(doc, ("", ""))
            fact(entry, pid, 2, f"purchase order terms {t['purchase_order'][0]} days, supplier invoice terms "
                 f"{t['supplier_invoice'][0]} days" + (f"; order requested by {pname} ({pid})" if pid else ""), doc, "short_po_terms")

    tolerance = float(params.get("price_tolerance", 0.2))
    standard = {r["item"]: _money(r["standard_cost"]) for r in rows(db, "SELECT item, standard_cost FROM item_master")} \
        if table_exists(db, "item_master") else {}
    for r in rows(db, "SELECT i.entry_number AS entry_number, i.document_id AS document_id, i.value AS item, u.value AS price "
                      "FROM doc_fields AS i INNER JOIN doc_fields AS u ON u.document_id = i.document_id AND u.section = i.section "
                      "AND u.row = i.row AND u.field = 'Unit price' WHERE i.kind = 'purchase_order' AND i.field = 'Item'"):
        cost, price = standard.get(r["item"]), _money(r["price"])
        if cost and price and price > cost * (1 + tolerance):
            pid, pname = requesters.get(r["document_id"], ("", ""))
            fact(r["entry_number"], pid, 2, f"item {r['item']} ordered at {price:.2f}, standard cost {cost:.2f} "
                 f"(+{(price / cost - 1):.0%})" + (f"; requested by {pname} ({pid})" if pid else ""), r["document_id"], "price_above_standard")

    for r in rows(db, "SELECT document_id, entry_number FROM doc_fields WHERE kind = 'personnel_file' AND section = '' "
                      "AND field = 'Person ID' AND document_id NOT IN (SELECT document_id FROM doc_fields WHERE kind = 'personnel_file' "
                      "AND field = 'Manager' AND lowerUTF8(trimBoth(value)) NOT IN ('', '-', 'none recorded'))"):
        fact(r["entry_number"], "", 2, "personnel file names no manager", r["document_id"], "no_manager")
    held = rows(db, "SELECT t.entry_number AS entry_number, t.document_id AS document_id, pid.value AS person_id, "
                    "groupUniqArray(t.value) AS periods FROM doc_fields AS t INNER JOIN doc_fields AS pid "
                    "ON pid.document_id = t.document_id AND pid.section = '' AND pid.field = 'Person ID' "
                    "WHERE t.kind = 'timesheet' AND t.field = 'Period' GROUP BY t.entry_number, t.document_id, pid.value")
    for t in held:
        h = f"person:{t['person_id']}"
        if h not in hyps:
            continue
        paid = rows(db, "SELECT DISTINCT p.ref AS ref FROM entry_parties AS p INNER JOIN hypothesis_entries AS he "
                        f"ON he.entry_number = p.entry_number WHERE he.hypothesis_id = {quote(h)} AND p.ref != ''")
        missing = sorted({r["ref"] for r in paid} - set(t["periods"]))
        if missing:
            fact(t["entry_number"], "", 2, f"paid for {', '.join(missing[:6])} with no time record on the held timesheet",
                 t["document_id"], "no_time_record")

    # claim_above_receipt & claim_repaid: compare claim_form total against held expense_receipt totals on the same entry
    repaid_entries = set()
    for r in rows(db, "SELECT document_id, entry_number, value FROM doc_fields WHERE kind = 'claim_adjustment_note' "
                      "AND field = 'Reason'"):
        if "repaid" in (r["value"] or "").lower() or "error" in (r["value"] or "").lower():
            repaid_entries.add(r["entry_number"])
            for h in entry_hyps.get(r["entry_number"], ()):
                facts.append({"h": h, "person": hyps[h]["subject_id"] if hyps.get(h, {}).get("subject_type") == "person" else "",
                              "kind": "counter", "source": "document", "level": 0,
                              "summary": f"claim adjustment note records repayment ({r['value']})",
                              "entry": r["entry_number"], "document": r["document_id"], "field": "claim_repaid"})

    claim_totals = {}  # entry -> (doc_id, claimed_total, claimant_pid, n_lines)
    for r in rows(db, "SELECT t.entry_number AS entry_number, t.document_id AS document_id, t.value AS total, "
                      "any(p.value) AS pid, countIf(ln.field = 'Claimed') AS n_lines "
                      "FROM doc_fields AS t "
                      "LEFT JOIN doc_fields AS p ON p.document_id = t.document_id AND p.section = '' AND p.field = 'Person ID' "
                      "LEFT JOIN doc_fields AS ln ON ln.document_id = t.document_id AND ln.field = 'Claimed' "
                      "WHERE t.kind = 'claim_form' AND t.field = 'Total claimed' "
                      "GROUP BY t.entry_number, t.document_id, t.value"):
        val = _money(r["total"])
        if val is not None:
            claim_totals[r["entry_number"]] = (r["document_id"], val, r["pid"] or "", int(r["n_lines"]))
    receipts_by_entry = defaultdict(list)  # entry -> [(doc_id, total)]
    for r in rows(db, "SELECT entry_number, document_id, value FROM doc_fields WHERE kind = 'expense_receipt' AND field = 'Total'"):
        val = _money(r["value"])
        if val is not None:
            receipts_by_entry[r["entry_number"]].append((r["document_id"], val))
    receipt_tol = float(params.get("claim_receipt_tolerance", 1.0))
    for entry, (claim_doc, claimed, pid, n_lines) in claim_totals.items():
        if entry in repaid_entries:
            continue
        recs = receipts_by_entry.get(entry, [])
        if recs and len(recs) >= max(1, n_lines):
            rec_sum = sum(v for _, v in recs)
            if claimed > rec_sum + receipt_tol:
                targets = set(entry_hyps.get(entry, ()))
                if pid and f"person:{pid}" in hyps:
                    targets.add(f"person:{pid}")
                summary = (
                    f"expense claim total {claimed:.2f} exceeds held receipts total {rec_sum:.2f} "
                    f"(overclaimed by {claimed - rec_sum:.2f} across {len(recs)} receipt(s))"
                )
                for h in sorted(targets):
                    facts.append({"h": h, "person": pid, "kind": "supporting", "source": "document", "level": 3,
                                  "summary": summary, "entry": entry, "document": claim_doc, "field": "claim_above_receipt"})

    return [{"h": f["h"], "person": f["person"], "kind": f["kind"], "source": f["source"], "level": f["level"],
             "summary": f["summary"], "entry": f["entry"], "document": f["document"], "field": f["field"]} for f in facts]


def _payloads(ready: list[dict], max_tx: int, max_docs: int) -> list[dict]:
    """One accusation per person: their ready findings merged (round-robin interleaved across findings so a
    multi-supplier culprit never starves the second supplier's transactions or documents), within API limits."""
    from itertools import zip_longest

    by_person: dict[str, list[dict]] = defaultdict(list)
    for f in ready:
        by_person[f["person_id"]].append(f)
    out = []
    for pid, fs in sorted(by_person.items()):
        fs = sorted(fs, key=lambda f: (-f["points"], f["hypothesis_id"]))
        if len(fs) == 1:
            tx = list(dict.fromkeys(fs[0]["transaction_ids"]))[:max_tx]
            docs = list(dict.fromkeys(fs[0]["document_ids"]))[:max_docs]
        else:
            # Interleave in 2-item chunks (keeps invoice+payment pairs adjacent while balancing across findings)
            tx_chunks = [[f["transaction_ids"][i : i + 2] for i in range(0, len(f["transaction_ids"]), 2)] for f in fs]
            interleaved_tx = [t for row in zip_longest(*tx_chunks, fillvalue=()) for chunk in row for t in chunk]
            tx = list(dict.fromkeys(interleaved_tx))[:max_tx]
            interleaved_docs = [d for row in zip_longest(*(f["document_ids"] for f in fs), fillvalue="") for d in row if d]
            docs = list(dict.fromkeys(interleaved_docs))[:max_docs]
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
                 "approver_with_control_breach": "approved the entries in breach of a control",
                 "requester": "requested the purchases", "acceptor": "accepted the goods",
                 "onboarded_supplier": "brought the supplier in",
                 "common_actor": "acted across several cases of the same scheme"}
    lines = [f"{person['name']} ({pid}), {person['title']}, {' and '.join(role_text.get(b, b) for b in basis) or 'role unclear'}"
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
