---
name: verify-pounce
description: End-to-end verification of Pounce (bengal-pounce, the free-threaded ASGI/HTTP server) across four personas - app developer, operator, security reviewer, and downstream consumer (Chirp and Furatena served through Pounce, plus concurrency with the GIL off). Use before merging changes to serving, routing, static files, reload, configuration, TLS/HTTP versions, shutdown, health, logging, limits, timeouts, request parsing, or worker modes.
---

# Verify Pounce

Project-local verification skill for Pounce, organized by persona. Each persona has two layers:

1. **Deterministic pass/fail checks:** real `pounce serve`, `pounce check`, and `pounce config` runs on 127.0.0.1, HTTP and raw-socket requests, Chirp and Furatena served through this checkout, and the repo's own pytest suites. All driven by one helper script.
2. **Advisory critique rubric:** what that persona would find confusing, slow, unsafe, or broken. Reported as commentary, never a silent merge blocker.

The personas come from the README and the CLI: app developers run an app with `pounce serve --app`, static mounts, and `--reload`; operators use `pounce check`, config files, TLS, health checks, logs, workers, and graceful shutdown; security reviewers care about request smuggling, header and body limits, slowloris, timeouts, and static path traversal; and Chirp and Furatena serve through Pounce.

The separate plugins/pounce-verify plugin is an opt-in import check and smoke test and is unrelated.

## Persona skills (nested)

- **App developer (run an app, routing, static files, reload):** [appdev/SKILL.md](appdev/SKILL.md)
- **Operator (config, TLS/HTTP versions, health, logs, workers, graceful shutdown):** [operator/SKILL.md](operator/SKILL.md)
- **Security reviewer (smuggling, header and body limits, slowloris and timeouts, static traversal):** [security/SKILL.md](security/SKILL.md)
- **Downstream consumer (Chirp and Furatena served through Pounce, concurrency with the GIL off):** [downstream/SKILL.md](downstream/SKILL.md)

Feature map index: [features/README.md](features/README.md).

## Merge bar

- **BLOCKER (holds merge):** any deterministic check fails; responses, status codes, or error codes change unexpectedly; traversal exposes files; limits or timeouts stop working; graceful shutdown drops in-flight requests; downstream (Chirp, Furatena) failures caused by the change.
- **FOLLOW-UP (do not hold merge):** advisory critique findings, and failures already present on origin/main. Compare downstream failures with the same checks run against the published bengal-pounce before blaming the branch.

## Launch

- **Environment:** Python 3.14t. In a fresh worktree run `uv sync --group dev --python 3.14t`, then `uv pip install -e '.[full,chirp]'` for TLS, HTTP/2, HTTP/3, WebSocket, and Chirp. The helper sets PYTHON_GIL=0 for every subprocess.
- **Ports:** servers bind only to 127.0.0.1 on a free port from 8775, 8776, and 8786. Never use port 8140 (Lawrence's live preview, which may itself be served by Pounce). Never kill a Pounce process you did not start; the helper stops only the PIDs it started.
- **Fixtures:** a small ASGI app, a VERSION file, and a static mount with a secret file outside it and a symlink to it are written into temporary directories created by the helper.

## Doctor

~~~sh
PYTHON_GIL=0 uv run --no-sync python -c "import sys, pounce; print(pounce.__file__, sys._is_gil_enabled())"   # this checkout's src/pounce, False
.venv/bin/pounce --version
git rev-parse --short HEAD
lsof -nP -iTCP:8775 -iTCP:8776 -iTCP:8786 -sTCP:LISTEN   # should be empty before a run
~~~

## Drive

~~~sh
make verify-personas CHIRP=/Users/lbeezr/Developer/chirp FURATENA=/Users/lbeezr/Developer/furatena
# or one persona:
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py appdev
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py operator
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py security
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py downstream --chirp <chirp checkout> --furatena <furatena checkout>
~~~

Exit code 0 means every deterministic check passed. Then apply the persona's critique rubric to the evidence.

## Evidence

- .verify-artifacts/<persona>/<run-id>/ (gitignored): report.md, report.json, server logs, and pytest logs.
- Proof standards: drive the real CLI over real sockets, capture status codes, headers, bodies, and server logs, check cleanup (process exited, port released, temporary directories removed), and keep evidence after cleanup.

## Cleanup

- The helper stops each server it started with SIGTERM to its recorded PID, waits, and checks the port is released. Temporary fixture directories and downstream worktrees are removed in finally blocks (git worktree remove --force on the temporary path only) and asserted gone. Evidence stays.
- Never kill by process name. Never modify the Chirp or Furatena checkouts.
- Do not touch draft PR #410 (branch codex/furatena-0.8.6) or the worktrees pounce-furatena-086 and pounce-main-086.

## Helpers

- scripts/verify/persona_checks.py - executable; --help lists personas and options. --run-id names the evidence directory; --out overrides it.

## Gotchas

- `workers=1` always runs the single async worker (h11), even with `--worker-mode sync`. Thread (sync) workers need `--workers 2` or more on free-threaded Python.
- The async worker and the sync thread workers enforce some limits differently: the sync parser rejects CL+TE with POUNCE_PARSE_SMUGGLING_CL_TE and more than max_headers with POUNCE_PARSE_TOO_MANY_HEADERS; the async worker accepts a request with 151 headers and frames CL+TE as chunked.
- `pounce check` exits 1 when it prints [FAIL] (observed on e6eca95).
- A second SIGTERM during drain forces an immediate exit; the helper sends only one.
- Reload watches source extensions; changing a data file the app reads does not reload it.
- `uv run pytest -q` doubles the -q in addopts and hides the summary line.

## Maintenance loop

Run /maintain-verification-skill periodically to keep the feature map aligned with new CLI flags, limits, and downstream consumers.
