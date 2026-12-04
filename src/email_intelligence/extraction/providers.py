"""Replaceable structured-output provider interface and implementations."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import ValidationError

from email_intelligence.extraction.models import EntityExtractionOutput
from email_intelligence.models import Message

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderResponse:
    output: EntityExtractionOutput
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost: Decimal | None


class ProviderCallError(Exception):
    """Provider request failure with token usage when a response supplied it."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        model: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        estimated_cost: Decimal | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.estimated_cost = estimated_cost
        self.retryable = retryable


class EntityExtractionProvider(Protocol):
    provider_name: str
    model_name: str

    def extract(
        self,
        message: Message,
        *,
        prompt: str,
    ) -> ProviderResponse: ...


class OpenAICompatibleProvider:
    """Use a chat-completions-compatible endpoint with strict JSON schema output."""

    provider_name = "openai-compatible"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        endpoint: str = "https://api.openai.com/v1/chat/completions",
        timeout_seconds: float = 60,
        input_cost_per_million: Decimal | None = None,
        output_cost_per_million: Decimal | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key must not be blank")
        if not model.strip():
            raise ValueError("model must not be blank")
        if input_cost_per_million is not None and input_cost_per_million < 0:
            raise ValueError("input_cost_per_million must not be negative")
        if output_cost_per_million is not None and output_cost_per_million < 0:
            raise ValueError("output_cost_per_million must not be negative")
        if (input_cost_per_million is None) != (output_cost_per_million is None):
            raise ValueError("both input and output token prices must be configured together")
        self._api_key = api_key
        self.model_name = model
        self._endpoint = endpoint
        self.cache_identity = f"{self.provider_name}:{endpoint}"
        self._timeout_seconds = timeout_seconds
        self._input_cost_per_million = input_cost_per_million
        self._output_cost_per_million = output_cost_per_million

    def extract(self, message: Message, *, prompt: str) -> ProviderResponse:
        request_body = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": (
                        "Extract entities from this message body only. "
                        "Offsets must use this exact body.\n\n"
                        f"<message_body>\n{message.body}\n</message_body>"
                    ),
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "entity_extraction",
                    "strict": True,
                    "schema": _openai_schema(EntityExtractionOutput.model_json_schema()),
                },
            },
        }
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(request_body).encode("utf-8"),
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
            status = exc.code
            raise ProviderCallError(
                f"Provider returned HTTP {status}.",
                provider=self.provider_name,
                model=self.model_name,
                retryable=status == 429 or status >= 500,
            ) from exc
        except (
            urllib.error.URLError,
            TimeoutError,
            UnicodeError,
            json.JSONDecodeError,
        ) as exc:
            raise ProviderCallError(
                f"Provider request failed: {exc}",
                provider=self.provider_name,
                model=self.model_name,
            ) from exc
        except OSError as exc:
            raise ProviderCallError(
                f"Provider request failed: {exc}",
                provider=self.provider_name,
                model=self.model_name,
            ) from exc

        if not isinstance(payload, dict):
            payload = {}
        usage = payload.get("usage", {})
        if not isinstance(usage, dict):
            usage = {}
        input_tokens = _optional_int(usage.get("prompt_tokens"))
        output_tokens = _optional_int(usage.get("completion_tokens"))
        estimated_cost = self._estimate_cost(input_tokens, output_tokens)
        try:
            content = payload["choices"][0]["message"]["content"]
            output = EntityExtractionOutput.model_validate_json(content)
        except (KeyError, IndexError, TypeError, ValidationError, ValueError) as exc:
            log.warning("provider returned invalid structured entity output")
            raise ProviderCallError(
                "Provider returned invalid structured entity output.",
                provider=self.provider_name,
                model=self.model_name,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost=estimated_cost,
                retryable=True,
            ) from exc
        return ProviderResponse(
            output=output,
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


class MockProvider:
    """A deterministic provider double; it never makes network calls."""

    provider_name = "mock"

    def __init__(
        self,
        output: EntityExtractionOutput | None = None,
        *,
        model: str = "mock-entity-extractor",
    ) -> None:
        self.model_name = model
        self._output = output or EntityExtractionOutput()
        self.calls: list[str] = []
        self.cache_identity = f"{self.provider_name}:{model}"
        self.is_mock = True

    def extract(self, message: Message, *, prompt: str) -> ProviderResponse:
        del prompt
        self.calls.append(message.message_id)
        return ProviderResponse(
            output=self._output,
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=0,
            output_tokens=0,
            estimated_cost=Decimal(0),
        )


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _openai_schema(schema: dict[str, object]) -> dict[str, object]:
    """OpenAI strict JSON schema requires every object property to be required."""
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            schema["required"] = list(properties)
            schema["additionalProperties"] = False
            for property_schema in properties.values():
                if isinstance(property_schema, dict):
                    _openai_schema(property_schema)
    for key in ("items", "anyOf", "allOf", "oneOf", "$defs"):
        nested = schema.get(key)
        if isinstance(nested, dict):
            _openai_schema(nested)
        elif isinstance(nested, list):
            for child in nested:
                if isinstance(child, dict):
                    _openai_schema(child)
    return schema
