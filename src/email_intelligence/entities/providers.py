"""Optional provider interface for suggestions on ambiguous entity pairs."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Protocol

from pydantic import ValidationError

from email_intelligence.models.entity_resolution import (
    EntityResolutionCandidate,
    ResolutionSuggestion,
    ResolutionSuggestionPayload,
)


class ResolutionSuggestionProvider(Protocol):
    provider_name: str
    model_name: str

    def suggest(self, candidate: EntityResolutionCandidate) -> ResolutionSuggestion: ...


class ResolutionSuggestionError(Exception):
    """Expected failure from an optional entity-resolution suggestion provider."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        model: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        estimated_cost: Decimal | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.estimated_cost = estimated_cost


class OpenAICompatibleResolutionSuggestionProvider:
    """Ask an OpenAI-compatible endpoint for review suggestions, never merge decisions."""

    provider_name = "openai-compatible"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        endpoint: str,
        input_cost_per_million: Decimal | None = None,
        output_cost_per_million: Decimal | None = None,
        timeout_seconds: float = 60,
    ) -> None:
        if not api_key.strip() or not model.strip() or not endpoint.strip():
            raise ValueError("api_key, model, and endpoint must not be blank")
        if (input_cost_per_million is None) != (output_cost_per_million is None):
            raise ValueError("both input and output token prices must be configured together")
        if (
            (input_cost_per_million is not None and input_cost_per_million < 0)
            or (output_cost_per_million is not None and output_cost_per_million < 0)
        ):
            raise ValueError("token prices must not be negative")
        self.model_name = model
        self._api_key = api_key
        self._endpoint = endpoint
        self._input_cost_per_million = input_cost_per_million
        self._output_cost_per_million = output_cost_per_million
        self._timeout_seconds = timeout_seconds

    def suggest(self, candidate: EntityResolutionCandidate) -> ResolutionSuggestion:
        evidence = {
            "entity_a": {
                "name": candidate.entity_a_name,
                "type": candidate.entity_a_type,
                "aliases": candidate.entity_a_aliases,
            },
            "entity_b": {
                "name": candidate.entity_b_name,
                "type": candidate.entity_b_type,
                "aliases": candidate.entity_b_aliases,
            },
            "deterministic_signals": candidate.matching_signals,
            "name_similarity": candidate.name_similarity,
            "context_similarity": candidate.context_similarity,
        }
        request_body = {
            "model": self.model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Suggest whether this pair needs human review. Deterministic "
                        "similarity is not proof of identity. Never make an automatic "
                        "merge decision; use REVIEW_REQUIRED whenever identity is uncertain. "
                        "Do not infer identity or invent facts. Return a concise rationale."
                    ),
                },
                {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "entity_resolution_suggestion",
                    "strict": True,
                    "schema": _strict_schema(ResolutionSuggestionPayload.model_json_schema()),
                },
            },
        }
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(request_body).encode(),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ResolutionSuggestionError(
                f"Suggestion provider returned HTTP {exc.code}.",
                provider=self.provider_name,
                model=self.model_name,
            ) from exc
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
            raise ResolutionSuggestionError(
                f"Suggestion provider request failed: {exc}",
                provider=self.provider_name,
                model=self.model_name,
            ) from exc
        except OSError as exc:
            raise ResolutionSuggestionError(
                f"Suggestion provider request failed: {exc}",
                provider=self.provider_name,
                model=self.model_name,
            ) from exc

        if not isinstance(payload, dict):
            payload = {}
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        input_tokens = _token_count(usage.get("prompt_tokens"))
        output_tokens = _token_count(usage.get("completion_tokens"))
        estimated_cost = self._estimate_cost(input_tokens, output_tokens)
        try:
            content = payload["choices"][0]["message"]["content"]
            result = ResolutionSuggestionPayload.model_validate_json(content)
        except (KeyError, IndexError, TypeError, ValidationError, ValueError) as exc:
            raise ResolutionSuggestionError(
                "Suggestion provider returned invalid structured output.",
                provider=self.provider_name,
                model=self.model_name,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost=estimated_cost,
            ) from exc
        return ResolutionSuggestion(
            suggested_outcome=result.suggested_outcome,
            rationale=result.rationale,
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost=estimated_cost,
        )

    def _estimate_cost(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
    ) -> Decimal | None:
        if (
            self._input_cost_per_million is None
            or self._output_cost_per_million is None
            or input_tokens is None
            or output_tokens is None
        ):
            return None
        return (
            Decimal(input_tokens) * self._input_cost_per_million
            + Decimal(output_tokens) * self._output_cost_per_million
        ) / Decimal(1_000_000)


def _token_count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _strict_schema(schema: dict[str, object]) -> dict[str, object]:
    if schema.get("type") == "object":
        properties = schema.get("properties")
        if isinstance(properties, dict):
            schema["required"] = list(properties)
            schema["additionalProperties"] = False
            for value in properties.values():
                if isinstance(value, dict):
                    _strict_schema(value)
    for key in ("items", "anyOf", "allOf", "oneOf", "$defs"):
        nested = schema.get(key)
        if isinstance(nested, dict):
            _strict_schema(nested)
        elif isinstance(nested, list):
            for value in nested:
                if isinstance(value, dict):
                    _strict_schema(value)
    return schema
