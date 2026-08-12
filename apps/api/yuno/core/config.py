"""Application settings.

Configuration comes exclusively from environment variables (and a local `.env`
file during development). Secrets are never defaulted to a real value and are
never echoed back through the API, events, or logs.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from uuid import UUID

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

RuntimeKind = Literal["fake", "openclaw"]
OpenClawTransport = Literal["cli", "http"]
TelegramMode = Literal["webhook", "polling"]

DEFAULT_LOCAL_WORKSPACE_ID = UUID("00000000-0000-0000-0000-000000000001")


class Settings(BaseSettings):
    """Validated process configuration."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Identity ---------------------------------------------------------
    service_name: str = "yuno-api"
    environment: str = "local"

    # --- Infrastructure ---------------------------------------------------
    database_url: str = "postgresql+asyncpg://yuno:yuno@localhost:5432/yuno"
    redis_url: str = "redis://localhost:6379/0"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_statement_timeout_ms: int = 30_000

    # --- HTTP surface -----------------------------------------------------
    web_origin: str = "http://localhost:3000"
    api_public_url: str = "http://localhost:8000"
    local_workspace_id: UUID = DEFAULT_LOCAL_WORKSPACE_ID

    # --- Agent runtime ----------------------------------------------------
    agent_runtime: RuntimeKind = "fake"
    openclaw_transport: OpenClawTransport = "http"
    """Only `http` is implemented; `cli` is refused rather than downgraded."""
    openclaw_command: str = "openclaw"
    openclaw_base_url: str = ""
    openclaw_timeout_seconds: int = 120
    openclaw_gateway_token: str = ""
    """Bearer token for the gateway. Full operator access - scope by deployment."""
    openclaw_stream: bool = True
    """Stream tokens over SSE. Off falls back to one non-streaming request."""

    # --- Telegram ---------------------------------------------------------
    telegram_bot_token: str = ""
    """Bot credential. Empty runs the simulated adapter - the platform stays
    fully demonstrable without a bot, exactly as `AGENT_RUNTIME=fake` does."""
    telegram_webhook_secret: str = ""
    """Sent by Telegram as `X-Telegram-Bot-Api-Secret-Token` and compared in
    constant time. Required before a webhook may be registered."""
    telegram_allowed_chat_ids: str = ""
    """Comma-separated chat ids. Empty means every chat is accepted, which is
    only appropriate locally; the ingress guardrail records either way."""
    telegram_api_base_url: str = "https://api.telegram.org"
    """Overridable so tests and CI can point at a local fake Bot API server."""
    telegram_mode: TelegramMode = "webhook"
    telegram_timeout_seconds: int = 20
    telegram_poll_timeout_seconds: int = 25
    """Long-poll hold time. Telegram returns early when an update arrives."""
    telegram_webhook_path_secret: str = ""
    """Extra secret segment in the webhook URL. Defaults to the webhook secret
    so a single configured value is enough to be safe."""

    # --- Channel delivery -------------------------------------------------
    channel_delivery_lease_seconds: int = 60
    channel_delivery_max_attempts: int = 5
    channel_delivery_batch_size: int = 50

    # --- Observability ----------------------------------------------------
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"
    otel_exporter_otlp_endpoint: str = ""

    # --- Execution limits -------------------------------------------------
    node_lease_seconds: int = 60
    max_turn_output_chars: int = 200_000
    sse_heartbeat_seconds: int = 15
    sse_poll_interval_seconds: float = 1.0

    # --- Durable messaging ------------------------------------------------
    delivery_lease_seconds: int = 30
    delivery_max_attempts: int = 5
    delivery_batch_size: int = 50

    # --- Scheduling -------------------------------------------------------
    schedule_lease_seconds: int = 30
    schedule_lookahead_seconds: int = 60
    schedule_batch_size: int = 100

    # --- Memory -----------------------------------------------------------
    summary_trigger_messages: int = 20
    summary_max_chars: int = 2_000

    @field_validator("log_level")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        allowed = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
        if level not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return level

    @field_validator("database_url")
    @classmethod
    def _require_async_driver(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the async driver: postgresql+asyncpg://...")
        return value

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.web_origin.split(",") if origin.strip()]

    @property
    def telegram_allowed_chat_id_list(self) -> list[int]:
        raw = [chunk.strip() for chunk in self.telegram_allowed_chat_ids.split(",")]
        return [int(chunk) for chunk in raw if chunk]

    @property
    def telegram_enabled(self) -> bool:
        """Whether a real bot is configured.

        False does not disable the channel: it selects the simulated adapter,
        which records every outbound message durably and marks it simulated.
        """
        return bool(self.telegram_bot_token)

    @property
    def telegram_webhook_segment(self) -> str:
        """The unguessable path segment of the webhook URL.

        Falling back to the webhook secret keeps one configured value
        sufficient. Empty means no webhook may be registered at all - an
        unauthenticated public ingress endpoint is not an acceptable default.
        """
        return self.telegram_webhook_path_secret or self.telegram_webhook_secret


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear the settings cache. Used by tests that patch the environment."""
    get_settings.cache_clear()


settings_field_names: frozenset[str] = frozenset(Settings.model_fields)

SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "telegram_bot_token",
        "telegram_webhook_secret",
        "telegram_webhook_path_secret",
        "openclaw_gateway_token",
        "database_url",
        "redis_url",
    }
)
"""Settings that must never be logged or returned verbatim."""


_REDACTED = "***redacted***"


def redacted_settings(settings: Settings) -> dict[str, object]:
    """Return a log-safe snapshot of the configuration."""
    snapshot: dict[str, object] = {}
    for name in Settings.model_fields:
        value = getattr(settings, name)
        snapshot[name] = _REDACTED if name in SECRET_FIELD_NAMES and value else value
    return snapshot


__all__ = [
    "DEFAULT_LOCAL_WORKSPACE_ID",
    "OpenClawTransport",
    "RuntimeKind",
    "Settings",
    "TelegramMode",
    "get_settings",
    "redacted_settings",
    "reset_settings_cache",
]
