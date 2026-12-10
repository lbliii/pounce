<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# net
Owns `src/pounce/net/` TCP, UDS, UDP/H3 listeners, and TLS contexts.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | none | HTTP/3 requires a certificate and key and is rejected on a Unix socket. | — |

## Guardrails

- Close partial sockets and remove the UDS file when bind or shutdown fails.
- ALPN offers h2 only when that extra imports, then http/1.1.
