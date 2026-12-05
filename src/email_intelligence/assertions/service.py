"""Canonical-message assertion extraction, entity resolution/linking, validation, caching, and audit logging."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from email_intelligence.assertions.models import (
    AssertionExtractionOutput,
    AssertionExtractionReport,
    AssertionExtractionFailure,
)
from email_intelligence.assertions.providers import (
    AssertionExtractionProvider,
)
from email_intelligence.models import (
    Assertion,
    Evidence,
    Relationship,
    ModelCall,
    ProcessingRun,
    ProcessingRunStatus,
    Entity,
    EntityAlias,
)
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)
_PROMPT_PATH = "prompts/assertion_extraction.txt"
_PURPOSE = "structured_assertion_extraction"


def _load_prompt() -> str:
    from importlib.resources import files

    return files("email_intelligence.assertions").joinpath(_PROMPT_PATH).read_text(
        encoding="utf-8"
    )
def _input_hash(message_body: str, prompt: str) -> str:
    payload = f"{prompt}\0{message_body}".encode()
    return hashlib.sha256(payload).hexdigest()


def _cache_key(
    canonical_message_id: str,
    input_hash: str,
    provider: AssertionExtractionProvider,
) -> str:
    identity = getattr(provider, "cache_identity", provider.provider_name)
    return hashlib.sha256(
        f"{canonical_message_id}\0{input_hash}\0{identity}\0{provider.model_name}".encode()
    ).hexdigest()


def _get_or_create_entity(
    repository: Repository,
    name: str,
    *,
    entity_type: str = "organisation",
    message_id: str,
) -> str:
    cleaned = name.strip()
    for entity in repository.list_entities():
        if entity.canonical_name.casefold() == cleaned.casefold():
            return entity.entity_id
        for alias in repository.list_entity_aliases(entity.entity_id):
            if alias.alias_text.casefold() == cleaned.casefold():
                return entity.entity_id

    entity_id = str(
        uuid5(
            NAMESPACE_URL,
            f"email-intelligence:entity:{cleaned.casefold()}",
        )
    )
    existing = repository.get_entity(entity_id)
    if existing is not None:
        return entity_id

    entity = Entity(
        entity_id=entity_id,
        entity_type=entity_type,
        canonical_name=cleaned,
        aliases=[cleaned],
    )
    repository.add_entity(entity)
    alias = EntityAlias(
        entity_id=entity_id,
        alias_text=cleaned,
        source_message_id=message_id,
    )
    try:
        repository.add_entity_alias(alias)
    except Exception:
        pass
    return entity_id


def extract_canonical_assertions(
    repository: Repository,
    provider: AssertionExtractionProvider,
    *,
    limit: int | None = None,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
) -> AssertionExtractionReport:
    """Extract evidence-backed assertions and relationships per canonical message."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least one")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least one")
    if retry_delay_seconds < 0:
        raise ValueError("retry_delay_seconds must not be negative")

    all_canonical = repository.list_canonical_messages()
    all_messages = repository.list_messages()
    if all_messages and not all_canonical:
        raise ValueError("Run message deduplication before assertion extraction.")
    messages = all_canonical[:limit] if limit is not None else all_canonical
    prompt = _load_prompt()
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    run = ProcessingRun(
        stage="assertion_extraction",
        status=ProcessingRunStatus.IN_PROGRESS,
        parameters={
            "provider": provider.provider_name,
            "model": provider.model_name,
            "prompt_sha256": prompt_hash,
            "limit": limit,
        },
    )
    repository.add_processing_run(run)
    failures: list[AssertionExtractionFailure] = []
    total_assertions = 0
    total_relationships = 0
    processed = 0
    cache_hits = 0

    try:
        for message in messages:
            cached = repository.list_assertions_for_message(message.message_id)
            if cached:
                cache_hits += 1
                total_assertions += len(cached)
                continue
            processed += 1
            validated_output: AssertionExtractionOutput | None = None
            last_error = "Extraction failed."
            attempts = 0
            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                try:
                    response = provider.extract_assertions(message, prompt=prompt)
                except Exception as exc:
                    last_error = str(exc)
                    if attempt == max_attempts:
                        break
                else:
                    try:
                        output = response.output
                        for item in output.assertions:
                                if item.character_end > len(message.body) or message.body[item.character_start : item.character_end] != item.source_quote:
                                    raise ValueError("assertion source quote does not match canonical message offsets")
                    except (ValidationError, ValueError) as exc:
                        last_error = str(exc)
                        if attempt == max_attempts:
                            break
                    else:
                        validated_output = output
                        with repository.atomic():
                            for item in validated_output.assertions:
                                subject_id = _get_or_create_entity(repository, item.subject_entity_name, message_id=message.message_id)
                                object_entity_id = _get_or_create_entity(repository, item.target_entity_name, message_id=message.message_id) if item.target_entity_name else None
                                assertion_id = str(uuid5(NAMESPACE_URL, f"assertion:{message.message_id}:{item.predicate}:{item.character_start}"))
                                if repository.get_assertion(assertion_id) is not None:
                                    continue
                                repository.add_assertion(Assertion(
                                    assertion_id=assertion_id,
                                    subject_entity_id=subject_id,
                                    predicate=item.predicate,
                                    object_value=item.object_value,
                                    object_entity_id=object_entity_id,
                                    value_qualifier=item.value_qualifier,
                                    polarity=item.polarity,
                                    certainty=item.certainty,
                                    epistemic_status=item.epistemic_status,
                                    temporal_status=item.temporal_status,
                                    valid_from=item.valid_from,
                                    valid_to=item.valid_to,
                                    source_message_id=message.message_id,
                                    extraction_confidence=item.extraction_confidence,
                                    supersedes_assertion_id=item.supersedes_assertion_id,
                                ))
                                total_assertions += 1
                                repository.add_evidence(Evidence(
                                    evidence_id=str(uuid5(NAMESPACE_URL, f"evidence:{assertion_id}")),
                                    document_id=message.document_id,
                                    message_id=message.message_id,
                                    exact_quote=item.source_quote,
                                    character_start=item.character_start,
                                    character_end=item.character_end,
                                    assertion_id=assertion_id,
                                ))
                                if object_entity_id is not None:
                                    repository.add_relationship(Relationship(
                                        relationship_id=str(uuid5(NAMESPACE_URL, f"relationship:{assertion_id}")),
                                        assertion_id=assertion_id,
                                        subject_entity_id=subject_id,
                                        predicate=item.predicate,
                                        object_entity_id=object_entity_id,
                                    ))
                                    total_relationships += 1
                        break
                if attempt < max_attempts:
                    sleep(retry_delay_seconds * (2 ** (attempt - 1)))
            if validated_output is None:
                failures.append(AssertionExtractionFailure(
                    canonical_message_id=message.message_id,
                    document_id=message.document_id,
                    error=last_error,
                    attempts=attempts,
                ))
    except (sqlite3.Error, OSError, ValueError, ValidationError, RuntimeError) as exc:
        failed_run = run.model_copy(
            update={
                "status": ProcessingRunStatus.FAILED,
                "completed_at": datetime.now(UTC),
                "error_message": f"Assertion extraction run aborted: {exc}",
            }
        )
        repository.update_processing_run(failed_run)
        raise


    finished_run = run.model_copy(
        update={
            "status": ProcessingRunStatus.FAILED if failures else ProcessingRunStatus.COMPLETED,
            "completed_at": datetime.now(UTC),
            "error_message": f"{len(failures)} failed." if failures else None,
        }
    )
    repository.update_processing_run(finished_run)
    return AssertionExtractionReport(
        original_documents=repository.count_documents(),
        canonical_messages=len(all_canonical),
        processed_messages=processed,
        cache_hits=cache_hits,
        failed_messages=len(failures),
        assertions_extracted=total_assertions,
        relationships_extracted=total_relationships,
        provider=provider.provider_name,
        model=provider.model_name,
        run_id=run.processing_run_id,
        sample_mode=limit is not None,
        failures=failures,
    )
