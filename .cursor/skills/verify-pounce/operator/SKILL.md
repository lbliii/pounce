---
name: verify-pounce-operator
description: Verify Pounce from the operator persona - pounce check and config schema, TLS with HTTP/1.1 and HTTP/2, the health endpoint, JSON logs, thread workers, and graceful SIGTERM shutdown.
---

# Verify Pounce - Operator Persona

An operator validates configuration before starting, terminates TLS, checks health, reads logs, chooses workers, and expects graceful shutdown on SIGTERM.

## Deterministic check (pass/fail gate)

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py operator --run-id <run-id>
~~~

Checks: pounce check passes a valid app and config; pounce check reports an invalid config and a missing app as [FAIL]; pounce config schema lists limits and timeouts; a temporary self-signed certificate is created; pounce serve starts with TLS; HTTPS over HTTP/1.1 and over HTTP/2 (ALPN h2) serve the app; the built-in health endpoint reports ok; plain HTTP to the TLS port is not served; logs are JSON lines with startup, request, and shutdown events; --workers 2 on free-threaded Python selects thread (sync) workers; SIGTERM lets an in-flight request finish, refuses new connections, and exits 0; servers stop and release ports; the fixture directory is cleaned up; operator suites pass (config, TLS, health, logging, drain, signals).

Evidence: .verify-artifacts/operator/<run-id>/.

## Advisory critique rubric (report only, not a gate)

- **Config errors:** do invalid settings name the field and the expected type?
- **Shutdown visibility:** do logs show draining, the drain result, and the stop?
- **Health semantics:** is the health endpoint clearly readiness rather than liveness?

See [../features/operator.md](../features/operator.md).
