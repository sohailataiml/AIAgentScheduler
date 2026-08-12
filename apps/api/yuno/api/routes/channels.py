"""Channel administration endpoints.

The console's view of a channel: what is connected, what answers it, what is
queued, and what failed. Nothing here accepts or returns a credential.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from yuno.api.deps import CorrelationIdDep, SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import (
    channel_connection_to_read,
    channel_output_to_delivery_read,
    channel_update_to_read,
)
from yuno.api.schemas.base import Page
from yuno.api.schemas.channel import (
    ChannelConnectionRead,
    ChannelConnectRequest,
    ChannelDeliveryRead,
    ChannelHealthRead,
    ChannelOutputReplayResult,
    ChannelTestRequest,
    ChannelTestResult,
    ChannelUpdateRead,
    ChannelUpdateRequest,
    WebhookRegistrationResult,
)
from yuno.channels.base import WebhookCapable
from yuno.channels.registry import get_channel_adapter
from yuno.channels.telegram.protocol import BOT_API_VERSION
from yuno.db.repositories.channel import ChannelRepository
from yuno.domain.enums import ChannelKind, ChannelOutputStatus
from yuno.services.channels import ChannelAdminService
from yuno.services.dispatch import SideEffects, flush
from yuno.services.events import notify

router = APIRouter(tags=["channels"])


async def _health_of(settings: SettingsDep, channel: str) -> ChannelHealthRead:
    """Probe the provider. Never raises - a dead bot must not 500 the console."""
    adapter = get_channel_adapter(settings, channel)
    health = await adapter.health()

    webhook_url = ""
    pending = 0
    last_error = ""
    if health.healthy and isinstance(adapter, WebhookCapable):
        try:
            info = await adapter.webhook_status()
            webhook_url, pending, last_error = info.url, info.pending_updates, info.last_error
        except Exception:  # noqa: BLE001 - webhook detail is a nicety, not the check
            pass

    return ChannelHealthRead(
        healthy=health.healthy,
        detail=health.detail,
        simulated=bool(health.data.get("simulated", False)),
        bot_username=str(health.data.get("username", "")),
        api_version=str(health.data.get("apiVersion", BOT_API_VERSION)),
        webhook_url=webhook_url,
        webhook_pending_updates=pending,
        webhook_last_error=last_error,
    )


@router.get(
    "/channels",
    response_model=list[ChannelConnectionRead],
    summary="List connected channels",
)
async def list_channels(
    session: SessionDep, settings: SettingsDep, workspace_id: WorkspaceIdDep
) -> list[ChannelConnectionRead]:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    summaries = await service.summaries()
    return [
        channel_connection_to_read(
            summary, health=await _health_of(settings, summary.connection.channel)
        )
        for summary in summaries
    ]


@router.post(
    "/channels",
    response_model=ChannelConnectionRead,
    status_code=status.HTTP_201_CREATED,
    summary="Connect a channel",
    description=(
        "Creates or reconfigures the workspace's connection. The bot credential "
        "comes from the environment and is never sent here. Assigning an agent "
        "instead of a workflow publishes a single-agent workflow for it, so "
        "there is only ever one execution path."
    ),
)
async def connect_channel(
    payload: ChannelConnectRequest,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
) -> ChannelConnectionRead:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    adapter = get_channel_adapter(settings, payload.channel.value)

    connection = await service.connect(
        channel=payload.channel,
        default_workflow_id=payload.default_workflow_id,
        default_agent_id=payload.default_agent_id,
        allowed_chat_ids=payload.allowed_chat_ids,
        mode=payload.mode,
        adapter=adapter,
        correlation_id=correlation_id,
    )

    if payload.register_webhook:
        await service.register_webhook(connection.id, adapter)

    await session.commit()
    await notify(service.events.pending)

    refreshed = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    summaries = [
        summary
        for summary in await refreshed.summaries()
        if summary.connection.channel == payload.channel.value
    ]
    return channel_connection_to_read(
        summaries[0], health=await _health_of(settings, payload.channel.value)
    )


@router.patch(
    "/channels/{connection_id}",
    response_model=ChannelConnectionRead,
    summary="Enable, disable, or rebind a channel",
)
async def update_channel(
    connection_id: uuid.UUID,
    payload: ChannelUpdateRequest,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
) -> ChannelConnectionRead:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    changes = payload.model_dump(exclude_unset=True)
    connection = await service.update(connection_id, changes, correlation_id=correlation_id)
    await session.commit()
    await notify(service.events.pending)

    refreshed = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    summaries = [
        summary for summary in await refreshed.summaries() if summary.connection.id == connection.id
    ]
    return channel_connection_to_read(
        summaries[0], health=await _health_of(settings, connection.channel)
    )


@router.post(
    "/channels/{connection_id}/webhook",
    response_model=WebhookRegistrationResult,
    summary="Register the provider webhook",
    description=(
        "Points the provider at this deployment. Requires an HTTPS "
        "`API_PUBLIC_URL` and `TELEGRAM_WEBHOOK_SECRET`; both are checked here "
        "rather than left for the provider to reject."
    ),
)
async def register_webhook(
    connection_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    drop_pending: Annotated[bool, Query(alias="dropPending")] = False,
) -> WebhookRegistrationResult:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    connection = await service.get(connection_id)
    adapter = get_channel_adapter(settings, connection.channel)
    registered, detail = await service.register_webhook(
        connection_id, adapter, drop_pending=drop_pending
    )
    await session.commit()
    return WebhookRegistrationResult(
        registered=registered,
        webhook_url=_masked_configured_url(service),
        detail=detail,
    )


@router.delete(
    "/channels/{connection_id}/webhook",
    response_model=WebhookRegistrationResult,
    summary="Remove the provider webhook",
    description="Required before long polling: Telegram refuses getUpdates while a webhook is set.",
)
async def unregister_webhook(
    connection_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
) -> WebhookRegistrationResult:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    connection = await service.get(connection_id)
    adapter = get_channel_adapter(settings, connection.channel)
    removed, detail = await service.unregister_webhook(connection_id, adapter)
    await session.commit()
    return WebhookRegistrationResult(registered=not removed, webhook_url="", detail=detail)


@router.post(
    "/channels/{connection_id}/test",
    response_model=ChannelTestResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a test message",
    description=(
        "Goes through the ordinary delivery worker rather than calling the "
        "provider directly, so a green result means the whole path works."
    ),
)
async def send_test_message(
    connection_id: uuid.UUID,
    payload: ChannelTestRequest,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
) -> ChannelTestResult:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    connection = await service.get(connection_id)
    output = await service.queue_test_message(
        connection, chat_id=payload.chat_id, text=payload.text, correlation_id=correlation_id
    )

    effects = SideEffects()
    effects.enqueue_channel_output(output.id)
    effects.notifications.merge(service.events.pending)

    await session.commit()
    await flush(effects)
    return ChannelTestResult(output_id=output.id, queued=True)


@router.get(
    "/channel-updates",
    response_model=Page[ChannelUpdateRead],
    summary="The inbound update ledger",
    description=(
        "Every update the platform saw, including the ones it refused. This is "
        "what distinguishes 'nothing arrived' from 'it arrived and was rejected'."
    ),
)
async def list_channel_updates(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    channel: Annotated[ChannelKind | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ChannelUpdateRead]:
    updates, total = await ChannelRepository(session).list_updates(
        workspace_id,
        channel=channel.value if channel else None,
        limit=limit,
        offset=offset,
    )
    return Page(
        items=[channel_update_to_read(update) for update in updates],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/channel-outputs",
    response_model=Page[ChannelDeliveryRead],
    summary="The outbound delivery queue",
)
async def list_channel_outputs(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    output_status: Annotated[ChannelOutputStatus | None, Query(alias="status")] = None,
    channel: Annotated[ChannelKind | None, Query()] = None,
    failed_only: Annotated[bool, Query(alias="failedOnly")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ChannelDeliveryRead]:
    statuses: list[str] | None = None
    if failed_only:
        statuses = [ChannelOutputStatus.DEAD_LETTER.value, ChannelOutputStatus.FAILED.value]
    elif output_status is not None:
        statuses = [output_status.value]

    outputs, total = await ChannelRepository(session).list_outputs(
        workspace_id,
        statuses=statuses,
        channel=channel.value if channel else None,
        limit=limit,
        offset=offset,
    )
    return Page(
        items=[channel_output_to_delivery_read(output) for output in outputs],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/channel-outputs/{output_id}/replay",
    response_model=ChannelOutputReplayResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Replay a failed outbound message",
    description=(
        "Returns the message to the queue with a fresh attempt count. "
        "Idempotent: an output that is not in a replayable state answers "
        "`replayed: false` rather than sending twice."
    ),
)
async def replay_channel_output(
    output_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
) -> ChannelOutputReplayResult:
    service = ChannelAdminService(session, workspace_id=workspace_id, settings=settings)
    replayed, effects = await service.replay_output(output_id, correlation_id=correlation_id)
    await session.commit()
    await flush(effects)
    return ChannelOutputReplayResult(output_id=output_id, replayed=replayed)


def _masked_configured_url(service: ChannelAdminService) -> str:
    from yuno.channels.telegram.protocol import mask_webhook_url

    url = service.webhook_url()
    return mask_webhook_url(url) if url else ""


__all__ = ["router"]
