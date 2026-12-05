from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from email_intelligence.answering import answer_question
from email_intelligence.deduplication.service import deduplicate_repository
from email_intelligence.erasure import erase_message
from email_intelligence.graph.rules import extract_rule_based_graph
from email_intelligence.ingestion.pipeline import ingest_and_parse
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository

SINGLE = """FROM: ann.lomax@example.com
TO: ben.carver@example.com
Subject:Harbor Pier schedule
Please note the delayed in-service schedule for Harbor Pier.
Station 5 July 2, 2003
-----------------------------
"""

SHARED = """FROM: Carver, Ben
TO: Lomax, Ann
SUBJECT: Quartz Supply Co. non-payment
Quartz Supply Co. has not paid their $2,450,000 storage invoice.
-----------------------------
FROM: Lomax, Ann
TO: Carver, Ben
SUBJECT: RE: Quartz Supply Co. non-payment
Dana Ellery is following up with Quartz Supply Co. on the invoice.
-----------------------------
"""


@pytest.fixture
def repository(tmp_path: Path) -> Iterator[Repository]:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "lomax_inbox_1").write_text(SINGLE, encoding="utf-8")
    (corpus / "carver_inbox_2").write_text(SHARED, encoding="utf-8")
    with open_database(tmp_path / "erase.db") as connection:
        initialise_database(connection)
        repo = Repository(connection)
        ingest_and_parse(corpus, repo)
        deduplicate_repository(repo)
        extract_rule_based_graph(repo)
        yield repo


def _message_id(repository: Repository, path_fragment: str) -> str:
    for message in repository.list_canonical_messages():
        document = repository.get_document(message.document_id)
        assert document is not None
        if path_fragment in document.relative_path:
            return message.message_id
    raise AssertionError(path_fragment)


def test_erasing_single_message_removes_derived_facts(repository: Repository) -> None:
    before = answer_question(repository, "What about the Harbor Pier schedule?")
    assert any("Harbor Pier" in claim.quote for claim in before.claims)
    message_id = _message_id(repository, "lomax_inbox_1")

    report = erase_message(repository, message_id)

    assert report.document_deleted
    assert report.assertions_deleted > 0
    assert repository.get_message(message_id) is None
    assert repository.list_assertions_for_message(message_id) == []
    assert all(
        entity.canonical_name != "Harbor Pier" for entity in repository.list_entities()
    )
    after = answer_question(repository, "What about the Harbor Pier schedule?")
    assert not any("Harbor Pier" in claim.quote for claim in after.claims)
    # Unrelated facts from the other document survive.
    other = answer_question(repository, "Quartz Supply Co. has not paid what invoice?")
    assert any("Quartz Supply Co." in claim.quote for claim in other.claims)


def test_erasure_rolls_back_triggers_are_restored(repository: Repository) -> None:
    message_id = _message_id(repository, "lomax_inbox_1")
    erase_message(repository, message_id)
    names = {
        row[0]
        for row in repository._connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        )
    }
    expected = {"assertions_no_delete", "relationships_no_delete", "source_documents_no_delete"}
    assert expected <= names


def test_shared_document_is_reported_as_remaining_exposure(repository: Repository) -> None:
    message_id = _message_id(repository, "carver_inbox_2")
    report = erase_message(repository, message_id)
    assert not report.document_deleted
    assert report.remaining_exposure
    assert "redaction is not implemented" in report.remaining_exposure[0]
    assert repository.get_message(message_id) is None


def test_unknown_message_is_an_error(repository: Repository) -> None:
    with pytest.raises(KeyError):
        erase_message(repository, "no-such-message")
