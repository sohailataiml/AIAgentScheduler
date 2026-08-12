"""HTTP transport for the Telegram Bot API.

Owns sockets, timeouts, and status codes and nothing else - the wire format
lives in `protocol.py`. The split is the same one the OpenClaw runtime uses, and
it buys the same thing: the protocol can be tested against captured payloads
with no network, and this module can be pointed at a local fake Bot API server
without either side noticing.

The bot token is in the *path* of every Telegram URL, so a logged request URL is
a leaked credential. Every message that can reach a log goes through
`mask_token` first, and the token is never an attribute anything else can read.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

import httpx

from yuno.channels.base import ChannelUnavailable
from yuno.channels.telegram.protocol import mask_token, parse_result
from yuno.core.logging import get_logger

logger = get_logger("yuno.channel.telegram")

DEFAULT_API_BASE_URL = "https://api.telegram.org"


class TelegramClient:
    """One HTTP client against one bot.

    Long-lived: every reply is a request, and building a fresh connection pool
    per message would spend more time in TLS setup than in the API call.
    """

    def __init__(
        self,
        *,
        token: str,
        base_url: str = DEFAULT_API_BASE_URL,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> TelegramClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _client_or_new(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=10.0))
        return self._client

    def _url(self, method: str) -> str:
        return f"{self._base_url}/bot{self._token}/{method}"

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None

    async def call(
        self,
        method: str,
        body: dict[str, Any] | None = None,
        *,
        request_timeout: float | None = None,
    ) -> Any:
        """Invoke one Bot API method and unwrap its envelope.

        The timeout is httpx's, not `asyncio.timeout`'s, because a long poll
        needs a socket read deadline longer than the hold time - cancelling the
        coroutine instead would abandon the connection rather than close it.
        """
        url = self._url(method)
        try:
            response = await self._client_or_new().post(
                url, json=body or {}, timeout=request_timeout or self._timeout
            )
        except httpx.TimeoutException as timed_out:
            raise ChannelUnavailable(
                f"Telegram did not answer {method} in time.",
                reason="timeout",
                details={"method": method},
            ) from timed_out
        except httpx.HTTPError as failure:
            # `mask_token` matters here: httpx puts the full URL in its message.
            raise ChannelUnavailable(
                f"Could not reach Telegram: {mask_token(str(failure))}",
                reason="unreachable",
                details={"method": method},
            ) from failure

        return parse_result(_decode(response), status_code=response.status_code)

    # --- the methods this platform actually uses --------------------------

    async def get_me(self) -> dict[str, Any]:
        """Identify the bot. Also the cheapest proof that a token is valid."""
        result = await self.call("getMe")
        return result if isinstance(result, dict) else {}

    async def send_message(self, body: dict[str, Any]) -> dict[str, Any]:
        result = await self.call("sendMessage", body)
        return result if isinstance(result, dict) else {}

    async def send_chat_action(self, chat_id: str, action: str = "typing") -> bool:
        return bool(await self.call("sendChatAction", {"chat_id": chat_id, "action": action}))

    async def set_webhook(
        self,
        *,
        url: str,
        secret_token: str = "",
        allowed_updates: list[str] | None = None,
        drop_pending_updates: bool = False,
        max_connections: int = 40,
    ) -> bool:
        body: dict[str, Any] = {
            "url": url,
            "max_connections": max_connections,
            "drop_pending_updates": drop_pending_updates,
        }
        if secret_token:
            # Telegram echoes this back in `X-Telegram-Bot-Api-Secret-Token`,
            # which is how the endpoint can tell a real delivery from anyone
            # who guessed the URL.
            body["secret_token"] = secret_token
        if allowed_updates is not None:
            body["allowed_updates"] = allowed_updates
        return bool(await self.call("setWebhook", body))

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
        return bool(
            await self.call("deleteWebhook", {"drop_pending_updates": drop_pending_updates})
        )

    async def get_webhook_info(self) -> dict[str, Any]:
        result = await self.call("getWebhookInfo")
        return result if isinstance(result, dict) else {}

    async def get_updates(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
        timeout_seconds: int = 25,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Long-poll for updates.

        Telegram refuses this while a webhook is registered, so the poller
        deletes the webhook first rather than discovering it one update at a
        time.
        """
        body: dict[str, Any] = {"limit": limit, "timeout": timeout_seconds}
        if offset:
            body["offset"] = offset
        if allowed_updates is not None:
            body["allowed_updates"] = allowed_updates
        # The HTTP timeout must outlast the long-poll hold or every poll ends in
        # a client timeout that looks exactly like an outage.
        result = await self.call("getUpdates", body, request_timeout=timeout_seconds + 10)
        return [item for item in (result or []) if isinstance(item, dict)]


def _decode(response: httpx.Response) -> dict[str, Any]:
    import json

    try:
        payload = json.loads(response.text or "{}")
    except json.JSONDecodeError as invalid:
        raise ChannelUnavailable(
            f"Telegram returned a body that was not JSON (HTTP {response.status_code}).",
            reason="malformed_response",
        ) from invalid
    return payload if isinstance(payload, dict) else {}


__all__ = ["DEFAULT_API_BASE_URL", "TelegramClient"]
