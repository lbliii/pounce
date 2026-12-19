# Pounce Verify

An opt-in Stop hook and reusable skill for Claude Code and Codex. The
check starts the installed free-threaded Python and verifies that importing
Pounce keeps the GIL disabled. With a second opt-in it also serves one
bundled ASGI response on a temporary loopback port. Stock Python is still
supported by Pounce; this plugin checks the **free-threaded** profile.

## Install from a local checkout

On macOS or Linux, install the marketplace and plugin from this checkout:

- Claude Code: run `/plugin marketplace add` followed by the absolute
  checkout path, then `/plugin install pounce-verify@pounce`.
- Codex: run the commands below, then review the definition in `/hooks`
  before trusting it.

```sh
codex plugin marketplace add /absolute/path/to/pounce
codex plugin add pounce-verify@pounce
```

The hook uses system `python3` for its small runner, then looks for
`python3.14t` (or `python3` if not found) on the client's `PATH`. Put the trusted
3.14t environment with `bengal-pounce` installed first on `PATH` when launching
the client. No package manager runs automatically. If testing local edits,
install the wheel built from that checkout, or explicitly prepare a trusted
editable development environment first.

## Opt in and run

Create `.pounce-verify.json` at the project root:

```json
{"profile": "free-threaded"}
```

For the optional bundled HTTP/ASGI smoke test, use:

```json
{"profile": "free-threaded", "http_smoke": true}
```

No config means the automatic hook does nothing. It searches upward from
its working directory only as far as the nearest Git worktree; without a
Git worktree it checks the current directory. Only these config keys are
accepted. Do not enable loopback verification where listeners are prohibited.

To run manually or in CI after setting `PATH`:

```sh
python3 -I -B /absolute/path/to/pounce/plugins/pounce-verify/hooks/verify.py --root "$PWD"
```

A manual failure exits nonzero. When an agent stops, a failure requests one
correction pass; a second failure is reported without keeping the agent in
a loop. The isolated Python child ignores `PYTHONPATH` and `PYTHON_GIL`, does
not force the GIL off, and does not import any project application or
connect to any external service. The optional HTTP smoke runs one async
worker on `127.0.0.1` with an OS-assigned port. It does not establish protocol
conformance, verify production flags or dependencies, assess application
behavior, or measure performance. Use the existing ASGI tests and
[benchmark guide](../../benchmarks/README.md) for broader checks.
