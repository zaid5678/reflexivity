"""SQLite connections and schema migrations.

Connections run in autocommit mode (``isolation_level=None``); use ``transaction()``
for multi-statement writes so transaction boundaries are always explicit.

Migrations are ``NNNN_description.sql`` files in ``storage/migrations``. Each file
is applied once, in order, inside its own transaction, and recorded in
``schema_migrations``. A failing migration is rolled back completely.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from email_intelligence.core.errors import DatabaseError

log = logging.getLogger(__name__)

# STRICT tables need SQLite 3.37 (2021). Python 3.11+ from python.org, Homebrew
# and uv all bundle a newer SQLite.
MIN_SQLITE_VERSION = (3, 37, 0)
BUSY_TIMEOUT_MS = 5_000
_MIGRATION_FILE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


@dataclass(frozen=True)
class Migration:
    version: str  # file name without .sql, e.g. "0001_initial"
    sql: str


def connect(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the database at `path` with project-standard pragmas."""
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise DatabaseError(
            f"SQLite {sqlite3.sqlite_version} is too old; "
            f"{'.'.join(map(str, MIN_SQLITE_VERSION))}+ is required. "
            "Use a Python from python.org, Homebrew or uv rather than an older system Python."
        )
    if path.is_dir():
        raise DatabaseError(f"Database path {path} is a directory; it must be a file path.")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DatabaseError(f"Cannot create database directory {path.parent}: {exc}") from exc

    try:
        conn = sqlite3.connect(path, isolation_level=None)
    except sqlite3.Error as exc:
        raise DatabaseError(f"Cannot open SQLite database at {path}: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.Error as exc:
        conn.close()
        raise DatabaseError(
            f"{path} could not be used as a SQLite database ({exc}). "
            "If it is not a database file, choose a different EI_DATABASE_PATH."
        ) from exc
    return conn


@contextmanager
def open_database(path: Path) -> Generator[sqlite3.Connection, None, None]:
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[sqlite3.Connection, None, None]:
    """Run the block in one transaction; roll back on any exception."""
    conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def load_migrations(directory: Traversable | None = None) -> list[Migration]:
    """Read migration files, sorted by version. Rejects badly named or duplicate versions."""
    source = directory if directory is not None else resources.files(__package__) / "migrations"
    migrations: list[Migration] = []
    seen_numbers: dict[str, str] = {}
    for entry in source.iterdir():
        if not entry.name.endswith(".sql"):
            continue
        match = _MIGRATION_FILE.match(entry.name)
        if not match:
            raise DatabaseError(
                f"Migration file {entry.name!r} must be named NNNN_description.sql "
                "(lowercase letters, digits and underscores)."
            )
        number = match.group(1)
        if number in seen_numbers:
            raise DatabaseError(
                f"Migrations {seen_numbers[number]!r} and {entry.name!r} share number {number}."
            )
        seen_numbers[number] = entry.name
        migrations.append(Migration(entry.name.removesuffix(".sql"), entry.read_text("utf-8")))
    return sorted(migrations, key=lambda m: m.version)


def initialise_database(
    conn: sqlite3.Connection, migrations: Iterable[Migration] | None = None
) -> list[str]:
    """Apply any migrations not yet recorded. Returns the versions applied by this call."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version TEXT PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
    )
    already = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    applied: list[str] = []
    for migration in load_migrations() if migrations is None else migrations:
        if migration.version in already:
            continue
        try:
            # executescript cannot take parameters or run inside transaction(), so the
            # BEGIN is part of the script and the bookkeeping insert joins the same transaction.
            conn.executescript("BEGIN;\n" + migration.sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (migration.version, datetime.now(UTC).isoformat(timespec="seconds")),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise DatabaseError(
                f"Migration {migration.version} failed and was rolled back: {exc}"
            ) from exc
        log.info("migration applied", extra={"version": migration.version})
        applied.append(migration.version)
    return applied


def list_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    )
    return [row[0] for row in rows]
