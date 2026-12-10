<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# docs
Owns `docs/` contracts, proof ledgers, and the troubleshooting catalog.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | machine | Every emitted POUNCE_* code has a troubleshooting catalog entry. | `uv run pytest tests/unit/test_troubleshooting_catalog.py -q` |

## Guardrails

- docs/design/*roadmap* is historical unless core-contract.md and the proof ledger agree.
- Public wording cannot outrun public-claims.json or protocol-proof-ledger.json.
