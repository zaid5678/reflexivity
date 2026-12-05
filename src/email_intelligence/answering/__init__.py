"""Deterministic, evidence-backed question answering over the corpus and graph."""

from email_intelligence.answering.engine import (
    CorpusIndex,
    EvidenceAnswer,
    EvidenceClaim,
    Finding,
    answer_question,
)
from email_intelligence.answering.planner import QuestionPlan, plan_question

__all__ = [
    "CorpusIndex",
    "EvidenceAnswer",
    "EvidenceClaim",
    "Finding",
    "QuestionPlan",
    "answer_question",
    "plan_question",
]
