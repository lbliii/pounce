# [![Pounce — Python ASGI server](https://raw.githubusercontent.com/lbliii/pounce/main/site/brand/assets/readme.webp)](https://lbliii.github.io/pounce/)

[![PyPI version](https://img.shields.io/pypi/v/bengal-pounce.svg)](https://pypi.org/project/bengal-pounce/)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](https://pypi.org/project/bengal-pounce/)
[![Status: Beta](https://img.shields.io/badge/status-beta-yellow.svg)](https://pypi.org/project/bengal-pounce/)

Pounce serves Python ASGI apps on Python 3.14+. If you use FastAPI,
Starlette or Django, you can keep your routes and change the server command.

## Run your app

In your project’s virtual environment, use the import path you’d give
Uvicorn. For `myapp.py` with an ASGI callable named `app`, run the following
from the directory containing the file.

```bash
python -m pip install bengal-pounce
pounce serve --app myapp:app
```

In a second terminal, request a route your app serves.

```bash
curl -i http://127.0.0.1:8000/
```

Look for your usual status and body. If `/` returns 404, try a known route.
Press Ctrl+C in the server terminal to stop. Add `--reload` for development.
For a factory, use `pounce serve --app 'myapp:create_app()'`.

### No app yet?

Save this as `myapp.py` in an empty directory, then run the commands above.
You’ll see `HTTP/1.1 200` and `Hello from Pounce!`.

```python
async def app(scope, receive, send):
    if scope["type"] != "http":
        return

    headers = [(b"content-type", b"text/plain")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"Hello from Pounce!\n"})
```

[Set up Python](https://lbliii.github.io/pounce/docs/get-started/installation/) ·
[More examples](examples/) ·
[Migrate from Uvicorn](https://lbliii.github.io/pounce/docs/tutorials/migrate-from-uvicorn/) ·
[Documentation](https://lbliii.github.io/pounce/docs/)

## When to choose Pounce

Pounce is written in Python. [Chirp uses it](https://github.com/lbliii/chirp/blob/main/src/chirp/server/dev.py)
for local development. For larger deployments, free-threaded Python lets
several workers share one copy of your app.

| If you need to… | Start here |
| --- | --- |
| Share a large read-only cache across workers | Run [thread workers](#choose-a-worker-model) on free-threaded Python. Synchronize access to mutable state. |
| Stream a long response through a reverse proxy | [Check when the first chunk arrives](#watch-a-response-arrive) directly and through the proxy. |
| Serve a local UI from a desktop tool | Use [`pounce.embedded()`](#embed-a-server-or-test-an-app) to start and stop the server with the tool. |
| Serve HTTP/3 from an ASGI application | Install the [HTTP/3 extra](#protocols-and-installation). Pounce handles sockets and uses [Zoomies](https://github.com/lbliii/zoomies) for QUIC. |

If throughput matters most, benchmark your current Uvicorn configuration
or Granian alongside Pounce. If you need Trio or cleartext HTTP/2, consider
Hypercorn. [Compare the worker models](https://lbliii.github.io/pounce/docs/about/comparison/).

## Choose a worker model

[Architecture](docs/architecture-guide.md) · [Worker guide](https://lbliii.github.io/pounce/docs/deployment/workers/)

```bash
pounce serve --app myapp:app --workers 4
```

Check the startup output to see which worker model Pounce selected. With
the default `worker_mode="auto"`, the choice depends on the worker count
and whether the global interpreter lock (GIL) is enabled.

| Configuration | How requests run |
| --- | --- |
| `workers=1` | One async worker in the current process |
| Multiple workers on Python 3.14t with the GIL disabled | Sync workers in threads sharing one process |
| Multiple workers with the GIL enabled | Async workers in separate processes created with `fork` |

Keep pre-fork state fork-safe. Create thread pools and database connections
in `pounce.worker.startup` after the fork, or set `workers=1`.
Pounce does not use `spawn` or `forkserver` for process workers.
See the [pre-fork safety contract](site/content/docs/deployment/workers.md#process-workers-gil).

For isolated async workers, explicitly set `worker_mode="subinterpreter"`.
This applies even with one worker. Embedded `Server` callers using this mode
must supply an importable `app_path="module:attribute"`.

For runtime diagnostics, enable [`/_pounce/info`](https://lbliii.github.io/pounce/docs/deployment/observability/).
Access defaults to loopback.

[Run the same ASGI response check on Uvicorn and Pounce](https://lbliii.github.io/pounce/docs/tutorials/migrate-from-uvicorn/#check-one-asgi-response).
Before adding workers, [calculate the database connection budget](https://lbliii.github.io/pounce/docs/deployment/workers/#how-many-database-connections-can-the-workers-open).
[Trace a request that fails only after deployment](https://lbliii.github.io/lbliii/python-web-troubleshooting/).

[Try the ASGI worker calculator](https://lbliii.github.io/lbliii/asgi-worker-calculator/) · [Download the Python example](https://lbliii.github.io/lbliii/assets/labs/pounce.zip) · [Uvicorn vs Pounce worker memory](https://lbliii.github.io/lbliii/uvicorn-pounce-memory/)

## Performance

The [December 15, 2026 Linux run](https://github.com/lbliii/pounce/actions/runs/49617153484)
measured an in-memory forum page at a fixed 1,000 requests per second.
The [Pounce source](https://github.com/lbliii/pounce/tree/36e0e9288465c2664aa1c124c47f7fb609a2b6d2)
reported 0.11.0. The runs used Python 3.14.11t and 3.14.4, base Uvicorn
0.57.0 and, on stock Python, Granian 2.8.10. The Linux artifacts omit
Hypercorn’s version. Compare servers within a Python build. The table shows
tail latency and peak resident memory (RSS) at that load. A p99 of 0.448 ms
means 99 in 100 requests completed in about 0.448 ms or less. This test did not measure maximum throughput.

| Python | Server | p99 | p99.9 | Peak RSS | Drops |
|---|---|---:|---:|---:|---:|
| 3.14t | Pounce | 0.448 ms | 0.517 ms | 65.3 MiB | 0 |
| 3.14t | Uvicorn | 0.481 ms | 0.531 ms | 312.0 MiB | 0 |
| 3.14t | Hypercorn | 0.590 ms | 0.710 ms | 317.1 MiB | 0 |
| 3.14 | Pounce | 0.775 ms | 0.855 ms | 184.4 MiB | 0 |
| 3.14 | Uvicorn | 0.731 ms | 0.819 ms | 233.9 MiB | 0 |
| 3.14 | Hypercorn | 0.751 ms | 0.840 ms | 240.9 MiB | 0 |
| 3.14 | Granian | 0.920 ms | 1.090 ms | 283.1 MiB | 0 |

Medians cover three 120-second trials on GitHub-hosted Ubuntu with four
workers and four persistent connections. RSS sums server processes and can
count shared memory more than once. Drops count unsent requests out of
360,000 scheduled per row. The fixed rate measures latency at a chosen load.

On Python 3.14t, Pounce had the lowest median p99 for the forum page.
Uvicorn led on p99 for a simpler hello response on the same Python build.
All servers completed the Linux trials without drops or errors.

In a separate uncapped test on a busy Mac, Pounce on Python 3.14.8t served
**25,425 forum requests/s** at **53.7 MiB** with four workers and 32
connections. It used the least memory in that test. Both Uvicorn configurations and
Granian served more pages per second. Pounce ranged from 20,486 to 38,027
requests/s over three short trials.

[All results, including streaming, ranges and errors](benchmarks/RESULTS.md) ·
[Reproduce the comparisons](benchmarks/README.md#benchmark-results)

## Watch a response arrive

To try Pounce without a framework, install `bengal-pounce` and save this as
`example.py`. The app sends one line immediately and another a second later.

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

Stop any other server on port 8000, then run the example.

```bash
pounce serve --app example:app --port 8000 --worker-mode async
```

In another terminal, turn off curl’s output buffering.

```bash
curl -N http://127.0.0.1:8000/
```

You’ll see `first`, a pause, then `last`. The first send sets `more_body=True`
so the connection can carry the rest of the response. Try the same request
through your reverse proxy. If both lines appear together there, check the
proxy’s buffering settings.

[Compare streaming and buffering](https://lbliii.github.io/pounce/#streaming) · [Check shutdown behavior](https://lbliii.github.io/pounce/docs/deployment/lifecycle/)

## Protocols and installation

The base install includes `h11` and `milo-cli`. Every HTTP/1.1 worker parses
request heads with Pounce’s built-in parser; h11 still frames bodies and
serializes responses. Install extras as needed,
for example `pip install 'bengal-pounce[h2]'`.

| Capability | Package |
| --- | --- |
| [HTTP/2](https://lbliii.github.io/pounce/docs/protocols/http2/) multiplexing | `bengal-pounce[h2]` |
| [WebSocket](https://lbliii.github.io/pounce/docs/protocols/websocket/) via wsproto | `bengal-pounce[ws]` |
| [TLS](https://lbliii.github.io/pounce/docs/configuration/tls/) with truststore | `bengal-pounce[tls]` |
| [HTTP/3](https://lbliii.github.io/pounce/docs/protocols/http3/) over QUIC, requires TLS | `bengal-pounce[h3]` |
| All protocol extras | `bengal-pounce[full]` |

For WebSocket over HTTP/2, install both `h2` and `ws`.
Most settings also work in `pounce.toml` or under `[tool.pounce]` in
`pyproject.toml`. Run `pounce config schema --output-format toml-template`
to see the available fields.

## Embed a server or test an app

To launch Pounce from a Python script, pass the same import path you used
on the command line.

```python
import pounce

if __name__ == "__main__":
    pounce.run("myapp:app", host="127.0.0.1", port=8000)
```

For a desktop app or tool, use the [embedded server](site/content/docs/deployment/embedded.md).
The context manager starts one async worker and waits until it accepts
connections. On exit it drains requests and joins the server thread.

```python
import pounce
from myapp import app

with pounce.embedded(app) as server:
    print(server.url)
    # Use the server while the context is open.
```

To test your app over a real HTTP connection, install `httpx` and use
`TestServer` in your test suite.

```python
import httpx
from pounce.testing import TestServer
from myapp import app

def test_homepage():
    with TestServer(app) as server:
        assert httpx.get(f"{server.url}/").status_code == 200
```

The [testing guide](https://lbliii.github.io/pounce/docs/testing/) covers
the `pounce_server` pytest fixture and multi-instance tests with `RoundRobinTestProxy`.

## Framework compatibility

The integration suite exercises FastAPI, Starlette, Django and Litestar.

| Framework | Status | Features Verified |
|-----------|--------|-------------------|
| **FastAPI** 0.135+ | Full | Routing, Pydantic validation, dependency injection, middleware, exception handlers, lifespan, WebSocket, streaming, OpenAPI schema |
| **Starlette** 1.0+ | Full | Routing, BaseHTTPMiddleware, lifespan with state, streaming, WebSocket, background tasks, exception handlers |
| **Django** 6.0+ | Full | Async views, URL routing, path params, JSON body, query params, middleware, error handling |
| **Litestar** 2.21+ | Core | Routing, dependency injection, middleware, lifespan, streaming, exception handlers. WebSocket routing has a known issue |

## Plan a deployment

- [Workers and lifecycle](https://lbliii.github.io/pounce/docs/deployment/) covers worker selection, compression and connection draining.
- [Backpressure](https://lbliii.github.io/pounce/docs/deployment/backpressure/) covers rate limits, request queues and load shedding.
- [Observability](https://lbliii.github.io/pounce/docs/deployment/observability/) covers Prometheus, Sentry and OpenTelemetry.
- [API reference](https://lbliii.github.io/pounce/docs/reference/api/) documents typed events such as `ResponseCompleted`.
- [Troubleshooting](https://lbliii.github.io/pounce/docs/troubleshooting/) covers common configuration and runtime problems.

## Development

```bash
git clone https://github.com/lbliii/pounce.git
cd pounce
uv sync --group dev
uv run pytest
```

See [Contributing](CONTRIBUTING.md) for setup and testing recipes.
Pounce is in **beta**. Check the [reference](https://lbliii.github.io/pounce/docs/reference/)
before upgrading.

## Agent verification

[Pounce Verify](plugins/pounce-verify/) gives Claude Code and Codex an opt-in
free-threaded import check and an optional loopback ASGI smoke test. It never
imports your application or changes the server's runtime dependencies.

## Preview the documentation theme

Run `./studio.sh` with uv to build a temporary Pages site and open Plume
Studio. Pass a staged Pages directory to reuse an export. Click an element
to trace its styles, then use **Compare live** to try edits across the home
page and reader at phone or desktop widths. Review can patch local
presentation CSS. Generated theme files stay preview-only.
Stop with Ctrl-C.

## License

MIT
