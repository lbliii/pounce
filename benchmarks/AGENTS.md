<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# benchmarks
Owns `benchmarks/` workloads, runners, and the artifact schema.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | none | A public number needs an artifact matching benchmarks/artifact-schema.json, or a snapshot caveat. | — |

## Guardrails

- run_benchmark.py --output is runner JSON until it includes the artifact schema fields.
- Hot-path edits need before/after evidence or an explicit no-impact note.
