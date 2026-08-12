"""Telegram Bot API wire translation. Pure functions, no sockets.

Pinned to **Bot API 10.2** (14 July 2026). Everything here follows the published
contract rather than folklore:

* an `Update` carries *at most one* optional member, so normalisation is a
  search for which one is present rather than a merge;
* `sendMessage.text` is 1-4096 characters "after entities parsing", so splitting
  happens on the escaped text, not the source;
* a failure is `{"ok": false, "error_code": N, "description": "...",
  "parameters": {"retry_after": N}}` - `retry_after` lives inside `parameters`,
  not at the top level and not in a header;
* `reply_parameters` supersedes `reply_to_message_id`, and `link_preview_options`
  supersedes `disable_web_page_preview`. Both new forms are used.

Keeping this module free of I/O is what lets the whole contract be tested
against captured payloads, including the failure shapes that are awkward to
provoke against a live bot.
"""

from __future__ import annotations

import re
from typing import Any

from yuno.channels.base import (
    Attachment,
    ChannelError,
    ChannelRejected,
    ChannelUnavailable,
    InboundMessage,
)

BOT_API_VERSION = "10.2"
CHANNEL = "telegram"

MAX_MESSAGE_CHARS = 4096
"""`sendMessage.text` is documented as 1-4096 characters after parsing."""

# The members of `Update` this platform acts on. Telegram sends many more; the
# rest are recorded as seen and ignored rather than treated as an error, because
# a bot added to a group legitimately receives events it has no opinion about.
HANDLED_UPDATE_KINDS = ("message", "edited_message", "channel_post", "edited_channel_post")

_COMMAND_PATTERN = re.compile(r"^/([A-Za-z0-9_]{1,32})(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?$", re.S)

# Every character MarkdownV2 treats as markup. HTML is the parse mode actually
# used for outbound text; this list exists for the one place a caller may want
# to quote user content back into a MarkdownV2 message.
_MARKDOWN_V2_SPECIALS = r"_*[]()~`>#+-=|{}.!"

_HTML_ESCAPES = (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"))

# Descriptions Telegram returns for a chat that cannot receive messages. These
# are permanent: the bot was blocked, kicked, or the chat is gone. Retrying
# re-reads the same refusal, so they are dead-lettered immediately.
_PERMANENT_MARKERS = (
    "bot was blocked by the user",
    "user is deactivated",
    "chat not found",
    "bot was kicked",
    "have no rights to send a message",
    "not enough rights",
    "message is too long",
    "peer_id_invalid",
)


def escape_html(text: str) -> str:
    """Escape the three characters Telegram's HTML parse mode reserves.

    Order matters: `&` first, or the escapes introduced afterwards get escaped
    again and the user sees `&amp;lt;`.
    """
    result = text
    for char, replacement in _HTML_ESCAPES:
        result = result.replace(char, replacement)
    return result


def escape_markdown_v2(text: str) -> str:
    """Escape every character MarkdownV2 reserves."""
    return "".join("\\" + char if char in _MARKDOWN_V2_SPECIALS else char for char in text)


def split_message(text: str, *, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Split a body into pieces Telegram will accept.

    Breaks on a paragraph, then a line, then a space, and only cuts mid-word
    when a single run of characters genuinely exceeds the limit. An empty body
    yields nothing at all rather than a blank message, because `sendMessage`
    rejects empty text and a silent failure is worse than no message.
    """
    if limit < 1:
        raise ValueError("limit must be positive")

    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped) <= limit:
        return [stripped]

    segments: list[str] = []
    remaining = stripped
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = _last_break(window)
        # No break at all inside the window: a very long unbroken run, so cut it.
        segment = window[:cut].rstrip() if cut > 0 else window
        segments.append(segment)
        remaining = remaining[len(segment) :].lstrip()

    if remaining:
        segments.append(remaining)
    return segments


def _last_break(window: str) -> int:
    for separator in ("\n\n", "\n", " "):
        index = window.rfind(separator)
        # Refuse a break so early that the message becomes mostly padding.
        if index > len(window) // 4:
            return index
    return 0


# --- inbound --------------------------------------------------------------


def update_kind(update: dict[str, Any]) -> str:
    """Which member of the update is populated.

    Telegram guarantees at most one, so the first match is the answer.
    """
    for key, value in update.items():
        if key != "update_id" and isinstance(value, dict | list):
            return key
    return "unknown"


def parse_update(update: dict[str, Any]) -> InboundMessage | None:
    """Normalise one Telegram update, or None when it is not a message.

    Returning None is the ordinary case for a bot in a group - reactions, member
    changes, and polls all arrive here - and the caller records it as ignored.

    The caller is responsible for having established that this is a JSON object;
    every field inside it is still treated as untrusted.
    """
    raw_id = update.get("update_id")
    # `bool` is an `int` in Python, and `update_id: true` would otherwise become
    # update id 1 and collide with a real one in the ledger.
    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
        # Without an update id there is no deduplication key, and accepting a
        # message that cannot be deduplicated is how a retry becomes a second run.
        raise ChannelRejected(
            "Telegram update has no integer update_id.", reason="malformed_update"
        )

    kind = ""
    message: dict[str, Any] | None = None
    for candidate in HANDLED_UPDATE_KINDS:
        value = update.get(candidate)
        if isinstance(value, dict):
            kind = candidate
            message = value
            break

    if message is None:
        return None

    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    chat_id = str(chat.get("id", "")) if chat else ""
    if not chat_id:
        raise ChannelRejected("Telegram message has no chat id.", reason="malformed_update")

    text = _message_text(message)
    command, arguments = parse_command(text)
    attachments = tuple(extract_attachments(message))

    return InboundMessage(
        channel=CHANNEL,
        update_id=raw_id,
        chat_id=chat_id,
        text=text,
        kind=kind,
        external_message_id=str(message.get("message_id", "")),
        sender=_sender_name(message),
        sender_id=str(_sender_field(message, "id")),
        command=command,
        arguments=arguments,
        edited=kind.startswith("edited_"),
        attachments=attachments,
        received_at_unix=int(message.get("date", 0) or 0),
    )


def _message_text(message: dict[str, Any]) -> str:
    """The text of a message, wherever the provider put it.

    A photo or document carries its text in `caption`, and treating that as
    empty is how "here is the file, please summarise it" becomes an empty turn.
    """
    for key in ("text", "caption"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _sender_field(message: dict[str, Any], field: str) -> Any:
    sender = message.get("from")
    if isinstance(sender, dict):
        return sender.get(field, "")
    return ""


def _sender_name(message: dict[str, Any]) -> str:
    """A human label for the sender. Username first, then a display name.

    Never a phone number and never an email: this ends up in a durable ledger
    an operator reads, and it only has to be enough to follow a conversation.
    """
    username = _sender_field(message, "username")
    if isinstance(username, str) and username:
        return f"@{username}"
    parts = [
        str(_sender_field(message, "first_name") or ""),
        str(_sender_field(message, "last_name") or ""),
    ]
    name = " ".join(part for part in parts if part).strip()
    if name:
        return name
    # A channel post has no `from` at all; it is attributed to the chat.
    chat = message.get("chat")
    if isinstance(chat, dict):
        return str(chat.get("title", "") or "")
    return ""


def parse_command(text: str) -> tuple[str, str]:
    """Split a leading `/command@bot arguments` into `(command, arguments)`.

    The `@botname` suffix is how Telegram addresses one bot in a group where
    several are present. Stripping it means `/run@yuno_bot x` and `/run x`
    behave identically, which is what a user expects.
    """
    candidate = text.strip()
    if not candidate.startswith("/"):
        return "", ""
    match = _COMMAND_PATTERN.match(candidate)
    if match is None:
        return "", ""
    command = match.group(1).lower()
    arguments = (match.group(3) or "").strip()
    return command, arguments


def extract_attachments(message: dict[str, Any]) -> list[Attachment]:
    """Describe attached media without downloading any of it."""
    found: list[Attachment] = []

    document = message.get("document")
    if isinstance(document, dict):
        found.append(
            Attachment(
                kind="document",
                file_id=str(document.get("file_id", "")),
                file_name=str(document.get("file_name", "")),
                size_bytes=int(document.get("file_size", 0) or 0),
                mime_type=str(document.get("mime_type", "")),
            )
        )

    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        # Telegram sends one entry per resolution; the last is the largest.
        largest = photos[-1] if isinstance(photos[-1], dict) else {}
        found.append(
            Attachment(
                kind="photo",
                file_id=str(largest.get("file_id", "")),
                size_bytes=int(largest.get("file_size", 0) or 0),
                mime_type="image/jpeg",
            )
        )

    for key in ("voice", "audio", "video", "video_note", "animation", "sticker"):
        media = message.get(key)
        if isinstance(media, dict):
            found.append(
                Attachment(
                    kind=key,
                    file_id=str(media.get("file_id", "")),
                    file_name=str(media.get("file_name", "")),
                    size_bytes=int(media.get("file_size", 0) or 0),
                    mime_type=str(media.get("mime_type", "")),
                )
            )

    if isinstance(message.get("location"), dict):
        found.append(Attachment(kind="location"))
    if isinstance(message.get("contact"), dict):
        found.append(Attachment(kind="contact"))
    return found


# --- outbound -------------------------------------------------------------


def build_send_message(
    *,
    chat_id: str,
    text: str,
    reply_to_external_id: str = "",
    parse_mode: str = "HTML",
    disable_notification: bool = False,
) -> dict[str, Any]:
    """The `sendMessage` body for one already-split segment."""
    body: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        # The modern replacement for `disable_web_page_preview`. An agent answer
        # that happens to contain a URL should not sprout a preview card.
        "link_preview_options": {"is_disabled": True},
    }
    if disable_notification:
        body["disable_notification"] = True
    if reply_to_external_id:
        # The modern replacement for `reply_to_message_id`.
        body["reply_parameters"] = {
            "message_id": int(reply_to_external_id),
            # The original may have been deleted by the time the agent answers;
            # the reply should still arrive rather than failing as a unit.
            "allow_sending_without_reply": True,
        }
    return body


def parse_result(payload: dict[str, Any], *, status_code: int = 200) -> Any:
    """Unwrap a Bot API envelope, or raise the right `ChannelError`.

    Telegram answers a refused request with HTTP 400 *and* `ok: false`, so the
    envelope is the authority and the status code only breaks ties.
    """
    if not isinstance(payload, dict):
        raise ChannelUnavailable(
            f"Telegram returned a body that was not a JSON object (HTTP {status_code}).",
            reason="malformed_response",
        )

    if payload.get("ok") is True:
        return payload.get("result")

    description = str(payload.get("description", "")) or f"HTTP {status_code}"
    error_code = int(payload.get("error_code", status_code) or status_code)
    parameters = payload.get("parameters")
    retry_after: float | None = None
    if isinstance(parameters, dict) and isinstance(parameters.get("retry_after"), int | float):
        retry_after = float(parameters["retry_after"])

    raise classify_error(error_code, description, retry_after)


def classify_error(
    error_code: int, description: str, retry_after: float | None = None
) -> ChannelError:
    """Map a Bot API failure onto the port's two failure modes.

    The split is "will trying again produce a different answer". A rate limit
    and a 5xx will; a blocked bot and a malformed request will not, and retrying
    those five times only delays the dead letter an operator needs to see.
    """
    lowered = description.lower()

    if error_code == 429:
        return ChannelUnavailable(
            f"Telegram rate limited this bot: {description}",
            reason="rate_limited",
            retry_after_seconds=retry_after,
            details={"errorCode": error_code},
        )
    if error_code in (401, 403) and "bot token" in lowered:
        # An invalid token is a configuration fault, not a transient one.
        return ChannelRejected(
            "Telegram rejected the bot token.",
            reason="unauthorized",
            details={"errorCode": error_code},
        )
    if error_code >= 500:
        return ChannelUnavailable(
            f"Telegram is unavailable: {description}",
            reason="provider_error",
            retry_after_seconds=retry_after,
            details={"errorCode": error_code},
        )
    if any(marker in lowered for marker in _PERMANENT_MARKERS):
        return ChannelRejected(
            f"Telegram refused this chat: {description}",
            reason="chat_unreachable",
            details={"errorCode": error_code},
        )
    if error_code in (400, 403, 404):
        return ChannelRejected(
            f"Telegram refused the request: {description}",
            reason="bad_request",
            details={"errorCode": error_code},
        )
    return ChannelUnavailable(
        f"Telegram returned an unexpected error: {description}",
        reason="unknown",
        retry_after_seconds=retry_after,
        details={"errorCode": error_code},
    )


def mask_token(url: str) -> str:
    """Remove a bot token from a URL before it can reach a log or an API reply.

    Telegram puts the credential in the path, so the obvious things - logging a
    request URL, storing a webhook URL - leak it unless this is applied first.
    """
    return re.sub(r"/bot\d{6,}:[A-Za-z0-9_-]+", "/bot<redacted>", url)


def mask_webhook_url(url: str) -> str:
    """Mask the secret path segment of a webhook URL.

    The URL is shown in the console so an operator can confirm the host and
    path are right; the segment that makes it unguessable is not part of that.
    """
    masked = mask_token(url)
    return re.sub(r"(/webhook/)[^/?#]+", r"\1<redacted>", masked)


__all__ = [
    "BOT_API_VERSION",
    "CHANNEL",
    "HANDLED_UPDATE_KINDS",
    "MAX_MESSAGE_CHARS",
    "build_send_message",
    "classify_error",
    "escape_html",
    "escape_markdown_v2",
    "extract_attachments",
    "mask_token",
    "mask_webhook_url",
    "parse_command",
    "parse_result",
    "parse_update",
    "split_message",
    "update_kind",
]
