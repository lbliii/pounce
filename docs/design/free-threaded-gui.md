# Free-threaded GUI host

Proof for running Pounce inside a desktop process. This is the supported
model, not a new server mode. The public summary is
`site/content/docs/deployment/embedding.md`.

## Supported model

- The supported model is one async worker: `workers=1` and `worker_mode="async"`.
- `Server.run()` runs on a background thread. On this path the single-worker
  loop is that thread.
- The GUI event loop stays on the process main thread.

The harness is `tests/integration/test_free_threaded_gui.py`. It starts the
worker through `_start_embedded`. When issue #332 adds `pounce.embedded`,
that one assignment is the switch. Call sites keep using the context manager
(`host`, `port`, `url`, `stop`). This proof does not add that API, and it
does not report a later GIL re-enable. That guard is part of #332.

`Server.run()` still prints its banner. `POUNCE_APP_NAME`,
`POUNCE_APP_TAGLINE`, `POUNCE_APP_VERSION`, and `POUNCE_SIGNAGE` are unchanged.

## What this proof does not claim

- Multi-worker thread mode beside a GUI loop.
- Process workers beside a GUI loop.
- Subinterpreter workers beside a GUI loop.
- A quiet startup that skips the `Server.run()` banner.

## Signals

`Server.run()` installs SIGINT and SIGTERM handlers only on the main thread.
A GUI host keeps that thread, so those handlers are not installed and the
host owns process signals. The second-signal `os._exit(1)` path runs only
after those handlers were installed.

## GIL

On a free-threaded build the harness asserts `sys._is_gil_enabled() is False`
on each timer tick and around the requests. Other builds skip that assertion.
The per-PR proof is the `test` job in `.github/workflows/ci.yml`: Python
3.14t on Linux (`ubuntu-latest`) and macOS (`macos-latest`, Apple silicon).
The nightly soak job fails if the macOS runner is not arm64.

## Traffic

Beside the main-thread timer loop the harness runs:

- 32 concurrent GETs (small, htmx-style, 64 KiB, and a finished SSE body),
  then two keep-alive GETs on one connection;
- a stop while an SSE handler is still waiting on the client;
- a streaming POST whose body arrives after the headers;
- a 303 redirect on a POST, followed by the next request on that keep-alive
  connection.

The streaming POST and the 303 follow-up are the desktop shapes from issues
#331 and #330. The repairs are in open PR #335 and are not on main. When a
sub-check still fails, the harness marks that sub-check expected-fail and
names open PR #335. A tree that already contains the repair passes the same
sub-check. A GIL failure is not part of that expected-fail.

The soak keeps 8 in-flight GETs for the whole window. Each client reuses one
keep-alive connection so a long run does not depend on ephemeral ports.

## Soak bounds

Samples are current resident set size (not peak `ru_maxrss`), tracemalloc's
current traced size, live threads, and open file descriptors.

The soak discards 3 warm-up iterations, then records resident set size at the
end of warm-up and after each of 10 measured iterations. The resident-memory
slope is the median of those successive deltas, one delta per measured
iteration (later sample minus earlier sample). An even number of deltas uses
the integer mean of the two central values. Traced memory is the current
tracemalloc size at the end of warm-up and again after the last measured
iteration.

| Resource | Bound |
| --- | --- |
| Live threads after the client pool closes, and again after stop | growth of 0 from the matching idle sample |
| Open file descriptors at those same points | at most 8 above the matching idle or pre-start count |
| Median resident-memory slope across measured iterations | at most 1 MiB per iteration |
| Traced memory from the end of warm-up to the end of traffic | at most 4 MiB |

Each iteration is 1 second by default so the soak fits the normal suite
timeout. Set `POUNCE_GUI_SOAK_SECONDS` to the total traffic duration to run
longer. That duration is split evenly across the warm-up and measured
iterations, and the same median slope check applies. Pass a pytest
`--timeout` above that duration. `.github/workflows/free-threaded-gui-soak.yml`
runs the same test for 600 seconds on Linux and macOS arm64 with Python 3.14t.

These ceilings are regression bounds for this harness. They are not a
capacity or throughput claim.
