"""A broken stream must fail the same verifier used on live workers."""

import asyncio
import weakref
from collections.abc import AsyncIterator

import httpx
import pytest

from benchmarks.test_sse_stress import _get, _hold_sse_connection


@pytest.mark.parametrize(
    "payload",
    [
        b"data: tick 0\n\ndata: tick 2\n\n",
        b"data: tick 0\n\ndata: tick 0\n\n",
        b"data: tick 0\n",
        b"data: tick 0\n\n",
    ],
    ids=["gap", "duplicate", "unterminated", "early-eof"],
)
async def test_reject_broken_stream(payload: bytes) -> None:
    def broken(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=payload)

    async with httpx.MockTransport(broken) as transport:
        with pytest.raises(AssertionError):
            await _hold_sse_connection(transport, "http://localhost/events", 10)


async def test_accept_first_complete_event() -> None:
    def ordered(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"data: tick 0\n\n"
        )

    async with httpx.MockTransport(ordered) as transport:
        count, first_ms = await _hold_sse_connection(transport, "http://localhost/events", 0)
    assert count == 1
    assert first_ms >= 0


async def test_response_released_without_waiting_for_cyclic_gc() -> None:
    observed = []

    def stream(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"] == "text/event-stream"
        assert request.extensions["timeout"] == httpx.Timeout(3).as_dict()
        r = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"data: tick 0\n\n"
        )
        observed.append(weakref.ref(r))
        return r

    async with httpx.MockTransport(stream) as transport:
        # Test transport ownership separately from async generator finalizers.
        async with _get(transport, "http://localhost/events", events=True) as response:
            assert observed[0]() is response
        del response
        assert observed[0]() is None


async def test_stream_cancel_closes_response_once() -> None:
    started = asyncio.Event()
    closed = []

    class IdleStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"data: tick 0\n\n"
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            closed.append(True)

    def stream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=IdleStream()
        )

    async with (
        httpx.MockTransport(stream) as transport,
        asyncio.timeout(3),
        asyncio.TaskGroup() as group,
    ):
        reader = group.create_task(
            _hold_sse_connection(transport, "http://localhost/events", 10, started)
        )
        await started.wait()
        reader.cancel()
    assert reader.cancelled()
    assert closed == [True]
