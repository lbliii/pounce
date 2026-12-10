<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# Pounce

## Commands

- `make preflight` — ruff, format, import boundaries, internal-import ratchet, ty, silent exceptions, and raise messages.
- `make test` — `uv run python -m pytest -q --tb=short`.
- `uv run python .stewards/project.py --check` — generated maps match this manifest.
- `uv run python .stewards/verify.py --coverage` — src coverage, dead commands, byte budget, line caps.

## Gotchas

- Runtime dependencies are only h11 and milo-cli. h2, ws, tls, and h3 stay extras.
- Import owner is the second dotted segment. `pounce._x` and `pounce.protocols` are different owners; crossings stay in `scripts/internal_import_baseline.json`.
- Sync worker and `_fast_h1.py` are latency-critical. Benchmark parser, framing, and sync-worker edits.
- No silent except, new type: ignore, or new S110. Every PounceError raise needs a literal POUNCE_* code.
- Stop before changing public CLI, ServerConfig, worker lifecycle, TLS trust, or proxy host/scheme rules.
- Nested maps carry the local invariant. Machine checks behind `make preflight` are in `.stewards/manifest.toml`.

## Maps

| Steward | Map |
| --- | --- |
| asgi | `src/pounce/asgi/AGENTS.md` |
| benchmarks | `benchmarks/AGENTS.md` |
| docs | `docs/AGENTS.md` |
| examples | `examples/AGENTS.md` |
| github | `.github/AGENTS.md` |
| net | `src/pounce/net/AGENTS.md` |
| plan | `plan/AGENTS.md` |
| protocols | `src/pounce/protocols/AGENTS.md` |
| pyinstaller | `src/pounce/_pyinstaller/AGENTS.md` |
| root | `AGENTS.md` |
| runtime | `src/pounce/AGENTS.md` |
| site | `site/AGENTS.md` |
| templates | `src/pounce/templates/AGENTS.md` |
| tests | `tests/AGENTS.md` |

Review only: `.stewards/PROTOCOL.md`. Edit `.stewards/manifest.toml`, then `uv run python .stewards/project.py`.
