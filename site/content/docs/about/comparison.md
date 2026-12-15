---
title: When to Use Pounce
description: When Pounce fits, how it differs from process-based ASGI servers, and when to consider alternatives
draft: false
weight: 40
lang: en
type: doc
tags: [architecture, deployment]
keywords: [python asgi server, uvicorn alternative, architecture, deployment, free-threading]
category: explanation
---

# When to Use Pounce

Pounce is built for Python 3.14t and the free-threading model. If you are evaluating
Python ASGI servers, the main distinction is its worker model: threads on 3.14t,
automatic process fallback on GIL builds.

## Compare the same workload

The [server comparison](/docs/about/performance/) measures latency at a
fixed rate on Linux and throughput under heavier load on macOS. Check
which Uvicorn configuration matches your deployment. The local tests
measure asyncio with h11 and uvloop with httptools separately. If your
app streams updates, compare first-event times and missed page requests
alongside memory use.

## Pounce's Model

- **Thread-based parallelism** — N worker threads share one interpreter, one copy of your app
- **Shared memory** — Workers can share application state and caches
- **Streaming-first** — Handles response chunks as the application sends them
- **Fast-path parsing** — Built-in HTTP/1.1 parser on the sync worker hot path
- **Thread-worker reload** — Rolling restart with generational worker swap on supported 3.14t thread-worker deployments
- **Pure Python** — Two required deps (h11 + milo-cli); the request hot path uses only h11. Debuggable, hackable, readable
- **Optional extras** — HTTP/2, WebSocket, TLS, HTTP/3 via `bengal-pounce[h2]`, `bengal-pounce[ws]`, `bengal-pounce[tls]`, `bengal-pounce[h3]`

## When Pounce Fits

- You're on **Python 3.14t** and want thread-based parallelism
- You want **shared memory** across workers
- You need **streaming responses** and want to tune the worker model
- You want **stdlib compression** (zstd) without external dependencies
- You prefer **pure Python** for debuggability and extensibility
- You want a **Uvicorn-like CLI** with a different concurrency model

## When to Consider Alternatives

- **Uvicorn** — Compare the base installation with the optional uvloop and httptools configuration if throughput is a priority.
- **Granian** — Consider Rust-based HTTP handling and compare its throughput and memory use on your workload.
- **Hypercorn** — Supports HTTP/2 without TLS (h2c) and trio/asyncio backends. Better if you need non-asyncio event loops or cleartext HTTP/2.
- **Existing deployments** — If your current setup works and you're not on 3.14t, there's no urgent reason to switch.

## Competitive Comparison

| Capability | Pounce | Uvicorn | Hypercorn | Granian |
|-----------|--------|---------|-----------|---------|
| Free-threading | Native threads on 3.14t | Processes only | Processes only | Rust + processes |
| HTTP/1.1 parser | Fast built-in parser + h11 | h11 or httptools (C) | h11 | Rust (hyper) |
| Config thread-safety | Frozen dataclass | Mutable | Mutable | N/A (Rust) |
| Thread-worker reload | Rolling restart on supported 3.14t deployments | Full restart | Full restart | N/A |
| Thundering herd fix | AcceptDistributor | N/A | N/A | N/A |
| Built-in metrics | Prometheus /metrics | No | No | No |
| Lifecycle events API | Typed, public | Logging only | Logging only | N/A |
| Rate limiting | Built-in (per-IP) | No | No | No |
| Request queueing | Built-in (load shedding) | No | No | No |
| Pure Python | Yes | Partial (uvloop/httptools) | Yes | No (Rust core) |

## See Also

- [[docs/about/performance|Performance]] — Benchmarks and design
- [[docs/about/thread-safety|Thread Safety]] — The shared memory model
