"""Split source documents and extract normalized, source-linked email fields."""

from email_intelligence.parsing.models import (
    AttachmentReference,
    DetectedDate,
    DocumentParseResult,
    MessageExample,
    ParsedAddress,
    ParsedMessage,
    ParseFailure,
    ParsingReport,
)
from email_intelligence.parsing.parser import parse_date, parse_document

__all__ = [
    "AttachmentReference",
    "DetectedDate",
    "DocumentParseResult",
    "MessageExample",
    "ParseFailure",
    "ParsedAddress",
    "ParsedMessage",
    "ParsingReport",
    "parse_date",
    "parse_document",
]
