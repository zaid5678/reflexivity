"""Persistence operations for validated core records."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from email_intelligence.deduplication.models import (
    CanonicalAssignment,
    DuplicateCandidate,
)
from email_intelligence.extraction.models import EntityExtractionOutput, EntityMention
from email_intelligence.models import (
    Action,
    Assertion,
    Document,
    Entity,
    EntityAlias,
    EntityMergeEvent,
    EntityResolutionCandidate,
    EntityResolutionDecision,
    Evidence,
    Message,
    MessageAddress,
    MessageRelationship,
    ModelCall,
    ProcessingRun,
    Relationship,
    ResolutionOutcome,
)
from email_intelligence.storage.database import transaction


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _enum_value(value: StrEnum | str) -> str:
    return value.value if isinstance(value, StrEnum) else value


def _json_text(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@contextmanager
def _atomic_write(connection: sqlite3.Connection) -> Generator[None, None, None]:
    if not connection.in_transaction:
        with transaction(connection):
            yield
        return

    savepoint = "email_intelligence_repository_write"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        yield
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")


class Repository:
    """Insert and retrieve domain records using a caller-owned SQLite connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def atomic(self) -> Generator[None, None, None]:
        """Group repository operations into one transaction or nested savepoint."""
        with _atomic_write(self._connection):
            yield

    def add_document(self, document: Document) -> None:
        self._connection.execute(
            """
            INSERT INTO source_documents (
                document_id, file_name, relative_path, mailbox_owner, folder_hint,
                sha256, size_bytes, raw_text, ingested_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document.document_id,
                document.file_name,
                document.relative_path,
                document.mailbox_owner,
                document.folder_hint,
                document.sha256,
                document.size_bytes,
                document.raw_text,
                document.ingested_at.isoformat(),
                _json_text(document.metadata),
            ),
        )

    def update_entity_resolution_candidate_decision(
        self,
        candidate_id: str,
        *,
        outcome: ResolutionOutcome,
        rationale: str,
        updated_at: str,
    ) -> None:
        cursor = self._connection.execute(
            """
            UPDATE entity_resolution_candidates
            SET outcome = ?, rationale = ?, updated_at = ?
            WHERE candidate_id = ?
            """,
            (outcome.value, rationale, updated_at, candidate_id),
        )
        if cursor.rowcount != 1:
            raise KeyError(f"Resolution candidate {candidate_id!r} does not exist")

    def get_document(self, document_id: str) -> Document | None:
        row = self._connection.execute(
            """
            SELECT document_id, file_name, relative_path, mailbox_owner, folder_hint,
                   sha256, size_bytes, raw_text, ingested_at, metadata_json
            FROM source_documents WHERE document_id = ?
            """,
            (document_id,),
        ).fetchone()
        if row is None:
            return None
        return Document(
            document_id=row["document_id"],
            file_name=row["file_name"],
            relative_path=row["relative_path"],
            mailbox_owner=row["mailbox_owner"],
            folder_hint=row["folder_hint"],
            sha256=row["sha256"],
            size_bytes=row["size_bytes"],
            raw_text=row["raw_text"],
            ingested_at=row["ingested_at"],
            metadata=json.loads(row["metadata_json"]),
        )

    def count_documents(self) -> int:
        row = self._connection.execute("SELECT count(*) FROM source_documents").fetchone()
        return int(row[0])

    def add_message(self, message: Message) -> None:
        with _atomic_write(self._connection):
            self._connection.execute(
                """
                INSERT INTO messages (
                    message_id, document_id, segment_id, sender, sender_entity_id,
                    subject, sent_at, date_raw, rfc_message_id, body, body_hash,
                    authored_body, quoted_body, is_quoted, segmentation_confidence,
                    thread_id, message_type, processing_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message.message_id,
                    message.document_id,
                    message.segment_id,
                    message.sender,
                    message.sender_entity_id,
                    message.subject,
                    _iso(message.sent_at),
                    message.date_raw,
                    message.rfc_message_id,
                    message.body,
                    message.body_hash,
                    message.authored_body,
                    message.quoted_body,
                    int(message.is_quoted),
                    _enum_value(message.segmentation_confidence),
                    message.thread_id,
                    message.message_type,
                    _enum_value(message.processing_status),
                ),
            )
            self._connection.executemany(
                """
                INSERT INTO message_recipients (message_id, position, recipient_text)
                VALUES (?, ?, ?)
                """,
                [
                    (message.message_id, position, recipient)
                    for position, recipient in enumerate(message.recipients)
                ],
            )
            self._write_message_addresses(message)

    def _write_message_addresses(self, message: Message) -> None:
        addresses = list(message.addresses)
        for field, values in (("cc", message.cc), ("bcc", message.bcc)):
            if not any(address.field == field for address in addresses):
                addresses.extend(
                    MessageAddress(field=field, original_value=value)
                    for value in values
                    if value.strip()
                )
        addresses_by_field: dict[str, int] = {}
        for address in addresses:
            position = addresses_by_field.get(address.field, 0)
            self._connection.execute(
                """
                INSERT INTO message_addresses (
                    message_id, field, position, original_value,
                    normalized_email, display_name
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    message.message_id,
                    address.field,
                    position,
                    address.original_value,
                    address.normalized_email,
                    address.display_name,
                ),
            )
            addresses_by_field[address.field] = position + 1

    def update_parsed_message(self, message: Message) -> None:
        """Refresh parser-derived fields without changing entity resolution or status."""
        with _atomic_write(self._connection):
            cursor = self._connection.execute(
                """
                UPDATE messages
                SET sender = ?, subject = ?, sent_at = ?, date_raw = ?,
                    rfc_message_id = ?, body = ?, body_hash = ?, authored_body = ?,
                    quoted_body = ?, is_quoted = ?, segmentation_confidence = ?,
                    message_type = ?
                WHERE message_id = ?
                """,
                (
                    message.sender,
                    message.subject,
                    _iso(message.sent_at),
                    message.date_raw,
                    message.rfc_message_id,
                    message.body,
                    message.body_hash,
                    message.authored_body,
                    message.quoted_body,
                    int(message.is_quoted),
                    _enum_value(message.segmentation_confidence),
                    message.message_type,
                    message.message_id,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"Message {message.message_id!r} does not exist")
            self._connection.execute(
                "DELETE FROM message_recipients WHERE message_id = ?", (message.message_id,)
            )
            self._connection.executemany(
                """
                INSERT INTO message_recipients (message_id, position, recipient_text)
                VALUES (?, ?, ?)
                """,
                [
                    (message.message_id, position, recipient)
                    for position, recipient in enumerate(message.recipients)
                ],
            )
            self._connection.execute(
                "DELETE FROM message_addresses WHERE message_id = ?", (message.message_id,)
            )
            self._write_message_addresses(message)

    def add_message_segment(
        self,
        message: Message,
        *,
        position: int,
        character_start: int,
        character_end: int,
        raw_text: str,
    ) -> None:
        """Persist a source span and its parsed message as one atomic operation."""
        with _atomic_write(self._connection):
            document = self._connection.execute(
                "SELECT id, raw_text FROM source_documents WHERE document_id = ?",
                (message.document_id,),
            ).fetchone()
            if document is None:
                raise KeyError(f"Document {message.document_id!r} does not exist")
            if (
                character_start < 0
                or character_end <= character_start
                or document["raw_text"][character_start:character_end] != raw_text
            ):
                raise ValueError("message segment must match its source document span")
            segment = self._connection.execute(
                """
                SELECT id, char_start, char_end, raw_text FROM message_segments
                WHERE document_id = ? AND position = ?
                """,
                (document["id"], position),
            ).fetchone()
            if segment is None:
                cursor = self._connection.execute(
                    """
                    INSERT INTO message_segments (
                        document_id, position, char_start, char_end, raw_text
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (document["id"], position, character_start, character_end, raw_text),
                )
                segment_id = cursor.lastrowid
            else:
                if (
                    segment["char_start"] != character_start
                    or segment["char_end"] != character_end
                    or segment["raw_text"] != raw_text
                ):
                    raise ValueError("stored message segment does not match parsed source span")
                segment_id = segment["id"]
            self.add_message(message.model_copy(update={"segment_id": segment_id}))

    def replace_message_relationships(
        self,
        document_id: str,
        relationships: list[MessageRelationship],
    ) -> None:
        """Replace one document's derived thread edges atomically."""
        if any(relationship.document_id != document_id for relationship in relationships):
            raise ValueError("all message relationships must belong to the supplied document")
        with _atomic_write(self._connection):
            self._connection.execute(
                "DELETE FROM message_relationships WHERE document_id = ?", (document_id,)
            )
            self._connection.executemany(
                """
                INSERT INTO message_relationships (
                    relationship_id, document_id, relationship_type, source_message_id,
                    target_message_id, character_start, character_end, confidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        relationship.relationship_id,
                        relationship.document_id,
                        _enum_value(relationship.relationship_type),
                        relationship.source_message_id,
                        relationship.target_message_id,
                        relationship.character_start,
                        relationship.character_end,
                        _enum_value(relationship.confidence),
                    )
                    for relationship in relationships
                ],
            )

    def get_message(self, message_id: str) -> Message | None:
        row = self._connection.execute(
            "SELECT * FROM messages WHERE message_id = ?", (message_id,)
        ).fetchone()
        if row is None:
            return None
        recipients = self._connection.execute(
            """
            SELECT recipient_text FROM message_recipients
            WHERE message_id = ? ORDER BY position
            """,
            (message_id,),
        )
        cc = self._connection.execute(
            """
            SELECT original_value FROM message_addresses
            WHERE message_id = ? AND field = 'cc' ORDER BY position
            """,
            (message_id,),
        )
        bcc = self._connection.execute(
            """
            SELECT original_value FROM message_addresses
            WHERE message_id = ? AND field = 'bcc' ORDER BY position
            """,
            (message_id,),
        )
        addresses = self._connection.execute(
            """
            SELECT field, original_value, normalized_email, display_name
            FROM message_addresses WHERE message_id = ?
            ORDER BY CASE field
                WHEN 'sender' THEN 0 WHEN 'to' THEN 1 WHEN 'cc' THEN 2 ELSE 3
            END, position
            """,
            (message_id,),
        )
        return Message(
            message_id=row["message_id"],
            document_id=row["document_id"],
            segment_id=row["segment_id"],
            sender=row["sender"],
            sender_entity_id=row["sender_entity_id"],
            recipients=[recipient[0] for recipient in recipients],
            cc=[recipient[0] for recipient in cc],
            bcc=[recipient[0] for recipient in bcc],
            subject=row["subject"],
            sent_at=row["sent_at"],
            date_raw=row["date_raw"],
            rfc_message_id=row["rfc_message_id"],
            body=row["body"],
            authored_body=row["authored_body"],
            quoted_body=row["quoted_body"],
            is_quoted=bool(row["is_quoted"]),
            segmentation_confidence=row["segmentation_confidence"],
            addresses=[
                MessageAddress(
                    field=address["field"],
                    original_value=address["original_value"],
                    normalized_email=address["normalized_email"],
                    display_name=address["display_name"],
                )
                for address in addresses
            ],
            body_hash=row["body_hash"],
            thread_id=row["thread_id"],
            message_type=row["message_type"],
            processing_status=row["processing_status"],
        )

    def list_messages(self) -> list[Message]:
        """Return all message occurrences in deterministic ID order."""
        message_ids = self._connection.execute(
            "SELECT message_id FROM messages ORDER BY message_id"
        )
        messages: list[Message] = []
        for row in message_ids:
            message = self.get_message(row["message_id"])
            if message is None:
                raise RuntimeError("A message disappeared while listing stored messages.")
            messages.append(message)
        return messages

    def list_canonical_messages(self, *, limit: int | None = None) -> list[Message]:
        """Return one message occurrence per persisted canonical-message group."""
        query = """
            SELECT message_id
            FROM message_canonicalizations
            WHERE message_id = canonical_message_id
            ORDER BY message_id
        """
        parameters: tuple[int, ...] = ()
        if limit is not None:
            if limit < 1:
                raise ValueError("limit must be at least one")
            query += " LIMIT ?"
            parameters = (limit,)
        rows = self._connection.execute(query, parameters)
        messages: list[Message] = []
        for row in rows:
            message = self.get_message(row["message_id"])
            if message is None:
                raise RuntimeError("A canonical message disappeared while listing messages.")
            messages.append(message)
        return messages

    def get_cached_entity_extraction(self, cache_key: str) -> dict[str, str] | None:
        row = self._connection.execute(
            """
            SELECT extraction_id, canonical_message_id, provider, model,
                   input_hash, result_json
            FROM entity_extractions WHERE cache_key = ?
            """,
            (cache_key,),
        ).fetchone()
        return dict(row) if row is not None else None

    def add_entity_extraction(
        self,
        *,
        extraction_id: str,
        cache_key: str,
        message: Message,
        provider: str,
        model: str,
        input_hash: str,
        output: EntityExtractionOutput,
        mentions: list[EntityMention],
        created_at: str,
    ) -> None:
        """Persist a validated extraction and its source-grounded mentions."""
        if any(
            mention.message_id != message.message_id
            or mention.document_id != message.document_id
            or message.body[mention.character_start : mention.character_end]
            != mention.source_quote
            for mention in mentions
        ):
            raise ValueError("entity mentions must match the canonical message source")
        with _atomic_write(self._connection):
            cursor = self._connection.execute(
                """
                INSERT INTO entity_extractions (
                    extraction_id, cache_key, canonical_message_id, provider, model,
                    input_hash, result_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO NOTHING
                """,
                (
                    extraction_id,
                    cache_key,
                    message.message_id,
                    provider,
                    model,
                    input_hash,
                    output.model_dump_json(),
                    created_at,
                ),
            )
            if cursor.rowcount == 0:
                return
            self._connection.executemany(
                """
                INSERT INTO extracted_entity_mentions (
                    mention_id, extraction_id, canonical_message_id, message_id,
                    document_id, mentioned_name, entity_type, alternative_types_json,
                    source_quote, character_start, character_end,
                    extraction_confidence, contextual_information
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        mention.mention_id,
                        extraction_id,
                        message.message_id,
                        mention.message_id,
                        mention.document_id,
                        mention.mentioned_name,
                        mention.entity_type,
                        json.dumps(mention.alternative_types, separators=(",", ":")),
                        mention.source_quote,
                        mention.character_start,
                        mention.character_end,
                        mention.extraction_confidence,
                        mention.contextual_information,
                    )
                    for mention in mentions
                ],
            )

    def replace_deduplication(
        self,
        assignments: list[CanonicalAssignment],
        candidates: list[DuplicateCandidate],
    ) -> None:
        """Replace derived canonical links and candidate matches atomically."""
        assignment_ids = {assignment.message_id for assignment in assignments}
        if any(
            assignment.canonical_message_id not in assignment_ids
            for assignment in assignments
        ):
            raise ValueError("each canonical message must have a canonical assignment")
        if any(
            candidate.message_id >= candidate.matched_message_id
            for candidate in candidates
        ):
            raise ValueError("duplicate candidate message IDs must be in sorted order")
        with _atomic_write(self._connection):
            self._connection.execute("DELETE FROM message_duplicate_candidates")
            self._connection.execute("DELETE FROM message_canonicalizations")
            self._connection.executemany(
                """
                INSERT INTO message_canonicalizations (
                    message_id, canonical_message_id, matching_strategy,
                    confidence, automatically_merged
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        assignment.message_id,
                        assignment.canonical_message_id,
                        (
                            assignment.matching_strategy.value
                            if assignment.matching_strategy is not None
                            else None
                        ),
                        assignment.confidence,
                        int(assignment.automatically_merged),
                    )
                    for assignment in assignments
                ],
            )
            self._connection.executemany(
                """
                INSERT INTO message_duplicate_candidates (
                    candidate_id, message_id, document_id, matched_message_id,
                    matched_document_id, matching_strategy, confidence,
                    canonical_message_id, automatically_merged
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        candidate.candidate_id,
                        candidate.message_id,
                        candidate.document_id,
                        candidate.matched_message_id,
                        candidate.matched_document_id,
                        candidate.matching_strategy.value,
                        candidate.confidence,
                        candidate.canonical_message_id,
                        int(candidate.automatically_merged),
                    )
                    for candidate in candidates
                ],
            )

    def add_entity(self, entity: Entity) -> None:
        with _atomic_write(self._connection):
            self._connection.execute(
                """
                INSERT INTO entities (entity_id, entity_type, canonical_name, metadata_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    entity.entity_id,
                    entity.entity_type,
                    entity.canonical_name,
                    _json_text(entity.metadata),
                ),
            )
            for position, alias_text in enumerate(entity.aliases):
                alias = EntityAlias(
                    entity_id=entity.entity_id,
                    alias_text=alias_text,
                )
                self._insert_entity_alias(alias, position)

    def add_entity_alias(self, alias: EntityAlias) -> None:
        with _atomic_write(self._connection):
            row = self._connection.execute(
                "SELECT coalesce(max(position), -1) + 1 FROM entity_aliases WHERE entity_id = ?",
                (alias.entity_id,),
            ).fetchone()
            position = row[0]
            self._insert_entity_alias(alias, position)

    def _insert_entity_alias(self, alias: EntityAlias, position: int) -> None:
        self._connection.execute(
            """
            INSERT INTO entity_aliases (
                alias_id, entity_id, alias_text, normalized_alias, alias_type,
                source_message_id, created_at, position
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alias.alias_id,
                alias.entity_id,
                alias.alias_text,
                alias.normalized_alias,
                _enum_value(alias.alias_type),
                alias.source_message_id,
                alias.created_at.isoformat(),
                position,
            ),
        )

    def get_entity(self, entity_id: str) -> Entity | None:
        row = self._connection.execute(
            "SELECT * FROM entities WHERE entity_id = ?", (entity_id,)
        ).fetchone()
        if row is None:
            return None
        aliases = self._connection.execute(
            "SELECT alias_text FROM entity_aliases WHERE entity_id = ? ORDER BY position",
            (entity_id,),
        )
        return Entity(
            entity_id=row["entity_id"],
            entity_type=row["entity_type"],
            canonical_name=row["canonical_name"],
            aliases=[alias[0] for alias in aliases],
            metadata=json.loads(row["metadata_json"]),
        )

    def list_entities(self) -> list[Entity]:
        rows = self._connection.execute("SELECT entity_id FROM entities ORDER BY entity_id")
        entities: list[Entity] = []
        for row in rows:
            entity = self.get_entity(row["entity_id"])
            if entity is None:
                raise RuntimeError("An entity disappeared while listing entities.")
            entities.append(entity)
        return entities

    def list_entity_aliases(self, entity_id: str) -> list[EntityAlias]:
        rows = self._connection.execute(
            """
            SELECT * FROM entity_aliases WHERE entity_id = ?
            ORDER BY position, alias_id
            """,
            (entity_id,),
        )
        return [
            EntityAlias(
                alias_id=row["alias_id"],
                entity_id=row["entity_id"],
                alias_text=row["alias_text"],
                normalized_alias=row["normalized_alias"],
                alias_type=row["alias_type"],
                source_message_id=row["source_message_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def list_canonical_entity_aliases(self, entity_id: str) -> list[EntityAlias]:
        """Return source-preserving aliases for every record in a logical entity group."""
        canonical_id = self.canonical_entity_id(entity_id)
        aliases = []
        for entity in self.list_entities():
            if self.canonical_entity_id(entity.entity_id) == canonical_id:
                aliases.extend(self.list_entity_aliases(entity.entity_id))
        return aliases

    def save_entity_resolution_candidate(
        self,
        candidate: EntityResolutionCandidate,
        *,
        updated_at: str,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO entity_resolution_candidates (
                candidate_id, entity_a_id, entity_b_id, outcome, confidence,
                name_similarity, context_similarity, matching_signals_json,
                rationale, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(candidate_id) DO UPDATE SET
                outcome = excluded.outcome,
                confidence = excluded.confidence,
                name_similarity = excluded.name_similarity,
                context_similarity = excluded.context_similarity,
                matching_signals_json = excluded.matching_signals_json,
                rationale = excluded.rationale,
                updated_at = excluded.updated_at
            """,
            (
                candidate.candidate_id,
                candidate.entity_a_id,
                candidate.entity_b_id,
                candidate.outcome.value,
                candidate.confidence,
                candidate.name_similarity,
                candidate.context_similarity,
                json.dumps(candidate.matching_signals, separators=(",", ":")),
                candidate.rationale,
                updated_at,
            ),
        )

    def get_entity_resolution_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            "SELECT * FROM entity_resolution_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_entity_resolution_decisions(
        self,
        candidate_id: str,
    ) -> list[EntityResolutionDecision]:
        rows = self._connection.execute(
            """
            SELECT * FROM entity_resolution_decisions
            WHERE candidate_id = ? ORDER BY rowid
            """,
            (candidate_id,),
        )
        return [
            EntityResolutionDecision(
                decision_id=row["decision_id"],
                candidate_id=row["candidate_id"],
                entity_a_id=row["entity_a_id"],
                entity_b_id=row["entity_b_id"],
                outcome=row["outcome"],
                decision_source=row["decision_source"],
                decided_by=row["decided_by"],
                rationale=row["rationale"],
                decided_at=row["decided_at"],
            )
            for row in rows
        ]

    def add_entity_resolution_decision(
        self,
        decision: EntityResolutionDecision,
    ) -> None:
        candidate = self.get_entity_resolution_candidate(decision.candidate_id)
        if candidate is None:
            raise KeyError(f"Resolution candidate {decision.candidate_id!r} does not exist")
        if (
            candidate["entity_a_id"] != decision.entity_a_id
            or candidate["entity_b_id"] != decision.entity_b_id
        ):
            raise ValueError("resolution decision endpoints do not match the candidate")
        self._connection.execute(
            """
            INSERT INTO entity_resolution_decisions (
                decision_id, candidate_id, entity_a_id, entity_b_id, outcome,
                decision_source, decided_by, rationale, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                decision.decision_id,
                decision.candidate_id,
                decision.entity_a_id,
                decision.entity_b_id,
                decision.outcome.value,
                decision.decision_source,
                decision.decided_by,
                decision.rationale,
                decision.decided_at.isoformat(),
            ),
        )

    def add_entity_merge_event(self, event: EntityMergeEvent) -> None:
        self._connection.execute(
            """
            INSERT INTO entity_merge_events (
                event_id, merge_id, source_entity_id, canonical_entity_id, action,
                actor, reason, resolution_decision_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.merge_id,
                event.source_entity_id,
                event.canonical_entity_id,
                event.action,
                event.actor,
                event.reason,
                event.resolution_decision_id,
                event.created_at.isoformat(),
            ),
        )

    def active_entity_merge_events(self) -> list[EntityMergeEvent]:
        rows = self._connection.execute(
            """
            SELECT event_id, merge_id, source_entity_id, canonical_entity_id, action,
                   actor, reason, resolution_decision_id, created_at
            FROM entity_merge_events AS events
            WHERE event_sequence = (
                SELECT max(latest.event_sequence)
                FROM entity_merge_events AS latest
                WHERE latest.merge_id = events.merge_id
            )
              AND action = 'MERGE'
            ORDER BY event_sequence
            """
        )
        return [
            EntityMergeEvent(
                event_id=row["event_id"],
                merge_id=row["merge_id"],
                source_entity_id=row["source_entity_id"],
                canonical_entity_id=row["canonical_entity_id"],
                action=row["action"],
                actor=row["actor"],
                reason=row["reason"],
                resolution_decision_id=row["resolution_decision_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def canonical_entity_id(self, entity_id: str) -> str:
        if self.get_entity(entity_id) is None:
            raise KeyError(f"Entity {entity_id!r} does not exist")
        redirects = {
            event.source_entity_id: event.canonical_entity_id
            for event in self.active_entity_merge_events()
        }
        visited: set[str] = set()
        current = entity_id
        while current in redirects:
            if current in visited:
                raise RuntimeError("Active entity merge history contains a cycle.")
            visited.add(current)
            current = redirects[current]
        return current

    def entity_merge_history(self, merge_id: str) -> list[EntityMergeEvent]:
        rows = self._connection.execute(
            """
            SELECT event_id, merge_id, source_entity_id, canonical_entity_id, action,
                   actor, reason, resolution_decision_id, created_at
            FROM entity_merge_events WHERE merge_id = ? ORDER BY event_sequence
            """,
            (merge_id,),
        )
        return [
            EntityMergeEvent(
                event_id=row["event_id"],
                merge_id=row["merge_id"],
                source_entity_id=row["source_entity_id"],
                canonical_entity_id=row["canonical_entity_id"],
                action=row["action"],
                actor=row["actor"],
                reason=row["reason"],
                resolution_decision_id=row["resolution_decision_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def list_entity_resolution_candidates(self) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT * FROM entity_resolution_candidates
            ORDER BY confidence DESC, candidate_id
            """
        )
        return [dict(row) for row in rows]

    def get_entity_alias(self, alias_id: str) -> EntityAlias | None:
        row = self._connection.execute(
            "SELECT * FROM entity_aliases WHERE alias_id = ?", (alias_id,)
        ).fetchone()
        if row is None:
            return None
        return EntityAlias(
            alias_id=row["alias_id"],
            entity_id=row["entity_id"],
            alias_text=row["alias_text"],
            normalized_alias=row["normalized_alias"],
            alias_type=row["alias_type"],
            source_message_id=row["source_message_id"],
            created_at=row["created_at"],
        )

    def add_assertion(self, assertion: Assertion) -> None:
        self._connection.execute(
            """
            INSERT INTO assertions (
                assertion_id, subject_entity_id, predicate, object_value,
                object_entity_id, value_qualifier, polarity, certainty,
                epistemic_status, temporal_status, valid_from, valid_to, asserted_at,
                source_message_id, extraction_confidence, supersedes_assertion_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                assertion.assertion_id,
                assertion.subject_entity_id,
                assertion.predicate,
                assertion.object_value,
                assertion.object_entity_id,
                _enum_value(assertion.value_qualifier),
                int(assertion.polarity),
                assertion.certainty,
                _enum_value(assertion.epistemic_status),
                _enum_value(assertion.temporal_status),
                _iso(assertion.valid_from),
                _iso(assertion.valid_to),
                assertion.asserted_at.isoformat(),
                assertion.source_message_id,
                assertion.extraction_confidence,
                assertion.supersedes_assertion_id,
            ),
        )

    def get_assertion(self, assertion_id: str) -> Assertion | None:
        row = self._connection.execute(
            "SELECT * FROM assertions WHERE assertion_id = ?", (assertion_id,)
        ).fetchone()
        if row is None:
            return None
        return Assertion(
            assertion_id=row["assertion_id"],
            subject_entity_id=row["subject_entity_id"],
            predicate=row["predicate"],
            object_value=row["object_value"],
            object_entity_id=row["object_entity_id"],
            value_qualifier=row["value_qualifier"],
            polarity=bool(row["polarity"]),
            certainty=row["certainty"],
            epistemic_status=row["epistemic_status"],
            temporal_status=row["temporal_status"],
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            asserted_at=row["asserted_at"],
            source_message_id=row["source_message_id"],
            extraction_confidence=row["extraction_confidence"],
            supersedes_assertion_id=row["supersedes_assertion_id"],
        )
    def list_assertions_for_message(self, message_id: str) -> list[Assertion]:
        rows = self._connection.execute(
            "SELECT assertion_id FROM assertions WHERE source_message_id = ? ORDER BY assertion_id",
            (message_id,),
        ).fetchall()
        return [self.get_assertion(row["assertion_id"]) for row in rows if self.get_assertion(row["assertion_id"]) is not None]  # type: ignore[misc]


    def add_relationship(self, relationship: Relationship) -> None:
        self._connection.execute(
            """
            INSERT INTO relationships (
                relationship_id, assertion_id, subject_entity_id, predicate,
                object_entity_id
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                relationship.relationship_id,
                relationship.assertion_id,
                relationship.subject_entity_id,
                relationship.predicate,
                relationship.object_entity_id,
            ),
        )

    def get_relationship(self, relationship_id: str) -> Relationship | None:
        row = self._connection.execute(
            "SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)
        ).fetchone()
        if row is None:
            return None
        return Relationship(
            relationship_id=row["relationship_id"],
            assertion_id=row["assertion_id"],
            subject_entity_id=row["subject_entity_id"],
            predicate=row["predicate"],
            object_entity_id=row["object_entity_id"],
        )

    def add_evidence(self, evidence: Evidence) -> None:
        self._connection.execute(
            """
            INSERT INTO evidence (
                evidence_id, document_id, message_id, exact_quote, character_start,
                character_end, assertion_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evidence.evidence_id,
                evidence.document_id,
                evidence.message_id,
                evidence.exact_quote,
                evidence.character_start,
                evidence.character_end,
                evidence.assertion_id,
            ),
        )

    def list_evidence_for_assertion(self, assertion_id: str) -> list[Evidence]:
        rows = self._connection.execute(
            "SELECT evidence_id FROM evidence WHERE assertion_id = ? ORDER BY evidence_id",
            (assertion_id,),
        ).fetchall()
        found = [self.get_evidence(row["evidence_id"]) for row in rows]
        return [item for item in found if item is not None]

    def get_evidence(self, evidence_id: str) -> Evidence | None:
        row = self._connection.execute(
            "SELECT * FROM evidence WHERE evidence_id = ?", (evidence_id,)
        ).fetchone()
        if row is None:
            return None
        return Evidence(
            evidence_id=row["evidence_id"],
            document_id=row["document_id"],
            message_id=row["message_id"],
            exact_quote=row["exact_quote"],
            character_start=row["character_start"],
            character_end=row["character_end"],
            assertion_id=row["assertion_id"],
        )

    def add_action(self, action: Action) -> None:
        self._connection.execute(
            """
            INSERT INTO actions (
                action_id, description, responsible_entity_id, responsibility_type,
                status, deadline, deadline_status, completed_at, source_message_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action.action_id,
                action.description,
                action.responsible_entity_id,
                _enum_value(action.responsibility_type),
                _enum_value(action.status),
                _iso(action.deadline),
                _enum_value(action.deadline_status),
                _iso(action.completed_at),
                action.source_message_id,
            ),
        )

    def get_action(self, action_id: str) -> Action | None:
        row = self._connection.execute(
            "SELECT * FROM actions WHERE action_id = ?", (action_id,)
        ).fetchone()
        if row is None:
            return None
        return Action(
            action_id=row["action_id"],
            description=row["description"],
            responsible_entity_id=row["responsible_entity_id"],
            responsibility_type=row["responsibility_type"],
            status=row["status"],
            deadline=row["deadline"],
            deadline_status=row["deadline_status"],
            completed_at=row["completed_at"],
            source_message_id=row["source_message_id"],
        )

    def add_processing_run(self, run: ProcessingRun) -> None:
        self._connection.execute(
            """
            INSERT INTO processing_runs (
                processing_run_id, stage, status, started_at, completed_at,
                parameters_json, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.processing_run_id,
                run.stage,
                _enum_value(run.status),
                run.started_at.isoformat(),
                _iso(run.completed_at),
                _json_text(run.parameters),
                run.error_message,
            ),
        )

    def update_processing_run(self, run: ProcessingRun) -> None:
        cursor = self._connection.execute(
            """
            UPDATE processing_runs
            SET stage = ?, status = ?, started_at = ?, completed_at = ?,
                parameters_json = ?, error_message = ?
            WHERE processing_run_id = ?
            """,
            (
                run.stage,
                _enum_value(run.status),
                run.started_at.isoformat(),
                _iso(run.completed_at),
                _json_text(run.parameters),
                run.error_message,
                run.processing_run_id,
            ),
        )
        if cursor.rowcount != 1:
            raise KeyError(f"Processing run {run.processing_run_id!r} does not exist")

    def get_processing_run(self, processing_run_id: str) -> ProcessingRun | None:
        row = self._connection.execute(
            "SELECT * FROM processing_runs WHERE processing_run_id = ?",
            (processing_run_id,),
        ).fetchone()
        if row is None:
            return None
        return ProcessingRun(
            processing_run_id=row["processing_run_id"],
            stage=row["stage"],
            status=row["status"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            parameters=json.loads(row["parameters_json"]),
            error_message=row["error_message"],
        )

    def add_model_call(self, call: ModelCall) -> None:
        self._connection.execute(
            """
            INSERT INTO model_calls (
                call_id, purpose, model, input_tokens, output_tokens, estimated_cost,
                processing_run_id, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                call.call_id,
                call.purpose,
                call.model,
                call.input_tokens,
                call.output_tokens,
                str(call.estimated_cost) if call.estimated_cost is not None else None,
                call.processing_run_id,
                call.timestamp.isoformat(),
            ),
        )

    def get_model_call(self, call_id: str) -> ModelCall | None:
        row = self._connection.execute(
            "SELECT * FROM model_calls WHERE call_id = ?", (call_id,)
        ).fetchone()
        if row is None:
            return None
        cost = Decimal(row["estimated_cost"]) if row["estimated_cost"] is not None else None
        return ModelCall(
            call_id=row["call_id"],
            purpose=row["purpose"],
            model=row["model"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            estimated_cost=cost,
            processing_run_id=row["processing_run_id"],
            timestamp=row["timestamp"],
        )
