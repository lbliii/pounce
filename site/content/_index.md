---
title: Pounce | Python ASGI server
description: Run the app locally, watch the first chunk arrive and check what happens to open requests during shutdown.
layout: home
---

**Beta · Python 3.14+**

```bash
pip install bengal-pounce
```

Save this as `example.py`.

```python
import asyncio

async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            event = await receive()
            if event["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif event["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"first\n", "more_body": True})
    await asyncio.sleep(1)
    await send({"type": "http.response.body", "body": b"last\n"})
```

Start `pounce serve --app example:app --port 8000 --worker-mode async` and run `curl -N http://127.0.0.1:8000/` in another
terminal. Watch for **first** followed by **last**. Repeat through your proxy
to check buffering. [Review drain behavior](/docs/deployment/lifecycle/)
before replacing an existing server.

## Choose a protocol

Pounce includes HTTP/1.1. Install the extras your application needs.

| Protocol | Install |
| --- | --- |
| HTTP/2 | `pip install 'bengal-pounce[h2]'` |
| WebSocket | `pip install 'bengal-pounce[ws]'` |
| TLS | `pip install 'bengal-pounce[tls]'` |
| HTTP/3 over QUIC | `pip install 'bengal-pounce[h3]'` |

## Continue

- [Run an app](/docs/get-started/)
- [Plan a deployment](/docs/deployment/)
- [Browse the documentation](/docs/)
- [How Pounce works](https://github.com/lbliii/pounce/blob/main/docs/architecture-guide.md)
