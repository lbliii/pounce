"""Tests for HTTP/1.1 client disconnect detection.

Covers protocol disconnect signals and streaming ASGI receive behavior.
"""

import asyncio
import contextlib
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from pounce._errors import RequestTimeoutError
from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.lifecycle import ClientDisconnected
from pounce.protocols._base import BodyReceived, RequestReceived
from pounce.protocols.h1 import H1Protocol
from pounce.worker import Worker, _ConnectionProtocol


class TestConnectionProtocol:
    @pytest.mark.asyncio
    async def test_sets_event_on_eof(self):
        reader = asyncio.StreamReader()
        disconnect = asyncio.Event()
        protocol = _ConnectionProtocol(reader, Mock(), disconnect)

        protocol.eof_received()

        assert disconnect.is_set()
        assert await reader.read() == b""

    @pytest.mark.asyncio
    async def test_sets_event_on_connection_error(self):
        reader = asyncio.StreamReader()
        disconnect = asyncio.Event()
        connected = Mock()
        protocol = _ConnectionProtocol(reader, connected, disconnect)
        transport = Mock(spec=asyncio.Transport)
        transport.is_closing.return_value = True
        protocol.connection_made(transport)
        _, writer = connected.call_args.args

        protocol.connection_lost(ConnectionResetError("Connection reset by peer"))

        assert disconnect.is_set()
        with pytest.raises(ConnectionResetError):
            await writer.wait_closed()

    @pytest.mark.asyncio
    async def test_data_remains_available_until_read(self):
        reader = asyncio.StreamReader()
        disconnect = asyncio.Event()
        protocol = _ConnectionProtocol(reader, Mock(), disconnect)
        protocol.data_received(b"pending request data")

        assert not disconnect.is_set()
        assert await reader.read(65536) == b"pending request data"


class TestStreamingDisconnect:
    """Integration: streaming ASGI app is cancelled on client disconnect."""

    @pytest.mark.asyncio
    async def test_streaming_app_cancelled_on_disconnect(self):
        """A streaming ASGI app is cancelled when the client disconnects.

        Simulates the SSE pattern: an ASGI app that monitors receive()
        for http.disconnect while producing events via send().
        """
        from pounce.asgi.bridge import create_disconnect_receive

        app_started = asyncio.Event()
        app_finished = asyncio.Event()
        disconnect_received = asyncio.Event()

        disconnect = asyncio.Event()
        receive = create_disconnect_receive(disconnect)

        async def streaming_app(scope: dict, receive_fn, send_fn) -> None:
            """Simulates an SSE app that monitors for disconnect."""
            app_started.set()

            # Monitor task: wait for http.disconnect
            async def monitor() -> None:
                # First call returns empty body
                await receive_fn()
                # Second call waits for disconnect
                msg = await receive_fn()
                if msg["type"] == "http.disconnect":
                    disconnect_received.set()

            # Producer task: keep "sending" events
            async def produce() -> None:
                while True:
                    await asyncio.sleep(0.01)

            monitor_task = asyncio.create_task(monitor())
            producer_task = asyncio.create_task(produce())

            try:
                _done, pending = await asyncio.wait(
                    {monitor_task, producer_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            finally:
                app_finished.set()

        # Start the app
        app_task = asyncio.create_task(streaming_app({}, receive, None))

        # Wait for app to start
        await asyncio.wait_for(app_started.wait(), timeout=1.0)

        # Simulate client disconnect
        disconnect.set()

        # App should finish promptly
        await asyncio.wait_for(app_finished.wait(), timeout=1.0)
        await asyncio.wait_for(app_task, timeout=1.0)

        assert disconnect_received.is_set()

    @pytest.mark.asyncio
    async def test_non_streaming_app_unaffected(self):
        """A non-streaming app that calls receive() once works normally."""
        from pounce.asgi.bridge import create_disconnect_receive

        disconnect = asyncio.Event()
        receive = create_disconnect_receive(disconnect)

        result = []

        async def simple_app(scope: dict, receive_fn, send_fn) -> None:
            msg = await receive_fn()
            result.append(msg["type"])
            # App returns without checking for disconnect — normal case

        await simple_app({}, receive, None)
        assert result == ["http.request"]
        # Disconnect event not set — that's fine, app exited normally
        assert not disconnect.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "app_exit", ["completed", "cancelled", "cleanup-error", "peer-cleanup-error"]
)
async def test_finished_request_releases_receive_and_disconnect_watcher(
    app_exit: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    waiter_started = asyncio.Event()
    app_at_exit = asyncio.Event()
    app_finished = asyncio.Event()
    watcher_finished = asyncio.Event()
    peer_close_recorded = asyncio.Event()
    waiter: asyncio.Task[dict[str, Any]] | None = None

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal waiter
        assert (await receive())["type"] == "http.request"

        async def wait_for_disconnect() -> dict[str, Any]:
            waiter_started.set()
            return await receive()

        waiter = asyncio.create_task(wait_for_disconnect())
        await waiter_started.wait()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", b"2")],
            }
        )
        await send({"type": "http.response.body", "body": b"OK"})
        app_at_exit.set()
        try:
            if app_exit != "completed":
                await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            if app_exit in ("cleanup-error", "peer-cleanup-error"):
                raise RequestTimeoutError(
                    "ASGI cleanup timed out", code="POUNCE_TIMEOUT_REQUEST_BODY"
                ) from exc
            raise
        finally:
            app_finished.set()

    class PeerDisconnectSignal(asyncio.Event):
        async def wait(self) -> bool:
            try:
                return await super().wait()
            finally:
                watcher_finished.set()

    peer_disconnected = PeerDisconnectSignal()
    proto = H1Protocol()
    request, body = proto.receive_data(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert isinstance(request, RequestReceived)
    assert isinstance(body, BodyReceived)

    def record_event(event: object) -> None:
        if isinstance(event, ClientDisconnected):
            peer_close_recorded.set()

    collector = Mock()
    collector.record.side_effect = record_event
    worker = Worker(ServerConfig(compression=False), app, Mock(), lifecycle_collector=collector)
    writer = Mock(spec=asyncio.StreamWriter)
    writer.drain = AsyncMock()
    writer.is_closing.return_value = False
    writer.transport = None

    connection_request = asyncio.create_task(
        worker._handle_request(
            request,
            proto,
            asyncio.StreamReader(),
            writer,
            ("127.0.0.1", 12345),
            ("127.0.0.1", 8000),
            "127.0.0.1:12345",
            initial_body=[body],
            peer_disconnected=peer_disconnected,
        )
    )
    await asyncio.wait_for(app_at_exit.wait(), timeout=1.0)
    if app_exit == "peer-cleanup-error":
        peer_disconnected.set()
        await asyncio.wait_for(peer_close_recorded.wait(), timeout=1.0)
    if app_exit != "completed":
        connection_request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connection_request
    else:
        await connection_request

    assert app_finished.is_set()
    assert watcher_finished.is_set()
    if app_exit in ("cleanup-error", "peer-cleanup-error"):
        assert "ASGI cleanup timed out" in caplog.text
    assert waiter is not None
    assert (await asyncio.wait_for(waiter, timeout=1.0))["type"] == "http.disconnect"
    assert peer_disconnected.is_set() == (app_exit == "peer-cleanup-error")
