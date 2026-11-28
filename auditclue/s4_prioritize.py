"""S4 prioritize: rank hypotheses, then plan which entries to request (dry run).

Two ranking methods, chosen by `[prioritize] method`: "simple" (default; points x log exposure with a
link bonus and a declared-interest discount) or "topsis" (guarded TOPSIS over all six criteria).

Ranking criteria (all from S3): points, log exposure, linked hypotheses (entries shared with other
hypotheses), independent sources, distinct rules, and declared interest (a cost: likely a look-alike).

The request plan is coverage-first. Every accusation must cite a document of ours, and a PBC response
also carries the records of the people and companies involved, so one entry can serve several hypotheses.
Walking the ranking, each not-yet-covered hypothesis gets the entry that serves the most uncovered
hypotheses within the planning horizon (ties: more flags, then larger amount). Entries the team already
holds (the PBC log) cover hypotheses for free. Nothing is sent: S5 executes the plan.
"""

import math

import numpy as np
from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.config import Settings
from auditclue.pbc import PbcGateway
from auditclue.sql import quote, rows
from auditclue.topsis import TopsisResult, topsis

OUTPUT_TABLES = ("ranking", "request_plan")
CRITERIA = {  # name -> benefit (True) or cost (False)
    "points": True,
    "exposure": True,
    "linked": True,
    "sources": True,
    "rules": True,
    "declared": False,
}


def simple_score(matrix: np.ndarray, link_bonus: float, declared_factor: float) -> TopsisResult:
    """points x log(1 + exposure) x (1 + link_bonus x linked), x declared_factor for declared interests.

    Columns follow CRITERIA. Easy to explain: evidence strength times money, a bonus when one document
    can serve several hypotheses, and a discount for likely look-alikes. Scores are scaled to [0, 1].
    """
    points, log_exposure, linked, declared = matrix[:, 0], matrix[:, 1], matrix[:, 2], matrix[:, 5]
    raw = points * log_exposure * (1 + link_bonus * linked) * np.where(declared > 0, declared_factor, 1.0)
    if not np.isfinite(raw).all():
        raise ValueError("simple score produced non-finite values")
    span = raw.max() - raw.min()
    scores = np.ones_like(raw) if span == 0 else (raw - raw.min()) / span
    return TopsisResult(scores, ["points", "exposure", "linked", "declared"], [], "simple")


def _held_entries(dataset: str) -> set[str]:
    """Entries already bought, from the team's append-only PBC log. No network access."""
    gateway = PbcGateway(dataset, Settings(token="", gemini_keys=[]), unit_cap=0, dry_run=True)
    return {entry_id for line in gateway.log() for entry_id in line["entry_ids"]}


def prioritize(db: chs.Session, cfg: CaseConfig, dataset: str) -> dict:
    checks = CheckList("S4")
    summary: dict = {"status": "running", "tables": {}, "metrics": {}}
    params = cfg.prioritize
    weights = {name: float(params.get("weights", {}).get(name, 1.0)) for name in CRITERIA}
    plan_size = int(params.get("plan_size", 15))
    horizon = int(params.get("horizon", 3 * plan_size))

    hyps = rows(
        db,
        "SELECT hypothesis_id, subject_name, points, toFloat64(exposure) AS exposure, linked, length(sources) AS sources, "
        "length(rules) AS rules, toUInt8(length(declared_by) > 0) AS declared FROM hypotheses ORDER BY hypothesis_id",
    )
    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE ranking (hypothesis_id String, rank UInt32, score Float64, method LowCardinality(String)) "
        "ENGINE = MergeTree ORDER BY rank"
    )
    db.query(
        "CREATE TABLE request_plan (step UInt32, entry_number String, units UInt8, cached UInt8, "
        "top_hypothesis String, hypotheses_served Array(String), reason String) ENGINE = MergeTree ORDER BY step"
    )
    if not hyps:
        checks.warn("hypotheses_present", False, "no hypotheses to rank")
        summary.update(checks=checks.as_json(), status="ok", tables={t: 0 for t in OUTPUT_TABLES})
        return summary

    matrix = np.array(
        [[h["points"], math.log1p(max(h["exposure"], 0.0)), h["linked"], h["sources"], h["rules"], h["declared"]] for h in hyps],
        dtype=float,
    )
    fallback = matrix[:, 0] * matrix[:, 1]  # points x log exposure
    method = str(params.get("method", "simple"))
    if method == "simple":
        result = simple_score(matrix, float(params.get("link_bonus", 0.25)), float(params.get("declared_factor", 0.5)))
    elif method == "topsis":
        result = topsis(matrix, list(CRITERIA), weights, CRITERIA, fallback)
    else:
        raise ValueError(f"unknown prioritize.method {method!r}; expected 'simple' or 'topsis'")
    # Deterministic order: score, then points, then exposure, then id.
    order = sorted(range(len(hyps)), key=lambda i: (-result.scores[i], -hyps[i]["points"], -hyps[i]["exposure"], hyps[i]["hypothesis_id"]))
    ranked = [(rank + 1, hyps[i]["hypothesis_id"], float(result.scores[i])) for rank, i in enumerate(order)]
    db.query(
        "INSERT INTO ranking VALUES "
        + ", ".join(f"({quote(h)}, {rank}, {score!r}, {quote(result.method)})" for rank, h, score in ranked)
    )

    plan = _plan(db, [h for _, h, _ in ranked[:horizon]], _held_entries(dataset), plan_size)
    if plan:
        db.query(
            "INSERT INTO request_plan VALUES "
            + ", ".join(
                f"({p['step']}, {quote(p['entry_number'])}, {p['units']}, {p['cached']}, {quote(p['top_hypothesis'])}, "
                f"[{', '.join(quote(x) for x in p['served'])}], {quote(p['reason'])})"
                for p in plan
            )
        )

    units = sum(p["units"] for p in plan)
    entries = [p["entry_number"] for p in plan]
    checks.error("plan_entries_unique", len(entries) == len(set(entries)), "an entry is planned twice")
    checks.error("plan_within_size", units <= plan_size, f"{units} units planned, size {plan_size}")
    covered = {h for p in plan for h in p["served"]}
    top = [h for _, h, _ in ranked[:horizon]]
    summary["tables"] = {"ranking": len(ranked), "request_plan": len(plan)}
    summary["metrics"] = {
        "method": result.method,
        "criteria_used": result.used,
        "criteria_dropped": result.dropped,
        "weights": weights,
        "plan_units": units,
        "plan_cached_entries": sum(p["cached"] for p in plan),
        "horizon": horizon,
        "horizon_hypotheses_covered": len(covered & set(top)),
        "top_ranked": rows(
            db,
            "SELECT r.rank AS rank, r.score AS score, h.hypothesis_id AS hypothesis_id, h.subject_name AS subject_name, "
            "h.points AS points, h.rules AS rules, toFloat64(h.exposure) AS exposure, h.linked AS linked, h.declared_by AS declared_by "
            "FROM ranking AS r INNER JOIN hypotheses AS h ON h.hypothesis_id = r.hypothesis_id ORDER BY r.rank LIMIT 20",
        ),
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary


def _plan(db: chs.Session, top: list[str], held: set[str], plan_size: int) -> list[dict]:
    if not top:
        return []
    ids = "(" + ", ".join(quote(h) for h in top) + ")"
    membership = rows(
        db,
        "SELECT he.entry_number AS entry_number, groupArray(he.hypothesis_id) AS hyps, any(f.n) AS flags, toFloat64(any(e.amount)) AS amount "
        f"FROM hypothesis_entries AS he INNER JOIN entries AS e ON e.entry_number = he.entry_number "
        "LEFT ANY JOIN (SELECT entry_number, count() AS n FROM flags GROUP BY entry_number) AS f ON f.entry_number = he.entry_number "
        f"WHERE he.hypothesis_id IN {ids} GROUP BY he.entry_number",
    )
    by_hyp: dict[str, list[dict]] = {}
    for m in membership:
        m["hyps"] = set(m["hyps"])
        for h in m["hyps"]:
            by_hyp.setdefault(h, []).append(m)

    covered: set[str] = set()
    plan: list[dict] = []
    for m in sorted(membership, key=lambda m: m["entry_number"]):  # free coverage first
        if m["entry_number"] in held and not m["hyps"] <= covered:
            plan.append(_step(len(plan) + 1, m, sorted(m["hyps"] - covered), 0, "already held (PBC log): free"))
            covered |= m["hyps"]
    units = 0
    for h in top:
        if h in covered or units >= plan_size:
            continue
        options = [m for m in by_hyp.get(h, []) if m["entry_number"] not in held]
        if not options:
            continue
        best = max(options, key=lambda m: (len(m["hyps"] - covered), m["flags"] or 0, m["amount"], m["entry_number"]))
        served = sorted(best["hyps"] - covered)
        plan.append(_step(len(plan) + 1, best, served, 1,
                          f"top uncovered hypothesis {h}; serves {len(served)} open hypotheses; {best['flags']} flags; amount {best['amount']:.2f}"))
        plan[-1]["top_hypothesis"] = h
        covered |= best["hyps"]
        units += 1
    return plan


def _step(step: int, m: dict, served: list[str], units: int, reason: str) -> dict:
    return {
        "step": step,
        "entry_number": m["entry_number"],
        "units": units,
        "cached": int(units == 0),
        "top_hypothesis": served[0] if served else "",
        "served": served,
        "reason": reason,
    }
