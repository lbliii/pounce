# [![Pounce — Python ASGI server](https://raw.githubusercontent.com/lbliii/pounce/main/site/brand/assets/readme.webp)](https://lbliii.github.io/pounce/)

[![PyPI version](https://img.shields.io/pypi/v/bengal-pounce.svg)](https://pypi.org/project/bengal-pounce/)
[![Python 3.14+](https://img.shields.io/badge/python-3.14+-blue.svg)](https://pypi.org/project/bengal-pounce/)
[![Status: Beta](https://img.shields.io/badge/status-beta-yellow.svg)](https://pypi.org/project/bengal-pounce/)

Pounce is a pure Python ASGI server for Python 3.14 and later. Run an app
locally, stream a response to a client, then choose a worker model for deployment.

[Documentation](https://lbliii.github.io/pounce/) · [Migrate from Uvicorn](https://lbliii.github.io/pounce/docs/tutorials/migrate-from-uvicorn/) · [Architecture](docs/architecture-guide.md)

## Run your app

If `myapp.py` exports an ASGI callable named `app`, run these commands from
the directory that contains it.

```bash
pip install bengal-pounce
pounce serve --app myapp:app --port 8000
```

Open [localhost:8000](http://127.0.0.1:8000/). Add `--reload` during development.
For an application factory, use `pounce serve --app 'myapp:create_app()'`.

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

[Compare streaming and buffering](https://lbliii.github.io/pounce/) · [Check shutdown behavior](https://lbliii.github.io/pounce/docs/deployment/lifecycle/)

## Choose a worker model

```bash
pounce serve --app myapp:app --workers 4
```

With `worker_mode="auto"`, the worker count and Python runtime determine how
Pounce handles requests.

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

Startup output shows the selected model. You can also enable
[`/_pounce/info`](https://lbliii.github.io/pounce/docs/deployment/observability/)
to inspect the running configuration. Access defaults to loopback.

## Protocols and installation

The base install includes `h11` and `milo-cli`. Async workers use h11 for
HTTP/1.1 and sync workers use Pounce’s built-in parser. Install extras as needed,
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

## Run Pounce from Python

```python
import pounce

if __name__ == "__main__":
    pounce.run("myapp:app", host="127.0.0.1", port=8000, workers=4)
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

## Test an application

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

### Framework compatibility

The integration suite exercises FastAPI, Starlette, Django and Litestar.

| Framework | Status | Features Verified |
|-----------|--------|-------------------|
| **FastAPI** 0.135+ | Full | Routing, Pydantic validation, dependency injection, middleware, exception handlers, lifespan, WebSocket, streaming, OpenAPI schema |
| **Starlette** 1.0+ | Full | Routing, BaseHTTPMiddleware, lifespan with state, streaming, WebSocket, background tasks, exception handlers |
| **Django** 6.0+ | Full | Async views, URL routing, path params, JSON body, query params, middleware, error handling |
| **Litestar** 2.21+ | Core | Routing, dependency injection, middleware, lifespan, streaming, exception handlers. WebSocket routing has a known issue |

## Performance

At 1,000 forum requests per second on free-threaded Python, Pounce had
the lowest median p99 and peak RSS in the
[December 15, 2026 Linux run](https://github.com/lbliii/pounce/actions/runs/49617153484).
The memory difference was larger than the latency difference. Pounce used
**65.3 MiB** and base Uvicorn used **312.0 MiB**. Uvicorn led on p99 for
the simpler hello response on the same Python build.
On stock Python, Uvicorn and Hypercorn both had lower forum p99 than
Pounce. All servers completed the Linux tests without drops or errors.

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

In a separate uncapped test on a busy Mac, Pounce on Python 3.14t served
**25,425 forum requests/s** at **53.7 MiB** with four workers and 32
connections. It used the least memory. Both Uvicorn configurations and
Granian served more pages per second. Pounce ranged from 20,486 to 38,027
requests/s over three short trials.

[All results, including streaming, ranges and errors](benchmarks/RESULTS.md) ·
[Reproduce the comparisons](benchmarks/README.md#benchmark-results)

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

## License

MIT
