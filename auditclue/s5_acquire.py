"""S5 acquire: execute the S4 request plan through the team's PBC gateway, then list every held document.

Two modes:
- cache only (default): sends nothing; uses what the PBC log already holds and records the plan entries
  it would have bought. Safe to run any time, needs no token.
- live (`run_pipeline(..., live=True)` / `pipeline --live`): buys the planned entries that are not yet held,
  one ID per call, never above `[acquire] unit_cap` units for this run. Calls to the `final` dataset also
  need `allow_final = true` in the case config.

Every request and charge goes through `auditclue.pbc.PbcGateway`, which logs before downloading and never
sends an ID it already holds. This stage only decides *which* planned entries to send.
"""

from chdb import session as chs

from auditclue.case_config import CaseConfig
from auditclue.checks import CheckList
from auditclue.config import Settings, load_settings
from auditclue.pbc import PbcError, PbcGateway, UnitCapExceeded, UnknownTransaction
from auditclue.sql import quote, rows

OUTPUT_TABLES = ("documents", "unavailable")


def _kind(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0]
    return stem.split("-", 1)[0]


def acquire(
    db: chs.Session,
    cfg: CaseConfig,
    dataset: str,
    live: bool = False,
    *,
    unit_cap_override: int | None = None,
) -> dict:
    checks = CheckList("S5")
    params = cfg.acquire
    unit_cap = int(unit_cap_override if unit_cap_override is not None else params.get("unit_cap", 0))
    total_cap_raw = params.get("total_unit_cap")
    total_cap = int(total_cap_raw) if total_cap_raw is not None else None
    allow_final = bool(params.get("allow_final", False))
    settings = load_settings() if live else Settings(token="", gemini_keys=[])
    if live and not settings.token:
        raise PbcError("live mode needs AUDIT_CLUE_TOKEN in .env or the environment")
    gateway = PbcGateway(dataset, settings, unit_cap=unit_cap, total_cap=total_cap, dry_run=not live, allow_final=allow_final)
    units_before = gateway.units_used()

    plan = rows(db, "SELECT step, entry_number, units FROM request_plan ORDER BY step")
    outcomes = []
    for p in plan:
        entry = p["entry_number"]
        if gateway.held(entry):
            outcomes.append({"entry_number": entry, "outcome": "held"})
            continue
        if not live:
            outcomes.append({"entry_number": entry, "outcome": "not sent (cache only)"})
            continue
        try:
            gateway.request([entry])
            outcomes.append({"entry_number": entry, "outcome": "bought" if gateway.held(entry) else "no documents"})
        except UnitCapExceeded:
            outcomes.append({"entry_number": entry, "outcome": f"skipped: unit cap {unit_cap} reached"})
        except UnknownTransaction as exc:
            outcomes.append({"entry_number": entry, "outcome": f"rejected: {exc}"})
        except PbcError as exc:
            outcomes.append({"entry_number": entry, "outcome": f"error: {exc}"})
            break  # transport or auth problem: stop, do not keep calling

    for table in OUTPUT_TABLES:
        db.query(f"DROP TABLE IF EXISTS {table}")
    db.query(
        "CREATE TABLE documents (document_id String, entry_number String, request_entries Array(String), filename String, "
        "kind LowCardinality(String), content_type LowCardinality(String), path String, on_disk UInt8) "
        "ENGINE = MergeTree ORDER BY (entry_number, document_id)"
    )
    db.query(
        "CREATE TABLE unavailable (entry_number String, reference String, status LowCardinality(String), reason String) "
        "ENGINE = MergeTree ORDER BY entry_number"
    )
    doc_rows, gap_rows = [], []
    seen = set()
    for line in gateway.log():
        entries = line["entry_ids"]
        for raw in line.get("documents", []):
            for entry in entries:  # one ID per call in practice; a batch maps each document to every ID
                if (raw["document_id"], entry) in seen:
                    continue
                seen.add((raw["document_id"], entry))
                doc = gateway._materialise(raw, entries)  # local path; downloads (free) only in live mode
                doc_rows.append(
                    f"({quote(raw['document_id'])}, {quote(entry)}, [{', '.join(quote(e) for e in entries)}], "
                    f"{quote(raw['filename'])}, {quote(_kind(raw['filename']))}, {quote(raw['content_type'])}, "
                    f"{quote(str(doc.path))}, {int(doc.path.is_file())})"
                )
        for gap in line.get("unavailable", []):
            for entry in entries:
                gap_rows.append(
                    f"({quote(entry)}, {quote(str(gap.get('reference', '')))}, {quote(str(gap.get('status', '')))}, "
                    f"{quote(str(gap.get('reason', '')))})"
                )
    if doc_rows:
        db.query("INSERT INTO documents VALUES " + ", ".join(doc_rows))
    if gap_rows:
        db.query("INSERT INTO unavailable VALUES " + ", ".join(gap_rows))

    units_after = gateway.units_used()
    missing = rows(db, "SELECT count() AS n FROM documents WHERE on_disk = 0")[0]["n"]
    spent = units_after - units_before
    checks.error("within_unit_cap", spent <= unit_cap, f"{spent} units spent, cap {unit_cap}")
    if total_cap is not None:
        if live and spent > 0:
            checks.error("within_total_unit_cap", units_after <= total_cap, f"{units_after} total units in log, total cap {total_cap}")
        else:
            checks.warn("within_total_unit_cap", units_after <= total_cap, f"{units_after} total units in log, total cap {total_cap}")
    checks.warn("documents_on_disk", missing == 0, f"{missing} logged documents are not on disk (download them in live mode)")
    not_sent = [o for o in outcomes if o["outcome"].startswith("not sent")]
    checks.warn("plan_executed", not not_sent, f"{len(not_sent)} planned entries not bought (cache-only mode)",
                [o["entry_number"] for o in not_sent])
    summary = {
        "status": "ok",
        "tables": {"documents": len(doc_rows), "unavailable": len(gap_rows)},
        "metrics": {
            "mode": "live" if live else "cache only",
            "unit_cap": unit_cap,
            "units_spent_this_run": spent,
            "units_total_in_log": units_after,
            "entries_held": len({e for line in gateway.log() for e in line["entry_ids"]}),
            "plan_outcomes": outcomes,
            "documents_by_kind": {
                r["kind"]: r["n"] for r in rows(db, "SELECT kind, uniqExact(document_id) AS n FROM documents GROUP BY kind ORDER BY n DESC")
            },
        },
    }
    checks.raise_on_errors(summary)
    summary["checks"] = checks.as_json()
    return summary
