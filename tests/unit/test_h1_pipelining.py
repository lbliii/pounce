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
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from unittest.mock import Mock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.worker import (
    _EARLY_RESPONSE_DRAIN_LIMIT,
    _H1_BODY_QUEUE_MAXSIZE,
    _READ_SIZE,
    Worker,
)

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
        self.bytes_delivered = 0
        self.max_concurrent_reads = 0
        self._active_reads = 0

    async def read(self, n: int = -1) -> bytes:
        self._active_reads += 1
        if self._active_reads > self.max_concurrent_reads:
            self.max_concurrent_reads = self._active_reads
        self.reads += 1
        try:
            if not self._buffer and self.per_read and not self.at_eof():
                self.feed_data(self.per_read.pop(0))
            data = await super().read(n)
            self.bytes_delivered += len(data)
            return data
        finally:
            self._active_reads -= 1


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


def _config() -> ServerConfig:
    return ServerConfig(
        compression=False,
        header_timeout=_HEADER_TIMEOUT,
        keep_alive_timeout=_HEADER_TIMEOUT,
        request_timeout=_HEADER_TIMEOUT,
        access_log=False,
    )


async def _until_stable_reads(reader: ScriptedReader) -> int:
    """Yield until the owner stops issuing reads.

    A full body queue blocks the owner inside Queue.put. Further sleep(0)
    turns do not increase ``reads``.
    """
    last = -1
    stable = 0
    for _ in range(500):
        await asyncio.sleep(0)
        if reader.reads == last and reader.reads > 1:
            stable += 1
            if stable >= 30:
                return reader.reads
        else:
            last = reader.reads
            stable = 0
    raise AssertionError(f"owner kept reading or never filled the queue (reads={reader.reads})")


@pytest.mark.asyncio
async def test_early_response_above_drain_limit_closes_without_the_follow_up() -> None:
    """An unread body larger than the drain cap closes before the next request.

    The app answers /early without reading. The body is delivered in chunks
    after the head, so EndOfMessage has not arrived when the response starts.
    The response carries Connection: close and the pipelined GET is not served.
    """
    size = 1024 * 1024
    chunk = b"B" * 16384
    head = _request("POST", "/early", b"B" * size)[:-size]
    reader = ScriptedReader([head, *([chunk] * (size // len(chunk))), _request("GET", "/after")])
    writer = RecordingWriter()
    worker = Worker(_config(), _app, Mock())
    task = asyncio.create_task(
        worker._handle_connection(reader, writer, peer_disconnected=asyncio.Event())  # type: ignore[arg-type]
    )
    try:
        await writer.wait_for(1)
        await asyncio.wait_for(task, _RESPONSE_WAIT)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert task.done()
    assert task.exception() is None
    assert writer.closed
    assert len(writer.responses) == 1
    assert writer.responses[0].status == 303
    assert b"close" in writer.responses[0].headers[b"connection"]
    # The response is decided on the first yield. At most one body read can
    # already be in flight; the rest of the upload must not be pulled in.
    assert reader.bytes_delivered <= len(head) + _READ_SIZE
    assert reader.reads <= 1 + _H1_BODY_QUEUE_MAXSIZE + 1
    assert reader.max_concurrent_reads == 1


@pytest.mark.asyncio
async def test_slow_app_stops_the_owner_at_the_body_queue_bound() -> None:
    """The owner reads at most the queue depth plus one chunk ahead of the app."""
    started = asyncio.Event()
    release = asyncio.Event()
    chunk = b"C" * 1024
    count = 20
    head = _request("POST", "/upload", chunk * count)[: -len(chunk) * count]

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        started.set()
        await release.wait()
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if not message.get("more_body", False):
                break
        payload = str(size).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(payload)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": payload})

    reader = ScriptedReader([head, *([chunk] * count)])
    writer = RecordingWriter()
    worker = Worker(_config(), app, Mock())
    task = asyncio.create_task(
        worker._handle_connection(reader, writer, peer_disconnected=asyncio.Event())  # type: ignore[arg-type]
    )
    try:
        await asyncio.wait_for(started.wait(), _RESPONSE_WAIT)
        reads = await _until_stable_reads(reader)
        assert reads - 1 == _H1_BODY_QUEUE_MAXSIZE + 1
        assert reader.max_concurrent_reads == 1
        assert reader.bytes_delivered <= len(head) + (_H1_BODY_QUEUE_MAXSIZE + 1) * len(chunk)
        release.set()
        await writer.wait_for(1)
        assert writer.responses[0].body == str(count * len(chunk)).encode()
    finally:
        release.set()
        reader.feed_eof()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_split_body_has_a_single_reader() -> None:
    """The app consumes body events; only the owner awaits reader.read."""
    body = b"split-body"
    head = _request("POST", "/p", body)[: -len(body)]
    reader = ScriptedReader([head, body])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, 1)
    assert responses[0].body == b"POST /p 10"
    assert reader.max_concurrent_reads == 1


@pytest.mark.asyncio
async def test_eof_while_streaming_after_the_body_is_disconnect() -> None:
    """A real EOF after a finished body is http.disconnect, including mid-response."""
    seen: list[str] = []
    streaming = asyncio.Event()
    body = b"done"

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if not message.get("more_body", False):
                break
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": b"data: hi\n\n", "more_body": True})
        streaming.set()
        message = await receive()
        seen.append(message["type"])

    reader = ScriptedReader([_request("POST", "/events", body)])
    writer = RecordingWriter()
    peer = asyncio.Event()
    worker = Worker(_config(), app, Mock())
    task = asyncio.create_task(
        worker._handle_connection(reader, writer, peer_disconnected=peer)  # type: ignore[arg-type]
    )
    try:
        await asyncio.wait_for(streaming.wait(), _RESPONSE_WAIT)
        await asyncio.sleep(0)
        reader.feed_eof()
        peer.set()
        for _ in range(50):
            if seen:
                break
            await asyncio.sleep(0)
        assert seen == ["http.disconnect"]
    finally:
        if not task.done():
            await asyncio.wait_for(task, _RESPONSE_WAIT)


@pytest.mark.asyncio
async def test_finished_body_without_eof_is_not_disconnect() -> None:
    """Completing the request body must not deliver http.disconnect (#331)."""
    body = b"quiet"

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise AssertionError("disconnect before the response")
            if not message.get("more_body", False):
                break
        pending = asyncio.create_task(receive())
        for _ in range(30):
            await asyncio.sleep(0)
            if pending.done():
                break
        assert not pending.done()
        pending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pending
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", b"2")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    reader = ScriptedReader([_request("POST", "/quiet", body)])
    writer = RecordingWriter()
    responses = await _serve(reader, writer, 1, app=app)
    assert responses[0].body == b"ok"


_oversized_prelude = st.lists(
    st.tuples(st.sampled_from(["GET", "POST", "EARLY"]), st.integers(0, 200)),
    max_size=4,
)


@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    prelude=_oversized_prelude,
    cuts=st.lists(st.integers(1, 8000), max_size=6),
    followups=st.integers(1, 3),
)
def test_oversized_early_response_stops_later_pipelined_requests(
    prelude: list[tuple[str, int]], cuts: list[int], followups: int
) -> None:
    """A random stream that ends with an oversized unread body is not keep-alive.

    Requests before that body are answered. Requests scripted after it are on
    the wire and must not be served. The oversized body is its own head chunk
    so the response starts before EndOfMessage.
    """
    parts: list[bytes] = []
    expected: list[tuple[int, bytes | None]] = []
    for i, (kind, size) in enumerate(prelude):
        chunk_body = b"p" * size
        if kind == "GET":
            parts.append(_request("GET", f"/g{i}"))
            expected.append((200, f"GET /g{i} 0".encode()))
        elif kind == "POST":
            parts.append(_request("POST", f"/p{i}", chunk_body))
            expected.append((200, f"POST /p{i} {size}".encode()))
        else:
            parts.append(_request("POST", f"/early{i}", chunk_body))
            expected.append((303, None))
    prelude_bytes = b"".join(parts)
    big = b"Q" * (_EARLY_RESPONSE_DRAIN_LIMIT + 1)
    head = _request("POST", "/early-big", big)[: -len(big)]
    expected.append((303, None))
    follow = b"".join(_request("GET", f"/later{i}") for i in range(followups))
    body_chunks = [big[i : i + 4096] for i in range(0, len(big), 4096)]
    stream_parts = [part for part in (prelude_bytes, head, *body_chunks, follow) if part]
    # Split only the prelude. The oversized head stays a chunk of its own so
    # the body cannot be parsed before the early response.
    if prelude_bytes:
        offsets = sorted({c % len(prelude_bytes) for c in cuts} - {0})
        prelude_chunks = [
            prelude_bytes[a:b]
            for a, b in zip([0, *offsets], [*offsets, len(prelude_bytes)], strict=True)
        ]
        chunks = [*prelude_chunks, head, *body_chunks, follow]
    else:
        chunks = stream_parts

    async def run() -> tuple[list[Response], RecordingWriter]:
        writer = RecordingWriter()
        responses = await _serve(ScriptedReader(chunks), writer, len(expected))
        return responses, writer

    responses, writer = asyncio.run(run())
    assert len(responses) == len(expected)
    for response, (status, resp_body) in zip(responses, expected, strict=True):
        assert response.status == status
        if resp_body is not None:
            assert response.body == resp_body
    assert b"close" in responses[-1].headers[b"connection"]
    assert writer.closed
    assert all(b"GET /later" not in response.body for response in responses)


@pytest.mark.issue(342)
@pytest.mark.asyncio
async def test_half_close_after_body_still_delivers_the_whole_body() -> None:
    """A FIN right behind the body is not a disconnect until the body is read.

    ``peer_disconnected`` is already set (the protocol saw EOF) while body
    chunks are still buffered in the reader. The app must receive all of
    them and be able to answer.
    """
    body = b"h" * (3 * 65536 + 123)
    reader = ScriptedReader()
    reader.feed_data(_request("POST", "/upload", body))
    reader.feed_eof()
    writer = RecordingWriter()
    peer_disconnected = asyncio.Event()
    peer_disconnected.set()
    config = ServerConfig(
        compression=False,
        header_timeout=_HEADER_TIMEOUT,
        keep_alive_timeout=_HEADER_TIMEOUT,
        access_log=False,
    )
    worker = Worker(config, _app, Mock())
    await asyncio.wait_for(
        worker._handle_connection(reader, writer, peer_disconnected=peer_disconnected),  # type: ignore[arg-type]
        _RESPONSE_WAIT,
    )
    assert _bodies(writer.responses) == [f"POST /upload {len(body)}".encode()]
