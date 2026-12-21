---
title: "When to choose Pounce for an ASGI application"
description: When Pounce fits, how it differs from process-based ASGI servers, and when to consider alternatives
draft: false
weight: 40
lang: en
type: doc
tags: [architecture, deployment]
keywords: [python asgi server, uvicorn alternative, architecture, deployment, free-threading]
category: explanation
nav_title: "When to Use Pounce"
---

# When to choose Pounce for an ASGI application

If you want workers to share a large read-only cache, test Pounce on
free-threaded Python. For a service that streams updates, measure what
clients receive while other requests compete for the same workers.

## Compare the same workload

The [server comparison](/docs/about/performance/) measures latency at a
fixed rate on Linux and throughput under heavier load on macOS. Check
which Uvicorn configuration matches your deployment. The local tests
measure asyncio with h11 and uvloop with httptools separately. If your
app streams updates, compare first-event times and missed page requests
alongside memory use.

## Pounce's Model

One automatic worker runs asynchronously. With multiple workers, Pounce
uses sync threads when the GIL is disabled and forked processes when it
is enabled. [Check your startup code](../../deployment/workers/) before
changing modes. Async workers use h11 for HTTP/1.1. Sync workers have
a built-in parser. [Other protocols](../../protocols/) need extras.

## When Pounce Fits

- **Shared caches.** Measure peak memory and check that concurrent writes are safe.
- **Streaming.** [Check chunk delivery](/use-cases/streaming/) through your actual proxy.
- **Embedding.** Run a [local server](../../deployment/embedded/) for the lifetime of a tool.
- **Python deployments.** The base install uses h11 and milo-cli. Python 3.14 supplies zstd compression.

## When to Consider Alternatives

- **Uvicorn** — Compare the base installation with the optional uvloop and httptools configuration if throughput is a priority.
- **Granian** — Consider Rust-based HTTP handling and compare its throughput and memory use on your workload.
- **Hypercorn** — Supports HTTP/2 without TLS (h2c) and trio/asyncio backends. Better if you need non-asyncio event loops or cleartext HTTP/2.
- **Existing deployments** — If your current setup works and you're not on 3.14t, there's no urgent reason to switch.

## Competitive Comparison

Use the [recorded comparisons](../performance/) to choose a test for
your own deployment. The December 2026 results used Pounce 0.11.0 source.

| Question | Compare |
| --- | --- |
| Will shared workers save memory? | Peak RSS at the same request rate, including all worker processes |
| How fast can pages arrive? | Uncapped throughput and trial ranges with identical connections |
| Can clients keep up with a live feed? | Time to first event, gaps between events and page drops |
| Can I switch without changing behavior? | [Response headers, startup resources and shutdown](../../tutorials/migrate-from-uvicorn/) |

## See Also

- [[docs/about/performance|Performance]] — Benchmarks and design
- [[docs/about/thread-safety|Thread Safety]] — The shared memory model
