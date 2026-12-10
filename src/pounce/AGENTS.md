<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# runtime
Owns `src/pounce/` public API, frozen ServerConfig, CLI, workers, and lifecycle.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | machine | Every PounceError raise uses a literal POUNCE_* code. | `uv run pytest tests/unit/test_error_codes.py -q` |

## Guardrails

- Do not mutate ServerConfig after startup or share mutable worker state without an ownership note.
- 3.14t uses thread workers, stock 3.14 uses process workers, and subinterpreter mode is explicit.
