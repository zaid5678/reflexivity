from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from email_intelligence.models import (
    Action,
    ActionStatus,
    Assertion,
    DeadlineStatus,
    Document,
    Entity,
    EntityAlias,
    EpistemicStatus,
    Evidence,
    Message,
    ModelCall,
    ProcessingRun,
    ProcessingRunStatus,
    Relationship,
    ResponsibilityType,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.storage.database import (
    initialise_database,
    load_migrations,
    open_database,
    transaction,
)
from email_intelligence.storage.repository import Repository


@pytest.fixture
def store(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Repository]]:
    with open_database(tmp_path / "core.db") as connection:
        initialise_database(connection)
        yield connection, Repository(connection)


def make_document(raw_text: str = "I believe we may receive about $1.2m by Friday.") -> Document:
    encoded = raw_text.encode("utf-8")
    return Document(
        file_name="mail-1",
        relative_path="mail-1",
        sha256=hashlib.sha256(encoded).hexdigest(),
        size_bytes=len(encoded),
        raw_text=raw_text,
        metadata={"source": "fixture", "reviewed": True},
    )


def test_all_core_records_persist_with_relational_references(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    connection, repository = store
    raw_text = "I believe we may receive about $1.2m by Friday."
    document = make_document(raw_text)
    repository.add_document(document)

    subject = Entity(
        entity_type="person",
        canonical_name="Alex Example",
        aliases=["A. Example", "alex@example.test"],
        metadata={"review_state": "unresolved"},
    )
    organization = Entity(entity_type="organization", canonical_name="Example Ltd")
    repository.add_entity(subject)
    repository.add_entity(organization)

    message = Message(
        document_id=document.document_id,
        sender="Alex Example",
        sender_entity_id=subject.entity_id,
        recipients=["Example Ltd", ""],
        subject="Forecast",
        body=raw_text,
    )
    repository.add_message(message)
    alias = EntityAlias(
        entity_id=subject.entity_id,
        alias_text="A. E.",
        source_message_id=message.message_id,
    )
    repository.add_entity_alias(alias)

    assertion = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="receive",
        object_value="about $1.2m",
        value_qualifier=ValueQualifier.APPROXIMATE,
        polarity=False,
        certainty=0.65,
        epistemic_status=EpistemicStatus.BELIEVED,
        temporal_status=TemporalStatus.PROPOSED,
        valid_from=date(2025, 1, 1),
        source_message_id=message.message_id,
        extraction_confidence=0.88,
    )
    repository.add_assertion(assertion)

    relationship_assertion = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="works_for",
        object_entity_id=organization.entity_id,
        polarity=True,
        certainty=0.9,
        source_message_id=message.message_id,
        extraction_confidence=0.9,
    )
    repository.add_assertion(relationship_assertion)
    relationship = Relationship(
        assertion_id=relationship_assertion.assertion_id,
        subject_entity_id=subject.entity_id,
        predicate="works_for",
        object_entity_id=organization.entity_id,
    )
    repository.add_relationship(relationship)

    quote = "about $1.2m"
    start = raw_text.index(quote)
    evidence = Evidence(
        document_id=document.document_id,
        message_id=message.message_id,
        exact_quote=quote,
        character_start=start,
        character_end=start + len(quote),
        assertion_id=assertion.assertion_id,
    )
    repository.add_evidence(evidence)

    action = Action(
        description="Consider sending a forecast",
        status=ActionStatus.SUGGESTED,
        responsibility_type=ResponsibilityType.SUGGESTED,
        deadline=date(2025, 2, 1),
        deadline_status=DeadlineStatus.PROPOSED,
        source_message_id=message.message_id,
    )
    repository.add_action(action)

    run = ProcessingRun(stage="manual-review", parameters={"batch": 2})
    repository.add_processing_run(run)
    call = ModelCall(
        purpose="manual audit fixture",
        model="not-invoked",
        input_tokens=12,
        output_tokens=3,
        estimated_cost=Decimal("0.001250"),
        processing_run_id=run.processing_run_id,
    )
    repository.add_model_call(call)

    assert repository.get_document(document.document_id) == document
    loaded_message = repository.get_message(message.message_id)
    assert loaded_message is not None
    assert loaded_message.recipients == ["Example Ltd", ""]
    assert loaded_message.body_hash == message.body_hash
    loaded_subject = repository.get_entity(subject.entity_id)
    assert loaded_subject is not None
    assert loaded_subject.aliases == ["A. Example", "alex@example.test", "A. E."]
    assert repository.get_entity_alias(alias.alias_id) == alias

    loaded_assertion = repository.get_assertion(assertion.assertion_id)
    assert loaded_assertion == assertion
    assert loaded_assertion is not None and loaded_assertion.polarity is False
    assert loaded_assertion.value_qualifier is ValueQualifier.APPROXIMATE
    assert repository.get_relationship(relationship.relationship_id) == relationship
    assert repository.get_evidence(evidence.evidence_id) == evidence

    loaded_action = repository.get_action(action.action_id)
    assert loaded_action == action
    assert loaded_action is not None and loaded_action.responsible_entity_id is None
    assert loaded_action.status is ActionStatus.SUGGESTED
    assert loaded_action.completed_at is None
    assert repository.get_processing_run(run.processing_run_id) == run
    assert repository.get_model_call(call.call_id) == call
    completed_run = run.model_copy(
        update={
            "status": ProcessingRunStatus.COMPLETED,
            "completed_at": datetime.now(UTC),
        }
    )
    repository.update_processing_run(completed_run)
    assert repository.get_processing_run(run.processing_run_id) == completed_run
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_foreign_keys_reject_unknown_document_message_and_entity(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    connection, repository = store
    with pytest.raises(sqlite3.IntegrityError):
        repository.add_message(Message(document_id="missing-document", body="body"))

    document = make_document()
    repository.add_document(document)
    message = Message(document_id=document.document_id, body=document.raw_text)
    repository.add_message(message)

    with pytest.raises(sqlite3.IntegrityError):
        repository.add_entity_alias(
            EntityAlias(entity_id="missing-entity", alias_text="Unknown")
        )
    with pytest.raises(sqlite3.IntegrityError):
        repository.add_action(
            Action(description="Act", source_message_id="missing-message")
        )
    with pytest.raises(sqlite3.IntegrityError):
        repository.add_model_call(
            ModelCall(purpose="test", model="test", processing_run_id="missing-run")
        )
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_repository_atomic_writes_compose_with_outer_transaction(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    connection, repository = store
    entity = Entity(entity_type="person", canonical_name="Rolled Back")

    with pytest.raises(RuntimeError), transaction(connection):
        repository.add_entity(entity)
        raise RuntimeError("abort batch")

    assert repository.get_entity(entity.entity_id) is None


def test_evidence_must_match_document_text_span_and_source_message(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    _, repository = store
    document = make_document()
    repository.add_document(document)
    message = Message(document_id=document.document_id, body=document.raw_text)
    repository.add_message(message)
    subject = Entity(entity_type="person", canonical_name="Subject")
    repository.add_entity(subject)
    assertion = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="believes",
        object_value="something",
        polarity=True,
        certainty=0.5,
        source_message_id=message.message_id,
        extraction_confidence=0.5,
    )
    repository.add_assertion(assertion)

    with pytest.raises(sqlite3.IntegrityError, match="does not match document character span"):
        repository.add_evidence(
            Evidence(
                document_id=document.document_id,
                message_id=message.message_id,
                assertion_id=assertion.assertion_id,
                exact_quote="xxxxxxxxxxxx",
                character_start=0,
                character_end=12,
            )
        )
    with pytest.raises(sqlite3.IntegrityError, match="message must match assertion source message"):
        repository.add_evidence(
            Evidence(
                document_id=document.document_id,
                message_id="another-message",
                assertion_id=assertion.assertion_id,
                exact_quote="I believe",
                character_start=0,
                character_end=9,
            )
        )


def test_relationship_must_match_entity_assertion(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    _, repository = store
    document = make_document()
    repository.add_document(document)
    message = Message(document_id=document.document_id, body=document.raw_text)
    repository.add_message(message)
    subject = Entity(entity_type="person", canonical_name="Subject")
    object_entity = Entity(entity_type="organization", canonical_name="Object")
    other_entity = Entity(entity_type="organization", canonical_name="Other")
    repository.add_entity(subject)
    repository.add_entity(object_entity)
    repository.add_entity(other_entity)
    assertion = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="works_for",
        object_entity_id=object_entity.entity_id,
        polarity=True,
        certainty=0.8,
        source_message_id=message.message_id,
        extraction_confidence=0.8,
    )
    repository.add_assertion(assertion)

    with pytest.raises(sqlite3.IntegrityError, match="must match its entity-to-entity assertion"):
        repository.add_relationship(
            Relationship(
                assertion_id=assertion.assertion_id,
                subject_entity_id=subject.entity_id,
                predicate="works_for",
                object_entity_id=other_entity.entity_id,
            )
        )


def test_documents_and_assertions_are_immutable(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    connection, repository = store
    document = make_document()
    repository.add_document(document)
    message = Message(document_id=document.document_id, body=document.raw_text)
    repository.add_message(message)
    entity = Entity(entity_type="person", canonical_name="Subject")
    repository.add_entity(entity)
    assertion = Assertion(
        subject_entity_id=entity.entity_id,
        predicate="believes",
        object_value="something",
        polarity=True,
        certainty=0.5,
        source_message_id=message.message_id,
        extraction_confidence=0.5,
    )
    repository.add_assertion(assertion)

    with pytest.raises(sqlite3.IntegrityError, match="content is immutable"):
        connection.execute(
            "UPDATE source_documents SET raw_text = 'changed' WHERE document_id = ?",
            (document.document_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute(
            "UPDATE assertions SET certainty = 1 WHERE assertion_id = ?",
            (assertion.assertion_id,),
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute(
            "DELETE FROM assertions WHERE assertion_id = ?",
            (assertion.assertion_id,),
        )


def test_assertion_correction_is_appended_without_replacing_history(
    store: tuple[sqlite3.Connection, Repository],
) -> None:
    _, repository = store
    document = make_document()
    repository.add_document(document)
    message = Message(document_id=document.document_id, body=document.raw_text)
    repository.add_message(message)
    subject = Entity(entity_type="person", canonical_name="Subject")
    repository.add_entity(subject)
    original = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="owes",
        object_value="about $1.2m",
        value_qualifier=ValueQualifier.APPROXIMATE,
        polarity=True,
        certainty=0.6,
        source_message_id=message.message_id,
        extraction_confidence=0.6,
    )
    repository.add_assertion(original)
    correction = Assertion(
        subject_entity_id=subject.entity_id,
        predicate="owes",
        object_value="$1,234,567.89",
        value_qualifier=ValueQualifier.EXACT,
        polarity=True,
        certainty=0.9,
        source_message_id=message.message_id,
        extraction_confidence=0.9,
        supersedes_assertion_id=original.assertion_id,
    )
    repository.add_assertion(correction)

    assert repository.get_assertion(original.assertion_id) == original
    assert repository.get_assertion(correction.assertion_id) == correction


def test_migration_backfills_stable_document_ids_without_losing_source_data(
    tmp_path: Path,
) -> None:
    with open_database(tmp_path / "upgrade.db") as connection:
        migrations = load_migrations()
        initialise_database(connection, migrations[:1])
        connection.execute(
            """
            INSERT INTO source_documents (
                file_name, relative_path, mailbox_owner, folder_hint, sha256,
                size_bytes, raw_text, ingested_at
            ) VALUES ('old-mail', 'old-mail', NULL, NULL, ?, 3, 'raw', '2025-01-01T00:00:00+00:00')
            """,
            ("a" * 64,),
        )
        connection.execute(
            """
            INSERT INTO message_segments (
                document_id, position, char_start, char_end, raw_text
            ) VALUES (1, 0, 0, 3, 'raw')
            """
        )
        initialise_database(connection, migrations)

        row = connection.execute(
            "SELECT document_id, raw_text FROM source_documents WHERE id = 1"
        ).fetchone()
        assert row is not None
        assert len(row["document_id"]) == 32
        assert row["raw_text"] == "raw"
        assert connection.execute("SELECT count(*) FROM message_segments").fetchone()[0] == 1
        assert "0002_core_data_model" in {
            entry[0] for entry in connection.execute("SELECT version FROM schema_migrations")
        }
