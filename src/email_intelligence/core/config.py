"""Settings loading.

Sources, later ones overriding earlier ones:

1. Built-in defaults (below).
2. ``config/settings.toml`` in the project root, or the file named by ``EI_CONFIG_FILE``.
3. ``.env`` in the project root (never overrides a variable already set in the shell).
4. Process environment variables (``EI_*``).

Secrets such as the LLM API key are accepted only from the environment or ``.env``,
never from the TOML file, so the TOML file is always safe to commit.

Relative paths are resolved against the project root, not the current directory,
so commands behave the same wherever they are run from.
"""

from __future__ import annotations

import copy
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values

from email_intelligence.core.errors import ConfigError

PROJECT_NAME = "email-intelligence"
DEFAULT_CONFIG_FILE = Path("config") / "settings.toml"

LogFormat = Literal["text", "json"]
LOG_FORMATS: tuple[LogFormat, ...] = ("text", "json")
LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

_DEFAULTS: dict[str, dict[str, str]] = {
    "paths": {
        "corpus_dir": "corpus",
        "database_path": "outputs/email_intelligence.db",
        "outputs_dir": "outputs",
    },
    "logging": {
        "level": "INFO",
        "format": "text",
    },
}

# Environment variable -> (TOML section, key) it overrides.
ENV_OVERRIDES: dict[str, tuple[str, str]] = {
    "EI_CORPUS_DIR": ("paths", "corpus_dir"),
    "EI_DATABASE_PATH": ("paths", "database_path"),
    "EI_OUTPUTS_DIR": ("paths", "outputs_dir"),
    "EI_LOG_LEVEL": ("logging", "level"),
    "EI_LOG_FORMAT": ("logging", "format"),
}
ENV_PROJECT_ROOT = "EI_PROJECT_ROOT"
ENV_CONFIG_FILE = "EI_CONFIG_FILE"
ENV_LLM_API_KEY = "EI_LLM_API_KEY"
ENV_LLM_PROVIDER = "EI_LLM_PROVIDER"
ENV_LLM_MODEL = "EI_LLM_MODEL"
ENV_LLM_ENDPOINT = "EI_LLM_ENDPOINT"
ENV_LLM_INPUT_COST = "EI_LLM_INPUT_COST_PER_MILLION"
ENV_LLM_OUTPUT_COST = "EI_LLM_OUTPUT_COST_PER_MILLION"

_SECRET_HINTS = ("api_key", "apikey", "secret", "token", "password")


class Secret:
    """A string that will not reveal itself through repr(), str() or logging."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('**********')"

    __str__ = __repr__


@dataclass(frozen=True)
class Settings:
    project_root: Path
    config_file: Path | None
    corpus_dir: Path
    database_path: Path
    outputs_dir: Path
    log_level: str
    log_format: LogFormat
    llm_api_key: Secret | None = None
    llm_provider: str = "openai-compatible"
    llm_model: str = "gpt-4o-mini"
    llm_endpoint: str = "https://api.openai.com/v1/chat/completions"
    llm_input_cost_per_million: Decimal | None = None
    llm_output_cost_per_million: Decimal | None = None

    def require_corpus_dir(self) -> Path:
        if not self.corpus_dir.is_dir():
            raise ConfigError(
                f"Corpus directory not found: {self.corpus_dir}. "
                f"Set [paths] corpus_dir in {self._config_label()} or the EI_CORPUS_DIR "
                "environment variable."
            )
        return self.corpus_dir

    def require_llm_api_key(self) -> str:
        if self.llm_api_key is None:
            raise ConfigError(
                f"{ENV_LLM_API_KEY} is not set. Export it in your shell or add it to "
                f"{self.project_root / '.env'} (see .env.example). "
                "API keys are never read from settings.toml."
            )
        return self.llm_api_key.reveal()

    def _config_label(self) -> str:
        return str(self.config_file) if self.config_file else str(DEFAULT_CONFIG_FILE)


def load_settings(
    *,
    environ: Mapping[str, str] | None = None,
    project_root: Path | None = None,
    use_dotenv: bool = True,
) -> Settings:
    """Build Settings from all sources. Raises ConfigError with a fix-it hint on failure."""
    env: dict[str, str] = dict(os.environ if environ is None else environ)
    root = project_root.resolve() if project_root else find_project_root(env)

    if use_dotenv:
        env = {**_read_dotenv(root / ".env"), **env}

    config_file = _locate_config_file(root, env)
    values = copy.deepcopy(_DEFAULTS)
    if config_file is not None:
        _merge_file_values(values, _read_toml(config_file), config_file)

    for var, (section, key) in ENV_OVERRIDES.items():
        if env.get(var, "").strip():
            values[section][key] = env[var].strip()

    api_key = env.get(ENV_LLM_API_KEY, "").strip()
    llm_provider = env.get(ENV_LLM_PROVIDER, "openai-compatible").strip()
    if llm_provider not in {"openai-compatible", "mock"}:
        raise ConfigError(f"{ENV_LLM_PROVIDER} must be 'openai-compatible' or 'mock'.")
    llm_model = env.get(ENV_LLM_MODEL, "gpt-4o-mini").strip()
    llm_endpoint = env.get(
        ENV_LLM_ENDPOINT,
        "https://api.openai.com/v1/chat/completions",
    ).strip()
    if not llm_model or not llm_endpoint:
        raise ConfigError(f"{ENV_LLM_MODEL} and {ENV_LLM_ENDPOINT} must not be blank.")
    input_cost = _optional_decimal(env, ENV_LLM_INPUT_COST)
    output_cost = _optional_decimal(env, ENV_LLM_OUTPUT_COST)
    if (input_cost is None) != (output_cost is None):
        raise ConfigError(
            f"Set both {ENV_LLM_INPUT_COST} and {ENV_LLM_OUTPUT_COST}, or neither."
        )
    return Settings(
        project_root=root,
        config_file=config_file,
        corpus_dir=_resolve_path(values["paths"]["corpus_dir"], root),
        database_path=_resolve_path(values["paths"]["database_path"], root),
        outputs_dir=_resolve_path(values["paths"]["outputs_dir"], root),
        log_level=_validate_log_level(values["logging"]["level"]),
        log_format=_validate_log_format(values["logging"]["format"]),
        llm_api_key=Secret(api_key) if api_key else None,
        llm_provider=llm_provider,
        llm_model=llm_model,
        llm_endpoint=llm_endpoint,
        llm_input_cost_per_million=input_cost,
        llm_output_cost_per_million=output_cost,
    )


def find_project_root(environ: Mapping[str, str], start: Path | None = None) -> Path:
    """Return EI_PROJECT_ROOT, or the nearest ancestor holding this project's pyproject.toml.

    Searches upward from the current directory first, then from this source file
    (which covers editable installs run from elsewhere).
    """
    explicit = environ.get(ENV_PROJECT_ROOT, "").strip()
    if explicit:
        root = Path(explicit).expanduser().resolve()
        if not root.is_dir():
            raise ConfigError(f"{ENV_PROJECT_ROOT} is set to {root}, which is not a directory.")
        return root

    starts = [(start or Path.cwd()).resolve(), Path(__file__).resolve().parent]
    for base in starts:
        for candidate in (base, *base.parents):
            if _is_project_root(candidate):
                return candidate
    raise ConfigError(
        f"Could not find the {PROJECT_NAME} project root: no pyproject.toml with "
        f"name = {PROJECT_NAME!r} above {starts[0]} or {starts[1]}. "
        f"Run the command from inside the project or set {ENV_PROJECT_ROOT}."
    )


def _is_project_root(path: Path) -> bool:
    pyproject = path / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return False
    return bool(data.get("project", {}).get("name") == PROJECT_NAME)


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        raw = dotenv_values(path)
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    return {key: value for key, value in raw.items() if value is not None}


def _locate_config_file(root: Path, env: Mapping[str, str]) -> Path | None:
    explicit = env.get(ENV_CONFIG_FILE, "").strip()
    if explicit:
        path = _resolve_path(explicit, root)
        if not path.is_file():
            raise ConfigError(f"{ENV_CONFIG_FILE} points to {path}, which does not exist.")
        return path
    default = root / DEFAULT_CONFIG_FILE
    return default if default.is_file() else None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read settings file {path}: {exc}") from exc


def _merge_file_values(
    values: dict[str, dict[str, str]], data: Mapping[str, Any], path: Path
) -> None:
    """Copy TOML values into `values`, rejecting unknown keys, wrong types and secrets."""
    for section, table in data.items():
        if not isinstance(table, dict):
            raise ConfigError(f"{path}: top-level key {section!r} must be a [section] table.")
        for key, value in table.items():
            if any(hint in key.lower() for hint in _SECRET_HINTS):
                raise ConfigError(
                    f"{path}: [{section}] {key} looks like a secret. Secrets must not be "
                    f"stored in settings files; use the {ENV_LLM_API_KEY} environment "
                    "variable or .env instead."
                )
            if section not in values or key not in values[section]:
                valid = ", ".join(f"[{s}] {k}" for s, keys in _DEFAULTS.items() for k in keys)
                raise ConfigError(f"{path}: unknown setting [{section}] {key}. Valid: {valid}.")
            if not isinstance(value, str):
                raise ConfigError(
                    f"{path}: [{section}] {key} must be a string, got {type(value).__name__}."
                )
            values[section][key] = value


def _resolve_path(value: str, root: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def _optional_decimal(environ: Mapping[str, str], name: str) -> Decimal | None:
    value = environ.get(name, "").strip()
    if not value:
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ConfigError(f"{name} must be a non-negative decimal.") from exc
    if not parsed.is_finite() or parsed < 0:
        raise ConfigError(f"{name} must be a non-negative decimal.")
    return parsed


def _validate_log_level(value: str) -> str:
    level = value.strip().upper()
    if level not in LOG_LEVELS:
        raise ConfigError(f"Invalid log level {value!r}. Use one of: {', '.join(LOG_LEVELS)}.")
    return level


def _validate_log_format(value: str) -> LogFormat:
    fmt = value.strip().lower()
    if fmt not in LOG_FORMATS:
        raise ConfigError(f"Invalid log format {value!r}. Use one of: {', '.join(LOG_FORMATS)}.")
    return fmt
