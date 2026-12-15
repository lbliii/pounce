"""An unread TCP stream must not gate another member of the same batch."""

import asyncio
import socket
from http.client import HTTPResponse

import pytest

from pounce._errors import RequestTimeoutError
from pounce._types import Receive, Scope, Send
from pounce.asgi import bridge
from pounce.asgi._fanout import SSEFanout
from pounce.testing import TestServer
from tests.conftest import with_lifespan


def test_unread_socket_times_out_while_peer_keeps_receiving(monkeypatch: pytest.MonkeyPatch):
    shared = b"data: shared\n\n"
    fill = b"data: " + b"x" * 60_000 + b"\n\n"
    ready = b": ready\n\n"
    draining = asyncio.Event()
    timed_out = asyncio.Event()
    both = asyncio.Barrier(2)
    group = None
    original = bridge.drain_with_timeout

    async def observe_drain(writer, timeout):
        draining.set()
        await original(writer, timeout)

    monkeypatch.setattr(bridge, "drain_with_timeout", observe_drain)

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send):
        nonlocal group
        await receive()
        if group is None:
            group = SSEFanout(batch=True)
        with group.bind():
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"text/event-stream"),
                        (b"x-peer", scope["path"].encode()),
                    ],
                }
            )

        async def emit(data: bytes, *, more=True):
            await send({"type": "http.response.body", "body": data, "more_body": more})

        await emit(ready)
        await both.wait()
        await emit(shared)
        if scope["path"] == "/slow":
            try:
                for _ in range(512):
                    await emit(fill)
            except RequestTimeoutError:
                timed_out.set()
            return
        await asyncio.wait_for(draining.wait(), 3)
        await emit(b"data: during\n\n")
        assert not timed_out.is_set()
        await asyncio.wait_for(timed_out.wait(), 3)
        await emit(b"data: after\n\n")
        await emit(b"", more=False)

    with (
        TestServer(app, worker_mode="async", compression=False, write_timeout=0.25) as server,
        socket.socket() as slow,
        socket.create_connection((server.host, server.port), timeout=5) as fast,
    ):
        slow.settimeout(5)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect((server.host, server.port))
        slow.sendall(b"GET /slow HTTP/1.1\r\nHost: app\r\n\r\n")
        fast.sendall(b"GET /fast HTTP/1.1\r\nHost: app\r\n\r\n")
        with HTTPResponse(fast) as response:
            response.begin()
            assert response.status == 200
            assert response.getheader("x-peer") == "/fast"
            assert response.read() == ready + shared + b"data: during\n\ndata: after\n\n"
