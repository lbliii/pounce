"""HTTP/1 fanout through the real ASGI bridge, with deterministic slow peers."""

import asyncio
from contextlib import nullcontext
from typing import cast

import h11
import pytest

from pounce._errors import RequestTimeoutError
from pounce._response_frame import ChunkedSSE
from pounce.asgi._fanout import MAX_BODY, MAX_WRITERS, SSEFanout
from pounce.asgi.bridge import SendState, create_send
from pounce.config import ServerConfig
from pounce.protocols import H1Protocol

pytestmark = pytest.mark.asyncio
READY = b": ready\n\n"
EDIT = b"data: <b>one</b>\n\n"


def chunk(body):
    return f"{len(body):x}\r\n".encode() + body + b"\r\n"


class Peer:
    def __init__(self, method=b"GET", *, version=b"1.1"):
        self.protocol = H1Protocol()
        self.protocol.receive_data(method + b" /live HTTP/" + version + b"\r\nHost: app\r\n\r\n")
        self.state = SendState()
        self.send = create_send(
            self.protocol,
            cast("asyncio.StreamWriter", self),
            self.state,
            request_method=method,
            config=ServerConfig(write_timeout=0.05),
        )
        self.output: list[bytes] = []
        self.transport = self
        self.blocked = False
        self.closed = False
        self.aborted = False
        self.error: BaseException | None = None
        self.draining = asyncio.Event()

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    def abort(self):
        self.aborted = True

    def write(self, data):
        if self.error:
            raise self.error
        self.output.append(data)

    def get_write_buffer_size(self):
        return 100_000 if self.blocked else 0

    async def drain(self):
        self.draining.set()
        await asyncio.Event().wait()

    async def start(self, group, *, mime=b"text/event-stream; charset=utf-8", extra=(), status=200):
        with group.bind() if group else nullcontext():
            await self.send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [(b"content-type", mime), *extra],
                }
            )
        await self.emit(READY)
        return self

    async def emit(self, body=EDIT, *, more=True):
        await self.send({"type": "http.response.body", "body": body, "more_body": more})


@pytest.mark.parametrize("batch", [False, True])
async def test_only_identical_chunks_share_across_separate_response_cycles(batch):
    group = SSEFanout(batch=batch)
    a, b, separate, ordinary = await asyncio.gather(
        Peer().start(group),
        Peer().start(group),
        Peer().start(SSEFanout(batch=batch)),
        Peer().start(None),
    )
    assert SSEFanout.current() is None
    assert group._last is None
    peers = (a, b, separate, ordinary)
    await asyncio.gather(*(p.emit() for p in peers))
    assert all(p.output[1] == chunk(EDIT) for p in peers)
    assert a.output[1] is b.output[1]
    assert a.output[1] is not separate.output[1]
    assert a.output[1] is not ordinary.output[1]
    await b.emit(bytes(bytearray(EDIT)))
    assert b.output[2] == a.output[1]
    assert b.output[2] is not a.output[1]
    other = EDIT.replace(b"one", b"two")
    await asyncio.gather(a.emit(other), b.emit())
    assert a.output[-1] == chunk(other)
    assert b.output[-1] == chunk(EDIT)
    for peer in peers:
        assert not peer.state.response_complete
        assert peer.state.bytes_sent == len(READY) + (len(peer.output) - 1) * len(EDIT)
        await peer.emit(b"", more=False)
        assert peer.output[-1] == b"0\r\n\r\n"
        assert peer.state.response_complete
        peer.protocol.start_new_cycle()


async def test_batch_skips_cancelled_closed_and_disconnected_peers_and_isolates_errors():
    group = SSEFanout(batch=True)
    peers = [await Peer().start(group) for _ in range(6)]
    _cancelled, closed, disconnected, broken, interrupted, good = peers
    broken.error = BrokenPipeError("one peer")
    interrupted.error = asyncio.CancelledError()
    tasks = [asyncio.create_task(p.emit()) for p in peers]
    await asyncio.sleep(0)
    assert len(group._pending) == len(peers)
    assert all(len(p.output) == 1 for p in peers)
    with pytest.raises(RuntimeError, match="pending SSE"):
        await good.emit(b"", more=False)
    tasks[0].cancel()
    closed.close()
    disconnected.state.client_disconnected = True
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[1:3] == [None, None]
    assert isinstance(results[3], BrokenPipeError)
    assert isinstance(results[4], asyncio.CancelledError)
    assert results[-1] is None
    assert all(p.state.bytes_sent == len(READY) and len(p.output) == 1 for p in peers[:-1])
    assert good.output[1] == chunk(EDIT)
    assert not group._pending
    assert group._scheduled is None
    await good.emit()
    assert good.output[2] == chunk(EDIT)


@pytest.mark.parametrize("batch", [False, True])
async def test_backpressure_and_timeout_belong_to_one_writer(batch):
    group = SSEFanout(batch=batch)
    slow, fast = await Peer().start(group), await Peer().start(group)
    slow.blocked = True
    stalled = asyncio.create_task(slow.emit())
    await fast.emit()
    await asyncio.wait_for(slow.draining.wait(), 1)
    await fast.emit()
    assert fast.output[1] is slow.output[1]
    assert not stalled.done()
    with pytest.raises(RequestTimeoutError):
        await stalled
    assert slow.aborted
    assert slow.closed
    assert not fast.aborted
    assert not fast.closed
    await fast.emit(b"", more=False)
    assert fast.state.response_complete


async def test_overflow_flushes_at_the_bound_without_losing_remainder():
    group = SSEFanout(batch=True)
    peers = [await Peer().start(group) for _ in range(MAX_WRITERS + 1)]
    tasks = [asyncio.create_task(p.emit()) for p in peers]
    await asyncio.sleep(0)
    assert len(group._pending) == 1
    assert all(len(p.output) == 2 for p in peers[:-1])
    await asyncio.gather(*tasks)
    assert all(p.output[1] is peers[0].output[1] for p in peers)
    assert not group._pending
    assert group._scheduled is None


async def test_other_messages_stay_on_the_ordinary_path():
    group = SSEFanout(batch=True)
    for p in [
        await Peer().start(group, mime=b"text/plain"),
        await Peer().start(group, status=201),
        await Peer(b"HEAD").start(group),
        await Peer(b"POST").start(group),
        await Peer().start(group, extra=[(b"content-encoding", b"identity")]),
        await Peer().start(
            group, extra=[(b"content-length", str(len(READY) + len(EDIT)).encode())]
        ),
    ]:
        await p.emit()
        await p.emit(b"", more=False)
        assert p.state.response_complete
    p = await Peer().start(group)
    await p.emit(b": heartbeat\n\n")
    await p.emit(b"")
    await p.emit(EDIT + b"x" * MAX_BODY)
    await p.emit(EDIT, more=False)
    assert p.output[-1] == chunk(EDIT) + b"0\r\n\r\n"
    assert group._last is None
    assert not group._pending


async def test_binding_rejects_a_foreign_loop():
    group = SSEFanout(batch=True)

    async def foreign():
        assert SSEFanout.current() is None
        with group.bind():
            pytest.fail("cross-loop bind succeeded")

    with group.bind():
        assert SSEFanout.current() is group
        with pytest.raises(RuntimeError, match="another event loop"):
            await asyncio.to_thread(asyncio.run, foreign())
    assert SSEFanout.current() is None


async def test_matching_data_in_one_batch_keeps_negotiated_framing():
    group = SSEFanout(batch=True)
    modern = await Peer().start(group)
    legacy = await Peer(version=b"1.0").start(group)
    await asyncio.gather(modern.emit(), legacy.emit())
    assert modern.output[-1] == chunk(EDIT)
    assert legacy.output[-1] == EDIT
    await asyncio.gather(modern.emit(b"", more=False), legacy.emit(b"", more=False))
    assert modern.output[-1] == b"0\r\n\r\n"
    assert legacy.output[-1] == EDIT
    assert modern.state.bytes_sent == legacy.state.bytes_sent == len(READY) + len(EDIT)


async def test_already_requested_cancellation_never_enqueues_but_sender_can_recover():
    group = SSEFanout(batch=True)
    peer = await Peer().start(group)

    async def cancel_then_recover():
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await peer.emit()
        assert not group._pending
        assert len(peer.output) == 1
        # A handled cancellation is still counted by asyncio. Only new
        # cancellation requests may suppress this next message.
        await peer.emit(b"data: next\n\n")

    await asyncio.create_task(cancel_then_recover())
    assert peer.output[1:] == [chunk(b"data: next\n\n")]


async def test_shared_event_still_visits_every_state_machine_without_new_futures(monkeypatch):
    group = SSEFanout(batch=True)
    peers = [await Peer().start(group) for _ in range(4)]
    events = []
    slots = []
    send = H1Protocol.send_data_parts
    flush = SSEFanout._flush
    loop = asyncio.get_running_loop()
    create = loop.create_future
    created = []

    def count_future():
        future = create()
        created.append(future)
        return future

    def record(protocol, event):
        events.append((protocol, event))
        return send(protocol, event)

    def capture(owner):
        slots.append(tuple(owner._pending))
        flush(owner)

    monkeypatch.setattr(H1Protocol, "send_data_parts", record)
    monkeypatch.setattr(SSEFanout, "_flush", capture)
    for body in [EDIT, b"data: new\n\n"]:
        with monkeypatch.context() as hook:
            hook.setattr(loop, "create_future", count_future)
            await asyncio.gather(*(p.emit(body) for p in peers))
        assert {protocol for protocol, _ in events} == {p.protocol for p in peers}
        assert len(events) == len(peers)
        assert all(event is events[0][1] for _, event in events)
        assert events[0][1].data is body
        events.clear()
    assert not created
    assert len(slots) == 2
    assert slots[0] == slots[1]
    for slot in slots[0]:
        assert slot.task is None
        assert slot.error is None
        assert slot.wire == b""


async def test_invalid_protocol_state_fails_only_its_own_cached_send():
    group = SSEFanout(batch=True)
    bad, good = await Peer().start(group), await Peer().start(group)
    await good.emit()
    bad.protocol.send_body(b"", more=False)
    with pytest.raises(h11.LocalProtocolError):
        await bad.emit()
    await good.emit()
    assert good.output[1] is good.output[2]
    assert len(bad.output) == 1


async def test_writer_error_does_not_linger_in_reused_slot():
    group = SSEFanout(batch=True)
    peer = await Peer().start(group)
    peer.error = BrokenPipeError("synthetic failure")
    with pytest.raises(BrokenPipeError):
        await peer.emit()
    peer.error = None
    await peer.emit()
    assert peer.output[1:] == [chunk(EDIT)]
    assert peer.state.bytes_sent == len(READY) + len(EDIT)


@pytest.mark.parametrize("batch", [False, True])
async def test_verified_chunks_prove_framing_per_response(monkeypatch, batch):
    group = SSEFanout(batch=batch, framer=ChunkedSSE)
    a, b, legacy = await asyncio.gather(
        Peer().start(group), Peer().start(group), Peer(version=b"1.0").start(group)
    )
    calls = []
    original = H1Protocol.send_data_parts

    def observe(protocol, event):
        calls.append(protocol)
        return original(protocol, event)

    monkeypatch.setattr(H1Protocol, "send_data_parts", observe)
    for body in (EDIT, EDIT.replace(b"one", b"two")):
        await asyncio.gather(a.emit(body), b.emit(body), legacy.emit(body))
        assert a.output[-1] is b.output[-1]
        assert a.output[-1] == chunk(body)
        assert legacy.output[-1] == body
    assert calls.count(a.protocol) == calls.count(b.protocol) == 1
    assert calls.count(legacy.protocol) == 2
    await a.emit(b"", more=False)
    assert a.state.response_complete
    await b.emit()
    assert b.output[-1] == chunk(EDIT)
    assert not b.state.response_complete
