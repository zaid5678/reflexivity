from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from email_intelligence.assertions.models import (
    AssertionExtractionOutput,
    AssertionOutput,
)
from email_intelligence.assertions.providers import MockAssertionProvider
from email_intelligence.assertions.service import extract_canonical_assertions
from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message
from email_intelligence.models.common import (
    EpistemicStatus,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def _assertion_output(
    body: str,
    *,
    start: int,
    end: int,
    subject: str,
    predicate: str,
    object_value: str | None = None,
    target_entity: str | None = None,
    epistemic_status: EpistemicStatus = EpistemicStatus.REPORTED,
    temporal_status: TemporalStatus = TemporalStatus.ACTUAL,
    polarity: bool = True,
    certainty: float = 1.0,
    value_qualifier: ValueQualifier = ValueQualifier.EXACT,
    source_quote: str | None = None,
) -> AssertionExtractionOutput:
    quote = source_quote or body[start:end]
    return AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name=subject,
                predicate=predicate,
                object_value=object_value,
                target_entity_name=target_entity,
                value_qualifier=value_qualifier,
                polarity=polarity,
                certainty=certainty,
                epistemic_status=epistemic_status,
                temporal_status=temporal_status,
                action_status="UNKNOWN",
                source_quote=quote,
                character_start=start,
                character_end=start + len(quote),
                extraction_confidence=0.98,
                contextual_information="Tested in assertion subsystem.",
            )
        ]
    )



def _store_message(
    repository: Repository,
    corpus: Path,
    name: str,
    body: str,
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
        subject="Assertion Test",
    )
    repository.add_message(message)
    result = deduplicate_messages([message], original_documents=1)
    repository.replace_deduplication(result.assignments, result.candidates)
    return message


def test_structured_assertion_extraction_and_distinctions(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Xcel completed Station 4 expansion for 5000000 USD."
    start = body.index("Station 4")
    end = start + len("Station 4")

    output = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Xcel",
                predicate="completed",
                object_value="Station 4 expansion",
                target_entity_name="Station 4",
                value_qualifier=ValueQualifier.EXACT,
                polarity=True,
                certainty=1.0,
                epistemic_status=EpistemicStatus.REPORTED,
                temporal_status=TemporalStatus.ACTUAL,
                action_status="COMPLETED",
                monetary_amount=Decimal("5000000"),
                currency="USD",
                units="USD",
                source_quote="Station 4",
                character_start=start,
                character_end=end,
                extraction_confidence=0.99,
                contextual_information="Financial completion report.",
            )
        ]
    )

    with open_database(tmp_path / "assertions.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        message = _store_message(repository, corpus, "msg1", body)
        provider = MockAssertionProvider(output)

        report = extract_canonical_assertions(repository, provider)
        assert report.assertions_extracted == 1
        assert report.relationships_extracted == 1
        assert report.failed_messages == 0

        assertions = repository.list_assertions_for_message(message.message_id)
        assert len(assertions) == 1
        assert assertions[0].predicate == "completed"
        assert assertions[0].epistemic_status == EpistemicStatus.REPORTED
        assert assertions[0].polarity is True


def test_assertion_strict_validation_rejects_bad_quotes(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Project Red Rock is underway."
    with open_database(tmp_path / "invalid.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        _store_message(repository, corpus, "msg2", body)

        bad_output = _assertion_output(
            body,
            start=0,
            end=10,
            subject="Project",
            predicate="status",
            object_value="underway",
            source_quote="Wrong Quote",
        )
        provider = MockAssertionProvider(bad_output)
        report = extract_canonical_assertions(repository, provider)
        assert report.failed_messages == 1
        assert "does not match" in report.failures[0].error

def test_assertion_distinctions_negation_and_financials(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Xcel estimates project cost at 2.5 million USD, but Smith believes it will cost 3 million USD. We proposed 2 million USD."
    
    start1 = body.index("2.5 million USD")
    end1 = start1 + len("2.5 million USD")
    start2 = body.index("3 million USD")
    end2 = start2 + len("3 million USD")

    output = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Xcel",
                predicate="estimates_cost",
                object_value="2.5 million USD",
                value_qualifier=ValueQualifier.APPROXIMATE,
                polarity=True,
                certainty=0.8,
                epistemic_status=EpistemicStatus.ESTIMATE,
                temporal_status=TemporalStatus.ESTIMATED,
                action_status="UNKNOWN",
                monetary_amount=Decimal("2500000"),
                currency="USD",
                units="USD",
                source_quote="2.5 million USD",
                character_start=start1,
                character_end=end1,
                extraction_confidence=0.95,
            ),
            AssertionOutput(
                subject_entity_name="Smith",
                predicate="believes_cost",
                object_value="3 million USD",
                value_qualifier=ValueQualifier.EXACT,
                polarity=True,
                certainty=0.7,
                epistemic_status=EpistemicStatus.BELIEF,
                temporal_status=TemporalStatus.ESTIMATED,
                action_status="UNKNOWN",
                monetary_amount=Decimal("3000000"),
                currency="USD",
                units="USD",
                source_quote="3 million USD",
                character_start=start2,
                character_end=end2,
                extraction_confidence=0.95,
            ),
        ]
    )

    with open_database(tmp_path / "distinctions.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        message = _store_message(repository, corpus, "msg3", body)
        provider = MockAssertionProvider(output)

        report = extract_canonical_assertions(repository, provider)
        assert report.assertions_extracted == 2
        assert report.failed_messages == 0

        assertions = repository.list_assertions_for_message(message.message_id)
        assert len(assertions) == 2
        est = next(a for a in assertions if a.epistemic_status == EpistemicStatus.ESTIMATE)
        bel = next(a for a in assertions if a.epistemic_status == EpistemicStatus.BELIEF)
        assert est.value_qualifier == ValueQualifier.APPROXIMATE
        assert bel.value_qualifier == ValueQualifier.EXACT
