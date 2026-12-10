<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# examples
Owns `examples/` runnable apps and labeled prototypes.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P1 | none | HTTP/3 examples stay labeled optional-limited prototypes. | — |

## Guardrails

- Import smoke covers selected examples in tests/integration/test_examples.py, not every README command.
- Examples bind a local address and name any optional extra they need.
