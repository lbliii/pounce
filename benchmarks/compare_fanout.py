"""Local HTTP/1.1 SSE fanout comparison, one serving worker, separate uvloop driver.

Install benchmarks/comparison-requirements.txt in CPython 3.14t. From the
Pounce root run PYTHONPATH=src PYTHON_GIL=0 python -m benchmarks.compare_fanout.
"""

import argparse
import asyncio
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import sysconfig
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from itertools import pairwise
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from benchmarks.apps.fanout import READY, frame

ROOT = Path(__file__).resolve().parents[1]
APP = "benchmarks.apps.fanout:app"
HOST = "127.0.0.1"
CONFIGS = (
    "pounce",
    "uvicorn-h11",
    "granian-asyncio",
    "hypercorn",
    "pounce-batch",
    "uvicorn-native",
    "granian-uvloop",
    "hypercorn-uvloop",
)
WARM = 5


def command(name, port):
    address = ["--host", HOST, "--port", str(port), "--workers", "1"]
    if name.startswith("pounce"):
        return [
            "pounce",
            "serve",
            "--app",
            APP,
            *address,
            "--worker-mode",
            "async",
            "--no-compression",
            "--no-access-log",
        ]
    if name.startswith("uvicorn"):
        native = name.endswith("native")
        return [
            "uvicorn",
            APP,
            *address,
            "--loop",
            "uvloop" if native else "asyncio",
            "--http",
            "httptools" if native else "h11",
            "--no-access-log",
        ]
    loop = "uvloop" if name.endswith("uvloop") else "asyncio"
    if name.startswith("granian"):
        return [
            "granian",
            APP,
            *address,
            "--interface",
            "asgi",
            "--loop",
            loop,
            "--http",
            "1",
            "--backpressure",
            "4096",
            "--runtime-threads",
            "1",
        ]
    return ["hypercorn", "--bind", f"{HOST}:{port}", "--workers", "1", "-k", loop, APP]


@contextmanager
def server(name, record, log, *, workers=1, app=APP, shared=False):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    cmd = command(name, port)
    cmd[cmd.index("--workers") + 1] = str(workers)
    cmd[cmd.index(APP)] = app
    record["command"] = cmd
    env = {
        **os.environ,
        "SSE_DIRECT": str(int(name in ("pounce-direct", "pounce-chunks", "pounce-grouped"))),
        "SSE_CHUNKS": str(int(name in ("pounce-chunks", "pounce-grouped"))),
        "SSE_GROUPED": str(int(name == "pounce-grouped")),
        "SSE_SHARED": str(int(shared)),
        "POUNCE_BENCH_BATCH": str(int(name == "pounce-batch")),
        "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT))),
        "PYTHON_GIL": "0",
    }
    with log.open("w") as stream:
        proc = subprocess.Popen(
            [sys.executable, "-m", *cmd],
            env=env,
            cwd=ROOT,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            yield proc, port
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                record["exit"] = proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise


async def connect(proc, port):
    for _ in range(200):
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited during startup with status {proc.returncode}")
        try:
            return await asyncio.open_connection(HOST, port)
        except ConnectionRefusedError:
            await asyncio.sleep(0.05)
    raise TimeoutError("Server did not open its loopback listener")


async def headers(reader):
    lines = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
    if not lines[0].startswith(b"HTTP/1.1 200 "):
        raise RuntimeError(lines[0])
    return {
        key.lower(): val.strip().lower()
        for key, _, val in (line.partition(b":") for line in lines[1:])
    }


async def request(pair, path):
    reader, writer = pair
    writer.write(b"GET " + path + b" HTTP/1.1\r\nHost: localhost\r\n\r\n")
    fields = await headers(reader)
    return await reader.readexactly(int(fields[b"content-length"]))


async def payload(reader):
    """Reassemble the SSE body independently of TCP and HTTP chunk boundaries."""
    pending = b""
    while True:
        line = await reader.readuntil(b"\r\n")
        size = int(line.split(b";")[0], 16)
        data = await reader.readexactly(size + 2)
        if data[-2:] != b"\r\n":
            raise ValueError("Malformed HTTP chunk terminator")
        if not size:
            if pending:
                raise ValueError("Truncated SSE message")
            return
        pending += data[:-2]
        while b"\n\n" in pending:
            event, _, pending = pending.partition(b"\n\n")
            yield event + b"\n\n"


class Clients:
    def __init__(self, port):
        self.port = port
        self.count = 0
        self.ready = asyncio.Event()
        self.received = 0
        self.complete = asyncio.Event()
        self.expected = b""
        self.remaining: tuple[bytes, ...] = ()
        self.sequence = 0
        self.start = 0
        self.first = 0
        self.last = 0
        self.finished = False
        self.dial = asyncio.Semaphore(16)

    async def subscriber(self):
        writer = None
        try:
            async with self.dial:
                reader, writer = await asyncio.open_connection(HOST, self.port)
                writer.write(
                    b"GET /live HTTP/1.1\r\nHost: localhost\r\nAccept: text/event-stream\r\n\r\n"
                )
                fields = await headers(reader)
                if (
                    fields.get(b"transfer-encoding") != b"chunked"
                    or fields.get(b"content-type") != b"text/event-stream"
                    or b"content-encoding" in fields
                ):
                    raise ValueError(fields)
                messages = payload(reader)
                if await anext(messages) != READY:
                    raise ValueError("Missing SSE greeting")
                seen = self.sequence
                self.count += 1
                self.ready.set()
            async for data in messages:
                if data != self.expected or seen + 1 != self.sequence:
                    raise ValueError(f"Incorrect, duplicate or unordered event after {seen}")
                for expected in self.remaining:
                    if await anext(messages) != expected:
                        raise ValueError(f"Incorrect SSE burst after {seen}")
                seen += 1
                self.received += 1
                if self.received == 1:
                    self.first = perf_counter_ns()
                if self.received == self.count:
                    self.last = perf_counter_ns()
                    self.complete.set()
            if not self.finished or seen != self.sequence:
                raise ValueError("Premature end of stream")
        finally:
            if writer is not None:
                writer.close()
                await writer.wait_closed()

    async def grow(self, tasks, n):
        for _ in range(n - self.count):
            tasks.create_task(self.subscriber())
        while self.count < n:
            self.ready.clear()
            await self.ready.wait()

    async def broadcast(self, control, size):
        self.sequence += 1
        self.received = 0
        self.complete.clear()
        self.expected = frame(self.sequence, size)
        path = f"/tick?{size}".encode()
        self.start = perf_counter_ns()
        if await request(control, path) != b"ok":
            raise ValueError("Invalid trigger response")
        await self.complete.wait()
        return [(self.first - self.start) / 1e6, (self.last - self.start) / 1e6]


async def exercise(proc, port, record, options):
    control = await connect(proc, port)
    clients = Clients(port)

    async def stats():
        result = json.loads(await request(control, b"/stats"))
        times = result.pop("cpu_ns")
        if result["gil"] or not result["free_threaded"] or not result["python"].startswith("3.14."):
            raise RuntimeError(f"Invalid worker interpreter: {result}")
        if (
            result["seq"] != clients.sequence
            or result["subscribers"] != clients.count
            or result["batch"] != (record["name"] == "pounce-batch")
        ):
            raise RuntimeError(f"Invalid server state: {result}")
        result.pop("seq")
        result.pop("subscribers")
        if record.setdefault("runtime", result) != result:
            raise RuntimeError("Worker runtime changed mid-sample")
        return times

    try:
        async with asyncio.TaskGroup() as tasks:
            for n in options.viewers:
                async with asyncio.timeout(75):
                    await clients.grow(tasks, n)
                    for size in record["sizes"]:
                        for _ in range(WARM):
                            await clients.broadcast(control, size)
                        await stats()
                        samples = [
                            await clients.broadcast(control, size) for _ in range(options.steps)
                        ]
                        await clients.broadcast(control, size)
                        times = await stats()
                        if len(times) != options.steps + 1:
                            raise ValueError("Incomplete server CPU sample")
                        record["samples"].append(
                            {
                                "viewers": n,
                                "bytes": size,
                                "first_ms": [s[0] for s in samples],
                                "last_ms": [s[1] for s in samples],
                                "cpu_ms": [(b - a) / 1e6 for a, b in pairwise(times)],
                            }
                        )
            clients.finished = True
            await request(control, b"/finish")
    finally:
        control[1].close()
        await control[1].wait_closed()


def main():
    import uvloop

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--viewers", type=int, nargs="+", default=[1, 16, 64, 128, 512, 1024])
    parser.add_argument("--sizes", type=int, nargs="+", default=[112, 1024])
    parser.add_argument("--steps", type=int, default=50)
    parser.add_argument("--rounds", type=int, default=len(CONFIGS))
    parser.add_argument("--servers", nargs="+", choices=CONFIGS, default=CONFIGS)
    options = parser.parse_args()
    if (
        sys.version_info[:2] != (3, 14)
        or not sysconfig.get_config_var("Py_GIL_DISABLED")
        or sys._is_gil_enabled()
    ):
        parser.error("Run with free-threaded Python 3.14 and PYTHON_GIL=0")
    if (
        sorted(set(options.viewers)) != options.viewers
        or min(*options.viewers, options.steps, options.rounds) < 1
        or min(options.sizes) < 16
    ):
        parser.error("Use increasing positive counts and frames of at least 16 bytes")
    output = options.output
    output.mkdir(parents=True, exist_ok=True)
    results = []
    files = [
        "src/pounce/asgi/_fanout.py",
        "src/pounce/asgi/bridge.py",
        "src/pounce/protocols/h1.py",
        "benchmarks/apps/fanout.py",
        "benchmarks/compare_fanout.py",
    ]
    report = {
        "local_snapshot": True,
        "started": datetime.now(UTC).isoformat(),
        "machine": platform.platform(),
        "driver": sys.version,
        "gil": sys._is_gil_enabled(),
        "warmups": WARM,
        "options": vars(options),
        "versions": {
            p: version(p) for p in ("uvicorn", "uvloop", "httptools", "granian", "hypercorn", "h11")
        },
        "pounce_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "sha256": {f: sha256((ROOT / f).read_bytes()).hexdigest() for f in files},
        "trials": results,
        "complete": False,
    }
    servers = options.servers
    for index in range(options.rounds):
        # Balanced positions and predecessors over an even number of rounds.
        order = [
            servers[(index + (j + 1) // 2 * (-1 if j % 2 else 1)) % len(servers)]
            for j in range(len(servers))
        ]
        for name in order:
            log = output / f"{name}-{index}.log"
            record: dict[str, Any] = {
                "round": index,
                "name": name,
                "samples": [],
                "sizes": options.sizes[::-1] if index % 2 else options.sizes,
            }
            results.append(record)
            try:
                with (
                    server(name, record, log) as (proc, port),
                    asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner,
                ):
                    runner.run(asyncio.wait_for(exercise(proc, port, record, options), timeout=180))
                print(index, name, record["runtime"]["loop"], record["exit"], flush=True)
                report["complete"] = len(results) == len(servers) * options.rounds
            except BaseException as exc:
                record["failure"] = repr(exc)
                print(log.read_text()[-1800:], file=sys.stderr)
                raise
            finally:
                (output / "results.json").write_text(json.dumps(report, default=str) + "\n")


if __name__ == "__main__":
    main()
