"""Canonical-message entity extraction, validation, caching, and audit logging."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from pydantic import ValidationError

from email_intelligence.extraction.models import (
    EntityExtractionOutput,
    EntityExtractionReport,
    EntityMention,
    ExtractionFailure,
)
from email_intelligence.extraction.providers import (
    EntityExtractionProvider,
    ProviderCallError,
    ProviderResponse,
)
from email_intelligence.models import (
    ModelCall,
    ProcessingRun,
    ProcessingRunStatus,
)
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)
_PROMPT_PATH = "prompts/entity_extraction.txt"
_PURPOSE = "structured_entity_extraction"


def _load_prompt() -> str:
    from importlib.resources import files

    return files("email_intelligence.extraction").joinpath(_PROMPT_PATH).read_text(
        encoding="utf-8"
    )


def _input_hash(message_body: str, prompt: str) -> str:
    payload = f"{prompt}\0{message_body}".encode()
    return hashlib.sha256(payload).hexdigest()


def _cache_key(
    canonical_message_id: str,
    input_hash: str,
    provider: EntityExtractionProvider,
) -> str:
    identity = getattr(provider, "cache_identity", provider.provider_name)
    return hashlib.sha256(
        f"{canonical_message_id}\0{input_hash}\0{identity}\0{provider.model_name}".encode()
    ).hexdigest()


def _validated_mentions(
    output: EntityExtractionOutput,
    *,
    message_id: str,
    document_id: str,
    message_body: str,
    cache_key: str,
) -> list[EntityMention]:
    mentions: list[EntityMention] = []
    for position, mention in enumerate(output.entities):
        if mention.character_end > len(message_body):
            raise ValueError("entity quote offsets exceed the canonical message body")
        if (
            message_body[mention.character_start : mention.character_end]
            != mention.source_quote
        ):
            raise ValueError("entity source quote does not match canonical message offsets")
        mention_id = str(
            uuid5(
                NAMESPACE_URL,
                f"email-intelligence:entity-extraction:{cache_key}:{position}",
            )
        )
        mentions.append(
            EntityMention(
                mention_id=mention_id,
                mentioned_name=mention.mentioned_name,
                entity_type=mention.entity_type,
                alternative_types=mention.alternative_types,
                source_quote=mention.source_quote,
                message_id=message_id,
                document_id=document_id,
                character_start=mention.character_start,
                character_end=mention.character_end,
                extraction_confidence=mention.extraction_confidence,
                contextual_information=mention.contextual_information,
            )
        )
    return mentions


def _model_call(
    response: ProviderResponse | ProviderCallError,
    *,
    processing_run_id: str,
    canonical_message_id: str,
    attempt: int,
) -> ModelCall:
    return ModelCall(
        purpose=f"{_PURPOSE}:{canonical_message_id}:attempt_{attempt}",
        model=f"{response.provider}/{response.model}",
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        estimated_cost=response.estimated_cost,
        processing_run_id=processing_run_id,
    )


def _record_model_call(
    repository: Repository,
    response: ProviderResponse | ProviderCallError,
    *,
    processing_run_id: str,
    canonical_message_id: str,
    attempt: int,
) -> None:
    call = _model_call(
        response,
        processing_run_id=processing_run_id,
        canonical_message_id=canonical_message_id,
        attempt=attempt,
    )
    repository.add_model_call(call)
    log.info(
        "entity extraction model call recorded",
        extra={
            "call_id": call.call_id,
            "processing_run_id": processing_run_id,
            "canonical_message_id": canonical_message_id,
            "provider": response.provider,
            "model": response.model,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "estimated_cost": (
                str(response.estimated_cost) if response.estimated_cost is not None else None
            ),
        },
    )


def extract_canonical_entities(
    repository: Repository,
    provider: EntityExtractionProvider,
    *,
    limit: int | None = None,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
) -> EntityExtractionReport:
    """Extract entities once per canonical message; retry failures and reuse cache."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least one")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least one")
    if retry_delay_seconds < 0:
        raise ValueError("retry_delay_seconds must not be negative")

    all_canonical = repository.list_canonical_messages()
    all_messages = repository.list_messages()
    if all_messages and not all_canonical:
        raise ValueError("Run message deduplication before entity extraction.")
    messages = all_canonical[:limit] if limit is not None else all_canonical
    prompt = _load_prompt()
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    run = ProcessingRun(
        stage="entity_extraction",
        status=ProcessingRunStatus.IN_PROGRESS,
        parameters={
            "provider": provider.provider_name,
            "model": provider.model_name,
            "prompt_sha256": prompt_hash,
            "limit": limit,
        },
    )
    repository.add_processing_run(run)

    failures: list[ExtractionFailure] = []
    all_mentions: list[EntityMention] = []
    processed = 0
    cache_hits = 0
    try:
        for message in messages:
            input_hash = _input_hash(message.body, prompt)
            cache_key = _cache_key(message.message_id, input_hash, provider)
            cached = repository.get_cached_entity_extraction(cache_key)
            if cached is not None:
                cached_output = EntityExtractionOutput.model_validate_json(
                    cached["result_json"]
                )
                cached_mentions = _validated_mentions(
                    cached_output,
                    message_id=message.message_id,
                    document_id=message.document_id,
                    message_body=message.body,
                    cache_key=cache_key,
                )
                all_mentions.extend(cached_mentions)
                cache_hits += 1
                continue

            processed += 1
            validated_output: EntityExtractionOutput | None = None
            mentions: list[EntityMention] = []
            last_error = "Extraction did not produce output."
            attempts = 0
            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                try:
                    response = provider.extract(message, prompt=prompt)
                except ProviderCallError as exc:
                    if not getattr(provider, "is_mock", False):
                        _record_model_call(
                            repository,
                            exc,
                            processing_run_id=run.processing_run_id,
                            canonical_message_id=message.message_id,
                            attempt=attempt,
                        )
                    last_error = str(exc)
                    if not exc.retryable or attempt == max_attempts:
                        break
                else:
                    if not getattr(provider, "is_mock", False):
                        _record_model_call(
                            repository,
                            response,
                            processing_run_id=run.processing_run_id,
                            canonical_message_id=message.message_id,
                            attempt=attempt,
                        )
                    try:
                        mentions = _validated_mentions(
                            response.output,
                            message_id=message.message_id,
                            document_id=message.document_id,
                            message_body=message.body,
                            cache_key=cache_key,
                        )
                    except (ValidationError, ValueError) as exc:
                        last_error = str(exc)
                        if attempt == max_attempts:
                            break
                    else:
                        validated_output = response.output
                        repository.add_entity_extraction(
                            extraction_id=str(
                                uuid5(NAMESPACE_URL, f"email-intelligence:{cache_key}")
                            ),
                            cache_key=cache_key,
                            message=message,
                            provider=response.provider,
                            model=response.model,
                            input_hash=input_hash,
                            output=validated_output,
                            mentions=mentions,
                            created_at=datetime.now(UTC).isoformat(),
                        )
                        all_mentions.extend(mentions)
                        break
                if attempt < max_attempts:
                    sleep(retry_delay_seconds * (2 ** (attempt - 1)))

            if validated_output is None:
                failures.append(
                    ExtractionFailure(
                        canonical_message_id=message.message_id,
                        document_id=message.document_id,
                        error=last_error,
                        attempts=attempts,
                    )
                )
    except (sqlite3.Error, OSError, ValueError, ValidationError, RuntimeError) as exc:
        failed_run = run.model_copy(
            update={
                "status": ProcessingRunStatus.FAILED,
                "completed_at": datetime.now(UTC),
                "error_message": f"Extraction run aborted: {exc}",
            }
        )
        repository.update_processing_run(failed_run)
        raise

    finished_run = run.model_copy(
        update={
            "status": ProcessingRunStatus.FAILED if failures else ProcessingRunStatus.COMPLETED,
            "completed_at": datetime.now(UTC),
            "error_message": (
                f"{len(failures)} canonical message(s) failed."
                if failures
                else None
            ),
        }
    )
    repository.update_processing_run(finished_run)
    return EntityExtractionReport(
        original_documents=repository.count_documents(),
        canonical_messages=len(all_canonical),
        processed_messages=processed,
        cache_hits=cache_hits,
        failed_messages=len(failures),
        entities_extracted=len(all_mentions),
        provider=provider.provider_name,
        model=provider.model_name,
        run_id=run.processing_run_id,
        sample_mode=limit is not None,
        failures=failures,
        entities=all_mentions,
    )
