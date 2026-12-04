from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from urllib.request import Request

import pytest

from email_intelligence.entities.providers import (
    OpenAICompatibleResolutionSuggestionProvider,
    ResolutionSuggestionError,
)
from email_intelligence.entities.resolution import (
    decide_entity_resolution,
    normalize_email,
    normalize_entity_name,
    resolve_entities,
)
from email_intelligence.ingestion import load_document
from email_intelligence.models import (
    Assertion,
    Entity,
    EntityResolutionCandidate,
    Message,
    Relationship,
    ResolutionOutcome,
)
from email_intelligence.models.entity_resolution import ResolutionSuggestion
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def _entity(
    repository: Repository,
    entity_id: str,
    name: str,
    entity_type: str,
    *,
    aliases: list[str] | None = None,
    metadata: dict[str, object] | None = None,
) -> Entity:
    entity = Entity(
        entity_id=entity_id,
        canonical_name=name,
        entity_type=entity_type,
        aliases=aliases or [],
        metadata=metadata or {},
    )
    repository.add_entity(entity)
    return entity


def _seed_assertion_and_relationship(
    repository: Repository,
    tmp_path: Path,
    subject_id: str,
    object_id: str,
) -> tuple[str, str]:
    corpus = tmp_path / "corpus"
    corpus.mkdir(exist_ok=True)
    path = corpus / "evidence.eml"
    path.write_text("Evidence for both entities.", encoding="utf-8")
    document = load_document(path, corpus)
    repository.add_document(document)
    message = Message(
        message_id="source-message",
        document_id=document.document_id,
        body="Evidence for both entities.",
        sender="sender@example.test",
    )
    repository.add_message(message)
    assertion = Assertion(
        assertion_id="assertion",
        subject_entity_id=subject_id,
        predicate="works_with",
        object_entity_id=object_id,
        polarity=True,
        certainty=0.9,
        source_message_id=message.message_id,
        extraction_confidence=0.9,
    )
    repository.add_assertion(assertion)
    relationship = Relationship(
        relationship_id="relationship",
        assertion_id=assertion.assertion_id,
        subject_entity_id=subject_id,
        predicate=assertion.predicate,
        object_entity_id=object_id,
    )
    repository.add_relationship(relationship)
    return assertion.assertion_id, relationship.relationship_id


def test_normalization_preserves_email_and_organisation_suffix_behavior() -> None:
    assert normalize_email(" Kevin.Davby@Corvane.COM ") == "kevin.davby@corvane.com"
    assert normalize_entity_name("Acme Ltd.", "organisation") == "acme"
    assert normalize_entity_name("ACME Incorporated", "organization") == "acme"


def test_exact_email_auto_merge_is_idempotent_and_reversible(
    tmp_path: Path,
) -> None:
    with open_database(tmp_path / "resolution.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(
            repository,
            "entity-a",
            "Kevin Davby",
            "person",
            aliases=["kevin.davby@corvane.com"],
        )
        _entity(
            repository,
            "entity-b",
            "K. Davby",
            "person",
            aliases=["KEVIN.DAVBY@CORVANE.COM"],
        )
        assertion_id, relationship_id = _seed_assertion_and_relationship(
            repository,
            tmp_path,
            "entity-a",
            "entity-b",
        )

        report = resolve_entities(repository)
        candidate = report.candidates[0]
        assert candidate.outcome is ResolutionOutcome.AUTO_MERGE
        assert candidate.confidence >= 0.99
        assert report.merge_events_created == 1
        merge_id = repository.active_entity_merge_events()[0].merge_id
        canonical_id = repository.canonical_entity_id("entity-a")
        assert canonical_id == repository.canonical_entity_id("entity-b")
        source_entity = repository.get_entity("entity-a")
        assert source_entity is not None
        assert source_entity.aliases == ["kevin.davby@corvane.com"]
        canonical_aliases = [
            alias.alias_text for alias in repository.list_canonical_entity_aliases("entity-a")
        ]
        assert sorted(canonical_aliases) == sorted(
            ["kevin.davby@corvane.com", "KEVIN.DAVBY@CORVANE.COM"]
        )
        assert repository.get_assertion(assertion_id) is not None
        assert repository.get_relationship(relationship_id) is not None

        second_report = resolve_entities(repository)
        assert second_report.merge_events_created == 0
        assert len(repository.active_entity_merge_events()) == 1

        distinct_decision = decide_entity_resolution(
            repository,
            candidate_id=candidate.candidate_id,
            outcome=ResolutionOutcome.DISTINCT,
            decided_by="reviewer@example.test",
            rationale="The matching mailbox was reused by different people.",
        )
        assert repository.canonical_entity_id("entity-a") != repository.canonical_entity_id(
            "entity-b"
        )
        history = repository.entity_merge_history(merge_id)
        assert [event.action for event in history] == ["MERGE", "REVERSE"]
        assert history[-1].resolution_decision_id == distinct_decision.decision_id
        distinct_report = resolve_entities(repository)
        assert len(distinct_report.confirmed_distinct_entities) == 1
        assert repository.get_assertion(assertion_id) is not None
        assert repository.get_relationship(relationship_id) is not None


def test_similar_names_and_shared_organisation_domains_require_review(
    tmp_path: Path,
) -> None:
    with open_database(tmp_path / "review.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(
            repository,
            "person-a",
            "Kevin Davby",
            "person",
            metadata={"context": "Corvane airport facilities and payment contracts"},
        )
        _entity(
            repository,
            "person-b",
            "Kevin Davy",
            "person",
            metadata={"context": "Corvane airport facilities and payment contracts"},
        )
        _entity(
            repository,
            "org-a",
            "Corvane Logistics",
            "organisation",
            aliases=["corvane.example"],
        )
        _entity(
            repository,
            "org-b",
            "Corvane Payments",
            "organisation",
            aliases=["corvane.example"],
        )

        report = resolve_entities(repository)
        by_pair = {
            frozenset((candidate.entity_a_id, candidate.entity_b_id)): candidate
            for candidate in report.candidates
        }
        name_pair = by_pair[frozenset(("person-a", "person-b"))]
        domain_pair = by_pair[frozenset(("org-a", "org-b"))]
        assert name_pair.outcome is ResolutionOutcome.REVIEW_REQUIRED
        assert name_pair.context_similarity == 1
        assert domain_pair.outcome is ResolutionOutcome.REVIEW_REQUIRED
        assert any(signal.startswith("shared_domain:") for signal in domain_pair.matching_signals)
        assert report.automatically_resolved == []
        assert repository.canonical_entity_id("person-a") == "person-a"
        assert repository.canonical_entity_id("org-a") == "org-a"


def test_exact_name_alias_is_review_only(tmp_path: Path) -> None:
    with open_database(tmp_path / "alias.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(repository, "person-a", "Kevin Davby", "person", aliases=["K. Davby"])
        _entity(repository, "person-b", "K Davby", "person")

        report = resolve_entities(repository)
        candidate = report.candidates[0]
        assert candidate.outcome is ResolutionOutcome.REVIEW_REQUIRED
        assert any(signal.startswith("exact_alias:") for signal in candidate.matching_signals)


def test_organisation_suffix_aliases_are_review_only(tmp_path: Path) -> None:
    with open_database(tmp_path / "suffix.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(repository, "org-a", "Acme Ltd.", "organisation")
        _entity(repository, "org-b", "ACME Incorporated", "organization")

        report = resolve_entities(repository)
        candidate = report.candidates[0]
        assert candidate.outcome is ResolutionOutcome.REVIEW_REQUIRED
        assert candidate.name_similarity == 1
        assert repository.active_entity_merge_events() == []


def test_incompatible_entity_types_are_not_merged_on_email_match(
    tmp_path: Path,
) -> None:
    with open_database(tmp_path / "type-conflict.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(
            repository,
            "entity-a",
            "Kevin Davby",
            "person",
            aliases=["kevin.davby@corvane.com"],
        )
        _entity(
            repository,
            "entity-b",
            "Corvane Logistics",
            "organisation",
            aliases=["kevin.davby@corvane.com"],
        )

        report = resolve_entities(repository)
        candidate = report.candidates[0]
        assert candidate.outcome is ResolutionOutcome.DISTINCT
        assert report.automatically_resolved == []
        assert repository.active_entity_merge_events() == []


def test_llm_suggestion_is_logged_but_never_applied_as_a_decision(
    tmp_path: Path,
) -> None:
    class FixtureSuggestionProvider:
        provider_name = "fixture"
        model_name = "fixture-model"

        def __init__(self) -> None:
            self.calls = 0

        def suggest(self, candidate: EntityResolutionCandidate) -> ResolutionSuggestion:
            del candidate
            self.calls += 1
            return ResolutionSuggestion(
                suggested_outcome=ResolutionOutcome.DISTINCT,
                rationale="Fixture suggests these are separate people.",
                provider=self.provider_name,
                model=self.model_name,
                input_tokens=12,
                output_tokens=5,
                estimated_cost=Decimal("0.0001"),
            )

    with open_database(tmp_path / "suggestion.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _entity(repository, "person-a", "Kevin Davby", "person")
        _entity(repository, "person-b", "Kevin Davy", "person")
        provider = FixtureSuggestionProvider()

        report = resolve_entities(repository, suggestion_provider=provider)

        assert provider.calls == 1
        assert report.llm_suggestions_requested == 1
        assert report.candidates[0].llm_suggested_outcome is ResolutionOutcome.DISTINCT
        assert report.candidates[0].outcome is ResolutionOutcome.REVIEW_REQUIRED
        assert report.automatically_resolved == []
        assert repository.canonical_entity_id("person-a") != repository.canonical_entity_id(
            "person-b"
        )
        call = connection.execute("SELECT * FROM model_calls").fetchone()
        assert call["input_tokens"] == 12
        assert call["output_tokens"] == 5
        assert call["estimated_cost"] == "0.0001"


def test_optional_provider_validates_structured_output_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        def __init__(self, content: str) -> None:
            self.content = content

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "choices": [{"message": {"content": self.content}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                }
            ).encode()

    replies = iter(
        [
            '{"suggested_outcome":"DISTINCT","rationale":"Not enough shared evidence."}',
            '{"suggested_outcome":"AUTO_MERGE","rationale":"Merge these records."}',
        ]
    )
    sent_requests: list[Request] = []

    def fake_urlopen(request: Request, *, timeout: float) -> FakeResponse:
        del timeout
        sent_requests.append(request)
        return FakeResponse(next(replies))

    monkeypatch.setattr(
        "email_intelligence.entities.providers.urllib.request.urlopen",
        fake_urlopen,
    )
    provider = OpenAICompatibleResolutionSuggestionProvider(
        api_key="fixture-key",
        model="fixture-model",
        endpoint="https://provider.example.test/chat",
        input_cost_per_million=Decimal("2"),
        output_cost_per_million=Decimal("4"),
    )
    candidate = EntityResolutionCandidate(
        entity_a_id="person-a",
        entity_b_id="person-b",
        entity_a_name="Kevin Davby",
        entity_b_name="Kevin Davy",
        entity_a_type="person",
        entity_b_type="person",
        outcome=ResolutionOutcome.REVIEW_REQUIRED,
        confidence=0.8,
        name_similarity=0.9,
        context_similarity=0,
        rationale="Names are similar.",
    )

    suggestion = provider.suggest(candidate)
    assert suggestion.suggested_outcome is ResolutionOutcome.DISTINCT
    assert suggestion.input_tokens == 100
    assert suggestion.output_tokens == 20
    assert suggestion.estimated_cost == Decimal("0.00028")
    request_data = sent_requests[0].data
    assert request_data is not None
    request_payload = json.loads(request_data)
    allowed_outcomes = request_payload["response_format"]["json_schema"]["schema"]["properties"]
    assert set(allowed_outcomes["suggested_outcome"]["enum"]) == {
        "REVIEW_REQUIRED",
        "DISTINCT",
    }

    with pytest.raises(ResolutionSuggestionError, match="invalid structured output"):
        provider.suggest(candidate)


def test_distinct_decision_splits_a_transitive_merge_group(tmp_path: Path) -> None:
    with open_database(tmp_path / "transitive.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        for entity_id, name in (
            ("entity-a", "Kevin Davby"),
            ("entity-b", "K. Davby"),
            ("entity-c", "Kevin D."),
        ):
            _entity(
                repository,
                entity_id,
                name,
                "person",
                aliases=["kevin.davby@corvane.com"],
            )

        report = resolve_entities(repository)
        assert len(repository.active_entity_merge_events()) == 2
        pair = next(
            candidate
            for candidate in report.candidates
            if {candidate.entity_a_id, candidate.entity_b_id} == {"entity-a", "entity-c"}
        )
        decide_entity_resolution(
            repository,
            candidate_id=pair.candidate_id,
            outcome=ResolutionOutcome.DISTINCT,
            decided_by="reviewer@example.test",
            rationale="The identities were confirmed to be different.",
        )
        assert repository.canonical_entity_id("entity-a") != repository.canonical_entity_id(
            "entity-c"
        )
        assert len(repository.active_entity_merge_events()) == 1
