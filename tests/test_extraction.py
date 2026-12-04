from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.extraction.models import EntityExtractionOutput, EntityMentionOutput
from email_intelligence.extraction.providers import (
    MockProvider,
    OpenAICompatibleProvider,
    ProviderCallError,
    ProviderResponse,
)
from email_intelligence.extraction.service import extract_canonical_entities
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def _entity_output(
    body: str,
    *,
    start: int,
    end: int,
    name: str,
    entity_type: str = "organisation",
    source_quote: str | None = None,
) -> EntityExtractionOutput:
    return EntityExtractionOutput(
        entities=[
            EntityMentionOutput(
                mentioned_name=name,
                entity_type=entity_type,  # type: ignore[arg-type]
                source_quote=source_quote or body[start:end],
                character_start=start,
                character_end=end,
                extraction_confidence=0.91,
                contextual_information="Mentioned in a specific project context.",
            )
        ]
    )


def _store_message(
    repository: Repository,
    corpus: Path,
    name: str,
    body: str,
    *,
    rfc_message_id: str | None = None,
) -> Message:
    path = corpus / name
    path.write_text(body, encoding="utf-8")
    document = load_document(path, corpus)
    repository.add_document(document)
    message = Message(
        message_id=f"message-{name}",
        document_id=document.document_id,
        body=body,
        sender="sender@example.test",
        subject="Business update",
        rfc_message_id=rfc_message_id,
    )
    repository.add_message(message)
    result = deduplicate_messages([message], original_documents=1)
    repository.replace_deduplication(result.assignments, result.candidates)
    return message


class SequenceProvider:
    provider_name = "test-provider"
    model_name = "test-model"

    def __init__(
        self,
        outputs: list[EntityExtractionOutput | ProviderCallError],
    ) -> None:
        self.outputs = outputs
        self.calls = 0

    def extract(self, message: Message, *, prompt: str) -> ProviderResponse:
        del message, prompt
        result = self.outputs[self.calls]
        self.calls += 1
        if isinstance(result, ProviderCallError):
            raise result
        return ProviderResponse(
            output=result,
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=123,
            output_tokens=45,
            estimated_cost=Decimal("0.00123"),
        )


def test_extraction_uses_only_canonical_messages_and_caches_results(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Xcel requested training at their offices in Denver."
    mention = _entity_output(body, start=0, end=4, name="Xcel")
    with open_database(tmp_path / "extract.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        first = _store_message(
            repository,
            corpus,
            "first",
            body,
            rfc_message_id="<same@example.test>",
        )
        second = _store_message(
            repository,
            corpus,
            "second",
            body,
            rfc_message_id="<same@example.test>",
        )
        duplicate_result = deduplicate_messages([first, second], original_documents=2)
        repository.replace_deduplication(
            duplicate_result.assignments,
            duplicate_result.candidates,
        )
        provider = MockProvider(mention)

        report = extract_canonical_entities(repository, provider, retry_delay_seconds=0)
        again = extract_canonical_entities(repository, provider, retry_delay_seconds=0)

        assert report.original_documents == 2
        assert report.canonical_messages == 1
        assert report.processed_messages == 1
        assert report.cache_hits == 0
        assert report.entities_extracted == 1
        assert report.entities[0].mentioned_name == "Xcel"
        assert report.entities[0].source_quote == "Xcel"
        assert report.entities[0].message_id == duplicate_result.assignments[0].canonical_message_id
        assert report.entities[0].document_id in {first.document_id, second.document_id}
        assert provider.calls == [report.entities[0].message_id]
        assert again.cache_hits == 1
        assert again.processed_messages == 0
        assert len(provider.calls) == 1
        assert connection.execute("SELECT count(*) FROM model_calls").fetchone()[0] == 0
        mention_count = connection.execute(
            "SELECT count(*) FROM extracted_entity_mentions"
        ).fetchone()[0]
        assert mention_count == 1
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM entities").fetchone()[0] == 0


def test_source_offset_validation_retries_and_logs_every_real_call(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "The Red Rock expansion project affects Station 4."
    with open_database(tmp_path / "retry.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        message = _store_message(repository, corpus, "email", body)
        bad = _entity_output(
            body,
            start=0,
            end=8,
            name="Red Rock",
            source_quote="Red Rock",
        )
        start = body.index("Red Rock")
        good = _entity_output(body, start=start, end=start + len("Red Rock"), name="Red Rock")
        provider = SequenceProvider([bad, good])

        report = extract_canonical_entities(
            repository,
            provider,
            max_attempts=2,
            retry_delay_seconds=0,
            sleep=lambda _: None,
        )

        assert report.failed_messages == 0
        assert report.entities[0].message_id == message.message_id
        assert provider.calls == 2
        calls = connection.execute(
            """
            SELECT purpose, input_tokens, output_tokens, estimated_cost
            FROM model_calls ORDER BY rowid
            """
        ).fetchall()
        assert len(calls) == 2
        assert [row["input_tokens"] for row in calls] == [123, 123]
        assert [row["output_tokens"] for row in calls] == [45, 45]
        assert all(row["estimated_cost"] == "0.00123" for row in calls)
        assert "attempt_1" in calls[0]["purpose"]
        assert "attempt_2" in calls[1]["purpose"]


def test_provider_request_uses_structured_schema_and_body_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = "A project update mentions Red Rock station."
    start = body.index("Red Rock")
    output = _entity_output(body, start=start, end=start + len("Red Rock"), name="Red Rock")
    response_payload = {
        "choices": [{"message": {"content": output.model_dump_json()}}],
        "usage": {"prompt_tokens": 88, "completion_tokens": 16},
    }
    captured: dict[str, object] = {}

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(response_payload).encode("utf-8")

    def fake_urlopen(request: object, timeout: float) -> FakeResponse:
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(
        "email_intelligence.extraction.providers.urllib.request.urlopen",
        fake_urlopen,
    )
    provider = OpenAICompatibleProvider(
        api_key="test-key",
        model="test-model",
        input_cost_per_million=Decimal("2"),
        output_cost_per_million=Decimal("8"),
    )
    message = Message(
        message_id="provider-message",
        document_id="provider-document",
        body=body,
        recipients=["visible-to@example.test"],
        cc=["do-not-use-cc@example.test"],
    )

    result = provider.extract(message, prompt="Extract only from body.")
    request = captured["request"]
    request_body = json.loads(request.data.decode("utf-8"))  # type: ignore[attr-defined]
    request_text = json.dumps(request_body)

    assert result.input_tokens == 88
    assert result.output_tokens == 16
    assert result.estimated_cost == Decimal("0.000304")
    assert body in request_text
    assert "do-not-use-cc@example.test" not in request_text
    assert request_body["response_format"]["type"] == "json_schema"
    assert request_body["response_format"]["json_schema"]["strict"] is True
    assert captured["timeout"] == 60


def test_extraction_failure_is_reported_after_retry_limit(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "A project named Red Rock is under review."
    with open_database(tmp_path / "failure.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        message = _store_message(repository, corpus, "email", body)
        invalid = _entity_output(body, start=0, end=3, name="A", source_quote="A")
        provider = SequenceProvider([invalid, invalid])

        report = extract_canonical_entities(
            repository,
            provider,
            max_attempts=2,
            retry_delay_seconds=0,
            sleep=lambda _: None,
        )

        assert report.failed_messages == 1
        assert report.failures[0].canonical_message_id == message.message_id
        assert report.failures[0].attempts == 2
        run = connection.execute(
            "SELECT status, error_message FROM processing_runs WHERE processing_run_id = ?",
            (report.run_id,),
        ).fetchone()
        assert run["status"] == "failed"
        assert "1 canonical message" in run["error_message"]


def test_retryable_provider_failure_is_audited_before_retry(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "A project named Red Rock is under review."
    with open_database(tmp_path / "provider-error.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        message = _store_message(repository, corpus, "email", body)
        provider_error = ProviderCallError(
            "temporary provider error",
            provider="test-provider",
            model="test-model",
        )
        valid = EntityExtractionOutput()
        provider = SequenceProvider([provider_error, valid])

        report = extract_canonical_entities(
            repository,
            provider,
            max_attempts=2,
            retry_delay_seconds=0,
            sleep=lambda _: None,
        )

        assert report.failed_messages == 0
        assert provider.calls == 2
        assert report.canonical_messages == 1
        calls = connection.execute(
            "SELECT input_tokens, output_tokens FROM model_calls ORDER BY rowid"
        ).fetchall()
        assert len(calls) == 2
        assert calls[0]["input_tokens"] is None
        assert calls[0]["output_tokens"] is None
        assert calls[1]["input_tokens"] == 123
        assert calls[1]["output_tokens"] == 45
        assert message.message_id in connection.execute(
            "SELECT purpose FROM model_calls ORDER BY rowid"
        ).fetchone()[0]
