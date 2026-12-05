"""Shared identifiers, enums, and validation helpers for persisted records."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

StableId = Annotated[str, Field(min_length=1, pattern=r"^\S+$")]
Probability = Annotated[float, Field(ge=0, le=1)]


def new_stable_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(UTC)


def validate_json_object(value: dict[str, Any]) -> dict[str, Any]:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("must contain only JSON-serializable values") from exc
    return value


class RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MessageProcessingStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class SegmentationConfidence(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ResolutionOutcome(StrEnum):
    AUTO_MERGE = "AUTO_MERGE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    DISTINCT = "DISTINCT"


class MessageRelationshipType(StrEnum):
    CONTAINS = "CONTAINS"
    REPLIES_TO = "REPLIES_TO"
    FORWARDS = "FORWARDS"
    QUOTES = "QUOTES"


class AliasType(StrEnum):
    EMAIL = "email"
    DISPLAY_NAME = "display_name"
    OTHER = "other"


class EpistemicStatus(StrEnum):
    FACT_REPORTED = "reported"
    BELIEF = "believed"
    ESTIMATE = "reported"
    SUGGESTION = "reported"
    PROPOSAL = "reported"
    INSTRUCTION = "reported"
    UNKNOWN = "unknown"
    ASSERTED = "asserted"
    REPORTED = "reported"
    BELIEVED = "believed"
    ALLEGED = "alleged"
    INFERRED = "inferred"
    HYPOTHETICAL = "hypothetical"


class TemporalStatus(StrEnum):
    ACTUAL = "actual"
    PROPOSED = "proposed"
    PLANNED = "planned"
    HISTORICAL = "historical"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class ValueQualifier(StrEnum):
    EXACT = "exact"
    APPROXIMATE = "approximate"
    ROUNDED = "rounded"
    RANGE = "range"
    UNSPECIFIED = "unspecified"


class ActionStatus(StrEnum):
    SUGGESTED = "suggested"
    REQUESTED = "requested"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class ResponsibilityType(StrEnum):
    DIRECT = "direct"
    REQUESTED = "requested"
    SELF_COMMITTED = "self_committed"
    SUGGESTED = "suggested"
    UNCLEAR = "unclear"


class DeadlineStatus(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    UNKNOWN = "unknown"


class ProcessingRunStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JsonMetadataModel(RecordModel):
    @field_validator("metadata", "parameters", check_fields=False)
    @classmethod
    def metadata_must_be_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_json_object(value)
