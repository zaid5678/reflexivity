"""Actions and processing/model-call audit records."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field, field_validator

from email_intelligence.models.common import (
    ActionStatus,
    DeadlineStatus,
    JsonMetadataModel,
    ProcessingRunStatus,
    ResponsibilityType,
    StableId,
    new_stable_id,
    utc_now,
)


class Action(JsonMetadataModel):
    action_id: StableId = Field(default_factory=new_stable_id)
    description: str = Field(min_length=1)
    responsible_entity_id: StableId | None = None
    responsibility_type: ResponsibilityType = ResponsibilityType.UNCLEAR
    status: ActionStatus = ActionStatus.UNKNOWN
    deadline: date | None = None
    deadline_status: DeadlineStatus = DeadlineStatus.UNKNOWN
    completed_at: datetime | None = None
    source_message_id: StableId

    @field_validator("description")
    @classmethod
    def description_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description must not be blank")
        return value


class ProcessingRun(JsonMetadataModel):
    processing_run_id: StableId = Field(default_factory=new_stable_id)
    stage: str = Field(min_length=1)
    status: ProcessingRunStatus = ProcessingRunStatus.PENDING
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None

    @field_validator("stage")
    @classmethod
    def stage_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("stage must not be blank")
        return value


class ModelCall(JsonMetadataModel):
    call_id: StableId = Field(default_factory=new_stable_id)
    purpose: str = Field(min_length=1)
    model: str = Field(min_length=1)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    estimated_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    processing_run_id: StableId
    timestamp: datetime = Field(default_factory=utc_now)

    @field_validator("purpose", "model")
    @classmethod
    def call_labels_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("purpose and model must not be blank")
        return value

    @field_validator("estimated_cost")
    @classmethod
    def estimated_cost_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("estimated_cost must be finite")
        return value
