"""Run from the repository root with python -m benchmarks.stack_profile."""

import argparse
import asyncio
import json
import math
import statistics
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path

import h11

from benchmarks.drain_profile import _free_port
from benchmarks.run_benchmark import (
    _command_string,
    _nearest_rank,
    _TelemetrySampler,
    build_profile_artifact,
    compare_artifact,
    save_artifact,
    validate_artifact,
)
from benchmarks.streaming_profile import _wait_for_port

APP = "benchmarks.apps.stack:app"
PATHS = ("/suspense", "/updates/")


def _command(port: int, workers: int) -> list[str]:
    return [
        sys.executable,
        "-m",
        "pounce",
        "serve",
        "--app",
        APP,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--worker-mode",
        "async",
        "--workers",
        str(workers),
        "--no-access-log",
    ]


async def _page(port: int, path: str) -> tuple[float, float]:
    """Measure the first body bytes and complete response, including TCP setup."""
    start = time.perf_counter()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        conn = h11.Connection(h11.CLIENT)
        request = h11.Request(
            method="GET", target=path, headers=[("Host", "127.0.0.1"), ("Connection", "close")]
        )
        writer.write(conn.send(request) + conn.send(h11.EndOfMessage()))
        await writer.drain()
        first = None
        body = bytearray()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await reader.read(65536))
            elif isinstance(event, h11.Response):
                if event.status_code != 200:
                    raise RuntimeError(f"{path} returned {event.status_code}")
            elif isinstance(event, h11.Data):
                if first is None:
                    first = time.perf_counter()
                body.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                break
            else:
                raise RuntimeError(f"unexpected HTTP event {event!r}")
        end = time.perf_counter()
        validate_page(path, bytes(body))
        if first is None:
            raise RuntimeError(f"empty response for {path}")
        return (first - start) * 1000, (end - start) * 1000
    finally:
        writer.close()
        await writer.wait_closed()


def validate_page(path: str, body: bytes) -> None:
    if path == "/suspense":
        shell = body.find(b"waiting-for-panel")
        if shell < 0 or body.find(b"panel-complete") <= shell:
            raise ValueError("missing or out-of-order Suspense fragment")
    elif b"<li>Last update</li>" not in body:
        raise ValueError("missing Plume list item")


def check_regression(baseline: dict, candidate: dict) -> None:
    """Only compare repeated samples with equivalent driver and runtime settings."""
    validate_artifact(baseline)
    for field in (
        "workload",
        "connections",
        "workers",
        "worker_mode",
        "python_gil_mode",
        "load_tool",
        "load_tool_version",
        "hardware",
        "os",
    ):
        if baseline[field] != candidate[field]:
            raise ValueError(f"baseline mismatch for {field}")
    report = compare_artifact(baseline, candidate)
    workloads = {group.workload for group in report.comparisons}
    if report.missing or report.skipped or workloads != {path.strip("/") for path in PATHS}:
        raise ValueError("need repeated samples of both stack routes")
    if report.regressed:
        detail = [f"{group.workload}: {group.reasons}" for group in report.regressions]
        raise RuntimeError(f"stack regression: {detail}")


async def _sample(port: int, path: str, pages: int, workers: int, index: int, pid: int) -> dict:
    with _TelemetrySampler(pid) as sampler:
        start = time.perf_counter()
        async with asyncio.timeout(30), asyncio.TaskGroup() as group:
            tasks = [group.create_task(_page(port, path)) for _ in range(pages)]
        elapsed = time.perf_counter() - start
    stats = sampler.result()
    first, complete = zip(*(task.result() for task in tasks), strict=True)
    return {
        "server": "pounce",
        "workload": path.strip("/"),
        "workers": workers,
        "duration_s": elapsed,
        "threads": 1,
        "connections": pages,
        "req_per_sec": pages / elapsed,
        "avg_latency_ms": statistics.mean(complete),
        "p50_latency_ms": statistics.median(complete),
        "p99_latency_ms": _nearest_rank(list(complete), 99),
        "first_body_p50_ms": statistics.median(first),
        "first_body_p99_ms": _nearest_rank(list(first), 99),
        "total_requests": pages,
        "errors": 0,
        "sample_index": index,
        "peak_rss_bytes": stats.peak_rss_bytes,
        "cpu_percent_mean": stats.cpu_percent_mean,
        "cpu_percent_peak": stats.cpu_percent_peak,
        "worker_pids": stats.worker_pids,
        "process_cpu_series": stats.process_cpu_series,
    }


async def _run(port: int, workers: int, pages: int, repeat: int, pid: int) -> list[dict]:
    samples = []
    for path in PATHS:
        async with asyncio.timeout(15):
            await _page(port, path)
        for index in range(1, repeat + 1):
            sample = await _sample(port, path, pages, workers, index, pid)
            samples.append(sample)
            print(
                f"{path} first body p50 {sample['first_body_p50_ms']:.1f} ms, "
                f"complete p99 {sample['p99_latency_ms']:.1f} ms"
            )
    return samples


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=100)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--compare-baseline", type=Path)
    parser.add_argument("--artifact-output", required=True, type=Path)
    args = parser.parse_args()
    if min(args.pages, args.workers, args.repeat) < 1:
        parser.error("pages, workers and repeat must all be positive")
    baseline = None
    if args.compare_baseline:
        if args.compare_baseline.resolve() == args.artifact_output.resolve():
            parser.error("baseline and output must be different files")
        baseline = json.loads(args.compare_baseline.read_text())
    port = _free_port()
    command = _command(port, args.workers)
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL)
    try:
        if not _wait_for_port(port, timeout=15) or proc.poll() is not None:
            raise RuntimeError("Pounce did not start")
        samples = asyncio.run(_run(port, args.workers, args.pages, args.repeat, proc.pid))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    if proc.returncode != 0:
        raise RuntimeError(f"Pounce failed to exit cleanly ({proc.returncode})")
    artifact = build_profile_artifact(
        profile="stack",
        command=[sys.executable, "-m", "benchmarks.stack_profile", *sys.argv[1:]],
        server_command={"pounce:stack": _command_string(command)},
        samples=samples,
        workers=args.workers,
        worker_mode="async",
        duration=math.ceil(sum(s["duration_s"] for s in samples)),
        connections=args.pages,
        threads=1,
        load_tool="stack_profile.py",
        load_tool_version="1",
        extra={
            "stack_versions": {
                name: version(name)
                for name in ("bengal-pounce", "bengal-chirp", "plume-pages", "kida-templates")
            }
        },
    )
    save_artifact(artifact, args.artifact_output)
    if baseline is not None:
        check_regression(baseline, artifact)


if __name__ == "__main__":
    main()
