from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

import email_intelligence
from email_intelligence.deduplication.service import deduplicate_repository
from email_intelligence.evaluation import (
    evaluate,
    export_evaluation,
    load_evaluation_data,
    validate_gold_against_corpus,
)
from email_intelligence.evaluation.service import EVALUATION_DATA_DIR
from email_intelligence.graph.rules import extract_rule_based_graph
from email_intelligence.ingestion.pipeline import ingest_and_parse
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository

PACKAGE_DIR = Path(email_intelligence.__file__).parent
ENGINE_SOURCES = [
    *sorted((PACKAGE_DIR / "answering").glob("*.py")),
    PACKAGE_DIR / "graph" / "rules.py",
]

CORPUS_FILE = """FROM: dana.ellery@example.com
TO: ben.carver@example.com
Subject:Quartz Supply Co. non-payment
Quartz Supply Co. has not paid their $2,450,118.40 storage invoice.  They are claiming a
setoff against other balances.  Dana Ellery is following up.
-----------------------------
"""


def test_assignment_dataset_is_consistent() -> None:
    questions, gold = load_evaluation_data()
    assert len(questions.questions) == 10
    for question in gold.questions:
        relevant = set(question.relevant_message_ids)
        for finding in question.findings:
            assert set(finding.source_message_ids) <= relevant, finding.finding_id
            assert all(group and all(key.strip() for key in group) for group in finding.required)
        assert {finding.kind for finding in question.findings} <= {"fact", "conflict", "gap"}


def test_engine_source_contains_no_gold_values() -> None:
    """Distinctive expected values must come from the corpus, never from engine code."""
    questions, gold = load_evaluation_data()
    question_text = {item.question_id: item.question.casefold() for item in questions.questions}
    # Keys that merely repeat the question's own wording are not answer content.
    distinctive = {
        key.casefold()
        for question in gold.questions
        for finding in question.findings
        for group in finding.required
        for key in group
        if (re.search(r"\d", key) or len(key) >= 12)
        and key.casefold() not in question_text[question.question_id]
    }
    source = "\n".join(path.read_text(encoding="utf-8") for path in ENGINE_SOURCES).casefold()
    leaked = sorted(key for key in distinctive if key in source)
    assert not leaked, f"gold values hardcoded in engine source: {leaked}"
    assert "gold_standard" not in source
    message_ids = {
        mid for question in gold.questions for mid in question.relevant_message_ids
    }
    assert not any(mid in source for mid in message_ids)


def _synthetic_data(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    question = "What was the Quartz Supply Co. payment problem, and how much was due?"
    (data_dir / "questions.json").write_text(
        json.dumps({"questions": [{"question_id": "q1", "question": question}]}),
        encoding="utf-8",
    )
    return data_dir


def _write_gold(data_dir: Path, message_id: str, required: list[list[str]]) -> None:
    gold = {
        "version": 2,
        "verification_method": "synthetic test data",
        "questions": [
            {
                "question_id": "q1",
                "expected_entities": [["Dana Ellery"]],
                "relevant_message_ids": [message_id],
                "findings": [
                    {
                        "finding_id": "q1-amount",
                        "kind": "fact",
                        "description": "Amount unpaid",
                        "required": required,
                        "source_message_ids": [message_id],
                    },
                    {
                        "finding_id": "q1-absent",
                        "kind": "gap",
                        "description": "A gap the engine is not expected to state",
                        "required": [["contract was never signed"]],
                        "source_message_ids": [message_id],
                    },
                ],
                "reference_answer": "Quartz Supply Co. had not paid $2,450,118.40.",
            }
        ],
    }
    (data_dir / "gold_standard.json").write_text(json.dumps(gold), encoding="utf-8")


@pytest.fixture
def synthetic_repository(tmp_path: Path) -> Iterator[Repository]:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "ellery_inbox_1").write_text(CORPUS_FILE, encoding="utf-8")
    with open_database(tmp_path / "eval.db") as connection:
        initialise_database(connection)
        repository = Repository(connection)
        ingest_and_parse(corpus, repository)
        deduplicate_repository(repository)
        extract_rule_based_graph(repository)
        yield repository


def test_evaluation_scores_engine_output(synthetic_repository: Repository, tmp_path: Path) -> None:
    message_id = synthetic_repository.list_canonical_messages()[0].message_id
    data_dir = _synthetic_data(tmp_path)
    _write_gold(data_dir, message_id, [["2,450,118.40"], ["has not paid"]])

    report = export_evaluation(synthetic_repository, tmp_path / "out", data_dir=data_dir)
    score = report.questions[0]
    results = {result.finding_id: result for result in score.findings}
    assert results["q1-amount"].covered and results["q1-amount"].grounded
    assert not results["q1-absent"].covered
    assert score.answer_coverage == pytest.approx(0.5)
    assert score.citation_precision == 1.0
    assert score.quote_fidelity == 1.0
    assert score.entity_recall == 1.0
    for name in ("evaluation_report.json", "evaluation_report.md", "ten_answers.md"):
        assert (tmp_path / "out" / name).is_file()
    assert "Expected findings the engine did not surface" in (
        tmp_path / "out" / "ten_answers.md"
    ).read_text(encoding="utf-8")


def test_gold_validation_rejects_keys_absent_from_sources(
    synthetic_repository: Repository, tmp_path: Path
) -> None:
    message_id = synthetic_repository.list_canonical_messages()[0].message_id
    data_dir = _synthetic_data(tmp_path)
    _write_gold(data_dir, message_id, [["$9,999,999"]])
    _, gold = load_evaluation_data(data_dir)
    problems = validate_gold_against_corpus(synthetic_repository, gold)
    assert problems and "$9,999,999" in problems[0]
    with pytest.raises(ValueError, match="does not match the corpus"):
        evaluate(synthetic_repository, data_dir=data_dir)


def test_assignment_gold_matches_real_corpus_when_available() -> None:
    database = EVALUATION_DATA_DIR.parent / "outputs" / "email_intelligence.db"
    if not database.is_file():
        pytest.skip("Local corpus database not built; run `ei parse` first.")
    with open_database(database) as connection:
        repository = Repository(connection)
        if not repository.list_canonical_messages(limit=1):
            pytest.skip("Local corpus database has no canonical messages.")
        _, gold = load_evaluation_data()
        assert validate_gold_against_corpus(repository, gold) == []
