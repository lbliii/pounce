"""Measure forum page latency while clients consume ordered SSE streams."""

import asyncio
import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import pairwise
from typing import Any

from benchmarks.apps.chirp_forum import app as forum
from benchmarks.fixed_rate import _percentile_ms, run_fixed_rate
from benchmarks.scaling_profile import _PAGE

STREAMS = 32


async def app(scope: dict, receive: Any, send: Any) -> None:
    if scope["type"] != "http" or scope["path"] != "/ticks":
        await forum(scope, receive, send)
        return
    await receive()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/event-stream")],
        }
    )
    for index in range(31):
        if index:
            await asyncio.sleep(0.1)
        await send(
            {
                "type": "http.response.body",
                "body": f"data: {index}\n\n".encode(),
                "more_body": index < 30,
            }
        )


def read_stream(port: int, start: threading.Barrier) -> list[int]:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=6)) as client:
        start.wait(timeout=10)
        times = [time.perf_counter_ns()]
        client.request("GET", "/ticks", headers={"Accept": "text/event-stream"})
        response = client.getresponse()
        if response.status != 200 or response.getheader("content-type") != "text/event-stream":
            raise ValueError("Expected a successful SSE response")
        for index in range(31):
            if response.readline() != f"data: {index}\n".encode() or response.readline() != b"\n":
                raise ValueError("Missing, truncated or out-of-order SSE frame")
            times.append(time.perf_counter_ns())
        if response.read():
            raise ValueError("Unexpected trailing SSE frame")
        return times


def mixed_load(port: int) -> dict:
    start = threading.Barrier(STREAMS + 1)
    with ThreadPoolExecutor(max_workers=STREAMS) as pool:
        streams = [pool.submit(read_stream, port, start) for _ in range(STREAMS)]
        start.wait(timeout=10)
        time.sleep(0.5)
        begin = time.perf_counter_ns()
        pages = run_fixed_rate(
            f"http://127.0.0.1:{port}/threads/1",
            duration=2,
            connections=4,
            rate=500,
            expected_body=_PAGE,
            driver_timing=True,
        )
        end = time.perf_counter_ns()
        times = [stream.result() for stream in streams]
    if any(t[1] > begin or t[-1] < end for t in times):
        raise RuntimeError("Streams did not span the complete page load")
    first = [t[1] - t[0] for t in times]
    gaps = [b - a for t in times for a, b in pairwise(t[1:])]
    raw = json.loads(pages["load_tool_stdout"])
    pages.update(
        {
            "first_event_p99_ms": _percentile_ms(first, 0.99),
            "gap_p99_ms": _percentile_ms(gaps, 0.99),
            "load_tool_stdout": json.dumps({**raw, "first_ns": first, "gaps_ns": gaps}),
        }
    )
    return pages
