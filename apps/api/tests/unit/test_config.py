from __future__ import annotations

import pytest
from pydantic import ValidationError

from yuno.core.config import Settings, redacted_settings


def test_rejects_sync_database_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://yuno:yuno@localhost:5432/yuno")

    with pytest.raises(ValidationError, match="asyncpg"):
        Settings()


def test_rejects_unknown_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "CHATTY")

    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings()


def test_normalises_log_level_case(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")

    assert Settings().log_level == "DEBUG"


def test_rejects_unknown_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_RUNTIME", "langgraph")

    with pytest.raises(ValidationError):
        Settings()


def test_cors_origins_split_on_comma(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_ORIGIN", "http://localhost:3000, https://yuno.example ")

    assert Settings().cors_origins == ["http://localhost:3000", "https://yuno.example"]


def test_allowed_chat_ids_parse_to_ints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "12, -400 ,")

    assert Settings().telegram_allowed_chat_id_list == [12, -400]


def test_telegram_disabled_without_token() -> None:
    assert Settings().telegram_enabled is False


def test_redacted_settings_hide_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:super-secret")

    snapshot = redacted_settings(Settings())

    assert snapshot["telegram_bot_token"] == "***redacted***"
    assert snapshot["database_url"] == "***redacted***"
    assert "super-secret" not in repr(snapshot)


def test_empty_secret_is_not_redacted_to_a_fake_value() -> None:
    snapshot = redacted_settings(Settings())

    assert snapshot["telegram_bot_token"] == ""
