"""Pipelined and coalesced HTTP/1.1 requests over a real socket.

The async and sync workers must answer a follow-up request that reaches the
server in the same TCP segment as the previous request, instead of waiting
on the socket until ``header_timeout`` closes the connection (#340).
"""

from __future__ import annotations

import socket
import threading

import pytest

from pounce._types import Receive, Scope, Send
from pounce.testing import TestServer
from tests.conftest import with_lifespan

_TIMEOUT = 3.0


@with_lifespan
async def _app(scope: Scope, receive: Receive, send: Send) -> None:
    size = 0
    while True:
        message = await receive()
        size += len(message.get("body", b""))
        if not message.get("more_body", False):
            break
    payload = f"{scope['path']} {size}".encode()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", str(len(payload)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def _request(method: str, path: str, body: bytes = b"") -> bytes:
    head = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
    if method == "POST":
        head += f"Content-Length: {len(body)}\r\n"
    return (head + "\r\n").encode() + body


def _read_responses(sock: socket.socket, count: int) -> list[bytes]:
    buf = b""
    bodies: list[bytes] = []
    while len(bodies) < count:
        end = buf.find(b"\r\n\r\n")
        if end != -1:
            head = buf[:end].decode("latin-1").lower()
            length = int(head.split("content-length:")[1].split("\r\n")[0])
            if len(buf) >= end + 4 + length:
                bodies.append(buf[end + 4 : end + 4 + length])
                buf = buf[end + 4 + length :]
                continue
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
    return bodies


@pytest.mark.issue(340)
@pytest.mark.parametrize("worker_mode", ["async", "sync"])
def test_pipelined_requests_in_one_segment_are_all_answered(worker_mode: str) -> None:
    stream = _request("GET", "/a") + _request("POST", "/b", b"x" * 100) + _request("GET", "/c")
    with (
        TestServer(_app, worker_mode=worker_mode) as server,
        socket.create_connection((server.host, server.port), timeout=_TIMEOUT) as sock,
    ):
        sock.settimeout(_TIMEOUT)
        sock.sendall(stream)
        assert _read_responses(sock, 3) == [b"/a 0", b"/b 100", b"/c 0"]


@pytest.mark.issue(342)
def test_half_close_right_after_a_streamed_body_still_delivers_it() -> None:
    """A FIN right behind a streamed body is not a disconnect until it is read."""
    entered = threading.Event()
    body = b"x" * 200_000

    @with_lifespan
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        entered.set()
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if not message.get("more_body", False):
                break
        payload = f"{scope['path']} {size}".encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(payload)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": payload})

    with (
        TestServer(app, worker_mode="async") as server,
        socket.create_connection((server.host, server.port), timeout=_TIMEOUT) as sock,
    ):
        sock.settimeout(_TIMEOUT)
        sock.sendall(_request("POST", "/up", body)[: -len(body)])
        assert entered.wait(_TIMEOUT)
        sock.sendall(body)
        sock.shutdown(socket.SHUT_WR)
        assert _read_responses(sock, 1) == [f"/up {len(body)}".encode()]
