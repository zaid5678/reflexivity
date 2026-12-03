"""Tolerant parsing for the corpus's exported and quoted email formats."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from email.utils import getaddresses, parsedate_to_datetime
from uuid import NAMESPACE_URL, uuid5

from email_intelligence.models import Document, Message, MessageAddress
from email_intelligence.parsing.models import (
    AttachmentReference,
    DetectedDate,
    DocumentParseResult,
    ParsedAddress,
    ParsedMessage,
)

_SEPARATOR = re.compile(r"(?m)^[ \t]*-{20,}[ \t]*(?:\r?\n|$)")
_HEADER_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9 -]*):[ \t]*(.*)$")
_HEADER_ALIASES = {
    "from": "from",
    "sender": "from",
    "to": "to",
    "cc": "cc",
    "bcc": "bcc",
    "date": "date",
    "sent": "date",
    "date sent": "date",
    "sent on": "date",
    "subject": "subject",
    "message id": "message_id",
    "internet message id": "message_id",
    "reply to": "reply_to",
    "return path": "_ignored",
    "received": "_ignored",
    "mime version": "_ignored",
    "content type": "_ignored",
    "content transfer encoding": "_ignored",
    "x mailer": "_ignored",
    "x originating ip": "_ignored",
    "x originalarrivaltime": "_ignored",
}
_DATE_FORMATS = (
    "%A, %B %d, %Y %I:%M:%S %p",
    "%A, %B %d, %Y %I:%M %p",
    "%B %d, %Y %I:%M:%S %p",
    "%B %d, %Y %I:%M %p",
    "%a, %b %d, %Y %I:%M:%S %p",
    "%a, %b %d, %Y %I:%M %p",
    "%b %d %Y",
    "%B %d %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y-%m-%d",
    "%d %b %Y",
    "%d %B %Y",
)
_MONTH = (
    r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?"
)
_CONTENT_DATE_PATTERNS = (
    re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(rf"\b(?:{_MONTH})\s+\d{{1,2}}(?:st|nd|rd|th)?[,]?\s+\d{{4}}\b", re.I),
    re.compile(rf"\b\d{{1,2}}\s+(?:{_MONTH})[,]?\s+\d{{4}}\b", re.I),
)
_NAMED_ATTACHMENT_PATTERNS = (
    re.compile(r"<<\s*File:\s*(?P<name>[^>]+?)\s*>>", re.I),
    re.compile(r"\(\s*See attached file:\s*(?P<name>[^)\r\n]+?)\s*\)", re.I),
    re.compile(r"\bAttachment:\s*(?P<name>[^\r\n,;]+)", re.I),
)
_ATTACHMENT_MENTION = re.compile(r"\b(?:attached|attachment|attachments)\b", re.I)
_EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def parse_date(value: str) -> datetime | None:
    """Parse common mail-header and historical export date formats."""
    candidate = value.strip().strip("\"'")
    if not candidate:
        return None
    try:
        parsed = parsedate_to_datetime(candidate)
        if parsed is not None:
            return parsed
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        pass
    candidate = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", candidate, flags=re.I)
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(candidate, date_format)
        except ValueError:
            continue
    return None


def _canonical_header(name: str) -> str | None:
    key = " ".join(name.casefold().replace("_", " ").replace("-", " ").split())
    return _HEADER_ALIASES.get(key)


def _split_header_values(value: str) -> list[str]:
    """Split address lists without splitting commas inside display names."""
    parts: list[str] = []
    start = 0
    quoted = False
    angle_depth = 0
    delimiters = ";,"
    for index, character in enumerate(value):
        if character == '"' and (index == 0 or value[index - 1] != "\\"):
            quoted = not quoted
        elif not quoted and character == "<":
            angle_depth += 1
        elif not quoted and character == ">" and angle_depth:
            angle_depth -= 1
        elif not quoted and angle_depth == 0 and character in delimiters:
            if character == ",":
                current = value[start:index]
                # "Family, Given <address>" is one display name; an already
                # completed address followed by another is a list delimiter.
                if current.strip() and "@" not in current and ">" not in current:
                    continue
            piece = value[start:index].strip()
            if piece:
                parts.append(piece)
            start = index + 1
    piece = value[start:].strip()
    if piece:
        parts.append(piece)
    return parts


def _parse_addresses(value: str) -> list[ParsedAddress]:
    def normalized_address(address: str) -> str | None:
        normalized = address.strip().strip("<>").strip().casefold()
        if not _EMAIL.fullmatch(normalized):
            return None
        local, domain = normalized.rsplit("@", maxsplit=1)
        if (
            local.startswith(".")
            or local.endswith(".")
            or ".." in local
            or domain.startswith("-")
            or domain.endswith("-")
        ):
            return None
        return normalized

    parsed: list[ParsedAddress] = []
    for original in _split_header_values(value):
        bracketed = re.search(r"<\s*([^<>]+?)\s*>", original)
        if bracketed:
            display = original[: bracketed.start()].strip().strip("\"'")
            parsed.append(
                ParsedAddress(
                    original_value=original,
                    normalized_email=normalized_address(bracketed.group(1)),
                    display_name=display or None,
                )
            )
            continue
        mailto = re.search(r"\bmailto:\s*([^\]\s>]+)", original, re.I)
        if mailto:
            parsed.append(
                ParsedAddress(
                    original_value=original,
                    normalized_email=normalized_address(mailto.group(1).strip("\"'")),
                )
            )
            continue
        addresses = getaddresses([original])
        display, address = addresses[0] if addresses else ("", "")
        parsed.append(
            ParsedAddress(
                original_value=original,
                normalized_email=normalized_address(address),
                display_name=display.strip() or None,
            )
        )
    return parsed


def _trimmed_body(segment: str, segment_start: int, body_local_start: int) -> tuple[str, int, int]:
    candidate = segment[body_local_start:]
    left = len(candidate) - len(candidate.lstrip())
    body = candidate.strip()
    start = segment_start + body_local_start + left
    return body, start, start + len(body)


def _parse_headers(segment: str) -> tuple[dict[str, list[str]], int]:
    headers: dict[str, list[str]] = {}
    lines = segment.splitlines(keepends=True)
    offset = 0
    last_key: str | None = None
    started = False
    after_header_separator = False
    for line in lines:
        line_content = line.rstrip("\r\n")
        if not started and not line_content.strip():
            offset += len(line)
            continue
        if not line_content.strip():
            if started:
                offset += len(line)
                after_header_separator = True
                continue
            offset += len(line)
            continue
        match = _HEADER_LINE.match(line_content)
        if match:
            key = _canonical_header(match.group(1))
            if key is not None:
                if after_header_separator and key not in {
                    "date",
                    "message_id",
                    "_ignored",
                }:
                    return headers, offset
                started = True
                headers.setdefault(key, []).append(match.group(2).strip())
                last_key = key
                offset += len(line)
                continue
        if started and line_content[:1].isspace() and last_key and not after_header_separator:
            headers[last_key][-1] += " " + line_content.strip()
            offset += len(line)
            continue
        if started or after_header_separator:
            return headers, offset
        return {}, 0
    return headers, offset


def _content_dates(
    body: str,
    body_start: int,
    document: Document,
    message_id: str,
) -> list[DetectedDate]:
    results: list[DetectedDate] = []
    occupied: list[tuple[int, int]] = []
    for pattern in _CONTENT_DATE_PATTERNS:
        for match in pattern.finditer(body):
            span = (match.start(), match.end())
            if any(span[0] < end and span[1] > start for start, end in occupied):
                continue
            occupied.append(span)
            raw_value = match.group()
            results.append(
                DetectedDate(
                    raw_value=raw_value,
                    parsed_value=parse_date(raw_value),
                    character_start=body_start + match.start(),
                    character_end=body_start + match.end(),
                    source="content",
                    document_id=document.document_id,
                    message_id=message_id,
                    source_path=document.relative_path,
                )
            )
    return sorted(results, key=lambda detected: detected.character_start)


def _attachment_references(
    document: Document,
    message_id: str,
    source_path: str,
    body: str,
    body_start: int,
) -> list[AttachmentReference]:
    matches: list[AttachmentReference] = []
    named_spans: list[tuple[int, int]] = []
    for pattern in _NAMED_ATTACHMENT_PATTERNS:
        for match in pattern.finditer(body):
            start, end = match.span()
            filename = match.group("name").strip().strip("\"'")
            matches.append(
                AttachmentReference(
                    document_id=document.document_id,
                    message_id=message_id,
                    source_path=source_path,
                    filename=filename or None,
                    reference_type="named_file",
                    raw_text=match.group(),
                    character_start=body_start + start,
                    character_end=body_start + end,
                )
            )
            named_spans.append((start, end))
    for match in _ATTACHMENT_MENTION.finditer(body):
        if any(match.start() < end and match.end() > start for start, end in named_spans):
            continue
        if matches:
            continue
        matches.append(
            AttachmentReference(
                document_id=document.document_id,
                message_id=message_id,
                source_path=source_path,
                reference_type="attachment_mention",
                raw_text=match.group(),
                character_start=body_start + match.start(),
                character_end=body_start + match.end(),
            )
        )
    return matches


def _segments(raw_text: str) -> list[tuple[int, int, str]]:
    separators = list(_SEPARATOR.finditer(raw_text))
    if not separators:
        start = len(raw_text) - len(raw_text.lstrip())
        end = len(raw_text.rstrip())
        return [(start, end, raw_text[start:end])] if start < end else []

    segments: list[tuple[int, int, str]] = []
    previous_end = 0
    for separator in [*separators, None]:
        boundary = separator.start() if separator else len(raw_text)
        raw_segment = raw_text[previous_end:boundary]
        left = len(raw_segment) - len(raw_segment.lstrip())
        segment = raw_segment.strip()
        if segment:
            start = previous_end + left
            segments.append((start, start + len(segment), segment))
        previous_end = separator.end() if separator else len(raw_text)
    return segments


def parse_document(document: Document) -> DocumentParseResult:
    """Split a source document into messages and extract available headers."""
    parsed_messages: list[ParsedMessage] = []
    missing_counts: dict[str, int] = {}
    malformed_dates: list[DetectedDate] = []
    document_warnings: list[str] = []

    for position, (segment_start, segment_end, segment) in enumerate(_segments(document.raw_text)):
        headers, header_body_offset = _parse_headers(segment)
        body, body_start, body_end = _trimmed_body(segment, segment_start, header_body_offset)
        values = {key: items[0] for key, items in headers.items() if items}
        message_id = str(
            uuid5(
                NAMESPACE_URL,
                f"email-intelligence:{document.document_id}:{position}:"
                f"{hashlib.sha256(segment.encode('utf-8')).hexdigest()}",
            )
        )

        missing: list[str] = []
        for key in ("from", "to", "subject", "date", "message_id"):
            if not values.get(key, "").strip():
                missing.append(key)
                missing_counts[key] = missing_counts.get(key, 0) + 1

        sender_values = _parse_addresses(values.get("from", ""))
        to_values = _parse_addresses(", ".join(headers.get("to", [])))
        cc_values = _parse_addresses(", ".join(headers.get("cc", [])))
        bcc_values = _parse_addresses(", ".join(headers.get("bcc", [])))
        date_raw = values.get("date")
        sent_at = parse_date(date_raw) if date_raw else None
        warnings: list[str] = []
        if date_raw and sent_at is None:
            raw_position = segment.find(date_raw)
            malformed_dates.append(
                DetectedDate(
                    raw_value=date_raw,
                    character_start=segment_start + max(raw_position, 0),
                    character_end=segment_start + max(raw_position, 0) + len(date_raw),
                    source="header",
                    document_id=document.document_id,
                    message_id=message_id,
                    source_path=document.relative_path,
                )
            )
            warnings.append(f"Unrecognized date header: {date_raw}")
        if len(headers.get("from", [])) > 1:
            warnings.append("Multiple From headers; the first was used.")
        if len(headers.get("subject", [])) > 1:
            warnings.append("Multiple Subject headers; the first was used.")

        addresses = [
            MessageAddress(field=field, **address.model_dump())
            for field, values_for_field in (
                ("sender", sender_values[:1]),
                ("to", to_values),
                ("cc", cc_values),
                ("bcc", bcc_values),
            )
            for address in values_for_field
        ]
        message = Message(
            message_id=message_id,
            document_id=document.document_id,
            sender=values.get("from"),
            recipients=[address.original_value for address in to_values],
            cc=[address.original_value for address in cc_values],
            bcc=[address.original_value for address in bcc_values],
            subject=values.get("subject"),
            sent_at=sent_at,
            date_raw=date_raw,
            rfc_message_id=values.get("message_id"),
            body=body,
            addresses=addresses,
        )
        message_content_dates = _content_dates(body, body_start, document, message_id)
        attachments = _attachment_references(
            document,
            message_id,
            document.relative_path,
            body,
            body_start,
        )
        parsed_messages.append(
            ParsedMessage(
                message=message,
                source_path=document.relative_path,
                segment_position=position,
                character_start=segment_start,
                character_end=segment_end,
                body_start=body_start,
                body_end=body_end,
                content_dates=message_content_dates,
                attachment_references=attachments,
                warnings=warnings,
            )
        )
        if missing:
            document_warnings.append(
                f"Message {message_id} is missing: {', '.join(missing)}"
            )

    return DocumentParseResult(
        document=document,
        messages=parsed_messages,
        missing_headers=[
            header
            for header, count in missing_counts.items()
            for _ in range(count)
        ],
        malformed_dates=malformed_dates,
        warnings=document_warnings,
    )
