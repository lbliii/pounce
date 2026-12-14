"""A broken stream must fail the same verifier used on live workers."""

import httpx
import pytest

from benchmarks.test_sse_stress import _hold_sse_connection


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

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(broken)
    ) as client:
        with pytest.raises(AssertionError):
            await _hold_sse_connection(client, 10)


async def test_accept_first_complete_event() -> None:
    def ordered(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=b"data: tick 0\n\n"
        )

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(ordered)
    ) as client:
        count, first_ms = await _hold_sse_connection(client, 0)
    assert count == 1
    assert first_ms >= 0
