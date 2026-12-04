from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from email_intelligence.core.errors import DatabaseError
from email_intelligence.storage.database import (
    Migration,
    initialise_database,
    list_tables,
    load_migrations,
    open_database,
    transaction,
)


def test_connect_creates_parent_dir_and_sets_pragmas(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "dir" / "test.db"
    with open_database(db) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.is_file()


def test_initialise_creates_schema_and_is_idempotent(tmp_path: Path) -> None:
    with open_database(tmp_path / "t.db") as conn:
        assert initialise_database(conn) == [
            "0001_initial",
            "0002_core_data_model",
            "0003_parsed_message_headers",
            "0004_thread_segmentation",
            "0005_message_deduplication",
            "0006_entity_extraction",
            "0007_entity_resolution",
        ]
        assert initialise_database(conn) == []
        assert list_tables(conn) == [
            "actions",
            "assertions",
            "entities",
            "entity_aliases",
            "entity_extractions",
            "entity_merge_events",
            "entity_resolution_candidates",
            "entity_resolution_decisions",
            "evidence",
            "extracted_entity_mentions",
            "message_addresses",
            "message_canonicalizations",
            "message_duplicate_candidates",
            "message_recipients",
            "message_relationships",
            "message_segments",
            "messages",
            "model_calls",
            "processing_runs",
            "relationships",
            "schema_migrations",
            "source_documents",
        ]


def test_schema_enforces_types_and_foreign_keys(tmp_path: Path) -> None:
    with open_database(tmp_path / "t.db") as conn:
        initialise_database(conn)
        with pytest.raises(sqlite3.IntegrityError):  # no such document
            conn.execute(
                "INSERT INTO message_segments"
                " (document_id, position, char_start, char_end, raw_text)"
                " VALUES (999, 0, 0, 1, 'x')"
            )
        with pytest.raises(sqlite3.IntegrityError):  # STRICT: text in an INTEGER column
            conn.execute(
                "INSERT INTO source_documents (file_name, relative_path, sha256, size_bytes,"
                " raw_text, ingested_at) VALUES ('f', 'f', 'h', 'big', '', 'now')"
            )


def test_failed_migration_rolls_back_completely(tmp_path: Path) -> None:
    bad = Migration("0002_bad", "CREATE TABLE half_done (x INTEGER);\nNOT VALID SQL;")
    with open_database(tmp_path / "t.db") as conn:
        initialise_database(conn)
        with pytest.raises(DatabaseError, match="0002_bad failed and was rolled back"):
            initialise_database(conn, [*load_migrations(), bad])
        assert "half_done" not in list_tables(conn)
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
        assert versions == [
            "0001_initial",
            "0002_core_data_model",
            "0003_parsed_message_headers",
            "0004_thread_segmentation",
            "0005_message_deduplication",
            "0006_entity_extraction",
            "0007_entity_resolution",
        ]
        assert not conn.in_transaction


def test_transaction_rolls_back_on_error(tmp_path: Path) -> None:
    with open_database(tmp_path / "t.db") as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        with pytest.raises(RuntimeError), transaction(conn):
            conn.execute("INSERT INTO t VALUES (1)")
            raise RuntimeError("stop")
        assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_badly_named_migration_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "1_initial.sql").write_text("")
    with pytest.raises(DatabaseError, match=r"NNNN_description\.sql"):
        load_migrations(tmp_path)


def test_duplicate_migration_numbers_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("")
    (tmp_path / "0001_b.sql").write_text("")
    with pytest.raises(DatabaseError, match="share number 0001"):
        load_migrations(tmp_path)


def test_directory_path_gives_clear_error(tmp_path: Path) -> None:
    with pytest.raises(DatabaseError, match="is a directory"):
        open_database(tmp_path).__enter__()


def test_non_database_file_gives_clear_error(tmp_path: Path) -> None:
    junk = tmp_path / "notes.db"
    junk.write_text("this is not sqlite" * 100)
    with pytest.raises(DatabaseError, match="could not be used as a SQLite database"):
        open_database(junk).__enter__()
