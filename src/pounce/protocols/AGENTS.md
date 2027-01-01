<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# protocols
Owns `src/pounce/protocols/` plus `_fast_h1.py`, `_h2_handler.py`, `_h3_handler.py`, and `_ws_handler.py`. Request heads use `h1_parse.py`.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | none | Sans-I/O handlers return frozen events; malformed input raises ParseError with a literal POUNCE_PARSE_* code. | — |

## Guardrails

- HTTP/3 is zoomies datagram integration, not `_base.ProtocolEvent` output.
- h11 bypasses are only `_response_frame.py` and `pounce.sendfile`, with accounting tests.
