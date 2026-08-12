"""Agent configuration value objects.

Personality, runtime settings, tool allowlist, memory policy, schedule, and
guardrail policy are all validated here and stored as JSON snapshots on the
agent. Because a run must be explainable after the agent has been edited, these
snapshots are copied onto the run rather than read live.

Secrets are never stored in a policy: `runtime_config.secret_refs` holds the
*names* of environment variables or secret-manager keys, never their values.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

from yuno.domain.enums import MemoryKind, MemoryScope, MisfirePolicy

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TOOL_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
SECRET_REF_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")

# Tools that can reach the network, the filesystem, or a shell are out of scope
# for V1 and are rejected at configuration time, not merely at call time.
BLOCKED_TOOL_NAMES = frozenset(
    {"shell", "bash", "exec", "python", "eval", "file_write", "fs_write", "delete"}
)

MAX_PERSONA_CHARS = 8_000
MAX_TOOLS = 16
MAX_PROHIBITED_PATTERNS = 32


class StrictModel(BaseModel):
    """Base for every policy value object.

    * `extra="forbid"` - a typo in a policy fails loudly instead of silently
      doing nothing.
    * camelCase aliases - these objects are embedded directly in API payloads,
      so they must speak the same dialect as the rest of the HTTP surface.
    * `populate_by_name` - `model_dump()` stores snake_case JSON in PostgreSQL,
      and `model_validate()` reads it straight back.
    * `validate_assignment` - workflow definitions are edited in place while
      being normalised, and an unvalidated assignment would let an invalid
      value reach the database.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        alias_generator=to_camel,
        populate_by_name=True,
        validate_assignment=True,
    )


Slug = Annotated[str, Field(min_length=2, max_length=64, pattern=SLUG_PATTERN.pattern)]


class RuntimeConfig(StrictModel):
    """Runtime-agnostic execution settings.

    Nothing here is OpenClaw-specific: the adapter maps these onto whatever the
    concrete runtime needs.
    """

    workspace_label: str = Field(
        default="",
        max_length=64,
        description="Optional label for the isolated runtime workspace.",
    )
    timeout_seconds: int = Field(default=120, ge=5, le=900)
    max_output_chars: int = Field(default=100_000, ge=1_000, le=1_000_000)
    max_attempts: int = Field(default=3, ge=1, le=10)
    secret_refs: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Names of secrets the runtime may read. Never the values.",
    )

    @field_validator("secret_refs")
    @classmethod
    def _validate_secret_refs(cls, value: list[str]) -> list[str]:
        for ref in value:
            if not SECRET_REF_PATTERN.match(ref):
                raise ValueError(
                    f"'{ref}' is not a valid secret reference; use UPPER_SNAKE_CASE names, "
                    "never secret values"
                )
        return value


class ToolPolicy(StrictModel):
    """Exact tool allowlist. An empty list means the agent may call no tools."""

    allowed: list[str] = Field(default_factory=list, max_length=MAX_TOOLS)
    max_calls_per_turn: int = Field(default=4, ge=0, le=32)

    @field_validator("allowed")
    @classmethod
    def _validate_tool_names(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        for name in value:
            if not TOOL_NAME_PATTERN.match(name):
                raise ValueError(f"'{name}' is not a valid tool name")
            if name in BLOCKED_TOOL_NAMES:
                raise ValueError(f"tool '{name}' is not permitted in V1")
            if name in seen:
                raise ValueError(f"tool '{name}' is listed twice")
            seen.add(name)
        return value


class MemoryPolicy(StrictModel):
    """How much long-term memory may enter a turn, and what may be written."""

    enabled: bool = True
    scopes: list[MemoryScope] = Field(
        default_factory=lambda: [MemoryScope.AGENT],
        min_length=1,
        max_length=3,
    )
    max_items: int = Field(default=10, ge=0, le=100)
    max_chars: int = Field(default=4_000, ge=0, le=50_000)
    allow_runtime_writes: bool = Field(
        default=True,
        description="Whether memory writes proposed by the runtime may be persisted.",
    )
    writable_kinds: list[MemoryKind] = Field(
        default_factory=lambda: [MemoryKind.FACT, MemoryKind.SUMMARY],
        max_length=len(MemoryKind),
    )
    conversation_window: int = Field(
        default=10,
        ge=0,
        le=100,
        description="Working-memory entries from this conversation to include in a turn.",
    )

    @model_validator(mode="after")
    def _check_consistency(self) -> MemoryPolicy:
        if len(set(self.scopes)) != len(self.scopes):
            raise ValueError("memory scopes must be unique")
        if self.enabled and self.max_items == 0 and self.max_chars == 0:
            raise ValueError("memory is enabled but its budget is zero; disable it instead")
        if self.allow_runtime_writes and not self.writable_kinds:
            raise ValueError("runtime writes are allowed but no writable kinds are configured")
        return self


class GuardrailPolicy(StrictModel):
    """Enforcement that surrounds the runtime. Prompts are defence in depth only."""

    max_input_chars: int = Field(default=8_000, ge=1, le=200_000)
    max_output_chars: int = Field(default=20_000, ge=1, le=500_000)
    prohibited_output_patterns: list[str] = Field(
        default_factory=list, max_length=MAX_PROHIBITED_PATTERNS
    )
    on_prohibited_output: Literal["block", "redact"] = "redact"
    redact_secrets: bool = Field(
        default=True,
        description="Scan egress for common secret shapes (API keys, tokens, private keys).",
    )
    allowed_message_recipients: list[str] = Field(
        default_factory=list,
        max_length=16,
        description="Agent slugs this agent may message. Empty means any active agent.",
    )

    @field_validator("prohibited_output_patterns")
    @classmethod
    def _validate_patterns(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if not pattern.strip():
                raise ValueError("a prohibited output pattern must not be blank")
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"'{pattern}' is not a valid regular expression: {exc}") from exc
        return value

    @field_validator("allowed_message_recipients")
    @classmethod
    def _validate_recipients(cls, value: list[str]) -> list[str]:
        for slug in value:
            if not SLUG_PATTERN.match(slug):
                raise ValueError(f"'{slug}' is not a valid agent slug")
        return value


class PersonaConfig(StrictModel):
    """Identity and model settings for a turn."""

    persona_prompt: str = Field(min_length=1, max_length=MAX_PERSONA_CHARS)
    model: str = Field(default="default", min_length=1, max_length=128)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, ge=1, le=200_000)


class ScheduleConfig(StrictModel):
    """Five-field cron plus an IANA timezone.

    Stored on `agent_schedules`; `next_fire_at` is always computed in UTC. The
    firing loop itself arrives with the scheduler milestone - this type is what
    makes the stored configuration trustworthy in the meantime.
    """

    cron: str = Field(min_length=9, max_length=100)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    input_template: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    misfire_policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE

    @field_validator("cron")
    @classmethod
    def _validate_cron(cls, value: str) -> str:
        from croniter import croniter

        fields = value.split()
        if len(fields) != 5:
            raise ValueError("cron must have exactly five fields: minute hour day month weekday")
        if not croniter.is_valid(value):
            raise ValueError(f"'{value}' is not a valid cron expression")
        return value

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"'{value}' is not a known IANA timezone") from exc
        return value


class NodeOverrides(StrictModel):
    """Workflow-node settings that were in force for one node execution.

    A workflow node may narrow an agent's behaviour without editing the agent,
    so the snapshot has to capture both to stay explainable.
    """

    input_template: str = Field(default="", max_length=4_000)
    on_failure: Literal["fail_run", "continue"] = "fail_run"


class AgentPolicySnapshot(StrictModel):
    """The complete, versioned policy set copied onto a run.

    Frozen at node creation, so a run stays explainable after the agent or the
    workflow draft is edited.
    """

    persona: PersonaConfig
    runtime: RuntimeConfig
    tools: ToolPolicy
    memory: MemoryPolicy
    guardrails: GuardrailPolicy
    node: NodeOverrides | None = Field(
        default=None,
        description="Present when this snapshot belongs to a workflow node execution.",
    )


__all__ = [
    "BLOCKED_TOOL_NAMES",
    "SLUG_PATTERN",
    "AgentPolicySnapshot",
    "GuardrailPolicy",
    "MemoryPolicy",
    "NodeOverrides",
    "PersonaConfig",
    "RuntimeConfig",
    "ScheduleConfig",
    "Slug",
    "StrictModel",
    "ToolPolicy",
]
