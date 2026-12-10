# Reading this baseline

Companion to `docs/audit/graphify-baseline.md` (AST scan of `src/pounce` at `eae9d32da2c3`). `make graphify-baseline` rewrites only that file.

- `pounce.server` (fan-out 26) and `pounce.worker` (fan-out 21) are the coupling hubs. Next: hang new server or worker dependencies off `config` or `_request_pipeline` instead of another private module.
- `pounce.config` is the fan-in hub (24) and sits in a 3-cycle with `_middleware` and `asgi`. `config.py` imports `Middleware` at module scope; the middleware-to-bridge edge is already inside a function. Next: move that `Middleware` import out of module scope too.
- The 12-module cycle ties server, both workers, the H2/H3 handlers, and `_state` together. The scan counts deferred imports, so next separate import-time edges from in-function imports before splitting files.
- `_output` and `logging` import each other only inside functions. Next: pass `stderr_lock` and `is_pretty` into the renderer so the modules do not import each other.
- Worst private-reach files are `server.py` (37), `worker.py` (33), and `_cli.py` (23). Next: when one of those imports disappears, delete its row from `scripts/internal_import_baseline.json`.
