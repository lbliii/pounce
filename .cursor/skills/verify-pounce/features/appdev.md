# App developer

An app developer runs an ASGI app with Pounce, uses routing and request bodies, serves static files, and reloads on source changes.

## Sub-features

- `pounce serve --app module:app` on 127.0.0.1.
- Routing, POST bodies, and app 404 responses.
- Static mounts from `[static_files]` in pounce.toml, including index files and content types.
- `--reload` reimports the app after a source change.

## How to get to it (user POV)

1. Install bengal-pounce and write an ASGI app.
2. Run `pounce serve --app myapp:app`, adding `--reload` during development.
3. Configure static mounts in pounce.toml.

## Driving it with persona_checks.py

~~~sh
PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py appdev
~~~

## Gotchas

- Reload watches source extensions; changing a data file the app reads does not reload it.
- A missing static file under a mount falls through to the app, which may return its own 404.
