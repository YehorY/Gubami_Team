"""Runs the stages in order inside one run folder.

    S0 ingest      raw files -> ledger_lines, entries, record tables (+ integrity checks)
    S1 normalize   memo parsing -> entry_parties, subjects, persons, person_roles
    S2 rules       free-data signals -> flags
    S3 hypotheses  flags grouped by subject, capped points, look-alikes, candidates
    S4 prioritize  ranking (simple or TOPSIS) + coverage-first request plan
    S5 acquire     buy planned entries through the PBC gateway (cache only unless live=True)
    S6 read        parse held documents: fields, roles, messages, interest links, Gemini message signals
    S7 verify      evidence, responsibility gate, checks, accusation payloads (nothing is sent)

Every stage writes `<stage>.summary.json` and exports its tables as Parquet; a failed `error` check stops
the run at that stage with the summary recorded.
"""

from collections.abc import Callable

import json
import shutil

import numpy as np
from chdb import session as chs

from auditclue.case_config import CaseConfig, load_case_config
from auditclue.checks import InvariantError
from auditclue.ingest import ingest, open_db
from auditclue.pbc import logged_units_used
from auditclue.runs import Run
from auditclue.s0_ingest import check_ingest
from auditclue.sql import quote, rows as sql_rows
from auditclue import s1_normalize, s2_rules, s3_hypotheses, s4_prioritize, s5_acquire, s6_read, s7_verify

STAGES = ("S0", "S1", "S2", "S3", "S4", "S5", "S6", "S7")

# stage -> (function(db, cfg, dataset, live) -> summary, tables to export)
DB_STAGES: dict[str, tuple[Callable[[chs.Session, CaseConfig, str, bool], dict], tuple[str, ...]]] = {
    "S1": (lambda db, cfg, ds, live: s1_normalize.normalize(db, cfg), s1_normalize.OUTPUT_TABLES),
    "S2": (lambda db, cfg, ds, live: s2_rules.run_rules(db, cfg), s2_rules.OUTPUT_TABLES),
    "S3": (lambda db, cfg, ds, live: s3_hypotheses.build_hypotheses(db), s3_hypotheses.OUTPUT_TABLES),
    "S4": (lambda db, cfg, ds, live: s4_prioritize.prioritize(db, cfg, ds), s4_prioritize.OUTPUT_TABLES),
    "S5": (lambda db, cfg, ds, live: s5_acquire.acquire(db, cfg, ds, live), s5_acquire.OUTPUT_TABLES),
    "S6": (lambda db, cfg, ds, live: s6_read.read_documents(db, cfg, ds), s6_read.OUTPUT_TABLES),
    "S7": (lambda db, cfg, ds, live: s7_verify.verify(db, cfg, ds), s7_verify.OUTPUT_TABLES),
}


def run_pipeline(dataset: str, stages: tuple[str, ...] = STAGES, cfg: CaseConfig | None = None, live: bool = False) -> Run:
    """Run `stages` for `dataset`; return the finished Run. Raises InvariantError after recording it.

    `cfg` defaults to `config/<dataset>.toml`. Later stages read the tables earlier stages left in the
    dataset's database, so `--stages S2,S3,S4` reruns the investigation without re-ingesting.
    """
    unknown = [stage for stage in stages if stage not in STAGES]
    if unknown:
        raise ValueError(f"unknown stage(s) {unknown}; expected some of {STAGES}")
    stages = tuple(stage for stage in STAGES if stage in stages)  # always in pipeline order
    cfg = cfg if cfg is not None else load_case_config(dataset)
    run = Run(dataset, cfg.config_hash, list(stages))
    current = None
    try:
        db_stages = [s for s in stages if s != "S0"]
        if "S0" in stages:
            current = "S0"
            loaded = ingest(dataset)  # opens and closes its own session
            db = open_db(dataset)
            try:
                run.write_summary("S0", check_ingest(db, dataset, loaded))
                for stage in db_stages:
                    current = stage
                    function, tables = DB_STAGES[stage]
                    summary = function(db, cfg, dataset, live)
                    summary["exported"] = [run.export_table(db, stage, table) for table in tables]
                    run.write_summary(stage, summary)
            finally:
                db.close()
        elif db_stages:
            db = open_db(dataset)
            try:
                for stage in db_stages:
                    current = stage
                    function, tables = DB_STAGES[stage]
                    summary = function(db, cfg, dataset, live)
                    summary["exported"] = [run.export_table(db, stage, table) for table in tables]
                    run.write_summary(stage, summary)
            finally:
                db.close()
    except InvariantError as exc:
        run.write_summary(exc.stage, exc.summary)
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", f"{current}: {type(exc).__name__}: {exc}")
        raise
    run.finish("ok")
    return run


def _record_round_stage(
    run: Run, db: chs.Session, stage: str, tables: tuple[str, ...], summary: dict, rd: int
) -> None:
    """Save both the latest stage summary/tables (`S4.*`) and a per-round snapshot (`R{rd}.S4.*`)."""
    exported = [run.export_table(db, stage, t) for t in tables]
    summary["exported"] = exported
    run.write_summary(stage, summary)
    r_prefix = f"R{rd}."
    r_exported = []
    for name in exported:
        r_name = f"{r_prefix}{name}"
        shutil.copy2(run.path / name, run.path / r_name)
        r_exported.append(r_name)
    run.write_summary(stage, {**summary, "round": rd, "exported": r_exported}, prefix=r_prefix)


def run_loop(
    dataset: str,
    *,
    rounds: int = 3,
    batch_size: int = 5,
    max_dry_rounds: int = 2,
    cfg: CaseConfig | None = None,
    live: bool = False,
    skip_free: bool = False,
) -> tuple[Run, list[dict]]:
    """Iterative Step-2 loop: run free stages (S0-S3), then repeat (S4 plan -> S5 buy batch -> S6 read -> S7 verify).

    Anti-cascade guarantees (no recursive snowballing):
    - Reference bounds fitted on round 1 are frozen and reused across all later rounds (0% rank reversal).
    - Global unit cap (`[acquire] unit_cap`) and cumulative `total_unit_cap` are enforced across ALL rounds.
    - Subject/actor caps in S4 freeze READY / CLEARED / EXHAUSTED hypotheses.
    - Hard termination stops early on: cache-only mode, global/cumulative budget exhausted, zero open units
      above stop_floor, zero entries bought, or `max_dry_rounds` consecutive rounds yielding zero new
      documentary contradictions and zero new ready findings.
    """
    if rounds < 1:
        raise ValueError("rounds must be >= 1")
    cfg = cfg if cfg is not None else load_case_config(dataset)
    global_cap = int(cfg.acquire.get("unit_cap", 0))
    total_cap_raw = cfg.acquire.get("total_unit_cap")
    total_cap = int(total_cap_raw) if total_cap_raw is not None else None
    initial_logged = logged_units_used(dataset)
    contra_sql = ", ".join(quote(f) for f in sorted(s7_verify.CONTRADICTION_FIELDS))
    free_stages = () if skip_free else ("S0", "S1", "S2", "S3")
    run = Run(dataset, cfg.config_hash, [*free_stages, "S4", "S5", "S6", "S7"])
    history: list[dict] = []
    frozen_bounds: tuple[np.ndarray, np.ndarray] | None = None
    total_spent = 0
    dry_rounds = 0
    prev_doc_evidence = -1
    prev_ready: set[str] = set()
    stop_reason = "max_rounds"
    current = None
    try:
        for stage in free_stages:
            current = stage
            if stage == "S0":
                loaded = ingest(dataset)
                db = open_db(dataset)
                try:
                    run.write_summary("S0", check_ingest(db, dataset, loaded))
                finally:
                    db.close()
                continue
            function, tables = DB_STAGES[stage]
            db = open_db(dataset)
            try:
                summary = function(db, cfg, dataset, live)
                summary["exported"] = [run.export_table(db, stage, table) for table in tables]
                run.write_summary(stage, summary)
            finally:
                db.close()

        db = open_db(dataset)
        try:
            for rd in range(1, rounds + 1):
                if live:
                    rem_run = max(0, global_cap - total_spent)
                    if total_cap is not None:
                        cum_used = max(logged_units_used(dataset), initial_logged + total_spent)
                        remaining = min(rem_run, max(0, total_cap - cum_used))
                    else:
                        remaining = rem_run
                else:
                    remaining = batch_size
                if live and remaining == 0:
                    stop_reason = "budget_cap"
                    break
                effective_batch = min(batch_size, remaining) if live else batch_size
                current = f"R{rd}:S4"
                s4 = s4_prioritize.prioritize(
                    db, cfg, dataset, plan_size_override=effective_batch, reference_bounds=frozen_bounds
                )
                if frozen_bounds is None and s4["metrics"].get("reference_bounds") is not None:
                    lo, hi = s4["metrics"]["reference_bounds"]
                    frozen_bounds = (np.array(lo, dtype=float), np.array(hi, dtype=float))
                _record_round_stage(run, db, "S4", s4_prioritize.OUTPUT_TABLES, s4, rd)

                current = f"R{rd}:S5"
                s5 = s5_acquire.acquire(db, cfg, dataset, live, unit_cap_override=remaining if live else None)
                _record_round_stage(run, db, "S5", s5_acquire.OUTPUT_TABLES, s5, rd)

                current = f"R{rd}:S6"
                s6 = s6_read.read_documents(db, cfg, dataset)
                _record_round_stage(run, db, "S6", s6_read.OUTPUT_TABLES, s6, rd)

                current = f"R{rd}:S7"
                s7 = s7_verify.verify(db, cfg, dataset)
                _record_round_stage(run, db, "S7", s7_verify.OUTPUT_TABLES, s7, rd)

                doc_ev_count = int(sql_rows(
                    db,
                    "SELECT count() AS n FROM evidence WHERE kind = 'supporting' AND source = 'document' "
                    f"AND (level >= 3 OR field IN ({contra_sql}))",
                )[0]["n"])

                spent = int(s5["metrics"]["units_spent_this_run"])
                total_spent += spent
                planned = int(s4["metrics"]["plan_units"])
                ready_now = set(s7["metrics"]["ready_persons"])
                new_doc_ev = 0 if prev_doc_evidence < 0 else max(0, doc_ev_count - prev_doc_evidence)
                new_ready = sorted(ready_now - prev_ready)
                is_dry = (rd > 1) and (new_doc_ev == 0) and (not new_ready)
                dry_rounds = dry_rounds + 1 if is_dry else 0
                prev_doc_evidence = doc_ev_count
                prev_ready = ready_now

                rec = {
                    "round": rd,
                    "planned_units": planned,
                    "units_spent": spent,
                    "total_units_spent": total_spent,
                    "entries_held": int(s5["metrics"]["entries_held"]),
                    "doc_contradictions": doc_ev_count,
                    "new_doc_evidence": new_doc_ev,
                    "ready_for_review": int(s7["metrics"]["ready_for_review"]),
                    "ready_persons": sorted(ready_now),
                    "new_ready_persons": new_ready,
                    "lifecycle": s4["metrics"].get("lifecycle", {}),
                    "reliability_by_scheme": s4["metrics"]["reliability_by_scheme"],
                }
                history.append(rec)
                if not live:
                    stop_reason = "cache_only"
                    break
                if planned == 0:
                    stop_reason = "no_open_units"
                    break
                if spent == 0:
                    stop_reason = "zero_bought"
                    break
                cum_after = max(logged_units_used(dataset), initial_logged + total_spent)
                if total_spent >= global_cap or (total_cap is not None and cum_after >= total_cap):
                    stop_reason = "budget_cap"
                    break
                if max_dry_rounds > 0 and dry_rounds >= max_dry_rounds:
                    stop_reason = "dry_rounds_limit"
                    break
        finally:
            db.close()
        (run.path / "loop.summary.json").write_text(
            json.dumps({"stop_reason": stop_reason, "total_units_spent": total_spent, "global_unit_cap": global_cap,
                        "total_unit_cap": total_cap, "rounds": history}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except InvariantError as exc:
        run.write_summary(exc.stage, exc.summary)
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", f"{current}: {type(exc).__name__}: {exc}")
        raise
    run.finish("ok")
    return run, history
