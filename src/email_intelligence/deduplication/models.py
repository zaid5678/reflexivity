"""Records and reports for deterministic message deduplication."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from email_intelligence.models.common import RecordModel, StableId


class MatchingStrategy(StrEnum):
    EXACT_MESSAGE_ID = "EXACT_MESSAGE_ID"
    NORMALIZED_FULL_MESSAGE = "NORMALIZED_FULL_MESSAGE"
    BODY_SENDER_SUBJECT_DATE = "BODY_SENDER_SUBJECT_DATE"
    NEAR_DUPLICATE = "NEAR_DUPLICATE"


class CanonicalAssignment(RecordModel):
    message_id: StableId
    canonical_message_id: StableId
    matching_strategy: MatchingStrategy | None = None
    confidence: float = Field(ge=0, le=1)
    automatically_merged: bool


class DuplicateCandidate(RecordModel):
    candidate_id: StableId
    message_id: StableId
    document_id: StableId
    matched_message_id: StableId
    matched_document_id: StableId
    matching_strategy: MatchingStrategy
    confidence: float = Field(ge=0, le=1)
    original_document_ids: list[StableId]
    canonical_message_id: StableId
    automatically_merged: bool


class DeduplicationReport(RecordModel):
    original_documents: int = Field(ge=0)
    extracted_message_occurrences: int = Field(ge=0)
    unique_canonical_messages: int = Field(ge=0)
    duplicate_occurrences: int = Field(ge=0)
    automatically_merged_occurrences: int = Field(ge=0)
    candidates_flagged_for_review: int = Field(ge=0)
    candidates: list[DuplicateCandidate] = Field(default_factory=list)


class DeduplicationResult(RecordModel):
    assignments: list[CanonicalAssignment] = Field(default_factory=list)
    candidates: list[DuplicateCandidate] = Field(default_factory=list)
    report: DeduplicationReport
