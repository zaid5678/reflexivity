"""Assertions, entity relationships, and verifiable source spans."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field, field_validator, model_validator

from email_intelligence.models.common import (
    EpistemicStatus,
    Probability,
    RecordModel,
    StableId,
    TemporalStatus,
    ValueQualifier,
    new_stable_id,
    utc_now,
)


class Assertion(RecordModel):
    assertion_id: StableId = Field(default_factory=new_stable_id)
    subject_entity_id: StableId
    predicate: str = Field(min_length=1)
    object_value: str | None = None
    object_entity_id: StableId | None = None
    value_qualifier: ValueQualifier = ValueQualifier.UNSPECIFIED
    polarity: bool
    certainty: Probability
    epistemic_status: EpistemicStatus = EpistemicStatus.UNKNOWN
    temporal_status: TemporalStatus = TemporalStatus.UNKNOWN
    valid_from: date | None = None
    valid_to: date | None = None
    asserted_at: datetime = Field(default_factory=utc_now)
    source_message_id: StableId
    extraction_confidence: Probability
    supersedes_assertion_id: StableId | None = None

    @model_validator(mode="after")
    def validate_assertion(self) -> Assertion:
        if not self.predicate.strip():
            raise ValueError("predicate must not be blank")
        if self.object_value is None and self.object_entity_id is None:
            raise ValueError("an assertion requires object_value or object_entity_id")
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to must not be earlier than valid_from")
        if self.supersedes_assertion_id == self.assertion_id:
            raise ValueError("an assertion cannot supersede itself")
        return self


class Relationship(RecordModel):
    relationship_id: StableId = Field(default_factory=new_stable_id)
    assertion_id: StableId
    subject_entity_id: StableId
    predicate: str = Field(min_length=1)
    object_entity_id: StableId

    @field_validator("predicate")
    @classmethod
    def predicate_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("predicate must not be blank")
        return value


class Evidence(RecordModel):
    evidence_id: StableId = Field(default_factory=new_stable_id)
    document_id: StableId
    message_id: StableId
    exact_quote: str = Field(min_length=1)
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    assertion_id: StableId

    @model_validator(mode="after")
    def validate_span_length(self) -> Evidence:
        if self.character_end <= self.character_start:
            raise ValueError("character_end must be greater than character_start")
        if len(self.exact_quote) != self.character_end - self.character_start:
            raise ValueError("quote length must equal character_end - character_start")
        return self
