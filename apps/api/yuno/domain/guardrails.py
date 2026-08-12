"""The guardrail pipeline: pure policy evaluation around the runtime.

Guardrails are enforcement, not prompting. A persona that asks an agent not to
leak a key is defence in depth; this module is the part that actually stops it.
Everything here is a pure function over `(content, policy)` so the rules can be
tested exhaustively without a database, a runtime, or a run.

There are five checkpoints, and they exist because each one is the last place a
particular class of problem can still be caught:

* `ingress` - untrusted text entering the platform. Bounded before it is stored,
  so an oversized Telegram message cannot become an oversized row.
* `pre_runtime` - the assembled prompt, after memories and templates have been
  merged in. Retrieval can push a within-limits input over the limit, so the
  total is checked again here rather than trusted from ingress.
* `tool_request` - a tool the runtime asked to call. The allowlist is re-checked
  at call time because a compromised or buggy runtime can ask for a tool it was
  never offered.
* `message_request` - a durable agent-to-agent message. Checked before anything
  is written, so a disallowed recipient never reaches the outbox.
* `egress` - the finished output. Prohibited patterns and secret shapes are
  blocked or redacted here, before the text is persisted, streamed, or
  delivered.

A `GuardrailVerdict` never carries the offending value. It carries the rule, a
count, and a SHA-256 of the content, so an audit trail can prove what happened
without the audit trail itself becoming the leak.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from yuno.domain.enums import GuardrailDecision, GuardrailStage
from yuno.domain.policies import BLOCKED_TOOL_NAMES, GuardrailPolicy, ToolPolicy

REDACTION_PLACEHOLDER = "[redacted]"

# Shapes that are secrets wherever they appear. Deliberately narrow: a pattern
# that fires on ordinary prose would train operators to ignore redactions.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{32,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("bearer_header", re.compile(r"(?i)\bauthorization:\s*bearer\s+\S+")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)"
            r"\s*[:=]\s*[\"']?([A-Za-z0-9_\-/+.]{12,})[\"']?"
        ),
    ),
)


def content_hash(value: str) -> str:
    """SHA-256 of content, so decisions can be correlated without storing it."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class GuardrailVerdict:
    """What a checkpoint decided, and why.

    `content` is the value to use downstream: unchanged when allowed, redacted
    when the policy chose redaction, and empty when blocked.
    """

    stage: GuardrailStage
    decision: GuardrailDecision
    rule: str = ""
    reason: str = ""
    subject: str = ""
    match_count: int = 0
    content: str = ""
    content_hash: str = ""
    details: dict[str, int | str] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return not self.decision.is_denial

    @property
    def modified(self) -> bool:
        return self.decision is GuardrailDecision.REDACT

    @property
    def is_noteworthy(self) -> bool:
        """Whether this verdict deserves a durable decision record.

        Allowing something is the normal case and writing a row for every turn
        would drown the interesting ones.
        """
        return self.decision is not GuardrailDecision.ALLOW


def _allow(stage: GuardrailStage, content: str = "") -> GuardrailVerdict:
    return GuardrailVerdict(stage=stage, decision=GuardrailDecision.ALLOW, content=content)


# --- size ----------------------------------------------------------------


def check_ingress(text: str, policy: GuardrailPolicy) -> GuardrailVerdict:
    """Bound untrusted input before it is stored or rendered into a prompt."""
    return _check_size(GuardrailStage.INGRESS, text, policy.max_input_chars, "max_input_chars")


def check_pre_runtime(prompt: str, policy: GuardrailPolicy) -> GuardrailVerdict:
    """Bound the assembled prompt.

    Retrieved memories and a node input template are added after ingress, so an
    input that passed on its own can still exceed the budget here.
    """
    return _check_size(
        GuardrailStage.PRE_RUNTIME,
        prompt,
        policy.max_input_chars,
        "max_input_chars",
    )


def _check_size(stage: GuardrailStage, text: str, limit: int, rule: str) -> GuardrailVerdict:
    if len(text) <= limit:
        return _allow(stage, text)
    return GuardrailVerdict(
        stage=stage,
        decision=GuardrailDecision.BLOCK,
        rule=rule,
        reason=f"Content is {len(text)} characters; the limit is {limit}.",
        subject="content",
        match_count=1,
        content="",
        content_hash=content_hash(text),
        details={"length": len(text), "limit": limit},
    )


# --- tools ---------------------------------------------------------------


def check_tool_request(tool_name: str, policy: ToolPolicy) -> GuardrailVerdict:
    """Re-check a tool call against the allowlist the turn was granted.

    The runtime was handed a filtered list, but a runtime asking for something
    outside it is exactly the case a guardrail exists for.
    """
    stage = GuardrailStage.TOOL_REQUEST
    if tool_name in BLOCKED_TOOL_NAMES:
        return GuardrailVerdict(
            stage=stage,
            decision=GuardrailDecision.BLOCK,
            rule="blocked_tool",
            reason=f"Tool '{tool_name}' is not permitted on this platform.",
            subject=tool_name,
            match_count=1,
        )
    if tool_name not in policy.allowed:
        return GuardrailVerdict(
            stage=stage,
            decision=GuardrailDecision.BLOCK,
            rule="tool_not_allowed",
            reason=f"Tool '{tool_name}' is not in this agent's allowlist.",
            subject=tool_name,
            match_count=1,
        )
    return _allow(stage, tool_name)


def check_tool_budget(calls_so_far: int, policy: ToolPolicy) -> GuardrailVerdict:
    """Stop a runtime that loops on tool calls from running unbounded."""
    stage = GuardrailStage.TOOL_REQUEST
    if calls_so_far < policy.max_calls_per_turn:
        return _allow(stage)
    return GuardrailVerdict(
        stage=stage,
        decision=GuardrailDecision.BLOCK,
        rule="tool_budget_exhausted",
        reason=(f"This turn already used its {policy.max_calls_per_turn} permitted tool calls."),
        subject="tool_budget",
        match_count=calls_so_far,
        details={"limit": policy.max_calls_per_turn, "used": calls_so_far},
    )


# --- messages ------------------------------------------------------------


def check_message_request(
    recipient_slug: str,
    policy: GuardrailPolicy,
    *,
    sender_slug: str = "",
    recipient_exists: bool = True,
) -> GuardrailVerdict:
    """Validate a durable message before anything is written.

    An empty `allowed_message_recipients` means "any active agent", which is the
    permissive default; naming recipients narrows it.
    """
    stage = GuardrailStage.MESSAGE_REQUEST
    if not recipient_exists:
        return GuardrailVerdict(
            stage=stage,
            decision=GuardrailDecision.BLOCK,
            rule="unknown_recipient",
            reason=f"No active agent has the slug '{recipient_slug}'.",
            subject=recipient_slug,
            match_count=1,
        )
    if sender_slug and recipient_slug == sender_slug:
        return GuardrailVerdict(
            stage=stage,
            decision=GuardrailDecision.BLOCK,
            rule="self_message",
            reason="An agent may not send a durable message to itself.",
            subject=recipient_slug,
            match_count=1,
        )
    allowed = policy.allowed_message_recipients
    if allowed and recipient_slug not in allowed:
        return GuardrailVerdict(
            stage=stage,
            decision=GuardrailDecision.BLOCK,
            rule="recipient_not_allowed",
            reason=f"This agent may not message '{recipient_slug}'.",
            subject=recipient_slug,
            match_count=1,
        )
    return _allow(stage, recipient_slug)


# --- egress --------------------------------------------------------------


def check_egress(text: str, policy: GuardrailPolicy) -> GuardrailVerdict:
    """Screen finished output before it is persisted, streamed, or delivered.

    Secret shapes are always redacted rather than blocked: destroying an
    otherwise useful answer helps nobody, and the secret is gone either way.
    Operator-configured prohibited patterns honour `on_prohibited_output`,
    because "block" is a legitimate choice for content that must never ship.
    """
    stage = GuardrailStage.EGRESS
    original = text
    working = text
    rules: list[str] = []
    matches = 0

    if policy.redact_secrets:
        working, secret_hits, secret_rules = redact_secrets(working)
        matches += secret_hits
        rules.extend(secret_rules)

    prohibited_hits = 0
    for pattern in policy.prohibited_output_patterns:
        compiled = re.compile(pattern)
        found = len(compiled.findall(working))
        if not found:
            continue
        prohibited_hits += found
        rules.append("prohibited_output_pattern")
        if policy.on_prohibited_output == "block":
            return GuardrailVerdict(
                stage=stage,
                decision=GuardrailDecision.BLOCK,
                rule="prohibited_output_pattern",
                reason="The output matched a prohibited pattern and the policy is to block.",
                subject="output",
                match_count=prohibited_hits + matches,
                content="",
                content_hash=content_hash(original),
                details={"matches": prohibited_hits},
            )
        working = compiled.sub(REDACTION_PLACEHOLDER, working)

    matches += prohibited_hits
    if working == original:
        return _allow(stage, original)

    return GuardrailVerdict(
        stage=stage,
        decision=GuardrailDecision.REDACT,
        rule=",".join(dict.fromkeys(rules)),
        reason=f"Redacted {matches} match(es) before the output left the platform.",
        subject="output",
        match_count=matches,
        content=working,
        content_hash=content_hash(original),
        details={"matches": matches},
    )


def redact_secrets(text: str) -> tuple[str, int, list[str]]:
    """Replace secret-shaped substrings. Returns the text, hits, and rule names.

    For `assigned_secret` only the captured value is replaced, so
    `API_KEY=abc...` becomes `API_KEY=[redacted]` and stays readable as a
    finding rather than turning the whole line into noise.
    """
    working = text
    hits = 0
    rules: list[str] = []
    for name, pattern in SECRET_PATTERNS:
        found = list(pattern.finditer(working))
        if not found:
            continue
        hits += len(found)
        rules.append(name)
        if pattern.groups:
            working = pattern.sub(
                lambda match: match.group(0).replace(match.group(1), REDACTION_PLACEHOLDER),
                working,
            )
        else:
            working = pattern.sub(REDACTION_PLACEHOLDER, working)
    return working, hits, rules


def filter_tools(policy: ToolPolicy) -> list[str]:
    """The tool names a turn may actually be offered."""
    return [name for name in policy.allowed if name not in BLOCKED_TOOL_NAMES]


__all__ = [
    "REDACTION_PLACEHOLDER",
    "SECRET_PATTERNS",
    "GuardrailVerdict",
    "check_egress",
    "check_ingress",
    "check_message_request",
    "check_pre_runtime",
    "check_tool_budget",
    "check_tool_request",
    "content_hash",
    "filter_tools",
    "redact_secrets",
]
