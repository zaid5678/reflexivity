"""Structured, source-grounded entity extraction records."""

from __future__ import annotations

from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, model_validator

from email_intelligence.models.common import RecordModel, StableId

EntityType = Literal[
    "person",
    "organisation",
    "project",
    "facility",
    "station",
    "contract",
    "invoice",
    "payment",
    "regulatory_matter",
    "legal_dispute",
    "tax_assessment",
    "agreement",
    "infrastructure_asset",
    "other",
    "ambiguous",
]


class EntityMention(RecordModel):
    mention_id: StableId = ""
    mentioned_name: str = Field(min_length=1)
    entity_type: EntityType
    alternative_types: list[EntityType] = Field(default_factory=list)
    source_quote: str = Field(min_length=1)
    message_id: StableId
    document_id: StableId
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    extraction_confidence: float = Field(ge=0, le=1)
    contextual_information: str = ""

    @model_validator(mode="after")
    def validate_mention(self) -> EntityMention:
        if self.character_end <= self.character_start:
            raise ValueError("character_end must be greater than character_start")
        if not self.mentioned_name.strip() or self.mentioned_name not in self.source_quote:
            raise ValueError("mentioned_name must occur verbatim in source_quote")
        if not self.mention_id:
            self.mention_id = str(
                uuid5(
                    NAMESPACE_URL,
                    f"email-intelligence:entity-mention:{self.message_id}:"
                    f"{self.character_start}:{self.character_end}:{self.mentioned_name}",
                )
            )
        return self


class EntityMentionOutput(RecordModel):
    mentioned_name: str = Field(min_length=1)
    entity_type: EntityType
    alternative_types: list[EntityType] = Field(default_factory=list)
    source_quote: str = Field(min_length=1)
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    extraction_confidence: float = Field(ge=0, le=1)
    contextual_information: str = ""

    @model_validator(mode="after")
    def validate_mention(self) -> EntityMentionOutput:
        if self.character_end <= self.character_start:
            raise ValueError("character_end must be greater than character_start")
        if not self.mentioned_name.strip() or self.mentioned_name not in self.source_quote:
            raise ValueError("mentioned_name must occur verbatim in source_quote")
        return self


class EntityExtractionOutput(RecordModel):
    entities: list[EntityMentionOutput] = Field(default_factory=list)


class ExtractionFailure(RecordModel):
    canonical_message_id: StableId
    document_id: StableId
    error: str
    attempts: int = Field(ge=1)


class EntityExtractionReport(RecordModel):
    original_documents: int = Field(ge=0)
    canonical_messages: int = Field(ge=0)
    processed_messages: int = Field(ge=0)
    cache_hits: int = Field(ge=0)
    failed_messages: int = Field(ge=0)
    entities_extracted: int = Field(ge=0)
    provider: str
    model: str
    run_id: StableId
    sample_mode: bool = False
    failures: list[ExtractionFailure] = Field(default_factory=list)
    entities: list[EntityMention] = Field(default_factory=list)
