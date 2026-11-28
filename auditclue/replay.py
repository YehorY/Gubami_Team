"""Offline replay simulator: test the iterative S4->S5->S6->S7 loop starting from ZERO held units.

Uses an existing dataset's `pbc.jsonl` + `documents/` as a read-only offline oracle (zero network calls,
zero real units spent). Replays the exact anti-cascade loop from an empty virtual `pbc.jsonl` inside an
isolated scratch directory, measuring:

- virtual units spent per round and total (respecting global `unit_cap`);
- suspects found (`READY_FOR_REVIEW`, `STRONG_CANDIDATE`) per round and `units_to_first_ready`;
- cache hit rate vs uncached entries S4 wants to buy next;
- termination reason (`budget_cap`, `dry_rounds_limit`, `no_open_units`, `cache_exhausted`, `max_rounds`);
- zero-cascade checks (max paid buys per subject, rank stability across rounds).

Two replay modes:
- `cached_only` (default): restricts S4 candidate purchases to entries present in the offline cache so
  every planned unit resolves to a real document packet (clean closed-world benchmark of unit efficiency).
- `full`: runs unmodified S4 over the entire ledger; planned entries absent from the offline cache are
  recorded as `cache_misses` (revealing which unbought entries the algorithm prioritizes next).
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

import numpy as np

from auditclue import s4_prioritize, s5_acquire, s6_read, s7_verify
from auditclue.case_config import CaseConfig, load_case_config
from auditclue.config import case_dir
from auditclue.gemini import MessageReader
from auditclue.ingest import ingest, open_db
from auditclue.s0_ingest import check_ingest
from auditclue.s1_normalize import normalize
from auditclue.s2_rules import run_rules
from auditclue.s3_hypotheses import build_hypotheses
from auditclue.sql import quote, rows


def _load_oracle(pbc_log: Path) -> dict[str, dict]:
    """Map entry_number -> cached pbc.jsonl line from an existing offline PBC log."""
    oracle: dict[str, dict] = {}
    if not pbc_log.is_file():
        return oracle
    for line in pbc_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        for eid in rec.get("entry_ids", []):
            oracle.setdefault(eid, rec)
    return oracle


def _link_or_copy(src: Path, dst: Path) -> None:
    if dst.exists() or dst.is_symlink():
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    try:
        os.symlink(src, dst, target_is_directory=src.is_dir())
    except OSError:
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def replay(
    dataset: str,
    *,
    rounds: int = 10,
    batch_size: int = 5,
    unit_cap: int = 45,
    max_dry_rounds: int = 3,
    mode: str = "cached_only",
    method: str | None = None,
    source_data_dir: Path | None = None,
    cfg: CaseConfig | None = None,
    known_culprits: set[str] | None = None,
) -> dict:
    """Replay the full investigation loop from 0 virtual units against an offline PBC cache.

    Never mutates the source dataset and never makes HTTP calls. Returns a structured report with
    per-round trajectory, precision/recall (if `known_culprits` is given), stop_reason, and cascade stats.
    """
    if mode not in ("cached_only", "full"):
        raise ValueError(f"unknown replay mode {mode!r}; expected 'cached_only' or 'full'")
    if rounds < 1:
        raise ValueError("rounds must be >= 1")

    prev_env = os.environ.get("AUDIT_CLUE_DATA_DIR")
    if source_data_dir is not None:
        os.environ["AUDIT_CLUE_DATA_DIR"] = str(source_data_dir)
    src_case = case_dir(dataset)
    oracle = _load_oracle(src_case / "state" / "pbc.jsonl")
    cfg = cfg if cfg is not None else load_case_config(dataset)
    if method is not None:
        cfg = cfg.model_copy(update={"prioritize": {**cfg.prioritize, "method": method}})
    cfg = cfg.model_copy(update={"acquire": {**cfg.acquire, "unit_cap": unit_cap}})

    with tempfile.TemporaryDirectory(prefix="auditclue_replay_") as tmp:
        tmp_root = Path(tmp)
        dst_case = tmp_root / dataset
        (dst_case / "state").mkdir(parents=True)
        (dst_case / "db").mkdir(parents=True)
        for sub in ("raw", "records", "documents"):
            if (src_case / sub).exists():
                _link_or_copy(src_case / sub, dst_case / sub)
        # Start from ZERO held entries (empty virtual pbc.jsonl; no team_accusations oracle leak!)
        virtual_log = dst_case / "state" / "pbc.jsonl"
        virtual_log.write_text("", encoding="utf-8")
        # Copy cached Gemini answers if present, and force an offline reader (api_keys=[]) so replay NEVER calls the network.
        src_gcache = src_case / "state" / "gemini_cache.jsonl"
        dst_gcache = dst_case / "state" / "gemini_cache.jsonl"
        if src_gcache.is_file():
            shutil.copy2(src_gcache, dst_gcache)
        offline_reader = MessageReader(str(cfg.read.get("gemini_model", "")), [], dst_gcache)
        contra_sql = ", ".join(quote(f) for f in sorted(s7_verify.CONTRADICTION_FIELDS))

        os.environ["AUDIT_CLUE_DATA_DIR"] = str(tmp_root)
        try:
            db = open_db(dataset)
            try:
                loaded = ingest(dataset, db=db)
                check_ingest(db, dataset, loaded)
                normalize(db, cfg)
                run_rules(db, cfg)
                build_hypotheses(db)

                # In cached_only mode, remove uncached entries from hypothesis_entries planning pool via a helper filter
                cached_ids = set(oracle)
                virtual_held: set[str] = set()
                missed_entries: set[str] = set()
                frozen_bounds: tuple[np.ndarray, np.ndarray] | None = None
                total_spent = 0
                dry_rounds = 0
                dry_units = 0
                max_dry_units = int(cfg.prioritize.get("max_dry_units", 0))
                prev_doc_ev = -1
                prev_ready: set[str] = set()
                stop_reason = "max_rounds"
                history: list[dict] = []
                bought_per_subject: dict[str, int] = {}
                first_discovery: dict[str, int] = {}  # person_id -> total_spent when first READY_FOR_REVIEW

                # Map entry_number -> subject keys for anti-cascade audit
                entry_subjects: dict[str, set[str]] = {}
                for r in rows(db, "SELECT he.entry_number AS en, h.subject_type AS st, h.subject_id AS sid "
                                  "FROM hypothesis_entries AS he INNER JOIN hypotheses AS h ON h.hypothesis_id = he.hypothesis_id"):
                    entry_subjects.setdefault(r["en"], set()).add(f"{r['st']}:{r['sid']}")

                for rd in range(1, rounds + 1):
                    remaining = max(0, unit_cap - total_spent)
                    if remaining == 0:
                        stop_reason = "budget_cap"
                        break
                    eff_batch = min(batch_size, remaining)

                    s4 = s4_prioritize.prioritize(
                        db,
                        cfg,
                        dataset,
                        plan_size_override=eff_batch,
                        reference_bounds=frozen_bounds,
                        allowed_entries=cached_ids if mode == "cached_only" else None,
                    )
                    if frozen_bounds is None and s4["metrics"].get("reference_bounds") is not None:
                        lo, hi = s4["metrics"]["reference_bounds"]
                        frozen_bounds = (np.array(lo, dtype=float), np.array(hi, dtype=float))

                    planned_paid = rows(
                        db, "SELECT step, entry_number, unit, tier FROM request_plan WHERE units = 1 ORDER BY step"
                    )
                    to_buy: list[dict] = []
                    round_misses: list[str] = []
                    for p in planned_paid:
                        en = p["entry_number"]
                        if en in virtual_held or en in missed_entries:
                            continue
                        if en in cached_ids:
                            to_buy.append(p)
                            if len(to_buy) >= eff_batch:
                                break
                        else:
                            round_misses.append(en)
                            if mode == "full":
                                missed_entries.add(en)
                                if len(to_buy) + len(round_misses) >= eff_batch:
                                    break

                    if not to_buy:
                        stop_reason = "cache_exhausted" if round_misses else "no_open_units"
                        history.append({
                            "round": rd,
                            "bought": [],
                            "units_spent": 0,
                            "total_units_spent": total_spent,
                            "cache_misses": round_misses[:10],
                            "ready_persons": sorted(prev_ready),
                            "strong_persons": [],
                        })
                        break

                    # Virtual S5: append exact cached oracle records to virtual pbc.jsonl
                    with virtual_log.open("a", encoding="utf-8") as handle:
                        for p in to_buy:
                            rec = dict(oracle[p["entry_number"]])
                            rec["entry_ids"] = [p["entry_number"]]
                            rec["units"] = 1
                            handle.write(json.dumps(rec, sort_keys=True) + "\n")
                            virtual_held.add(p["entry_number"])
                            for subj in entry_subjects.get(p["entry_number"], ()):
                                bought_per_subject[subj] = bought_per_subject.get(subj, 0) + 1

                    # Run real S5 (cache-only materialises virtual_log -> documents table), offline S6, S7
                    s5_acquire.acquire(db, cfg, dataset, live=False)
                    s6_read.read_documents(db, cfg, dataset, reader=offline_reader)
                    s7 = s7_verify.verify(db, cfg, dataset)

                    spent = len(to_buy)
                    total_spent += spent
                    doc_ev_count = int(rows(
                        db,
                        "SELECT count() AS n FROM evidence WHERE kind = 'supporting' AND source = 'document' "
                        f"AND (level >= 3 OR field IN ({contra_sql}))",
                    )[0]["n"])
                    ready_now = set(s7["metrics"]["ready_persons"])
                    strong_now = set(s7["metrics"].get("strong_persons", []))
                    for pid in sorted(ready_now - prev_ready):
                        first_discovery.setdefault(pid, total_spent)

                    new_doc_ev = 0 if prev_doc_ev < 0 else max(0, doc_ev_count - prev_doc_ev)
                    new_ready = sorted(ready_now - prev_ready)
                    is_dry = (rd > 1) and (new_doc_ev == 0) and (not new_ready)
                    dry_rounds = dry_rounds + 1 if is_dry else 0
                    dry_units = dry_units + spent if is_dry else 0
                    prev_doc_ev = doc_ev_count
                    prev_ready = ready_now

                    history.append({
                        "round": rd,
                        "bought": [{"entry_number": p["entry_number"], "tier": p["tier"], "unit": p["unit"]} for p in to_buy],
                        "units_spent": spent,
                        "total_units_spent": total_spent,
                        "cache_misses": round_misses[:10] if mode == "full" else [],
                        "doc_contradictions": doc_ev_count,
                        "new_doc_evidence": new_doc_ev,
                        "ready_persons": sorted(ready_now),
                        "new_ready_persons": new_ready,
                        "strong_persons": sorted(strong_now),
                        "reliability_by_scheme": s4["metrics"]["reliability_by_scheme"],
                    })

                    if total_spent >= unit_cap:
                        stop_reason = "budget_cap"
                        break
                    if max_dry_rounds > 0 and dry_rounds >= max_dry_rounds and dry_units >= max_dry_units:
                        stop_reason = "dry_rounds_limit"
                        break

                final_ready = sorted(prev_ready)
                metrics: dict = {
                    "dataset": dataset,
                    "mode": mode,
                    "method": cfg.prioritize.get("method", "hybrid_topsis_wpm"),
                    "oracle_entries": len(oracle),
                    "rounds_executed": len(history),
                    "total_units_spent": total_spent,
                    "unit_cap": unit_cap,
                    "stop_reason": stop_reason,
                    "ready_persons": final_ready,
                    "first_discovery_units": first_discovery,
                    "max_buys_per_subject": max(bought_per_subject.values(), default=0),
                    "subjects_bought": len(bought_per_subject),
                    "rounds": history,
                }
                if known_culprits is not None:
                    tp = sorted(set(final_ready) & known_culprits)
                    fp = sorted(set(final_ready) - known_culprits)
                    fn = sorted(known_culprits - set(final_ready))
                    metrics["evaluation"] = {
                        "true_positives": tp,
                        "false_positives": fp,
                        "false_negatives": fn,
                        "precision": round(len(tp) / len(final_ready), 4) if final_ready else None,
                        "recall": round(len(tp) / len(known_culprits), 4) if known_culprits else 0.0,
                    }
                return metrics
            finally:
                db.close()
        finally:
            if prev_env is None:
                os.environ.pop("AUDIT_CLUE_DATA_DIR", None)
            else:
                os.environ["AUDIT_CLUE_DATA_DIR"] = prev_env
