"""S4 prioritize: sort hypotheses into tiers, rank the grey zone, apply dynamic reliability, and plan entries.

Multi-criteria ranking belongs to the grey zone only; obvious cases and known look-alikes are decided by rule:

    obvious   an intent pattern (level-3 rule) or a level-3 document fact, and no counter-evidence:
              buy first, one entry each, no ranking needed
    actor     groups of hypotheses of one scheme around one person who acted across them (actors.py):
              one entry per group instead of one per hypothesis
    grey      control violations (level 2) without intent or documents: ranked strictly inside the grey
              zone by `[prioritize] method` ("hybrid_topsis_wpm" by default, or "fixed_topsis", "wpm",
              "vikor", "wsm", "simple", "topsis"), multiplied by dynamic reliability (`EV = reliability x U_MCDA`)
    noise     level-1 oddities only: not planned
    excluded  declared interest, counter-evidence (delegation, household) or only clerks involved: not planned

Grey-zone orthogonal criteria (tier leakage and collinear duplicates removed):
    points    capped rule evidence strength
    exposure  log1p(exposure) materiality
    linked    log1p(linked) multi-hypothesis leverage
    density   log1p(flags) repeat / volume signal

Dynamic reliability (Step 2): updated from held document evidence across rounds (scheme yield via Beta
smoothing + per-hypothesis dampening for dry leads / boost for level-2 partial document confirmations).
Multiplied outside MCDA so high exposure or links can never compensate for low reliability.

The plan is coverage-first over units (obvious hypotheses, actor groups, grey hypotheses above stop_floor):
free entries already in the PBC log first, then for each unit in tier order the entry that serves the most
uncovered units. Nothing is sent: S5 executes the plan.
"""

import math
from collections import defaultdict

import numpy as np
from chdb import session as chs

from auditclue.actors import build_actor_groups
from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.config import Settings
from auditclue.feedback import by_person, load as load_feedback
from auditclue.pbc import PbcGateway
from auditclue.s7_verify import CONTRADICTION_FIELDS
from auditclue.sql import quote, rows, table_exists
from auditclue.topsis import MCDA_METHODS, TopsisResult, fit_reference_bounds

OUTPUT_TABLES = ("ranking", "request_plan", "actor_groups")
TIER_ORDER = {"obvious": 0, "actor": 1, "grey": 2, "noise": 3, "excluded": 4}
# Orthogonal grey-zone criteria (benefit = True for all; declared is a tier filter, sources/rules duplicate points)
GREY_CRITERIA = {
    "points": True,
    "exposure": True,
    "linked": True,
    "density": True,
}
# Legacy 6-criterion set kept for `method = "topsis"` / `method = "simple"` backwards compatibility
CRITERIA = {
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


def _tiers(db: chs.Session, hyps: list[dict]) -> dict[str, str]:
    """Tier per hypothesis from S3 (and from S7 evidence when an earlier round left it)."""
    keyed = {r["hypothesis_id"] for r in rows(db, "SELECT hypothesis_id FROM candidates GROUP BY hypothesis_id HAVING min(keyed_only) = 1")}
    counter, doc3 = set(), set()
    if table_exists(db, "evidence"):
        counter = {r["hypothesis_id"] for r in rows(db, "SELECT DISTINCT hypothesis_id FROM evidence WHERE kind = 'counter'")}
        doc3 = {r["hypothesis_id"] for r in rows(db, "SELECT DISTINCT hypothesis_id FROM evidence WHERE kind = 'supporting' "
                                                      "AND source = 'document' AND level >= 3")}
    tiers = {}
    for h in hyps:
        hid = h["hypothesis_id"]
        if h["declared"] or hid in keyed or hid in counter:
            tiers[hid] = "excluded"
        elif h["l3_rules"] > 0 or hid in doc3:
            tiers[hid] = "obvious"
        elif h["l2_rules"] > 0:
            tiers[hid] = "grey"
        else:
            tiers[hid] = "noise"
    return tiers


def _lifecycle_states(
    db: chs.Session,
    hyps: list[dict],
    held: set[str],
    tiers: dict[str, str],
    params: dict,
) -> tuple[dict[str, str], dict[str, int]]:
    """Monotonic anti-cascade lifecycle state per hypothesis and held-entry count per subject.

    Prevents recursive / snowball re-buying on the same subject:
      READY      already has a READY_FOR_REVIEW or ALREADY_FOUND finding in S7 -> never buy more
      CLEARED    excluded tier or counter-evidence / SHOWN_WRONG -> never buy more
      EXHAUSTED  subject already reached its hard held-entry cap (`max_entries_per_subject` normally,
                 or `max_entries_per_subject_gap` only when the hypothesis has an actionable gap:
                 a level-2 partial document confirmation or an unavailable-document gap) -> frozen
      COVERED    at least one entry of this hypothesis/subject is held and no actionable gap warrants a 2nd buy
      GAP_OPEN   1 entry held, actionable gap present, and still below `max_entries_per_subject_gap`
      OPEN       no entry held for this subject yet -> eligible for first-pass acquisition
    """
    max_per_subject = int(params.get("max_entries_per_subject", 1))
    max_with_gap = max(max_per_subject, int(params.get("max_entries_per_subject_gap", 2)))

    held_by_hyp: dict[str, set[str]] = defaultdict(set)
    held_by_subject: dict[str, set[str]] = defaultdict(set)
    if held:
        held_list = "(" + ", ".join(quote(e) for e in sorted(held)) + ")"
        hyp_to_subj = {h["hypothesis_id"]: f"{h['subject_type']}:{h['subject_id']}" for h in hyps}
        for r in rows(db, f"SELECT hypothesis_id, entry_number FROM hypothesis_entries WHERE entry_number IN {held_list}"):
            hid, en = r["hypothesis_id"], r["entry_number"]
            held_by_hyp[hid].add(en)
            if hid in hyp_to_subj:
                held_by_subject[hyp_to_subj[hid]].add(en)

    ready_hyps: set[str] = set()
    strong_hyps: set[str] = set()
    if table_exists(db, "findings"):
        # Note: SHOWN_WRONG is person-specific in S7 and does NOT freeze the whole hypothesis as CLEARED,
        # because a different person on the same hypothesis may still be the real culprit.
        for r in rows(db, "SELECT DISTINCT hypothesis_id, state FROM findings WHERE state IN ('READY_FOR_REVIEW', 'ALREADY_FOUND', 'STRONG_CANDIDATE')"):
            if r["state"] in ("READY_FOR_REVIEW", "ALREADY_FOUND"):
                ready_hyps.add(r["hypothesis_id"])
            else:
                strong_hyps.add(r["hypothesis_id"])

    doc_contradiction: set[str] = set()
    gap_hyps: set[str] = set()
    if table_exists(db, "evidence"):
        cfields = "(" + ", ".join(quote(f) for f in sorted(CONTRADICTION_FIELDS)) + ")"
        for r in rows(db, f"SELECT DISTINCT hypothesis_id, kind FROM evidence WHERE kind = 'gap' "
                          f"OR (kind = 'supporting' AND source = 'document' AND (level >= 3 OR field IN {cfields}))"):
            if r["kind"] == "gap":
                gap_hyps.add(r["hypothesis_id"])
            else:
                doc_contradiction.add(r["hypothesis_id"])

    states: dict[str, str] = {}
    subject_counts: dict[str, int] = {}
    for h in hyps:
        hid = h["hypothesis_id"]
        subj = f"{h['subject_type']}:{h['subject_id']}"
        n_subj = len(held_by_subject.get(subj, set()))
        subject_counts[hid] = n_subj
        if hid in ready_hyps:
            states[hid] = "READY"
        elif tiers[hid] == "excluded":
            states[hid] = "CLEARED"
        elif n_subj == 0:
            states[hid] = "OPEN"
        else:
            # Actionable gap: STRONG_CANDIDATE, real document contradiction needing follow-up, or unavailable doc gap
            has_gap = (hid in strong_hyps) or (hid in doc_contradiction) or (hid in gap_hyps)
            if has_gap and n_subj < max_with_gap:
                states[hid] = "GAP_OPEN"
            else:
                states[hid] = "EXHAUSTED"
    return states, subject_counts


def _dynamic_reliability(
    db: chs.Session,
    hyps: list[dict],
    held: set[str],
    params: dict,
) -> tuple[dict[str, float], dict[str, dict]]:
    """Compute per-hypothesis dynamic reliability multiplier from held documents & S7 evidence (Step 2).

    - Before any documents are read (or when `dynamic_reliability = false`), every hypothesis gets 1.0.
    - For each scheme with inspected hypotheses (at least one held entry):
      Beta-smoothed yield = (prior + confirmed) / (2 * prior + inspected), mapped relative to prior 0.5
      so a scheme yielding document confirmations rises (up to `max_reliability`) and a scheme yielding
      dry/cleared leads drops (down to `min_reliability`).
    - Per-hypothesis adjustment:
      * already has held document(s) with level-2 supporting doc fact -> boost (`partial_boost`, e.g. 1.25)
      * already has held document(s) with zero supporting doc facts and no gap -> dampen (`dry_factor`, e.g. 0.5)
    """
    if not params.get("dynamic_reliability", True) or not held or not table_exists(db, "evidence"):
        return {h["hypothesis_id"]: 1.0 for h in hyps}, {}

    prior = float(params.get("reliability_prior", 2.0))
    r_min = float(params.get("min_reliability", 0.35))
    r_max = float(params.get("max_reliability", 1.35))
    dry_factor = float(params.get("dry_lead_factor", 0.5))
    partial_boost = float(params.get("partial_confirm_boost", 1.25))

    # Which hypotheses have at least one held entry
    held_list = "(" + (", ".join(quote(e) for e in sorted(held)) or "''") + ")"
    inspected_hyps = {r["hypothesis_id"] for r in rows(
        db, f"SELECT DISTINCT hypothesis_id FROM hypothesis_entries WHERE entry_number IN {held_list}")}
    if not inspected_hyps:
        return {h["hypothesis_id"]: 1.0 for h in hyps}, {}

    # Only real documentary contradictions (or level 3+ doc evidence) count as confirmations — never routine workflow roles!
    cfields = "(" + ", ".join(quote(f) for f in sorted(CONTRADICTION_FIELDS)) + ")"
    confirmed_hyps: set[str] = set()
    has_counter: set[str] = set()
    has_gap: set[str] = set()
    for r in rows(db, f"SELECT DISTINCT hypothesis_id, kind FROM evidence WHERE kind IN ('counter', 'gap') "
                      f"OR (kind = 'supporting' AND source = 'document' AND (level >= 3 OR field IN {cfields}))"):
        hid = r["hypothesis_id"]
        if r["kind"] == "counter":
            has_counter.add(hid)
        elif r["kind"] == "gap":
            has_gap.add(hid)
        else:
            confirmed_hyps.add(hid)

    # Scheme-level empirical reliability from inspected hypotheses
    scheme_inspected: dict[str, int] = defaultdict(int)
    scheme_confirmed: dict[str, int] = defaultdict(int)
    for h in hyps:
        hid = h["hypothesis_id"]
        if hid not in inspected_hyps:
            continue
        confirmed = hid in confirmed_hyps and hid not in has_counter
        for sch in h["schemes"]:
            scheme_inspected[sch] += 1
            if confirmed:
                scheme_confirmed[sch] += 1

    scheme_rel: dict[str, float] = {}
    scheme_stats: dict[str, dict] = {}
    for sch, n in scheme_inspected.items():
        k = scheme_confirmed[sch]
        # Empirical rate in (0, 1); prior 0.5 maps to multiplier 1.0
        rate = (prior + k) / (2.0 * prior + n)
        mult = max(r_min, min(r_max, 2.0 * rate))
        scheme_rel[sch] = round(mult, 4)
        scheme_stats[sch] = {"inspected": n, "confirmed": k, "multiplier": scheme_rel[sch]}

    rel: dict[str, float] = {}
    for h in hyps:
        hid = h["hypothesis_id"]
        mults = [scheme_rel[s] for s in h["schemes"] if s in scheme_rel]
        base = sum(mults) / len(mults) if mults else 1.0
        if hid in inspected_hyps:
            if hid in confirmed_hyps and hid not in has_counter:
                base *= partial_boost
            elif hid not in confirmed_hyps and hid not in has_gap:
                base *= dry_factor
        rel[hid] = round(max(r_min, min(r_max, base)), 4)
    return rel, scheme_stats


def _score_hypotheses(
    hyps: list[dict],
    tiers: dict[str, str],
    reliability: dict[str, float],
    params: dict,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> tuple[dict[str, float], TopsisResult, tuple[np.ndarray, np.ndarray] | None]:
    """Score hypotheses. Fixed-reference MCDA runs strictly on the grey zone; simple/legacy topsis keep full compatibility."""
    method = str(params.get("method", "hybrid_topsis_wpm"))
    cfg_weights = params.get("weights", {})
    r_max = max(1.0, float(params.get("max_reliability", 1.35)))

    if method in ("simple", "topsis"):
        weights = {name: float(cfg_weights.get(name, 1.0)) for name in CRITERIA}
        matrix = np.array(
            [[h["points"], math.log1p(max(h["exposure"], 0.0)), h["linked"], h["sources"], h["rules"], h["declared"]] for h in hyps],
            dtype=float,
        )
        fallback = matrix[:, 0] * matrix[:, 1]
        if method == "simple":
            result = simple_score(matrix, float(params.get("link_bonus", 0.25)), float(params.get("declared_factor", 0.5)))
        else:
            result = MCDA_METHODS["topsis"](matrix, list(CRITERIA), weights, CRITERIA, fallback)
        scores = {h["hypothesis_id"]: float(min(1.0, max(0.0, result.scores[i] * (reliability[h["hypothesis_id"]] / r_max))))
                  for i, h in enumerate(hyps)}
        return scores, result, None

    if method not in MCDA_METHODS:
        raise ValueError(f"unknown prioritize.method {method!r}; expected one of {['simple', *MCDA_METHODS]}")

    # Strictly isolate MCDA to grey-zone hypotheses over orthogonal features
    default_w = {"points": 1.5, "exposure": 1.0, "linked": 0.8, "density": 0.9}
    weights = {name: float(cfg_weights.get(name, default_w[name])) for name in GREY_CRITERIA}
    grey_hyps = [h for h in hyps if tiers[h["hypothesis_id"]] == "grey"]
    names = list(GREY_CRITERIA)

    if not grey_hyps:
        # No grey hypotheses: deterministic tie-break score for non-grey tiers
        scores = {h["hypothesis_id"]: 1.0 if tiers[h["hypothesis_id"]] == "obvious" else 0.0 for h in hyps}
        return scores, TopsisResult(np.zeros(0), names, [], method), bounds

    g_matrix = np.array(
        [[h["points"], math.log1p(max(h["exposure"], 0.0)), math.log1p(h["linked"]), math.log1p(h["flags"])] for h in grey_hyps],
        dtype=float,
    )
    if bounds is None:
        # Always anchor discrete L2 points to [3.0, max(6.0, max_pts)] so the criterion never collapses when
        # all round-1 grey hypotheses start with 3 points and remains active across later rounds
        domain = {"points": (3.0, max(6.0, float(g_matrix[:, 0].max())))}
        bounds = fit_reference_bounds(g_matrix, names, domain_bounds=domain)
    fallback = g_matrix[:, 0] * g_matrix[:, 1]
    result = MCDA_METHODS[method](g_matrix, names, weights, GREY_CRITERIA, fallback, bounds=bounds)

    # Apply dynamic reliability outside MCDA core (EV = (reliability / r_max) * U_MCDA), preserving [0, 1] without saturation
    scores: dict[str, float] = {}
    for i, h in enumerate(grey_hyps):
        hid = h["hypothesis_id"]
        scores[hid] = float(min(1.0, max(0.0, result.scores[i] * (reliability[hid] / r_max))))
    # Non-grey tiers are ordered by TIER_ORDER first; give clean deterministic scores in [0, 1]
    max_exp = max((math.log1p(max(h["exposure"], 0.0)) for h in hyps), default=1.0) or 1.0
    for h in hyps:
        hid = h["hypothesis_id"]
        if hid in scores:
            continue
        t = tiers[hid]
        if t == "obvious":
            scores[hid] = round(min(1.0, 0.8 + 0.2 * math.log1p(max(h["exposure"], 0.0)) / max_exp), 6)
        elif t == "noise":
            scores[hid] = round(0.2 * math.log1p(max(h["exposure"], 0.0)) / max_exp, 6)
        else:  # excluded
            scores[hid] = 0.0
    return scores, result, bounds


def prioritize(
    db: chs.Session,
    cfg: CaseConfig,
    dataset: str,
    *,
    plan_size_override: int | None = None,
    reference_bounds: tuple[np.ndarray, np.ndarray] | None = None,
    allowed_entries: set[str] | None = None,
) -> dict:
    checks = CheckList("S4")
    summary: dict = {"status": "running", "tables": {}, "metrics": {}}
    params = cfg.prioritize
    plan_size = int(plan_size_override if plan_size_override is not None else params.get("plan_size", 15))
    horizon = int(params.get("horizon", 3 * plan_size))
    stop_floor = float(params.get("stop_floor", 0.0))

    hyps = rows(
        db,
        "SELECT hypothesis_id, subject_type, subject_id, subject_name, points, toFloat64(exposure) AS exposure, linked, "
        "length(sources) AS sources, length(rules) AS rules, flags, toUInt8(length(declared_by) > 0) AS declared, "
        "l2_rules, l3_rules, schemes FROM hypotheses ORDER BY hypothesis_id",
    )
    for table in ("ranking", "request_plan"):
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE ranking (hypothesis_id String, rank UInt32, score Float64, reliability Float64, "
        "lifecycle LowCardinality(String), method LowCardinality(String), tier LowCardinality(String)) "
        "ENGINE = MergeTree ORDER BY rank"
    )
    db.query(
        "CREATE TABLE request_plan (step UInt32, entry_number String, units UInt8, cached UInt8, unit String, "
        "tier LowCardinality(String), hypotheses_served Array(String), groups_served Array(String), reason String) "
        "ENGINE = MergeTree ORDER BY step"
    )
    groups = build_actor_groups(db, cfg)
    if not hyps:
        checks.warn("hypotheses_present", False, "no hypotheses to rank")
        summary.update(checks=checks.as_json(), status="ok", tables={t: 0 for t in OUTPUT_TABLES})
        return summary

    held = _held_entries(dataset)
    tiers = _tiers(db, hyps)
    lifecycle, subject_held = _lifecycle_states(db, hyps, held, tiers, params)
    reliability, scheme_stats = _dynamic_reliability(db, hyps, held, params)
    score, result, used_bounds = _score_hypotheses(hyps, tiers, reliability, params, bounds=reference_bounds)
    info = {h["hypothesis_id"]: h for h in hyps}
    # Tier first, then EV score; deterministic tie-breaks.
    order = sorted(info, key=lambda h: (TIER_ORDER[tiers[h]], -score[h], -info[h]["points"], -info[h]["exposure"], h))
    db.query("INSERT INTO ranking VALUES " + ", ".join(
        f"({quote(h)}, {rank + 1}, {score[h]!r}, {reliability[h]!r}, {quote(lifecycle[h])}, "
        f"{quote(result.method)}, {quote(tiers[h])})"
        for rank, h in enumerate(order)))

    # Anti-cascade unit selection:
    # - only OPEN or GAP_OPEN hypotheses are eligible for new paid requests (READY / CLEARED / EXHAUSTED are frozen)
    # - actor groups get 1 entry normally, or up to `max_entries_per_actor_group_confirmed` (default 2) ONLY if the
    #   first bought document already named that person in a `doc:` role of the group (resolves the 1-entry vs
    #   2-documented-cases conflict without uncontrolled snowballing)
    max_per_actor = int(params.get("max_entries_per_actor_group", 1))
    min_doc_threshold = int(cfg.actors.get("min_documented", cfg.actors.get("min_hypotheses", 2)))
    max_per_actor_confirmed = max(
        max_per_actor,
        int(params.get("max_entries_per_actor_group_confirmed", min_doc_threshold)),
        min_doc_threshold,
    )
    eligible = {"OPEN", "GAP_OPEN"}
    persons = {p["person_id"]: p for p in rows(db, "SELECT person_id, name, employee_no FROM persons")}
    answered = set(by_person(load_feedback(dataset), persons)) if params.get("skip_answered_actors", True) else set()
    live_groups = []
    for g in groups:
        if g["person_id"] in answered:
            continue
        if not any(tiers.get(h) in ("obvious", "grey") and lifecycle.get(h) in eligible for h in g["hypotheses"]):
            continue
        held_on_group = sum(subject_held.get(h, 0) for h in g["hypotheses"])
        has_doc_role = any(r.startswith("doc:") for r in g["roles"])
        cap_for_group = max_per_actor_confirmed if has_doc_role else max_per_actor
        if held_on_group < cap_for_group:
            live_groups.append(g)
    live_groups.sort(key=lambda g: (-g["n_hypotheses"], -sum(score.get(h, 0.0) for h in g["hypotheses"]), g["group_id"]))
    # GAP_OPEN cases (partial L2 confirmation needing 1 follow-up) come right after obvious, before fresh grey cases
    gap_open = [h for h in order if lifecycle[h] == "GAP_OPEN" and tiers[h] in ("obvious", "grey")]
    obvious = [h for h in order if tiers[h] == "obvious" and lifecycle[h] == "OPEN"]
    grey = [h for h in order if tiers[h] == "grey" and lifecycle[h] == "OPEN" and score[h] >= stop_floor][:horizon]
    units = (
        [("obvious", h, [h]) for h in obvious]
        + [("gap", h, [h]) for h in gap_open]
        + [("actor", g["group_id"], [h for h in g["hypotheses"] if lifecycle.get(h) in eligible]) for g in live_groups]
        + [("grey", h, [h]) for h in grey]
    )
    # Also pass already-held hypotheses so free cache coverage is still reflected in request_plan step 1..k
    held_units = [("held", h, [h]) for h in order if subject_held.get(h, 0) > 0 and tiers[h] in ("obvious", "grey")]
    # Depth-1 profile follow-up (anti-cascade: at most 1 payroll/expense entry per active candidate missing a personnel_file).
    # Unlocks former payroll accounts (`bank_change_history`) and home addresses (`personnel_file`) for suspects named on
    # held vendor/wire documents without snowballing.
    profile_steps = _profile_followups(db, held, params, info, allowed_entries=allowed_entries)
    plan = _plan(db, units, held_units, held, plan_size, info, profile_steps=profile_steps, allowed_entries=allowed_entries)
    if plan:
        db.query("INSERT INTO request_plan VALUES " + ", ".join(
            f"({p['step']}, {quote(p['entry_number'])}, {p['units']}, {p['cached']}, {quote(p['unit'])}, {quote(p['tier'])}, "
            f"[{', '.join(quote(x) for x in p['hypotheses'])}], [{', '.join(quote(x) for x in p['groups'])}], {quote(p['reason'])})"
            for p in plan))

    spent = sum(p["units"] for p in plan)
    entries = [p["entry_number"] for p in plan]
    checks.error("plan_entries_unique", len(entries) == len(set(entries)), "an entry is planned twice")
    checks.error("plan_within_size", spent <= plan_size, f"{spent} units planned, size {plan_size}")
    covered_units = {u for p in plan for u in p["covered_units"]}
    tier_counts: dict[str, int] = {}
    for t in tiers.values():
        tier_counts[t] = tier_counts.get(t, 0) + 1
    lifecycle_counts: dict[str, int] = {}
    for st in lifecycle.values():
        lifecycle_counts[st] = lifecycle_counts.get(st, 0) + 1
    summary["tables"] = {"ranking": len(order), "request_plan": len(plan), "actor_groups": len(groups)}
    summary["metrics"] = {
        "method": result.method,
        "criteria_used": result.used,
        "criteria_dropped": result.dropped,
        "stop_floor": stop_floor,
        "reference_bounds": ([round(float(x), 4) for x in used_bounds[0]], [round(float(x), 4) for x in used_bounds[1]])
        if used_bounds is not None else None,
        "reliability_by_scheme": scheme_stats,
        "tiers": tier_counts,
        "lifecycle": lifecycle_counts,
        "actor_groups": len(groups),
        "actor_groups_planned_for": len(live_groups),
        "top_actor_groups": [{k: g[k] for k in ("group_id", "n_hypotheses", "roles", "points")} for g in live_groups[:10]],
        "plan_units": spent,
        "plan_cached_entries": sum(p["cached"] for p in plan),
        "plan_by_tier": {t: sum(1 for p in plan if p["tier"] == t and p["units"]) for t in ("profile", "obvious", "gap", "actor", "grey")},
        "units_total": len(units),
        "units_covered": len(covered_units),
        "horizon": horizon,
        "top_ranked": rows(
            db,
            "SELECT r.rank AS rank, r.tier AS tier, r.score AS score, r.reliability AS reliability, "
            "h.hypothesis_id AS hypothesis_id, h.subject_name AS subject_name, "
            "h.points AS points, h.rules AS rules, toFloat64(h.exposure) AS exposure, h.linked AS linked, h.declared_by AS declared_by "
            "FROM ranking AS r INNER JOIN hypotheses AS h ON h.hypothesis_id = r.hypothesis_id ORDER BY r.rank LIMIT 20",
        ),
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    summary["status"] = "ok"
    return summary


def _entry_key(m: dict, covered: set[str], primary_schemes: set[str]) -> tuple:
    """Scheme-aware entry ranking inside a unit (higher tuple wins).

    - Always maximizes newly covered open units first (coverage-first efficiency).
    - Then adapts tie-breaks to the scheme:
      * period_end_sales: prefer the December sales invoice over the January credit note;
      * ghost_payroll / duplicate_payments: prefer the later posting date (where bank redirect / override
        or post-termination pay happens);
      * default: more flags, larger amount, deterministic entry_number.
    """
    open_covered = len(m["units"] - covered)
    flags = m["flags"] or 0
    amount = m["amount"]
    d = m.get("posting_date", "")
    pat = m.get("pattern_id", "")
    if "period_end_sales" in primary_schemes:
        is_sale = int("credit" not in pat)
        return (open_covered, is_sale, flags, amount, d, m["entry_number"])
    if primary_schemes & {"ghost_payroll", "duplicate_payments"}:
        return (open_covered, flags, d, amount, m["entry_number"])
    return (open_covered, flags, amount, m["entry_number"])


PROFILE_TRIGGER_ROLES = (
    "Account entered on that payment by",
    "Beneficiary account keyed manually by",
    "Approval recorded by",
    "Supplier onboarded by",
    "Changed by",
    "Requested by",
    "Accepted by",
)


def _profile_followups(
    db: chs.Session,
    held: set[str],
    params: dict,
    info: dict[str, dict],
    *,
    allowed_entries: set[str] | None = None,
) -> list[dict]:
    """Depth-1 personnel_file follow-up: for staff named in active arrangement roles on held documents of
    non-excluded hypotheses who do not yet have a held `personnel_file`, suggest 1 unheld Payroll entry."""
    if not params.get("profile_followups", True) or not table_exists(db, "doc_roles") or not table_exists(db, "documents"):
        return []
    # Staff who already have a personnel_file or bank_change_history held
    have_profile = {r["person_id"] for r in rows(
        db, "SELECT DISTINCT value AS person_id FROM doc_fields WHERE kind IN ('personnel_file', 'bank_change_history') "
            "AND section = '' AND field = 'Person ID' AND value != ''")} if table_exists(db, "doc_fields") else set()
    # Active candidates on held documents of flagged hypotheses (depth-1: only from counterparty/flagged docs, never from personnel_file itself)
    role_in = "(" + ", ".join(quote(r) for r in PROFILE_TRIGGER_ROLES) + ")"
    cands = rows(
        db,
        "SELECT d.person_id AS person_id, groupUniqArray(he.hypothesis_id) AS hyps, count() AS touches "
        "FROM doc_roles AS d INNER JOIN hypothesis_entries AS he ON he.entry_number = d.entry_number "
        f"WHERE d.role IN {role_in} AND d.kind NOT IN ('personnel_file', 'bank_change_history') AND d.person_id != '' "
        "GROUP BY d.person_id ORDER BY touches DESC, d.person_id",
    )
    if not cands:
        return []
    # Map person_id -> one unheld Payroll entry (gives personnel_file + bank_change_history in 1 unit)
    pids = [c["person_id"] for c in cands if c["person_id"] not in have_profile]
    if not pids:
        return []
    pid_in = "(" + ", ".join(quote(p) for p in pids) + ")"
    allowed_sql = ""
    if allowed_entries is not None:
        allowed_sql = " AND e.entry_number IN (" + (", ".join(quote(e) for e in sorted(allowed_entries)) or "''") + ")"
    payroll = {}
    for r in rows(
        db,
        "SELECT pr.person_id AS person_id, "
        "argMax(e.entry_number, (toUInt8(e.source = 'Payroll'), e.posting_date)) AS entry_number, "
        "max(toFloat64(e.amount)) AS amount FROM person_roles AS pr "
        "INNER JOIN entries AS e ON e.entry_number = pr.entry_number "
        f"WHERE pr.role = 'beneficiary' AND e.source IN ('Payroll', 'Expense Claims') AND pr.person_id IN {pid_in}{allowed_sql} "
        "GROUP BY pr.person_id",
    ):
        if r["entry_number"] not in held:
            payroll[r["person_id"]] = (r["entry_number"], r["amount"])
    max_profiles = int(params.get("max_profile_followups_per_plan", 3))
    out = []
    for c in cands:
        pid = c["person_id"]
        if pid in have_profile or pid not in payroll:
            continue
        en, amt = payroll[pid]
        out.append({
            "entry_number": en,
            "person_id": pid,
            "hyps": sorted(c["hyps"]),
            "amount": amt,
            "touches": int(c["touches"]),
        })
        if len(out) >= max_profiles:
            break
    return out


def _plan(
    db: chs.Session,
    units: list[tuple[str, str, list[str]]],
    held_units: list[tuple[str, str, list[str]]],
    held: set[str],
    plan_size: int,
    info: dict[str, dict],
    *,
    profile_steps: list[dict] | None = None,
    allowed_entries: set[str] | None = None,
) -> list[dict]:
    """units: (tier, unit_id, hypotheses) in priority order. Returns plan steps covering units.

    Enforces subject-level non-duplication within a single plan: at most one new paid entry per subject
    per batch, preventing within-batch cascades.
    """
    all_units = units + held_units
    if not all_units:
        return []
    all_hyps = sorted({h for _, _, hs in all_units for h in hs})
    if not all_hyps:
        return []
    ids = "(" + ", ".join(quote(h) for h in all_hyps) + ")"
    membership = rows(
        db,
        "SELECT he.entry_number AS entry_number, groupArray(he.hypothesis_id) AS hyps, any(f.n) AS flags, "
        "toFloat64(any(e.amount)) AS amount, toString(any(e.posting_date)) AS posting_date, "
        "any(ep.pattern_id) AS pattern_id "
        "FROM hypothesis_entries AS he INNER JOIN entries AS e ON e.entry_number = he.entry_number "
        "LEFT ANY JOIN entry_parties AS ep ON ep.entry_number = he.entry_number "
        "LEFT ANY JOIN (SELECT entry_number, count() AS n FROM flags GROUP BY entry_number) AS f ON f.entry_number = he.entry_number "
        f"WHERE he.hypothesis_id IN {ids} GROUP BY he.entry_number",
    )
    unit_of_hyp: dict[str, set[str]] = {}
    for _, uid, hs in units:
        for h in hs:
            unit_of_hyp.setdefault(h, set()).add(uid)
    held_unit_of_hyp: dict[str, set[str]] = {}
    for _, uid, hs in held_units:
        for h in hs:
            held_unit_of_hyp.setdefault(h, set()).add(uid)
    by_unit: dict[str, list[dict]] = {}
    for m in membership:
        m["hyps"] = set(m["hyps"])
        m["units"] = set().union(*(unit_of_hyp.get(h, set()) for h in m["hyps"]))
        m["held_units"] = set().union(*(held_unit_of_hyp.get(h, set()) for h in m["hyps"]))
        for u in m["units"]:
            by_unit.setdefault(u, []).append(m)
    tier_of = {uid: tier for tier, uid, _ in units}

    covered: set[str] = set()
    covered_held: set[str] = set()
    plan: list[dict] = []
    for m in sorted(membership, key=lambda m: m["entry_number"]):  # free coverage first
        all_m_units = m["units"] | m["held_units"]
        if m["entry_number"] in held and not (all_m_units <= (covered | covered_held)):
            new_u = (m["units"] - covered) | (m["held_units"] - covered_held)
            plan.append(_step(len(plan) + 1, m, new_u, 0, "", "held", "already held (PBC log): free"))
            covered |= m["units"]
            covered_held |= m["held_units"]
    spent = 0
    planned_entries = {p["entry_number"] for p in plan}
    planned_subjects: set[str] = set()  # anti-cascade: at most 1 new paid entry per subject in a single batch
    # Depth-1 profile follow-ups come right after free held coverage (bounded by max_profile_followups_per_plan)
    for pf in (profile_steps or []):
        if spent >= plan_size or pf["entry_number"] in held or pf["entry_number"] in planned_entries:
            continue
        uid = f"profile:{pf['person_id']}"
        plan.append({
            "step": len(plan) + 1,
            "entry_number": pf["entry_number"],
            "units": 1,
            "cached": 0,
            "unit": uid,
            "tier": "profile",
            "hypotheses": pf["hyps"],
            "covered_units": [uid],
            "groups": [],
            "reason": f"depth-1 personnel_file follow-up for {pf['person_id']} (named on {pf['touches']} held doc role(s))",
        })
        planned_entries.add(pf["entry_number"])
        spent += 1
    actor_entries: dict[str, set[str]] = defaultdict(set)
    for r in rows(db, f"SELECT pr.person_id AS pid, he.entry_number AS en FROM hypothesis_entries AS he "
                      f"INNER JOIN person_roles AS pr ON pr.entry_number = he.entry_number "
                      f"WHERE he.hypothesis_id IN {ids} AND pr.role != 'preparer'"):
        actor_entries[r["pid"]].add(r["en"])
    for tier, uid, hs in units:
        if uid in covered or spent >= plan_size:
            continue
        unit_subjects = {f"{info[h]['subject_type']}:{info[h]['subject_id']}" for h in hs if h in info}
        if tier != "actor" and unit_subjects and unit_subjects <= planned_subjects:
            continue
        options = [
            m for m in by_unit.get(uid, [])
            if m["entry_number"] not in held
            and m["entry_number"] not in planned_entries
            and (allowed_entries is None or m["entry_number"] in allowed_entries)
        ]
        if not options:
            continue
        if tier == "actor" and "|" in uid:
            actor_pid = uid.split("|", 1)[1]
            actor_matched = [m for m in options if m["entry_number"] in actor_entries.get(actor_pid, set())]
            if actor_matched:
                options = actor_matched
        primary_schemes = {s for h in hs if h in info for s in info[h].get("schemes", [])}
        best = max(options, key=lambda m: _entry_key(m, covered, primary_schemes))
        new = best["units"] - covered
        plan.append(_step(len(plan) + 1, best, new, 1, uid, tier,
                          f"{tier} unit {uid}; serves {len(new)} open units; {best['flags']} flags; amount {best['amount']:.2f}"))
        covered |= best["units"]
        planned_entries.add(best["entry_number"])
        planned_subjects |= {f"{info[h]['subject_type']}:{info[h]['subject_id']}" for h in best["hyps"] if h in info}
        spent += 1
    for p in plan:
        p["groups"] = sorted(u for u in p["covered_units"] if tier_of.get(u) == "actor")
    return plan


def _step(step: int, m: dict, new_units: set[str], units: int, unit: str, tier: str, reason: str) -> dict:
    return {
        "step": step,
        "entry_number": m["entry_number"],
        "units": units,
        "cached": int(units == 0),
        "unit": unit,
        "tier": tier,
        "hypotheses": sorted(m["hyps"]),
        "covered_units": sorted(new_units),
        "groups": [],
        "reason": reason,
    }
