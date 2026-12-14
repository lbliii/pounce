"""
SSE stress test — checks sustained, ordered delivery and peak memory growth.

Opens 100 concurrent SSE connections to two Pounce workers, holds them open
for 10 seconds while reading events, then verifies:
1. All connections stayed open and received events.
2. Combined client and server peak RSS growth stayed within the test budget.

Marked with ``@pytest.mark.benchmark`` — run via ``poe bench`` or
``pytest -m benchmark``.

"""

import asyncio
import hashlib
import json
import os
import platform
import queue
import resource
import socket
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path

import httpx
import pytest

from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.worker import Worker

# ---------------------------------------------------------------------------
# SSE app (inlined — same as conftest but self-contained for benchmark)
# ---------------------------------------------------------------------------


async def _sse_app(scope: Scope, receive: Receive, send: Send) -> None:
    """ASGI app that streams SSE events every 50ms."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return

    # Worker startup, drain and shutdown are lifecycle notifications.
    if scope["type"] != "http":
        return

    message = await receive()
    if scope["path"] == "/echo":
        payload = bytearray(message.get("body", b""))
        while message.get("more_body"):
            message = await receive()
            payload.extend(message.get("body", b""))
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(payload)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": bytes(payload)})
        return
    if scope["path"] == "/probe":
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]}
        )
        await send({"type": "http.response.body", "body": b"ok"})
        return

    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/event-stream"),
                (b"cache-control", b"no-cache"),
                (b"connection", b"keep-alive"),
            ],
        }
    )

    tick = 0
    while True:
        chunk = f"data: tick {tick}\n\n".encode()
        await send({"type": "http.response.body", "body": chunk, "more_body": True})
        tick += 1
        await asyncio.sleep(0.05)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_rss_mb() -> float:
    """Return the process high-water RSS in megabytes."""
    usage = resource.getrusage(resource.RUSAGE_SELF)
    rss = usage.ru_maxrss
    if platform.system() == "Darwin":
        return rss / (1024 * 1024)
    return rss / 1024


def _create_socket() -> socket.socket:
    """Create a bound, listening, non-blocking socket on an ephemeral port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(2048)
    sock.setblocking(False)
    return sock


def _descriptor_count() -> int:
    return len(os.listdir("/proc/self/fd" if platform.system() == "Linux" else "/dev/fd"))


def _current_rss_mb() -> float | None:
    """Sample current RSS separately from the high-water mark on Linux."""
    if platform.system() != "Linux":
        return None
    pages = int(Path("/proc/self/statm").read_text().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)


async def _pipeline(addr: tuple[str, int], seed: str) -> None:
    """Verify two independent POST bodies and a final probe on one busy socket."""
    bodies = []
    for index in range(2):
        stream = hashlib.shake_256(f"{seed}/{index}".encode())
        length = 1 + int.from_bytes(stream.digest(2)) % 8192
        bodies.append(stream.digest(length))
    async with asyncio.timeout(3):
        reader, writer = await asyncio.open_connection(*addr)
        try:
            for body in bodies:
                writer.write(
                    f"POST /echo HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                    + body
                )
            writer.write(b"GET /probe HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            await writer.drain()
            for expected in [*bodies, b"ok"]:
                headers = (await reader.readuntil(b"\r\n\r\n")).lower()
                assert headers.startswith(b"http/1.1 200 ")
                assert f"\r\ncontent-length: {len(expected)}\r\n".encode() in headers
                assert await reader.readexactly(len(expected)) == expected
            assert await reader.read(1) == b""
        finally:
            writer.close()
            await writer.wait_closed()


@asynccontextmanager
async def _get(
    transport: httpx.AsyncBaseTransport, url: str, *, events: bool = False
) -> AsyncIterator[httpx.Response]:
    """Keep client response cycles out of the combined process memory budget.

    AsyncClient wraps each stream to record elapsed time, retaining the
    response through its own stream until cyclic GC. We already measure
    time to first event. Use the same HTTP transport and explicit timeouts,
    and close the response even when cancellation interrupts a read.
    """
    request = httpx.Request(
        "GET",
        url,
        headers={"accept": "text/event-stream"} if events else {},
        extensions={"timeout": httpx.Timeout(3).as_dict()},
    )
    response = await transport.handle_async_request(request)
    try:
        yield response
    finally:
        await response.aclose()


async def _hold_sse_connection(
    transport: httpx.AsyncBaseTransport,
    url: str,
    duration: float,
    started_stream: asyncio.Event | None = None,
) -> tuple[int, float]:
    """Decode complete SSE lines and require ordered ticks through the deadline."""
    loop = asyncio.get_running_loop()
    count = 0
    started = loop.time()
    first_ms = 0.0
    async with _get(transport, url, events=True) as response:
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/event-stream"
        deadline = loop.time() + duration
        lines = response.aiter_lines()
        async for line in lines:
            assert line == f"data: tick {count}"
            assert await anext(lines, None) == "", "Missing SSE event terminator"
            if not count:
                first_ms = 1000 * (loop.time() - started)
                if started_stream is not None:
                    started_stream.set()
            count += 1
            if loop.time() >= deadline:
                return count, first_ms
    raise AssertionError(f"SSE ended before the hold window after {count} ticks")


# ---------------------------------------------------------------------------
# Benchmark
# ---------------------------------------------------------------------------

_NUM_CONNECTIONS = 100
_HOLD_DURATION = 10.0  # seconds
_RSS_GROWTH_LIMIT_MB = 50.0  # generous ceiling for CI environments


@pytest.mark.benchmark
@pytest.mark.timeout(60 + 20 * int(os.environ.get("POUNCE_SSE_CYCLES", "1")))
def test_sse_stress_no_leak() -> None:
    """Hold concurrent streams for the whole window and bound peak RSS growth."""
    config = ServerConfig(
        host="127.0.0.1",
        port=0,
        access_log=False,
        compression=False,
        max_connections=500,
        startup_timeout=3.0,
        worker_startup_failure="shutdown",
    )
    sock = _create_socket()
    addr = sock.getsockname()
    shutdown = threading.Event()

    ready: queue.Queue[tuple[str, int, str | None]] = queue.Queue()
    threads: list[threading.Thread] = []

    workers: list[Worker] = []

    seed = int(os.environ.get("POUNCE_RECOVERY_SEED", "42"))
    log = os.environ.get("POUNCE_RECOVERY_LOG")

    async def _cycle(wave: int) -> list[tuple[int, float]]:
        limits = httpx.Limits(max_connections=_NUM_CONNECTIONS + 1)
        base_url = f"http://{addr[0]}:{addr[1]}"
        events = base_url + "/events"
        async with httpx.AsyncHTTPTransport(limits=limits, trust_env=False) as transport:
            async with asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(_hold_sse_connection(transport, events, _HOLD_DURATION))
                    for _ in range(_NUM_CONNECTIONS)
                ]
                for probe in range(5):
                    await asyncio.sleep(_HOLD_DURATION / 6)
                    await _pipeline(addr, f"{seed}/{wave}/{probe}")
                    # Cancel a reader waiting for its next event, then reconnect.
                    started_stream = asyncio.Event()
                    async with asyncio.timeout(4), asyncio.TaskGroup() as readers:
                        reader = readers.create_task(
                            _hold_sse_connection(transport, events, _HOLD_DURATION, started_stream)
                        )
                        await started_stream.wait()
                        reader.cancel()
                    assert reader.cancelled()
                    await _hold_sse_connection(transport, events, 0)
                    async with _get(transport, base_url + "/probe") as response:
                        assert response.status_code == 200
                        assert await response.aread() == b"ok"
            return [task.result() for task in tasks]

    async def _run() -> list[int]:
        cycles = int(os.environ.get("POUNCE_SSE_CYCLES", "1"))
        assert cycles > 0
        baseline = _descriptor_count()
        warm_rss = None
        print(f"Recovery seed={seed} initial_fds={baseline}")
        for wave in range(1, cycles + 1):
            observations = await _cycle(wave)
            results = [count for count, _ in observations]
            assert len(results) == _NUM_CONNECTIONS
            assert min(results) > 5
            # Reuse the same workers across waves. An orphaned stream or
            # a lost admission slot must fail before another wave starts.
            deadline = asyncio.get_running_loop().time() + 4
            while True:
                slots = [worker._active_connection_count() for worker in workers]
                fds = _descriptor_count()
                if (
                    not any(slots) and fds <= baseline
                ) or asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(0.02)
            rss = _current_rss_mb()
            if wave == 1:
                warm_rss = rss
            row = json.dumps(
                {
                    "seed": seed,
                    "wave": wave,
                    "active_slots": slots,
                    "fds": fds,
                    "initial_fds": baseline,
                    "current_rss_mb": rss,
                    "rss_change_since_first_wave_mb": rss - warm_rss
                    if rss is not None and warm_rss is not None
                    else None,
                    "peak_rss_mb": _get_rss_mb(),
                    "first_event_p99_ms": sorted(ms for _, ms in observations)[
                        ceil(0.99 * len(observations)) - 1
                    ],
                    "min_ticks": min(results),
                }
            )
            print(row, flush=True)
            if log:
                with Path(log).open("a") as output:
                    print(row, file=output)
            assert not any(slots), row
            assert fds <= baseline, row
        return results

    try:
        for i in range(2):
            worker = Worker(
                config,
                _sse_app,
                sock.dup(),
                worker_id=i,
                shutdown_event=shutdown,
                max_connections=250,
                startup_status_queue=ready,
            )
            workers.append(worker)
            thread = threading.Thread(target=worker.run, daemon=True)
            thread.start()
            threads.append(thread)
        for _ in threads:
            status, worker_id, detail = ready.get(timeout=5)
            assert status == "serving", f"Worker {worker_id} failed startup: {detail}"

        rss_before = _get_rss_mb()
        results = asyncio.run(_run())
        rss_after = _get_rss_mb()
        rss_growth = rss_after - rss_before
    finally:
        shutdown.set()
        for thread in threads:
            thread.join(timeout=5)
        sock.close()

    assert all(not thread.is_alive() for thread in threads)
    connected = sum(1 for r in results if r > 0)
    total_events = sum(results)

    print(
        f"\n  [SSE stress] {connected}/{_NUM_CONNECTIONS} connections received events"
        f"\n  [SSE stress] {total_events} total events across all connections"
        f"\n  [SSE stress] RSS before={rss_before:.1f}MB, after={rss_after:.1f}MB, "
        f"growth={rss_growth:.1f}MB"
    )

    assert connected == _NUM_CONNECTIONS
    assert min(results) > 5, f"Too few ticks on the slowest stream: {min(results)}"

    # Memory growth should be bounded
    assert rss_growth < _RSS_GROWTH_LIMIT_MB, (
        f"RSS grew {rss_growth:.1f}MB during SSE stress test (limit: {_RSS_GROWTH_LIMIT_MB}MB)"
    )
