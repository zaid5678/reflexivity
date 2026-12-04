"""Run deterministic deduplication over persisted message occurrences."""

from __future__ import annotations

from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.deduplication.models import DeduplicationReport
from email_intelligence.storage.repository import Repository


def deduplicate_repository(repository: Repository) -> DeduplicationReport:
    """Recompute and persist canonical links without changing source records."""
    messages = repository.list_messages()
    result = deduplicate_messages(
        messages,
        original_documents=repository.count_documents(),
    )
    repository.replace_deduplication(result.assignments, result.candidates)
    return result.report
