"""Ingest a corpus, parse messages, and persist the source-linked records."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from email_intelligence.ingestion import discover_documents, load_document
from email_intelligence.models import Message
from email_intelligence.models.common import SegmentationConfidence
from email_intelligence.parsing.models import (
    AttachmentReference,
    DetectedDate,
    DocumentParseResult,
    MessageExample,
    ParseFailure,
    ParsingReport,
)
from email_intelligence.parsing.parser import parse_document
from email_intelligence.storage.repository import Repository


def _persist_document_messages(
    repository: Repository,
    document_id: str,
    parsed_document: DocumentParseResult,
) -> None:
    source_document = repository.get_document(document_id)
    if source_document is None:
        raise KeyError(f"Document {document_id!r} was not inserted before its messages.")
    for parsed in parsed_document.messages:
        existing = repository.get_message(parsed.message.message_id)
        if existing is not None:
            repository.update_parsed_message(parsed.message)
            continue
        message: Message = parsed.message
        segment_text = source_document.raw_text[
            parsed.character_start : parsed.character_end
        ]
        repository.add_message_segment(
            message,
            position=parsed.segment_position,
            character_start=parsed.character_start,
            character_end=parsed.character_end,
            raw_text=segment_text,
        )
    repository.replace_message_relationships(document_id, parsed_document.relationships)


def ingest_and_parse(corpus_dir: Path, repository: Repository) -> ParsingReport:
    """Parse and persist every corpus file; repeat runs are idempotent."""
    paths = discover_documents(corpus_dir)
    failures: list[ParseFailure] = []
    malformed_dates: list[DetectedDate] = []
    content_dates: list[DetectedDate] = []
    attachment_references: list[AttachmentReference] = []
    missing_headers: dict[str, int] = {}
    examples: list[MessageExample] = []
    quoted_examples: list[MessageExample] = []
    review_queue: list[MessageExample] = []
    confidence_counts: Counter[str] = Counter()
    relationship_counts: Counter[str] = Counter()
    parsed_document_count = 0
    message_count = 0
    multiple_message_documents = 0
    quoted_message_count = 0

    for path in paths:
        relative_path = path.relative_to(corpus_dir.resolve()).as_posix()
        try:
            document = load_document(path, corpus_dir)
        except (OSError, UnicodeDecodeError, ValueError, ValidationError) as exc:
            failures.append(
                ParseFailure(source_path=relative_path, stage="ingestion", error=str(exc))
            )
            continue

        try:
            parsed_document = parse_document(document)
        except (ValidationError, ValueError, UnicodeError) as exc:
            failures.append(
                ParseFailure(source_path=relative_path, stage="parsing", error=str(exc))
            )
            continue

        existing = repository.get_document(document.document_id)
        if existing is None:
            repository.add_document(document)
        elif existing.sha256 != document.sha256:
            failures.append(
                ParseFailure(
                    source_path=relative_path,
                    stage="persistence",
                    error="Stable document ID exists with different source content.",
                )
            )
            continue
        _persist_document_messages(repository, document.document_id, parsed_document)
        parsed_document_count += 1
        message_count += len(parsed_document.messages)
        multiple_message_documents += len(parsed_document.messages) > 1
        quoted_message_count += sum(
            parsed.message.is_quoted for parsed in parsed_document.messages
        )
        confidence_counts.update(
            parsed.message.segmentation_confidence.value
            for parsed in parsed_document.messages
        )
        relationship_counts.update(
            relationship.relationship_type.value
            for relationship in parsed_document.relationships
        )
        malformed_dates.extend(parsed_document.malformed_dates)
        content_dates.extend(
            detected_date
            for parsed_message in parsed_document.messages
            for detected_date in parsed_message.content_dates
        )
        attachment_references.extend(
            reference
            for parsed_message in parsed_document.messages
            for reference in parsed_message.attachment_references
        )
        for header in parsed_document.missing_headers:
            missing_headers[header] = missing_headers.get(header, 0) + 1
        for parsed_message in parsed_document.messages:
            message = parsed_message.message
            example = MessageExample(
                document_id=document.document_id,
                source_path=document.relative_path,
                message_id=message.message_id,
                sender=message.sender,
                to=message.recipients,
                cc=message.cc,
                bcc=message.bcc,
                subject=message.subject,
                sent_at=message.sent_at,
                body_preview=" ".join(message.body.split())[:240],
                authored_preview=(
                    " ".join((message.authored_body or "").split())[:240]
                    if message.authored_body is not None
                    else None
                ),
                quoted_preview=(
                    " ".join((message.quoted_body or "").split())[:240]
                    if message.quoted_body is not None
                    else None
                ),
                is_quoted=message.is_quoted,
                segmentation_confidence=message.segmentation_confidence,
                character_start=parsed_message.character_start,
                character_end=parsed_message.character_end,
                review_reason=(
                    parsed_message.warnings[0]
                    if message.segmentation_confidence is SegmentationConfidence.LOW
                    and parsed_message.warnings
                    else None
                ),
            )
            if len(examples) < 5:
                examples.append(example)
            if message.is_quoted and len(quoted_examples) < 5:
                quoted_examples.append(example)
            if message.segmentation_confidence is SegmentationConfidence.LOW:
                review_queue.append(example)

    return ParsingReport(
        documents_discovered=len(paths),
        successfully_parsed_documents=parsed_document_count,
        messages_discovered=message_count,
        documents_with_multiple_messages=multiple_message_documents,
        quoted_messages_extracted=quoted_message_count,
        low_confidence_messages=confidence_counts[SegmentationConfidence.LOW.value],
        messages_by_confidence=dict(sorted(confidence_counts.items())),
        relationship_counts=dict(sorted(relationship_counts.items())),
        missing_headers=missing_headers,
        malformed_dates=malformed_dates,
        content_dates=content_dates,
        attachment_references=attachment_references,
        parsing_failures=failures,
        examples=examples,
        quoted_examples=quoted_examples,
        review_queue=review_queue,
    )


def report_json(report: ParsingReport) -> str:
    """Serialize a report with human-readable dates and deterministic keys."""
    return report.model_dump_json(indent=2)
