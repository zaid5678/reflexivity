"""Erase one source message together with every fact derived from it.

The schema makes assertions, relationships and source documents append-only through
triggers. Erasure is the one sanctioned exception: it runs inside a single transaction,
temporarily drops those triggers, removes derived rows, and recreates the triggers before
committing. If anything fails, the whole erasure rolls back and the triggers are untouched.

Removed: the message and its segment/recipient/address rows, assertions and evidence and
relationships sourced from it, actions, LLM extraction rows that cite it, graph entities
that were created only from it (their mention lists are scrubbed otherwise), and message
relationships/canonicalisations that touch it.

Not removed: the raw source document when it holds other messages. Its text is immutable by
design, so the erased passage stays in ``source_documents.raw_text`` and this is reported as
a remaining exposure. A full fix needs a redaction step that rewrites the document, which is
out of scope here.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from email_intelligence.storage.repository import Repository

_APPEND_ONLY_TRIGGERS = (
    "assertions_no_delete",
    "relationships_no_delete",
    "source_documents_no_delete",
)


@dataclass
class ErasureReport:
    message_id: str
    document_id: str
    document_deleted: bool
    assertions_deleted: int = 0
    evidence_deleted: int = 0
    relationships_deleted: int = 0
    entities_deleted: list[str] = field(default_factory=list)
    entities_scrubbed: int = 0
    remaining_exposure: list[str] = field(default_factory=list)


@dataclass
class _DroppedTrigger:
    name: str
    sql: str


def _drop_append_only_triggers(connection: sqlite3.Connection) -> list[_DroppedTrigger]:
    dropped: list[_DroppedTrigger] = []
    for name in _APPEND_ONLY_TRIGGERS:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (name,)
        ).fetchone()
        if row is not None:
            dropped.append(_DroppedTrigger(name, row[0]))
            connection.execute(f"DROP TRIGGER {name}")
    return dropped


def _restore_triggers(connection: sqlite3.Connection, dropped: list[_DroppedTrigger]) -> None:
    for trigger in dropped:
        connection.execute(trigger.sql)


def _scrub_entities(
    connection: sqlite3.Connection, message_id: str, report: ErasureReport
) -> None:
    rows = connection.execute(
        "SELECT entity_id, metadata_json FROM entities WHERE metadata_json LIKE ?",
        (f"%{message_id}%",),
    ).fetchall()
    for entity_id, metadata_text in rows:
        metadata = json.loads(metadata_text)
        mentions = [mid for mid in metadata.get("mention_message_ids", []) if mid != message_id]
        if not mentions and metadata.get("extractor") == "rules-v1":
            connection.execute("SAVEPOINT erase_entity")
            try:
                connection.execute("DELETE FROM entities WHERE entity_id = ?", (entity_id,))
            except sqlite3.IntegrityError:
                # Still the subject or object of another message's assertion: keep it.
                connection.execute("ROLLBACK TO SAVEPOINT erase_entity")
                report.remaining_exposure.append(
                    f"Entity {entity_id} kept: still referenced by other assertions."
                )
            else:
                report.entities_deleted.append(entity_id)
            connection.execute("RELEASE SAVEPOINT erase_entity")
        else:
            metadata["mention_message_ids"] = mentions
            metadata["mention_count"] = len(mentions)
            connection.execute(
                "UPDATE entities SET metadata_json = ? WHERE entity_id = ?",
                (json.dumps(metadata, sort_keys=True, separators=(",", ":")), entity_id),
            )
            report.entities_scrubbed += 1


def erase_message(repository: Repository, message_id: str) -> ErasureReport:
    """Erase one message and everything derived from it, atomically."""
    connection = repository._connection
    row = connection.execute(
        "SELECT document_id FROM messages WHERE message_id = ?", (message_id,)
    ).fetchone()
    if row is None:
        raise KeyError(f"Message {message_id!r} does not exist.")
    document_id = row[0]

    dependants = connection.execute(
        """
        SELECT message_id FROM message_canonicalizations
        WHERE canonical_message_id = ? AND message_id <> ?
        """,
        (message_id, message_id),
    ).fetchall()
    if dependants:
        raise ValueError(
            f"Message {message_id!r} is the canonical copy for {len(dependants)} other "
            "occurrence(s); re-canonicalise them before erasing it."
        )

    other_messages = connection.execute(
        "SELECT COUNT(*) FROM messages WHERE document_id = ? AND message_id <> ?",
        (document_id, message_id),
    ).fetchone()[0]
    document_deleted = other_messages == 0
    report = ErasureReport(
        message_id=message_id, document_id=document_id, document_deleted=document_deleted
    )
    if not document_deleted:
        report.remaining_exposure.append(
            f"Document {document_id} still contains the erased text in raw_text because "
            f"{other_messages} other message(s) share it; redaction is not implemented."
        )

    connection.execute("BEGIN IMMEDIATE")
    dropped: list[_DroppedTrigger] = []
    try:
        dropped = _drop_append_only_triggers(connection)
        assertion_ids = [
            r[0]
            for r in connection.execute(
                "SELECT assertion_id FROM assertions WHERE source_message_id = ?", (message_id,)
            )
        ]
        for assertion_id in assertion_ids:
            report.relationships_deleted += connection.execute(
                "DELETE FROM relationships WHERE assertion_id = ?", (assertion_id,)
            ).rowcount
            report.evidence_deleted += connection.execute(
                "DELETE FROM evidence WHERE assertion_id = ?", (assertion_id,)
            ).rowcount
        report.evidence_deleted += connection.execute(
            "DELETE FROM evidence WHERE message_id = ?", (message_id,)
        ).rowcount
        report.assertions_deleted = connection.execute(
            "DELETE FROM assertions WHERE source_message_id = ?", (message_id,)
        ).rowcount
        connection.execute("DELETE FROM actions WHERE source_message_id = ?", (message_id,))
        connection.execute(
            "DELETE FROM extracted_entity_mentions WHERE message_id = ? "
            "OR canonical_message_id = ?",
            (message_id, message_id),
        )
        connection.execute(
            "DELETE FROM entity_extractions WHERE canonical_message_id = ?", (message_id,)
        )
        _scrub_entities(connection, message_id, report)
        connection.execute(
            "DELETE FROM message_canonicalizations WHERE canonical_message_id = ?",
            (message_id,),
        )
        connection.execute(
            "DELETE FROM message_duplicate_candidates WHERE message_id = ? "
            "OR matched_message_id = ?",
            (message_id, message_id),
        )
        if document_deleted:
            # Tables that reference the document with RESTRICT must be emptied first.
            for table in ("message_relationships", "extracted_entity_mentions",
                          "message_duplicate_candidates"):
                connection.execute(f"DELETE FROM {table} WHERE document_id = ?", (document_id,))
            connection.execute("DELETE FROM source_documents WHERE document_id = ?", (document_id,))
        else:
            connection.execute("DELETE FROM messages WHERE message_id = ?", (message_id,))
        _restore_triggers(connection, dropped)
        dropped = []
        connection.execute("COMMIT")
    except BaseException:
        if dropped:
            _restore_triggers(connection, dropped)
        connection.execute("ROLLBACK")
        raise
    return report
