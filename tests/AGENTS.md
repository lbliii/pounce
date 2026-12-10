<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# tests
Owns `tests/` unit, integration, framework, fuzz, and fixture proof.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P1 | none | Default pytest deselects benchmark, and issue-closing tests use @pytest.mark.issue. | — |

## Guardrails

- Framework claims need a real server test, not a mocked bridge call alone.
- Do not weaken an assertion that encodes a public contract.
