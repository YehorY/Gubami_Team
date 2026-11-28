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

from chdb import session as chs

from auditclue.case_config import CaseConfig, load_case_config
from auditclue.checks import InvariantError
from auditclue.ingest import ingest, open_db
from auditclue.runs import Run
from auditclue.s0_ingest import check_ingest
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
        for stage in stages:
            current = stage
            if stage == "S0":
                loaded = ingest(dataset)  # opens and closes its own session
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
    except InvariantError as exc:
        run.write_summary(exc.stage, exc.summary)
        run.finish("failed", str(exc))
        raise
    except Exception as exc:
        run.finish("failed", f"{current}: {type(exc).__name__}: {exc}")
        raise
    run.finish("ok")
    return run
