"""Explicit document-to-message and message-to-message thread links."""

from __future__ import annotations

from pydantic import Field, model_validator

from email_intelligence.models.common import (
    MessageRelationshipType,
    RecordModel,
    SegmentationConfidence,
    StableId,
    new_stable_id,
)


class MessageRelationship(RecordModel):
    relationship_id: StableId = Field(default_factory=new_stable_id)
    document_id: StableId
    relationship_type: MessageRelationshipType
    source_message_id: StableId | None = None
    target_message_id: StableId
    character_start: int | None = Field(default=None, ge=0)
    character_end: int | None = Field(default=None, gt=0)
    confidence: SegmentationConfidence = SegmentationConfidence.HIGH

    @model_validator(mode="after")
    def validate_endpoints_and_span(self) -> MessageRelationship:
        if self.relationship_type is MessageRelationshipType.CONTAINS:
            if self.source_message_id is not None:
                raise ValueError("CONTAINS relationships use a document, not a source message")
        elif self.source_message_id is None:
            raise ValueError(f"{self.relationship_type.value} requires a source message")
        if self.source_message_id == self.target_message_id:
            raise ValueError("a message cannot relate to itself")
        if (self.character_start is None) != (self.character_end is None):
            raise ValueError("character_start and character_end must be supplied together")
        if (
            self.character_start is not None
            and self.character_end is not None
            and self.character_end <= self.character_start
        ):
            raise ValueError("character_end must be greater than character_start")
        return self
