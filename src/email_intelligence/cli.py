"""Command-line entry point (``ei``). Commands are thin: they load settings, configure
logging and call into the package. Expected failures become a one-line message and a
non-zero exit code; unexpected ones keep their traceback."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from email_intelligence import __version__
from email_intelligence.core.config import Settings, load_settings
from email_intelligence.core.errors import ConfigError, EmailIntelligenceError
from email_intelligence.core.logging_config import configure_logging
from email_intelligence.storage.database import initialise_database, list_tables, open_database

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2

Command = Callable[[Settings, argparse.Namespace], int]


def _cmd_init_db(settings: Settings, args: argparse.Namespace) -> int:
    path: Path = args.database.expanduser().resolve() if args.database else settings.database_path
    with open_database(path) as conn:
        applied = initialise_database(conn)
        tables = list_tables(conn)
    print(f"Database ready: {path}")
    applied_text = ", ".join(applied) if applied else "none (already up to date)"
    print(f"Migrations applied now: {applied_text}")
    print(f"Tables: {', '.join(tables)}")
    return EXIT_OK


COMMANDS: dict[str, Command] = {"init-db": _cmd_init_db}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ei", description="Evidence-first email intelligence.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    init_db = sub.add_parser("init-db", help="Create the SQLite database or apply new migrations.")
    init_db.add_argument(
        "--database",
        type=Path,
        help="Database file to use instead of [paths] database_path / EI_DATABASE_PATH.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    configure_logging(settings.log_level, settings.log_format)
    try:
        return COMMANDS[args.command](settings, args)
    except EmailIntelligenceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
