from __future__ import annotations

import hashlib
from datetime import date

import pytest
from pydantic import ValidationError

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
    MessageRelationship,
    MessageRelationshipType,
    ModelCall,
    ProcessingRun,
    Relationship,
    SegmentationConfidence,
    TemporalStatus,
    ValueQualifier,
)


def test_stable_ids_and_message_hash_are_generated() -> None:
    first = Message(document_id="document-1", body="body")
    second = Message(document_id="document-1", body="body")

    assert first.message_id != second.message_id
    assert first.body_hash == hashlib.sha256(b"body").hexdigest()


def test_document_validates_digest_and_utf8_byte_count() -> None:
    text = "café"
    raw_bytes = text.encode("utf-8")
    values = {
        "file_name": "mail",
        "relative_path": "mail",
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "size_bytes": len(raw_bytes),
        "raw_text": text,
    }

    assert Document(**values).size_bytes == 5
    with pytest.raises(ValidationError, match="sha256 must match raw_text"):
        Document(**{**values, "sha256": "0" * 64})
    with pytest.raises(ValidationError, match="size_bytes must match raw_text"):
        Document(**{**values, "size_bytes": 4})


def test_message_rejects_a_hash_for_different_body() -> None:
    with pytest.raises(ValidationError, match="SHA-256 digest"):
        Message(document_id="document-1", body="body", body_hash="0" * 64)


def test_message_validates_authored_and_quoted_body_partition() -> None:
    message = Message(
        document_id="document-1",
        body="new text\nquoted text",
        authored_body="new text\n",
        quoted_body="quoted text",
        segmentation_confidence=SegmentationConfidence.MEDIUM,
    )
    assert message.authored_body + message.quoted_body == message.body

    with pytest.raises(ValidationError, match="preserve the complete body"):
        Message(
            document_id="document-1",
            body="new text\nquoted text",
            authored_body="new text",
            quoted_body="quoted text",
        )


def test_message_relationship_requires_valid_directional_endpoints() -> None:
    relationship = MessageRelationship(
        document_id="document-1",
        relationship_type=MessageRelationshipType.REPLIES_TO,
        source_message_id="newer",
        target_message_id="older",
        confidence=SegmentationConfidence.HIGH,
        character_start=10,
        character_end=20,
    )
    assert relationship.source_message_id == "newer"

    with pytest.raises(ValidationError, match="requires a source message"):
        MessageRelationship(
            document_id="document-1",
            relationship_type=MessageRelationshipType.REPLIES_TO,
            target_message_id="older",
        )


def test_assertion_preserves_negative_belief_and_approximate_proposal() -> None:
    assertion = Assertion(
        subject_entity_id="entity-1",
        predicate="receives",
        object_value="about $1.2m",
        value_qualifier=ValueQualifier.APPROXIMATE,
        polarity=False,
        certainty=0.6,
        epistemic_status=EpistemicStatus.BELIEVED,
        temporal_status=TemporalStatus.PROPOSED,
        valid_from=date(2025, 1, 1),
        source_message_id="message-1",
        extraction_confidence=0.8,
    )

    assert assertion.polarity is False
    assert assertion.epistemic_status is EpistemicStatus.BELIEVED
    assert assertion.temporal_status is TemporalStatus.PROPOSED
    assert assertion.value_qualifier is ValueQualifier.APPROXIMATE


def test_assertion_requires_explicit_polarity_and_keeps_amount_qualifiers() -> None:
    with pytest.raises(ValidationError, match="polarity"):
        Assertion(
            subject_entity_id="entity-1",
            predicate="owes",
            object_value="$1,200,000",
            certainty=0.9,
            source_message_id="message-1",
            extraction_confidence=0.9,
        )

    exact = Assertion(
        subject_entity_id="entity-1",
        predicate="owes",
        object_value="$1,200,000",
        value_qualifier=ValueQualifier.EXACT,
        polarity=True,
        certainty=0.9,
        source_message_id="message-1",
        extraction_confidence=0.9,
    )
    estimate = Assertion(
        subject_entity_id="entity-1",
        predicate="owes",
        object_value="about $1.2m",
        value_qualifier=ValueQualifier.ROUNDED,
        polarity=True,
        certainty=0.7,
        source_message_id="message-1",
        extraction_confidence=0.8,
    )
    assert exact.object_value != estimate.object_value
    assert exact.value_qualifier is ValueQualifier.EXACT
    assert estimate.value_qualifier is ValueQualifier.ROUNDED


@pytest.mark.parametrize("certainty", [-0.01, 1.01])
def test_assertion_rejects_probability_outside_unit_interval(certainty: float) -> None:
    with pytest.raises(ValidationError):
        Assertion(
            subject_entity_id="entity-1",
            predicate="owns",
            object_value="the asset",
            polarity=True,
            certainty=certainty,
            source_message_id="message-1",
            extraction_confidence=0.5,
        )


def test_assertion_requires_an_object_and_ordered_validity_dates() -> None:
    with pytest.raises(ValidationError, match="requires object_value"):
        Assertion(
            subject_entity_id="entity-1",
            predicate="owns",
            polarity=True,
            certainty=0.5,
            source_message_id="message-1",
            extraction_confidence=0.5,
        )
    with pytest.raises(ValidationError, match="valid_to"):
        Assertion(
            subject_entity_id="entity-1",
            predicate="owned",
            object_value="asset",
            polarity=True,
            certainty=0.5,
            valid_from=date(2025, 2, 1),
            valid_to=date(2025, 1, 1),
            source_message_id="message-1",
            extraction_confidence=0.5,
        )


def test_evidence_validates_python_character_span_length() -> None:
    with pytest.raises(ValidationError, match="quote length"):
        Evidence(
            document_id="document-1",
            message_id="message-1",
            assertion_id="assertion-1",
            exact_quote="é",
            character_start=0,
            character_end=2,
        )


def test_metadata_is_limited_to_json_values() -> None:
    with pytest.raises(ValidationError, match="JSON-serializable"):
        Entity(
            entity_type="person",
            canonical_name="Example",
            metadata={"unsupported": object()},
        )


def test_alias_normalization_and_action_suggestion_are_explicit() -> None:
    alias = EntityAlias(entity_id="entity-1", alias_text="  Example   Person ")
    action = Action(
        description="Consider sending the report",
        status=ActionStatus.SUGGESTED,
        deadline=date(2025, 1, 1),
        deadline_status=DeadlineStatus.PROPOSED,
        source_message_id="message-1",
    )
    empty_digest = hashlib.sha256(b"").hexdigest()
    document = Document(
        file_name="mail",
        relative_path="mail",
        sha256=empty_digest,
        size_bytes=0,
        raw_text="",
    )
    run = ProcessingRun(stage="manual")
    call = ModelCall(
        purpose="classification",
        model="not-called",
        processing_run_id=run.processing_run_id,
    )
    relationship = Relationship(
        assertion_id="assertion-1",
        subject_entity_id="entity-1",
        predicate="knows",
        object_entity_id="entity-2",
    )

    assert alias.normalized_alias == "example person"
    assert action.status is ActionStatus.SUGGESTED
    assert action.deadline_status is DeadlineStatus.PROPOSED
    assert action.responsible_entity_id is None
    assert document.document_id
    assert call.call_id and relationship.relationship_id
    assert run.processing_run_id
