from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from email_intelligence.ingestion import load_document
from email_intelligence.ingestion.pipeline import ingest_and_parse
from email_intelligence.models import (
    Message,
    MessageRelationship,
    MessageRelationshipType,
    SegmentationConfidence,
)
from email_intelligence.parsing.parser import parse_date, parse_document
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_header_parsing_preserves_normalized_addresses_and_content_dates(
    tmp_path: Path,
) -> None:
    source = (
        'From: Doe, Jane <JANE@EXAMPLE.COM>\n'
        'To: "Alex Example" <ALEX@example.com>, , Bob <Bob@EXAMPLE.com>\n'
        "CC: review@example.com\n"
        "BCC: hidden@example.com\n"
        "Subject: Planning\n\n"
        "We plan to meet on June 8, 2001.\n"
    )
    path = tmp_path / "source_mail"
    path.write_text(source, encoding="utf-8")
    document = load_document(path, tmp_path)
    parsed = parse_document(document)
    message = parsed.messages[0].message

    assert message.message_id
    assert message.sender == "Doe, Jane <JANE@EXAMPLE.COM>"
    assert message.recipients == [
        '"Alex Example" <ALEX@example.com>',
        "Bob <Bob@EXAMPLE.com>",
    ]
    assert message.cc == ["review@example.com"]
    assert message.bcc == ["hidden@example.com"]
    assert message.sent_at is None
    assert message.addresses[0].normalized_email == "jane@example.com"
    assert message.addresses[0].original_value == "Doe, Jane <JANE@EXAMPLE.COM>"
    assert [date.raw_value for date in parsed.messages[0].content_dates] == [
        "June 8, 2001"
    ]
    assert parsed.messages[0].content_dates[0].document_id == document.document_id


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Fri, 2 Aug 2001 08:59:10 -0500", (2001, 8, 2)),
        ("Friday, June 08, 2001 7:37:44 AM", (2001, 6, 8)),
        ("NOV 12 2001", (2001, 11, 12)),
        ("2001-11-12", (2001, 11, 12)),
    ],
)
def test_alternative_date_formats(raw: str, expected: tuple[int, int, int]) -> None:
    parsed = parse_date(raw)
    assert parsed is not None
    assert (parsed.year, parsed.month, parsed.day) == expected


def test_malformed_and_missing_headers_are_reported(tmp_path: Path) -> None:
    source = "Date: Each Tuesday\nSubject: Update\n\nNo standard sent date.\n"
    path = tmp_path / "malformed"
    path.write_text(source, encoding="utf-8")
    parsed = parse_document(load_document(path, tmp_path))

    assert parsed.messages[0].message.sent_at is None
    assert parsed.malformed_dates[0].raw_value == "Each Tuesday"
    assert set(parsed.missing_headers) == {"from", "to", "message_id"}


def test_corpus_documents_split_messages_and_keep_stable_source_references() -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    path = corpus / "crabury-j_inbox324"
    if not path.is_file():
        pytest.skip("Supplied historical corpus is not installed.")

    document = load_document(path, corpus)
    first = parse_document(document)
    second = parse_document(load_document(path, corpus))

    assert len(first.messages) == 2
    assert first.document.document_id == second.document.document_id
    assert [item.message.message_id for item in first.messages] == [
        item.message.message_id for item in second.messages
    ]
    assert all(item.source_path == path.name for item in first.messages)
    assert all(item.message.document_id == document.document_id for item in first.messages)


def test_corpus_rfc_date_message_id_and_attachment_references() -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    date_path = corpus / "rosford-s_inbox_61"
    attachment_path = corpus / "davshaw-b_inbox_199"
    if not date_path.is_file() or not attachment_path.is_file():
        pytest.skip("Supplied historical corpus is not installed.")

    dated = parse_document(load_document(date_path, corpus))
    dated_messages = [parsed.message for parsed in dated.messages]
    assert any(message.sent_at is not None for message in dated_messages)
    assert any(message.rfc_message_id for message in dated_messages)

    attachment_document = load_document(attachment_path, corpus)
    attachments = [
        reference
        for parsed in parse_document(attachment_document).messages
        for reference in parsed.attachment_references
    ]
    assert any(reference.filename == "USGTdatarequest.doc" for reference in attachments)
    assert all(
        reference.document_id == attachment_document.document_id for reference in attachments
    )


def test_corpus_signature_dashes_do_not_create_messages() -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    expected = {"lomcroft-j_inbox_147": 7, "renley-k_inbox_171": 2}
    if not all((corpus / name).is_file() for name in expected):
        pytest.skip("Supplied historical corpus is not installed.")

    for name, message_count in expected.items():
        document = load_document(corpus / name, corpus)
        assert len(parse_document(document).messages) == message_count


def test_nested_reply_and_forward_are_extracted_with_source_spans(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    source = (
        "From: Outer <outer@example.test>\n"
        "To: team@example.test\n"
        "Subject: Re: Planning\n\n"
        "Latest note.\n\n"
        "On Tue, Aug 7, 2001 at 9:15 AM, Alex Example wrote:\n"
        "From: Alex Example <alex@example.test>\n"
        "To: outer@example.test\n"
        "Date: Tue, 7 Aug 2001 09:15:00 -0500\n"
        "Subject: Planning\n\n"
        "Earlier reply.\n\n"
        "-----Original Message-----\n"
        "From: Pat Example <pat@example.test>\n"
        "To: alex@example.test\n"
        "Date: Tue, 7 Aug 2001 08:00:00 -0500\n"
        "Subject: Planning\n\n"
        "Original note.\n"
    )
    path = corpus / "thread"
    path.write_text(source, encoding="utf-8")
    document = load_document(path, corpus)
    parsed = parse_document(document)

    assert len(parsed.messages) == 3
    outer, reply, forwarded = sorted(
        parsed.messages,
        key=lambda item: item.message.is_quoted,
        reverse=False,
    )
    assert not outer.message.is_quoted
    assert reply.message.is_quoted
    assert reply.message.sender == "Alex Example <alex@example.test>"
    assert reply.message.authored_body == "Earlier reply.\n\n"
    assert reply.message.quoted_body.startswith("-----Original Message-----")
    assert forwarded.message.is_quoted
    assert forwarded.message.sender == "Pat Example <pat@example.test>"
    assert forwarded.message.body == "Original note."
    assert reply.message.segmentation_confidence is SegmentationConfidence.HIGH
    assert all(item.message.document_id == document.document_id for item in parsed.messages)
    reply_span = source[reply.character_start : reply.character_end]
    forwarded_span = source[forwarded.character_start : forwarded.character_end]
    assert reply_span.startswith("On Tue, Aug 7")
    assert "Earlier reply." in reply_span
    assert forwarded_span.startswith("-----Original Message-----")
    edge_types = {edge.relationship_type for edge in parsed.relationships}
    assert MessageRelationshipType.CONTAINS in edge_types
    assert MessageRelationshipType.REPLIES_TO in edge_types
    assert MessageRelationshipType.FORWARDS in edge_types


def test_ambiguous_greater_than_quote_is_retained_and_flagged(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    path = corpus / "ambiguous"
    path.write_text(
        "From: Outer <outer@example.test>\n"
        "To: team@example.test\n"
        "Subject: Update\n\n"
        "My response.\n"
        "> A possibly quoted sentence.\n"
        "> Another quoted sentence.\n",
        encoding="utf-8",
    )
    parsed = parse_document(load_document(path, corpus))

    assert len(parsed.messages) == 2
    outer = next(item for item in parsed.messages if not item.message.is_quoted)
    quote = next(item for item in parsed.messages if item.message.is_quoted)
    assert outer.message.authored_body.startswith("My response.")
    assert quote.message.body.startswith("> A possibly quoted sentence.")
    assert quote.message.segmentation_confidence is SegmentationConfidence.LOW
    assert any("ambiguous" in warning for warning in quote.warnings)
    assert any(edge.confidence is SegmentationConfidence.LOW for edge in parsed.relationships)
    with open_database(tmp_path / "review.db") as connection:
        initialise_database(connection)
        report = ingest_and_parse(corpus, Repository(connection))
        assert report.low_confidence_messages == 1
        assert report.quoted_messages_extracted == 1
        assert report.quoted_examples[0].source_path == "ambiguous"
        assert report.review_queue[0].review_reason is not None
        stored_source = connection.execute(
            "SELECT raw_text FROM source_documents WHERE document_id = ?",
            (parsed.document.document_id,),
        ).fetchone()[0]
        assert stored_source == path.read_text(encoding="utf-8")


def test_on_wrote_marker_extracts_attribution_without_embedded_headers(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    path = corpus / "attribution"
    path.write_text(
        "From: Outer <outer@example.test>\n"
        "To: team@example.test\n"
        "Subject: Re: Update\n\n"
        "New response.\n\n"
        "On Tuesday, August 7, 2001, Alex Example wrote:\n"
        "Earlier content.\n",
        encoding="utf-8",
    )
    parsed = parse_document(load_document(path, corpus))
    quoted = next(item.message for item in parsed.messages if item.message.is_quoted)

    assert quoted.sender == "Alex Example"
    assert quoted.sent_at is not None
    assert (quoted.sent_at.year, quoted.sent_at.month, quoted.sent_at.day) == (2001, 8, 7)
    assert quoted.segmentation_confidence is SegmentationConfidence.MEDIUM
    assert quoted.body == "Earlier content."


def test_actual_corpus_embedded_header_blocks_are_extracted() -> None:
    corpus = Path(__file__).resolve().parents[1] / "corpus"
    samples = ("davshaw-b_inbox_293", "delby-yorgate-p_inbox_288")
    if not all((corpus / name).is_file() for name in samples):
        pytest.skip("Supplied historical corpus is not installed.")

    for name in samples:
        document = load_document(corpus / name, corpus)
        parsed = parse_document(document)
        quoted = [item for item in parsed.messages if item.message.is_quoted]
        assert quoted, name
        assert all(item.message.document_id == document.document_id for item in quoted)
        assert all(
            document.raw_text[item.character_start : item.character_end]
            for item in quoted
        )


def test_ingestion_persists_messages_and_is_idempotent(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    text = (
        "From: Example <EXAMPLE@example.test>\n"
        "To: Recipient <RECIPIENT@example.test>\n"
        "CC: Copy <COPY@example.test>\n"
        "BCC: Hidden <HIDDEN@example.test>\n"
        "Date: Tue, 2 Aug 2001 08:59:10 -0500\n"
        "Message-ID: <one@example.test>\n"
        "Subject: Evidence\n\n"
        "(See attached file: report.pdf)\n"
    )
    (corpus / "sample_inbox_1").write_text(text, encoding="utf-8")

    with open_database(tmp_path / "store.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        first = ingest_and_parse(corpus, repository)
        second = ingest_and_parse(corpus, repository)

        assert first.documents_discovered == 1
        assert first.successfully_parsed_documents == 1
        assert first.messages_discovered == 1
        assert len(first.attachment_references) == 1
        assert second.messages_discovered == 1
        assert connection.execute("SELECT count(*) FROM source_documents").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM message_segments").fetchone()[0] == 1
        address = connection.execute(
            "SELECT original_value, normalized_email FROM message_addresses "
            "WHERE field = 'sender'"
        ).fetchone()
        assert tuple(address) == ("Example <EXAMPLE@example.test>", "example@example.test")
        loaded = repository.get_message(
            connection.execute("SELECT message_id FROM messages").fetchone()[0]
        )
        assert loaded is not None
        assert loaded.cc == ["Copy <COPY@example.test>"]
        assert loaded.bcc == ["Hidden <HIDDEN@example.test>"]
        assert loaded.rfc_message_id == "<one@example.test>"
        assert connection.execute(
            "SELECT count(*) FROM message_relationships WHERE relationship_type = 'CONTAINS'"
        ).fetchone()[0] == 1


def test_nested_message_edges_persist_and_reimport_idempotently(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    source = (
        "From: Outer <outer@example.test>\n"
        "To: team@example.test\n"
        "Subject: Re: Planning\n\n"
        "New content.\n\n"
        "On Tue, Aug 7, 2001 at 9:15 AM, Alex Example wrote:\n"
        "From: Alex Example <alex@example.test>\n"
        "To: outer@example.test\n"
        "Date: Tue, 7 Aug 2001 09:15:00 -0500\n"
        "Subject: Planning\n\n"
        "Quoted content.\n"
    )
    (corpus / "thread").write_text(source, encoding="utf-8")
    with open_database(tmp_path / "store.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        first = ingest_and_parse(corpus, repository)
        second = ingest_and_parse(corpus, repository)

        assert first.quoted_messages_extracted == 1
        assert first.documents_with_multiple_messages == 1
        assert first.quoted_examples[0].source_path == "thread"
        assert second.quoted_messages_extracted == 1
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM message_segments").fetchone()[0] == 2
        assert connection.execute(
            "SELECT count(*) FROM message_relationships WHERE relationship_type = 'CONTAINS'"
        ).fetchone()[0] == 2
        assert connection.execute(
            "SELECT count(*) FROM message_relationships WHERE relationship_type = 'REPLIES_TO'"
        ).fetchone()[0] == 1
        outer_id = connection.execute(
            "SELECT message_id FROM messages WHERE is_quoted = 0"
        ).fetchone()[0]
        quoted_id = connection.execute(
            "SELECT message_id FROM messages WHERE is_quoted = 1"
        ).fetchone()[0]
        assert connection.execute(
            """
            SELECT source_message_id, target_message_id, character_start, character_end
            FROM message_relationships WHERE relationship_type = 'REPLIES_TO'
            """
        ).fetchone()[:2] == (outer_id, quoted_id)

        other_document_path = corpus / "other"
        other_document_path.write_text("Another document.", encoding="utf-8")
        other_document = load_document(other_document_path, corpus)
        repository.add_document(other_document)
        other_message = Message(document_id=other_document.document_id, body="Another document.")
        repository.add_message(other_message)
        invalid_cross_document_edge = MessageRelationship(
            document_id=other_document.document_id,
            relationship_type=MessageRelationshipType.QUOTES,
            source_message_id=outer_id,
            target_message_id=other_message.message_id,
            confidence=SegmentationConfidence.HIGH,
        )
        with pytest.raises(sqlite3.IntegrityError, match="endpoints or source span"):
            repository.replace_message_relationships(
                other_document.document_id,
                [invalid_cross_document_edge],
            )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_invalid_utf8_is_reported_as_ingestion_failure(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "bad").write_bytes(b"\xff")
    with open_database(tmp_path / "store.db") as connection:
        initialise_database(connection)
        report = ingest_and_parse(corpus, Repository(connection))

    assert report.documents_discovered == 1
    assert report.successfully_parsed_documents == 0
    assert report.parsing_failures[0].stage == "ingestion"
