from __future__ import annotations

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
from email_intelligence.models import Message
from email_intelligence.models.common import ValueQualifier
from email_intelligence.querying import execute_query
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_query_engine_execution_and_information_gaps(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Project Alpha status is completed successfully."
    start = body.index("completed successfully")
    end = start + len("completed successfully")

    output = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Project Alpha",
                predicate="status",
                object_value="completed",
                value_qualifier=ValueQualifier.EXACT,
                source_quote="completed successfully",
                character_start=start,
                character_end=end,
                extraction_confidence=0.99,
            )
        ]
    )

    db_path = tmp_path / "query.db"
    with open_database(db_path) as connection:
        initialise_database(connection)
        repository = Repository(connection)

        path = corpus / "msg.eml"
        path.write_text(body, encoding="utf-8")
        doc = load_document(path, corpus)
        repository.add_document(doc)
        msg = Message(
            message_id="msg-q1",
            document_id=doc.document_id,
            body=body,
            sender="admin@example.test",
            subject="Project update",
        )
        repository.add_message(msg)
        dup_res = deduplicate_messages([msg], original_documents=1)
        repository.replace_deduplication(dup_res.assignments, dup_res.candidates)

        provider = MockAssertionProvider(output)
        extract_canonical_assertions(repository, provider)

        # Query existing information
        answer1 = execute_query(repository, "What is the status of Project Alpha?")
        assert answer1.information_gap is False
        assert len(answer1.claims) == 1
        assert "completed" in answer1.claims[0].claim
        assert answer1.claims[0].exact_quotation == "completed successfully"

        # Query non-existent information -> expect explicit information gap
        answer2 = execute_query(repository, "What are the tax assessments for Beta?")
        assert answer2.information_gap is True
        assert answer2.gap_reason is not None
