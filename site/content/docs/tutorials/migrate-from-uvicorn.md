---
title: "Migrate from Uvicorn to Pounce with the same ASGI app"
nav_title: "Migrate from Uvicorn"
description: "Compare a read-only route on two ports, map Uvicorn flags to Pounce and rehearse a rollback on Python 3.14+."
draft: false
weight: 10
lang: en
type: doc
tags: [migration, uvicorn, tutorial]
keywords: [migration, uvicorn, switch, replace, comparison]
category: how-to
---

## Overview

If you already have an app, keep its import path and pick one read-only
route. To try both servers from an empty folder, start with the
[standalone ASGI example](#check-one-asgi-response). Install `uvicorn`
and `bengal-pounce` in the same Python 3.14+ environment. For a real app,
use test data and disable duplicate background jobs before starting two copies.

## CLI Comparison

Leave Uvicorn running on port 8000. For example, if you normally start it
from the project directory, use this command.

```bash
uvicorn myapp:app --host 127.0.0.1 --port 8000
```

In a second terminal with the same environment, start Pounce on port 8001.

```bash
python -m pip install bengal-pounce
pounce serve --app myapp:app --host 127.0.0.1 --port 8001 --workers 1
```

Use a third terminal to compare a known read-only route. Substitute the
path your application serves.

```bash
curl -i http://127.0.0.1:8000/
curl -i http://127.0.0.1:8001/
```

For a JSON health route, the two responses could look like this.

| Check | Uvicorn on 8000 | Pounce on 8001 |
| --- | --- | --- |
| Status | 200 | 200 |
| Content type | application/json | application/json |
| Body | `{"ok":true}` | `{"ok":true}` |

If they differ, leave traffic on 8000 and stop the test process on 8001
with Ctrl+C. To restore the original process if you stopped it, run
`uvicorn myapp:app --port 8000` with your previous flags. If your service
depends on Uvicorn's process isolation, keep that deployment until you
have compared [worker behavior](/docs/deployment/workers/) and
[measurements under load](/docs/about/performance/).

Compare status, content type and body. Request IDs and dates can differ.
Check redirects and error responses too.

## Check one ASGI response

To reproduce the table without your own application, start with ports
8000 and 8001 free. Save this as `myapp.py` in a scratch directory. This tiny
ASGI app only handles HTTP and the startup and shutdown messages.

```python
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
        return  # Ignore optional server hooks.
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": b'{"ok":true}'})
```

Run the two server commands above from that directory. In a third terminal,
run this Python check. It ignores headers such as `Date` that can legitimately
differ between requests.

```python
import json
from urllib.request import urlopen

for port in (8000, 8001):
    with urlopen(f"http://127.0.0.1:{port}/", timeout=3) as response:
        assert response.status == 200
        assert response.headers.get_content_type() == "application/json"
        assert json.load(response) == {"ok": True}
```

If both requests pass, stop the test servers. Repeat with a read-only
route on your own app before switching traffic. A matching response tells
you nothing about database capacity. [Count the connections workers can open](https://lbliii.github.io/pounce/docs/deployment/workers/#how-many-database-connections-can-the-workers-open)
before raising the worker count. If the mismatch appears only through a proxy,
[follow the request from the browser](https://lbliii.github.io/lbliii/python-web-troubleshooting/).

## Flag Mapping

| Uvicorn Flag | Pounce Equivalent | Notes |
|--------------|-------------------|-------|
| `--host` | `--host` | Same |
| `--port` | `--port` | Same |
| `--workers` | `--workers` | Check the worker model below before increasing the count |
| `--reload` | `--reload` | Built-in, no watchfiles needed |
| `--log-level` | `--log-level` | Check accepted levels in the CLI reference |
| `--ssl-certfile` | `--ssl-certfile` | Same |
| `--ssl-keyfile` | `--ssl-keyfile` | Same |
| `--root-path` | `--root-path` | Same |
| `--no-access-log` | `--no-access-log` | Same |
| `--factory` | *(automatic)* | Use `'myapp:create_app()'` syntax |
| `--http h11` | *(default)* | Async workers use h11 |
| `--http httptools` | No direct equivalent | Sync workers have a built-in HTTP/1.1 parser |
| `--ws websockets` | `bengal-pounce[ws]` | Uses wsproto instead |
| `--h11-max-incomplete-event-size` | `ServerConfig(h11_max_incomplete_event_size=...)` | Python or TOML |

## Programmatic Comparison

In your launcher, replace `uvicorn.run("myapp:app", port=8000)` with
`pounce.run("myapp:app", port=8000)` and import `pounce`.
See the [Python API](/docs/reference/api/#pouncerun).

## Key Differences

- **Workers.** The default is one async worker. With multiple automatic workers and the GIL enabled, Pounce uses `fork`. Create pools, threads and process-local clients in `pounce.worker.startup` after the fork. With the GIL disabled, threads share your app. Review [worker safety](/docs/deployment/workers/) first.
- **Headers.** Check the host, scheme and client address behind your proxy. Configure [proxy trust](/docs/deployment/security/) for the peers you control.
- **Compression.** Pounce can compress responses with gzip or zstd. If your middleware or proxy handles compression, try `--no-compression` and compare [stream timing](/use-cases/streaming/).
- **Protocols.** Install [extras](/docs/get-started/installation/#optional-extras) for WebSocket or HTTP/2. Test the actual handshake through your proxy.

## Migration Steps

### Install Pounce

Add `bengal-pounce` and the extras you tested to your project dependencies.
For a uv project, use `uv add bengal-pounce` and commit the updated lockfile.

### Replace the run command

Map the flags you use and repeat the comparison with your intended worker
count. Reserve `--reload` for development.

### Update Dockerfile / systemd

Update the container command or service unit in staging. Check startup,
readiness and [shutdown with an open request](/docs/deployment/lifecycle/).

### Test your application

Compare errors and latency under the same load. Use `--server-timing`
for a breakdown of time spent inside Pounce.

Before adding workers, [check the database connection budget during a rolling update](../../deployment/workers/#how-many-database-connections-can-the-workers-open). An extra replica can exhaust a pool budget that looked comfortable in the two-port test.

## When to keep Uvicorn

Keep Uvicorn if it already meets your latency and memory targets and your
app gains little from sharing data. In the [Linux comparison](/docs/about/performance/),
Uvicorn had lower p99 latency on the simple hello route. On a forum page,
Pounce used less memory and the p99 ranges overlapped. Both results depend
on the workload and the Python build.

For an app with a large read-only table, [test which workers share the object](https://lbliii.github.io/lbliii/posts/pounce-free-threading-asgi-server/)
before measuring memory under load. Check the GIL in the serving process,
after the application imports its dependencies.

## Verify Migration

Before switching traffic, confirm that your health probe, redirects,
streaming clients and WebSockets behave as expected. Keep the old launch
command available until the new deployment meets your service targets.

## See Also

[CLI flags](/docs/configuration/cli/) · [Compare servers](/docs/about/comparison/) · [Deployment](/docs/deployment/)
