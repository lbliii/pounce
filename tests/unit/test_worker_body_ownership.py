"""Exercise HTTP/1 body ownership with h11 and a controlled byte stream."""

import asyncio
import socket
from unittest.mock import MagicMock

import pytest

from pounce import ServerConfig
from pounce.protocols._base import BodyReceived
from pounce.protocols.h1 import H1Protocol
from pounce.worker import _EARLY_RESPONSE_DRAIN_LIMIT, Worker, _H1CyclePhase, _H1ReadOwner


async def _unused(scope, receive, send):
    pytest.fail("Body owner must not redispatch the application")


@pytest.fixture
async def owner():
    config = ServerConfig(request_timeout=0.1, max_request_size=16)
    with socket.socket() as listener:
        worker = Worker(config, _unused, listener)
        writer = MagicMock(spec=asyncio.StreamWriter)
        writer.is_closing.return_value = False
        writer.transport.get_write_buffer_size.return_value = 0
        yield _H1ReadOwner(
            worker,
            asyncio.StreamReader(),
            writer,
            H1Protocol(),
            asyncio.Event(),
            connection_id=1,
            client=("127.0.0.1", 1),
            server=("localhost", 80),
            client_str="127.0.0.1:1",
        )


async def _begin(owner, header=b"Transfer-Encoding: chunked"):
    owner._reader.feed_data(b"POST / HTTP/1.1\r\nHost: localhost\r\n" + header + b"\r\n\r\n")
    request, initial = await owner._next_request()
    owner._begin_body(request, initial)
    assert not owner._body_done


def _complete_response(owner):
    owner._proto.send_response(200, [(b"content-length", b"0")])
    owner._proto.send_body(b"", more=False)


def _wire(owner):
    return b"".join(call.args[0] for call in owner._writer.write.call_args_list)


async def test_drain_preserves_coalesced_followup(owner):
    await _begin(owner)
    _complete_response(owner)
    owner._reader.feed_data(b"3\r\nabc\r\n0\r\n\r\nGET /next HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert await owner._drain_remaining()
    assert owner._body_bytes == 3
    assert owner._phase is _H1CyclePhase.BODY_DRAINED
    owner._proto.start_new_cycle()
    request, _ = await owner._next_request()
    assert request.target == b"/next"


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("eof", "client_disconnect"),
        ("reset", "client_disconnect"),
        ("timeout", "timeout"),
        ("invalid", "error"),
    ],
)
async def test_partial_upload_drain_never_reuses_an_incomplete_cycle(owner, source, reason):
    await _begin(owner)
    _complete_response(owner)
    if source == "eof":
        owner._reader.feed_eof()
    elif source == "reset":
        owner._reader.set_exception(ConnectionResetError())
    elif source == "invalid":
        owner._reader.feed_data(b"invalid chunk length\r\n")
    assert not await owner._drain_remaining()
    assert owner.close_reason == reason
    assert owner._phase is _H1CyclePhase.BODY_ABANDONED
    assert not _wire(owner)


@pytest.mark.parametrize("known_length", [True, False])
async def test_early_reply_limits_remaining_drain_work(owner, known_length):
    size = _EARLY_RESPONSE_DRAIN_LIMIT + 1
    if known_length:
        await _begin(owner, f"Content-Length: {size}".encode())
        assert owner._response_should_close()
    else:
        await _begin(owner)
        assert not owner._response_should_close()
        owner._reader.feed_data(f"{size:x}\r\n".encode() + b"x" * size + b"\r\n")
    assert not await owner._drain_remaining()
    assert owner._response_should_close()
    assert owner._phase is _H1CyclePhase.BODY_ABANDONED


async def test_over_limit_pump_wakes_consumer_with_terminal_event(owner):
    await _begin(owner)
    observed = []

    async def consume():
        while True:
            chunk = await owner._queue.get()
            observed.append(chunk)
            if not chunk.more:
                return

    async with asyncio.TaskGroup() as tasks:
        app = tasks.create_task(consume())
        owner._reader.feed_data(b"11\r\n" + b"x" * 17 + b"\r\n")
        await asyncio.wait_for(owner._pump_body(app, []), 1)
        await asyncio.wait_for(app, 1)
    assert observed[-1] == BodyReceived(data=b"", more=False)
    assert owner._disconnect.is_set()
    assert owner.close_reason == "error"
    assert not owner._reuse


@pytest.mark.parametrize("reset", [True, False])
async def test_partial_upload_peer_loss_wakes_waiters(owner, reset):
    await _begin(owner)
    if reset:
        owner._reader.set_exception(ConnectionResetError())
    else:
        owner._reader.feed_eof()
    app = asyncio.create_task(owner._disconnect.wait())
    await owner._pump_body(app, [])
    assert await asyncio.wait_for(app, 1)
    assert owner._peer_disconnected.is_set()
    assert owner.close_reason == "client_disconnect"
    assert not owner._reuse


async def test_app_completion_releases_blocked_body_queue(owner):
    await _begin(owner)
    queue = owner._queue
    chunk = BodyReceived(data=b"a", more=True)
    while not queue.full():
        queue.put_nowait(chunk)
    original = queue.qsize()
    gate = asyncio.Event()
    app = asyncio.create_task(gate.wait())
    put = asyncio.create_task(owner._put_body(chunk, app))
    await asyncio.sleep(0)
    assert not put.done()
    gate.set()
    assert await asyncio.wait_for(put, 1) == "app_done"
    assert await app
    assert await owner._put_body(chunk, app) == "app_done"
    await owner._apply_pump_status("app_done", app)
    await owner._put_terminal(app)
    assert queue.qsize() == original
    assert owner._body_done
    assert owner._body_bytes == 0


async def test_cancelled_blocked_read_does_not_swallow_followup(owner):
    await _begin(owner)
    app = asyncio.create_task(asyncio.sleep(10))
    read = asyncio.create_task(owner._read_body_chunk(app))
    await asyncio.sleep(0)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read
    app.cancel()
    with pytest.raises(asyncio.CancelledError):
        await app
    owner._reader.feed_data(b"0\r\n\r\n")
    assert await asyncio.wait_for(owner._reader.readexactly(5), 1) == b"0\r\n\r\n"


async def test_cancelled_blocked_put_never_inserts_a_late_chunk(owner):
    await _begin(owner)
    queue = owner._queue
    chunk = BodyReceived(data=b"a", more=True)
    while not queue.full():
        queue.put_nowait(chunk)
    app = asyncio.create_task(asyncio.sleep(10))
    put = asyncio.create_task(owner._put_body(chunk, app))
    await asyncio.sleep(0)
    put.cancel()
    with pytest.raises(asyncio.CancelledError):
        await put
    queue.get_nowait()
    await asyncio.sleep(0)
    assert not queue.full()
    assert await owner._put_body(chunk, app) == "queued"
    assert owner._body_bytes == 1
    app.cancel()
    with pytest.raises(asyncio.CancelledError):
        await app


async def test_invalid_chunk_framing_marks_connection_unusable(owner):
    await _begin(owner)
    owner._reader.feed_data(b"bad chunk\r\n")
    app = asyncio.create_task(asyncio.sleep(10))
    try:
        await asyncio.wait_for(owner._pump_body(app, []), 1)
    finally:
        app.cancel()
        await asyncio.gather(app, return_exceptions=True)
    assert not owner._reuse
    assert owner.close_reason == "error"
    assert b"HTTP/1.1 400" in _wire(owner)
    assert b"POUNCE_PARSE_H11_REJECTED" in _wire(owner)


@pytest.mark.parametrize("renderer_failure", [False, True])
async def test_debug_rendering_preserves_status_and_falls_back(
    owner, monkeypatch, renderer_failure
):
    from pounce import _debug

    await _begin(owner)
    if renderer_failure:

        def broken_renderer(*args, **kwargs):
            raise ValueError("renderer failed")

        monkeypatch.setattr(_debug, "create_debug_error_response", broken_renderer)
    exc = ValueError("échec du rendu")
    await owner._worker._send_debug_error(
        owner._writer, owner._proto, (ValueError, exc, None), request_path="/preview"
    )
    wire = _wire(owner)
    assert wire.startswith(b"HTTP/1.1 500")
    headers, body = wire.split(b"\r\n\r\n", 1)
    assert f"content-length: {len(body)}".encode() in headers
    if renderer_failure:
        assert b"POUNCE_APP_DEBUG_PAGE_FAILED" in wire
        assert b"renderer failed" not in wire
    else:
        assert "échec du rendu".encode() in wire
        assert b"/preview" in wire


@pytest.mark.parametrize("too_large", [False, True])
async def test_upgrade_hands_coalesced_websocket_frames_to_protocol(owner, too_large):
    """h11 can return the first WebSocket frame as a buffered trailer."""
    ws = pytest.importorskip("wsproto.connection")
    events = pytest.importorskip("wsproto.events")
    peer = ws.Connection(ws.ConnectionType.CLIENT)
    received = []

    async def app(scope, receive, send):
        received.append(await receive())
        await send({"type": "websocket.accept"})
        received.append(await receive())
        if received[-1]["type"] == "websocket.receive":
            received.append(await receive())
            await send({"type": "websocket.close", "code": 1000})

    owner._worker._app = app
    owner._worker._config = ServerConfig(websocket_max_message_size=8, access_log=False)
    upgrade = (
        b"GET /ws HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\n"
        b"Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
        b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
    )
    payload = peer.send(events.Ping(payload=b"ready"))
    payload += peer.send(events.BytesMessage(data=b"123456789" if too_large else b"123"))
    if not too_large:
        payload += peer.send(events.TextMessage(data="next"))
    owner._reader.feed_data(upgrade + payload)
    await asyncio.wait_for(owner.run(), 2)
    headers, frames = _wire(owner).split(b"\r\n\r\n", 1)
    assert headers.startswith(b"HTTP/1.1 101")
    peer.receive_data(frames)
    pong, close = peer.events()
    assert pong.payload == b"ready"
    assert received[0] == {"type": "websocket.connect"}
    if too_large:
        assert close.code == 1009
        assert all(message["type"] != "websocket.receive" for message in received)
    else:
        assert received[1:] == [
            {"type": "websocket.receive", "bytes": b"123"},
            {"type": "websocket.receive", "text": "next"},
        ]
        assert close.code == 1000


async def test_failed_request_body_wait_cancels_application_and_unblocks_owner(owner):
    ended = asyncio.Event()

    async def app(scope, receive, send):
        try:
            await receive()
        finally:
            ended.set()

    owner._worker._app = app
    owner._reader.feed_data(b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\n\r\n")
    await asyncio.wait_for(owner.run(), 2)
    assert owner.close_reason == "timeout"
    assert ended.is_set()
    assert owner.request_count == 1
    assert _wire(owner).startswith(b"HTTP/1.1 408")
    assert not owner._worker._idle_writers


async def test_head_parse_error_aborts_before_dispatch(owner):
    owner._reader.feed_data(b"GET / HTTP/1.1\r\ninvalid header\r\n\r\n")
    await owner.run()
    assert owner.close_reason == "error"
    assert owner.request_count == 0
    assert b"HTTP/1.1 400" in _wire(owner)
    assert not owner._worker._idle_writers


@pytest.mark.parametrize("streaming_body", [False, True])
async def test_profile_and_span_follow_exactly_one_response(owner, streaming_body):
    async def app(scope, receive, send):
        request = await receive()
        await send({"type": "http.response.start", "status": 201})
        await send({"type": "http.response.body", "body": request["body"]})

    worker = owner._worker
    worker._config = ServerConfig(server_timing=True, access_log=False)
    worker._app = app
    worker._profile = MagicMock()
    worker._profile.should_sample.return_value = True
    manager = MagicMock()
    worker._otel_span_manager = manager
    head = b"POST /profile HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\nConnection: close\r\n\r\n"
    owner._reader.feed_data(head if streaming_body else head + b"work")
    request, initial = await owner._next_request()
    if streaming_body:
        owner._reader.feed_data(b"work")
    assert await owner._serve_request(request, initial)
    assert b"work" in _wire(owner)
    assert b"server-timing:" in _wire(owner).lower()
    worker._profile.record.assert_called_once()
    profile = worker._profile.record.call_args.args[0]
    assert profile.app_ms >= 0
    assert profile.drain_ms >= 0
    span = manager.create_request_span.return_value
    span.__enter__.assert_called_once()
    span.__exit__.assert_called_once()
    manager.record_response.assert_called_once_with(span, status_code=201, response_size=4)


async def test_span_closes_on_monitor_failure(owner, monkeypatch):
    from unittest.mock import AsyncMock

    manager = MagicMock()
    owner._worker._otel_span_manager = manager
    error = RuntimeError("connection monitor fixture")
    monkeypatch.setattr(Worker, "_run_with_disconnect_monitor", AsyncMock(side_effect=error))
    owner._reader.feed_data(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
    with pytest.raises(RuntimeError, match="connection monitor fixture"):
        await owner.run()
    span = manager.create_request_span.return_value
    manager.record_exception.assert_called_once_with(span, error)
    manager.record_response.assert_called_once_with(span, status_code=500, response_size=0)
    span.__exit__.assert_called_once()
    assert not owner._worker._idle_writers
