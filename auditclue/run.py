"""Command line entry point: `python -m auditclue.run <command> ...`."""

import argparse
import sys

from auditclue.config import DATASETS, load_settings
from auditclue.ingest import ingest
from auditclue.pbc import PbcError, PbcGateway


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
    try:
        gateway.request(args.entry_ids)  # checks the cap for all new IDs, then sends one ID per call
        for entry_id in gateway.would_replay:
            print(entry_id, "would replay (pending)")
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
    except PbcError as exc:  # messages never contain the token
        print(f"pbc: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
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
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
