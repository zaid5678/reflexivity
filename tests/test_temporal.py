from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from email_intelligence.assertions.models import (
    AssertionExtractionOutput,
    AssertionOutput,
)
from email_intelligence.assertions.providers import MockAssertionProvider
from email_intelligence.assertions.service import extract_canonical_assertions
from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message, Action
from email_intelligence.models.common import (
    EpistemicStatus,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.reasoning import (
    build_assertion_timeline,
    get_actions_outstanding_as_of,
    get_all_historical_forecasts,
    get_deadlines_in_range,
    get_latest_project_forecast,
    get_unresolved_contradictory_assertions,
)
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_temporal_reasoning_and_timelines(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body1 = "Project cost forecast is 10 million USD."
    body2 = "Project cost forecast is revised to 12 million USD."

    start1 = body1.index("10 million USD")
    end1 = start1 + len("10 million USD")
    start2 = body2.index("12 million USD")
    end2 = start2 + len("12 million USD")

    out1 = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Project Alpha",
                predicate="cost_forecast",
                object_value="10 million USD",
                value_qualifier=ValueQualifier.EXACT,
                epistemic_status=EpistemicStatus.ESTIMATE,
                temporal_status=TemporalStatus.ESTIMATED,
                source_quote="10 million USD",
                character_start=start1,
                character_end=end1,
                valid_from=date(2026, 6, 1),
                valid_to=date(2026, 6, 30),
            )
        ]
    )
    out2 = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Project Alpha",
                predicate="cost_forecast",
                object_value="12 million USD",
                value_qualifier=ValueQualifier.EXACT,
                epistemic_status=EpistemicStatus.ESTIMATE,
                temporal_status=TemporalStatus.ESTIMATED,
                source_quote="12 million USD",
                character_start=start2,
                character_end=end2,
                valid_from=date(2026, 6, 1),
                valid_to=date(2026, 6, 30),
            )
        ]
    )

    db_path = tmp_path / "temporal.db"
    with open_database(db_path) as connection:
        initialise_database(connection)
        repository = Repository(connection)

        # Store message 1
        p1 = corpus / "msg1.eml"
        p1.write_text(body1, encoding="utf-8")
        doc1 = load_document(p1, corpus)
        repository.add_document(doc1)
        m1 = Message(
            message_id="msg-1",
            document_id=doc1.document_id,
            body=body1,
            sender="user@example.test",
            sent_at=datetime(2026, 5, 1, 10, 0, 0),
        )
        repository.add_message(m1)

        # Store message 2
        p2 = corpus / "msg2.eml"
        p2.write_text(body2, encoding="utf-8")
        doc2 = load_document(p2, corpus)
        repository.add_document(doc2)
        m2 = Message(
            message_id="msg-2",
            document_id=doc2.document_id,
            body=body2,
            sender="user@example.test",
            sent_at=datetime(2026, 5, 2, 10, 0, 0),
        )
        repository.add_message(m2)

        dup_res = deduplicate_messages([m1, m2], original_documents=2)
        repository.replace_deduplication(dup_res.assignments, dup_res.candidates)

        # Extract assertions using mock provider sequentially or per message
        prov1 = MockAssertionProvider(out1)
        extract_canonical_assertions(repository, prov1, limit=1)

        prov2 = MockAssertionProvider(out2)
        extract_canonical_assertions(repository, prov2)

        # Get entity ID for Project Alpha
        entities = repository.list_entities()
        alpha = next(e for e in entities if e.canonical_name == "Project Alpha")

        timeline = build_assertion_timeline(repository, alpha.entity_id)
        assert len(timeline) == 2
        assert timeline[0].object_value == "10 million USD"
        assert timeline[1].object_value == "12 million USD"
        assert timeline[1].change_type == "revised"

        latest_forecast = get_latest_project_forecast(repository, alpha.entity_id)
        assert latest_forecast["object_value"] == "12 million USD"

        historical = get_all_historical_forecasts(repository, alpha.entity_id)
        assert len(historical) == 2

        deadlines = get_deadlines_in_range(repository, date(2026, 5, 1), date(2026, 6, 30))
        assert len(deadlines) >= 2

        # Test actions outstanding
        repository._connection.execute(
            """
            INSERT INTO actions (action_id, description, responsibility_type, status, deadline, deadline_status, source_message_id)
            VALUES ('act-1', 'Review budget', 'direct', 'in_progress', '2026-06-15', 'confirmed', 'msg-1')
            """
        )
        outstanding = get_actions_outstanding_as_of(repository, date(2026, 5, 10))
        assert len(outstanding) == 1

        assert latest_forecast is not None
        assert latest_forecast["object_value"] == "12 million USD"
