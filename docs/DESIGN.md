# Pounce Design Principles

Pounce is an ASGI server with a CLI, so "design" means request parsing, responses, configuration, worker models, lifecycle, and error reporting. Grounded in README.md, docs/architecture-guide.md, and observed behavior on e6eca95.

## Request handling

- Every HTTP/1.1 worker parses request heads with `pounce.protocols.h1_parse`. h11 still frames request bodies and serializes responses.
- `workers=1` runs one async worker; multiple workers on free-threaded Python run sync workers in threads (README.md).
- Rejections carry an `x-pounce-error-code` header such as POUNCE_PARSE_H11_REJECTED, POUNCE_LIMIT_REQUEST_TOO_LARGE, or POUNCE_TIMEOUT_REQUEST_BODY (observed on e6eca95).

## Configuration

- Settings come from CLI flags, pounce.toml, or [tool.pounce] in pyproject.toml; `pounce config schema` lists them.
- Static mounts map URL prefixes to directories; static_follow_symlinks defaults to false.

## Lifecycle

- SIGTERM starts draining: in-flight requests finish, new connections are refused, and the server stops. A second signal forces an immediate exit (observed on e6eca95).

## Verification requirement

Run the persona checks in .cursor/skills/verify-pounce/SKILL.md for changes to serving, parsing, limits, timeouts, static files, reload, TLS, lifecycle, or worker modes.

## Open design questions

- TODO(lawrence): Confirm whether x-pounce-error-code values are a stable contract for operators and proxies.
- TODO(lawrence): Confirm the intended exit code of pounce serve after a graceful SIGTERM in each worker mode.
