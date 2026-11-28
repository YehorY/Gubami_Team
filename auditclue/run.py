"""Command line entry point: `python -m auditclue.run <command> ...`."""

import argparse
import sys

from auditclue.config import DATASETS, load_settings
from auditclue.ingest import ingest
from auditclue.pbc import PbcError, PbcGateway


def cmd_ingest(args: argparse.Namespace) -> None:
    for table, count in ingest(args.dataset).items():
        print(table, count)


def _print_plan(gateway: PbcGateway) -> None:
    for entry_id in gateway.would_replay:
        print(entry_id, "would replay (pending)")
    for entry_id, key in gateway.would_block.items():
        print(entry_id, "blocked by pending intent", key)
    for entry_id in gateway.would_send:
        print(entry_id, "would request")


def _fail(exc: PbcError) -> None:
    print(f"pbc: {type(exc).__name__}: {exc}", file=sys.stderr)  # messages never contain the token
    sys.exit(2)


def cmd_pbc(args: argparse.Namespace) -> None:
    gateway = PbcGateway(
        args.dataset,
        load_settings(),
        unit_cap=args.unit_cap,
        dry_run=args.dry_run,
        allow_final=args.allow_final,
    )
    try:
        gateway.request(args.entry_ids)  # checks the cap for all new IDs, then sends one ID per call
        _print_plan(gateway)
        for entry_id in args.entry_ids:
            if not gateway.held(entry_id):
                continue
            documents = gateway.documents_for(entry_id)
            if not documents:
                print(entry_id, "no documents")
            for document in documents:
                print(entry_id, document.content_type, document.path)
    except PbcError as exc:
        _print_plan(gateway)  # a dry run over the cap still shows what is pending
        _fail(exc)
    print("units", gateway.units_used())


def cmd_pbc_resolve(args: argparse.Namespace) -> None:
    gateway = PbcGateway(args.dataset, load_settings(), unit_cap=0, allow_final=args.allow_final)
    try:
        report = gateway.resolve_intent(args.key, charged=args.charged)
    except PbcError as exc:
        _fail(exc)
    print("intent", report["key"], " ".join(report["entry_ids"]))
    logged = report["logged_server_units"]
    print("server units now", report["server_units"])
    print("server units at last logged request", "none" if logged is None else logged)
    print("local units", report["local_units"])
    print(report["outcome"])
    print("units", gateway.units_used())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="auditclue")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest_parser = commands.add_parser("ingest", help="load ledger and records into chDB")
    ingest_parser.add_argument("dataset", choices=DATASETS)
    ingest_parser.set_defaults(func=cmd_ingest)
    pbc_parser = commands.add_parser("pbc", help="request PBC documents for ledger entries (metered)")
    pbc_parser.add_argument("dataset", choices=DATASETS)
    pbc_parser.add_argument("entry_ids", nargs="+", metavar="entry_id")
    pbc_parser.add_argument("--unit-cap", type=int, required=True, help="maximum total units ever spent on this dataset")
    pbc_parser.add_argument("--dry-run", action="store_true", help="show what would be requested; send nothing")
    pbc_parser.add_argument("--allow-final", action="store_true", help="permit requests to dataset final")
    pbc_parser.set_defaults(func=cmd_pbc)
    resolve_parser = commands.add_parser(
        "pbc-resolve", help="close a stuck pending PBC intent after comparing server and local units"
    )
    resolve_parser.add_argument("dataset", choices=DATASETS)
    resolve_parser.add_argument("key", help="the Idempotency-Key of the pending intent")
    resolve_parser.add_argument(
        "--charged", action="store_true", help="the server charged it: mark its IDs held with unknown documents"
    )
    resolve_parser.add_argument("--allow-final", action="store_true", help="permit dataset final")
    resolve_parser.set_defaults(func=cmd_pbc_resolve)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
