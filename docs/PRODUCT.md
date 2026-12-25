# Pounce Product Principles

What "good" means for Pounce, so contributors and coding agents share the same bar. Grounded in README.md, docs/architecture-guide.md, and the test suites.

## What Pounce is

"Pounce serves Python ASGI apps on Python 3.14+." (README.md). The PyPI package is bengal-pounce (0.11.2), "Python ASGI server for production apps, streaming responses, and free-threaded Python". It runs apps written for Uvicorn, serves static files, supports reload, TLS, HTTP/2 and HTTP/3, health checks, and graceful shutdown. Chirp uses it for local development, and Furatena serves docs through it.

## Core priorities (in order)

1. **Correct HTTP behavior.** Requests reach the app and responses, status codes, and streaming arrive as the app sent them.
2. **Safe parsing and limits.** Malformed, smuggled, oversized, or slow requests are rejected or closed without exposing files or hanging workers.
3. **Predictable operations.** Configuration checks, health, logs, worker selection, and graceful shutdown behave as documented.
4. **Free-threaded concurrency.** Concurrent requests stay correct with the GIL off, on async and thread workers.
5. **Downstream compatibility.** Chirp and Furatena keep serving through Pounce.

## Merge bar

- **BLOCKER:** any deterministic check in .cursor/skills/verify-pounce/SKILL.md fails; HTTP behavior, limit, timeout, or shutdown regressions; downstream failures caused by the change.
- **FOLLOW-UP:** advisory critique findings and issues already present on origin/main.

## Open product questions

- TODO(lawrence): Confirm whether the single async worker should enforce max_headers and reject CL+TE like the sync thread workers.
- TODO(lawrence): Confirm default limits and timeouts for internet-facing deployments.
