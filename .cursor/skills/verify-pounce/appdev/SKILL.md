---
name: verify-pounce-appdev
description: Verify Pounce from the app developer persona - running an ASGI app with pounce serve, routing, request bodies, static file mounts, and --reload.
---

# Verify Pounce - App Developer Persona

An app developer runs an ASGI app with `pounce serve --app`, relies on routing and request bodies, serves static files from a mount, and uses `--reload` while developing.

## Deterministic check (pass/fail gate)

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py appdev --run-id <run-id>
~~~

Checks: pounce serve starts the app on 127.0.0.1; GET / returns the app response; a routed path reaches the app; a POST body is delivered; an unknown route returns the app 404; a static mount serves a file with its content type and serves the index file; the app runs with the GIL off; servers stop and release their ports; --reload picks up a changed source file without a restart and logs "Reloading..."; the fixture directory is cleaned up; app-developer suites pass (static, reload, hot reload, server).

Evidence: .verify-artifacts/appdev/<run-id>/.

## Advisory critique rubric (report only, not a gate)

- **Startup output:** does the startup log say where the app is served and which worker model was chosen?
- **Reload feedback:** does reload say which file changed and report import errors clearly?
- **Static setup:** is configuring static mounts in pounce.toml easy to discover?

See [../features/appdev.md](../features/appdev.md).
