---
title: "Compare Pounce, Uvicorn, Hypercorn and Granian performance"
description: Compare Pounce, Uvicorn, Hypercorn and Granian on forum traffic, memory use and live streams
draft: false
weight: 20
lang: en
type: doc
tags: [performance, streaming]
keywords: [performance, benchmarks, streaming, compression, zstd]
category: explanation
nav_title: "Performance"
---

The December 15, 2026 trials used the same [Pounce source](https://github.com/lbliii/pounce/tree/36e0e9288465c2664aa1c124c47f7fb609a2b6d2)
(version 0.11.0). Use the Linux results for latency at a fixed load and
the Mac results for saturation and streaming. Neither predicts the capacity
of an app that queries a database.

## Serving a forum page on Linux

Linux ran Python 3.14.4 or free-threaded 3.14.11 with Uvicorn 0.57.0
and Hypercorn. The artifacts record Hypercorn’s usage text in place of
its version. Granian 2.8.10 ran only on standard Python.

At 1,000 scheduled requests per second on Python 3.14t, Pounce used the
least memory and had the lowest median p99. **The memory difference was
the clearest result.** Pounce used 65.3 MiB and Uvicorn used 312.0 MiB.
Their p99 ranges overlapped slightly at 0.446–0.461 ms for Pounce and
0.460–0.488 ms for Uvicorn. The simpler hello test reversed the latency
order, with Uvicorn at 0.708 ms and Pounce at 0.777 ms.

On stock Python, Uvicorn and Hypercorn had lower forum p99 than Pounce.
Pounce used the least memory. All servers completed every scheduled
request in the Linux tests without errors.

| Python | Server | p50 (ms) | p99 (ms) | p99.9 (ms) | Peak RSS (MiB) | Drops |
|---|---|---:|---:|---:|---:|---:|
| 3.14t | Pounce | 0.368 | 0.448 | 0.517 | 65.3 | 0 |
| 3.14t | Uvicorn | 0.383 | 0.481 | 0.531 | 312.0 | 0 |
| 3.14t | Hypercorn | 0.496 | 0.590 | 0.710 | 317.1 | 0 |
| 3.14 | Pounce | 0.329 | 0.775 | 0.855 | 184.4 | 0 |
| 3.14 | Uvicorn | 0.279 | 0.731 | 0.819 | 233.9 | 0 |
| 3.14 | Hypercorn | 0.345 | 0.751 | 0.840 | 240.9 | 0 |
| 3.14 | Granian | 0.329 | 0.920 | 1.090 | 283.1 | 0 |

The [December 15, 2026 run](https://github.com/lbliii/pounce/actions/runs/49617153484)
used GitHub-hosted Ubuntu runners, four workers and four persistent HTTP/1.1
connections. The app builds a small HTML forum page in memory without a
database. Uvicorn used its base installation. Granian ran on stock Python
in this suite. Compare rows within the same Python build.

Latency includes time from the scheduled request to the complete response.
Each percentile is the median of three 120-second trials. At the p99 threshold,
99 out of 100 responses finished within the time shown. Drops count requests that
the client could not send across all three trials, out of 360,000 scheduled
per row. Peak RSS sums memory across the server's processes and can count
shared pages more than once. The fixed rate measures latency at a chosen load.

## Throughput on a shared Mac

The Mac trials used Python 3.14.8, Uvicorn 0.57.0, Hypercorn 0.18.0 and
Granian 2.8.10. Uvicorn ran with asyncio and h11 0.16.0 or with uvloop
0.24.0 and httptools 0.9.0.

With four workers and 32 connections on Python 3.14t, Pounce sync used the
least memory and ranked fourth of six configurations by median throughput.
Both Uvicorn configurations and Granian served more pages per second.
The wide ranges make this ordering unreliable for capacity planning.

| Configuration | Median requests/s | Trial range | Peak RSS (MiB) |
|---|---:|---:|---:|
| Pounce sync | 25,425 | 20,486 to 38,027 | 53.7 |
| Pounce async | 13,948 | 3,610 to 30,224 | 65.5 |
| Uvicorn asyncio + h11 | 38,368 | 37,221 to 43,300 | 247.3 |
| Uvicorn uvloop + httptools | 41,356 | 17,752 to 81,444 | 257.2 |
| Hypercorn | 3,452 | 3,171 to 22,187 | 251.2 |
| Granian | 30,467 | 8,807 to 47,508 | 64.3 |

In these [forum trials](https://github.com/lbliii/pounce/blob/main/benchmarks/artifacts/2026-12-15-main/314t-chirp-32.json.gz),
the client sent the next request as soon as the previous one finished.
The client and server shared a busy Apple M6 running macOS 27.2.1.
Each of three trials used a fresh server with a one-second HTTP warmup
and three seconds of traffic. The two load patterns answer different questions. Linux held the request rate fixed. On the Mac, each connection sent requests as fast as the server answered them.

At a target of 10,000 forum requests per second, Pounce completed
9,994 per second on free-threaded Python and 7,485 on stock Python.
Median p99 was 85.935 ms and 1,007.377 ms respectively. The client
scheduled 30,000 requests per trial and waited for the backlog to drain.
On free-threaded Python alone, Pounce's p99 ranged from 3.452 to
396.648 ms.

## Pages alongside live streams

Pounce sync used 48.2 MiB compared with 52.4 MiB for Pounce async in the
[free-threaded streaming trials](https://github.com/lbliii/pounce/blob/main/benchmarks/artifacts/2026-12-15-main/314t-mixed.json.gz).
Async delivered the first event sooner and missed fewer page requests.
Uvicorn with uvloop and httptools completed the page schedule without
drops and recorded the lowest page p99.

| Python 3.14t | Page p99 (ms) | First event median (ms) | First event p99 (ms) | Gap p99 (ms) | Page drops | Other errors |
|---|---:|---:|---:|---:|---:|---:|
| Pounce sync | 87.514 | 7.997 | 11.483 | 135.230 | 213 | 0 |
| Pounce async | 5.445 | 1.592 | 3.608 | 103.284 | 11 | 0 |
| Uvicorn asyncio + h11 | 60.054 | 8.301 | 14.917 | 111.498 | 444 | 0 |
| Uvicorn uvloop + httptools | 1.489 | 0.739 | 2.179 | 103.100 | 0 | 0 |
| Hypercorn | 2.570 | 1.440 | 3.390 | 101.760 | 10 | 0 |
| Granian | 11.172 | 0.995 | 2.128 | 103.300 | 747 | 0 |

The client opened 32 streams together after an HTTP warmup. First-event
time includes opening the connection and reading the first complete
server-sent event. Each trial's p99 is the slowest of the 32 starts.
**All first events arrived before page traffic began.** Each stream
delivered 31 ordered events with 100 ms sleeps between writes. Gap p99
covers 960 intervals per trial during the lifetime of the streams.

Four other connections requested 500 pages per second for two seconds
while the streams were open. Page drops count unsent requests out of
3,000 scheduled across all trials. A full client queue can reflect delayed
client scheduling, slow responses or both. Read drop totals alongside
latency, which only covers requests that received responses.

[All results, trial ranges and raw samples](https://github.com/lbliii/pounce/blob/main/benchmarks/RESULTS.md) ·
[Method and reproduction steps](https://github.com/lbliii/pounce/blob/main/benchmarks/README.md#benchmark-results)

## The Fast Path

Sync workers scan the HTTP/1.1 request head in Python with `bytes.find()`.
A parser microbenchmark isolates that work. The tables above also include
the application, scheduling and network I/O.

The shared request-head parser has explicit tests for:
- Method token validation
- Header size and header count limits
- Control character rejection in targets and header values
- Duplicate Content-Length and duplicate Host rejection
- Content-Length + Transfer-Encoding conflict detection
- Content-Length values that are not `1*DIGIT`
- Missing HTTP/1.1 Host, obs-fold, and colon-less header lines

## Streaming-First Design

Pounce accepts body chunks as the application produces them. The sync worker
hands streaming responses to an async pool. Connection setup, worker
scheduling, backpressure, compression and client buffering can all affect
when the first complete event reaches the reader.

## Memory Model

On Python 3.14t, worker threads share an interpreter, application object
and frozen server configuration. Request-local state still consumes memory.
Process workers can share read-only pages after a fork. Application caches,
allocators and the number of active requests affect both measurements.
Use the same workload and memory accounting when comparing deployments.

## Compression

Pounce negotiates content-encoding automatically via `Accept-Encoding`:

| Encoding | Library | Priority | Notes |
|----------|---------|----------|-------|
| zstd | `compression.zstd` (stdlib) | Highest | PEP 784, zero-dependency |
| gzip | `zlib` (stdlib) | Medium | Universal browser support |
| identity | — | Fallback | No compression |

Compare compressed size and CPU cost with your response bodies.

Compression is skipped for:
- Responses smaller than `compression_min_size` (default: 500 bytes)
- Already-compressed content types (images, video, archives)
- WebSocket frames

## Server-Timing

When `server_timing=True`, Pounce injects a `Server-Timing` header into every response:

```
Server-Timing: parse;dur=0.12, app;dur=4.56, encode;dur=0.34
```

This appears directly in browser DevTools (Network tab → Timing), enabling zero-config latency profiling.

## Connection Handling

- **Backpressure** — Per-worker connection limits prevent overload
- **Keep-alive** — Configurable timeout (default: 5s) to reuse TCP connections
- **SO_REUSEPORT** — Kernel-level load balancing across workers
- **Graceful shutdown** — Workers give active requests time to finish within the shutdown deadline

## HTTP Parsing

Pounce uses one HTTP/1.1 request-head parser (`pounce.protocols.h1_parse`) on
sync and async workers. The parser is pure Python and designed for
free-threading use. Chunked body decoding stays on h11 for async workers;
the sync worker still rejects chunked bodies.

## CPU Affinity (Linux)

On Linux, you can pin each worker to a dedicated CPU core with `--cpu-affinity`. This reduces cache thrashing and can improve throughput on multi-core systems:

```bash
pounce serve --app myapp:app --workers 8 --cpu-affinity
```

No-op on non-Linux platforms or when `sched_setaffinity` fails (e.g. restricted cpusets in containers).

## AcceptDistributor

On macOS and Windows, where `SO_REUSEPORT` is unavailable, multi-worker servers suffer from thundering herd: all workers wake on every new connection, only one wins.

Pounce solves this with the AcceptDistributor — a single thread that calls `accept()` and distributes connections via per-worker queues. Measure queueing under your own connection pattern.

This activates automatically when running multi-worker thread mode with a shared socket. On Linux with `SO_REUSEPORT`, the kernel handles distribution natively.

## Benchmarking

Pounce includes a built-in benchmark command:

```bash
# Run standard benchmarks (hello, json, body echo)
pounce bench --workers 4 --duration 10

# Compare against uvicorn
pounce bench --workers 4 --compare
```

Reports throughput (req/s), latency percentiles (p50, p95, p99), error rates, and RSS memory usage.

For PR or release evidence, use the repository benchmark runner and write an
artifact metadata file:

```bash
python benchmarks/run_benchmark.py --workload chirp --repeat 5 --artifact-output artifacts/chirp.json
```

For sustained tail-latency evidence, use the built-in fixed-rate driver. It
includes scheduled queue delay in latency (avoiding coordinated omission) and
reports p50, p99, and p999 alongside the existing RSS/CPU time series:

```bash
python benchmarks/run_benchmark.py --workload chirp --duration 120 --repeat 3 \
  --workers 4 --connections 4 --rate 1000 \
  --servers pounce,uvicorn,hypercorn,granian \
  --artifact-output artifacts/chirp-sustained.json
```

The weekly/manual/release benchmark workflow runs this shape on Python 3.14
(Pounce process workers) and Python 3.14t (Pounce thread workers). Published
GitHub releases receive the schema-validated JSON artifacts as release assets.
The [benchmark notes](https://github.com/lbliii/pounce/blob/main/benchmarks/README.md#benchmark-results)
include the commands for the uncapped and mixed tests, the pinned comparison
dependencies and the command to regenerate the tables.

An artifact file records the command, server command, git SHA, Python/GIL mode,
OS/hardware, workload, worker count, duration, connections, load tool, samples,
grouped variance, best-effort server RSS, raw output, and summary. A single
artifact sample is not enough for a regression claim; use repeated samples
before promoting a number in README, site docs, or release notes.

## See Also

- [[docs/deployment/compression|Compression]] — Configuration details
- [[docs/deployment/workers|Workers]] — Tuning worker count
- [[docs/about/comparison|Comparison]] — Performance vs other servers
