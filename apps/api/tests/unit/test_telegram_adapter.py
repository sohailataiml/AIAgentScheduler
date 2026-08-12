"""The Telegram adapter and its client, against a fake Bot API.

`httpx.MockTransport` is used rather than patching the adapter's methods, so the
request that would go over the wire is the thing under test: the URL, the body,
the envelope handling, and the error translation all execute for real.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from yuno.channels.base import (
    ChannelRejected,
    ChannelUnavailable,
    OutboundMessage,
    WebhookCapable,
)
from yuno.channels.simulated import SimulatedChannelAdapter
from yuno.channels.telegram.adapter import TelegramAdapter
from yuno.channels.telegram.client import TelegramClient
from yuno.channels.telegram.protocol import MAX_MESSAGE_CHARS

TOKEN = "123456789:AAEhBOweik6ad9r-test-token-value"


def build(handler: Any) -> tuple[TelegramAdapter, list[httpx.Request]]:
    """An adapter whose transport records every request it makes."""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = TelegramClient(
        token=TOKEN,
        base_url="https://api.telegram.invalid",
        client=httpx.AsyncClient(transport=httpx.MockTransport(record)),
    )
    return TelegramAdapter(client), seen


def ok(result: Any) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def refused(code: int, description: str, **parameters: Any) -> httpx.Response:
    body: dict[str, Any] = {"ok": False, "error_code": code, "description": description}
    if parameters:
        body["parameters"] = parameters
    return httpx.Response(code, json=body)


def body_of(request: httpx.Request) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(request.content)
    return parsed


class TestSend:
    async def test_sends_one_message_and_returns_its_id(self) -> None:
        adapter, seen = build(lambda _request: ok({"message_id": 501}))

        result = await adapter.send(OutboundMessage(chat_id="99", text="hello"))

        assert result.external_message_id == "501"
        assert result.segments == 1
        assert result.simulated is False
        assert seen[0].url.path.endswith("/sendMessage")
        assert body_of(seen[0])["chat_id"] == "99"

    async def test_escapes_before_sending(self) -> None:
        adapter, seen = build(lambda _request: ok({"message_id": 1}))

        await adapter.send(OutboundMessage(chat_id="1", text="a < b & c"))

        assert body_of(seen[0])["text"] == "a &lt; b &amp; c"

    async def test_splits_a_long_body_into_several_calls(self) -> None:
        adapter, seen = build(lambda _request: ok({"message_id": 1}))

        result = await adapter.send(
            OutboundMessage(chat_id="1", text="x" * (MAX_MESSAGE_CHARS + 100))
        )

        assert result.segments == 2
        assert len(seen) == 2
        assert all(len(body_of(request)["text"]) <= MAX_MESSAGE_CHARS for request in seen)

    async def test_escapes_before_splitting_not_after(self) -> None:
        # The documented ceiling is "after entities parsing". Splitting first
        # can produce a segment that fits as source and overflows once every
        # `&` has become `&amp;`.
        adapter, seen = build(lambda _request: ok({"message_id": 1}))

        await adapter.send(OutboundMessage(chat_id="1", text="&" * (MAX_MESSAGE_CHARS - 10)))

        assert all(len(body_of(request)["text"]) <= MAX_MESSAGE_CHARS for request in seen)

    async def test_only_the_first_segment_quotes_the_original(self) -> None:
        adapter, seen = build(lambda _request: ok({"message_id": 1}))

        await adapter.send(
            OutboundMessage(
                chat_id="1", text="x" * (MAX_MESSAGE_CHARS + 100), reply_to_external_id="7"
            )
        )

        assert "reply_parameters" in body_of(seen[0])
        assert "reply_parameters" not in body_of(seen[1])

    async def test_refuses_an_empty_body_without_calling_telegram(self) -> None:
        adapter, seen = build(lambda _request: ok({"message_id": 1}))

        with pytest.raises(Exception, match="no text to send"):
            await adapter.send(OutboundMessage(chat_id="1", text="   "))

        assert seen == []

    async def test_a_blocked_bot_is_not_retryable(self) -> None:
        adapter, _ = build(lambda _request: refused(403, "Forbidden: bot was blocked by the user"))

        with pytest.raises(ChannelRejected) as raised:
            await adapter.send(OutboundMessage(chat_id="1", text="hi"))

        assert raised.value.retryable is False

    async def test_a_rate_limit_carries_the_provider_hint(self) -> None:
        adapter, _ = build(
            lambda _request: refused(429, "Too Many Requests: retry after 7", retry_after=7)
        )

        with pytest.raises(ChannelUnavailable) as raised:
            await adapter.send(OutboundMessage(chat_id="1", text="hi"))

        assert raised.value.retry_after_seconds == 7.0

    async def test_a_transport_failure_becomes_channel_unavailable(self) -> None:
        def explode(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        adapter, _ = build(explode)

        with pytest.raises(ChannelUnavailable):
            await adapter.send(OutboundMessage(chat_id="1", text="hi"))

    async def test_a_transport_error_message_never_leaks_the_token(self) -> None:
        def explode(request: httpx.Request) -> httpx.Response:
            # httpx puts the full URL - including the token - in its message.
            raise httpx.ConnectError(f"failed connecting to {request.url}")

        adapter, _ = build(explode)

        with pytest.raises(ChannelUnavailable) as raised:
            await adapter.send(OutboundMessage(chat_id="1", text="hi"))

        assert TOKEN not in str(raised.value)
        assert "bot<redacted>" in str(raised.value)

    async def test_a_body_that_is_not_json_is_reported_as_unavailable(self) -> None:
        adapter, _ = build(lambda _request: httpx.Response(200, text="<html>proxy error</html>"))

        with pytest.raises(ChannelUnavailable, match="not JSON"):
            await adapter.send(OutboundMessage(chat_id="1", text="hi"))


class TestHealth:
    async def test_reports_the_bot_identity(self) -> None:
        adapter, seen = build(lambda _request: ok({"id": 4242, "username": "yuno_bot"}))

        health = await adapter.health()

        assert health.healthy is True
        assert health.data["username"] == "yuno_bot"
        assert seen[0].url.path.endswith("/getMe")

    async def test_never_raises_when_the_provider_is_down(self) -> None:
        # A dead bot must not 500 the console or block readiness.
        def explode(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down")

        adapter, _ = build(explode)

        health = await adapter.health()

        assert health.healthy is False
        assert health.detail


class TestWebhook:
    async def test_registers_with_the_secret_token_and_narrowed_updates(self) -> None:
        adapter, seen = build(lambda _request: ok(True))

        await adapter.register_webhook(url="https://y.example/hook/abc", secret_token="s3cret")

        body = body_of(seen[0])
        assert body["secret_token"] == "s3cret"
        assert body["allowed_updates"] == ["message", "edited_message"]

    async def test_masks_the_secret_segment_it_reads_back(self) -> None:
        adapter, _ = build(
            lambda _request: ok(
                {
                    "url": "https://y.example/integrations/telegram/webhook/s3cr3t",
                    "pending_update_count": 3,
                    "last_error_message": "wrong response",
                }
            )
        )

        status = await adapter.webhook_status()

        assert "s3cr3t" not in status.url
        assert status.pending_updates == 3
        assert status.last_error == "wrong response"

    async def test_the_telegram_adapter_declares_the_capability(self) -> None:
        adapter, _ = build(lambda _request: ok(True))

        assert isinstance(adapter, WebhookCapable)

    async def test_the_simulator_does_not(self) -> None:
        # Callers check the capability rather than reaching past the port, so
        # this is what stops a webhook being "registered" with nothing.
        assert not isinstance(SimulatedChannelAdapter(), WebhookCapable)


class TestPolling:
    async def test_passes_the_offset_and_narrowed_updates(self) -> None:
        adapter, seen = build(lambda _request: ok([{"update_id": 11}]))

        updates = await adapter.fetch_updates(offset=10, timeout_seconds=25)

        body = body_of(seen[0])
        assert body["offset"] == 10
        assert body["timeout"] == 25
        assert body["allowed_updates"] == ["message", "edited_message"]
        assert updates == [{"update_id": 11}]

    async def test_omits_a_zero_offset(self) -> None:
        # Telegram treats offset 0 as "confirm nothing", which is what a fresh
        # poller wants; sending it explicitly is harmless but noisy.
        adapter, seen = build(lambda _request: ok([]))

        await adapter.fetch_updates(offset=0, timeout_seconds=1)

        assert "offset" not in body_of(seen[0])


class TestSimulatedAdapter:
    async def test_records_the_send_and_admits_it_was_simulated(self) -> None:
        adapter = SimulatedChannelAdapter()

        result = await adapter.send(OutboundMessage(chat_id="1", text="hello"))

        assert result.simulated is True
        assert adapter.sent[0].text == "hello"

    async def test_still_splits_so_a_length_bug_surfaces_locally(self) -> None:
        adapter = SimulatedChannelAdapter()

        result = await adapter.send(
            OutboundMessage(chat_id="1", text="x" * (MAX_MESSAGE_CHARS + 10))
        )

        assert result.segments == 2

    async def test_refuses_an_empty_body_like_the_real_one(self) -> None:
        adapter = SimulatedChannelAdapter()

        with pytest.raises(Exception, match="no text to send"):
            await adapter.send(OutboundMessage(chat_id="1", text=""))

    async def test_health_says_it_is_simulated(self) -> None:
        # Nobody should conclude from a green console that a bot is connected.
        health = await SimulatedChannelAdapter().health()

        assert health.healthy is True
        assert health.data["simulated"] is True
