<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# templates
Owns `src/pounce/templates/` and operator text from `_output.py`, `_health.py`, and `_introspect.py`.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P1 | none | Pretty, JSON, text, plain, and non-TTY modes carry the same facts when the mode can show them. | — |

## Guardrails

- Templates must render when optional fields are absent.
- /info redaction uses `_config_schema.INFO_ALLOWLIST`.
