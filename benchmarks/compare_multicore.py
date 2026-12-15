"""Compare native worker pools on the same local, verified HTTP/1.1 SSE feed."""

import argparse
import asyncio
import json
import os
import platform
import sys
import sysconfig
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns
from typing import Any

from benchmarks.apps.fanout import frame
from benchmarks.compare_fanout import ROOT, WARM, Clients, connect, headers, server

CHUNKS = ("pounce-chunks", "pounce-grouped")
DIRECT = ("pounce-direct", *CHUNKS)
SHARED = ("pounce-shared", *DIRECT)
SERVERS = (
    "pounce",
    "uvicorn-native",
    *SHARED,
    "granian-uvloop",
    "hypercorn-uvloop",
    "uvicorn-h11",
)


async def trigger(pairs, path):
    # Put the requests on all control connections before waiting for any reply.
    raw = b"GET " + path + b" HTTP/1.1\r\nHost: localhost\r\n\r\n"
    for _, writer in pairs:
        writer.write(raw)
    replies = []
    for reader, _ in pairs:
        fields = await headers(reader)
        replies.append(await reader.readexactly(int(fields[b"content-length"])))
    return replies


async def stats(pairs):
    rows = [json.loads(data) for data in await trigger(pairs, b"/worker")]
    if any(r["gil"] or not r["free_threaded"] or r["python"] != sys.version for r in rows):
        raise RuntimeError("Unexpected interpreter in the worker pool")
    return rows


async def discover(proc, port, count, controls):
    # Pin one persistent HTTP control connection to each actual worker.
    found = set()
    for _ in range(50):
        pairs = [await connect(proc, port) for _ in range(count)]
        for pair, row in zip(pairs, await stats(pairs), strict=True):
            key = row["pid"], row["thread"]
            if key in found:
                pair[1].close()
            else:
                controls.append(pair)
                found.add(key)
        if len(found) == count:
            return
        await asyncio.sleep(0.05)
    raise RuntimeError(f"Only found {len(found)} of {count} workers")


def identity(rows):
    return [
        {k: r[k] for k in ("pid", "thread", "loop", "python", "gil", "free_threaded", "shared")}
        for r in rows
    ]


def check(rows, record, n):
    if identity(rows) != record["runtime"] or sum(r["active"] for r in rows) != n:
        raise ValueError(f"Worker or subscriber count changed at {n}: {rows}")
    if any(r["direct"] != (record["name"] in DIRECT) for r in rows):
        raise ValueError("Unexpected SSE delivery mode")
    if any(r["chunks"] != (record["name"] in CHUNKS) for r in rows):
        raise ValueError("Unexpected chunk encoder")
    if any(r["grouped"] != (record["name"] == "pounce-grouped") for r in rows):
        raise ValueError("Unexpected publication mode")
    if record["name"] in SHARED:
        for key in ("body", "wire"):
            buffers = {r[key] for r in rows if r["active"]}
            if len(buffers) != 1 or None in buffers:
                raise ValueError(f"Different {key} buffers across worker threads")


def process_cpu(rows):
    return sum({r["pid"]: r["cpu"] for r in rows}.values())


async def tick(clients, targets, path, size):
    clients.sequence += 1
    clients.expected = frame(clients.sequence, size)
    clients.received = 0
    clients.complete.clear()
    start = perf_counter_ns()
    if any(r != b"ok" for r in await trigger(targets, path)):
        raise ValueError("Invalid trigger response")
    await clients.complete.wait()
    return (clients.first - start) / 1e6, (clients.last - start) / 1e6


async def drive(proc, port, record, opts):
    clients = Clients(port)
    controls = []
    shared = record["name"] in SHARED
    try:
        await discover(proc, port, record["workers"], controls)
        rows = await stats(controls)
        record["runtime"] = identity(rows)
        if any(r["shared"] != shared for r in rows) or (
            shared and len({r["pid"] for r in rows}) != 1
        ):
            raise ValueError("Incorrect worker model for this comparison")
        targets = controls[:1] if shared else controls
        async with asyncio.TaskGroup() as tasks:
            for n in opts.viewers:
                async with asyncio.timeout(60):
                    await clients.grow(tasks, n)
                    for size in record["sizes"]:
                        path = f"/tick?{size}".encode()
                        for _ in range(WARM):
                            await tick(clients, targets, path, size)
                        before = await stats(controls)
                        check(before, record, n)
                        start = perf_counter_ns()
                        samples = [
                            await tick(clients, targets, path, size) for _ in range(opts.steps)
                        ]
                        wall = perf_counter_ns() - start
                        after = await stats(controls)
                        check(after, record, n)
                        record["samples"].append(
                            {
                                "viewers": n,
                                "bytes": size,
                                "shared_buffers": len({r["wire"] for r in after if r["active"]})
                                if shared
                                else None,
                                "resumes": sum(r["resumes"] for r in after)
                                - sum(r["resumes"] for r in before)
                                if opts.trace and shared
                                else None,
                                "split": [r["active"] for r in after],
                                "wall_ms": wall / 1e6,
                                "cpu_ms": (process_cpu(after) - process_cpu(before)) / 1e6,
                                "thread_ms": [
                                    (b["thread_cpu"] - a["thread_cpu"]) / 1e6
                                    for a, b in zip(before, after, strict=True)
                                ],
                                "first_ms": [s[0] for s in samples],
                                "last_ms": [s[1] for s in samples],
                            }
                        )
            clients.finished = True
            await trigger(targets, b"/finish")
    finally:
        for _, writer in controls:
            writer.close()
        await asyncio.gather(*(w.wait_closed() for _, w in controls))


def workloads(opts, record):
    for n in opts.viewers:
        for size in record["sizes"]:
            for count in opts.bursts:
                yield n, size, count


async def readers(port, gate, opts, record):
    clients = Clients(port)
    clients.dial = asyncio.Semaphore(max(1, 16 // opts.loops))
    times = []
    sequence = 0
    async with asyncio.timeout(120), asyncio.TaskGroup() as tasks:
        for n, size, count in workloads(opts, record):
            await clients.grow(tasks, n // opts.loops)
            for i in range(WARM + opts.steps):
                clients.sequence += 1
                clients.expected = frame(sequence + 1, size)
                clients.remaining = tuple(frame(sequence + i + 1, size) for i in range(1, count))
                sequence += count
                clients.received = 0
                clients.complete.clear()
                gate.wait()
                if opts.hold and (i + record["round"]) % 2:
                    gate.wait()
                await clients.complete.wait()
                times.append((clients.first, clients.last))
            gate.wait()  # Hold membership stable for the post-sample worker snapshot.
            gate.wait()
        clients.finished = True
        gate.wait()
    return times


def run_readers(port, gate, opts, record):
    import uvloop

    try:
        with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
            return runner.run(readers(port, gate, opts, record))
    except BaseException:
        gate.abort()
        raise


async def drive_parallel(proc, port, record, opts):
    controls = []
    gate = Barrier(opts.loops + 1, timeout=20)
    shared = record["name"] in SHARED
    starts = []
    releases = []
    try:
        await discover(proc, port, record["workers"], controls)
        rows = await stats(controls)
        record["runtime"] = identity(rows)
        if any(r["shared"] != shared for r in rows) or (
            shared and len({r["pid"] for r in rows}) != 1
        ):
            raise ValueError("Wrong process or hub configuration")
        targets = controls[:1] if shared else controls
        with ThreadPoolExecutor(max_workers=opts.loops) as pool:
            jobs = [pool.submit(run_readers, port, gate, opts, record) for _ in range(opts.loops)]
            try:
                for n, size, count in workloads(opts, record):
                    path = f"/tick?{size},{count}".encode()
                    for i in range(WARM + opts.steps):
                        gate.wait()
                        if i == WARM:
                            before = await stats(controls)
                            check(before, record, n)
                        starts.append(perf_counter_ns())
                        if any(r != b"ok" for r in await trigger(targets, path)):
                            raise ValueError("Invalid trigger response")
                        if opts.hold:
                            if (i + record["round"]) % 2:
                                await asyncio.sleep(0.02)
                                releases.append(perf_counter_ns())
                                gate.wait()
                            else:
                                releases.append(None)
                    gate.wait()
                    after = await stats(controls)
                    check(after, record, n)
                    record["samples"].append(
                        {
                            "viewers": n,
                            "bytes": size,
                            "burst": count,
                            **({"phases": [r["phases"] for r in after]} if opts.phases else {}),
                            "split": [r["active"] for r in after],
                            "cpu_ms": (process_cpu(after) - process_cpu(before)) / 1e6,
                            "thread_ms": [
                                (b["thread_cpu"] - a["thread_cpu"]) / 1e6
                                for a, b in zip(before, after, strict=True)
                            ],
                        }
                    )
                    gate.wait()
                gate.wait()
                await trigger(targets, b"/finish")
                samples = [j.result(timeout=20) for j in jobs]
            except BaseException:
                gate.abort()
                for job in jobs:
                    if job.done() and job.exception() is not None:
                        sys.stderr.write(f"{job.exception()!r}\n")
                raise
        for k, s in enumerate(record["samples"]):
            start = k * (WARM + opts.steps) + WARM
            indices = range(start, start + opts.steps)
            if opts.hold:
                s["release_ns"] = releases[start : start + opts.steps]
            if opts.phases:
                s["starts"] = starts[start : start + opts.steps]
            s["first_ms"] = [(min(x[i][0] for x in samples) - starts[i]) / 1e6 for i in indices]
            s["last_ms"] = [(max(x[i][1] for x in samples) - starts[i]) / 1e6 for i in indices]
            s["wall_ms"] = (max(x[indices[-1]][1] for x in samples) - starts[start]) / 1e6
            if not all(0 < a <= b for a, b in zip(s["first_ms"], s["last_ms"], strict=True)):
                raise ValueError("Invalid client timing")
    finally:
        for _, writer in controls:
            writer.close()
        await asyncio.gather(*(w.wait_closed() for _, w in controls))


def main():
    import uvloop

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--resume", action="store_true")
    cli.add_argument("--servers", choices=SERVERS, nargs="+", default=SERVERS)
    cli.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    cli.add_argument("--viewers", type=int, nargs="+", default=[16, 128, 512, 1024])
    cli.add_argument("--steps", type=int, default=30)
    cli.add_argument("--rounds", type=int, default=4)
    cli.add_argument("--sizes", type=int, nargs="+", default=[112, 1024])
    cli.add_argument(
        "--loops", type=int, default=0, help="Dedicated client threads (0 uses the control loop)"
    )
    cli.add_argument("--bursts", type=int, nargs="+", default=[1])
    cli.add_argument(
        "--hold",
        action="store_true",
        help="Diagnostic only. Delay client reads on alternating triggers.",
    )
    opts = cli.parse_args()
    if opts.loops:
        if not 1 <= opts.loops <= 16 or any(n % opts.loops for n in opts.viewers):
            cli.error("Use 1-16 client threads with equal subscriber counts")
        if min(opts.bursts) < 1 or max(opts.bursts) > 8 or os.environ.get("SSE_TRACE") == "1":
            cli.error("Use bursts of 1-8 events and disable tracing with client threads.")
    elif opts.bursts != [1]:
        cli.error("Select --loops to test bursts")
    driver = drive_parallel if opts.loops else drive
    if (
        sys.version_info[:2] != (3, 14)
        or not sysconfig.get_config_var("Py_GIL_DISABLED")
        or sys._is_gil_enabled()
    ):
        cli.error("Use CPython 3.14t with PYTHON_GIL=0")
    if (
        sorted(set(opts.viewers)) != opts.viewers
        or min(*opts.workers, *opts.viewers, opts.steps, opts.rounds) < 1
        or min(opts.sizes) < 16
    ):
        cli.error("Use increasing positive viewer counts and at least 16 bytes per event")
    opts.phases = os.environ.get("SSE_PHASES") == "1"
    if opts.phases and (not opts.loops or any(name not in CHUNKS for name in opts.servers)):
        cli.error("Phase timing requires --loops and Pounce chunked delivery.")
    if opts.hold and not opts.phases:
        cli.error("Use SSE_PHASES=1 for the delayed-reader diagnostic.")
    opts.trace = os.environ.get("SSE_TRACE") == "1"
    resume = opts.resume
    del opts.resume
    out = opts.output
    out.mkdir(parents=True, exist_ok=True)
    files = (
        "benchmarks/apps/fanout.py",
        "benchmarks/compare_fanout.py",
        "benchmarks/apps/multicore.py",
        "benchmarks/compare_multicore.py",
        "src/pounce/_response_frame.py",
        "src/pounce/asgi/_sse_hub.py",
        "src/pounce/asgi/_fanout.py",
        "src/pounce/asgi/bridge.py",
        "src/pounce/protocols/h1.py",
    )
    trials = []
    report = {
        "local_snapshot": True,
        "complete": False,
        "options": vars(opts),
        "warmups": WARM,
        "started": datetime.now(UTC).isoformat(),
        "machine": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "driver": sys.version,
        "trials": trials,
        "sha256": {f: sha256((ROOT / f).read_bytes()).hexdigest() for f in files},
        "versions": {
            p: version(p) for p in ("granian", "uvicorn", "hypercorn", "uvloop", "httptools", "h11")
        },
    }
    completed = set()
    dest = out / "results.json"
    if resume:
        prior = json.loads(dest.read_text())
        if prior["options"] != json.loads(json.dumps(vars(opts), default=str)) or any(
            prior[key] != report[key] for key in ("sha256", "driver", "versions")
        ):
            raise ValueError("Cannot resume a different workload or revision")
        trials.extend(prior["trials"])
        completed = {(t["round"], t["name"], t["workers"]) for t in trials if "failure" not in t}
    configs = [(s, w) for w in opts.workers for s in opts.servers]
    for i in range(opts.rounds):
        # Reverse each pair of rounds, shifting the next pair halfway.
        offset = (i // 2) * (len(configs) // 2)
        order = configs[offset:] + configs[:offset]
        if i % 2:
            order.reverse()
        for name, workers in order:
            if (i, name, workers) in completed:
                continue
            log = out / f"{name}-{workers}-{i}-{len(trials)}.log"
            rec: dict[str, Any] = {
                "name": name,
                "workers": workers,
                "round": i,
                "sizes": opts.sizes[::-1] if i % 2 else opts.sizes,
                "samples": [],
            }
            trials.append(rec)
            try:
                with (
                    server(
                        name,
                        rec,
                        log,
                        workers=workers,
                        app="benchmarks.apps.multicore:app",
                        shared=name in SHARED,
                    ) as (proc, port),
                    asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner,
                ):
                    runner.run(asyncio.wait_for(driver(proc, port, rec, opts), timeout=150))
                print(i, name, workers, rec["samples"][-1]["split"], rec["exit"], flush=True)
                completed.add((i, name, workers))
                report["complete"] = len(completed) == opts.rounds * len(configs)
            except BaseException as exc:
                rec["failure"] = repr(exc)
                print(log.read_text()[-1200:], file=sys.stderr)
                raise
            finally:
                (out / "results.json").write_text(json.dumps(report, default=str) + "\n")


if __name__ == "__main__":
    main()
