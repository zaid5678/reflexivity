"""Structured, source-grounded assertion and relationship extraction."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, model_validator

from email_intelligence.models.common import (
    EpistemicStatus,
    Probability,
    RecordModel,
    StableId,
    TemporalStatus,
    ValueQualifier,
)

ActionStatusLiteral = Literal[
    "SUGGESTED",
    "REQUESTED",
    "ASSIGNED",
    "IN_PROGRESS",
    "COMPLETED",
    "CANCELLED",
    "DISPUTED",
    "UNKNOWN",
]


class AssertionOutput(RecordModel):
    subject_entity_name: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    object_value: str | None = None
    target_entity_name: str | None = None
    value_qualifier: ValueQualifier = ValueQualifier.UNSPECIFIED
    polarity: bool = True
    certainty: Probability = 1.0
    epistemic_status: EpistemicStatus = EpistemicStatus.REPORTED
    temporal_status: TemporalStatus = TemporalStatus.ACTUAL
    action_status: ActionStatusLiteral = "UNKNOWN"
    valid_from: date | None = None
    valid_to: date | None = None
    monetary_amount: Decimal | None = None
    currency: str | None = None
    units: str | None = None
    source_quote: str = Field(min_length=1)
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    extraction_confidence: Probability = 0.95
    supersedes_assertion_id: StableId | None = None
    contextual_information: str = ""

    @model_validator(mode="after")
    def validate_assertion_output(self) -> AssertionOutput:
        if not self.predicate.strip():
            raise ValueError("predicate must not be blank")
        if self.object_value is None and self.target_entity_name is None:
            raise ValueError("an assertion requires object_value or target_entity_name")
        if self.character_end <= self.character_start:
            raise ValueError("character_end must be greater than character_start")
        if len(self.source_quote) != self.character_end - self.character_start:
            raise ValueError("source_quote length must equal character_end - character_start")
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to must not be earlier than valid_from")
        return self


class AssertionExtractionOutput(RecordModel):
    assertions: list[AssertionOutput] = Field(default_factory=list)


class AssertionExtractionFailure(RecordModel):
    canonical_message_id: StableId
    document_id: StableId
    error: str
    attempts: int = Field(ge=1)


class AssertionExtractionReport(RecordModel):
    original_documents: int = Field(ge=0)
    canonical_messages: int = Field(ge=0)
    processed_messages: int = Field(ge=0)
    cache_hits: int = Field(ge=0)
    failed_messages: int = Field(ge=0)
    assertions_extracted: int = Field(ge=0)
    relationships_extracted: int = Field(ge=0)
    provider: str
    model: str
    run_id: StableId
    sample_mode: bool = False
    failures: list[AssertionExtractionFailure] = Field(default_factory=list)
