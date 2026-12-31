---
name: pounce-serve
description: Serve a Python ASGI app with Pounce (PyPI package bengal-pounce). Use when installing Pounce, running pounce serve, embedding a local server, testing over HTTP, or replacing a Uvicorn command.
---

# Serve an ASGI app with Pounce

Pounce is a Python ASGI server for Python 3.14+. The import package is
`pounce`. The CLI command is `pounce`. Compact signatures live in
[reference.md](reference.md).

## Install

```bash
python -m pip install bengal-pounce
```

In a uv project: `uv add bengal-pounce`. Confirm with `pounce --help`.

Optional extras: `bengal-pounce[h2]`, `[ws]`, `[tls]`, `[h3]`, `[full]`.
WebSocket over HTTP/2 needs both `h2` and `ws`. HTTP/3 needs TLS and `[h3]`.

## Serve from the CLI

Pass the same `module:attribute` path you would give Uvicorn. Run from the
directory that contains the module.

```bash
pounce serve --app myapp:app
pounce serve --app 'myapp:create_app()'
pounce check --app myapp:app
```

Defaults: bind `127.0.0.1:8000`, one worker, `worker_mode="auto"`.
`--reload` watches the working directory. Stop with Ctrl+C.

`pounce serve --help` lists flags. Settings also load from `pounce.toml`
or `[tool.pounce]` in `pyproject.toml`. Inspect them with
`pounce config schema` and `pounce config show`.

## Serve from Python

`pounce.run` blocks in the calling thread until the server stops.

```python
import pounce

if __name__ == "__main__":
    pounce.run("myapp:app", host="127.0.0.1", port=8000)
```

Pass `ServerConfig` keyword arguments, or `config=ServerConfig(...)`.
Do not mix the two.

For a desktop tool, wait until the listener is ready:

```python
import pounce
from myapp import app

with pounce.embedded(app) as server:
    print(server.url)
```

`embedded` runs one async worker, binds an ephemeral loopback port, and
leaves reload, HTTP/2, and HTTP/3 off unless you opt in.

## Test over HTTP

```python
from urllib.request import urlopen
from pounce.testing import TestServer

with TestServer(app) as server:
    with urlopen(server.url, timeout=5) as response:
        assert response.status == 200
```

Installing `bengal-pounce` registers the pytest fixture `pounce_server`.
The factory starts the server; use the returned object directly:

```python
def test_homepage(pounce_server):
    server = pounce_server(app)
    assert server.is_running
```

## Examples

### 1. One-file ASGI app

Save as `myapp.py`, then run `pounce serve --app myapp:app` and
`curl -i http://127.0.0.1:8000/`.

```python
async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    headers = [(b"content-type", b"text/plain")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"Hello from Pounce!\n"})
```

### 2. Development reload

```bash
pounce serve --app myapp:app --reload --log-level debug
```

### 3. Integration test

```python
from urllib.request import urlopen
from pounce.testing import TestServer
from myapp import app

def test_app():
    with TestServer(app) as server:
        with urlopen(server.url, timeout=5) as response:
            assert response.status == 200
```

## Pitfalls

- Install `bengal-pounce`. Do not `pip install pounce`.
- Use `pounce serve --app myapp:app`. The form `pounce myapp:app` is not the CLI.
- Quote factory paths: `'myapp:create_app()'`.
- `workers=1` always runs one async worker, even with `--worker-mode sync`.
  Thread workers need `--workers 2` or more on free-threaded Python.
- Multiple workers on a GIL build use `fork`. Create pools and DB connections
  in `pounce.worker.startup`, or set `workers=1`.
- `--ssl-certfile` requires `--ssl-keyfile`. `--http3` cannot be combined with `--uds`.
- Empty `trusted_hosts` strips `X-Forwarded-*`. List the direct proxy peer IPs.
- `CORSMiddleware` adds response headers and does not answer `OPTIONS` preflight.
- `--debug` is for local development only.
- `max_request_size`, `max_connections`, and `backlog` are `ServerConfig` fields,
  not CLI flags.
- `pounce_server(app)` already starts the server. Do not wrap it in `with`.
- `StaticMount` is not exported from `pounce`. Use
  `ServerConfig(static_files={"/static": "./public"})`.

## Docs

- https://lbliii.github.io/pounce/docs/
- https://lbliii.github.io/pounce/docs/get-started/installation/
- https://lbliii.github.io/pounce/docs/get-started/quickstart/
- https://lbliii.github.io/pounce/docs/configuration/cli/
- https://lbliii.github.io/pounce/docs/reference/api/
- https://lbliii.github.io/pounce/docs/deployment/embedded/
- https://lbliii.github.io/pounce/docs/testing/
- https://lbliii.github.io/pounce/docs/tutorials/migrate-from-uvicorn/
