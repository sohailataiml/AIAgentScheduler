from __future__ import annotations

import json

import pytest
import structlog

from yuno.core.config import Settings
from yuno.core.logging import configure_logging, get_logger, log_context


@pytest.fixture(autouse=True)
def _reset_structlog() -> None:
    """Undo any configuration a previous test installed."""
    structlog.reset_defaults()


def test_log_line_is_json_with_stable_fields(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(log_level="INFO"))

    with log_context(correlation_id="abc-123", run_id="run-1"):
        get_logger("test").info("node.started", node_key="research")

    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert record["event"] == "node.started"
    assert record["level"] == "info"
    assert record["correlation_id"] == "abc-123"
    assert record["run_id"] == "run-1"
    assert record["service"] == "yuno-api"
    assert record["logger_name"] == "test"
    assert "timestamp" in record


def test_module_level_logger_still_honours_log_format(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Modules build their logger at import time, before configuration runs.

    Binding eagerly there would freeze structlog's default console renderer and
    silently ignore LOG_FORMAT, so `get_logger` must stay lazy.
    """
    module_logger = get_logger("yuno.imported.early")

    configure_logging(Settings(log_level="INFO", log_format="json"))
    module_logger.info("http.request", status=200)

    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert record["event"] == "http.request"
    assert record["logger_name"] == "yuno.imported.early"


def test_console_format_is_not_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(log_level="INFO", log_format="console"))

    get_logger("test").info("node.started")

    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert "node.started" in line
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)


def test_context_is_unbound_after_the_block(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(log_level="INFO"))

    with log_context(run_id="run-1"):
        pass
    get_logger("test").info("after")

    record = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "run_id" not in record


@pytest.mark.parametrize(
    "field",
    ["telegram_bot_token", "authorization", "api_key", "user_password", "webhook_secret"],
)
def test_secret_shaped_fields_are_redacted(field: str, capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(log_level="INFO"))

    get_logger("test").info("runtime.configured", **{field: "leak-me"})

    output = capsys.readouterr().out
    assert "leak-me" not in output
    assert "***redacted***" in output
