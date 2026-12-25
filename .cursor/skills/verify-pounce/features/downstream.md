# Downstream consumer

Chirp and Furatena serve through Pounce, so Pounce changes must keep their dev servers working and keep concurrent requests correct with the GIL off.

## Sub-features

- Chirp hello example served by `pounce serve`.
- Furatena docs served by `fura serve`.
- Concurrent requests from 16 client threads on async and thread workers.

## How to get to it (user POV)

1. Chirp: run a Chirp app; Chirp starts Pounce for local development.
2. Furatena: run `fura serve`.

## Driving it with persona_checks.py

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py downstream --chirp /Users/lbeezr/Developer/chirp --furatena /Users/lbeezr/Developer/furatena
~~~

## Gotchas

- The local Chirp checkout uses origin lbeezr/chirp (a fork) and upstream lbliii/chirp; the helper prefers upstream/main.
- `fura serve` takes about 20 to 25 seconds to start while it builds the catalog.
- Furatena's own checkout venv may be out of sync; the helper uses a temporary worktree instead.
