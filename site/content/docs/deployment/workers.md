---
title: How many Uvicorn or Pounce workers do I need?
nav_title: Workers
description: Compare one and two ASGI workers under load. Calculate the database connections each process can use during a rolling deployment and check when threads share a pool.
draft: false
weight: 10
lang: en
type: doc
tags: [workers, threading, processes, parallelism]
keywords: [workers, threads, processes, nogil, free-threading, cpu, scaling]
category: how-to
---

<span id="how-many-uvicorn-or-pounce-workers-do-i-need"></span>

Start with one worker. Try two under the same load. Keep the smallest count that meets your response time and error targets while staying within your memory and database limits.

What if two workers look great in a load test, but the first deploy with three starts timing out? Count the database pools that can be open **during the deploy**.

## How many database connections can the workers open?

Suppose the database allows 100 connections. Other services and maintenance need 20, leaving 80 for this app. You usually run two replicas, but a rolling update can bring up a third before the old one stops.

Each worker process in this example creates one [SQLAlchemy QueuePool](https://docs.sqlalchemy.org/en/20/core/pooling.html#sqlalchemy.pool.QueuePool) with `pool_size=5` and `max_overflow=5`. Each pool can have ten connections checked out at once. It opens them as needed.

```text
1 replica with 2 worker processes
├── process A → pool A → up to 10 connections
└── process B → pool B → up to 10 connections
                         20 per replica
```

| Workers per replica | Two replicas | Three during rollout | Fits the 80 available? |
|---|---:|---:|---|
| 1 | 20 | 30 | Yes |
| 2 | 40 | 60 | Yes |
| 3 | 60 | 90 | Only before the rollout |

That third worker fits on a quiet day. During a rollout the app can ask for ten more connections than it has. To try your own numbers, substitute your highest simultaneous replica count and your actual pool limits.

```python
available = 100 - 20
peak_replicas = 3
per_pool = 5 + 5
max_workers = available // (peak_replicas * per_pool)
print(max_workers)  # 2 workers per replica
```

This gives an upper bound for this pool layout. If it returns zero, even one worker per replica can exceed the budget. Reduce the pool limit or rollout overlap before testing. For multiple pools per worker, add their limits. An unlimited overflow setting gives no finite bound.

Set the extra replicas to one in the [worker and database pool calculator](https://lbliii.github.io/lbliii/asgi-worker-calculator/). Try a shared pool only if the workers really share the same engine. Then [compare one and two workers on the same ASGI handler](https://lbliii.github.io/lbliii/uvicorn-pounce-memory/) to check the memory trade-off separately.

### Do threads change the calculation?

[Uvicorn’s built-in worker manager](https://www.uvicorn.org/deployment/) starts separate processes. With a pool per process, count each one. For Pounce process workers, create process-local resources [after the fork](#process-workers-gil).

For Pounce threads, count the pools your app actually creates. A single pool designed for concurrent use by those threads counts once per replica. A pool created in each worker’s startup hook counts once per worker. Check the driver’s thread and event-loop requirements before sharing a client. [Inspect process and cache markers](https://lbliii.github.io/lbliii/posts/pounce-free-threading-asgi-server/) to see which workers share a process.

### Can three workers fit without raising the database limit?

Keep the three workers. Change where the pool lives. With the GIL disabled
on Python 3.14t, Pounce can run the three workers as threads in one process.
That gives an application with a thread-safe pool the option of creating
it once per replica.

| Layout at ten slots per pool | Two replicas | During the rollout |
|---|---|---|
| One pool in each worker | 6 pools, 60 slots | 9 pools, 90 slots |
| One shared pool in each replica | 2 pools, 20 slots | 3 pools, 30 slots |

[Start the extra replica](https://lbliii.github.io/lbliii/asgi-worker-calculator/#compare).
The first layout crosses the 80-slot budget. The second fits, but now three
workers compete for the same ten slots inside each replica. Measure pool
waits before adopting it.

Pounce does no pooling for you. An async client tied to one event loop
can be a reason to keep separate pools and reduce their sizes instead.
Three independent pools of eight slots per replica also fit here
(`3 × 3 × 8 = 72`).

### Compare one worker with two

For this example, two is the highest count worth testing. Use your normal request mix and the same instance size. Warm up the app before measuring each run.

1. Run one worker at your busiest expected request rate. Record completed requests per second, p95 latency, errors, peak memory and database pool wait time.
2. Repeat with two workers at the same offered rate. Record the worker mode too. Pounce can change execution mode as you add workers.
3. If one already meets your targets, keep it as the baseline. If two improve latency but pool waits climb, check database capacity before spending more memory on workers.

## Worker Modes

The default is one async worker. If you set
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
