---
title: "One process or several?"
description: "The same worker count can mean separate processes or threads in one process. Your Python runtime and the selected mode determine what is shared."
layout: page
type: doc
weight: 20
---

## Establish a baseline

Start with one worker and a representative route. With automatic selection this runs one async worker without a supervisor. Record response latency and memory while the application is busy.

```bash
pounce serve --app myapp:app --workers 1
```

## Repeat with several workers

```bash
pounce serve --app myapp:app --workers 4
```

Check the startup output for the resolved worker mode. With automatic selection and multiple workers, the runtime matters.

- **GIL enabled.** Async process workers use `fork`. Keep pre-fork state fork-safe. Create database connections and thread pools in `pounce.worker.startup` after the fork.
- **GIL disabled on Python 3.14t.** Sync thread workers share a process. Review mutable globals and verify that your dependencies support concurrent use.

A process-local cache has different behavior in those two setups. Confirm where writes need to become visible and use an external store if separate processes need the same state.

## Choose with evidence

Replay the same traffic mix. Compare tail latency, error rate, total memory and database pool usage. Include slow responses and long connections if real clients use them.

In the [December streaming comparison](/docs/about/performance/), four async
threads delivered the first event sooner than four sync threads. Sync used
less memory. Try both modes with your own mix of pages and live updates.

[Read the worker guide](/docs/deployment/workers/) · [Plan a server migration](/use-cases/migration/)
