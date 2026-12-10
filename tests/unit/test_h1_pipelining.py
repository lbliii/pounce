"""HTTP/1.1 pipelined and coalesced follow-up requests on the async worker.

A follow-up request can reach h11 in the same socket read as the end of the
previous request: a client that pipelines, or a body read that also pulls in
the next request after an early response (#330, #335, #340). After the cycle
reset the connection loop must ask h11 for buffered events before it reads
the socket again. Otherwise the client waits for a reply, sends nothing, and
the request stalls until ``header_timeout`` drops the connection.

These tests drive ``Worker._handle_connection`` with a scripted
``asyncio.StreamReader`` that delivers byte chunks at exact moments: per read
call, or when the worker writes a response head. Nothing sleeps. A hang shows
up as a bounded wait for responses that never arrive.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from unittest.mock import Mock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.worker import Worker

# Bound for "every response arrived". Far below header_timeout, so a stalled
# connection fails here instead of being closed by the server.
_RESPONSE_WAIT = 2.0
_HEADER_TIMEOUT = 30.0


class ScriptedReader(asyncio.StreamReader):
    """A StreamReader that feeds one scripted chunk per read call.

    When a read finds its buffer empty and a chunk is queued, the chunk is
    fed first, so each queued chunk arrives at a distinct read boundary.
    """

    def __init__(self, chunks: list[bytes] | None = None) -> None:
        super().__init__()
        self.per_read: list[bytes] = list(chunks or [])
        self.reads = 0

    async def read(self, n: int = -1) -> bytes:
        self.reads += 1
        if not self._buffer and self.per_read and not self.at_eof():
            self.feed_data(self.per_read.pop(0))
        return await super().read(n)


@dataclass
class Response:
    status: int
    headers: dict[bytes, bytes]
    body: bytes


@dataclass
class RecordingWriter:
    """Collects written bytes and parses complete HTTP/1.1 responses."""

    on_head: Callable[[int], None] | None = None
    buf: bytearray = field(default_factory=bytearray)
    responses: list[Response] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    heads_seen: int = 0
    closed: bool = False
    transport: None = None

    def get_extra_info(self, name: str, default: object = None) -> object:
        return {"peername": ("127.0.0.1", 50000), "sockname": ("127.0.0.1", 8000)}.get(
            name, default
        )

    def write(self, data: bytes) -> None:
        self.buf += data
        self._parse()

    def writelines(self, data: list[bytes]) -> None:
        for chunk in data:
            self.write(chunk)

    async def drain(self) -> None:
        return None

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True
        self.changed.set()

    async def wait_closed(self) -> None:
        return None

    def can_write_eof(self) -> bool:
        return False

    def _parse(self) -> None:
        while True:
            end = self.buf.find(b"\r\n\r\n")
            if end == -1:
                return
            head = bytes(self.buf[:end]).split(b"\r\n")
            status = int(head[0].split(b" ")[1])
            headers = {}
            for line in head[1:]:
                name, _, value = line.partition(b":")
                headers[name.strip().lower()] = value.strip()
            if status >= 200 and self.heads_seen == len(self.responses):
                self.heads_seen += 1
                if self.on_head is not None:
                    self.on_head(status)
            if status < 200:
                del self.buf[: end + 4]
                continue
            length = int(headers.get(b"content-length", b"0"))
            if len(self.buf) < end + 4 + length:
                return
            body = bytes(self.buf[end + 4 : end + 4 + length])
            del self.buf[: end + 4 + length]
            self.responses.append(Response(status, headers, body))
            self.changed.set()

    async def wait_for(self, count: int, timeout: float = _RESPONSE_WAIT) -> None:
        async def _until() -> None:
            while len(self.responses) < count and not self.closed:
                self.changed.clear()
                await self.changed.wait()

        await asyncio.wait_for(_until(), timeout)


def _request(method: str, path: str, body: bytes = b"", *, close: bool = False) -> bytes:
    lines = [f"{method} {path} HTTP/1.1", "Host: localhost"]
    if method == "POST":
        lines.append(f"Content-Length: {len(body)}")
    if close:
        lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


async def _app(scope: Scope, receive: Receive, send: Send) -> None:
    """Echo method, path, and body length. ``/early`` answers before the body."""
    if scope["type"] != "http":
        return
    path = scope["path"]
    if path.startswith("/early"):
        await send(
            {
                "type": "http.response.start",
                "status": 303,
                "headers": [(b"location", b"/done"), (b"content-length", b"0")],
            }
        )
        await send({"type": "http.response.body", "body": b""})
        return
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return
        size += len(message.get("body", b""))
        if not message.get("more_body", False):
            break
    payload = f"{scope['method']} {path} {size}".encode()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", str(len(payload)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": payload})


async def _serve(
    reader: ScriptedReader,
    writer: RecordingWriter,
    expected: int,
    *,
    app: Callable[..., object] = _app,
) -> list[Response]:
    config = ServerConfig(
        compression=False,
        header_timeout=_HEADER_TIMEOUT,
        keep_alive_timeout=_HEADER_TIMEOUT,
        access_log=False,
    )
    worker = Worker(config, app, Mock())
    task = asyncio.create_task(
        worker._handle_connection(reader, writer, peer_disconnected=asyncio.Event())  # type: ignore[arg-type]
    )
    try:
        await writer.wait_for(expected)
    finally:
        reader.feed_eof()
        await asyncio.wait_for(task, _RESPONSE_WAIT)
    return writer.responses


def _bodies(responses: list[Response]) -> list[bytes]:
    return [r.body for r in responses]


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_two_gets_in_one_write() -> None:
    """Scenario A: two pipelined GETs arrive in a single read."""
    reader = ScriptedReader([_request("GET", "/a") + _request("GET", "/b")])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, 2)
    assert _bodies(responses) == [b"GET /a 0", b"GET /b 0"]


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_post_with_body_and_get_in_one_write() -> None:
    """Scenario B: a complete POST and the next GET share one read."""
    reader = ScriptedReader([_request("POST", "/submit", b"x" * 37) + _request("GET", "/next")])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, 2)
    assert _bodies(responses) == [b"POST /submit 37", b"GET /next 0"]


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_early_303_then_body_coalesced_with_get() -> None:
    """Scenario C: after an early 303, the body tail and the GET arrive together.

    The body drain (#330) reads both. The GET is left buffered in h11 and must
    be served after the cycle reset without another socket read.
    """
    body = b"y" * 64
    reader = ScriptedReader([_request("POST", "/early", b"")[:-4] + b"\r\n\r\n"])
    # Advertise a body the first chunk does not carry.
    reader.per_read = [_request("POST", "/early", body)[: -len(body)]]
    writer = RecordingWriter()

    def inject(_status: int) -> None:
        if writer.heads_seen == 1:
            reader.feed_data(body + _request("GET", "/done"))

    writer.on_head = inject
    responses = await _serve(reader, writer, 2)
    assert [r.status for r in responses] == [303, 200]
    assert responses[1].body == b"GET /done 0"


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_early_303_then_body_then_delayed_get() -> None:
    """Scenario D: the GET arrives on a later read than the body tail."""
    body = b"z" * 64
    head = _request("POST", "/early", body)[: -len(body)]
    reader = ScriptedReader([head])
    writer = RecordingWriter()

    def inject(_status: int) -> None:
        if writer.heads_seen == 1:
            reader.per_read.extend([body, _request("GET", "/done")])

    writer.on_head = inject
    responses = await _serve(reader, writer, 2)
    assert [r.status for r in responses] == [303, 200]
    assert responses[1].body == b"GET /done 0"


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_follow_up_split_mid_header_after_coalesced_tail() -> None:
    """The follow-up's head is split: half buffered with the body, half later."""
    body = b"w" * 16
    follow_up = _request("GET", "/done")
    cut = len(follow_up) // 2
    reader = ScriptedReader([_request("POST", "/early", body)[: -len(body)]])
    writer = RecordingWriter()

    def inject(_status: int) -> None:
        if writer.heads_seen == 1:
            reader.per_read.extend([body + follow_up[:cut], follow_up[cut:]])

    writer.on_head = inject
    responses = await _serve(reader, writer, 2)
    assert [r.status for r in responses] == [303, 200]


@pytest.mark.issue(342)
@pytest.mark.parametrize("count", [3, 10, 50])
@pytest.mark.asyncio
async def test_pipelined_requests_answered_in_order(count: int) -> None:
    """N requests in one write get N responses, in request order."""
    stream = b"".join(
        _request("POST", f"/r{i}", b"b" * i) if i % 2 else _request("GET", f"/r{i}")
        for i in range(count)
    )
    reader = ScriptedReader([stream])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, count)
    expected = [(f"POST /r{i} {i}" if i % 2 else f"GET /r{i} 0").encode() for i in range(count)]
    assert _bodies(responses) == expected


@pytest.mark.asyncio
async def test_pipelined_close_request_ends_connection_after_its_response() -> None:
    """Requests after ``Connection: close`` are not served."""
    stream = _request("GET", "/a") + _request("GET", "/b", close=True) + _request("GET", "/c")
    reader = ScriptedReader([stream])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, 3)
    assert _bodies(responses) == [b"GET /a 0", b"GET /b 0"]
    assert writer.closed


_request_specs = st.lists(
    st.tuples(st.sampled_from(["GET", "POST", "EARLY"]), st.integers(0, 300)),
    min_size=1,
    max_size=8,
)


@pytest.mark.issue(342)
@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(specs=_request_specs, cuts=st.lists(st.integers(1, 4000), max_size=12))
def test_any_split_of_a_request_stream_answers_every_request_in_order(
    specs: list[tuple[str, int]], cuts: list[int]
) -> None:
    """Split a valid request stream anywhere: one response per request, in order."""
    parts: list[bytes] = []
    expected: list[tuple[int, bytes | None]] = []
    for i, (kind, size) in enumerate(specs):
        body = b"p" * size
        if kind == "GET":
            parts.append(_request("GET", f"/g{i}"))
            expected.append((200, f"GET /g{i} 0".encode()))
        elif kind == "POST":
            parts.append(_request("POST", f"/p{i}", body))
            expected.append((200, f"POST /p{i} {size}".encode()))
        else:
            parts.append(_request("POST", f"/early{i}", body))
            expected.append((303, None))
    stream = b"".join(parts)
    offsets = sorted({c % len(stream) for c in cuts} - {0})
    chunks = [stream[a:b] for a, b in zip([0, *offsets], [*offsets, len(stream)], strict=True)]

    async def run() -> list[Response]:
        return await _serve(ScriptedReader(chunks), RecordingWriter(), len(expected))

    responses = asyncio.run(run())
    assert len(responses) == len(expected)
    for response, (status, body) in zip(responses, expected, strict=True):
        assert response.status == status
        if body is not None:
            assert response.body == body
