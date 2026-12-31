# Pounce serve reference

Checked against this repository's source. Package version in tree: `0.11.2`.
Requires Python `>=3.14`. PyPI name: `bengal-pounce`. Import name: `pounce`.
CLI entry point: `pounce = pounce._cli:main`. Also `python -m pounce`.

## Install extras

| Extra | Packages |
| --- | --- |
| (base) | `h11`, `milo-cli` |
| `h2` | `h2>=4.3.0` |
| `ws` | `wsproto>=1.3.2` |
| `tls` | `truststore>=0.10.4` |
| `h3` | `bengal-zoomies>=0.3.3` |
| `full` | all four extras |

## CLI

Root flags such as `--mcp` come from milo-cli. Subcommands:

| Command | Signature |
| --- | --- |
| `serve` | `pounce serve --app APP [options]` |
| `check` | `pounce check --app APP [same options as serve]`; exit 1 on failure |
| `info` | `pounce info [--output-format text\|json]` |
| `init` | `pounce init [--directory DIR] [--force]` |
| `config schema` | `pounce config schema [--output-format json\|toml-template]` |
| `config show` | `pounce config show [--config PATH] [--output-format toml\|json] [--host] [--port] [--workers]` |
| `bench` | `pounce bench [--workers 1] [--duration 10] [--connections 50] [--compare]` |

App path: `module:attribute` or `module:factory()`. Dotted modules work
(`myapp.web:app`). Current directory is added to `sys.path`.

### `serve` / `check` options

`--app` is required. Boolean flags are store-true. Unset options fall
through to TOML, then `ServerConfig` defaults.

| Flag | Default / notes |
| --- | --- |
| `--config PATH` | Auto: `pounce.toml`, else `pyproject.toml` `[tool.pounce]` |
| `--host TEXT` | `127.0.0.1` |
| `--port INT` | `8000` |
| `--uds PATH` | Unix socket; exclusive with host/port bind |
| `--workers INT` | `1`; `0` means `os.cpu_count()` |
| `--worker-mode TEXT` | `auto`, `sync`, `async`, or `subinterpreter` |
| `--cpu-affinity` | Linux pin; off by default |
| `--keep-alive-timeout FLOAT` | `5.0` |
| `--header-timeout FLOAT` | `10.0` |
| `--request-timeout FLOAT` | `30.0` |
| `--write-timeout FLOAT` | `30.0` |
| `--startup-timeout FLOAT` | `30.0` |
| `--shutdown-timeout FLOAT` | `10.0` |
| `--log-level TEXT` | `debug\|info\|warning\|error\|critical`; default `info` |
| `--log-format TEXT` | `auto\|text\|json`; default `auto` |
| `--no-access-log` | Sets `access_log=False` |
| `--metrics` | Enables Prometheus at `metrics_path` (default `/metrics`) |
| `--health-check-path TEXT` | Built-in health path; off when omitted |
| `--no-compression` | Compression is on by default |
| `--server-timing` | Off by default |
| `--no-http2` | HTTP/2 ALPN is on when TLS and the `h2` extra are present |
| `--http3` | Requires TLS cert and key, and the `h3` extra |
| `--reload` | Off by default |
| `--reload-include TEXT` | Extra extensions, comma-separated |
| `--reload-dir PATH` | Extra watch directory; repeatable |
| `--ssl-certfile PATH` | Must be paired with `--ssl-keyfile` |
| `--ssl-keyfile PATH` | Must be paired with `--ssl-certfile` |
| `--trusted-hosts TEXT` | Comma-separated direct peer IPs/hostnames |
| `--debug` | Rich error pages; never in production |
| `--max-requests-per-connection INT` | `0` = unlimited |
| `--root-path TEXT` | ASGI `root_path` |
| `--app-name`, `--app-tagline`, `--app-version` | Startup banner |
| `--signage TEXT` | `full`, `minimal`, or `off` |

`--http3` with `--uds` raises `ValueError`.

`ServerConfig`-only (no CLI flag): `backlog`, `max_request_size`,
`max_header_size`, `max_headers`, `max_connections`, `static_files`,
rate-limit and request-queue knobs, introspection, and similar fields.
List them with `pounce config schema`.

## Python API

```python
pounce.run(app: str | ASGIApp, **kwargs) -> None
pounce.run(app: str | ASGIApp, *, config: ServerConfig) -> None

pounce.embedded(
    app: ASGIApp,
    *,
    config: ServerConfig | None = None,
    shutdown_reason: str = "shutdown",
    allowed_hosts: Collection[str] | None = None,
    **kwargs,
) -> EmbeddedServer

EmbeddedServer.start(*, timeout: float | None = None) -> str
EmbeddedServer.stop(*, timeout: float | None = None) -> None
EmbeddedServer.url / .host / .port / .socket_path

ServerConfig(...)  # frozen, kw_only; see fields below
ServerConfig.resolve_workers() -> int
ServerConfig.from_mapping(mapping) -> ServerConfig

from pounce.testing import TestServer, serve, RoundRobinTestProxy
TestServer(app, *, host="127.0.0.1", port=0, **config_kwargs)
TestServer.start(*, timeout: float = 5.0) -> None
TestServer.stop(*, timeout: float = 5.0) -> None
TestServer.url / .host / .port / .is_running
async with serve(app, **kwargs) as server: ...

CORSMiddleware(
    allow_origin="*",
    allow_methods="GET, POST, PUT, DELETE, OPTIONS",
    allow_headers="*",
    max_age=3600,
)
SecurityHeadersMiddleware(
    *,
    x_frame_options="DENY",
    x_content_type_options="nosniff",
    x_xss_protection="1; mode=block",
    hsts="",
    csp="default-src 'self'",
    referrer_policy="strict-origin-when-cross-origin",
    permissions_policy="camera=(), microphone=(), geolocation=()",
)
create_static_handler(
    mounts: dict[str, str],
    cache_control="public, max-age=3600",
    precompressed=True,
    follow_symlinks=False,
    index_file="index.html",
) -> StaticFiles
```

Public exports also include `ASGIApp`, `Scope`, `Receive`, `Send`,
`Response`, `StaticFiles`, `PounceError`, `LifespanError`, `ReloadError`,
`SupervisorError`, `TLSError`, and lifecycle collectors/events.

`pounce.run` accepts an import string or a callable. Mixing `config=` with
other keywords raises `TypeError`.

### Worker selection

| Setup | Runtime |
| --- | --- |
| `workers=1` (unless `subinterpreter`) | One async worker in-process |
| `workers>=2`, GIL disabled, `auto`/`sync` | Sync workers in threads |
| `workers>=2`, GIL enabled | Async workers in `fork` processes |
| `worker_mode="subinterpreter"` | Isolated async workers; needs importable `app_path` |

Explicit `sync` on a GIL build falls back to async process workers.

### Selected `ServerConfig` defaults

`host="127.0.0.1"`, `port=8000`, `workers=1`, `worker_mode="auto"`,
`http2_enabled=True`, `http3_enabled=False`, `compression=True`,
`reload=False`, `health_check_path=None`, `trusted_hosts=frozenset()`,
`static_files={}`, `ssl_certfile=None`, `ssl_keyfile=None`.

`embedded` desktop defaults override to loopback, ephemeral port, one
async worker, reload/access log/HTTP/2/HTTP/3 off, and
`worker_startup_failure="shutdown"`.

## Docs

https://lbliii.github.io/pounce/docs/configuration/cli/
https://lbliii.github.io/pounce/docs/configuration/server-config/
https://lbliii.github.io/pounce/docs/reference/api/
