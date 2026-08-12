"""Talking to an OpenClaw gateway over HTTP.

Owns sockets, timeouts, and status codes, and nothing else: the wire *format*
lives in `protocol.py` and the turn logic in `adapter.py`. That split is what
lets the protocol be tested against captured fixtures with no network, and the
transport be swapped for the CLI without touching either.

Every transport error becomes one of the four declared runtime errors before it
leaves this module, so the platform never sees an `httpx` type.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import TracebackType
from typing import Any

import httpx

from yuno.core.errors import RuntimeTimeout, RuntimeUnavailable
from yuno.core.logging import get_logger
from yuno.runtimes.openclaw.protocol import raise_for_status

logger = get_logger("yuno.runtime.openclaw")

RESPONSES_PATH = "/v1/responses"
HEALTH_PATH = "/health"
DEFAULT_PORT = 18789


class OpenClawTransport:
    """One HTTP client against one gateway.

    Long-lived on purpose: connection reuse matters when every workflow node is
    a request, and a fresh pool per turn would spend more time in TLS setup than
    in the model.
    """

    def __init__(
        self,
        *,
        base_url: str,
        token: str = "",
        timeout_seconds: int = 120,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout_seconds
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> OpenClawTransport:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    def _headers(self, agent_id: str) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._token:
            # Full operator access on this endpoint by design; scoped by
            # deployment, never by header. See README, "Authentication".
            headers["Authorization"] = f"Bearer {self._token}"
        if agent_id:
            headers["x-openclaw-agent-id"] = agent_id
        return headers

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout, connect=10.0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None

    # --- requests ---------------------------------------------------------

    async def post_response(
        self, body: dict[str, Any], *, agent_id: str, timeout_seconds: float | None = None
    ) -> dict[str, Any]:
        """One non-streaming turn."""
        try:
            response = await self.client().post(
                RESPONSES_PATH,
                json=body,
                headers=self._headers(agent_id),
                timeout=timeout_seconds or self._timeout,
            )
        except httpx.TimeoutException as timeout:
            raise RuntimeTimeout(f"OpenClaw did not answer in time: {timeout}") from timeout
        except httpx.HTTPError as failure:
            raise RuntimeUnavailable(
                f"Could not reach the OpenClaw gateway at {self._base_url}: {failure}"
            ) from failure

        raise_for_status(response.status_code, response.text)
        return _decode(response.text)

    async def stream_response(
        self, body: dict[str, Any], *, agent_id: str, timeout_seconds: float | None = None
    ) -> AsyncIterator[str]:
        """One streaming turn, yielding raw SSE lines.

        Raw lines rather than parsed frames so the parser stays pure and
        fixture-testable; the caller feeds these straight into `parse_sse_lines`.
        """
        headers = {**self._headers(agent_id), "Accept": "text/event-stream"}
        try:
            async with self.client().stream(
                "POST",
                RESPONSES_PATH,
                json=body,
                headers=headers,
                timeout=timeout_seconds or self._timeout,
            ) as response:
                if response.status_code >= 400:
                    # The body has to be pulled before it can be reported on.
                    await response.aread()
                    raise_for_status(response.status_code, response.text)
                async for line in response.aiter_lines():
                    yield line
        except httpx.TimeoutException as timeout:
            raise RuntimeTimeout(
                f"OpenClaw stopped sending before the turn finished: {timeout}"
            ) from timeout
        except httpx.HTTPError as failure:
            raise RuntimeUnavailable(
                f"Could not stream from the OpenClaw gateway at {self._base_url}: {failure}"
            ) from failure

    async def health(self) -> tuple[bool, str]:
        """Probe `GET /health`. Returns `(healthy, detail)` and never raises.

        Deliberately not a turn: the gateway's own docs warn that health-checking
        through a completion endpoint creates a full session every time and
        bloats the session store.
        """
        try:
            response = await self.client().get(HEALTH_PATH, timeout=5.0)
        except httpx.HTTPError as failure:
            return False, f"gateway unreachable at {self._base_url}: {type(failure).__name__}"

        if response.status_code >= 400:
            return False, f"gateway health returned HTTP {response.status_code}"

        try:
            payload = _decode(response.text)
        except Exception:  # noqa: BLE001 - a malformed body is still "not healthy"
            return False, "gateway health returned a body that was not JSON"

        ok = bool(payload.get("ok"))
        status = str(payload.get("status", "unknown"))
        return ok, f"gateway {status}"


def _decode(text: str) -> dict[str, Any]:
    import json

    try:
        payload = json.loads(text or "{}")
    except json.JSONDecodeError as invalid:
        from yuno.core.errors import RuntimeProtocolError

        raise RuntimeProtocolError(
            f"OpenClaw returned a body that was not JSON: {text[:200]}"
        ) from invalid
    return payload if isinstance(payload, dict) else {}


def default_base_url(host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> str:
    return f"http://{host}:{port}"


__all__ = [
    "DEFAULT_PORT",
    "HEALTH_PATH",
    "RESPONSES_PATH",
    "OpenClawTransport",
    "default_base_url",
]
