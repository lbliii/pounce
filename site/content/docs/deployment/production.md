---
title: "Run Pounce behind a production reverse proxy"
description: "Choose a bind address for the proxy location, start a worker and check how forwarded headers are handled."
draft: false
weight: 30
lang: en
type: doc
tags: [production, deployment, hardening, scaling]
keywords: [production, deployment, reverse-proxy, nginx, caddy, systemd, docker, unix-socket, health-check]
category: how-to
nav_title: "Production"
---

If a link works with a trailing slash but loses HTTPS without it,
[inspect the first redirect](#why-does-fastapi-redirect-https-to-http).
For a new deployment, start with the proxy address below.

## Recommended Configuration

For a proxy on the same machine, start on loopback. Use a private interface
or a platform-required bind address for a separate proxy. Check
[proxy trust](../security/) before relying on forwarded headers.

```bash
pounce serve --app myapp:app \
    --host 127.0.0.1 \
    --port 8000 \
    --workers 1 \
    --log-level warning \
    --log-format json \
    --header-timeout 10 \
    --health-check-path /health \
    --shutdown-timeout 15
```

Request `/health` and a real application route through the proxy. Increase
the [worker count](../workers/) only after checking startup resources and
measuring latency at the load you expect.

## Behind a Reverse Proxy

In most production setups, Pounce runs behind a reverse proxy (nginx, Caddy, etc.) that handles TLS termination, static files, and load balancing.

### Nginx (TCP)

```nginx
upstream pounce {
    server 127.0.0.1:8000;
}

server {
    listen 443 ssl http2;
    server_name example.com;

    ssl_certificate /etc/ssl/cert.pem;
    ssl_certificate_key /etc/ssl/key.pem;

    location / {
        proxy_pass http://pounce;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Request-ID $request_id;

        # WebSocket support
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }

    # Health check — bypass logging for probe traffic
    location = /health {
        proxy_pass http://pounce;
        access_log off;
    }
}
```

### Nginx (Unix Domain Socket)

Using a Unix socket eliminates TCP overhead and is the recommended approach when nginx and Pounce run on the same host.

```bash
pounce serve --app myapp:app --uds /run/pounce.sock --workers 0
```

```nginx
upstream pounce {
    server unix:/run/pounce.sock;
}

server {
    listen 443 ssl http2;
    server_name example.com;

    ssl_certificate /etc/ssl/cert.pem;
    ssl_certificate_key /etc/ssl/key.pem;

    location / {
        proxy_pass http://pounce;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Request-ID $request_id;
    }
}
```

### Caddy

```caddyfile
example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Caddy handles TLS automatically via Let's Encrypt.

### Proxy Header Trust

When behind a reverse proxy, configure `trusted_hosts` so Pounce honours `X-Forwarded-For`, `X-Forwarded-Proto`, and `X-Forwarded-Host` from trusted peers. Without this, proxy headers are stripped for security. Trusted `X-Forwarded-Host` updates both `scope["server"]` and the ASGI `Host` header, so host-routed multi-tenant apps see the public tenant authority instead of the internal proxy target.

```python
import pounce

pounce.run(
    "myapp:app",
    trusted_hosts=frozenset({"10.0.0.1"}),  # Your proxy's IP (tuples also accepted)
)
```

Or via CLI:

```bash
pounce serve --app myapp:app --trusted-hosts 10.0.0.1,10.0.0.2
```

The CLI uses the default single trusted hop. Configure
`forwarded_for_trusted_hops` in `ServerConfig` or `pounce.toml` when more than
one trusted proxy sits in front of Pounce.

:::{warning}
Never set `trusted_hosts=("*",)` in internet-facing deployments. A wildcard trusts every peer, allowing any client to spoof their IP via `X-Forwarded-For`.
:::

### Why does FastAPI redirect HTTPS to HTTP?

Suppose FastAPI serves `/items/`. A direct visit works, but when someone
opens `/items` the browser switches to HTTP. Inspect the first response
without following it. Substitute your public hostname and a route that
accepts GET.

```bash
curl -sS -D - -o /dev/null https://app.example/items
```

Read the `Location` header. The final slash and the scheme give you two
different clues.

```text
Browser                    TLS proxy                  Pounce → FastAPI
GET https://…/items  ────► terminates TLS ──────────► GET /items over HTTP
                           X-Forwarded-Proto: https     │
                                                       ▼
Browser follows ◄───────── 307 Location: https://app.example/items/
```

With FastAPI 0.168.3 and Pounce 0.11.2, the same route redirected in both
cases below. The proxy sent `X-Forwarded-Proto: https` and preserved the
public host.

| What Pounce sees | ASGI scheme | Location |
| --- | --- | --- |
| Peer outside the trusted set | `http` | `http://app.example/items/` |
| Trusted proxy peer | `https` | `https://app.example/items/` |

If the host or scheme is wrong, check that the TLS proxy sets the
forwarded scheme itself and passes the public host. Then [configure proxy
trust](#proxy-header-trust) for the direct peer that Pounce actually sees.
Keep the backend private. Trusting every client lets a caller supply those
headers directly.

Repeat the request. The destination must keep HTTPS, the public hostname
and the expected path. If only the slash changed, linking to `/items/`
directly avoids the extra round trip. For a missing path prefix, check
[FastAPI’s proxy and root path guide](https://fastapi.tiangolo.com/advanced/behind-a-proxy/).

## Health Checks

Pounce has a built-in health check endpoint that responds before the ASGI app is invoked — fast, lightweight, and independent of your application.

```bash
pounce serve --app myapp:app --health-check-path /health
```

The endpoint returns a JSON payload:

```json
{
    "status": "ok",
    "uptime_seconds": 3600.1,
    "worker_id": 0,
    "active_connections": 42
}
```

Health check requests are excluded from access logs to reduce noise from Kubernetes probes, load balancer checks, and monitoring agents.

### Kubernetes Probes

```yaml
livenessProbe:
    httpGet:
        path: /health
        port: 8000
    initialDelaySeconds: 5
    periodSeconds: 10
readinessProbe:
    httpGet:
        path: /health
        port: 8000
    initialDelaySeconds: 2
    periodSeconds: 5
```

## Request Tracing

Every request is assigned a unique `X-Request-ID` (UUID4 hex). The ID appears in:

- **Response headers** — `X-Request-ID` header on every response
- **ASGI scope** — `scope["extensions"]["request_id"]` for app-level access
- **Access logs** — Both text and JSON formats include the request ID

If a trusted proxy sends `X-Request-ID`, Pounce uses that value instead of generating a new one. This enables end-to-end tracing across services.

## Systemd Service

```ini
[Unit]
Description=Pounce ASGI Server
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/myapp
ExecStart=/opt/myapp/.venv/bin/pounce serve --app myapp:app \
    --host 0.0.0.0 \
    --workers 0 \
    --health-check-path /health \
    --log-format json
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

### Unix Socket with Systemd

```ini
[Unit]
Description=Pounce ASGI Server
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/myapp
ExecStart=/opt/myapp/.venv/bin/pounce serve --app myapp:app \
    --uds /run/pounce.sock \
    --workers 0 \
    --health-check-path /health \
    --log-format json
Restart=always
RestartSec=5
RuntimeDirectory=pounce

[Install]
WantedBy=multi-user.target
```

## Docker

```dockerfile
FROM python:3.14t-slim

WORKDIR /app
COPY . .
RUN pip install bengal-pounce[full] .

EXPOSE 8000
HEALTHCHECK CMD curl -f http://localhost:8000/health || exit 1
CMD ["pounce", "myapp:app", "--host", "0.0.0.0", "--workers", "0", "--health-check-path", "/health", "--log-format", "json"]
```

## Graceful Shutdown

Pounce handles `SIGINT` and `SIGTERM`:

1. Stop accepting new connections
2. Wait for in-flight requests to complete (up to `shutdown_timeout`)
3. Send ASGI lifespan shutdown event
4. Clean up Unix socket file (if using UDS)
5. Exit cleanly

## Connection Backpressure

When the connection limit is reached (`max_connections`), Pounce returns an HTTP `503 Service Unavailable` response with a `Retry-After: 5` header instead of silently dropping the connection. This gives clients actionable feedback.

## Security Checklist

- [ ] Run behind a reverse proxy for TLS termination
- [ ] Set `trusted_hosts` to your proxy's IP address
- [ ] Set appropriate `max_request_size` for your application
- [ ] Use `--header-timeout` to protect against slowloris attacks (default: 10s)
- [ ] Use `--log-format json` for structured logging (parseable by log aggregators)
- [ ] Set `server_header` to a generic value (or empty) to avoid version fingerprinting
- [ ] Use `--workers 0` for auto-scaled parallelism
- [ ] Enable `--health-check-path /health` for load balancer integration

## See Also

- [[docs/deployment/security|Security]] — Proxy headers, CRLF protection, request smuggling
- [[docs/deployment/observability|Observability]] — Health checks, request IDs, Prometheus metrics
- [[docs/configuration/tls|TLS]] — Direct TLS termination
- [[docs/deployment/workers|Workers]] — Worker count tuning
- [[docs/deployment/embedding|Framework Embedding]] — Minimum adapter surface for frameworks that launch Pounce
- [[docs/configuration/server-config|ServerConfig]] — All configuration options
