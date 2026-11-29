"""Command line entry point: `python -m auditclue.run <command> ...`."""

import argparse
import json

from auditclue.config import DATASETS, load_settings
from auditclue.runs import list_runs, load_run, load_summary
from auditclue.ingest import ingest
from auditclue.pbc import PbcGateway


def cmd_ingest(args: argparse.Namespace) -> None:
    for table, count in ingest(args.dataset).items():
        print(table, count)


def cmd_pbc(args: argparse.Namespace) -> None:
    gateway = PbcGateway(
        args.dataset,
        load_settings(),
        unit_cap=args.unit_cap,
        dry_run=args.dry_run,
        allow_final=args.allow_final,
    )
    gateway.request(args.entry_ids)  # checks the cap for all new IDs, then sends one ID per call
    for entry_id in gateway.would_send:
        print(entry_id, "would request")
    for entry_id in args.entry_ids:
        if not gateway.held(entry_id):
            continue
        documents = gateway.documents_for(entry_id)
        if not documents:
            print(entry_id, "no documents")
        for document in documents:
            print(entry_id, document.content_type, document.path)
    print("units", gateway.units_used())


def cmd_pipeline(args: argparse.Namespace) -> None:
    from auditclue.checks import InvariantError
    from auditclue.pipeline import run_pipeline

    try:
        run = run_pipeline(args.dataset, tuple(args.stages.split(",")), live=args.live)
    except InvariantError as exc:
        print("FAILED", exc)
        for check in exc.failed:
            for sample in check.samples:
                print("  sample:", sample)
        raise SystemExit(1) from None
    print("run", run.run_id, run.manifest["status"], run.path)
    for stage in run.manifest["stages_done"]:
        print_summary(load_summary(args.dataset, run.run_id, stage))


def print_summary(summary: dict) -> None:
    print(f"\n== {summary['stage']} {summary['status']}")
    for table, rows in summary.get("tables", {}).items():
        print(f"  table {table}: {rows}")
    for check in summary.get("checks", []):
        mark = "ok  " if check["ok"] else ("FAIL" if check["severity"] == "error" else "warn")
        print(f"  [{mark}] {check['name']}" + (f": {check['detail']}" if check["detail"] else ""))


def cmd_runs(args: argparse.Namespace) -> None:
    for manifest in list_runs(args.dataset):
        print(manifest["run_id"], manifest["status"], ",".join(manifest["stages_done"]), manifest["git_commit"])


def cmd_show(args: argparse.Namespace) -> None:
    run = load_run(args.dataset, args.run_id)
    print(json.dumps(run if args.json else run["manifest"], indent=2))
    if not args.json:
        for summary in run["summaries"].values():
            print_summary(summary)


def _staff(dataset: str) -> dict[str, str]:
    from auditclue.ingest import open_db
    from auditclue.sql import rows

    db = open_db(dataset)
    try:
        return {r["person_id"]: r["name"] for r in rows(db, "SELECT person_id, name FROM persons")}
    finally:
        db.close()


def cmd_accuse(args: argparse.Namespace) -> None:
    from auditclue.accuse import Accuser, AccusationError, held_documents, payload_for, validate

    try:
        run_id, payload = payload_for(args.dataset, args.person, args.run)
    except AccusationError as exc:
        raise SystemExit(f"refused: {exc}") from None
    staff = _staff(args.dataset)
    problems = validate(payload, held_documents(args.dataset), staff)
    print(f"accusation drafted by S7 in run {run_id} (from findings {', '.join(payload.get('findings', []))})")
    print(f"  name:         {payload['name']}")
    print(f"  employee_id:  {payload['employee_id']}")
    print(f"  transactions: {len(payload['transaction_ids'])}: {', '.join(payload['transaction_ids'][:10])}")
    print(f"  documents:    {len(payload['document_ids'])}: {', '.join(payload['document_ids'][:10])}")
    print(f"  reasoning ({len(payload['reasoning'])} chars):")
    print(f"    {payload['reasoning']}")
    print("  checks:", "all passed" if not problems else "; ".join(problems))
    if not args.send:
        print("preview only: nothing was sent. Add --send to submit this accusation.")
        return
    if problems:
        raise SystemExit("not sent: fix the problems above first")
    try:
        entry = Accuser(args.dataset, load_settings(), allow_final=args.allow_final).send(payload, run_id=run_id, staff=staff)
    except AccusationError as exc:
        raise SystemExit(f"not sent: {exc}") from None
    print("sent; answer:", json.dumps(entry["answer"], indent=2))


def cmd_accusations(args: argparse.Namespace) -> None:
    from auditclue.accuse import Accuser

    for e in Accuser(args.dataset, load_settings()).log():
        a = e.get("answer", {})
        result = {k: a.get(k) for k in ("correct", "found", "culprits", "wrong", "entries_matched", "entries_cited") if k in a}
        print(e["at"], e["payload"]["employee_id"], e["payload"]["name"], "HTTP", e["http_status"], result, a.get("message", ""))


def cmd_feedback(args: argparse.Namespace) -> None:
    from auditclue.feedback import fetch

    items = fetch(args.dataset, load_settings())
    right = sum(1 for a in items if a.get("correct"))
    print(f"{len(items)} team accusations stored ({right} correct, {sum(1 for a in items if a.get('correct') is False)} wrong)")
    for a in items:
        print(" ", "correct" if a.get("correct") else "wrong  ", a.get("name"), a.get("employee_id"), f"{len(a.get('transaction_ids', []))} entries")


def cmd_loop(args: argparse.Namespace) -> None:
    from auditclue.checks import InvariantError
    from auditclue.pipeline import run_loop

    try:
        run, history = run_loop(
            args.dataset,
            rounds=args.rounds,
            batch_size=args.batch_size,
            max_dry_rounds=args.max_dry_rounds,
            live=args.live,
            skip_free=args.skip_free,
        )
    except InvariantError as exc:
        print("FAILED", exc)
        raise SystemExit(1) from None
    loop_summary = json.loads((run.path / "loop.summary.json").read_text(encoding="utf-8"))
    print("loop run", run.run_id, run.manifest["status"], "stop_reason=" + loop_summary["stop_reason"], run.path)
    for r in history:
        print(
            f"  round {r['round']}: planned={r['planned_units']} spent={r['units_spent']} "
            f"(total={r['total_units_spent']}) held={r['entries_held']} ready={r['ready_for_review']} "
            f"({', '.join(r['ready_persons']) or 'none'})"
        )


def cmd_replay(args: argparse.Namespace) -> None:
    from pathlib import Path
    from auditclue.replay import replay

    report = replay(
        args.dataset,
        rounds=args.rounds,
        batch_size=args.batch_size,
        unit_cap=args.unit_cap,
        max_dry_rounds=args.max_dry_rounds,
        mode=args.mode,
        method=args.method,
        source_data_dir=Path(args.source_dir) if args.source_dir else None,
    )
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print(
        f"replay {report['dataset']} mode={report['mode']} method={report['method']} "
        f"oracle={report['oracle_entries']} spent={report['total_units_spent']}/{report['unit_cap']} "
        f"stop={report['stop_reason']} max_per_subject={report['max_buys_per_subject']}"
    )
    print(f"  ready_persons ({len(report['ready_persons'])}): {', '.join(report['ready_persons']) or 'none'}")
    print(f"  first_discovery_units: {report['first_discovery_units']}")
    for r in report["rounds"]:
        bought = ", ".join(f"{b['entry_number']}({b['tier']})" for b in r["bought"])
        print(
            f"  round {r['round']}: spent={r['units_spent']} (total={r['total_units_spent']}) "
            f"ready={r['ready_persons']} bought=[{bought}]"
        )


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("auditclue.api:app", host=args.host, port=args.port)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="auditclue")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest_parser = commands.add_parser("ingest", help="load ledger and records into chDB")
    ingest_parser.add_argument("dataset", choices=DATASETS)
    ingest_parser.set_defaults(func=cmd_ingest)
    pbc_parser = commands.add_parser("pbc", help="request PBC documents for ledger entries (metered)")
    pbc_parser.add_argument("dataset", choices=DATASETS)
    pbc_parser.add_argument("entry_ids", nargs="+", metavar="entry_id")
    pbc_parser.add_argument("--unit-cap", type=int, required=True, help="max units this run may spend")
    pbc_parser.add_argument("--dry-run", action="store_true", help="show what would be requested; send nothing")
    pbc_parser.add_argument("--allow-final", action="store_true", help="permit requests to dataset final")
    pbc_parser.set_defaults(func=cmd_pbc)
    pipeline_parser = commands.add_parser("pipeline", help="run stages S0-S7 into a new run folder (paid requests only with --live; never accuses)")
    pipeline_parser.add_argument("dataset", choices=DATASETS)
    pipeline_parser.add_argument("--stages", default="S0,S1,S2,S3,S4,S5,S6,S7", help="comma-separated stages (default: all)")
    pipeline_parser.add_argument("--live", action="store_true", help="S5 buys planned entries (metered; capped by [acquire] unit_cap)")
    pipeline_parser.set_defaults(func=cmd_pipeline)
    runs_parser = commands.add_parser("runs", help="list run folders, newest first")
    runs_parser.add_argument("dataset", choices=DATASETS)
    runs_parser.set_defaults(func=cmd_runs)
    show_parser = commands.add_parser("show", help="show a run's manifest and stage checks")
    show_parser.add_argument("dataset", choices=DATASETS)
    show_parser.add_argument("run_id")
    show_parser.add_argument("--json", action="store_true", help="print manifest and full summaries as JSON")
    show_parser.set_defaults(func=cmd_show)
    accuse_parser = commands.add_parser("accuse", help="preview (default) or --send one accusation drafted by S7")
    accuse_parser.add_argument("dataset", choices=DATASETS)
    accuse_parser.add_argument("--person", required=True, help="person ID, e.g. p-00184")
    accuse_parser.add_argument("--run", help="run id whose S7 drafts to use (default: newest run with S7)")
    accuse_parser.add_argument("--send", action="store_true", help="submit it (practice accusations cannot be withdrawn)")
    accuse_parser.add_argument("--allow-final", action="store_true", help="permit accusations on dataset final")
    accuse_parser.set_defaults(func=cmd_accuse)
    accusations_parser = commands.add_parser("accusations", help="list sent accusations and their answers")
    accusations_parser.add_argument("dataset", choices=DATASETS)
    accusations_parser.set_defaults(func=cmd_accusations)
    feedback_parser = commands.add_parser("feedback", help="fetch the team's accusations and answers (read-only) for S7")
    feedback_parser.add_argument("dataset", choices=DATASETS)
    feedback_parser.set_defaults(func=cmd_feedback)
    loop_parser = commands.add_parser("loop", help="iterative Step-2 cycle: S0-S3 once, then repeat S4->S5->S6->S7 by batch")
    loop_parser.add_argument("dataset", choices=DATASETS)
    loop_parser.add_argument("--rounds", type=int, default=20, help="max buy->read->rerank rounds (default: 20)")
    loop_parser.add_argument("--batch-size", type=int, default=10, help="entries per round (default: 10)")
    loop_parser.add_argument("--max-dry-rounds", type=int, default=3, help="stop after N consecutive dry rounds (default: 3)")
    loop_parser.add_argument("--live", action="store_true", help="S5 buys planned entries (metered; capped by [acquire] unit_cap)")
    loop_parser.add_argument("--skip-free", action="store_true", help="reuse existing S0-S3 tables in chDB")
    loop_parser.set_defaults(func=cmd_loop)
    replay_parser = commands.add_parser("replay", help="offline virtual-zero replay over cached PBC documents (0 API calls)")
    replay_parser.add_argument("dataset", choices=DATASETS)
    replay_parser.add_argument("--rounds", type=int, default=10, help="max rounds (default: 10)")
    replay_parser.add_argument("--batch-size", type=int, default=5, help="entries per round (default: 5)")
    replay_parser.add_argument("--unit-cap", type=int, default=45, help="virtual budget cap (default: 45)")
    replay_parser.add_argument("--max-dry-rounds", type=int, default=3, help="stop after N dry rounds (default: 3)")
    replay_parser.add_argument("--mode", choices=("cached_only", "full"), default="cached_only")
    replay_parser.add_argument("--method", help="override [prioritize] method (e.g. hybrid_topsis_wpm, simple, vikor)")
    replay_parser.add_argument("--source-dir", help="optional source AUDIT_CLUE_DATA_DIR containing cached pbc.jsonl")
    replay_parser.add_argument("--json", action="store_true", help="print full JSON report")
    replay_parser.set_defaults(func=cmd_replay)
    serve_parser = commands.add_parser("serve", help="serve the read-only API")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000)
    serve_parser.set_defaults(func=cmd_serve)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
