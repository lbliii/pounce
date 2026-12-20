---
title: Pounce | Python ASGI server
description: "Serve an existing Python ASGI app on localhost or try a one-file example with Pounce."
layout: home
---

[Serve an existing app](/docs/get-started/) with `pounce serve --app myapp:app`.
If `myapp.py` builds the app in `create_app`, add parentheses and quote
the import path so your shell passes them to Pounce.

```bash
python -m pip install bengal-pounce
pounce serve --app 'myapp:create_app()'
```

[Try a single file](/docs/get-started/quickstart/) · [Plan a deployment](/docs/deployment/)

## Choose a protocol

HTTP/1.1 comes with Pounce. Add only the protocols you use.

- HTTP/2 with `bengal-pounce[h2]`
- WebSocket with `bengal-pounce[ws]`
- TLS with `bengal-pounce[tls]`
- HTTP/3 over QUIC with `bengal-pounce[h3]`
- All protocol extras with `bengal-pounce[full]`

## Compare worker performance

In the December 15, 2026 Linux test, four Pounce threads (0.11.0 source,
Python 3.14.11t) served an in-memory forum page at a fixed 1,000 requests/s
over four connections. Median p99 was **0.448 ms** and peak resident memory
was **65.3 MiB**. This measures latency at one load.
[Compare workloads, servers and trial ranges](/docs/about/performance/).
