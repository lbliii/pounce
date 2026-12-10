<!-- generated from .stewards/manifest.toml — edit the manifest, not this file -->

# pyinstaller
Owns `src/pounce/_pyinstaller/` hook discovery for frozen bundles.

## Invariants

| Sev | Backing | Invariant | Proof |
| --- | --- | --- | --- |
| P1 | none | The pyinstaller40 hook-dirs entry point stays pounce._pyinstaller:get_hook_dirs. | — |

## Guardrails

- PyInstaller loads hook-pounce.py by path; do not import that file as a module.
- The hook collects pounce data files and bengal-pounce metadata.
