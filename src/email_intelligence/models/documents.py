"""Source document and parsed message records."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from pydantic import Field, field_validator, model_validator

from email_intelligence.models.common import (
    JsonMetadataModel,
    MessageProcessingStatus,
    SegmentationConfidence,
    StableId,
    new_stable_id,
    utc_now,
)


class MessageAddress(JsonMetadataModel):
    field: str = Field(pattern=r"^(sender|to|cc|bcc)$")
    original_value: str = Field(min_length=1)
    normalized_email: str | None = None
    display_name: str | None = None

    @field_validator("original_value")
    @classmethod
    def original_value_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("original_value must not be blank")
        return value

    @field_validator("normalized_email")
    @classmethod
    def normalized_email_must_be_lowercase(cls, value: str | None) -> str | None:
        if value is not None and (not value or value != value.strip().casefold()):
            raise ValueError("normalized_email must be a normalized email address")
        return value


class Document(JsonMetadataModel):
    document_id: StableId = Field(default_factory=new_stable_id)
    file_name: str = Field(min_length=1)
    relative_path: str = Field(min_length=1)
    mailbox_owner: str | None = None
    folder_hint: str | None = None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    raw_text: str
    ingested_at: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("file_name", "relative_path")
    @classmethod
    def path_fields_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("file_name and relative_path must not be blank")
        return value

    @model_validator(mode="after")
    def validate_content_integrity(self) -> Document:
        raw_bytes = self.raw_text.encode("utf-8")
        if hashlib.sha256(raw_bytes).hexdigest() != self.sha256:
            raise ValueError("sha256 must match raw_text encoded as UTF-8")
        if len(raw_bytes) != self.size_bytes:
            raise ValueError("size_bytes must match raw_text encoded as UTF-8")
        return self


class Message(JsonMetadataModel):
    message_id: StableId = Field(default_factory=new_stable_id)
    document_id: StableId
    segment_id: int | None = Field(default=None, ge=1)
    sender: str | None = None
    sender_entity_id: StableId | None = None
    recipients: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)
    bcc: list[str] = Field(default_factory=list)
    subject: str | None = None
    sent_at: datetime | None = None
    date_raw: str | None = None
    rfc_message_id: str | None = None
    body: str
    addresses: list[MessageAddress] = Field(default_factory=list)
    authored_body: str | None = None
    quoted_body: str | None = None
    is_quoted: bool = False
    segmentation_confidence: SegmentationConfidence = SegmentationConfidence.HIGH
    body_hash: str = Field(default="", validate_default=True)
    thread_id: StableId | None = None
    message_type: str = Field(default="email", min_length=1)
    processing_status: MessageProcessingStatus = MessageProcessingStatus.PENDING

    @field_validator("body_hash")
    @classmethod
    def body_hash_must_match_body(cls, value: str, info: Any) -> str:
        body = info.data.get("body")
        expected = hashlib.sha256(body.encode("utf-8")).hexdigest() if body is not None else ""
        if not value:
            return expected
        if value != expected:
            raise ValueError("body_hash must be the SHA-256 digest of body encoded as UTF-8")
        return value

    @field_validator("message_type")
    @classmethod
    def message_type_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message_type must not be blank")
        return value

    @model_validator(mode="after")
    def validate_authored_and_quoted_bodies(self) -> Message:
        if self.quoted_body is not None and (
            self.authored_body is None
            or self.authored_body + self.quoted_body != self.body
        ):
            raise ValueError("authored_body and quoted_body must preserve the complete body")
        return self

    @field_validator("body_hash")
    @classmethod
    def body_hash_must_be_lowercase_sha256(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("body_hash must be a lowercase SHA-256 hex digest")
        return value
