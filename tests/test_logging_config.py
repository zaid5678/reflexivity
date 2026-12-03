from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator

import pytest

from email_intelligence.core.logging_config import configure_logging


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_json_lines_include_extra_fields() -> None:
    stream = io.StringIO()
    configure_logging("INFO", "json", stream)
    logging.getLogger("ei.test").info("segment parsed", extra={"document": "a_inbox_1", "n": 3})
    record = json.loads(stream.getvalue())
    assert record["message"] == "segment parsed"
    assert record["level"] == "INFO"
    assert record["logger"] == "ei.test"
    assert (record["document"], record["n"]) == ("a_inbox_1", 3)
    assert record["ts"].endswith("+00:00")


def test_json_includes_exception() -> None:
    stream = io.StringIO()
    configure_logging("INFO", "json", stream)
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("ei.test").exception("failed")
    assert "ValueError: boom" in json.loads(stream.getvalue())["exception"]


def test_text_format_appends_extras() -> None:
    stream = io.StringIO()
    configure_logging("INFO", "text", stream)
    logging.getLogger("ei.test").warning("odd header", extra={"line": 7})
    out = stream.getvalue()
    assert "WARNING" in out and "odd header" in out and "line=7" in out


def test_level_filters_and_reconfigure_does_not_duplicate() -> None:
    stream = io.StringIO()
    configure_logging("INFO", "text", stream)
    configure_logging("WARNING", "text", stream)
    log = logging.getLogger("ei.test")
    log.info("hidden")
    log.warning("shown")
    assert stream.getvalue().count("shown") == 1
    assert "hidden" not in stream.getvalue()
