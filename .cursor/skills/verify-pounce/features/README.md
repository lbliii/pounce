# verify-pounce feature map

Maintained verification source for Pounce, organized by persona. Each persona has a deterministic pass/fail check (scripts/verify/persona_checks.py <persona>) and an advisory critique rubric that never blocks on its own.

## Isolation and safety

- Servers bind only to 127.0.0.1 on a free port from 8775, 8776, and 8786. Never use port 8140.
- Stop only servers started by the helper, by their recorded PID. Never kill by process name.
- Store proof artifacts in .verify-artifacts/<persona>/<run-id>/ (gitignored).
- Downstream runs use detached temporary worktrees; never modify the Chirp or Furatena checkouts.
- Do not touch draft PR #410 or the worktrees pounce-furatena-086 and pounce-main-086.

## Driving conventions

- Run with PYTHON_GIL=0 so free-threading behavior is exercised.
- Drive the pounce CLI over real HTTP and raw sockets.
- Temporary fixture directories are removed by the helper.

## Proof and skip reporting

- Record persona, commit SHA, command, and artifact path with every proof.
- Report skipped or unproven surfaces explicitly, including downstream checks skipped without --chirp or --furatena.

## Feature entry contract

Each persona feature file starts with an H1 title and one-paragraph summary, followed by exactly four H2 sections: Sub-features, How to get to it (user POV), Driving it with persona_checks.py, Gotchas.

## Personas

- [App developer](./appdev.md) - run an app, routing, static files, reload.
- [Operator](./operator.md) - config, TLS/HTTP versions, health, logs, workers, graceful shutdown.
- [Security reviewer](./security.md) - smuggling, limits, slowloris and timeouts, static traversal.
- [Downstream consumer](./downstream.md) - Chirp and Furatena served through Pounce, concurrency with the GIL off.
