"""Cross-loop SSE ordering, authorization boundaries and transport isolation."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Barrier

import pytest

from pounce._response_frame import ChunkedSSE
from pounce.asgi._fanout import MAX_BODY, SSEFanout
from pounce.asgi._sse_hub import SSEHub
from tests.unit.test_sse_fanout import EDIT, READY, Peer, chunk

NEXT = b"data: two\n\n"
THIRD = b"data: three\n\n"


def test_three_threads_share_the_actual_wire_bytes_but_never_the_writers():
    hub = SSEHub()
    ready = Barrier(4, timeout=5)
    viewer = ContextVar("viewer")

    async def deliver(i):
        viewer.set(i)
        with hub.subscribe() as reader:
            peer = await Peer().start(SSEFanout.current())
            ready.wait()
            body = await asyncio.wait_for(anext(reader), 3)
            await peer.emit(body)
            if i == 0:
                peer.error = BrokenPipeError("disconnected")
                with pytest.raises(BrokenPipeError):
                    await peer.emit(await asyncio.wait_for(anext(reader), 3))
            else:
                await peer.emit(await asyncio.wait_for(anext(reader), 3))
            assert viewer.get() == i
        assert SSEFanout.current() is None
        return peer, body

    def run_worker(i: int) -> tuple[Peer, bytes]:
        return asyncio.run(deliver(i))

    with ThreadPoolExecutor(max_workers=3) as executor:
        jobs = [executor.submit(run_worker, i) for i in range(3)]
        ready.wait()
        viewer.set(-1)
        hub.publish(EDIT)
        hub.publish(NEXT)
        results = [job.result(timeout=6) for job in jobs]
    a, b, c = [peer for peer, _ in results]
    assert all(body is EDIT for _, body in results)
    assert a.output[1] is b.output[1] is c.output[1]
    assert a.output[1] == chunk(EDIT)
    assert len(a.output) == 2
    assert b.output[2] is c.output[2]
    assert b.output[2] == chunk(NEXT)
    assert len({id(p.protocol) for p in (a, b, c)}) == 3
    assert not hub._channels
    assert not hub._frames


@pytest.mark.asyncio
async def test_overflow_only_evicts_the_lagging_reader():
    hub = SSEHub(history=2)
    with hub.subscribe() as slow, hub.subscribe() as fast:
        for data in (EDIT, NEXT, THIRD):
            hub.publish(data)
            assert await asyncio.wait_for(anext(fast), 1) is data
        with pytest.raises(OverflowError):
            await anext(slow)
        with pytest.raises(StopAsyncIteration):
            await anext(slow)
        hub.publish(EDIT)
        assert await asyncio.wait_for(anext(fast), 1) is EDIT


@pytest.mark.asyncio
async def test_join_during_pending_wake_cannot_replay_an_older_frame():
    first, second = SSEHub(), SSEHub()
    with first.subscribe() as early:
        hub_group = SSEFanout.current()
        first.publish(EDIT)
        with first.subscribe() as late, second.subscribe() as other:
            assert SSEFanout.current() is not hub_group
            first.publish(NEXT)
            second.publish(THIRD)
            await asyncio.sleep(0)
            assert await anext(early) is EDIT
            assert await anext(early) is NEXT
            assert await anext(late) is NEXT
            assert await anext(other) is THIRD
        assert SSEFanout.current() is hub_group
    assert SSEFanout.current() is None


@pytest.mark.asyncio
async def test_cancellation_and_context_exit_do_not_strand_waiters():
    hub = SSEHub()
    with hub.subscribe() as sibling:
        with hub.subscribe() as reader:
            task = asyncio.create_task(anext(reader))
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match="one consumer"):
                await anext(reader)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            waiting = asyncio.create_task(anext(reader))
            healthy = asyncio.create_task(anext(sibling))
            await asyncio.sleep(0)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(waiting, 1)
        hub.publish(NEXT)
        assert await asyncio.wait_for(healthy, 1) is NEXT


@pytest.mark.asyncio
async def test_coalesced_wake_handles_two_concurrent_publishers_in_one_order():
    hub = SSEHub(history=64)
    gate = Barrier(2, timeout=5)

    def publish(prefix):
        gate.wait()
        for i in range(32):
            hub.publish(f"data: {prefix}-{i}\n\n".encode())

    with hub.subscribe() as a, hub.subscribe() as b:
        await asyncio.gather(asyncio.to_thread(publish, "a"), asyncio.to_thread(publish, "b"))
        async with asyncio.timeout(2):
            left = [await anext(a) for _ in range(64)]
            right = [await anext(b) for _ in range(64)]
        assert left == right
        for prefix in ("a", "b"):
            assert [item for item in left if item.startswith(f"data: {prefix}".encode())] == [
                f"data: {prefix}-{i}\n\n".encode() for i in range(32)
            ]


@pytest.mark.parametrize("body", [b"", b": ping\n\n", bytearray(EDIT), b"data: " + b"x" * MAX_BODY])
def test_reject_bad_payloads_and_history(body):
    with pytest.raises(ValueError, match="at least one"):
        SSEHub(history=0)
    hub = SSEHub()
    with pytest.raises(ValueError, match="immutable"):
        hub.publish(body)
    hub.publish(EDIT)
    assert not hub._frames


def forward(peer, reader, authorize):
    return peer.send({"type": "pounce.sse.forward", "subscription": reader, "authorize": authorize})


@pytest.mark.asyncio
@pytest.mark.parametrize("framer", [None, ChunkedSSE])
async def test_parked_senders_recheck_each_recipient_in_private_context_and_finish_normally(
    framer,
):
    hub = SSEHub(
        framer=framer,
    )
    user = ContextVar("user")
    permissions = {"a", "b"}
    seen = []

    def permit(body):
        name = user.get()
        seen.append((name, body))
        return name in permissions and body is not THIRD

    with hub.subscribe() as a:
        first = await Peer().start(SSEFanout.current())
        with user.set("a"):
            left = asyncio.create_task(forward(first, a, permit))
        with hub.subscribe() as b:
            second = await Peer().start(SSEFanout.current())
            with user.set("b"):
                right = asyncio.create_task(forward(second, b, permit))
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError, match="one consumer"):
                await anext(b)
            with pytest.raises(RuntimeError, match="pending"):
                await second.emit()
            with hub.subscribe() as ordinary:
                hub.publish(EDIT)
                assert await asyncio.wait_for(anext(ordinary), 1) is EDIT
                assert first.output[1] is second.output[1]
                assert first.output[1] == chunk(EDIT)
                assert not left.done()
                assert not right.done()
                permissions.remove("a")
                hub.publish(NEXT)
                hub.publish(THIRD)
                await asyncio.wait_for(asyncio.gather(left, right), 1)
                assert await anext(ordinary) is NEXT
                assert await anext(ordinary) is THIRD
            assert first.state.bytes_sent == len(READY + EDIT)
            assert second.state.bytes_sent == len(READY + EDIT + NEXT)
            assert second.output[2] == chunk(NEXT)
            assert [b for name, b in seen if name == "a"] == [EDIT, NEXT]
            assert [b for name, b in seen if name == "b"] == [EDIT, NEXT, THIRD]
            assert user.get(None) is None
            assert not a._channel.sinks
            for peer in first, second:
                await peer.emit(b"", more=False)
                assert peer.state.response_complete
                assert peer.output[-1] == b"0\r\n\r\n"
    assert not hub._channels


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["pipe", "policy", "cancel", "disconnect", "stopped"])
@pytest.mark.parametrize("framer", [None, ChunkedSSE])
@pytest.mark.parametrize("grouped", [False, True])
async def test_parked_failures_do_not_interrupt_siblings(framer, failure, grouped):
    hub = SSEHub(
        framer=framer,
    )

    def policy(body):
        if failure == "policy":
            raise LookupError("lost policy")
        if failure == "stopped":
            raise StopIteration
        return True

    with hub.subscribe() as a:
        bad = await Peer().start(SSEFanout.current())
        left = asyncio.create_task(forward(bad, a, policy))
        with hub.subscribe() as b:
            good = await Peer().start(SSEFanout.current())
            right = asyncio.create_task(forward(good, b, lambda data: data is not NEXT))
            await asyncio.sleep(0)
            if grouped:
                hub.publish_many((EDIT, NEXT))
            else:
                hub.publish(EDIT)
            if failure == "pipe":
                bad.error = BrokenPipeError()
            elif failure == "cancel":
                left.cancel()
            elif failure == "disconnect":
                bad.state.client_disconnected = True
            if not grouped:
                hub.publish(NEXT)
            async with asyncio.timeout(1):
                await right
                if failure == "disconnect":
                    await left
                else:
                    expected = {
                        "pipe": BrokenPipeError,
                        "policy": LookupError,
                        "cancel": asyncio.CancelledError,
                        "stopped": RuntimeError,
                    }
                    with pytest.raises(expected[failure]):
                        await left
            assert not a._channel.sinks
            assert good.output[1:] == [chunk(EDIT)]
            assert len(bad.output) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("framer", [None, ChunkedSSE])
async def test_parked_drain_resumes_only_its_cursor_or_reports_overflow(framer, monkeypatch):
    hub = SSEHub(framer=framer, history=2)
    release = asyncio.Event()

    async def drain():
        slow.draining.set()
        await release.wait()
        slow.blocked = False

    with hub.subscribe() as a:
        slow = await Peer().start(SSEFanout.current())
        monkeypatch.setattr(slow, "drain", drain)
        slow.blocked = True
        left = asyncio.create_task(forward(slow, a, lambda data: True))
        with hub.subscribe() as b:
            fast = await Peer().start(SSEFanout.current())
            right = asyncio.create_task(forward(fast, b, lambda data: True))
            hub.publish(EDIT)
            await asyncio.wait_for(slow.draining.wait(), 1)
            hub.publish(NEXT)
            await asyncio.sleep(0)
            assert slow.output[1:] == [chunk(EDIT)]
            assert fast.output[-1] == chunk(NEXT)
            release.set()
            async with asyncio.timeout(1):
                while len(slow.output) < 3:
                    await asyncio.sleep(0)
                assert slow.output[-1] is fast.output[-1]
                release.clear()
                slow.draining.clear()
                slow.blocked = True
                hub.publish(THIRD)
                await slow.draining.wait()
                for body in (EDIT, NEXT, THIRD):
                    hub.publish(body)
                    await asyncio.sleep(0)
                release.set()
                with pytest.raises(OverflowError):
                    await left
                assert slow.output[1:] == [chunk(data) for data in (EDIT, NEXT, THIRD)]
                assert fast.output[1:] == slow.output[1:] * 2
                right.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await right


@pytest.mark.asyncio
async def test_forward_requires_bound_open_sse_stream_and_explicit_sync_policy():
    hub = SSEHub()

    async def async_policy(data):
        return True

    with hub.subscribe() as a:
        peer = await Peer().start(SSEFanout.current())
        wrong_type = await Peer().start(SSEFanout.current(), mime=b"text/plain")
        with pytest.raises(RuntimeError, match="open hub"):
            await forward(wrong_type, a, bool)
        with pytest.raises(RuntimeError, match="open hub"):
            await forward(peer, a, None)
        with hub.subscribe() as b, pytest.raises(RuntimeError, match="open hub"):
            await forward(peer, b, bool)
        hub.publish(EDIT)
        await asyncio.sleep(0)
        await asyncio.wait_for(forward(peer, a, async_policy), 1)
        assert len(peer.output) == 1
        await peer.emit(b"", more=False)
        with pytest.raises(RuntimeError, match="open hub"):
            await forward(peer, a, bool)


def test_direct_loop_dispatch_shares_wire_across_threads_and_never_replays():
    hub = SSEHub()
    gate = Barrier(3, timeout=5)

    async def consume():
        with hub.subscribe() as reader:
            peer = await Peer().start(SSEFanout.current())
            gate.wait()
            await asyncio.wait_for(forward(peer, reader, lambda data: data is not THIRD), 3)
            return peer

    def worker():
        return asyncio.run(consume())

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        gate.wait()
        for data in (EDIT, NEXT, THIRD):
            hub.publish(data)
        left, right = (job.result(timeout=5) for job in futures)
    assert left.protocol is not right.protocol
    assert left.output[1:] == [chunk(EDIT), chunk(NEXT)]
    assert left.output[1] is right.output[1]
    assert left.output[2] is right.output[2]
    assert not hub._channels


@pytest.mark.asyncio
@pytest.mark.parametrize("framer", [None, ChunkedSSE])
async def test_close_detaches_parked_sender_before_queued_write(
    framer,
):
    hub = SSEHub(
        framer=framer,
    )
    with hub.subscribe() as reader:
        peer = await Peer().start(SSEFanout.current())
        sending = asyncio.create_task(forward(peer, reader, bool))
        await asyncio.sleep(0)
        hub.publish(EDIT)
    await asyncio.wait_for(sending, 1)
    assert len(peer.output) == 1
    assert not reader._channel.sinks
    assert not hub._channels


@pytest.mark.asyncio
async def test_queued_burst_shares_an_immutable_write_with_only_matching_readers():
    hub = SSEHub(framer=ChunkedSSE)
    batch = (EDIT, NEXT, THIRD, EDIT)
    with hub.subscribe() as a:
        alice = await Peer().start(SSEFanout.current())
        left = asyncio.create_task(forward(alice, a, bool))
        with hub.subscribe() as b:
            bob = await Peer().start(SSEFanout.current())
            right = asyncio.create_task(forward(bob, b, bool))
            with hub.subscribe() as c:
                legacy = await Peer(version=b"1.0").start(SSEFanout.current())
                old = asyncio.create_task(forward(legacy, c, bool))
                await asyncio.sleep(0)
                for data in batch:
                    hub.publish(data)
                await asyncio.sleep(0)
                expected = b"".join(map(chunk, batch))
                assert alice.output[1:] == [expected]
                assert alice.output[1] is bob.output[1]
                assert legacy.output[1:] == list(batch)
                assert a._channel.batch is None
                assert alice.state.bytes_sent == len(READY + b"".join(batch))
                for task in left, right, old:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("deny", range(4))
@pytest.mark.parametrize("grouped", [False, True])
async def test_only_an_authorized_prefix_can_leave_the_socket(deny, grouped):
    hub = SSEHub(framer=ChunkedSSE)
    batch = (EDIT, NEXT, THIRD, EDIT)
    seen = []

    def allowed(body):
        if not seen and body is THIRD:
            return True
        seen.append(body)
        return len(seen) <= deny

    with hub.subscribe() as reader:
        peer = await Peer().start(SSEFanout.current())
        sending = asyncio.create_task(forward(peer, reader, allowed))
        await asyncio.sleep(0)
        hub.publish(THIRD)
        await asyncio.sleep(0)
        if grouped:
            hub.publish_many(batch)
        else:
            for body in batch:
                hub.publish(body)
        await asyncio.wait_for(sending, 1)
        expected = b"".join(map(chunk, batch[:deny]))
        if grouped and deny:
            expected = chunk(b"".join(batch[:deny]))
        assert b"".join(peer.output[2:]) == expected
        assert peer.state.bytes_sent == len(READY + THIRD + b"".join(batch[:deny]))
        assert seen == list(batch[: deny + 1])


@pytest.mark.asyncio
async def test_late_join_and_oversize_batch_take_independent_paths():
    hub = SSEHub(framer=ChunkedSSE)
    big = b"data: " + b"q" * 40000 + b"\n\n"
    with hub.subscribe() as a:
        first = await Peer().start(SSEFanout.current())
        left = asyncio.create_task(forward(first, a, bool))
        await asyncio.sleep(0)
        hub.publish(EDIT)
        with hub.subscribe() as b:
            second = await Peer().start(SSEFanout.current())
            right = asyncio.create_task(forward(second, b, bool))
            hub.publish(NEXT)
            await asyncio.sleep(0)
            assert first.output[1:] == [chunk(EDIT) + chunk(NEXT)]
            assert second.output[1:] == [chunk(NEXT)]
            hub.publish(big)
            hub.publish(big)
            await asyncio.sleep(0)
            assert first.output[-2:] == second.output[-2:] == [chunk(big)] * 2
            for task in left, right:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


@pytest.mark.asyncio
async def test_publication_preserves_cursor_history_and_removes_cancelled_peers():
    hub = SSEHub(framer=ChunkedSSE)
    with hub.subscribe() as a:
        peer = await Peer().start(SSEFanout.current())
        left = asyncio.create_task(forward(peer, a, bool))
        await asyncio.sleep(0)
        with hub.subscribe() as iterator:
            hub.publish_many((EDIT, NEXT))
            with hub.subscribe() as b:
                sibling = await Peer().start(SSEFanout.current())
                right = asyncio.create_task(forward(sibling, b, bool))
                await asyncio.sleep(0)
                assert peer.output[1:] == [chunk(EDIT + NEXT)]
                assert await anext(iterator) == EDIT
                assert await anext(iterator) == NEXT
                assert len(sibling.output) == 1
                for _ in range(2):
                    hub.publish_many((THIRD, EDIT))
                    await asyncio.sleep(0)
                    assert peer.output[-1] is sibling.output[-1]
                    assert sibling.output[-1] == chunk(THIRD + EDIT)
                right.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await right
                assert not a._channel.targets
            hub.publish_many((NEXT,))
            await asyncio.sleep(0)
            assert peer.output[-1] == chunk(NEXT)
            assert sibling.output[-1] == chunk(THIRD + EDIT)
            left.cancel()
            with pytest.raises(asyncio.CancelledError):
                await left
    assert not a._channel.targets
    assert not hub._channels
    assert hub._latest is None


@pytest.mark.asyncio
async def test_invalid_group_never_publishes_a_partial_prefix():
    hub = SSEHub(history=2)
    with hub.subscribe() as reader:
        for invalid in (
            (),
            (EDIT, b"invalid"),
            (EDIT, NEXT, THIRD),
            (EDIT,) * 9,
            (EDIT, b"data:" + b"x" * (MAX_BODY - 5)),
        ):
            with pytest.raises(ValueError, match="SSE"):
                hub.publish_many(invalid)
        assert not hub._frames
        assert hub._sequence == 0
        hub.publish_many((EDIT, NEXT))
        assert await asyncio.wait_for(anext(reader), 1) == EDIT
        assert await anext(reader) == NEXT


def test_one_publication_shares_one_http_chunk_across_isolated_worker_threads():
    hub = SSEHub(framer=ChunkedSSE)
    gate = Barrier(3, timeout=5)
    finished = Barrier(3, timeout=5)

    async def consume():
        with hub.subscribe() as reader:
            peer = await Peer().start(SSEFanout.current())
            task = asyncio.create_task(forward(peer, reader, bool))
            await asyncio.sleep(0)
            gate.wait()
            async with asyncio.timeout(3):
                while len(peer.output) < 2:
                    await asyncio.sleep(0)
            finished.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await peer.emit(b"", more=False)
            return peer

    def worker():
        return asyncio.run(consume())

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker) for _ in range(2)]
        gate.wait()
        hub.publish_many((EDIT, NEXT, THIRD))
        finished.wait()
        a, b = (job.result(timeout=5) for job in jobs)
    assert a.output[1] is b.output[1]
    assert a.output[1] == chunk(EDIT + NEXT + THIRD)
    assert a.protocol is not b.protocol
    assert a.state is not b.state
    assert a.state.bytes_sent == len(READY + EDIT + NEXT + THIRD)
    assert not hub._channels
