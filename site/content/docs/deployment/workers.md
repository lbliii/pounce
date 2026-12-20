---
title: Workers
description: Configuring worker count and understanding thread vs process mode
draft: false
weight: 10
lang: en
type: doc
tags: [workers, threading, processes, parallelism]
keywords: [workers, threads, processes, nogil, free-threading, cpu, scaling]
category: how-to
---

## Worker Modes

Start with the default, one async worker. Send representative traffic and
record latency, errors and memory before increasing the count. If you set
`--workers 4` and leave `--worker-mode auto`, the startup output depends
on whether Python’s global interpreter lock (GIL) is enabled.

| Runtime | Four automatic workers | Check before you switch |
| --- | --- | --- |
| GIL disabled (Python 3.14t) | Sync threads in one process | Synchronize writes to shared state |
| GIL enabled | Async workers in forked processes | Open process-local clients after the fork |

Check `sys._is_gil_enabled()` with your application dependencies loaded.
For isolated interpreters, select `--worker-mode subinterpreter` explicitly.
Even one such worker uses a supervisor and needs an importable app path
and compatible dependencies.

## Configuring Worker Count

```bash
# Single worker (no supervisor, lowest overhead)
pounce serve --app myapp:app --workers 1

# Auto-detect from CPU cores
pounce serve --app myapp:app --workers 0

# Explicit count
pounce serve --app myapp:app --workers 4
```

### Single Worker (workers=1)

In automatic mode, the worker runs on the thread that calls `Server.run()`. The CLI uses the main thread. There is no supervisor or worker health monitoring.

A desktop GUI keeps its event loop on the main thread. Run this same path as one async worker from a background thread with `workers=1` and `worker_mode="async"`. That layout does not extend to multiple workers, process workers, or subinterpreter workers in the GUI process. See [[docs/deployment/embedding|Framework Embedding]].

### Auto-Detect (workers=0)

Calls `os.cpu_count()` and uses that as the worker count (minimum 1). On an 8-core machine, this creates 8 workers.

### Multi-Worker (workers=2+)

The supervisor spawns N workers and monitors their health. Workers that crash are automatically restarted (max 5 restarts per 60-second window).

## Thread vs Process Workers

```mermaid
flowchart LR
    subgraph ft ["Free-Threading (3.14t)"]
        direction TB
        P1["1 Process"] --> T1["Thread 1\nsync worker"]
        P1 --> T2["Thread 2\nsync worker"]
        P1 --> TN["Thread N\nsync worker"]
        T1 ~~~ Mem1["Shared Memory\nconfig, app, routes"]
        T2 ~~~ Mem1
        TN ~~~ Mem1
    end

    subgraph gil ["GIL Build"]
        direction TB
        Sup["Supervisor"] --> PR1["Process 1\nevent loop"]
        Sup --> PR2["Process 2\nevent loop"]
        Sup --> PRN["Process N\nevent loop"]
        PR1 ~~~ Mem2["Isolated Memory ×N"]
    end
```

## Thread Workers (Free-Threading)

With the GIL disabled, automatic thread workers share the same `ServerConfig`,
app and route tables. Keep caches read-only or synchronize updates. The
default sync path can hand streaming work to an async pool. [Compare
stream timing](../../about/performance/#pages-alongside-live-streams)
before choosing a mode for long-lived connections.

## Process Workers (GIL)

After the fork, processes inherit the imported app and completed main
lifespan startup. They can share read-only pages, but subsequent changes
to Python objects stay in the process that made them.

:::{warning}
The state inherited by process workers must be fork-safe. Do not start
background threads or executors, hold synchronization primitives, or create
process-local clients during module import, `Server` construction, or
`lifespan.startup` when using multiple workers on a GIL build. A child can
inherit a locked object without the thread that would release it, report ready,
and then hang when a request touches that object.
:::

Pounce deliberately uses `fork` so closures and other non-picklable ASGI
callables continue to work. It does not currently provide a `spawn` or
`forkserver` process-worker option.

Create or replace process-local resources in `pounce.worker.startup`, which
runs separately inside every worker before it accepts requests. Set
`worker_startup_failure="shutdown"` when that initialization must succeed
before readiness. If the app cannot satisfy this pre-fork contract, use
`--workers 1` or evaluate thread workers on Python 3.14t with the GIL disabled.

## Tuning Guidelines

- **CPU-heavy requests.** Try `--workers 0` if the host’s CPU count matches your allocation. Check CPU use and tail latency against the single-worker run.
- **Database and network requests.** Watch connection pool limits and queue times as you increase concurrency. Each process can open its own pool.
- **Mixed traffic.** Measure first-event delay and missed requests alongside page latency. Keep the number of open streams constant across runs.
- **Desktop GUI.** Keep the GUI on the main thread and use one background async worker (`worker_mode="async"`).

## Health Monitoring

The supervisor runs a health-check loop for multi-worker mode:

- Workers that crash are restarted automatically
- Maximum 5 restarts per 60-second window (prevents restart loops)
- Graceful shutdown signals all workers before exit

## See Also

- [[docs/about/thread-safety|Thread Safety]] — Shared state model
- [[docs/deployment/embedding|Framework Embedding]] — Launcher and initialization contracts
- [[docs/about/architecture|Architecture]] — Supervisor design
- [[docs/deployment/production|Production]] — Full production setup

## How many Uvicorn or Pounce workers do I need?

Start with one worker and the actual application imports. Record throughput,
tail latency, errors and memory at a fixed request rate. Repeat with two
workers and the same payloads. Stop increasing the count when latency no
longer improves or the service runs out of headroom.

[Uvicorn starts separate processes](https://uvicorn.dev/deployment/).
A module-level lookup table can be initialized in each one. With Pounce
thread workers, an immutable table initialized once at import can be shared.
A table built separately in every startup hook can still be duplicated.
Use a shared store for changing state that must agree across hosts.

[Inspect the process and cache markers in a local test](https://lbliii.github.io/lbliii/posts/pounce-free-threading-asgi-server/).
