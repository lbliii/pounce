"""
Sync ASGI bridge — run ASGI apps from a synchronous context.

For simple request-response (no streaming receive, no streaming send),
collects the response in memory and returns it as a SyncResponse.

An unexpected stream may suspend the live app until its worker attaches
a transport. WebSockets must be handed off before dispatch.

"""

import asyncio
import contextvars
from dataclasses import dataclass
from typing import Any

from pounce import Receive, Send
from pounce._types import ASGIApp
from pounce.asgi.bridge import _sanitize_headers


class NeedsAsyncError(Exception):
    """Raised when the ASGI app requires async (streaming, WebSocket).

    The SyncWorker catches this and hands off the connection to the
    AsyncPool for multiplexed I/O handling.

    """


# Backwards compatibility
NeedsAsync = NeedsAsyncError


@dataclass(slots=True)
class StreamContinuation:
    """A suspended producer and its transport rendezvous on the worker loop."""

    producer: asyncio.Task[None]
    transport: asyncio.Future[tuple[Receive, Send]]
    body_received: bool


@dataclass(slots=True)
class SyncResponse:
    """Complete HTTP response from a sync ASGI invocation.

    Attributes:
        status: HTTP status code.
        headers: Response headers as list of (name, value) byte pairs.
        body: Full response body bytes.
        needs_async: True if the app indicated streaming (more_body=True).

    """

    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes
    needs_async: bool = False
    continuation: StreamContinuation | None = None


def call_asgi_sync(
    app: ASGIApp,
    scope: dict[str, Any],
    body: bytes,
    *,
    runner: asyncio.Runner | None = None,
    preserve_stream: bool = False,
) -> SyncResponse:
    """Run an ASGI app from a sync context.

    For simple request-response (no streaming receive, no streaming send),
    this collects the response in memory and returns it as a SyncResponse.

    If the app sends more_body=True (streaming), sets needs_async=True
    on the response so the caller can hand off. The response may be
    partial (headers + first body chunk).

    Raises NeedsAsyncError immediately for WebSocket scopes (caller must
    hand off before invoking the app).

    Args:
        app: The ASGI application.
        scope: ASGI scope dict.
        body: Full request body (for non-streaming requests).
        runner: Reusable asyncio.Runner owned by the calling worker thread.
            Avoids creating/destroying an event loop per request. When None,
            a temporary Runner is created (slow fallback).
        preserve_stream: With a reusable runner, suspend on the first
            streaming send until the worker attaches the live transport.

    Returns:
        SyncResponse with status, headers, body. If the app indicated
        streaming, needs_async is True and the caller should hand off.

    """
    if scope.get("type") == "websocket":
        raise NeedsAsyncError()

    response_started = False
    status = 200
    headers: list[tuple[bytes, bytes]] = []
    body_parts: list[bytes] = []
    needs_async = False

    preserve_stream = preserve_stream and runner is not None
    body_received = False
    transport: asyncio.Future[tuple[Receive, Send]] | None = None
    continuation: StreamContinuation | None = None
    ready: asyncio.Future[None] | None = None

    async def receive() -> dict[str, Any]:
        nonlocal body_received
        if transport is not None:
            receive_stream, _ = await asyncio.shield(transport)
            return await receive_stream()
        body_received = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal response_started, status, headers, body_parts, needs_async
        nonlocal transport
        msg_type = message["type"]
        if transport is not None:
            _, send_stream = await transport
            await send_stream(message)
            return
        if preserve_stream and (
            (msg_type == "http.response.body" and message.get("more_body"))
            or (msg_type == "http.response.start" and 100 <= message["status"] < 200)
        ):
            # Pause *inside* the first send. Unwinding and replaying the app
            # here would repeat any updates committed before the first byte.
            assert ready is not None
            transport = asyncio.get_running_loop().create_future()
            needs_async = True
            ready.set_result(None)
            _, send_stream = await transport
            if response_started:
                await send_stream(
                    {"type": "http.response.start", "status": status, "headers": headers}
                )
            await send_stream(message)
            return
        if msg_type == "http.response.start":
            status_code = message["status"]
            # 1xx interim responses (e.g. 103 Early Hints, RFC 8297) must write
            # an interim status line *before* the final response — which the
            # buffering sync bridge cannot do. Hand off to the async worker,
            # which emits informational responses via protocol.send_informational,
            # keeping H1 103 behavior consistent across the sync and async paths.
            if 100 <= status_code < 200:
                needs_async = True
                raise NeedsAsyncError()
            response_started = True
            status = status_code
            raw_headers = message.get("headers", [])
            # Defense-in-depth: strip CR/LF and drop empty names, matching the
            # async/H2/H3 bridges. Without this, an app-supplied CRLF header
            # would raise HeaderInjectionError at serialization and abruptly
            # drop the connection instead of returning a sanitized response.
            headers = _sanitize_headers(
                [
                    (
                        h[0] if isinstance(h[0], bytes) else h[0].encode(),
                        h[1] if isinstance(h[1], bytes) else h[1].encode(),
                    )
                    for h in raw_headers
                ]
            )
        elif msg_type == "http.response.body":
            # RFC 9110: HEAD must not carry a message body on the wire.
            if scope.get("method") != "HEAD":
                body_parts.append(message.get("body", b""))
            if message.get("more_body", False):
                needs_async = True
                raise NeedsAsyncError()

    async def run_app() -> None:
        await app(scope, receive, send)

    async def dispatch() -> None:
        nonlocal ready, continuation
        ready = asyncio.get_running_loop().create_future()

        def completed(_: asyncio.Task[None]) -> None:
            if ready is not None and not ready.done():
                ready.set_result(None)

        # Ordinary non-suspending apps finish without a scheduler round trip.
        producer = asyncio.create_task(run_app(), eager_start=True)
        if not producer.done():
            producer.add_done_callback(completed)
            await ready
        if transport is None:
            await producer
        else:
            continuation = StreamContinuation(producer, transport, body_received)

    runner_impl: asyncio.Runner
    if runner is not None:
        runner_impl = runner
        owns_runner = False
    else:
        runner_impl = asyncio.Runner()
        owns_runner = True
    try:
        # A reused Runner otherwise carries ContextVar mutations across requests.
        runner_impl.run(
            dispatch() if preserve_stream else run_app(), context=contextvars.copy_context()
        )
    except NeedsAsyncError:
        if not needs_async:
            raise
    finally:
        if owns_runner:
            runner_impl.close()

    return SyncResponse(
        status=status,
        headers=headers,
        body=b"".join(body_parts),
        needs_async=needs_async,
        continuation=continuation,
    )
