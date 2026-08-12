"""Inbound webhook endpoints.

Mounted at the root rather than under `/api/v1` because the URL is registered
with a third party. Telegram keeps posting to whatever it was given, so a path
that moves with an API version is a path that breaks on the next version.

Three things make this endpoint safe to expose:

1. **An unguessable path segment**, compared in constant time. Without it there
   is nothing to find.
2. **The `X-Telegram-Bot-Api-Secret-Token` header**, which Telegram echoes from
   `setWebhook` and nobody else knows. Also compared in constant time.
3. **The inbound ledger**, which deduplicates on Telegram's own `update_id`, so
   even a caller who has both secrets cannot replay one update into two runs.

It always answers 200. Telegram retries anything else, and retrying is precisely
wrong for the failures that can occur here: a malformed update will be malformed
next time too, and a duplicate has already been handled. The outcome goes in the
body and in the ledger, where an operator can see it.
"""

from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request

from yuno.api.deps import SessionDep, SettingsDep, WorkspaceIdDep
from yuno.channels.base import ChannelError
from yuno.channels.telegram.protocol import CHANNEL, parse_update, update_kind
from yuno.core.logging import get_logger
from yuno.db.repositories.channel import ChannelRepository
from yuno.services.channel_ingress import ChannelIngressService, resolve_allowed_chats
from yuno.services.dispatch import flush

logger = get_logger("yuno.api.integrations")

router = APIRouter(tags=["integrations"])

MAX_UPDATE_BYTES = 512 * 1024
"""Telegram updates are small. Anything larger is not one."""


@router.post(
    "/integrations/telegram/webhook/{path_secret}",
    summary="Telegram webhook",
    description=(
        "Receives Bot API updates. Always answers 200 with what happened, "
        "because every failure this endpoint can produce is one that retrying "
        "cannot fix. Deduplicated on Telegram's `update_id`."
    ),
    # Excluded from the published contract: it is not part of the console's
    # API surface, and generating a typed client for it would only invite
    # someone to call it.
    include_in_schema=False,
)
async def telegram_webhook(
    path_secret: str,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    secret_token: Annotated[str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = None,
) -> dict[str, Any]:
    if not _authorised(settings, path_secret, secret_token):
        # Deliberately indistinguishable from a malformed update, and
        # deliberately not written to the ledger: an endpoint that reports
        # *why* it refused is an oracle for guessing the secret.
        logger.warning("telegram.webhook_unauthorised")
        return {"ok": True, "status": "ignored"}

    raw = await request.body()
    if len(raw) > MAX_UPDATE_BYTES:
        logger.warning("telegram.webhook_oversized", bytes=len(raw))
        return {"ok": True, "status": "rejected", "reason": "payload_too_large"}

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 - a body that is not JSON is not an update
        return {"ok": True, "status": "rejected", "reason": "invalid_json"}

    if not isinstance(payload, dict):
        return {"ok": True, "status": "rejected", "reason": "invalid_update"}

    return await ingest_update(
        payload, session=session, settings=settings, workspace_id=workspace_id
    )


async def ingest_update(
    payload: dict[str, Any],
    *,
    session: Any,
    settings: Any,
    workspace_id: Any,
) -> dict[str, Any]:
    """Normalise, ingest, commit, and flush one update.

    Shared with the long poller so both paths are genuinely the same code -
    including the deduplication, the guardrails, and the ordering of the commit
    against the enqueue.
    """
    try:
        message = parse_update(payload)
    except ChannelError as failure:
        logger.warning("telegram.update_malformed", reason=failure.reason)
        return {"ok": True, "status": "rejected", "reason": failure.reason}

    if message is None:
        # A reaction, a member change, a poll answer. Recording a row for every
        # one of these would bury the messages that matter.
        return {"ok": True, "status": "ignored", "reason": f"unhandled:{update_kind(payload)}"}

    connection = await ChannelRepository(session).get_connection(workspace_id, CHANNEL)
    allowed = resolve_allowed_chats(connection, settings.telegram_allowed_chat_id_list)

    service = ChannelIngressService(session, workspace_id=workspace_id)
    result = await service.ingest(message, allowed_chat_ids=allowed)

    # The queue must never learn about work the database has not committed.
    await session.commit()

    if result.outcome.accepted and result.outcome.run_id is not None:
        # Only for a real run: a `/help` reply is instant and a typing bubble in
        # front of it would be theatre.
        result.effects.signal_typing(message.channel, message.chat_id)
    await flush(result.effects)

    return {
        "ok": True,
        "status": result.outcome.status,
        **({"reason": result.outcome.reason} if result.outcome.reason else {}),
        **({"runId": str(result.outcome.run_id)} if result.outcome.run_id else {}),
    }


def _authorised(settings: Any, path_secret: str, header_token: str | None) -> bool:
    """Both secrets, both compared in constant time.

    `compare_digest` rather than `==` because a plain comparison returns as soon
    as it finds a difference, and the time it takes leaks how much of the secret
    was right.
    """
    expected_path = settings.telegram_webhook_segment
    if not expected_path:
        # No secret configured means no webhook. Refusing everything is the only
        # safe reading: the alternative is an open ingress endpoint.
        return False
    if not hmac.compare_digest(path_secret, expected_path):
        return False

    expected_header = settings.telegram_webhook_secret
    if not expected_header:
        # The path segment was the only configured secret and it matched.
        return True
    return hmac.compare_digest(header_token or "", expected_header)


__all__ = ["MAX_UPDATE_BYTES", "ingest_update", "router"]
