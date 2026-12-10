"""HTTP/1.1 keep-alive and SSE disconnect behavior on the async worker."""

import asyncio
import socket
import threading
from http.client import HTTPResponse

import pytest

from pounce._types import Receive, Scope, Send
from pounce.testing import TestServer
from tests.conftest import with_lifespan

_CSS = b"body { margin: 0; }\n"
_FIRST_EVENT = b"data: first\n\n"
_LAST_EVENT = b"data: last\n\n"
_TIMEOUT = 3.0


@pytest.mark.issue(327)
def test_keepalive_css_followed_by_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    finish_css = asyncio.Event()
    feed_data = asyncio.StreamReader.feed_data

    def feed_and_release_css(reader: asyncio.StreamReader, data: bytes) -> None:
        feed_data(reader, data)
        # The client sends the second request after reading the full CSS body.
        # Wake the worker's socket reader before releasing the CSS cleanup.
        if finish_css.is_set() or not css_cleanup_started.is_set():
            return
        finish_css.set()

    css_cleanup_started = threading.Event()
    monkeypatch.setattr(asyncio.StreamReader, "feed_data", feed_and_release_css)

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()
        if scope["path"] == "/style.css":
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"text/css"),
                        (b"content-length", str(len(_CSS)).encode()),
                    ],
                }
            )
            css_cleanup_started.set()
            await send({"type": "http.response.body", "body": _CSS})
            await asyncio.wait_for(finish_css.wait(), _TIMEOUT)
            return

        assert scope["path"] == "/events"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": _FIRST_EVENT, "more_body": True})
        await send({"type": "http.response.body", "body": _LAST_EVENT})

    with (
        TestServer(app, worker_mode="async", keep_alive_timeout=1.0) as server,
        socket.create_connection((server.host, server.port), timeout=_TIMEOUT) as client,
    ):
        client.sendall(b"GET /style.css HTTP/1.1\r\nHost: localhost\r\n\r\n")
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 200
            assert response.getheader("Content-Type") == "text/css"
            assert response.read() == _CSS

        client.sendall(b"GET /events HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 200
            assert response.getheader("Content-Type") == "text/event-stream"
            assert response.read() == _FIRST_EVENT + _LAST_EVENT
        assert client.recv(1) == b""


def test_sse_receives_genuine_client_disconnect() -> None:
    disconnect_seen = threading.Event()

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await receive()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": _FIRST_EVENT, "more_body": True})
        if (await receive())["type"] == "http.disconnect":
            disconnect_seen.set()

    with TestServer(app, worker_mode="async") as server:
        with socket.create_connection((server.host, server.port), timeout=_TIMEOUT) as client:
            client.sendall(b"GET /events HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            with HTTPResponse(client) as response:
                response.begin()
                assert response.status == 200
                assert response.read(len(_FIRST_EVENT)) == _FIRST_EVENT
        assert disconnect_seen.wait(_TIMEOUT)
