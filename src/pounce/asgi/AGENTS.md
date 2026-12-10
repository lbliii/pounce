<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# asgi
Owns `src/pounce/asgi/` scopes, streaming send/receive, lifespan, and the WebSocket bridge.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | none | Tenant-facing host, scheme, and client stay aligned across H1, H2, H3, and WebSocket when proxy trust is on. | — |

## Guardrails

- Advertise an ASGI extension only when this runtime can execute it.
- WebSocket rejection headers need the same CR/LF guard as HTTP responses.
