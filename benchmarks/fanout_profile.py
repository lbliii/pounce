"""Local HTTP/1 snapshot without Burrow. Compare the same driver against two src trees.

Run with PYTHON_GIL=0 and PYTHONPATH set to the selected Pounce src directory.
The client validates each entire response or SSE chunk over loopback TCP.
"""

import argparse
import asyncio
import json
import platform
import sys
import sysconfig
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter_ns, thread_time_ns

from pounce.asgi import bridge
from pounce.asgi._fanout import SSEFanout
from pounce.testing import TestServer

READY = b": ready\n\n"
GET = b"GET / HTTP/1.1\r\nHost: app\r\n\r\n"
LIVE = b"GET /live HTTP/1.1\r\nHost: app\r\n\r\n"
WARM = 5


def chunk(data):
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


async def head(reader):
    raw = await reader.readuntil(b"\r\n\r\n")
    assert raw.startswith(b"HTTP/1.1 200 ")
    return raw.lower()


async def get(reader, writer):
    writer.write(GET)
    headers = await head(reader)
    assert b"content-length: 2\r\n" in headers
    assert await reader.readexactly(2) == b"ok"


async def control(server, clients=16, rounds=200):
    """Closed-loop persistent connections. Measure after warming all clients."""
    pairs = await asyncio.gather(
        *(asyncio.open_connection(server.host, server.port) for _ in range(clients))
    )

    async def run(reader, writer, count):
        for _ in range(count):
            await get(reader, writer)

    try:
        await asyncio.gather(*(run(*pair, WARM) for pair in pairs))
        start = perf_counter_ns()
        await asyncio.gather(*(run(*pair, rounds) for pair in pairs))
        duration = perf_counter_ns() - start
        return {
            "requests": clients * rounds,
            "connections": clients,
            "rps": clients * rounds * 1e9 / duration,
        }
    finally:
        for _, writer in pairs:
            writer.close()
        await asyncio.gather(*(writer.wait_closed() for _, writer in pairs))


async def stream(server, n, frames):
    """One trigger per update. Stop the timer on the last complete chunk."""
    events = [asyncio.Event() for _ in frames]
    counts = [0] * len(events)
    stamps = [0] * len(events)
    ready = asyncio.Event()
    connected = 0
    # Bound connection establishment only. All readers participate in every tick.
    dialing = asyncio.Semaphore(16)

    async def viewer():
        nonlocal connected
        writer = None
        try:
            async with dialing:
                reader, writer = await asyncio.open_connection(server.host, server.port)
                writer.write(LIVE)
                headers = await head(reader)
                assert b"transfer-encoding: chunked" in headers
                assert await reader.readexactly(len(chunk(READY))) == chunk(READY)
            connected += 1
            if connected == n:
                ready.set()
            for i, expected in enumerate(frames):
                assert await reader.readexactly(len(expected)) == expected
                counts[i] += 1
                if counts[i] == n:
                    stamps[i] = perf_counter_ns()
                    events[i].set()
            assert await reader.readexactly(5) == b"0\r\n\r\n"
        finally:
            if writer is not None:
                writer.close()
                await writer.wait_closed()

    async with asyncio.TaskGroup() as tasks:
        for _ in range(n):
            tasks.create_task(viewer())
        await ready.wait()
        reader, writer = await asyncio.open_connection(server.host, server.port)
        times = []
        try:
            for i, event in enumerate(events):
                start = perf_counter_ns()
                await get(reader, writer)
                await event.wait()
                times.append((stamps[i] - start) / 1e6)
        finally:
            writer.close()
            await writer.wait_closed()
    return times[WARM:-1]


async def measure(n, steps, batch):
    pulses = [asyncio.Event() for _ in range(steps + WARM + 1)]
    bodies = [f"data: {i:06d} ".encode() + b"x" * 96 + b"\n\n" for i in range(len(pulses))]
    cpu = []
    group = None

    async def app(scope, receive, send):
        nonlocal group
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            return
        await receive()
        if scope["path"] == "/":
            if n:
                cpu.append(thread_time_ns())
                pulses[len(cpu) - 1].set()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-length", b"2")],
                }
            )
            await send({"type": "http.response.body", "body": b"ok"})
            return
        if batch and group is None:
            group = SSEFanout(batch=True)
        with group.bind() if group else nullcontext():
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")],
                }
            )
        await send({"type": "http.response.body", "body": READY, "more_body": True})
        for pulse, body in zip(pulses, bodies, strict=True):
            await pulse.wait()
            await send({"type": "http.response.body", "body": body, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    with TestServer(app, compression=False, worker_mode="async") as server:
        async with asyncio.timeout(60):
            if not n:
                return await control(server)
            times = await stream(server, n, [chunk(body) for body in bodies])
    costs = [(cpu[i + 1] - cpu[i]) / 1e6 for i in range(WARM, WARM + steps)]
    assert len(times) == len(costs) == steps
    return {
        "viewers": n,
        "batch": batch,
        "last_ms": times,
        "cpu_ms": costs,
        "median_ms": median(times),
        "median_cpu_ms": median(costs),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--viewers", type=int, nargs="+", default=[16, 128, 512])
    parser.add_argument("--steps", type=int, default=60)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    if (
        sys.version_info[:2] != (3, 14)
        or not sysconfig.get_config_var("Py_GIL_DISABLED")
        or sys._is_gil_enabled()
    ):
        parser.error("Use free-threaded CPython 3.14 with PYTHON_GIL=0")
    if not __debug__ or min(*args.viewers, args.steps) < 1:
        parser.error("Use positive counts and enable assertions for validation")
    root = Path(bridge.__file__).resolve().parent
    results = []
    report = {
        "python": sys.version,
        "platform": platform.platform(),
        "gil": sys._is_gil_enabled(),
        "sources": {
            f: sha256((root / f).read_bytes()).hexdigest()
            for f in ("bridge.py", "_fanout.py", "../protocols/h1.py")
        },
        "streams": results,
        "complete": False,
    }
    try:
        report["get"] = asyncio.run(measure(0, 0, False))
        for n in args.viewers:
            order = (True, False) if args.reverse else (False, True)
            results.extend(asyncio.run(measure(n, args.steps, batch)) for batch in order)
        assert not sys._is_gil_enabled()
        report["complete"] = True
    finally:
        args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
