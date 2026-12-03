"""Tolerant parsing for the corpus's exported and quoted email formats."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from email.utils import getaddresses, parsedate_to_datetime
from itertools import pairwise
from uuid import NAMESPACE_URL, uuid5

from email_intelligence.models import (
    Document,
    Message,
    MessageAddress,
    MessageRelationship,
    MessageRelationshipType,
    SegmentationConfidence,
)
from email_intelligence.parsing.models import (
    AttachmentReference,
    DetectedDate,
    DocumentParseResult,
    ParsedAddress,
    ParsedMessage,
)
from email_intelligence.parsing.threading import QuoteBoundary, find_quote_boundaries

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
    "%A, %B %d, %Y",
    "%B %d, %Y %I:%M:%S %p",
    "%B %d, %Y %I:%M %p",
    "%a, %b %d, %Y",
    "%a, %b %d, %Y %I:%M:%S %p",
    "%a, %b %d, %Y %I:%M %p",
    "%b %d, %Y %I:%M:%S %p",
    "%b %d, %Y %I:%M %p",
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
_MAX_QUOTE_DEPTH = 12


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
    candidate = re.sub(r"\s+at\s+", " ", candidate, flags=re.I)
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


def _build_parsed_message(
    document: Document,
    *,
    message_id: str,
    position: int,
    segment_start: int,
    segment_end: int,
    body: str,
    body_start: int,
    headers: dict[str, list[str]],
    confidence: SegmentationConfidence,
    is_quoted: bool,
    sender_override: str | None = None,
    date_override: str | None = None,
    authored_body: str | None = None,
    quoted_body: str | None = None,
) -> tuple[ParsedMessage, list[str], DetectedDate | None]:
    values = {key: items[0] for key, items in headers.items() if items}
    sender = values.get("from") or sender_override
    date_raw = values.get("date") or date_override
    sent_at = parse_date(date_raw) if date_raw else None
    missing = [
        key
        for key, value in (
            ("from", sender),
            ("to", values.get("to")),
            ("subject", values.get("subject")),
            ("date", date_raw),
            ("message_id", values.get("message_id")),
        )
        if not value or not value.strip()
    ]
    warnings: list[str] = []
    malformed_date: DetectedDate | None = None
    if values.get("date") and sent_at is None:
        raw_position = document.raw_text.find(
            values["date"], segment_start, segment_end
        )
        raw_position = max(raw_position, segment_start)
        malformed_date = DetectedDate(
            raw_value=values["date"],
            character_start=raw_position,
            character_end=raw_position + len(values["date"]),
            source="header",
            document_id=document.document_id,
            message_id=message_id,
            source_path=document.relative_path,
        )
        warnings.append(f"Unrecognized date header: {values['date']}")
    if len(headers.get("from", [])) > 1:
        warnings.append("Multiple From headers; the first was used.")
    if len(headers.get("subject", [])) > 1:
        warnings.append("Multiple Subject headers; the first was used.")
    if confidence is SegmentationConfidence.LOW:
        warnings.append("Quoted-message boundary is ambiguous; review the source document.")

    sender_values = _parse_addresses(sender or "")
    to_values = _parse_addresses(", ".join(headers.get("to", [])))
    cc_values = _parse_addresses(", ".join(headers.get("cc", [])))
    bcc_values = _parse_addresses(", ".join(headers.get("bcc", [])))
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
        sender=sender,
        recipients=[address.original_value for address in to_values],
        cc=[address.original_value for address in cc_values],
        bcc=[address.original_value for address in bcc_values],
        subject=values.get("subject"),
        sent_at=sent_at,
        date_raw=date_raw,
        rfc_message_id=values.get("message_id"),
        body=body,
        addresses=addresses,
        authored_body=body if authored_body is None else authored_body,
        quoted_body=quoted_body,
        is_quoted=is_quoted,
        segmentation_confidence=confidence,
    )
    authored = body if authored_body is None else authored_body
    content_dates = _content_dates(authored, body_start, document, message_id)
    attachments = _attachment_references(
        document,
        message_id,
        document.relative_path,
        authored,
        body_start,
    )
    return (
        ParsedMessage(
            message=message,
            source_path=document.relative_path,
            segment_position=position,
            character_start=segment_start,
            character_end=segment_end,
            body_start=body_start,
            body_end=body_start + len(body),
            content_dates=content_dates,
            attachment_references=attachments,
            warnings=warnings,
        ),
        missing,
        malformed_date,
    )


def _relationship_id(
    document_id: str,
    relationship_type: MessageRelationshipType,
    source_message_id: str | None,
    target_message_id: str,
    character_start: int | None,
) -> str:
    return str(
        uuid5(
            NAMESPACE_URL,
            "email-intelligence:relationship:"
            f"{document_id}:{relationship_type.value}:{source_message_id}:"
            f"{target_message_id}:{character_start}",
        )
    )


def _make_relationship(
    document: Document,
    relationship_type: MessageRelationshipType,
    target_message_id: str,
    *,
    source_message_id: str | None = None,
    character_start: int | None = None,
    character_end: int | None = None,
    confidence: SegmentationConfidence = SegmentationConfidence.HIGH,
) -> MessageRelationship:
    return MessageRelationship(
        relationship_id=_relationship_id(
            document.document_id,
            relationship_type,
            source_message_id,
            target_message_id,
            character_start,
        ),
        document_id=document.document_id,
        relationship_type=relationship_type,
        source_message_id=source_message_id,
        target_message_id=target_message_id,
        character_start=character_start,
        character_end=character_end,
        confidence=confidence,
    )


def _subject_relation(subject: str | None) -> MessageRelationshipType:
    if subject and re.match(r"(?i)^\s*re\s*:", subject):
        return MessageRelationshipType.REPLIES_TO
    if subject and re.match(r"(?i)^\s*(?:fw|fwd)\s*:", subject):
        return MessageRelationshipType.FORWARDS
    return MessageRelationshipType.QUOTES


def _normalized_subject(subject: str | None) -> str:
    return re.sub(
        r"(?i)^\s*(?:(?:re|fw|fwd)\s*:\s*)+",
        "",
        subject or "",
    ).strip().casefold()


def parse_document(document: Document) -> DocumentParseResult:
    """Split documents and recursively extract quoted and forwarded messages."""
    parsed_messages: list[ParsedMessage] = []
    relationships: list[MessageRelationship] = []
    missing_headers: list[str] = []
    malformed_dates: list[DetectedDate] = []
    document_warnings: list[str] = []
    segments = _segments(document.raw_text)
    next_nested_position = len(segments)

    def parse_segment(
        *,
        message_id: str,
        position: int,
        segment_start: int,
        segment_end: int,
        body: str,
        body_start: int,
        headers: dict[str, list[str]],
        confidence: SegmentationConfidence,
        is_quoted: bool,
        sender_override: str | None = None,
        date_override: str | None = None,
        depth: int = 0,
    ) -> ParsedMessage:
        nonlocal next_nested_position
        values = {key: items[0] for key, items in headers.items() if items}
        detected_candidates = [
            candidate
            for candidate in find_quote_boundaries(
                body,
                parent_subject=values.get("subject"),
                parse_headers=_parse_headers,
                canonical_header=_canonical_header,
            )
            if not (is_quoted and candidate.confidence is SegmentationConfidence.LOW)
        ]
        depth_limit_reached = depth >= _MAX_QUOTE_DEPTH and bool(detected_candidates)
        candidates = detected_candidates if depth < _MAX_QUOTE_DEPTH else []
        if depth_limit_reached:
            confidence = SegmentationConfidence.LOW
        valid_candidates: list[QuoteBoundary] = []
        for index, candidate in enumerate(candidates):
            candidate_end = (
                candidates[index + 1].start if index + 1 < len(candidates) else len(body)
            )
            if candidate.body_start <= candidate_end and body[
                candidate.body_start:candidate_end
            ].strip():
                valid_candidates.append(candidate)
        if (
            valid_candidates
            and valid_candidates[0].confidence is not SegmentationConfidence.LOW
        ):
            valid_candidates = valid_candidates[:1]

        authored_end = valid_candidates[0].start if valid_candidates else len(body)
        authored_body = body[:authored_end]
        quoted_body = body[authored_end:] if valid_candidates else None
        parsed, missing, malformed = _build_parsed_message(
            document,
            message_id=message_id,
            position=position,
            segment_start=segment_start,
            segment_end=segment_end,
            body=body,
            body_start=body_start,
            headers=headers,
            confidence=confidence,
            is_quoted=is_quoted,
            sender_override=sender_override,
            date_override=date_override,
            authored_body=authored_body,
            quoted_body=quoted_body,
        )
        parsed_messages.append(parsed)
        missing_headers.extend(missing)
        if malformed:
            malformed_dates.append(malformed)
        if missing:
            document_warnings.append(
                f"Message {message_id} is missing: {', '.join(missing)}"
            )
        relationships.append(
            _make_relationship(
                document,
                MessageRelationshipType.CONTAINS,
                message_id,
                confidence=confidence,
            )
        )
        if depth_limit_reached:
            parsed_messages[-1] = parsed.model_copy(
                update={
                    "warnings": [
                        "Maximum quoted-message nesting depth reached; "
                        "remaining content is retained.",
                        *parsed.warnings,
                    ]
                }
            )
        for index, candidate in enumerate(valid_candidates):
            candidate_end = (
                valid_candidates[index + 1].start
                if index + 1 < len(valid_candidates)
                else len(body)
            )
            raw_child_body = body[candidate.body_start:candidate_end]
            left = len(raw_child_body) - len(raw_child_body.lstrip())
            child_body = raw_child_body.strip()
            if not child_body:
                continue
            child_body_start = body_start + candidate.body_start + left
            child_start = body_start + candidate.start
            child_end = body_start + candidate_end
            child_segment = document.raw_text[child_start:child_end]
            child_id = str(
                uuid5(
                    NAMESPACE_URL,
                    f"email-intelligence:quoted:{document.document_id}:{message_id}:"
                    f"{child_start}:{hashlib.sha256(child_segment.encode('utf-8')).hexdigest()}",
                )
            )
            child_headers = {key: list(items) for key, items in candidate.headers.items()}
            if candidate.sender and "from" not in child_headers:
                child_headers["from"] = [candidate.sender]
            child_position = next_nested_position
            next_nested_position += 1
            relation_end = min(
                body_start + candidate.marker_end,
                child_end,
            )
            relationships.append(
                _make_relationship(
                    document,
                    candidate.relation_type,
                    child_id,
                    source_message_id=message_id,
                    character_start=child_start,
                    character_end=max(child_start + 1, relation_end),
                    confidence=candidate.confidence,
                )
            )
            parse_segment(
                message_id=child_id,
                position=child_position,
                segment_start=child_start,
                segment_end=child_end,
                body=child_body,
                body_start=child_body_start,
                headers=child_headers,
                confidence=candidate.confidence,
                is_quoted=True,
                sender_override=candidate.sender,
                date_override=candidate.date_raw,
                depth=depth + 1,
            )
        return parsed

    top_level_messages: list[ParsedMessage] = []
    for position, (segment_start, segment_end, segment) in enumerate(segments):
        headers, header_body_offset = _parse_headers(segment)
        body, body_start, _ = _trimmed_body(segment, segment_start, header_body_offset)
        message_id = str(
            uuid5(
                NAMESPACE_URL,
                f"email-intelligence:{document.document_id}:{position}:"
                f"{hashlib.sha256(segment.encode('utf-8')).hexdigest()}",
            )
        )
        top_level = parse_segment(
            message_id=message_id,
            position=position,
            segment_start=segment_start,
            segment_end=segment_end,
            body=body,
            body_start=body_start,
            headers=headers,
            confidence=SegmentationConfidence.HIGH,
            is_quoted=False,
        )
        top_level_messages.append(top_level)

    for current, older in pairwise(top_level_messages):
        current_subject = current.message.subject
        older_subject = older.message.subject
        if current_subject and _normalized_subject(current_subject) == _normalized_subject(
            older_subject
        ):
            relation_type = _subject_relation(current_subject)
            relationships.append(
                _make_relationship(
                    document,
                    relation_type,
                    older.message.message_id,
                    source_message_id=current.message.message_id,
                    confidence=SegmentationConfidence.MEDIUM,
                )
            )

    parsed_messages.sort(key=lambda parsed: (parsed.character_start, parsed.segment_position))
    return DocumentParseResult(
        document=document,
        messages=parsed_messages,
        relationships=relationships,
        missing_headers=missing_headers,
        malformed_dates=malformed_dates,
        warnings=document_warnings,
    )
