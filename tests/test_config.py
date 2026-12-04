from __future__ import annotations

from pathlib import Path

import pytest

from email_intelligence.core.config import Secret, find_project_root, load_settings
from email_intelligence.core.errors import ConfigError


def write_settings(project: Path, text: str) -> None:
    (project / "config" / "settings.toml").write_text(text)


def test_defaults_resolve_relative_to_project_root(project: Path) -> None:
    s = load_settings(environ={}, project_root=project)
    assert s.corpus_dir == (project / "corpus").resolve()
    assert s.database_path == (project / "outputs" / "email_intelligence.db").resolve()
    assert (s.log_level, s.log_format) == ("INFO", "text")
    assert s.config_file is None
    assert s.llm_api_key is None


def test_toml_overrides_defaults(project: Path) -> None:
    write_settings(project, '[logging]\nlevel = "debug"\nformat = "JSON"\n')
    s = load_settings(environ={}, project_root=project)
    assert (s.log_level, s.log_format) == ("DEBUG", "json")
    assert s.config_file == project / "config" / "settings.toml"


def test_environment_overrides_toml(project: Path) -> None:
    write_settings(project, '[paths]\ndatabase_path = "from_toml.db"\n')
    s = load_settings(environ={"EI_DATABASE_PATH": "/tmp/from_env.db"}, project_root=project)
    assert s.database_path == Path("/tmp/from_env.db").resolve()


def test_dotenv_is_used_but_real_environment_wins(project: Path) -> None:
    (project / ".env").write_text("EI_LOG_LEVEL=WARNING\nEI_LOG_FORMAT=json\n")
    s = load_settings(environ={"EI_LOG_LEVEL": "ERROR"}, project_root=project)
    assert s.log_level == "ERROR"
    assert s.log_format == "json"


def test_api_key_is_read_from_env_and_never_printed(project: Path) -> None:
    s = load_settings(environ={"EI_LLM_API_KEY": "sk-test-123"}, project_root=project)
    assert s.require_llm_api_key() == "sk-test-123"
    assert "sk-test-123" not in repr(s)
    assert "sk-test-123" not in str(Secret("sk-test-123"))


def test_missing_api_key_explains_how_to_set_it(project: Path) -> None:
    s = load_settings(environ={}, project_root=project)
    with pytest.raises(ConfigError, match=r"EI_LLM_API_KEY is not set.*\.env"):
        s.require_llm_api_key()


def test_llm_provider_model_endpoint_and_prices_are_configurable(project: Path) -> None:
    settings = load_settings(
        environ={
            "EI_LLM_PROVIDER": "openai-compatible",
            "EI_LLM_MODEL": "test-model",
            "EI_LLM_ENDPOINT": "https://provider.example/v1/chat/completions",
            "EI_LLM_INPUT_COST_PER_MILLION": "1.25",
            "EI_LLM_OUTPUT_COST_PER_MILLION": "5.5",
        },
        project_root=project,
    )

    assert settings.llm_provider == "openai-compatible"
    assert settings.llm_model == "test-model"
    assert settings.llm_endpoint == "https://provider.example/v1/chat/completions"
    assert str(settings.llm_input_cost_per_million) == "1.25"
    assert str(settings.llm_output_cost_per_million) == "5.5"


def test_invalid_llm_price_configuration_is_rejected(project: Path) -> None:
    with pytest.raises(ConfigError, match="Set both EI_LLM_INPUT_COST_PER_MILLION"):
        load_settings(
            environ={"EI_LLM_INPUT_COST_PER_MILLION": "1"},
            project_root=project,
        )
    with pytest.raises(ConfigError, match="must be a non-negative decimal"):
        load_settings(
            environ={
                "EI_LLM_INPUT_COST_PER_MILLION": "-1",
                "EI_LLM_OUTPUT_COST_PER_MILLION": "2",
            },
            project_root=project,
        )


def test_secret_in_toml_is_rejected(project: Path) -> None:
    write_settings(project, '[llm]\napi_key = "sk-oops"\n')
    with pytest.raises(ConfigError, match="looks like a secret"):
        load_settings(environ={}, project_root=project)


def test_unknown_key_lists_valid_keys(project: Path) -> None:
    write_settings(project, '[paths]\ncorpus = "x"\n')
    with pytest.raises(ConfigError, match=r"unknown setting \[paths\] corpus.*corpus_dir"):
        load_settings(environ={}, project_root=project)


def test_invalid_toml_names_the_file(project: Path) -> None:
    write_settings(project, "[paths\n")
    with pytest.raises(ConfigError, match=r"Invalid TOML in .*settings\.toml"):
        load_settings(environ={}, project_root=project)


def test_non_string_value_is_rejected(project: Path) -> None:
    write_settings(project, "[logging]\nlevel = 10\n")
    with pytest.raises(ConfigError, match="must be a string, got int"):
        load_settings(environ={}, project_root=project)


@pytest.mark.parametrize(
    ("var", "value", "message"),
    [("EI_LOG_LEVEL", "LOUD", "Invalid log level"), ("EI_LOG_FORMAT", "xml", "Invalid log format")],
)
def test_invalid_logging_values(project: Path, var: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings(environ={var: value}, project_root=project)


def test_explicit_config_file_must_exist(project: Path) -> None:
    with pytest.raises(ConfigError, match="EI_CONFIG_FILE points to"):
        load_settings(environ={"EI_CONFIG_FILE": "missing.toml"}, project_root=project)


def test_require_corpus_dir(project: Path) -> None:
    s = load_settings(environ={}, project_root=project)
    with pytest.raises(ConfigError, match="Corpus directory not found"):
        s.require_corpus_dir()
    (project / "corpus").mkdir()
    assert s.require_corpus_dir() == project / "corpus"


def test_project_root_found_from_nested_directory(project: Path) -> None:
    nested = project / "src" / "deep"
    nested.mkdir(parents=True)
    assert find_project_root({}, start=nested) == project


def test_unrelated_pyproject_is_not_mistaken_for_project(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "something-else"\n')
    # Falls through to the package's own location, i.e. the real project root.
    root = find_project_root({}, start=tmp_path)
    assert root != tmp_path
    assert (root / "pyproject.toml").is_file()


def test_bad_project_root_env(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="EI_PROJECT_ROOT is set to"):
        find_project_root({"EI_PROJECT_ROOT": str(tmp_path / "nope")})
