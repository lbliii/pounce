"""Rotating HTTP/1.1 comparison with a native client and checked response sizes."""

import argparse
import gzip
import http.client
import json
import platform
import socket
import subprocess
import sys
from contextlib import closing
from importlib.metadata import version
from pathlib import Path

from benchmarks.mixed import STREAMS, mixed_load
from benchmarks.run_benchmark import (
    WORKLOADS,
    _command_string,
    _raw_output_entries,
    _server_command,
    _start_server,
    _stop_server,
    _TelemetrySampler,
    build_profile_artifact,
    validate_artifact,
)
from benchmarks.scaling_profile import _PAGE, _cpu_seconds
from pounce._runtime import resolve_worker_model

SERVERS = ("pounce", "uvicorn-h11", "uvicorn-native", "hypercorn", "granian")
# workload, workers, concurrent connections, optional rate
CASES = {
    "chirp-32": ("chirp", 4, 32, 0),
    "chirp-4": ("chirp", 4, 4, 0),
    "chirp-10k": ("chirp", 4, 32, 10000),
    "chirp-single": ("chirp", 1, 32, 0),
    "echo-32": ("echo", 4, 32, 0),
    "mixed": ("chirp", 4, 4, 500),
}


def command(server: str, app: str, port: int, workers: int) -> list[str]:
    cmd = _server_command(server.split("-")[0], app, port, workers)
    if server == "uvicorn-native":
        cmd.extend(["--http", "httptools", "--loop", "uvloop"])
    elif server == "uvicorn-h11":
        cmd.extend(["--http", "h11", "--loop", "asyncio"])
    elif server == "pounce-async":
        cmd.extend(["--worker-mode", "async"])
    return cmd


def score(data: dict, size: int, target: int = 0) -> dict:
    counts = data["statusCodeDistribution"]
    good = counts.get("200", 0)
    total = sum(counts.values()) + sum(data["errorDistribution"].values())
    summary = data["summary"]
    if not good or summary["totalData"] != good * size or (target and total != target):
        raise ValueError(f"Check response bytes and request counts: {summary}, {counts}")
    latency = data["latencyPercentiles"]
    return {
        "total_requests": total,
        "errors": total - good,
        "req_per_sec": good / summary["total"],
        "p50_latency_ms": latency["p50"] * 1000,
        "p99_latency_ms": latency["p99"] * 1000,
        "p999_latency_ms": latency["p99.9"] * 1000,
    }


def sample(case: str, server: str, index: int, duration: int) -> dict:
    app, workers, connections, rate = CASES[case]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cmd = command(server, app, port, workers)
    if case == "mixed":
        cmd[cmd.index(WORKLOADS[app]["app"])] = "benchmarks.mixed:app"
    path = WORKLOADS[app]["path"]
    body = b"x" * 1024 if app == "echo" else None
    expected = body or _PAGE
    driver = [
        "oha",
        "--no-tui",
        "--output-format",
        "json",
        "--worker-threads",
        "2",
        "--disable-compression",
        "-w",
        "-t",
        "3s",
        "-c",
        str(connections),
        f"http://127.0.0.1:{port}{path}",
    ]
    if body:
        driver.extend(["-m", "POST", "-d", body.decode()])
    limit = (
        ["-q", str(rate), "-n", str(rate * duration), "--latency-correction"]
        if rate
        else ["-z", f"{duration}s"]
    )
    proc = _start_server(cmd, port, timeout=15)
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
            client.request(WORKLOADS[app]["method"], path, body)
            response = client.getresponse()
            if response.status != 200 or response.read() != expected:
                raise ValueError("Unexpected probe response")
        warm = subprocess.check_output([*driver, "-z", "1s"], timeout=10)
        if score(json.loads(warm), len(expected))["errors"]:
            raise RuntimeError("Warmup errors")
        with _TelemetrySampler(proc.pid, interval=0.5) as telemetry:
            before = _cpu_seconds(proc.pid)
            result: dict
            if case == "mixed":
                result = mixed_load(port)
                driver = ["mixed_load", str(port)]
            else:
                driver.extend(limit)
                run = subprocess.run(
                    driver, capture_output=True, text=True, timeout=duration * 4 + 10, check=True
                )
                result = {
                    **score(json.loads(run.stdout), len(expected), rate * duration),
                    "load_tool_stdout": run.stdout,
                    "load_tool_stderr": run.stderr,
                }
            after = _cpu_seconds(proc.pid)
    finally:
        _stop_server(proc)
    stats = telemetry.result()
    cpu = sum(after.values()) - sum(before.values())
    if before.keys() != after.keys() or cpu <= 0 or not stats.peak_rss_bytes or proc.returncode:
        raise RuntimeError(f"Invalid process or telemetry for {server}: {proc.returncode}")
    successful = result["total_requests"] - result["errors"]
    if case == "mixed":
        raw = json.loads(result["load_tool_stdout"])
        successful = raw["completed"] - raw["status_errors"] - raw["response_errors"]
    return {
        "server": server,
        "workload": case,
        "workers": workers,
        "sample_index": index,
        "command": _command_string(cmd),
        "driver": driver,
        **result,
        "cpu_seconds": cpu,
        "successes_per_cpu_second": successful / cpu,
        "peak_rss_bytes": stats.peak_rss_bytes,
        "worker_pids": stats.worker_pids,
        "cpu_percent_mean": stats.cpu_percent_mean,
        "cpu_percent_peak": stats.cpu_percent_peak,
        "telemetry_interval_seconds": stats.interval_seconds,
        "process_cpu_series": stats.process_cpu_series,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--duration", type=int, default=3)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if min(args.duration, args.repeat) < 1:
        parser.error("duration and repeat must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    packages = {
        p: version(p)
        for p in (
            "bengal-pounce",
            "h11",
            "uvicorn",
            "httptools",
            "uvloop",
            "granian",
            "hypercorn",
            "psutil",
            "milo-cli",
        )
    }
    tool = subprocess.check_output(["oha", "--version"], text=True).strip()
    runtime = "314" if sys._is_gil_enabled() else "314t"
    failed = False
    for case in args.cases:
        _, workers, connections, rate = CASES[case]
        servers = list(SERVERS)
        if runtime == "314t" and workers > 1:
            servers.append("pounce-async")
        rows = []
        for index in range(args.repeat):
            offset = index * 2 % len(servers)
            for server in servers[offset:] + servers[:offset]:
                row = sample(case, server, index + 1, args.duration)
                print(
                    runtime,
                    case,
                    index + 1,
                    server,
                    round(row["req_per_sec"]),
                    round(row["p99_latency_ms"], 3),
                    row["errors"],
                    flush=True,
                )
                rows.append(row)
                failed |= bool(row["errors"])
        mixed = case == "mixed"
        load_tool = "pounce-fixed-rate" if mixed else "oha"
        artifact = build_profile_artifact(
            profile=case,
            command=["python", "-m", "benchmarks.comparison", *sys.argv[1:]],
            server_command={row["server"]: row["command"] for row in rows},
            samples=rows,
            workers=workers,
            duration=2 if mixed else args.duration,
            connections=connections,
            threads=STREAMS + connections if mixed else 2,
            load_tool=load_tool,
            load_tool_version="mixed-v1" if mixed else tool,
            worker_mode=resolve_worker_model("auto", workers),
            raw_output=_raw_output_entries(rows, load_tool),
            extra={
                "target_rps": rate or None,
                "comparison_target": servers[1:],
                "comparison_target_version": packages,
                "macos": platform.mac_ver()[0],
                "streams": STREAMS if mixed else 0,
            },
        )
        validate_artifact(artifact)
        (args.output / f"{runtime}-{case}.json.gz").write_bytes(
            gzip.compress(json.dumps(artifact).encode(), mtime=0)
        )
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
