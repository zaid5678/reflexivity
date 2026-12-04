from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.deduplication.models import MatchingStrategy
from email_intelligence.deduplication.service import deduplicate_repository
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message
from email_intelligence.parsing.parser import parse_document
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def _message(
    message_id: str,
    document_id: str,
    *,
    sender: str = "alice@example.test",
    subject: str = "Quarterly update",
    body: str = "A sufficiently complete message body for matching.",
    sent_at: datetime | None = datetime(2001, 8, 7, 9, 15),
    rfc_message_id: str | None = None,
    recipients: list[str] | None = None,
    is_quoted: bool = False,
) -> Message:
    return Message(
        message_id=message_id,
        document_id=document_id,
        sender=sender,
        recipients=recipients or [],
        subject=subject,
        body=body,
        sent_at=sent_at,
        rfc_message_id=rfc_message_id,
        is_quoted=is_quoted,
    )


def test_exact_message_id_matches_occurrences_across_documents() -> None:
    first = _message(
        "message-a",
        "document-a",
        rfc_message_id="<Original@Example.test>",
        is_quoted=True,
    )
    second = _message(
        "message-b",
        "document-b",
        rfc_message_id="<original@example.test>",
    )

    result = deduplicate_messages([first, second], original_documents=2)

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.matching_strategy is MatchingStrategy.EXACT_MESSAGE_ID
    assert candidate.automatically_merged
    assert candidate.original_document_ids == ["document-a", "document-b"]
    assert candidate.canonical_message_id == "message-b"
    assert result.report.extracted_message_occurrences == 2
    assert result.report.unique_canonical_messages == 1
    assert result.report.duplicate_occurrences == 1


def test_full_message_hash_normalizes_case_and_whitespace() -> None:
    first = _message(
        "message-a",
        "document-a",
        sender="Alice <ALICE@example.test>",
        subject="RE: Quarterly Update",
        recipients=["Bob <BOB@example.test>"],
        body=(
            "Please review this report carefully with the team before sending the "
            "final summary. Thank you for your attention."
        ),
    )
    second = _message(
        "message-b",
        "document-b",
        sender="alice <alice@example.test>",
        subject="quarterly update",
        recipients=["bob <bob@example.test>"],
        body=(
            " please   review this report carefully with the team before sending the "
            "final summary.  Thank you for your attention. "
        ),
    )

    result = deduplicate_messages([first, second], original_documents=2)

    assert result.candidates[0].matching_strategy is MatchingStrategy.NORMALIZED_FULL_MESSAGE
    assert result.report.duplicate_occurrences == 1


def test_body_sender_subject_date_match_survives_recipient_variation() -> None:
    first = _message("message-a", "document-a", recipients=["first@example.test"])
    second = _message("message-b", "document-b", recipients=["second@example.test"])

    result = deduplicate_messages([first, second], original_documents=2)

    assert len(result.candidates) == 1
    assert result.candidates[0].matching_strategy is MatchingStrategy.BODY_SENDER_SUBJECT_DATE
    assert result.candidates[0].automatically_merged


def test_near_duplicate_is_flagged_and_never_automatically_merged() -> None:
    body = (
        "This message contains a detailed operational update with the exact same "
        "date, sender, and topic. It includes enough stable context to distinguish "
        "formatting edits from unrelated boilerplate and repeated short phrases."
    )
    changed = body.replace("detailed operational", "detailed operations")
    result = deduplicate_messages(
        [
            _message("message-a", "document-a", body=body),
            _message("message-b", "document-b", body=changed),
        ],
        original_documents=2,
    )

    assert len(result.candidates) == 1
    assert result.candidates[0].matching_strategy is MatchingStrategy.NEAR_DUPLICATE
    assert not result.candidates[0].automatically_merged
    assert result.report.candidates_flagged_for_review == 1
    assert result.report.unique_canonical_messages == 2
    assert result.report.duplicate_occurrences == 0


def test_full_message_without_date_is_candidate_for_review_only() -> None:
    first = _message(
        "message-a",
        "document-a",
        sent_at=None,
        recipients=["team@example.test"],
        body=("This complete historical message has no date header but retains its "
              "sender, recipient, subject, and enough body text to compare safely."),
    )
    second = first.model_copy(
        update={"message_id": "message-b", "document_id": "document-b"}
    )

    result = deduplicate_messages([first, second], original_documents=2)

    assert len(result.candidates) == 1
    assert result.candidates[0].matching_strategy is MatchingStrategy.NORMALIZED_FULL_MESSAGE
    assert not result.candidates[0].automatically_merged
    assert result.report.unique_canonical_messages == 2
    assert result.report.candidates_flagged_for_review == 1


def test_short_signature_text_does_not_create_duplicate_candidates() -> None:
    result = deduplicate_messages(
        [
            _message(
                "message-a",
                "document-a",
                sent_at=None,
                recipients=["team@example.test"],
                body="Regards",
            ),
            _message(
                "message-b",
                "document-b",
                sent_at=None,
                recipients=["team@example.test"],
                body="Regards",
            ),
        ],
        original_documents=2,
    )

    assert result.candidates == []


def test_similar_boilerplate_with_different_identity_is_not_matched() -> None:
    boilerplate = (
        "Please review the attached report and let me know if you have any questions."
    )
    result = deduplicate_messages(
        [
            _message(
                "message-a",
                "document-a",
                sender="alice@example.test",
                subject="Project A",
                body=boilerplate,
            ),
            _message(
                "message-b",
                "document-b",
                sender="bob@example.test",
                subject="Project B",
                body=boilerplate,
                sent_at=datetime(2001, 8, 8, 9, 15),
            ),
        ],
        original_documents=2,
    )

    assert result.candidates == []
    assert result.report.unique_canonical_messages == 2
    assert result.report.duplicate_occurrences == 0


def test_actual_corpus_repeated_messages_keep_both_document_references() -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    names = ("ferley-t_inbox_495", "rosford-s_inbox_395")
    if not all((corpus / name).is_file() for name in names):
        pytest.skip("Supplied historical corpus is not installed.")
    documents = [load_document(corpus / name, corpus) for name in names]
    messages = [
        parsed.message
        for document in documents
        for parsed in parse_document(document).messages
    ]

    result = deduplicate_messages(messages, original_documents=len(documents))
    expected_documents = {document.document_id for document in documents}

    assert any(
        candidate.matching_strategy is MatchingStrategy.NORMALIZED_FULL_MESSAGE
        and candidate.original_document_ids == sorted(expected_documents)
        for candidate in result.candidates
    )


def test_missing_identity_metadata_is_a_safe_false_negative() -> None:
    result = deduplicate_messages(
        [
            _message("message-a", "document-a", sent_at=None),
            _message("message-b", "document-b", sent_at=None),
        ],
        original_documents=2,
    )

    assert result.candidates == []
    assert result.report.unique_canonical_messages == 2


def test_repeated_deduplication_persists_provenance_without_deleting_occurrences(
    tmp_path: Path,
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    paths = [corpus / "first", corpus / "second"]
    for path in paths:
        path.write_text(f"Original document: {path.name}", encoding="utf-8")

    with open_database(tmp_path / "dedup.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        documents = [load_document(path, corpus) for path in paths]
        for document in documents:
            repository.add_document(document)
        for index, document in enumerate(documents):
            repository.add_message(
                _message(f"message-{index}", document.document_id, rfc_message_id="<shared>")
            )

        first = deduplicate_repository(repository)
        second = deduplicate_repository(repository)

        assert first.model_dump() == second.model_dump()
        assert first.original_documents == 2
        assert first.extracted_message_occurrences == 2
        assert first.unique_canonical_messages == 1
        assert first.duplicate_occurrences == 1
        assert connection.execute("SELECT count(*) FROM source_documents").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
        canonicalizations = connection.execute(
            "SELECT count(*) FROM message_canonicalizations"
        ).fetchone()[0]
        assert canonicalizations == 2
        candidate = connection.execute(
            """
            SELECT document_id, matched_document_id
            FROM message_duplicate_candidates
            """
        ).fetchone()
        assert set(candidate) == {document.document_id for document in documents}
        assert repository.get_message(first.candidates[0].canonical_message_id) is not None
