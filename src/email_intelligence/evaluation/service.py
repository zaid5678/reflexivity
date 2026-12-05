"""Evaluation of the answering engine against a manually verified gold standard.

The engine (``email_intelligence.answering``) receives only question text. This module
then compares what it produced with ``evaluation/gold_standard.json``:

* **Answer coverage**: share of expected findings whose scoring keys all appear in the
  relevant part of the answer (quoted evidence for facts, contradictions for conflict
  findings, information gaps for gap findings); partial coverage counts matched key
  groups.
* **Grounded coverage**: covered findings whose answer also cites at least one of the
  finding's verified source messages.
* **Citation precision**: share of quoted claims whose cited message is in the question's
  verified relevant-message set.
* **Citation recall**: share of verified source messages (for fact findings) cited.
* **Quote fidelity**: share of quotations that match the source document at the cited
  character offsets and occur in the cited message body.
* **Retrieval recall** and **entity recall** for the earlier pipeline stages.

The gold standard is never imported by the engine; a regression test checks that no
distinctive gold value appears in the engine's source code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import Field

from email_intelligence.answering.engine import CorpusIndex, EvidenceAnswer, answer_question
from email_intelligence.models.common import RecordModel
from email_intelligence.storage.repository import Repository

EVALUATION_DATA_DIR = Path(__file__).resolve().parents[3] / "evaluation"


# --- dataset models -----------------------------------------------------------------

class QuestionDefinition(RecordModel):
    question_id: str = Field(pattern=r"^q\d+$")
    question: str = Field(min_length=1)
    scope: str | None = None


class QuestionSet(RecordModel):
    description: str | None = None
    questions: list[QuestionDefinition] = Field(min_length=1)


class GoldFinding(RecordModel):
    finding_id: str = Field(min_length=1)
    kind: str = Field(pattern=r"^(fact|conflict|gap)$")
    description: str = Field(min_length=1)
    required: list[list[str]] = Field(min_length=1)
    source_message_ids: list[str] = Field(min_length=1)


class GoldQuestion(RecordModel):
    question_id: str = Field(pattern=r"^q\d+$")
    expected_entities: list[list[str]] = Field(default_factory=list)
    relevant_message_ids: list[str] = Field(min_length=1)
    findings: list[GoldFinding] = Field(min_length=1)
    reference_answer: str = Field(min_length=1)


class GoldStandard(RecordModel):
    version: int
    verification_method: str = Field(min_length=1)
    questions: list[GoldQuestion] = Field(min_length=1)


# --- report models ------------------------------------------------------------------

class FindingResult(RecordModel):
    finding_id: str
    kind: str
    description: str
    covered: bool
    partial: float = Field(ge=0, le=1)
    grounded: bool
    missing_keys: list[list[str]] = Field(default_factory=list)


class QuestionScore(RecordModel):
    question_id: str
    question: str
    answer_coverage: float = Field(ge=0, le=1)
    partial_coverage: float = Field(ge=0, le=1)
    grounded_coverage: float = Field(ge=0, le=1)
    citation_precision: float = Field(ge=0, le=1)
    citation_recall: float = Field(ge=0, le=1)
    quote_fidelity: float = Field(ge=0, le=1)
    retrieval_recall: float = Field(ge=0, le=1)
    entity_recall: float = Field(ge=0, le=1)
    claims: int = Field(ge=0)
    off_topic_citations: list[str] = Field(default_factory=list)
    uncited_sources: list[str] = Field(default_factory=list)
    findings: list[FindingResult]


class AggregateScores(RecordModel):
    answer_coverage: float
    partial_coverage: float
    grounded_coverage: float
    citation_precision: float
    citation_recall: float
    quote_fidelity: float
    retrieval_recall: float
    entity_recall: float
    coverage_by_kind: dict[str, float]


class EvaluationReport(RecordModel):
    method: str
    total_questions: int
    total_findings: int
    aggregate: AggregateScores
    questions: list[QuestionScore]
    answers: list[EvidenceAnswer]


# --- loading and validation ---------------------------------------------------------

def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load evaluation data from {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Evaluation data in {path} must be a JSON object.")
    return value


def load_evaluation_data(data_dir: Path | None = None) -> tuple[QuestionSet, GoldStandard]:
    directory = data_dir or EVALUATION_DATA_DIR
    questions = QuestionSet.model_validate(_read_json(directory / "questions.json"))
    gold = GoldStandard.model_validate(_read_json(directory / "gold_standard.json"))
    ids = [item.question_id for item in questions.questions]
    if len(ids) != len(set(ids)):
        raise ValueError("Question IDs must be unique.")
    if set(ids) != {item.question_id for item in gold.questions}:
        raise ValueError("Questions and gold-standard entries must have matching IDs.")
    return questions, gold


def normalize(text: str) -> str:
    return " ".join(text.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").split())


def validate_gold_against_corpus(repository: Repository, gold: GoldStandard) -> list[str]:
    """Problems with the gold data: unknown message IDs, or fact keys absent from sources."""
    problems: list[str] = []
    for question in gold.questions:
        relevant = set(question.relevant_message_ids)
        for message_id in relevant:
            if repository.get_message(message_id) is None:
                problems.append(f"{question.question_id}: unknown relevant message {message_id}")
        for finding in question.findings:
            bodies = []
            for message_id in finding.source_message_ids:
                message = repository.get_message(message_id)
                if message is None:
                    problems.append(f"{finding.finding_id}: unknown source message {message_id}")
                    continue
                if message_id not in relevant:
                    problems.append(
                        f"{finding.finding_id}: source {message_id} not in relevant set"
                    )
                headers = " ".join([message.sender or "", *message.recipients])
                bodies.append(normalize(f"{headers} {message.subject or ''} {message.body}"))
            if finding.kind != "fact" or not bodies:
                continue
            joined = " ".join(bodies)
            for group in finding.required:
                if not any(normalize(key) in joined for key in group):
                    problems.append(
                        f"{finding.finding_id}: none of {group} occurs in its source messages"
                    )
    return problems


# --- scoring ------------------------------------------------------------------------

def _texts(answer: EvidenceAnswer) -> dict[str, str]:
    claims = " \n".join(
        f"{claim.quote} [{claim.sender or ''}; {', '.join(claim.recipients)}]"
        for claim in answer.claims
    )
    return {
        "fact": normalize(claims),
        "conflict": normalize(" \n".join(item.description for item in answer.conflicts)),
        "gap": normalize(" \n".join(item.description for item in answer.gaps)),
    }


def _cited_for_kind(answer: EvidenceAnswer, kind: str) -> set[str]:
    claim_ids = {claim.message_id for claim in answer.claims}
    if kind == "fact":
        return claim_ids
    items = answer.conflicts if kind == "conflict" else answer.gaps
    return claim_ids | {mid for item in items for mid in item.message_ids}


def _ratio(numerator: int | float, denominator: int | float, empty: float = 1.0) -> float:
    return numerator / denominator if denominator else empty


def score_answer(
    repository: Repository, gold: GoldQuestion, question: str, answer: EvidenceAnswer
) -> QuestionScore:
    texts = _texts(answer)
    results: list[FindingResult] = []
    for finding in gold.findings:
        haystack = texts[finding.kind]
        missing = [
            group for group in finding.required
            if not any(normalize(key) in haystack for key in group)
        ]
        covered = not missing
        grounded = covered and bool(
            set(finding.source_message_ids) & _cited_for_kind(answer, finding.kind)
        )
        results.append(
            FindingResult(
                finding_id=finding.finding_id,
                kind=finding.kind,
                description=finding.description,
                covered=covered,
                partial=_ratio(len(finding.required) - len(missing), len(finding.required)),
                grounded=grounded,
                missing_keys=missing,
            )
        )

    relevant = set(gold.relevant_message_ids)
    cited = [claim.message_id for claim in answer.claims]
    off_topic = sorted({mid for mid in cited if mid not in relevant})
    fact_sources = {
        mid for finding in gold.findings if finding.kind == "fact"
        for mid in finding.source_message_ids
    }
    all_sources = {mid for finding in gold.findings for mid in finding.source_message_ids}
    retrieved = {item.message_id for item in answer.messages} | set(cited)

    faithful = 0
    for claim in answer.claims:
        document = repository.get_document(claim.document_id)
        message = repository.get_message(claim.message_id)
        if (
            document is not None
            and message is not None
            and document.raw_text[claim.character_start : claim.character_end] == claim.quote
            and claim.quote in message.body
        ):
            faithful += 1

    entity_names = [
        normalize(name)
        for entity in answer.entities
        for name in (entity.canonical_name, *entity.aliases)
    ]
    entities_found = sum(
        1 for group in gold.expected_entities
        if any(
            normalize(alt) == name or re.search(rf"\b{re.escape(normalize(alt))}\b", name)
            for alt in group for name in entity_names
        )
    )
    return QuestionScore(
        question_id=gold.question_id,
        question=question,
        answer_coverage=_ratio(sum(r.covered for r in results), len(results)),
        partial_coverage=_ratio(sum(r.partial for r in results), len(results)),
        grounded_coverage=_ratio(sum(r.grounded for r in results), len(results)),
        citation_precision=_ratio(sum(mid in relevant for mid in cited), len(cited), 0.0),
        citation_recall=_ratio(len(fact_sources & set(cited)), len(fact_sources)),
        quote_fidelity=_ratio(faithful, len(answer.claims)),
        retrieval_recall=_ratio(len(all_sources & retrieved), len(all_sources)),
        entity_recall=_ratio(entities_found, len(gold.expected_entities)),
        claims=len(answer.claims),
        off_topic_citations=off_topic,
        uncited_sources=sorted(fact_sources - set(cited)),
        findings=results,
    )


def answer_question_set(
    repository: Repository, questions: QuestionSet
) -> dict[str, EvidenceAnswer]:
    """Run the engine on every question, passing question text only.

    Inventory questions marked ``scope: matters_under_discussion`` are restricted to the
    messages the engine itself retrieved for the other questions in the set.
    """
    index = CorpusIndex(repository)
    answers: dict[str, EvidenceAnswer] = {}
    deferred: list[QuestionDefinition] = []
    for item in questions.questions:
        if item.scope == "matters_under_discussion":
            deferred.append(item)
            continue
        answers[item.question_id] = answer_question(repository, item.question, index=index)
    scope = {message.message_id for answer in answers.values() for message in answer.messages}
    for item in deferred:
        answers[item.question_id] = answer_question(
            repository, item.question, index=index, scope_message_ids=scope
        )
    return {item.question_id: answers[item.question_id] for item in questions.questions}


def evaluate(repository: Repository, *, data_dir: Path | None = None) -> EvaluationReport:
    questions, gold = load_evaluation_data(data_dir)
    problems = validate_gold_against_corpus(repository, gold)
    if problems:
        raise ValueError("Gold standard does not match the corpus:\n" + "\n".join(problems))
    answers = answer_question_set(repository, questions)
    gold_by_id = {item.question_id: item for item in gold.questions}
    scores = [
        score_answer(repository, gold_by_id[item.question_id], item.question,
                     answers[item.question_id])
        for item in questions.questions
    ]
    findings = [result for score in scores for result in score.findings]
    claims = sum(score.claims for score in scores)

    def micro(attr: str) -> float:
        return _ratio(sum(getattr(r, attr) for r in findings), len(findings))

    kinds = sorted({result.kind for result in findings})
    precision_hits = sum(round(s.citation_precision * s.claims) for s in scores)
    fact_sources = [
        (q.question_id, mid) for q in gold.questions for f in q.findings if f.kind == "fact"
        for mid in f.source_message_ids
    ]
    unique_fact_sources = set(fact_sources)
    cited_pairs = {
        (qid, claim.message_id) for qid, answer in answers.items() for claim in answer.claims
    }
    aggregate = AggregateScores(
        answer_coverage=micro("covered"),
        partial_coverage=micro("partial"),
        grounded_coverage=micro("grounded"),
        citation_precision=_ratio(precision_hits, claims, 0.0),
        citation_recall=_ratio(len(unique_fact_sources & cited_pairs), len(unique_fact_sources)),
        quote_fidelity=_ratio(sum(round(s.quote_fidelity * s.claims) for s in scores), claims),
        retrieval_recall=sum(s.retrieval_recall for s in scores) / len(scores),
        entity_recall=sum(s.entity_recall for s in scores) / len(scores),
        coverage_by_kind={
            kind: _ratio(
                sum(r.covered for r in findings if r.kind == kind),
                sum(1 for r in findings if r.kind == kind),
            )
            for kind in kinds
        },
    )
    return EvaluationReport(
        method=(
            "Engine answers generated from question text only (deterministic, no LLM), "
            "scored against evaluation/gold_standard.json. Coverage, grounded coverage and "
            "quote fidelity are micro-averaged over findings/claims; retrieval and entity "
            "recall are macro-averaged over questions."
        ),
        total_questions=len(scores),
        total_findings=len(findings),
        aggregate=aggregate,
        questions=scores,
        answers=list(answers.values()),
    )


# --- rendering ----------------------------------------------------------------------

def _pct(value: float) -> str:
    return f"{value:.0%}"


def render_answers_markdown(report: EvaluationReport) -> str:
    """The ten evidence-backed answers, as produced by the engine."""
    a = report.aggregate
    lines = [
        "# Answers to the ten assignment questions",
        "",
        "Generated by the deterministic answering engine (`ei evaluate`) from the corpus and the "
        "rule-populated knowledge graph. The engine received only the question text. Every "
        "answer line is a verbatim quotation; `[M1]` labels refer to the supporting messages "
        "listed under each answer. No LLM was used.",
        "",
        f"Overall: answer coverage {_pct(a.answer_coverage)} "
        f"(partial {_pct(a.partial_coverage)}), grounded coverage {_pct(a.grounded_coverage)}, "
        f"citation precision {_pct(a.citation_precision)}, citation recall "
        f"{_pct(a.citation_recall)}, quote fidelity {_pct(a.quote_fidelity)}. See "
        "`evaluation_report.md` for the scoring method and the per-finding breakdown.",
        "",
    ]
    for number, (score, answer) in enumerate(
        zip(report.questions, report.answers, strict=True), start=1
    ):
        lines += [f"## {number}. {answer.question}", ""]
        if answer.scope != "entire corpus":
            lines += [f"_Scope: {answer.scope}._", ""]
        lines += ["### Answer", "", answer.answer_text, ""]
        lines += ["### Relevant graph entities", ""]
        if answer.entities:
            lines += [
                f"- {entity.canonical_name} ({entity.entity_type})" for entity in answer.entities
            ]
        else:
            lines.append("- No graph entity matched the evidence.")
        lines += ["", f"### Graph assertions ({len(answer.assertions)})", ""]
        if answer.assertions:
            for item in answer.assertions[:12]:
                status = f"{item.epistemic_status}/{item.temporal_status}"
                polarity = "" if item.polarity else " (negated)"
                lines.append(
                    f"- {item.subject} — *{item.predicate}*{polarity} [{status}]: "
                    f"\"{(item.object_value or '')[:160]}\""
                )
            if len(answer.assertions) > 12:
                lines.append(f"- … and {len(answer.assertions) - 12} more in the JSON report.")
        else:
            lines.append("- No graph assertion overlaps the selected evidence.")
        lines += ["", "### Supporting messages", ""]
        seen: dict[str, str] = {}
        for claim in answer.claims:
            if claim.message_id in seen:
                continue
            seen[claim.message_id] = claim.label
            lines.append(
                f"- **{claim.label}** message `{claim.message_id}` in document "
                f"`{claim.document_id}` — {claim.source_path}, "
                f"from {claim.sender or 'unknown'}, subject: {claim.subject or '(none)'}"
            )
        lines += ["", "### Contradictory or superseded information", ""]
        if answer.conflicts:
            lines += [f"- ({item.kind}) {item.description}" for item in answer.conflicts]
        else:
            lines.append("- None detected.")
        lines += ["", "### Information gaps", ""]
        if answer.gaps:
            lines += [f"- ({item.kind}) {item.description}" for item in answer.gaps]
        else:
            lines.append("- None detected.")
        missed = [result for result in score.findings if not result.covered]
        lines += [
            "",
            "### Evaluation",
            "",
            f"Coverage {_pct(score.answer_coverage)} (partial {_pct(score.partial_coverage)}), "
            f"grounded {_pct(score.grounded_coverage)}, citation precision "
            f"{_pct(score.citation_precision)}, citation recall {_pct(score.citation_recall)}, "
            f"quote fidelity {_pct(score.quote_fidelity)}.",
        ]
        if missed:
            lines += ["", "Expected findings the engine did not surface:"]
            lines += [f"- {result.description}" for result in missed]
        lines += ["", "---", ""]
    return "\n".join(lines).rstrip() + "\n"


def render_report_markdown(report: EvaluationReport) -> str:
    a = report.aggregate
    lines = [
        "# Evaluation report",
        "",
        report.method,
        "",
        "## Aggregate",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Answer coverage (all keys of a finding present) | {_pct(a.answer_coverage)} |",
        f"| Partial coverage (share of key groups present) | {_pct(a.partial_coverage)} |",
        "| Grounded coverage (covered and cites a verified source) | "
        f"{_pct(a.grounded_coverage)} |",
        f"| Citation precision (claims citing a relevant message) | {_pct(a.citation_precision)} |",
        f"| Citation recall (verified fact sources cited) | {_pct(a.citation_recall)} |",
        f"| Quote fidelity (quote matches source span) | {_pct(a.quote_fidelity)} |",
        f"| Retrieval recall (verified sources retrieved) | {_pct(a.retrieval_recall)} |",
        f"| Entity recall (expected entities identified) | {_pct(a.entity_recall)} |",
    ]
    for kind, value in a.coverage_by_kind.items():
        lines.append(f"| Coverage of {kind} findings | {_pct(value)} |")
    lines += [
        "",
        f"{report.total_questions} questions, {report.total_findings} manually verified findings.",
        "",
        "## Per question",
        "",
        "| Q | Coverage | Partial | Grounded | Cit. precision | Cit. recall | Retrieval | "
        "Entities | Claims |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for score in report.questions:
        lines.append(
            f"| {score.question_id} | {_pct(score.answer_coverage)} | "
            f"{_pct(score.partial_coverage)} | {_pct(score.grounded_coverage)} | "
            f"{_pct(score.citation_precision)} | {_pct(score.citation_recall)} | "
            f"{_pct(score.retrieval_recall)} | {_pct(score.entity_recall)} | {score.claims} |"
        )
    lines += ["", "## Findings not covered", ""]
    for score in report.questions:
        for result in score.findings:
            if not result.covered:
                keys = "; ".join(" / ".join(group) for group in result.missing_keys)
                lines.append(
                    f"- **{result.finding_id}** ({result.kind}): {result.description} "
                    f"Missing keys: {keys}."
                )
    lines += ["", "## Off-topic citations", ""]
    any_off = False
    for score in report.questions:
        if score.off_topic_citations:
            any_off = True
            lines.append(f"- {score.question_id}: " + ", ".join(
                f"`{mid}`" for mid in score.off_topic_citations
            ))
    if not any_off:
        lines.append("- None.")
    return "\n".join(lines).rstrip() + "\n"


def export_evaluation(
    repository: Repository,
    output_dir: Path | None = None,
    *,
    data_dir: Path | None = None,
) -> EvaluationReport:
    report = evaluate(repository, data_dir=data_dir)
    directory = output_dir or EVALUATION_DATA_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "evaluation_report.json").write_text(
        report.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    (directory / "evaluation_report.md").write_text(
        render_report_markdown(report), encoding="utf-8"
    )
    (directory / "ten_answers.md").write_text(render_answers_markdown(report), encoding="utf-8")
    return report
