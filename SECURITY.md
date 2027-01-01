# Security Policy

This file records a short threat model for contributors and coding agents, based on observed behavior and the existing tests. It does not change any security contract.

## Reporting a vulnerability

Do not open a public GitHub issue for a suspected vulnerability. Contact the maintainers privately through the repository owner, and allow time for a fix before public disclosure. TODO(lawrence): confirm the preferred private reporting channel for Pounce.

## Threat model for contributors and agent autonomy boundaries

### Assets

- Availability of the server and its workers.
- Files outside configured static mounts.
- Integrity of request framing between Pounce and proxies or apps.
- Release artifacts published to PyPI as bengal-pounce.

### Trust boundaries and attacker capabilities

- **Untrusted clients.** Clients control request lines, headers, and bodies. Every worker parses the request head with `pounce.protocols.h1_parse`. Duplicate Content-Length, duplicate Host, missing HTTP/1.1 Host, CL+TE, non-digit Content-Length, obs-fold, colon-less header lines, and CTL in field values are rejected with 400; header blocks over max_header_size and header counts over max_headers are rejected; bodies over max_request_size are rejected with 413; stalled partial headers are closed after header_timeout; stalled partial bodies get 408 POUNCE_TIMEOUT_REQUEST_BODY.
- **Request smuggling.** Sync and async workers reject Content-Length plus Transfer-Encoding with POUNCE_PARSE_SMUGGLING_CL_TE and reject more than max_headers with POUNCE_PARSE_TOO_MANY_HEADERS.
- **Static files.** Traversal attempts (../, encoded dots, encoded slashes, backslash) and a symlink to a file outside the mount returned 404 on both worker models.
- **TLS.** TLS uses the tls extra; certificate and trust changes are security-relevant.
- **Supply chain.** Releases publish from GitHub releases. Treat dependency and workflow changes as security-relevant.

### What coding agents may do freely

- Read repository files; run the test suite and make verify-personas.
- Start local servers bound to 127.0.0.1 on ports 8775, 8776, or 8786, and stop only those servers.
- Create isolated worktrees and branches, and commit locally.

### What requires explicit owner approval

- Pushing to main, force-pushing, merging, tagging, publishing to PyPI, or changing repository or ruleset settings.
- Changing parsing, limits, timeouts, static file rules, TLS trust, or a public security contract.
- Binding servers to non-loopback addresses, using port 8140, or stopping processes the agent did not start.
- Sending external messages, issues, or PRs, including vulnerability reports.
