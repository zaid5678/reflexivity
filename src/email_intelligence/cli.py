"""Command-line entry point (``ei``). Commands are thin: they load settings, configure
logging and call into the package. Expected failures become a one-line message and a
non-zero exit code; unexpected ones keep their traceback."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from email_intelligence import __version__
from email_intelligence.answering import answer_question
from email_intelligence.core.config import Settings, load_settings
from email_intelligence.core.errors import ConfigError, EmailIntelligenceError
from email_intelligence.core.logging_config import configure_logging
from email_intelligence.deduplication.service import deduplicate_repository
from email_intelligence.entities.providers import OpenAICompatibleResolutionSuggestionProvider
from email_intelligence.entities.resolution import decide_entity_resolution, resolve_entities
from email_intelligence.erasure import erase_message
from email_intelligence.evaluation import export_evaluation
from email_intelligence.extraction.providers import (
    EntityExtractionProvider,
    MockProvider,
    OpenAICompatibleProvider,
)
from email_intelligence.extraction.service import extract_canonical_entities
from email_intelligence.graph.rules import extract_rule_based_graph
from email_intelligence.ingestion.pipeline import ingest_and_parse, report_json
from email_intelligence.models.common import ResolutionOutcome
from email_intelligence.querying import execute_query
from email_intelligence.storage.database import initialise_database, list_tables, open_database
from email_intelligence.storage.repository import Repository

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2

Command = Callable[[Settings, argparse.Namespace], int]


def _cmd_init_db(settings: Settings, args: argparse.Namespace) -> int:
    path: Path = args.database.expanduser().resolve() if args.database else settings.database_path
    with open_database(path) as conn:
        applied = initialise_database(conn)
        tables = list_tables(conn)
    print(f"Database ready: {path}")
    applied_text = ", ".join(applied) if applied else "none (already up to date)"
    print(f"Migrations applied now: {applied_text}")
    print(f"Tables: {', '.join(tables)}")
    return EXIT_OK


def _cmd_parse_corpus(settings: Settings, args: argparse.Namespace) -> int:
    corpus_dir: Path = args.corpus.expanduser().resolve() if args.corpus else settings.corpus_dir
    if not corpus_dir.is_dir():
        raise ConfigError(f"Corpus directory not found: {corpus_dir}")
    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    report_path: Path = (
        args.report.expanduser().resolve()
        if args.report
        else settings.outputs_dir / "parsing_report.json"
    )
    with open_database(database_path) as connection:
        initialise_database(connection)
        report = ingest_and_parse(corpus_dir, Repository(connection))

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_json(report) + "\n", encoding="utf-8")
    print(f"Documents discovered: {report.documents_discovered}")
    print(f"Documents parsed: {report.successfully_parsed_documents}")
    print(f"Messages discovered: {report.messages_discovered}")
    print(f"Documents with multiple messages: {report.documents_with_multiple_messages}")
    print(f"Quoted messages extracted: {report.quoted_messages_extracted}")
    print(f"Low-confidence messages to review: {report.low_confidence_messages}")
    print(f"Message relationships: {report.relationship_counts}")
    print(f"Missing headers: {sum(report.missing_headers.values())}")
    print(f"Malformed dates: {len(report.malformed_dates)}")
    print(f"Dates detected in message content: {len(report.content_dates)}")
    print(f"Attachment references: {len(report.attachment_references)}")
    print(f"Parsing failures: {len(report.parsing_failures)}")
    print(f"Report: {report_path}")
    for example in report.examples:
        print(
            f"Example {example.message_id} "
            f"[{example.document_id}, {example.source_path}, "
            f"{example.character_start}:{example.character_end}, "
            f"{example.segmentation_confidence.value}]: "
            f"{example.sender or '(missing sender)'} - {example.subject or '(no subject)'}"
        )
    for example in report.quoted_examples:
        print(
            f"Quoted message {example.message_id} "
            f"[{example.document_id}, {example.source_path}, "
            f"{example.character_start}:{example.character_end}, "
            f"{example.segmentation_confidence.value}]: "
            f"{example.sender or '(missing sender)'} - {example.subject or '(no subject)'}"
        )
    return EXIT_OK


def _cmd_deduplicate(settings: Settings, args: argparse.Namespace) -> int:
    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    report_path: Path = (
        args.report.expanduser().resolve()
        if args.report
        else settings.outputs_dir / "deduplication_report.json"
    )
    with open_database(database_path) as connection:
        initialise_database(connection)
        report = deduplicate_repository(Repository(connection))

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Original documents: {report.original_documents}")
    print(f"Extracted message occurrences: {report.extracted_message_occurrences}")
    print(f"Unique canonical messages: {report.unique_canonical_messages}")
    print(f"Duplicate occurrences: {report.duplicate_occurrences}")
    print(f"Automatically merged occurrences: {report.automatically_merged_occurrences}")
    print(f"Candidates flagged for review: {report.candidates_flagged_for_review}")
    print(f"Deduplication report: {report_path}")
    return EXIT_OK


def _cmd_extract_entities(settings: Settings, args: argparse.Namespace) -> int:
    if args.limit is not None and args.limit < 1:
        raise ConfigError("--limit must be at least one.")
    provider_name = args.provider or settings.llm_provider
    model = args.model or settings.llm_model
    if provider_name == "mock":
        provider: EntityExtractionProvider = MockProvider(model=model)
    elif provider_name == "openai-compatible":
        provider = OpenAICompatibleProvider(
            api_key=settings.require_llm_api_key(),
            model=model,
            endpoint=settings.llm_endpoint,
            input_cost_per_million=settings.llm_input_cost_per_million,
            output_cost_per_million=settings.llm_output_cost_per_million,
        )
    else:
        raise ConfigError(f"Unsupported entity extraction provider: {provider_name}")

    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    report_path: Path = (
        args.report.expanduser().resolve()
        if args.report
        else settings.outputs_dir / "entity_extraction_report.json"
    )
    with open_database(database_path) as connection:
        initialise_database(connection)
        report = extract_canonical_entities(
            Repository(connection),
            provider,
            limit=args.limit,
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Original documents: {report.original_documents}")
    print(f"Canonical messages: {report.canonical_messages}")
    print(f"Messages processed: {report.processed_messages}")
    print(f"Cache hits: {report.cache_hits}")
    print(f"Entities extracted: {report.entities_extracted}")
    print(f"Failed messages: {report.failed_messages}")
    print(f"Provider/model: {report.provider}/{report.model}")
    print(f"Sample mode: {report.sample_mode}")
    print(f"Extraction report: {report_path}")
    return EXIT_OK


def _cmd_resolve_entities(settings: Settings, args: argparse.Namespace) -> int:
    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    report_path: Path = (
        args.report.expanduser().resolve()
        if args.report
        else settings.outputs_dir / "entity_resolution_report.json"
    )
    suggestion_provider = None
    if args.suggest_with_llm:
        if settings.llm_provider != "openai-compatible":
            raise ConfigError(
                "Entity-resolution suggestions require EI_LLM_PROVIDER=openai-compatible."
            )
        suggestion_provider = OpenAICompatibleResolutionSuggestionProvider(
            api_key=settings.require_llm_api_key(),
            model=settings.llm_model,
            endpoint=settings.llm_endpoint,
            input_cost_per_million=settings.llm_input_cost_per_million,
            output_cost_per_million=settings.llm_output_cost_per_million,
        )

    with open_database(database_path) as connection:
        initialise_database(connection)
        report = resolve_entities(
            Repository(connection),
            suggestion_provider=suggestion_provider,
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Entities discovered: {report.entities_discovered}")
    print(f"Candidate pairs: {len(report.candidates)}")
    print(f"Automatically resolved: {len(report.automatically_resolved)}")
    print(f"Potential duplicates: {len(report.potential_duplicates)}")
    print(f"Ambiguous matches: {len(report.ambiguous_matches)}")
    print(f"Confirmed distinct pairs: {len(report.confirmed_distinct_entities)}")
    print(f"Merge events created: {report.merge_events_created}")
    print(f"LLM suggestions requested: {report.llm_suggestions_requested}")
    print(f"LLM suggestion failures: {len(report.llm_suggestion_failures)}")
    print(f"Entity resolution report: {report_path}")
    return EXIT_OK


def _cmd_decide_entity_resolution(settings: Settings, args: argparse.Namespace) -> int:
    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    with open_database(database_path) as connection:
        initialise_database(connection)
        try:
            decision = decide_entity_resolution(
                Repository(connection),
                candidate_id=args.candidate_id,
                outcome=ResolutionOutcome(args.outcome),
                decided_by=args.decided_by,
                rationale=args.rationale,
            )
        except (KeyError, ValueError) as exc:
            raise ConfigError(str(exc)) from exc
    print(f"Decision recorded: {decision.outcome.value}")
    print(f"Candidate: {decision.candidate_id}")
    print(f"Decided by: {decision.decided_by}")
    return EXIT_OK
def _cmd_query(settings: Settings, args: argparse.Namespace) -> int:
    database_path: Path = (
        args.database.expanduser().resolve() if args.database else settings.database_path
    )
    question: str = args.question
    with open_database(database_path) as connection:
        initialise_database(connection)
        answer = execute_query(Repository(connection), question)

    print(answer.model_dump_json(indent=2))
    return EXIT_OK



def _database_path(settings: Settings, args: argparse.Namespace) -> Path:
    return args.database.expanduser().resolve() if args.database else settings.database_path


def _cmd_extract_rules(settings: Settings, args: argparse.Namespace) -> int:
    with open_database(_database_path(settings, args)) as connection:
        initialise_database(connection)
        report = extract_rule_based_graph(Repository(connection))
    report_path: Path = (
        args.report.expanduser().resolve()
        if args.report
        else settings.outputs_dir / "rule_extraction_report.json"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Canonical messages processed: {report.messages_processed}")
    print(f"Entities: {report.entities_found} ({report.entities_created} new)")
    print(f"Assertions: {report.assertions_found} ({report.assertions_created} new)")
    print(f"Report: {report_path}")
    return EXIT_OK


def _cmd_answer(settings: Settings, args: argparse.Namespace) -> int:
    with open_database(_database_path(settings, args)) as connection:
        initialise_database(connection)
        answer = answer_question(Repository(connection), args.question)
    if args.json:
        print(answer.model_dump_json(indent=2))
    else:
        print(answer.answer_text)
        sources = {claim.label: claim for claim in reversed(answer.claims)}
        for label, claim in sorted(sources.items(), key=lambda item: int(item[0][1:])):
            print(f"[{label}] {claim.message_id} ({claim.source_path})")
        for item in answer.conflicts:
            print(f"Conflict ({item.kind}): {item.description}")
        for item in answer.gaps:
            print(f"Gap ({item.kind}): {item.description}")
    return EXIT_OK


def _cmd_evaluate(settings: Settings, args: argparse.Namespace) -> int:
    data_dir: Path = (
        args.data_dir.expanduser().resolve() if args.data_dir
        else settings.project_root / "evaluation"
    )
    output_dir: Path = args.output.expanduser().resolve() if args.output else data_dir
    with open_database(_database_path(settings, args)) as connection:
        initialise_database(connection)
        try:
            report = export_evaluation(Repository(connection), output_dir, data_dir=data_dir)
        except ValueError as exc:
            raise EmailIntelligenceError(str(exc)) from exc
    a = report.aggregate
    print(f"Questions: {report.total_questions}; verified findings: {report.total_findings}")
    print(f"Answer coverage: {a.answer_coverage:.1%} (partial {a.partial_coverage:.1%})")
    print(f"Grounded coverage: {a.grounded_coverage:.1%}")
    print(f"Citation precision: {a.citation_precision:.1%}; recall: {a.citation_recall:.1%}")
    print(f"Quote fidelity: {a.quote_fidelity:.1%}")
    print(f"Answers: {output_dir / 'ten_answers.md'}")
    print(f"Report: {output_dir / 'evaluation_report.md'}")
    return EXIT_OK


def _cmd_erase(settings: Settings, args: argparse.Namespace) -> int:
    with open_database(_database_path(settings, args)) as connection:
        initialise_database(connection)
        try:
            report = erase_message(Repository(connection), args.message_id)
        except KeyError as exc:
            raise EmailIntelligenceError(str(exc)) from exc
        except ValueError as exc:
            raise EmailIntelligenceError(str(exc)) from exc
    print(f"Erased message {report.message_id} (document {report.document_id}).")
    print(f"Assertions removed: {report.assertions_deleted}; evidence: {report.evidence_deleted}")
    print(f"Relationships removed: {report.relationships_deleted}")
    print(f"Entities removed: {len(report.entities_deleted)}; scrubbed: {report.entities_scrubbed}")
    print(f"Document removed: {report.document_deleted}")
    for item in report.remaining_exposure:
        print(f"Remaining exposure: {item}")
    return EXIT_OK


COMMANDS: dict[str, Command] = {
    "init-db": _cmd_init_db,
    "parse": _cmd_parse_corpus,
    "deduplicate": _cmd_deduplicate,
    "extract": _cmd_extract_entities,
    "resolve-entities": _cmd_resolve_entities,
    "decide-entity": _cmd_decide_entity_resolution,
    "query": _cmd_query,
    "extract-rules": _cmd_extract_rules,
    "answer": _cmd_answer,
    "evaluate": _cmd_evaluate,
    "erase": _cmd_erase,
}



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ei", description="Evidence-first email intelligence.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    init_db = sub.add_parser("init-db", help="Create the SQLite database or apply new migrations.")
    init_db.add_argument(
        "--database",
        type=Path,
        help="Database file to use instead of [paths] database_path / EI_DATABASE_PATH.",
    )
    parse = sub.add_parser(
        "parse",
        help="Ingest the configured corpus, parse messages, and write a parsing report.",
    )
    parse.add_argument("--corpus", type=Path, help="Corpus directory to parse.")
    parse.add_argument("--database", type=Path, help="SQLite database file.")
    parse.add_argument("--report", type=Path, help="Parsing report JSON output path.")
    deduplicate = sub.add_parser(
        "deduplicate",
        help="Match duplicate message occurrences and write a provenance report.",
    )
    deduplicate.add_argument("--database", type=Path, help="SQLite database file.")
    deduplicate.add_argument("--report", type=Path, help="Deduplication report JSON output path.")
    extract = sub.add_parser(
        "extract",
        help="Extract source-grounded entities once per canonical message.",
    )
    extract.add_argument("--database", type=Path, help="SQLite database file.")
    extract.add_argument("--report", type=Path, help="Entity extraction report JSON output path.")
    extract.add_argument("--provider", choices=("openai-compatible", "mock"))
    extract.add_argument("--model", help="Override EI_LLM_MODEL for this run.")
    extract.add_argument(
        "--limit",
        type=int,
        help="Process only the first N canonical messages (recommended for a sample run).",
    )
    resolve = sub.add_parser(
        "resolve-entities",
        help="Match entities conservatively and write a human-review report.",
    )
    resolve.add_argument("--database", type=Path, help="SQLite database file.")
    resolve.add_argument(
        "--report",
        type=Path,
        help="Entity resolution report JSON output path.",
    )
    resolve.add_argument(
        "--suggest-with-llm",
        action="store_true",
        help="Explicitly request optional suggestions for review-required pairs.",
    )
    decide = sub.add_parser(
        "decide-entity",
        help="Record a human merge or distinct decision for a resolution candidate.",
    )
    decide.add_argument("candidate_id", help="Candidate ID from the resolution report.")
    decide.add_argument(
        "--outcome",
        required=True,
        choices=(ResolutionOutcome.AUTO_MERGE.value, ResolutionOutcome.DISTINCT.value),
    )
    decide.add_argument("--decided-by", required=True, help="Reviewer name or identifier.")
    decide.add_argument("--rationale", required=True, help="Reason for the human decision.")
    decide.add_argument("--database", type=Path, help="SQLite database file.")
    query = sub.add_parser("query", help="Query the knowledge graph and message store with natural language.")
    query.add_argument("question", help="Natural language question to ask.")
    query.add_argument("--database", type=Path, help="SQLite database file.")
    rules = sub.add_parser(
        "extract-rules",
        help="Populate entities and assertions deterministically (no LLM, idempotent).",
    )
    rules.add_argument("--database", type=Path, help="SQLite database file.")
    rules.add_argument("--report", type=Path, help="Rule extraction report JSON output path.")
    answer = sub.add_parser(
        "answer", help="Answer a question with quoted, cited evidence from the corpus."
    )
    answer.add_argument("question", help="Natural language question.")
    answer.add_argument("--database", type=Path, help="SQLite database file.")
    answer.add_argument("--json", action="store_true", help="Print the full JSON answer.")
    erase = sub.add_parser(
        "erase",
        help="Erase one message and every fact derived from it (irreversible).",
    )
    erase.add_argument("message_id", help="Canonical message ID to erase.")
    erase.add_argument("--database", type=Path, help="SQLite database file.")
    evaluate = sub.add_parser(
        "evaluate",
        help="Answer the evaluation questions and score them against the gold standard.",
    )
    evaluate.add_argument("--database", type=Path, help="SQLite database file.")
    evaluate.add_argument(
        "--data-dir", type=Path, help="Directory with questions.json and gold_standard.json."
    )
    evaluate.add_argument("--output", type=Path, help="Directory for the report and answers.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    configure_logging(settings.log_level, settings.log_format)
    try:
        return COMMANDS[args.command](settings, args)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except EmailIntelligenceError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
