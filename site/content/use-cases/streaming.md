---
title: "Why FastAPI StreamingResponse sends everything at once"
nav_title: "Streaming responses"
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
directly and through the proxy. Save this as `ticks.py` in a scratch directory
with FastAPI, Uvicorn and bengal-pounce installed.

```python
import asyncio
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

api = FastAPI()

@api.get("/ticks")
async def ticks():
    async def lines():
        for i in range(3):
            yield f"{i}\n"
            await asyncio.sleep(1)
    return StreamingResponse(lines(), media_type="text/plain")

async def app(scope, receive, send):
    # This demo has no per-worker setup or cleanup.
    if scope["type"] in {
        "pounce.worker.startup",
        "pounce.worker.draining",
        "pounce.worker.shutdown",
    }:
        return
    await api(scope, receive, send)
```

Run one server at a time. In a second terminal, run
`curl -N http://127.0.0.1:8000/ticks` for each server. Stop the first
with Ctrl+C before starting the second.

```sh
uvicorn ticks:app --host 127.0.0.1 --port 8000
pounce serve --app ticks:app --host 127.0.0.1 --port 8000
```

Both servers delivered `0`, `1` and `2` about one second apart on loopback
with FastAPI 0.168.3, Uvicorn 0.58.0 and Pounce 0.11.2 on Python 3.14t.

If the direct request streams but the public one arrives in a batch, inspect
proxy buffering and compression. If both stream in curl, check whether your
client waits for the full body or a newline. Switching ASGI servers cannot
remove buffering in those layers.

### Deploy the FastAPI stream on free-threaded Python

Keep the same `ticks.py`. On a host with uv, create an isolated
environment, then check the interpreter **after** it imports the app.

```bash
uv venv --python 3.14t .venv
uv pip install --python .venv/bin/python fastapi bengal-pounce
.venv/bin/python -c 'import sys, ticks, pounce; print(sys._is_gil_enabled())'
.venv/bin/pounce serve --app ticks:app --host 127.0.0.1 --port 8000 --workers 2 --worker-mode async
```

Expect `False` for this environment. If it prints `True`, check the
interpreter path and import warnings before drawing conclusions about
threading. Keep this listener private and point the reverse proxy on
the same machine at `127.0.0.1:8000`. Use the app directory as the
service working directory and the absolute executable path in the service.

```text
FastAPI yields       0 ─── 1 ─── 2
curl -N to Pounce    0 ─── 1 ─── 2
curl -N via proxy    ·     ·     ·  012   ← first change in timing
```

That last row is an example of a buffered route. Reproduce it with
[the ASGI streaming debugger](https://lbliii.github.io/lbliii/asgi-streaming-debugger/).
For a real test, use the same client on both routes. If the proxy is
nginx, inspect [proxy_buffering](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering)
on the streaming location. Retest just that endpoint before changing a
site-wide default. More workers let you handle more concurrent work.
They cannot flush an intermediary's buffer.

### Why does the worker startup hook raise an assertion?

When we served the FastAPI object directly, Starlette 1.11.2 rejected
Pounce’s extra worker scopes. The stream still worked, but Pounce logged
warnings at startup and shutdown. The wrapper above handles just those
optional worker events and forwards ordinary ASGI lifespan, HTTP and
WebSocket calls. If your app needs [per-worker initialization](/docs/deployment/workers/),
implement the hooks instead of skipping them. Investigate any exception
from the application’s own lifespan handler separately.
