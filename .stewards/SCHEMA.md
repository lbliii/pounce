# Shared steward generator (kida lineage); candidate for a shared package.

# Steward manifest schema

`.stewards/manifest.toml` is the source of truth. `project.py` renders slim
`AGENTS.md` maps. `verify.py --coverage` checks the graph, proof files, src
coverage, dead command paths, the active-map byte budget, and the line caps.

The root map is commands, gotchas, and pointers. Nested maps are a scope line,
invariants, and guardrails. Pillars, search policy, and judgment prose are not
rendered.

Each `[check.<id>]` is an exact command plus a file that already contains
`proof_contains`. An invariant uses `verification = "machine"` only when that
command enforces the statement. Everything else is `verification = "none"`.
Manual invariants need `evidence_file` and `anchor`.

```bash
uv run python .stewards/project.py
uv run python .stewards/project.py --check
uv run python .stewards/verify.py --coverage
```
