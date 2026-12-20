---
title: "Where did the pause go?"
description: "Your app writes two lines a second apart. If the client gets both at once, compare the direct connection with the route through your proxy."
layout: page
type: doc
weight: 10
---

## Send two lines

The [homepage simulator](/#streaming) illustrates the timing. To see it on a real connection, install `bengal-pounce` on Python 3.14 or later. Save this as `example.py`.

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

## Watch the client

Start the example in one terminal.

```bash
pounce serve --app example:app --port 8000 --worker-mode async
```

Turn off curl’s output buffering in another terminal.

```bash
curl -N http://127.0.0.1:8000/
```

Expect `first`, a pause, then `last`. The pause comes from the example application. It says nothing about server throughput.

## Compare the public route

Repeat the request through your staging proxy. If only the proxied request arrives as a pair, inspect response buffering and compression there. If both runs arrive together, check when the app sends each body message and whether the client waits for the whole body.

## Test server-sent events

For a longer stream, run the [SSE example](https://github.com/lbliii/pounce/blob/main/examples/streaming_sse.py)
from a Pounce checkout. Stop the two-line example first.

```bash
pounce serve --app examples.streaming_sse:app
```

Repeat the `curl -N` request. Look for `heartbeat` events every second
and `message` events every three seconds. Press Ctrl+C to disconnect.

[Follow an ASGI request](/product/server/) · [Check what happens during shutdown](/product/lifecycle/)

## Why does FastAPI send the whole response at once?

Test the same [StreamingResponse](https://fastapi.tiangolo.com/advanced/custom-response/#streamingresponse)
directly and through the proxy. Run this in a scratch application with a
streaming client such as `curl -N`.

```python
import asyncio
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

@app.get("/ticks")
async def ticks():
    async def lines():
        for i in range(3):
            yield f"{i}\n"
            await asyncio.sleep(1)
    return StreamingResponse(lines(), media_type="text/plain")
```

If the direct request streams but the public one arrives in a batch, inspect
proxy buffering and compression. If both stream in curl, check whether your
client waits for the full body or a newline. Switching ASGI servers cannot
remove buffering in those layers.
