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
from email_intelligence.evidence import validate_and_format_answer
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message
from email_intelligence.models.common import ValueQualifier
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_evidence_validation_and_regression_cases(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Project Alpha milestone is completed. Note: attachments are not part of corpus text."
    start = body.index("completed")
    end = start + len("completed")

    output = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Project Alpha",
                predicate="status",
                object_value="completed",
                value_qualifier=ValueQualifier.EXACT,
                source_quote="completed",
                character_start=start,
                character_end=end,
                extraction_confidence=0.99,
            )
        ]
    )

    db_path = tmp_path / "evidence_regress.db"
    with open_database(db_path) as connection:
        initialise_database(connection)
        repository = Repository(connection)

        path = corpus / "msg_reg.eml"
        path.write_text(body, encoding="utf-8")
        doc = load_document(path, corpus)
        repository.add_document(doc)
        msg = Message(
            message_id="msg-reg",
            document_id=doc.document_id,
            body=body,
            sender="admin@example.test",
            subject="Regression test",
        )
        repository.add_message(msg)
        dup_res = deduplicate_messages([msg], original_documents=1)
        repository.replace_deduplication(dup_res.assignments, dup_res.candidates)

        provider = MockAssertionProvider(output)
        extract_canonical_assertions(repository, provider)

        # 1. Valid claim and citation
        raw_claims_valid = [{
            "claim": "Project Alpha is completed.",
            "evidence": [{
                "document_id": doc.document_id,
                "message_id": msg.message_id,
                "exact_quote": "completed",
            }]
        }]
        ans_valid = validate_and_format_answer(repository, "What is the status?", "project_status", raw_claims_valid)
        assert ans_valid.information_gap is False
        assert len(ans_valid.claims) == 1
        assert "completed" in ans_valid.formatted_output

        # 2. Regression: Unsupported claim (missing evidence or nonexistent message/document)
        raw_claims_unsupported = [{
            "claim": "Project Gamma achieved unverified milestone.",
            "evidence": [{
                "document_id": "nonexistent-doc",
                "message_id": "nonexistent-msg",
                "exact_quote": "nonexistent quote",
            }]
        }]
        ans_unsupported = validate_and_format_answer(repository, "What about Gamma?", "project_status", raw_claims_unsupported)
        assert ans_unsupported.information_gap is True
        assert len(ans_unsupported.claims) == 0

        # 3. Regression: Quotation not exact substring
        raw_claims_bad_quote = [{
            "claim": "Project Alpha milestone is pending.",
            "evidence": [{
                "document_id": doc.document_id,
                "message_id": msg.message_id,
                "exact_quote": "nonexistent substring",
            }]
        }]
        ans_bad_quote = validate_and_format_answer(repository, "Status?", "project_status", raw_claims_bad_quote)
        assert ans_bad_quote.information_gap is True
