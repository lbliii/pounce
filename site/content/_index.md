---
title: Pounce | Python ASGI server
description: "Run a Python ASGI app, stream responses, choose a worker model and manage open connections during deployment."
layout: home
---

**Beta · Python 3.14+**

```bash
pip install bengal-pounce
pounce serve --app myapp:app --workers 1 --port 8000
```

Use the command above if `myapp.py` exports an ASGI callable named `app`. Starting from scratch? [Run the two-line stream](/use-cases/streaming/) with the same pause as the simulator.

## Choose a protocol

HTTP/1.1 comes with Pounce. Add only the protocols you use.

- HTTP/2 with `bengal-pounce[h2]`
- WebSocket with `bengal-pounce[ws]`
- TLS with `bengal-pounce[tls]`
- HTTP/3 over QUIC with `bengal-pounce[h3]`
- All protocol extras with `bengal-pounce[full]`

## Compare worker performance

Four Pounce threads on Python 3.14t served 1,000 forum requests per second
with **0.448 ms p99 latency** and **65.3 MiB peak RSS** in the December 15
Linux test. [Compare servers, workloads and trial ranges](/docs/about/performance/).

[Explore the server](/product/) · [See use cases](/use-cases/) · [Browse the documentation](/docs/)
