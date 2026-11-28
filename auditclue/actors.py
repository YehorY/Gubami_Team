"""Actor layer: one scheme run by one person shows up as many victim-side hypotheses (8 leavers kept on
payroll, 8 suppliers paid twice). Group them by the person who acted across them.

An actor group is (scheme, person) where the person holds a responsibility-capable role on at least
`min_hypotheses` hypotheses of that scheme:
- ledger roles from S1 (`[actors] ledger_roles`, e.g. approver) — never `preparer`: keying entries is the
  clerk trap, and grouping by it would surface exactly the people practice answers showed wrong;
- document roles from S6 (`[actors] doc_roles`, e.g. "Requested by", "Changed by", "Manager"), once
  documents are held.

Being on several cases is not enough: in a normal workflow every payroll change is touched by two or three
HR staff, so each of them "spans" half the cases (practice: 8 ghost cases, HR partners on 4, 4 and 3 of
them; only one was the culprit). A role is *distinctive* for a person only when they dominate it across the
scheme — computed from the data, per (scheme, role):
- document roles: coverage = cases where the person holds the role / cases whose held documents carry
  that role at all; distinctive if coverage >= `min_coverage` and the person's count >= `dominance` x the
  runner-up's (one person dominates, not a rota);
- ledger roles: lift = person's share of the role on the scheme's entries / their share on all entries;
  distinctive if lift >= `min_lift` and coverage >= `min_coverage` (the finance manager who approves
  everything is not distinctive for any one scheme).

Groups drive two things: S4 buys one entry per group instead of one per hypothesis (all groups), and S7
treats a person as a common actor only on a distinctive role they hold on that very case
(`[verify] actor_basis`).
"""

from collections import defaultdict

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.sql import quote, rows, table_exists

TABLE = "actor_groups"


def _in(values) -> str:
    return "(" + (", ".join(quote(v) for v in values) or "''") + ")"


def _arr(values) -> str:
    return "[" + ", ".join(quote(v) for v in values) + "]"


def build_actor_groups(db: chs.Session, cfg: CaseConfig) -> list[dict]:
    """(Re)build `actor_groups` from the current candidates and document roles; return its rows."""
    p = cfg.actors
    ledger_roles = [r for r in p.get("ledger_roles", ["approver"]) if r != "preparer"]
    doc_roles = p.get("doc_roles", [])
    least = int(p.get("min_hypotheses", 2))
    min_documented = int(p.get("min_documented", least))
    min_coverage = float(p.get("min_coverage", 0.6))
    dominance = float(p.get("dominance", 1.5))
    min_lift = float(p.get("min_lift", 2.0))

    hyp = {h["hypothesis_id"]: h for h in rows(
        db, "SELECT hypothesis_id, subject_type, subject_id, schemes, points, toFloat64(exposure) AS exposure FROM hypotheses")}
    links = rows(db, "SELECT c.person_id AS person_id, c.hypothesis_id AS hypothesis_id, r AS role, 'ledger' AS source "
                     f"FROM candidates AS c ARRAY JOIN c.roles AS r WHERE r IN {_in(ledger_roles)}")
    if doc_roles and table_exists(db, "doc_roles"):
        links += rows(db, "SELECT DISTINCT d.person_id AS person_id, he.hypothesis_id AS hypothesis_id, "
                          "concat('doc:', d.role) AS role, 'document' AS source FROM doc_roles AS d "
                          "INNER JOIN hypothesis_entries AS he ON he.entry_number = d.entry_number "
                          f"WHERE d.role IN {_in(doc_roles)} AND d.person_id != ''")

    # (scheme, role) -> person -> hypotheses; the subject is not their own actor
    by_role: dict[tuple, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    source_of: dict[str, str] = {}
    for l in links:
        h = hyp.get(l["hypothesis_id"])
        if not h or (h["subject_type"] == "person" and h["subject_id"] == l["person_id"]):
            continue
        source_of[l["role"]] = l["source"]
        for sch in h["schemes"]:
            by_role[(sch, l["role"])][l["person_id"]].add(l["hypothesis_id"])

    # ledger lift: the person's share of a role on the scheme's entries vs on all entries
    lift: dict[tuple, float] = {}
    if ledger_roles:
        base = {(r["person_id"], r["role"]): r["share"] for r in rows(
            db, "SELECT person_id, role, count() / sum(count()) OVER (PARTITION BY role) AS share FROM person_roles "
                f"WHERE role IN {_in(ledger_roles)} GROUP BY person_id, role")}
        for r in rows(db, "WITH se AS (SELECT DISTINCT sch, he.entry_number AS entry_number FROM hypothesis_entries AS he "
                          "INNER JOIN hypotheses AS h ON h.hypothesis_id = he.hypothesis_id ARRAY JOIN h.schemes AS sch) "
                          "SELECT se.sch AS sch, pr.person_id AS person_id, pr.role AS role, "
                          "count() / sum(count()) OVER (PARTITION BY se.sch, pr.role) AS share FROM se "
                          "INNER JOIN person_roles AS pr ON pr.entry_number = se.entry_number "
                          f"WHERE pr.role IN {_in(ledger_roles)} GROUP BY se.sch, pr.person_id, pr.role"):
            b = base.get((r["person_id"], r["role"]), 0.0)
            lift[(r["sch"], r["person_id"], r["role"])] = r["share"] / b if b else 0.0

    groups: dict[tuple, dict] = {}
    for (sch, role), people in by_role.items():
        documented = set().union(*people.values())        # cases where this role appears at all
        ranked = sorted(people.items(), key=lambda kv: -len(kv[1]))
        for pid, hs in ranked:
            runner_up = max((len(v) for q, v in ranked if q != pid), default=0)
            coverage = len(hs) / len(documented) if documented else 0.0
            if source_of[role] == "document":
                ok, why = len(documented) >= min_documented and coverage >= min_coverage and len(hs) >= dominance * runner_up, \
                    f"{role[4:]} on {len(hs)}/{len(documented)} documented cases (runner-up {runner_up})"
            else:
                lf = lift.get((sch, pid, role), 0.0)
                ok, why = coverage >= min_coverage and lf >= min_lift, \
                    f"{role} on {len(hs)}/{len(documented)} cases, {lf:.1f}x their usual share"
            g = groups.setdefault((sch, pid), {"hypotheses": set(), "roles": set(), "distinctive_roles": set(), "why": []})
            g["hypotheses"] |= hs
            g["roles"].add(role)
            if ok and len(hs) >= least:
                g["distinctive_roles"].add(role)
                g["why"].append(why)

    db.query(f"DROP TABLE IF EXISTS {TABLE}")
    db.query(f"CREATE TABLE {TABLE} (group_id String, person_id String, scheme LowCardinality(String), "
             "hypotheses Array(String), n_hypotheses UInt32, roles Array(String), distinctive_roles Array(String), "
             "distinctive UInt8, why String, points Int64, exposure Float64) ENGINE = MergeTree ORDER BY group_id")
    values = []
    for (sch, pid), g in sorted(groups.items()):
        if len(g["hypotheses"]) < least:
            continue
        hs = sorted(g["hypotheses"])
        values.append(
            f"({quote(sch + '|' + pid)}, {quote(pid)}, {quote(sch)}, {_arr(hs)}, {len(hs)}, {_arr(sorted(g['roles']))}, "
            f"{_arr(sorted(g['distinctive_roles']))}, {int(bool(g['distinctive_roles']))}, {quote('; '.join(g['why']))}, "
            f"{sum(int(hyp[h]['points']) for h in hs)}, {round(sum(hyp[h]['exposure'] for h in hs), 2)})")
    for i in range(0, len(values), 500):
        db.query(f"INSERT INTO {TABLE} VALUES " + ", ".join(values[i:i + 500]))
    return rows(db, "SELECT group_id, person_id, scheme, hypotheses, n_hypotheses, roles, distinctive_roles, distinctive, "
                    f"why, points, exposure FROM {TABLE} ORDER BY group_id")
