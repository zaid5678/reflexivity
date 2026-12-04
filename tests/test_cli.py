from __future__ import annotations

import json
from pathlib import Path

import pytest

from email_intelligence.cli import EXIT_CONFIG, EXIT_ERROR, EXIT_OK, main
from email_intelligence.entities.resolution import resolve_entities
from email_intelligence.models import Entity
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_init_db_creates_database_then_reports_up_to_date(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    assert main(["init-db"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Migrations applied now: 0001_initial" in out
    assert (project / "outputs" / "email_intelligence.db").is_file()

    assert main(["init-db"]) == EXIT_OK
    assert "already up to date" in capsys.readouterr().out


def test_init_db_respects_database_flag(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    target = tmp_path / "elsewhere.db"
    assert main(["init-db", "--database", str(target)]) == EXIT_OK
    assert target.is_file()


def test_config_error_is_one_line_with_exit_code_2(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    monkeypatch.setenv("EI_LOG_LEVEL", "LOUD")
    assert main(["init-db"]) == EXIT_CONFIG
    err = capsys.readouterr().err
    assert err.startswith("Configuration error: Invalid log level 'LOUD'")
    assert "Traceback" not in err


def test_database_error_is_reported_without_traceback(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    assert main(["init-db", "--database", str(project)]) == EXIT_ERROR
    assert capsys.readouterr().err.startswith("Error: Database path")


def test_parse_command_persists_and_writes_report(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "example_inbox_1").write_text(
        "From: sender@example.test\nTo: receiver@example.test\nSubject: Example\n\nBody\n",
        encoding="utf-8",
    )
    database = tmp_path / "parsed.db"
    report_path = tmp_path / "report.json"

    assert main(
        [
            "parse",
            "--corpus",
            str(corpus),
            "--database",
            str(database),
            "--report",
            str(report_path),
        ]
    ) == EXIT_OK
    assert "Messages discovered: 1" in capsys.readouterr().out
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["documents_discovered"] == 1
    assert report["messages_discovered"] == 1
    assert report["examples"][0]["source_path"] == "example_inbox_1"


def test_deduplicate_command_writes_report(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    report_path = tmp_path / "deduplication.json"

    assert main(
        [
            "deduplicate",
            "--database",
            str(tmp_path / "messages.db"),
            "--report",
            str(report_path),
        ]
    ) == EXIT_OK

    out = capsys.readouterr().out
    assert "Original documents: 0" in out
    assert "Unique canonical messages: 0" in out
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["original_documents"] == 0
    assert report["extracted_message_occurrences"] == 0


def test_extract_command_can_run_network_free_sample(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    report_path = tmp_path / "entity-report.json"
    assert main(
        [
            "extract",
            "--provider",
            "mock",
            "--limit",
            "1",
            "--database",
            str(tmp_path / "entities.db"),
            "--report",
            str(report_path),
        ]
    ) == EXIT_OK
    assert "Sample mode: True" in capsys.readouterr().out
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["provider"] == "mock"
    assert report["sample_mode"] is True
    assert report["canonical_messages"] == 0


def test_extract_openai_provider_requires_key_without_making_a_call(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    assert main(["extract"]) == EXIT_CONFIG
    assert "EI_LLM_API_KEY is not set" in capsys.readouterr().err


def test_resolve_entities_writes_a_review_report(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    report_path = tmp_path / "resolution-report.json"
    assert main(
        [
            "resolve-entities",
            "--database",
            str(tmp_path / "resolution.db"),
            "--report",
            str(report_path),
        ]
    ) == EXIT_OK
    assert "Entities discovered: 0" in capsys.readouterr().out
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["entities_discovered"] == 0
    assert report["candidates"] == []


def test_resolution_suggestions_require_explicit_api_configuration(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    assert main(["resolve-entities", "--suggest-with-llm"]) == EXIT_CONFIG
    assert "EI_LLM_API_KEY is not set" in capsys.readouterr().err


def test_decide_entity_command_records_human_merge(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EI_PROJECT_ROOT", str(project))
    database = tmp_path / "decisions.db"
    with open_database(database) as connection:
        initialise_database(connection)
        repository = Repository(connection)
        repository.add_entity(
            Entity(entity_id="person-a", canonical_name="Kevin Davby", entity_type="person")
        )
        repository.add_entity(
            Entity(entity_id="person-b", canonical_name="Kevin Davy", entity_type="person")
        )
        candidate = resolve_entities(repository).candidates[0]

    assert main(
        [
            "decide-entity",
            candidate.candidate_id,
            "--outcome",
            "AUTO_MERGE",
            "--decided-by",
            "reviewer",
            "--rationale",
            "Confirmed same person",
            "--database",
            str(database),
        ]
    ) == EXIT_OK
    assert "Decision recorded: AUTO_MERGE" in capsys.readouterr().out
    with open_database(database) as connection:
        repository = Repository(connection)
        assert repository.canonical_entity_id("person-a") == repository.canonical_entity_id(
            "person-b"
        )
