"""Real loopback clients on two independent Pounce loops sharing one feed."""

import socket
import threading
from http.client import HTTPResponse

import pytest

from pounce._errors import RequestTimeoutError
from pounce._response_frame import ChunkedSSE
from pounce._types import Receive, Scope, Send
from pounce.asgi import bridge
from pounce.asgi._sse_hub import SSEHub
from pounce.testing import TestServer
from tests.conftest import with_lifespan


@pytest.mark.parametrize(
    ("direct", "framer", "grouped"),
    [
        (False, None, False),
        (True, None, False),
        (True, ChunkedSSE, False),
        (True, ChunkedSSE, True),
    ],
)
def test_cross_thread_feed_survives_stalled_socket(
    monkeypatch: pytest.MonkeyPatch, direct, framer, grouped
):
    # Keep the entire bounded fill sequence so a delayed loop reaches socket
    # backpressure instead of testing history eviction (covered separately).
    fill_limit = 512
    hub = SSEHub(history=2 * fill_limit + 4, framer=framer)
    ready = b": ready\n\n"
    first = b"data: start\n\n"
    during = b"data: during\n\n"
    after = b"data: after\n\n"
    fill = b"data: " + b"x" * 60000 + b"\n\n"
    draining = threading.Event()
    expired = threading.Event()
    drain = bridge.drain_with_timeout

    async def observe(writer, timeout):
        if writer.get_extra_info("peername") == slow.getsockname():
            draining.set()
        await drain(writer, timeout)

    monkeypatch.setattr(bridge, "drain_with_timeout", observe)

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send):
        await receive()

        async def emit(data):
            await send({"type": "http.response.body", "body": data, "more_body": True})

        with hub.subscribe() as reader:
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
            await emit(ready)
            if direct:
                try:
                    await send(
                        {
                            "type": "pounce.sse.forward",
                            "subscription": reader,
                            "authorize": lambda body: body != after,
                        }
                    )
                except RequestTimeoutError:
                    if scope["path"] != "/slow":
                        raise
                    expired.set()
                    return
                await send({"type": "http.response.body", "body": after})
                return
            async for body in reader:
                await emit(body)
                if scope["path"] == "/slow":
                    try:
                        for _ in range(fill_limit):
                            await emit(fill)
                    except RequestTimeoutError:
                        expired.set()
                    return
                if body == after:
                    break
            await send({"type": "http.response.body", "body": b""})

    with (
        TestServer(app, worker_mode="async", write_timeout=0.75) as a,
        TestServer(app, worker_mode="async", write_timeout=0.75) as b,
        socket.socket() as slow,
        socket.create_connection((b.host, b.port), timeout=5) as fast,
    ):
        slow.settimeout(5)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect((a.host, a.port))
        slow.sendall(b"GET /slow HTTP/1.1\r\nHost: app\r\n\r\n")
        fast.sendall(b"GET /fast HTTP/1.1\r\nHost: app\r\n\r\n")
        with HTTPResponse(slow) as blocked, HTTPResponse(fast) as live:
            for response in (blocked, live):
                response.begin()
                assert response.read(len(ready)) == ready
            hub.publish(first)
            assert live.read(len(first)) == first
            if direct:
                # Drive real shared writes until only the unread peer backs up.
                for _ in range(fill_limit):
                    if grouped:
                        hub.publish_many((fill, first))
                        assert live.read(len(fill + first)) == fill + first
                    else:
                        hub.publish(fill)
                        assert live.read(len(fill)) == fill
                    if draining.is_set():
                        break
            assert draining.wait(4)
            if grouped:
                hub.publish_many((first, during))
                assert live.read(len(first + during)) == first + during
            else:
                hub.publish(during)
                assert live.read(len(during)) == during
            assert not expired.is_set()
            assert expired.wait(4)
            hub.publish(after)
            assert live.read() == after
    assert not hub._channels
