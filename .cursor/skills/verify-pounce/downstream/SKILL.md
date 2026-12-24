---
name: verify-pounce-downstream
description: Verify Pounce from the downstream consumer persona - Chirp and Furatena served through this Pounce checkout in temporary worktrees, plus concurrent requests with the GIL off on async and thread workers.
---

# Verify Pounce - Downstream Consumer Persona

Chirp uses Pounce for local development (origin/main depends on bengal-pounce>=0.9.3) and Furatena serves docs through Pounce (origin/main depends on bengal-pounce>=0.11.2,<0.12), checked 2026-12-24.

## Deterministic check (pass/fail gate)

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py downstream --chirp /Users/lbeezr/Developer/chirp --furatena /Users/lbeezr/Developer/furatena --run-id <run-id>
~~~

1. Chirp: create a detached temporary worktree of Chirp upstream/main (lbliii/chirp), run uv sync --group dev --python 3.14t, install this Pounce checkout editable with --no-deps, confirm the import path and GIL off, serve examples/standalone/hello with pounce serve, and check routes, path params, JSON, a custom status, and 404.
2. Furatena: same setup from origin/main, run `fura serve --host 127.0.0.1 --port <port>`, and check /, /docs/, /docs/get-started/ return 200 HTML and an unknown path returns 404.
3. Concurrency: 16 client threads send 800 requests to the single async worker and to 4 thread (sync) workers with the GIL off; all must succeed with correct bodies and report gil false.
4. Stop servers, remove temporary worktrees, and assert they are gone.

Without --chirp or --furatena, that downstream check is skipped and the report notes the skip.

Evidence: .verify-artifacts/downstream/<run-id>/.

## Advisory critique rubric (report only, not a gate)

- **Upgrade clarity:** does the changelog explain behavior changes for Chirp and Furatena maintainers?
- **Dev server behavior:** do reload and shutdown behave as Chirp and Furatena dev servers expect?
- **Pin ranges:** does the change require downstream projects to move their bengal-pounce pin?

See [../features/downstream.md](../features/downstream.md).
