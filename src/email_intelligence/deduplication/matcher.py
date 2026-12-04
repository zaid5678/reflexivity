"""Deterministic, provenance-preserving duplicate matching."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Hashable
from datetime import UTC
from difflib import SequenceMatcher
from itertools import combinations
from uuid import NAMESPACE_URL, uuid5

from email_intelligence.deduplication.models import (
    CanonicalAssignment,
    DeduplicationReport,
    DeduplicationResult,
    DuplicateCandidate,
    MatchingStrategy,
)
from email_intelligence.models import Message

_REPLY_PREFIX = re.compile(r"^(?:(?:re|fw|fwd)\s*:\s*)+", re.IGNORECASE)
_EMAIL_ADDRESS = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
_MIN_NEAR_DUPLICATE_BODY_LENGTH = 100
_MIN_FULL_MESSAGE_BODY_LENGTH = 50
_NEAR_DUPLICATE_THRESHOLD = 0.97
_AUTO_STRATEGY_CONFIDENCE = {
    MatchingStrategy.EXACT_MESSAGE_ID: 1.0,
    MatchingStrategy.NORMALIZED_FULL_MESSAGE: 0.99,
    MatchingStrategy.BODY_SENDER_SUBJECT_DATE: 0.98,
}


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.split())


def _sender_key(message: Message) -> str:
    for address in message.addresses:
        if address.field == "sender" and address.normalized_email:
            return _normalize_text(address.normalized_email)
    sender = message.sender or ""
    embedded_email = _EMAIL_ADDRESS.search(sender)
    return _normalize_text(embedded_email.group() if embedded_email else sender)


def _recipient_keys(message: Message, field: str, values: list[str]) -> tuple[str, ...]:
    addresses = [
        _normalize_text(address.normalized_email or address.original_value)
        for address in message.addresses
        if address.field == field
    ]
    return tuple(sorted(addresses or (_normalize_text(value) for value in values)))


def _subject_key(message: Message) -> str:
    return _normalize_text(_REPLY_PREFIX.sub("", message.subject or ""))


def _date_key(message: Message) -> str:
    value = message.sent_at
    if value is None:
        return ""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.isoformat(timespec="seconds")


def _message_id_key(message: Message) -> str:
    value = _normalize_text(message.rfc_message_id)
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    return value


def _hash_parts(*parts: str | tuple[str, ...]) -> str:
    canonical_parts = [
        list(part) if isinstance(part, tuple) else part
        for part in parts
    ]
    encoded = repr(canonical_parts).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _body_key(message: Message) -> str:
    body = _normalize_text(message.body)
    return _hash_parts(body) if body else ""


def _full_message_key(message: Message) -> str:
    sender = _sender_key(message)
    subject = _subject_key(message)
    body = _normalize_text(message.body)
    if (
        not sender
        or not subject
        or len(body) < _MIN_FULL_MESSAGE_BODY_LENGTH
        or not (message.recipients or message.cc or message.bcc)
    ):
        return ""
    return _hash_parts(
        sender,
        _recipient_keys(message, "to", message.recipients),
        _recipient_keys(message, "cc", message.cc),
        _recipient_keys(message, "bcc", message.bcc),
        subject,
        _date_key(message),
        body,
    )


def _body_metadata_key(message: Message) -> tuple[str, str, str, str] | None:
    sender = _sender_key(message)
    subject = _subject_key(message)
    sent_at = _date_key(message)
    body_hash = _body_key(message)
    if not all((sender, subject, sent_at, body_hash)):
        return None
    return body_hash, sender, subject, sent_at


def _near_metadata_key(message: Message) -> tuple[str, str, str] | None:
    sender = _sender_key(message)
    subject = _subject_key(message)
    sent_at = _date_key(message)
    if not all((sender, subject, sent_at)):
        return None
    return sender, subject, sent_at


def _canonical_rank(message: Message) -> tuple[int, int, int, str]:
    populated_fields = sum(
        (
            bool(message.sender),
            bool(message.recipients),
            bool(message.cc),
            bool(message.bcc),
            bool(message.subject),
            message.sent_at is not None,
            bool(message.rfc_message_id),
        )
    )
    return (
        int(not message.is_quoted),
        populated_fields,
        len(message.body),
        message.message_id,
    )


def _candidate_id(
    message_id: str,
    matched_message_id: str,
    strategy: MatchingStrategy,
) -> str:
    first, second = sorted((message_id, matched_message_id))
    return str(
        uuid5(
            NAMESPACE_URL,
            f"email-intelligence:duplicate:{strategy.value}:{first}:{second}",
        )
    )


def _indexed_pairs(
    messages: list[Message],
    key_for: Callable[[Message], Hashable | None],
) -> list[tuple[Message, Message]]:
    groups: dict[Hashable, list[Message]] = defaultdict(list)
    for message in messages:
        key = key_for(message)
        if key:
            groups[key].append(message)
    return [
        pair
        for group in groups.values()
        for pair in combinations(sorted(group, key=lambda item: item.message_id), 2)
    ]


def deduplicate_messages(
    messages: list[Message],
    *,
    original_documents: int,
) -> DeduplicationResult:
    """Find strong duplicates and review-only near matches, preserving occurrences."""
    ordered = sorted(messages, key=lambda message: message.message_id)
    by_id = {message.message_id: message for message in ordered}
    if len(by_id) != len(ordered):
        raise ValueError("message_id values must be unique before deduplication")

    pair_strategies: dict[tuple[str, str], tuple[MatchingStrategy, float, bool]] = {}

    def add_pairs(
        pairs: list[tuple[Message, Message]],
        strategy: MatchingStrategy,
        confidence: float,
        automatically_merged: bool,
    ) -> None:
        for left, right in pairs:
            first_id, second_id = sorted((left.message_id, right.message_id))
            pair = (first_id, second_id)
            current = pair_strategies.get(pair)
            if current is None or _strategy_rank(strategy) < _strategy_rank(current[0]):
                pair_strategies[pair] = (strategy, confidence, automatically_merged)

    add_pairs(
        _indexed_pairs(ordered, _message_id_key),
        MatchingStrategy.EXACT_MESSAGE_ID,
        _AUTO_STRATEGY_CONFIDENCE[MatchingStrategy.EXACT_MESSAGE_ID],
        True,
    )
    for message_pair in _indexed_pairs(ordered, _full_message_key):
        has_dates = bool(_date_key(message_pair[0]) and _date_key(message_pair[1]))
        add_pairs(
            [message_pair],
            MatchingStrategy.NORMALIZED_FULL_MESSAGE,
            0.99 if has_dates else 0.95,
            has_dates,
        )
    add_pairs(
        _indexed_pairs(ordered, _body_metadata_key),
        MatchingStrategy.BODY_SENDER_SUBJECT_DATE,
        _AUTO_STRATEGY_CONFIDENCE[MatchingStrategy.BODY_SENDER_SUBJECT_DATE],
        True,
    )

    for left, right in _indexed_pairs(ordered, _near_metadata_key):
        left_body = _normalize_text(left.body)
        right_body = _normalize_text(right.body)
        if (
            min(len(left_body), len(right_body)) < _MIN_NEAR_DUPLICATE_BODY_LENGTH
            or left_body == right_body
        ):
            continue
        similarity = SequenceMatcher(
            None,
            left_body,
            right_body,
            autojunk=False,
        ).ratio()
        if similarity >= _NEAR_DUPLICATE_THRESHOLD:
            add_pairs(
                [(left, right)],
                MatchingStrategy.NEAR_DUPLICATE,
                round(similarity, 6),
                False,
            )

    parent = {message.message_id: message.message_id for message in ordered}

    def find(message_id: str) -> str:
        while parent[message_id] != message_id:
            parent[message_id] = parent[parent[message_id]]
            message_id = parent[message_id]
        return message_id

    for message_ids, (_, _, automatically_merged) in sorted(
        pair_strategies.items(),
        key=lambda item: (_strategy_rank(item[1][0]), item[0]),
    ):
        if not automatically_merged:
            continue
        first_root = find(message_ids[0])
        second_root = find(message_ids[1])
        if first_root != second_root:
            parent[max(first_root, second_root)] = min(first_root, second_root)

    components: dict[str, list[Message]] = defaultdict(list)
    for message in ordered:
        components[find(message.message_id)].append(message)
    canonical_for: dict[str, str] = {}
    for component in components.values():
        canonical = max(component, key=_canonical_rank).message_id
        canonical_for.update({message.message_id: canonical for message in component})

    strategy_for_message: dict[str, tuple[MatchingStrategy, float]] = {}
    for message_ids, (
        strategy,
        confidence,
        automatically_merged,
    ) in sorted(pair_strategies.items()):
        if not automatically_merged:
            continue
        canonical = canonical_for[message_ids[0]]
        for message_id in message_ids:
            if canonical_for[message_id] != canonical:
                continue
            current = strategy_for_message.get(message_id)
            if current is None or _strategy_rank(strategy) < _strategy_rank(current[0]):
                strategy_for_message[message_id] = (strategy, confidence)

    assignments = [
        CanonicalAssignment(
            message_id=message.message_id,
            canonical_message_id=canonical_for[message.message_id],
            matching_strategy=(
                strategy_for_message[message.message_id][0]
                if message.message_id in strategy_for_message
                else None
            ),
            confidence=(
                strategy_for_message[message.message_id][1]
                if message.message_id in strategy_for_message
                else 1.0
            ),
            automatically_merged=canonical_for[message.message_id] != message.message_id,
        )
        for message in ordered
    ]

    candidates: list[DuplicateCandidate] = []
    for (first_id, second_id), (
        strategy,
        confidence,
        automatically_merged,
    ) in sorted(pair_strategies.items()):
        first = by_id[first_id]
        second = by_id[second_id]
        candidates.append(
            DuplicateCandidate(
                candidate_id=_candidate_id(first_id, second_id, strategy),
                message_id=first_id,
                document_id=first.document_id,
                matched_message_id=second_id,
                matched_document_id=second.document_id,
                matching_strategy=strategy,
                confidence=confidence,
                original_document_ids=sorted({first.document_id, second.document_id}),
                canonical_message_id=(
                    canonical_for[first_id]
                    if automatically_merged
                    else max((first, second), key=_canonical_rank).message_id
                ),
                automatically_merged=automatically_merged,
            )
        )

    canonical_ids = {assignment.canonical_message_id for assignment in assignments}
    duplicate_occurrences = len(assignments) - len(canonical_ids)
    merged_occurrences = sum(
        assignment.automatically_merged for assignment in assignments
    )
    report = DeduplicationReport(
        original_documents=original_documents,
        extracted_message_occurrences=len(ordered),
        unique_canonical_messages=len(canonical_ids),
        duplicate_occurrences=duplicate_occurrences,
        automatically_merged_occurrences=merged_occurrences,
        candidates_flagged_for_review=sum(
            not candidate.automatically_merged for candidate in candidates
        ),
        candidates=candidates,
    )
    return DeduplicationResult(
        assignments=assignments,
        candidates=candidates,
        report=report,
    )


def _strategy_rank(strategy: MatchingStrategy) -> int:
    return {
        MatchingStrategy.EXACT_MESSAGE_ID: 0,
        MatchingStrategy.NORMALIZED_FULL_MESSAGE: 1,
        MatchingStrategy.BODY_SENDER_SUBJECT_DATE: 2,
        MatchingStrategy.NEAR_DUPLICATE: 3,
    }[strategy]
