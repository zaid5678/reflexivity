"""Entity-resolution candidates, human decisions, and reports."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, model_validator

from email_intelligence.models.common import (
    RecordModel,
    ResolutionOutcome,
    StableId,
    new_stable_id,
    utc_now,
)

SuggestionOutcome = Literal[
    ResolutionOutcome.REVIEW_REQUIRED,
    ResolutionOutcome.DISTINCT,
]


class EntityResolutionCandidate(RecordModel):
    candidate_id: StableId = ""
    entity_a_id: StableId
    entity_b_id: StableId
    entity_a_name: str
    entity_b_name: str
    entity_a_type: str
    entity_b_type: str
    entity_a_aliases: list[str] = Field(default_factory=list)
    entity_b_aliases: list[str] = Field(default_factory=list)
    outcome: ResolutionOutcome
    confidence: float = Field(ge=0, le=1)
    name_similarity: float = Field(ge=0, le=1)
    context_similarity: float = Field(ge=0, le=1)
    matching_signals: list[str] = Field(default_factory=list)
    rationale: str
    llm_suggested_outcome: ResolutionOutcome | None = None
    llm_suggestion: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None

    @model_validator(mode="after")
    def validate_order_and_id(self) -> EntityResolutionCandidate:
        if self.entity_a_id >= self.entity_b_id:
            raise ValueError("candidate entity IDs must be sorted")
        if not self.candidate_id:
            self.candidate_id = str(
                uuid5(
                    NAMESPACE_URL,
                    f"email-intelligence:entity-resolution:{self.entity_a_id}:{self.entity_b_id}",
                )
            )
        return self


class EntityResolutionDecision(RecordModel):
    decision_id: StableId = Field(default_factory=new_stable_id)
    candidate_id: StableId
    entity_a_id: StableId
    entity_b_id: StableId
    outcome: ResolutionOutcome
    decision_source: Literal["system", "human"]
    decided_by: str
    rationale: str
    decided_at: datetime = Field(default_factory=utc_now)


class EntityMergeEvent(RecordModel):
    event_id: StableId = Field(default_factory=new_stable_id)
    merge_id: StableId
    source_entity_id: StableId
    canonical_entity_id: StableId
    action: Literal["MERGE", "REVERSE"]
    actor: str
    reason: str
    resolution_decision_id: StableId | None = None
    created_at: datetime = Field(default_factory=utc_now)


class ResolutionSuggestion(RecordModel):
    suggested_outcome: SuggestionOutcome
    rationale: str = Field(min_length=1)
    provider: str
    model: str
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost: Decimal | None = Field(default=None, ge=Decimal("0"))


class ResolutionSuggestionPayload(RecordModel):
    suggested_outcome: SuggestionOutcome
    rationale: str = Field(min_length=1)


class ResolutionSuggestionFailure(RecordModel):
    candidate_id: StableId
    error: str


class EntityResolutionReport(RecordModel):
    entities_discovered: int = Field(ge=0)
    automatically_resolved: list[EntityResolutionCandidate] = Field(default_factory=list)
    potential_duplicates: list[EntityResolutionCandidate] = Field(default_factory=list)
    ambiguous_matches: list[EntityResolutionCandidate] = Field(default_factory=list)
    confirmed_distinct_entities: list[EntityResolutionCandidate] = Field(default_factory=list)
    merge_events_created: int = Field(ge=0)
    llm_suggestions_requested: int = Field(ge=0)
    llm_suggestion_failures: list[ResolutionSuggestionFailure] = Field(default_factory=list)
    candidates: list[EntityResolutionCandidate] = Field(default_factory=list)
