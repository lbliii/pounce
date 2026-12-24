# Security reviewer

A security reviewer checks that hostile or malformed requests are rejected or handled safely, and that static mounts cannot expose files outside them.

## Sub-features

- Request smuggling: Content-Length plus Transfer-Encoding, duplicate Content-Length, duplicate Host.
- Header size and header count limits.
- Body size limits (413).
- Slowloris (header_timeout) and slow bodies (request_timeout, 408).
- Static path traversal and symlink escapes.

## How to get to it (user POV)

1. Deploy Pounce behind or instead of a proxy.
2. Configure limits and timeouts in pounce.toml or with CLI flags.
3. Review responses and x-pounce-error-code headers for rejected requests.

## Driving it with persona_checks.py

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py security
~~~

## Gotchas

- The async worker accepts 151 headers although the default max_headers is 100; the sync parser rejects them with POUNCE_PARSE_TOO_MANY_HEADERS.
- The async worker frames CL+TE as chunked (documented in tests/unit/test_security.py); the sync parser rejects it with POUNCE_PARSE_SMUGGLING_CL_TE.
- static_follow_symlinks defaults to false, so symlinks out of a mount return 404.
