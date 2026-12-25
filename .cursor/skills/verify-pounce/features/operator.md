# Operator

An operator validates configuration, terminates TLS, monitors health and logs, chooses workers, and shuts the server down gracefully.

## Sub-features

- `pounce check` and `pounce config schema`.
- TLS with HTTP/1.1 and HTTP/2 via ALPN.
- `--health-check-path` readiness endpoint.
- JSON logs (`--log-format json`).
- `--workers 2 --worker-mode sync` thread workers on free-threaded Python.
- SIGTERM drain of in-flight requests.

## How to get to it (user POV)

1. Run `pounce check --app myapp:app` before starting.
2. Start with `--ssl-certfile` and `--ssl-keyfile` for HTTPS.
3. Send SIGTERM to stop; Pounce drains connections before exiting.

## Driving it with persona_checks.py

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py operator
~~~

## Gotchas

- A second SIGTERM during drain forces an immediate exit.
- `workers=1` runs the single async worker even with `--worker-mode sync`.
