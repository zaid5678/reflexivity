"""Entity and evidence-bearing alias records."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, model_validator

from email_intelligence.models.common import (
    AliasType,
    JsonMetadataModel,
    StableId,
    new_stable_id,
    utc_now,
)


class Entity(JsonMetadataModel):
    entity_id: StableId = Field(default_factory=new_stable_id)
    entity_type: str = Field(min_length=1)
    canonical_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_names(self) -> Entity:
        if not self.entity_type.strip() or not self.canonical_name.strip():
            raise ValueError("entity_type and canonical_name must not be blank")
        if any(not alias.strip() for alias in self.aliases):
            raise ValueError("aliases must not contain blank values")
        return self


class EntityAlias(JsonMetadataModel):
    alias_id: StableId = Field(default_factory=new_stable_id)
    entity_id: StableId
    alias_text: str = Field(min_length=1)
    normalized_alias: str = ""
    alias_type: AliasType = AliasType.OTHER
    source_message_id: StableId | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def normalize_alias(self) -> EntityAlias:
        if not self.alias_text.strip():
            raise ValueError("alias_text must not be blank")
        normalized = " ".join(self.alias_text.casefold().split())
        if not self.normalized_alias:
            self.normalized_alias = normalized
        elif self.normalized_alias != normalized:
            raise ValueError("normalized_alias must match the normalized alias_text")
        return self
