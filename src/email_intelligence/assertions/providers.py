"""Replaceable structured-assertion extraction provider interface and implementations."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from pydantic import ValidationError

from email_intelligence.assertions.models import AssertionExtractionOutput
from email_intelligence.extraction.providers import ProviderCallError, _openai_schema, _optional_int
from email_intelligence.models import Message

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AssertionProviderResponse:
    output: AssertionExtractionOutput
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost: Decimal | None


class AssertionExtractionProvider(Protocol):
    provider_name: str
    model_name: str

    def extract_assertions(
        self,
        message: Message,
        *,
        prompt: str,
    ) -> AssertionProviderResponse: ...

class OpenAICompatibleAssertionProvider:
    """Use an OpenAI-compatible endpoint with strict JSON schema output for assertions."""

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
        if (input_cost_per_million is None) != (output_cost_per_million is None):
            raise ValueError("both input and output token prices must be configured together")
        self._api_key = api_key
        self.model_name = model
        self._endpoint = endpoint
        self.cache_identity = f"{self.provider_name}:{endpoint}"
        self._timeout_seconds = timeout_seconds
        self._input_cost_per_million = input_cost_per_million
        self._output_cost_per_million = output_cost_per_million

    def extract_assertions(self, message: Message, *, prompt: str) -> AssertionProviderResponse:
        request_body = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": (
                        "Extract evidence-backed assertions and relationships from this message body only. "
                        "Offsets must use this exact body.\n\n"
                        f"<message_body>\n{message.body}\n</message_body>"
                    ),
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "assertion_extraction",
                    "strict": True,
                    "schema": _openai_schema(AssertionExtractionOutput.model_json_schema()),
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
            OSError,
        ) as exc:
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
            output = AssertionExtractionOutput.model_validate_json(content)
        except (KeyError, IndexError, TypeError, ValidationError, ValueError) as exc:
            log.warning("provider returned invalid structured assertion output")
            raise ProviderCallError(
                "Provider returned invalid structured assertion output.",
                provider=self.provider_name,
                model=self.model_name,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost=estimated_cost,
                retryable=True,
            ) from exc
        return AssertionProviderResponse(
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



class MockAssertionProvider:
    """A deterministic provider double for structured assertion extraction."""

    provider_name = "mock"

    def __init__(
        self,
        output: AssertionExtractionOutput | None = None,
        *,
        model: str = "mock-assertion-extractor",
    ) -> None:
        self.model_name = model
        self._output = output or AssertionExtractionOutput()
        self.calls: list[str] = []
        self.cache_identity = f"{self.provider_name}:{model}"
        self.is_mock = True

    def extract_assertions(self, message: Message, *, prompt: str) -> AssertionProviderResponse:
        del prompt
        self.calls.append(message.message_id)
        return AssertionProviderResponse(
            output=self._output,
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=0,
            output_tokens=0,
            estimated_cost=Decimal(0),
        )
