"""Gold-standard evaluation of the evidence-backed answering engine."""

from email_intelligence.evaluation.service import (
    EvaluationReport,
    GoldStandard,
    QuestionScore,
    QuestionSet,
    answer_question_set,
    evaluate,
    export_evaluation,
    load_evaluation_data,
    render_answers_markdown,
    render_report_markdown,
    score_answer,
    validate_gold_against_corpus,
)

__all__ = [
    "EvaluationReport",
    "GoldStandard",
    "QuestionScore",
    "QuestionSet",
    "answer_question_set",
    "evaluate",
    "export_evaluation",
    "load_evaluation_data",
    "render_answers_markdown",
    "render_report_markdown",
    "score_answer",
    "validate_gold_against_corpus",
]
