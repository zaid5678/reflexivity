"""Validated parsing results and diagnostics."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from email_intelligence.models import Document, Message
from email_intelligence.models.common import RecordModel, SegmentationConfidence
from email_intelligence.models.message_relationships import MessageRelationship


class ParsedAddress(RecordModel):
    original_value: str
    normalized_email: str | None = None
    display_name: str | None = None


class DetectedDate(RecordModel):
    raw_value: str
    parsed_value: datetime | None = None
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    source: Literal["header", "content"]
    document_id: str | None = None
    message_id: str | None = None
    source_path: str | None = None


class AttachmentReference(RecordModel):
    document_id: str
    message_id: str
    source_path: str
    filename: str | None = None
    reference_type: Literal["named_file", "attachment_mention"]
    raw_text: str
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)


class ParsedMessage(RecordModel):
    message: Message
    source_path: str
    segment_position: int = Field(ge=0)
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    body_start: int = Field(ge=0)
    body_end: int = Field(ge=0)
    content_dates: list[DetectedDate] = Field(default_factory=list)
    attachment_references: list[AttachmentReference] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DocumentParseResult(RecordModel):
    document: Document
    messages: list[ParsedMessage] = Field(default_factory=list)
    relationships: list[MessageRelationship] = Field(default_factory=list)
    missing_headers: list[str] = Field(default_factory=list)
    malformed_dates: list[DetectedDate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ParseFailure(RecordModel):
    source_path: str
    stage: str
    error: str


class MessageExample(RecordModel):
    document_id: str
    source_path: str
    message_id: str
    sender: str | None
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str | None
    sent_at: datetime | None
    body_preview: str
    authored_preview: str | None
    quoted_preview: str | None
    is_quoted: bool
    segmentation_confidence: SegmentationConfidence
    character_start: int
    character_end: int
    review_reason: str | None = None


class ParsingReport(RecordModel):
    documents_discovered: int = Field(ge=0)
    successfully_parsed_documents: int = Field(ge=0)
    messages_discovered: int = Field(ge=0)
    documents_with_multiple_messages: int = Field(default=0, ge=0)
    quoted_messages_extracted: int = Field(default=0, ge=0)
    low_confidence_messages: int = Field(default=0, ge=0)
    messages_by_confidence: dict[str, int] = Field(default_factory=dict)
    relationship_counts: dict[str, int] = Field(default_factory=dict)
    missing_headers: dict[str, int] = Field(default_factory=dict)
    malformed_dates: list[DetectedDate] = Field(default_factory=list)
    content_dates: list[DetectedDate] = Field(default_factory=list)
    attachment_references: list[AttachmentReference] = Field(default_factory=list)
    parsing_failures: list[ParseFailure] = Field(default_factory=list)
    examples: list[MessageExample] = Field(default_factory=list)
    quoted_examples: list[MessageExample] = Field(default_factory=list)
    review_queue: list[MessageExample] = Field(default_factory=list)
