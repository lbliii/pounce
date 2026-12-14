"""Rotating free-threaded loopback comparison. See benchmarks/README.md for limits."""

import argparse
import hashlib
import importlib
import json
import os
import platform
import socket
import sys
from importlib.metadata import version
from pathlib import Path

import pounce
from benchmarks.fixed_rate import run_fixed_rate
from benchmarks.run_benchmark import _server_command, _start_server, _stop_server, _TelemetrySampler
from pounce._runtime import resolve_worker_model

_PAGE = (
    b'<main><h1>Session zero planning</h1><article class="thread">Welcome to the campaign.</article>'
    b'<article class="thread">Post your character hooks before Friday.</article>'
    b'<article class="thread">The first scene opens at the spaceport.</article></main>'
)
_EVENT = b'event: forum\ndata: {"tenant": "Local Table", "event": "connected"}\n\n'


def _cpu_seconds(pid: int) -> dict[int, float]:
    """Count user and system time once per process, including supervisors."""
    root = importlib.import_module("psutil").Process(pid)
    return {
        process.pid: sum(process.cpu_times()[:2])
        for process in [root, *root.children(recursive=True)]
    }


def _efficiency(result: dict, before: dict[int, float], after: dict[int, float]) -> dict:
    if before.keys() != after.keys():
        raise RuntimeError("Server process tree changed during sample")
    cpu = sum(after.values()) - sum(before.values())
    if cpu <= 0:
        raise RuntimeError("CPU counter did not advance, increase the sample duration")
    raw = json.loads(result["load_tool_stdout"])
    successful = raw["completed"] - raw["status_errors"] - raw["response_errors"]
    return {
        **raw,
        "errors": result["errors"],
        "successful": successful,
        "successful_per_cpu_second": successful / cpu,
        "cpu_seconds": cpu,
        "successful_per_second": successful / raw["elapsed_seconds"],
        "scheduled_p99_ms": result["p99_latency_ms"],
    }


def _sample(server: str, workers: int, args: argparse.Namespace) -> dict:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = _server_command(
        "pounce" if server.startswith("pounce") else server, "chirp", port, workers
    )
    if server == "uvicorn":
        command += ["--loop", "asyncio", "--http", "h11"]
        model = "process (async)" if workers > 1 else "single (async)"
    else:
        mode = "async" if server == "pounce-async" else "auto"
        command += ["--worker-mode", mode]
        model = resolve_worker_model(mode, workers)
    if args.server_cpus:
        command = ["taskset", "-c", args.server_cpus, *command]
    url = f"http://127.0.0.1:{port}"
    proc = _start_server(command, port, timeout=15)

    def load(seconds: float) -> dict:
        return run_fixed_rate(
            url + "/threads/1",
            duration=seconds,
            connections=args.connections,
            rate=args.rate,
            expected_body=_PAGE,
            driver_timing=args.driver_timing,
        )

    try:
        warmup = load(1)
        with _TelemetrySampler(proc.pid) as telemetry:
            before = _cpu_seconds(proc.pid)
            result = load(args.duration)
            after = _cpu_seconds(proc.pid)
        # The fixture returns exactly one complete event. This separate
        # phase includes HTTP setup and final framing in the latency.
        events = run_fixed_rate(
            url + "/events",
            duration=1,
            connections=args.connections,
            rate=100,
            expected_body=_EVENT,
            driver_timing=args.driver_timing,
        )
    finally:
        _stop_server(proc)
    row = {
        "server": server,
        "workers": workers,
        "model": model,
        "command": command,
        **_efficiency(result, before, after),
        "peak_rss_bytes": telemetry.result().peak_rss_bytes,
        "warmup_errors": warmup["errors"],
        "exit_code": proc.returncode,
        "first_event_p99_ms": events["p99_latency_ms"],
        "event_errors": events["errors"],
    }
    if args.driver_timing:
        row["event_driver_timing"] = json.loads(events["load_tool_stdout"])["driver_timing"]
    return row


def _host_limits() -> dict:
    """Record visible Linux cgroup v2 ceilings if the host exports them."""
    limits: dict[str, int | str | None] = {"available_driver_cpus": os.process_cpu_count()}
    for key in ("cpu.max", "memory.max"):
        path = Path("/sys/fs/cgroup") / key
        if path.is_file():
            limits[key] = path.read_text().strip()
    return limits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 2, 4, 8])
    parser.add_argument(
        "--servers",
        nargs="+",
        choices=["pounce", "pounce-async", "uvicorn"],
        default=["pounce", "uvicorn"],
    )
    parser.add_argument("--server-cpus", help="Linux taskset CPU list for server and its children")
    parser.add_argument(
        "--driver-timing",
        action="store_true",
        help="Separate scheduler, client queue and HTTP timing for diagnostics",
    )
    parser.add_argument("--rate", type=int, default=500)
    parser.add_argument("--connections", type=int, default=16)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if sys._is_gil_enabled():
        parser.error("Use free-threaded CPython with PYTHON_GIL=0")
    if min(args.rate, args.connections, args.duration, args.repeat, *args.workers) < 1:
        parser.error("Worker counts, rate, connections, duration and repetitions must be positive")
    root = Path(pounce.__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    packages = ["psutil", "h11"]
    if "uvicorn" in args.servers:
        packages.append("uvicorn")
    print(
        json.dumps(
            {
                "python": sys.version,
                "gil_enabled": sys._is_gil_enabled(),
                "platform": platform.platform(),
                "host_limits": _host_limits(),
                "source": str(root),
                "python_source_sha256": digest.hexdigest(),
                "versions": {pkg: version(pkg) for pkg in packages},
                "settings": vars(args),
            }
        ),
        flush=True,
    )
    failed = False
    for index in range(args.repeat):
        offset = index % len(args.servers)
        for workers in args.workers if index % 2 == 0 else reversed(args.workers):
            for server in args.servers[offset:] + args.servers[:offset]:
                row = _sample(server, workers, args)
                print(json.dumps({"repeat": index + 1, **row}), flush=True)
                if (
                    any(row[k] for k in ("errors", "event_errors", "warmup_errors", "exit_code"))
                    or not row["peak_rss_bytes"]
                ):
                    failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
