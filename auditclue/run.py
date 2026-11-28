"""Command line entry point: `python -m auditclue.run <command> ...`."""

import argparse

from auditclue.config import DATASETS
from auditclue.ingest import ingest


def cmd_ingest(args: argparse.Namespace) -> None:
    for table, count in ingest(args.dataset).items():
        print(table, count)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="auditclue")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest_parser = commands.add_parser("ingest", help="load ledger and records into chDB")
    ingest_parser.add_argument("dataset", choices=DATASETS)
    ingest_parser.set_defaults(func=cmd_ingest)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
