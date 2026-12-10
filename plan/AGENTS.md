<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# plan
Owns `plan/` and routes ROADMAP.md plus docs/design/*roadmap*.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P1 | none | A plan does not override a failing test, an ADR, or docs/design/core-contract.md. | — |

## Guardrails

- Roadmap work consults every scoped steward, or records which one was skipped.
- Implemented records link the shipped test or doc when one exists.
