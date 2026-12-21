---
title: "Embed a Pounce ASGI server in a Python application"
description: "Start one async worker in the current process, wait for readiness and stop it from the host application."
draft: false
weight: 38
lang: en
type: doc
tags: [deployment, embedded, desktop, lifecycle]
keywords: [embedded, EmbeddedServer, ready, stop, PyInstaller]
category: guide
nav_title: "Embedded Server"
---

`pounce.embedded` runs one async worker inside the current process. Use it from
a desktop or tool host that needs to know when the server can accept
connections, and that needs `stop()` to drain open streams. Framework adapters
that block in `Server.run()` should follow
[[docs/deployment/embedding|Framework Embedding]] instead.

```python
import pounce

with pounce.embedded(app) as server:
    print(server.url)
```

`start()` returns `http://host:port` for TCP, or the Unix socket path when
`uds` is set. The return happens only after all of these are true:

- lifespan startup completed;
- `pounce.worker.startup` completed;
- the listener can accept connections.

A failed lifespan or worker-startup hook raises the original exception on the
caller. The embedded default for `worker_startup_failure` is `shutdown`, so a
required worker hook cannot leave the server accepting traffic.

## What this helper leaves off

The desktop defaults bind `127.0.0.1` on an ephemeral port, use one async
worker, and turn off reload, access logs, HTTP/2, and HTTP/3. Logging uses the
text format at warning level. Pass a `ServerConfig` or keyword overrides to
change a default. These combinations are rejected:

| Setting | Why |
|---|---|
| `workers` that does not resolve to 1 | The helper owns one thread and one listener. |
| `worker_mode="sync"` or `"subinterpreter"` | The in-process path is the async worker. `auto` is accepted and still uses that path when `workers` is 1. |
| `reload=True` | Restart an `EmbeddedServer` after the app changes, or use `pounce.run`. |
| `http3_enabled=True` | HTTP/3 opens a UDP listener this helper does not supervise. |

HTTP/2 can be turned back on with `http2_enabled=True`.

`Server.run()` is a separate path. It still installs signal handlers and still
prints the startup banner, including `POUNCE_APP_NAME`, `POUNCE_APP_TAGLINE`,
`POUNCE_APP_VERSION`, and `POUNCE_SIGNAGE`. Embedded startup skips that banner
and does not import Kida. Pass `log_format="json"` or `"auto"` on a config
object when the host wants a different log formatter.

## Stop and open streams

`stop()` sends `pounce.worker.draining` with the `shutdown_reason` (the default
is `"shutdown"`), closes the listener, and joins the server thread for up to
`shutdown_timeout`. A response that finishes when it receives the drain scope,
including an SSE stream, completes inside that budget. After `stop()` returns,
the port or socket path is free and the `pounce-embedded` thread is gone.

```python
server = pounce.embedded(app, shutdown_reason="window-close", shutdown_timeout=3.0)
server.start()
server.stop()
```

`stop()` can be retried. If the thread is still alive when the budget ends,
`stop()` raises `TimeoutError` and leaves the server running.

## Host check and Unix sockets

`allowed_hosts` rejects HTTP requests whose `Host` header is not in the list.
The comparison is case-insensitive and accepts either the full header or the
hostname with the port removed. `None` skips the check. An empty list is an
error. The response is `400` and does not echo the rejected header.

```python
server = pounce.embedded(app, allowed_hosts=["app.local"])
```

`uds` uses the existing Unix socket listener. `start()` returns the socket
path, `socket_path` reads it, and `url` raises because there is no TCP port.
`stop()` removes the socket file.

On Linux and macOS each request on the socket carries the client's uid, gid,
and pid in `scope["extensions"]["pounce.peer"]`, and `uds_allowed_uids` can
refuse other uids. See
[Unix Socket Peer Credentials](/docs/configuration/server-config/#unix-socket-peer-credentials).

## Frozen apps

The `pyinstaller40` entry point `pounce._pyinstaller:get_hook_dirs` points
PyInstaller at `hook-pounce.py`. That hook collects pounce data files,
including Kida templates used by `Server.run`, and copies `bengal-pounce`
metadata. When a frozen bundle still has no distribution metadata,
`pounce.__version__` uses the version shipped in `pounce.version` instead of
a dev placeholder.

## See Also

- [[docs/deployment/embedding|Framework Embedding]] — foreground `Server.run()` adapters
- [[docs/deployment/lifecycle|Server Lifecycle]] — drain and shutdown bounds
- [[docs/reference/api|API Reference]] — `embedded` and `EmbeddedServer`
