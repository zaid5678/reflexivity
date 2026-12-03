"""Heuristic detection of quoted and forwarded message boundaries."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from email_intelligence.models.common import MessageRelationshipType, SegmentationConfidence

_HEADER_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9 -]*):[ \t]*(.*)$")
_MESSAGE_MARKER = re.compile(
    r"(?i)^[ \t]*(?P<marker>(?:(?:-{2,}|_{2,})[ \t]*)?"
    r"(?:begin[ \t]+forwarded[ \t]+message|forwarded[ \t]+message|"
    r"original[ \t]+message|reply[ \t]+separator)"
    r"(?:[ \t]*[-_]{2,})?:?)[ \t]*$"
)
_ON_WROTE = re.compile(r"(?i)^[ \t>]*On[ \t]+.+\bwrote:[ \t]*$")
_QUOTED_LINE = re.compile(r"^[ \t]*>")


@dataclass(frozen=True)
class QuoteBoundary:
    start: int
    body_start: int
    marker_end: int
    headers: dict[str, list[str]]
    relation_type: MessageRelationshipType
    confidence: SegmentationConfidence
    sender: str | None = None
    date_raw: str | None = None


def _subject_relation(subject: str | None) -> MessageRelationshipType:
    if subject and re.match(r"(?i)^\s*re\s*:", subject):
        return MessageRelationshipType.REPLIES_TO
    if subject and re.match(r"(?i)^\s*(?:fw|fwd)\s*:", subject):
        return MessageRelationshipType.FORWARDS
    return MessageRelationshipType.QUOTES


def _attribution(line: str) -> tuple[str | None, str | None]:
    content = re.sub(r"(?i)\bwrote:\s*$", "", line.strip().lstrip("> ")).strip()
    content = re.sub(r"(?i)^on\s+", "", content)
    if ", " not in content:
        return content or None, None
    date_raw, sender = content.rsplit(", ", maxsplit=1)
    return sender.strip() or None, date_raw.strip() or None


def _header_boundaries(
    body: str,
    parse_headers: Callable[[str], tuple[dict[str, list[str]], int]],
    canonical_header: Callable[[str], str | None],
) -> list[tuple[int, int, dict[str, list[str]], SegmentationConfidence]]:
    boundaries: list[tuple[int, int, dict[str, list[str]], SegmentationConfidence]] = []
    for line_match in re.finditer(r"(?m)^.*(?:\n|$)", body):
        line = line_match.group().rstrip("\r\n")
        header_line = line.lstrip()
        header_match = _HEADER_LINE.match(header_line)
        if not header_match or canonical_header(header_match.group(1)) != "from":
            continue
        start = line_match.start()
        indentation = len(line) - len(header_line)
        headers, body_offset = parse_headers(body[start + indentation :])
        if "from" not in headers:
            continue
        fields = set(headers) & {"to", "cc", "bcc", "date", "subject", "message_id"}
        if len(fields) < 2 and not fields.intersection({"to", "subject"}):
            continue
        confidence = (
            SegmentationConfidence.HIGH
            if len(fields) >= 2
            else SegmentationConfidence.MEDIUM
        )
        boundaries.append(
            (start, start + indentation + body_offset, headers, confidence)
        )
    return boundaries


def find_quote_boundaries(
    body: str,
    *,
    parent_subject: str | None,
    parse_headers: Callable[[str], tuple[dict[str, list[str]], int]],
    canonical_header: Callable[[str], str | None],
) -> list[QuoteBoundary]:
    """Find explicit quote markers and sufficiently complete inline header blocks."""
    header_candidates = _header_boundaries(
        body,
        parse_headers,
        canonical_header,
    )
    markers: list[tuple[int, int, MessageRelationshipType, bool, str]] = []
    for match in re.finditer(r"(?m)^.*(?:\n|$)", body):
        line = match.group().rstrip("\r\n")
        if _ON_WROTE.match(line):
            markers.append(
                (match.start(), match.end(), MessageRelationshipType.REPLIES_TO, True, line)
            )
            continue
        marker_match = _MESSAGE_MARKER.match(line)
        if marker_match:
            text = marker_match.group("marker").casefold()
            relation_type = (
                MessageRelationshipType.REPLIES_TO
                if "reply" in text
                else MessageRelationshipType.FORWARDS
            )
            markers.append((match.start(), match.end(), relation_type, False, line))

    candidates: list[QuoteBoundary] = []
    used_markers: set[int] = set()
    for header_start, header_body_start, headers, confidence in header_candidates:
        matching_marker: tuple[int, int, MessageRelationshipType, bool, str] | None = None
        for marker_index, marker in enumerate(markers):
            _, marker_end, _, _, _ = marker
            if marker_end <= header_start and not body[marker_end:header_start].strip():
                matching_marker = marker
                used_markers.add(marker_index)
        if matching_marker is not None:
            start = matching_marker[0]
            marker_end = matching_marker[1]
            relation_type = matching_marker[2]
            is_attribution = matching_marker[3]
            sender, date_raw = (
                _attribution(matching_marker[4])
                if is_attribution
                else (None, None)
            )
        else:
            start = header_start
            marker_end = header_start + len(body[header_start:].splitlines()[0])
            relation_type = _subject_relation(parent_subject)
            sender = None
            date_raw = None
        candidates.append(
            QuoteBoundary(
                start=start,
                body_start=header_body_start,
                marker_end=marker_end,
                headers=headers,
                relation_type=relation_type,
                confidence=confidence,
                sender=sender,
                date_raw=date_raw,
            )
        )

    for marker_index, marker in enumerate(markers):
        if marker_index in used_markers:
            continue
        start, end, relation_type, is_attribution, line = marker
        sender, date_raw = _attribution(line) if is_attribution else (None, None)
        candidates.append(
            QuoteBoundary(
                start=start,
                body_start=end,
                marker_end=end,
                headers={},
                relation_type=relation_type,
                confidence=SegmentationConfidence.MEDIUM,
                sender=sender,
                date_raw=date_raw,
            )
        )

    candidates.sort(key=lambda candidate: candidate.start)
    quoted_groups: list[tuple[int, int]] = []
    lines = list(re.finditer(r"(?m)^.*(?:\n|$)", body))
    group_start: int | None = None
    group_end = 0
    for line_match in lines:
        line = line_match.group().rstrip("\r\n")
        if _QUOTED_LINE.match(line):
            if group_start is None:
                group_start = line_match.start()
            group_end = line_match.end()
        elif group_start is not None:
            quoted_groups.append((group_start, group_end))
            group_start = None
    if group_start is not None:
        quoted_groups.append((group_start, group_end))

    for start, end in quoted_groups:
        if any(candidate.start <= start for candidate in candidates):
            continue
        candidates.append(
            QuoteBoundary(
                start=start,
                body_start=start,
                marker_end=end,
                headers={},
                relation_type=MessageRelationshipType.QUOTES,
                confidence=SegmentationConfidence.LOW,
            )
        )
    return sorted(candidates, key=lambda candidate: candidate.start)
