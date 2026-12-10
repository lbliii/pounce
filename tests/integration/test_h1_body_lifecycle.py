"""HTTP/1.1 body completion versus peer disconnect on the async worker.

Issue #331: finishing a request body that arrived after the headers must not
surface ``http.disconnect`` while the client is still waiting for the reply.

Issue #330: an early response (a redirect that does not consume the body)
must still read that body before the keep-alive cycle, or the follow-up
never reaches the application.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from http.client import HTTPResponse

import pytest

from pounce._types import Receive, Scope, Send
from pounce.testing import TestServer
from tests.conftest import with_lifespan

_TIMEOUT = 3.0
_BODY = b'{"ok":true}'
_EVENT = b"data: token\n\n"


def _headers(method: str, path: str, *, length: int | None = None) -> bytes:
    lines = [f"{method} {path} HTTP/1.1", "Host: localhost", "Connection: keep-alive"]
    if length is not None:
        lines.append(f"Content-Length: {length}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _open(server: TestServer) -> socket.socket:
    client = socket.create_connection((server.host, server.port), timeout=_TIMEOUT)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client.settimeout(_TIMEOUT)
    return client


@pytest.mark.issue(331)
def test_split_post_body_does_not_look_like_a_disconnect() -> None:
    """Headers first, body later: the app can still stream a response."""
    entered = threading.Event()
    spurious = threading.Event()

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        entered.set()
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                spurious.set()
                return
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        assert b"".join(chunks) == _BODY
        try:
            follow_up = await asyncio.wait_for(receive(), 0.05)
        except TimeoutError:
            follow_up = None
        if follow_up is not None and follow_up["type"] == "http.disconnect":
            spurious.set()
            return
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": _EVENT, "more_body": False})

    with TestServer(app, worker_mode="async") as server, _open(server) as client:
        client.sendall(_headers("POST", "/events", length=len(_BODY)))
        assert entered.wait(_TIMEOUT)
        client.sendall(_BODY)
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 200
            assert response.read() == _EVENT
        assert not spurious.is_set()


@pytest.mark.issue(331)
def test_split_post_still_reports_a_real_peer_close() -> None:
    entered = threading.Event()
    streaming = threading.Event()
    disconnect_seen = threading.Event()

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        entered.set()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnect_seen.set()
                return
            if not message.get("more_body", False):
                break
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": _EVENT, "more_body": True})
        streaming.set()
        if (await receive())["type"] == "http.disconnect":
            disconnect_seen.set()

    with TestServer(app, worker_mode="async") as server:
        client = _open(server)
        try:
            client.sendall(_headers("POST", "/events", length=len(_BODY)))
            assert entered.wait(_TIMEOUT)
            client.sendall(_BODY)
            with HTTPResponse(client) as response:
                response.begin()
                assert response.status == 200
                assert response.read(len(_EVENT)) == _EVENT
            assert streaming.wait(_TIMEOUT)
        finally:
            client.close()
        assert disconnect_seen.wait(_TIMEOUT)


@pytest.mark.issue(331)
def test_post_body_arriving_with_headers_still_streams() -> None:
    seen = threading.Event()

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        chunks: list[bytes] = []
        while True:
            message = await receive()
            assert message["type"] == "http.request"
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        assert b"".join(chunks) == _BODY
        seen.set()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain"), (b"content-length", b"2")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    with TestServer(app, worker_mode="async") as server, _open(server) as client:
        client.sendall(_headers("POST", "/events", length=len(_BODY)) + _BODY)
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 200
            assert response.read() == b"ok"
        assert seen.wait(_TIMEOUT)


@pytest.mark.issue(330)
def test_early_redirect_keeps_the_connection_for_the_follow_up() -> None:
    """Respond before the body arrives, then accept the next request."""
    redirect_sent = threading.Event()
    landed = threading.Event()

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path"] == "/go":
            await send(
                {
                    "type": "http.response.start",
                    "status": 307,
                    "headers": [(b"location", b"/land"), (b"content-length", b"0")],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            redirect_sent.set()
            return
        assert scope["path"] == "/land"
        await receive()
        landed.set()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain"), (b"content-length", b"6")],
            }
        )
        await send({"type": "http.response.body", "body": b"landed"})

    with TestServer(app, worker_mode="async") as server, _open(server) as client:
        client.sendall(_headers("POST", "/go", length=4))
        assert redirect_sent.wait(_TIMEOUT)
        client.sendall(b"body")
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 307
            assert response.getheader("Location") == "/land"
            assert response.read() == b""
        client.sendall(_headers("GET", "/land"))
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == 200
            assert response.read() == b"landed"
        assert landed.wait(_TIMEOUT)
