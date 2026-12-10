<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# github
Owns `.github/` workflows, Dependabot, changelog, and publish automation.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P0 | none | CI runs 3.14t with the GIL off and stock 3.14 for process workers. | — |

## Guardrails

- python-publish.yml keeps OIDC id-token write on the PyPI upload job only.
- Package changes keep a changelog fragment unless the PR is draft or labeled skip-changelog.
