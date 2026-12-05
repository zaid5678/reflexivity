from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from email_intelligence.answering import answer_question, plan_question
from email_intelligence.answering.text import sentence_spans
from email_intelligence.deduplication.service import deduplicate_repository
from email_intelligence.graph.rules import extract_rule_based_graph
from email_intelligence.ingestion.pipeline import ingest_and_parse
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository

DELAY_THREAD = """FROM: ann.lomax@example.com
TO: ben.carver@example.com
Subject:FW: Blue Mesa Expansion schedule
Ben - my comments.
If the Blue Mesa schedule slides, we should consider filing an amendment requesting more time.
-----------------------------
FROM: Carver, Ben
TO: Lomax, Ann
SUBJECT: Blue Mesa Expansion schedule
Please note the delayed in-service schedule for the Blue Mesa expansion.
Station 7 June 15, 2003
Due to weak demand, Operations agreed to remove Station 9 from the Blue Mesa expansion.
<< File: BlueMesaReport.xls >>
-----------------------------
"""

INVOICE_THREADS = (
    """FROM: dana.ellery@example.com
TO: ben.carver@example.com
Subject:RE: Quartz Supply Co. invoice
The amount of the invoice that was due on March 3 is $ 2,450,118.40.
-----------------------------
""",
    """FROM: Ellery, Dana
TO: Carver, Ben
SUBJECT: Quartz Supply Co. non-payment
Quartz Supply Co. has not paid their $2,450,000 storage invoice.  They are claiming a
setoff against other balances.  Dana Ellery and Ben Carver are following up.
-----------------------------
""",
)


@pytest.fixture
def repository(tmp_path: Path) -> Iterator[Repository]:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "lomax_inbox_1").write_text(DELAY_THREAD, encoding="utf-8")
    for index, text in enumerate(INVOICE_THREADS, start=2):
        (corpus / f"ellery_inbox_{index}").write_text(text, encoding="utf-8")
    with open_database(tmp_path / "answering.db") as connection:
        initialise_database(connection)
        repo = Repository(connection)
        ingest_and_parse(corpus, repo)
        deduplicate_repository(repo)
        extract_rule_based_graph(repo)
        yield repo


def test_sentence_spans_keep_offsets_and_rejoin_wrapped_prose() -> None:
    text = "We pay\nthe fuel assessment now. See Docket No. RP1-2 today.\nThanks"
    spans = sentence_spans(text)
    assert [span.text for span in spans] == [
        "We pay\nthe fuel assessment now.",
        "See Docket No. RP1-2 today.",
    ]
    assert all(text[span.start : span.end] == span.text for span in spans)


def test_planner_extracts_anchors_and_aspects_from_wording_only() -> None:
    plan = plan_question("Which Blue Mesa stations were delayed, until when, and why?")
    assert plan.anchors == ["Blue Mesa"]
    assert {"date", "reason"} <= set(plan.aspects)
    assert not plan.aggregate
    assert plan_question("Which matters have deadlines?").aggregate


def test_rule_extraction_is_idempotent_and_evidence_backed(repository: Repository) -> None:
    second = extract_rule_based_graph(repository)
    assert second.entities_created == 0
    assert second.assertions_created == 0
    names = {entity.canonical_name for entity in repository.list_entities()}
    assert {"Station 7", "Station 9", "Ben Carver"} <= names
    for message in repository.list_canonical_messages():
        for assertion in repository.list_assertions_for_message(message.message_id):
            for evidence in repository.list_evidence_for_assertion(assertion.assertion_id):
                document = repository.get_document(evidence.document_id)
                assert document is not None
                quote = document.raw_text[evidence.character_start : evidence.character_end]
                assert quote == evidence.exact_quote


def test_answer_quotes_sources_and_reports_gaps(repository: Repository) -> None:
    answer = answer_question(
        repository,
        "What changed in the Blue Mesa expansion at Station 9, and why?",
    )
    quotes = " ".join(claim.quote for claim in answer.claims)
    assert "remove Station 9" in quotes
    assert "Due to weak demand" in quotes
    for claim in answer.claims:
        document = repository.get_document(claim.document_id)
        assert document is not None
        assert document.raw_text[claim.character_start : claim.character_end] == claim.quote
    assert any(gap.kind == "attachment_missing" for gap in answer.gaps)
    assert any("BlueMesaReport.xls" in gap.description for gap in answer.gaps)
    assert any(entity.canonical_name == "Station 9" for entity in answer.entities)
    assert answer.assertions


def test_answer_detects_rounded_amount_and_missing_year(repository: Repository) -> None:
    answer = answer_question(
        repository,
        "What was the Quartz Supply Co. payment problem? How much was due and who was "
        "following up?",
    )
    quotes = " ".join(claim.quote for claim in answer.claims)
    assert "2,450,118.40" in quotes
    assert "following up" in quotes
    rounding = [item for item in answer.conflicts if item.kind == "rounding"]
    assert rounding and "$2,450,000" in rounding[0].description
    assert any(gap.kind == "year_missing" for gap in answer.gaps)


def test_unanswerable_question_is_reported_as_gap(repository: Repository) -> None:
    answer = answer_question(repository, "Who approved the Zephyr merger?")
    assert answer.gaps
    assert all("Zephyr" not in claim.quote for claim in answer.claims)
