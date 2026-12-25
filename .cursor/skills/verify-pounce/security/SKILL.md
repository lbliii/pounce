---
name: verify-pounce-security
description: Verify Pounce from the security reviewer persona - request smuggling, duplicate and oversized headers, oversized bodies, slowloris and slow bodies, and path traversal in static files, on both the async worker and the sync thread workers.
---

# Verify Pounce - Security Reviewer Persona

A security reviewer sends malformed or hostile requests over raw sockets and checks that Pounce rejects or safely handles them on both worker models.

## Deterministic check (pass/fail gate)

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py security --run-id <run-id>
~~~

For the single async worker and for thread (sync) workers, with --header-timeout 2 and --request-timeout 3: the server starts; a static file is served normally; path traversal (.., encoded dots, encoded slashes, backslash) and a symlink escape do not expose files outside the mount; duplicate Content-Length and duplicate Host are rejected with 400; a header block over max_header_size is rejected; a body over max_request_size is rejected with 413; header counts over max_headers are checked (sync must reject with 400); Content-Length plus Transfer-Encoding is rejected or framed safely; a stalled partial header block is closed by header_timeout; a stalled partial body gets 408 POUNCE_TIMEOUT_REQUEST_BODY or is closed; the server still serves normal requests afterwards; servers stop and release ports; the fixture directory is cleaned up; security suites pass (security, timeouts, limits, static, protocol fuzz).

Evidence: .verify-artifacts/security/<run-id>/.

## Advisory critique rubric (report only, not a gate)

- **Consistent limits:** do both worker models enforce the same header count and smuggling rules?
- **Error responses:** do rejections carry a stable x-pounce-error-code and close the connection?
- **Defaults:** are default limits and timeouts safe for internet-facing deployments?

See [../features/security.md](../features/security.md).
