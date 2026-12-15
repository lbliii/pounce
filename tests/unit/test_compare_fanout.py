"""Validate the comparison driver without timing or spawning servers."""

import asyncio

import pytest

from benchmarks.apps.fanout import READY, frame
from benchmarks.compare_fanout import CONFIGS, command, payload


def test_same_numbered_frame_for_each_reader():
    expected = frame(701, 112)
    assert expected == b"data: 00000701" + b"x" * 96 + b"\n\n"
    assert len(frame(702, 1024)) == 1024


def test_configuration_is_one_worker_per_process_group():
    for name in CONFIGS:
        cmd = command(name, 1234)
        assert cmd[cmd.index("--workers") + 1] == "1"
        assert "benchmarks.apps.fanout:app" in cmd
    assert command("pounce", 1234) == command("pounce-batch", 1234)
    assert "--backpressure" in command("granian-uvloop", 1234)


@pytest.mark.asyncio
async def test_decoder_is_independent_of_http_chunk_boundaries():
    first, second = frame(1, 112), frame(2, 1024)
    chunks = [READY + first[:12], first[12:-1], first[-1:] + second]
    reader = asyncio.StreamReader()
    for part in chunks:
        reader.feed_data(f"{len(part):X};key=test\r\n".encode() + part + b"\r\n")
    reader.feed_data(b"0\r\n\r\n")
    reader.feed_eof()
    assert [data async for data in payload(reader)] == [READY, first, second]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"2\r\nabXX", "terminator"),
        (b"2\r\nab\r\n0\r\n\r\n", "Truncated SSE"),
    ],
)
async def test_incomplete_events_do_not_count_as_delivery(data, message):
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    with pytest.raises(ValueError, match=message):
        await anext(payload(reader))


@pytest.mark.asyncio
async def test_separate_numbered_events_are_required_in_each_burst():
    from benchmarks.apps.multicore import Worker

    feed = Worker()
    bodies = []
    ready = asyncio.Event()

    async def send(message):
        if message["type"] == "http.response.body":
            bodies.append(message["body"])
            ready.set()

    async with asyncio.timeout(2):
        task = asyncio.create_task(feed.live(send))
        await ready.wait()
        ready.clear()
        feed.publish(tuple(frame(i, 112) for i in range(1, 5)))
        await ready.wait()
        feed.publish(b"")
        await task
        assert bodies == [READY, *(frame(i, 112) for i in range(1, 5)), b""]
