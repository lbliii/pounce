# Pounce Benchmarks

Throughput, memory, and streaming stress tests for pounce.

[December 15 comparison tables](RESULTS.md) · [Test conditions](#benchmark-results) ·
[HTTP startup and partial response writes](../docs/design/streaming-findings.md)

## Quick Start

### SSE broadcast comparison

Run from the checkout with an isolated Python 3.14t environment. Install
`benchmarks/comparison-requirements.txt` there. The comparison uses this
checkout's Pounce and requires uvloop for the client.

```sh
PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_fanout \
    --output .benchmarks/sse-comparison --rounds 8 --steps 40
```

A separate driver process checks numbered HTTP/1.1 SSE frames from a
single ASGI worker. All servers run the same loop-local feed. The Pounce
batch case binds its private fanout group at response start. All other
configurations run without the binding. Access logs and compression are
off. Granian uses one runtime thread and a backpressure limit of 4,096 so
the trigger request can enter alongside 1,024 streams.

The driver limits concurrent handshakes to 16. It grows a pool of live
TCP connections and waits for every complete frame before triggering
the next broadcast. A missing, duplicate or malformed frame fails the trial.
The output directory contains server logs and a checkpointed
`results.json`. Check `complete` before analyzing. Use a fresh directory
per comparison. The default eight configurations rotate through all
positions in eight rounds. Payload order reverses each round.

`first_ms` and `last_ms` run from the HTTP trigger to the first and last
verified event at the client. `cpu_ms` is the serving process CPU time
between triggers, including native serving threads. The client and server
share the host. These are synthetic local snapshots of established-stream
delivery. They cannot establish maximum sustained throughput, connection
capacity, or behavior under slow readers.

### Multicore SSE fanout

Use the same environment as the broadcast comparison above.

```sh
PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_multicore \
    --workers 1 2 4 --viewers 16 128 512 1024 --steps 30 --rounds 4 \
    --output .benchmarks/sse-multicore
```

The client discovers one persistent control connection per actual worker.
Ordinary configurations receive concurrent HTTP triggers, one per worker.
The private Pounce hub receives one HTTP trigger in total and shares its
immutable event with all active worker loops. Each timed trial checks worker
identity, GIL state, subscriber distribution and frame order. Use the host
CPU and thread time deltas alongside last-reader latency. Count each worker
process once for CPU cost. Native helper threads contribute to process CPU
and are excluded from the Python event-loop thread total.

Compare `pounce-shared` (one waiting iterator per stream) with `pounce-direct`
(one loop callback writes to ready peers). Both use one trigger and the same
synchronous check per data event. For a separate diagnostic, count CPython
`PY_RESUME` events on the streaming application coroutine between timed
boundaries. Leave tracing off when comparing latency.

```sh
SSE_TRACE=1 PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_multicore \
    --workers 1 4 --viewers 16 128 512 1024 --servers pounce-direct pounce-shared \
    --rounds 1 --steps 8 --sizes 112 --output .benchmarks/sse-wakeups
```

To compare the previous direct path with opt-in `pounce-chunks`, distribute
the clients across four uvloop threads. Each thread verifies every numbered
event. The last timestamp is taken after the entire burst has reached every
reader. A burst of four means four separate SSE events per trigger. Ordinary
ASGI servers receive one body send per event. The Pounce hubs receive one
publish per event. Compare per-trigger latency and CPU at the same burst size.

```sh
PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_multicore \
    --loops 4 --servers pounce-direct granian-uvloop pounce-chunks uvicorn-native hypercorn-uvloop \
    --workers 1 2 4 --viewers 16 128 512 1024 --rounds 4 --steps 20 \
    --bursts 1 4 --sizes 112 1024 --output .benchmarks/sse-chunks
```

The private `pounce-grouped` configuration uses one `publish_many` per
trigger. Use it alongside `pounce-chunks` to compare work per publication at
a fixed worker count. The client validates the same SSE events regardless
of HTTP chunk boundaries.

```sh
PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_multicore \
    --loops 4 --servers pounce-chunks granian-uvloop pounce-grouped uvicorn-native hypercorn-uvloop \
    --workers 1 2 4 --viewers 16 128 512 1024 --rounds 4 --steps 20 \
    --bursts 1 4 --sizes 112 1024 --output .benchmarks/sse-scaling
```

For a separate diagnostic, measure publication and each worker callback
with the monotonic clock and thread CPU clock. Pause the client loops for
20 ms after the trigger response on alternating requests. Each loop still
checks every byte after release. Pair the callbacks with trigger timestamps
and compare server completion with active and paused clients. Do not pool
these timings with the ordinary sweep or use paused latency to rank servers.

```sh
SSE_PHASES=1 PYTHON_GIL=0 PYTHONPATH=src python -m benchmarks.compare_multicore \
    --loops 4 --workers 2 4 --viewers 1024 --servers pounce-chunks pounce-grouped \
    --rounds 2 --steps 30 --sizes 112 --bursts 1 4 --hold --output .benchmarks/sse-phases
```

The output is a local snapshot. The client waits for all established streams
on loopback before publishing again. Subscriber connections use the real
listener with no manual balancing. Use a new directory, or add `--resume`
to continue the same configuration and source after an interruption.
Failed attempts remain in the checkpoint. See `docs/design/sse-fanout.md`
for limits on the shared path.

### Worker fairness and stream recovery

Use free-threaded CPython 3.14 with the GIL disabled. The generated
round trips vary request chunks, response boundaries and connection reuse.
The worker check parks an unused browser connection and idle readers while
other clients request pages, then verifies per-connection limits and shutdown.

```bash
PYTHON_GIL=0 uv run pytest -q tests/integration/test_worker_admission.py tests/integration/test_stream_roundtrip.py
PYTHON_GIL=0 POUNCE_SSE_CYCLES=2 uv run pytest -q -s -m benchmark benchmarks/test_sse_stress.py
```

Stream recovery runs two waves on pull requests and 120 on the nightly or
manual workflow. Each wave holds 100 streams for ten seconds on the same two
async workers alongside pipelined uploads, cancelled readers, reconnects and
short requests. Each stream must deliver ordered ticks. Before the next wave
the active slot count must reach zero and the open descriptor count must
return to baseline. The workflow saves the seed and per-wave JSON lines.
Replay a failure by setting `POUNCE_RECOVERY_SEED` to the recorded integer
and passing the same value to pytest via `--hypothesis-seed`. Set
`POUNCE_RECOVERY_LOG` to a fresh path to record first-event p99, active slots,
descriptors, peak RSS and Linux current RSS since the first wave. The RSS bound
covers the combined client and server process. The test exercises direct
async workers, so it cannot establish capacity for the sync handoff pool.

For comparisons, match the workload, interpreter, GIL mode, worker count,
driver and connection count. Record the actual server mode and optional HTTP
and event-loop implementations. A single Pounce worker uses the async path.
Use separate trials for HTTP/1.1 throughput and mixed stream recovery.

### Free-threaded scaling checks

Use a dedicated Linux host with fixed memory and CPU quotas. Pick available
CPU IDs for separate load and server processes. This example assigns two
cores to the driver and eight to each server. Run the same command in each
checkout and keep the output files separate.

```bash
PYTHON_GIL=0 uv run --python 3.14t --isolated --no-project --with . \
  --with psutil==7.2.2 --with uvicorn==0.56.0 --with h11==0.16.0 \
  taskset -c 8-9 python -m benchmarks.scaling_profile --server-cpus 0-7 \
  --servers pounce pounce-async uvicorn --workers 1 2 4 8 \
  --duration 30 --repeat 5 --rate 500 --connections 16 > scaling.jsonl
```

Omit both `taskset -c 8-9` and `--server-cpus 0-7` for a portable smoke run.
The driver rotates server order, alternates worker count order and uses a
second of warmup. Every forum page must return HTTP 200 and the expected
bytes. The first line records the build, source digest, packages and settings.
Each sample reports correct responses per wall and server CPU second, p99
from the scheduled request time, errors, drops and sampled process-tree RSS.
RSS sums can count shared pages multiple times. A separate phase measures
scheduled p99 for the complete one-event response at 100 requests per second.
Use the recovery test for first-event latency on sustained streams.

For a diagnostic repeat, add `--driver-timing`. The `driver_timing` and
`event_driver_timing` fields split the page and one-event samples into
scheduler lateness for all intended requests, client queue time before
dispatch and HTTP time for attempted requests (including failed attempts).
HTTP time includes client and network work. The first dropped schedule
records its zero-based index, the largest scheduler delay over the preceding
queue capacity plus that schedule, and the number of HTTP calls in progress
when the driver attempted to enqueue it. These observations help distinguish
a late producer from busy clients. They cannot establish server fault.
Percentiles of separate phases do not add up to the end-to-end percentile.
The extra timestamps and storage are opt-in and add measurement overhead.
The original schedule, drop counts and failure exit remain in effect.

Compare medians and ranges by worker count and mode. Discard samples with
errors, missing telemetry or worker turnover. The driver exits nonzero on
these conditions. Fixed-rate loopback data describes the chosen load only.
Use the saturation runner and a separate load host before publishing capacity
claims. The JSON lines are local diagnostics outside the release artifact schema.

### Automated Benchmark Suite (Phase 4)

The benchmark runner starts pounce, drives load with wrk or hey, and captures
structured results.

```bash
# Prerequisites
brew install wrk    # or: go install github.com/rakyll/hey@latest

# Quick benchmark (hello-world, 10s, 1 worker)
python benchmarks/run_benchmark.py

# General suite, excluding specialized fixed-rate-only workloads, 4 workers
python benchmarks/run_benchmark.py --workload all --workers 4 --duration 30

# Bengal static-site workload
python benchmarks/run_benchmark.py --workload bengal --workers 1 --duration 10

# Chirp/LB Sonic-shaped forum workload
python benchmarks/run_benchmark.py --workload chirp --workers 4 --duration 30

# Milo MCP mixed CPU/blocking tools under sustained fixed-rate load
python benchmarks/run_benchmark.py --workload mcp --workers 4 --duration 120 \
    --connections 4 --repeat 3 --rate 1000 \
    --servers pounce,uvicorn \
    --artifact-output artifacts/mcp-sustained.json

# Repeat each workload for artifact variance
python benchmarks/run_benchmark.py --workload chirp --repeat 5 --artifact-output artifacts/chirp.json

# Compare against uvicorn, Hypercorn, and Granian
python benchmarks/run_benchmark.py --servers pounce,uvicorn,hypercorn,granian --workers 4

# Sustained fixed-rate evidence with p50/p99/p999 and RSS/CPU over time
python benchmarks/run_benchmark.py --workload chirp --workers 4 --duration 120 \
    --connections 4 --repeat 3 --rate 1000 \
    --servers pounce,uvicorn,hypercorn,granian \
    --artifact-output artifacts/chirp-sustained.json

# Save structured runner output as JSON
python benchmarks/run_benchmark.py --workload all --output results.json

# Save artifact-schema-compatible metadata for PR/release evidence
python benchmarks/run_benchmark.py --workload chirp --artifact-output artifacts/chirp.json
```

### Workloads

| Workload | App | Description |
|----------|-----|-------------|
| `hello` | `benchmarks.apps.hello:app` | Minimal hello-world (measures server overhead) |
| `json` | `benchmarks.apps.json_app:app` | JSON response (pre-serialized) |
| `echo` | `benchmarks.apps.echo:app` | POST body echo (1KB payload) |
| `bengal` | `benchmarks.apps.bengal_static:app` | Bengal-shaped generated static site home page |
| `bengal_asset` | `benchmarks.apps.bengal_static:app` | Bengal-shaped generated static site CSS asset |
| `bengal_feed` | `benchmarks.apps.bengal_static:app` | Bengal-shaped generated static site XML feed |
| `bengal_post` | `benchmarks.apps.bengal_static:app` | Bengal-shaped generated static site post page |
| `chirp` | `benchmarks.apps.chirp_forum:app` | Chirp/LB Sonic-shaped multi-tenant forum thread |
| `chirp_asset` | `benchmarks.apps.chirp_forum:app` | Chirp/LB Sonic-shaped forum CSS asset |
| `chirp_events` | `benchmarks.apps.chirp_forum:app` | Chirp/LB Sonic-shaped forum SSE first event |
| `chirp_home` | `benchmarks.apps.chirp_forum:app` | Chirp/LB Sonic-shaped multi-tenant forum home |
| `mcp` | `benchmarks.apps.milo_mcp:app` | Real Milo Streamable HTTP `tools/call` requests alternating pure-Python CPU and blocking handlers |

The `mcp` workload requires Milo's public `CLI.asgi_app()` implementation.
Until [milo-cli#127](https://github.com/lbliii/milo-cli/pull/127) reaches a
release, install that branch in the benchmark environment and treat every run
as development evidence, not a public product claim. The workload requires
`--rate` because its alternating JSON bodies and routing/auth headers use the
built-in coordinated-omission-safe driver; `wrk` and `hey` are rejected rather
than silently measuring a different request.

### Runner Options

| Flag | Default | Description |
|------|---------|-------------|
| `--workload` | `hello` | Workload name or `all` |
| `--workers` | `1` | Pounce worker count |
| `--duration` | `10` | Test duration in seconds |
| `--threads` | `4` | Load generator thread count |
| `--connections` | `100` | Concurrent connections |
| `--repeat` | `1` | Repeat each workload and label each sample in the output |
| `--compare` | off | Also benchmark uvicorn |
| `--servers` | `pounce` | Comma-separated server set. Supports `pounce`, `uvicorn`, `hypercorn`, and `granian`; overrides `--compare`. |
| `--rate` | none | Use the built-in fixed-rate driver at this scheduled RPS. Includes scheduler delay to avoid coordinated omission and reports p999. |
| `--output` | none | Save structured runner output to JSON. This is not a benchmark artifact unless it contains the metadata required by `artifact-schema.json`. |
| `--artifact-output` | none | Save artifact-schema-compatible metadata for PR/release evidence. |
| `--compare-baseline` | none | Regression gate: diff this run against a committed baseline artifact and exit non-zero on regression (see below). |
| `--rps-tolerance` | `0.10` | Allowed fractional median req/s drop before the gate fails. |
| `--p99-tolerance` | `0.20` | Allowed fractional median p99 latency rise before the gate fails. |

## Benchmark Artifacts

Public numeric performance claims need a reproducible artifact or an explicit
snapshot caveat. Store benchmark artifacts as JSON that follows
`benchmarks/artifact-schema.json`.

The `run_benchmark.py --output` file is structured runner output. Treat it as a
raw input for analysis. Use `--artifact-output` when a PR or release needs
metadata shaped for `benchmarks/artifact-schema.json`.

### Authoritative pipeline vs the `pounce bench` snapshot

`benchmarks/run_benchmark.py` is the authoritative, governed pipeline: it is the
only driver that emits schema-compatible artifacts (`--artifact-output`) with a
git SHA, repeated-sample variance, raw load-tool output, and under-load process
telemetry. Cite its `--artifact-output` JSON for any public numeric claim.

The `pounce bench` CLI command is a convenience driver only. It uses an
`http.client` thread driver, prints a plain-text table explicitly labelled a
local snapshot, and does **not** emit an artifact. Use it for quick local
sanity checks, never as benchmark evidence.

Required metadata:

- command and server command
- git SHA
- workload
- Python version and GIL mode
- OS and hardware
- worker mode and worker count
- duration, connections, and load-generator threads
- load tool and version
- comparison target and version, when comparing
- sample count and grouped variance by server, workload, and worker count
- per-sample server RSS when the platform exposes it
- under-load process telemetry (`telemetry`): peak RSS summed across the
  root server and any forked worker processes, mean/peak aggregate CPU%, the
  observed worker pids, and a per-process CPU/RSS time series for each repeated
  benchmark sample; best-effort with null summaries or empty point lists when
  the platform does not expose it
- raw load-tool stdout/stderr entries per sample
- summary table

If a doc or release note uses a number without an artifact, phrase it as a local
snapshot, tuning example, or historical note. Do not promote it to a product
claim.

Earlier local snapshots:

| Artifact | Scope | Caveat |
|----------|-------|--------|
| `benchmarks/artifacts/2026-05-22/bengal-pounce-local.json` | Bengal home page, pounce-only, 5 samples, 5s each | Local macOS/free-threaded run; use as investigation input, not a release claim. |
| `benchmarks/artifacts/2026-05-22/chirp-pounce-local.json` | Chirp thread page, pounce-only, 5 samples, 5s each | Local macOS/free-threaded run; no uvicorn comparison. |
| `benchmarks/artifacts/2026-07-08/process-cpu-local.json` | Hello workload, pounce-only, 2 process-worker samples with per-process CPU/RSS series | Local macOS/GIL-enabled proof run; validates telemetry capture, not a release performance claim. |
| `benchmarks/artifacts/2026-07-08/http3-pounce-local.json` | HTTP/3 hello response over 4 persistent QUIC connections, 5 samples, 5s each | Local macOS/Python 3.14t run; protocol snapshot only, with no HTTP/2 comparison or product-level performance claim. |

## Benchmark results

[Full results and raw samples](RESULTS.md) · [Measured Pounce source](https://github.com/lbliii/pounce/tree/36e0e9288465c2664aa1c124c47f7fb609a2b6d2/src/pounce) · [Linux run](https://github.com/lbliii/pounce/actions/runs/49617153484)

Both suites measured the same Pounce code on December 15, 2026. It includes
the [HTTP startup and partial write fixes](../docs/design/streaming-findings.md).
The local runner imports the measured checkout's `src` directory. Its test
drivers and report generator ship with these results. No experimental
scheduler or stream handoff is enabled.

Read each table separately. Rates count successful responses per elapsed
second. Each latency column is the median of three per-trial percentiles.
Brackets show the lowest and highest trial values. Peak RSS sums the
resident memory of the server process tree at each sample, then takes the
peak within a trial. Shared pages can count more than once. A drop means
the driver's queue was full and the request was never sent. Latency covers
completed responses, so read it alongside the drop and error totals.

### Sustained traffic on Linux

Four persistent connections sent 1,000 scheduled requests per second to
four workers for 120 seconds per trial on GitHub-hosted Ubuntu. Each
configuration had 360,000 scheduled requests per workload. The hello app
returns a small fixed response. The forum app renders a 248-byte HTML page
in memory, including routing and escaping. Neither uses a database.
Latency starts at the intended send time, including client queue delay.
The tests measure behavior at the specified load. They do not establish
peak capacity.

The workflow installs base Uvicorn and Hypercorn on both versions of Python
and Granian on stock Python. The Python builds run in separate jobs.
The free-threaded forum trials recorded 0.448 ms median p99 for Pounce,
0.481 ms for Uvicorn and 0.590 ms for Hypercorn. All completed the schedule.
On hello, Uvicorn led p99 at 0.708 ms, ahead of Hypercorn at 0.758 ms
and Pounce at 0.777 ms. Pounce used the least memory on both workloads.

On stock Python, Uvicorn led forum p99 at 0.731 ms. Pounce ranked third
at 0.775 ms and used the least memory at 184.4 MiB. Granian led hello
p99 at 0.455 ms. No Linux trial recorded drops or errors.

The runners used CPython 3.14.4 with the GIL and 3.14.11 without it.
The installation logs in the linked run show Uvicorn 0.57.0, Hypercorn
0.18.0 and Granian 2.8.10. The archived Hypercorn version field contains
CLI usage text. The updated runner reads installed distribution metadata.

### Short comparisons on macOS

The client and server shared a busy Apple M6 running macOS 27.2.1.
Both CPython builds were 3.14.8. The short trials varied considerably.
Use these results to choose what to test on your own hardware. Isolate
the server and use a separate client machine for capacity planning.

| Profile | Configuration |
|---|---|
| `chirp-single` | One worker, 32 persistent connections. Pounce uses the async path. |
| `chirp-4` | Four workers, four persistent connections. |
| `chirp-32` | Four workers, 32 persistent connections. |
| `chirp-10k` | Four workers, 32 connections, 30,000 forum requests scheduled at 10,000/s. |
| `echo-32` | Four workers, 32 connections, 1 KiB POST echoed in the response. |
| `mixed` | Four workers, 32 open SSE streams and four connections requesting forum pages at 500/s for two seconds. |

#### Pounce across worker counts

The first three columns of results count successful forum requests per
second. The two 3.14t rows share the single async worker baseline.

| Pounce mode | 1 worker, 32 clients | 4 workers, 4 clients | 4 workers, 32 clients | 4 workers, 32 clients (req/CPU s) |
|---|---:|---:|---:|---:|
| 3.14 auto | 7,644 | 543 | 6,702 | 7,960 |
| 3.14t auto | 7,113 | 18,025 | 25,425 | 11,041 |
| 3.14t async | 7,113 | 16,954 | 13,948 | 6,278 |

At 32 connections on free-threaded Python, Pounce sync recorded the lowest
median peak RSS and ranked fourth of six configurations for throughput.
The range for accelerated Uvicorn alone was 17,752 to 81,444 requests/s.
On stock Python Pounce had the lowest median throughput and RSS.

At a target of 10,000 forum requests per second, Pounce completed
9,994 per second on free-threaded Python and 7,485 on stock Python.
Median p99 was 85.935 ms and 1,007.377 ms respectively. The client
scheduled 30,000 requests per trial and waited for the backlog to drain.
On free-threaded Python alone, Pounce's p99 ranged from 3.452 to
396.648 ms.

For a 1 KiB POST, Pounce sync served 33,112 requests/s on 3.14t. Accelerated
Uvicorn ranged from 3,196 to 124,070 requests/s on the same test. The
variation makes the short trials unsuitable for a general speed ranking.

With 32 live streams on 3.14t, Pounce sync recorded 11.483 ms first-event
p99 and 213 unsent pages out of 3,000 scheduled. Pounce async recorded
3.608 ms and 11 unsent pages. Accelerated Uvicorn recorded 2.179 ms and
zero unsent pages. The initial connection burst preceded page traffic.

#### How the local trials work

Each trial starts a fresh server, checks a response byte for byte and
warms the HTTP path for one second. Server order rotates between trials.
Uvicorn runs with asyncio and h11, then as a separate configuration with
uvloop and httptools. Multi-worker Pounce defaults to sync threads on
3.14t and async processes on stock Python. The 3.14t comparisons also
include explicitly selected async threads.

For uncapped traffic, oha 1.17.0 uses two client threads for three seconds
and drains pending requests. The 10,000/s test uses latency correction
and waits for all 30,000 attempts. Throughput includes drain time. The
runner checks aggregate response sizes and status counts. CPU efficiency
divides successes by the change in user and system CPU time across the
server process tree. Worker turnover invalidates a trial.

The mixed profile uses a Python client. It opens 32 connections together
and reads 31 ordered server-sent events per connection. The app sleeps
100 ms between writes. The first event must arrive on every stream before
page traffic starts, and each stream must span the entire page test.
The client verifies every frame and page body. First-event time includes
TCP setup and reading the complete first event. The nearest-rank p99 is
the slowest of 32 starts. Gap p99 covers 960 intervals per trial.
The page driver can queue eight requests. Scheduling delays on the client
and slow responses can both cause drops.

Seven attempts ended when Uvicorn exceeded the five-second shutdown
timeout. On 3.14t this happened twice with h11 on `chirp-32` and twice
with uvloop and httptools on `chirp-10k`. On stock Python it happened
once per Uvicorn configuration on `mixed` and once with uvloop and
httptools on `echo-32`. Each affected profile restarted for every server.
The tables include the first complete rotation of three trials per
configuration, including all drops and slow trials.

### Reproduce the comparisons

Run from the repository root with oha 1.17.0 on PATH. Install the
[benchmark dependencies](comparison-requirements.txt) separately for each
interpreter. Use the measured revision's server code and check
`sys._is_gil_enabled()` before comparing runs.

```bash
for runtime in 3.14+gil 3.14t; do
  uv venv --python "$runtime" ".venv-$runtime"
  python=".venv-$runtime/bin/python"
  uv pip install --python "$python" -e . -r benchmarks/comparison-requirements.txt
  "$python" -m benchmarks.comparison --duration 3 --repeat 3 --output benchmarks/artifacts/local
done
"$python" -m benchmarks.report benchmarks/artifacts/local/*.json.gz
```

Use `--cases chirp-32 mixed` for a subset. A nonzero exit with all artifacts
present flags recorded errors or drops. Include those results. A missing
artifact means the profile did not finish. Run that whole profile again.
For the sustained comparisons, use the defaults in the
[Linux workflow](../.github/workflows/benchmarks.yml).

Rebuild the published tables from the archived samples in an installed
Pounce environment.

```bash
python -m benchmarks.report benchmarks/artifacts/2026-12-15-main/*.json.gz > benchmarks/RESULTS.md
```

## Scheduled and Release Evidence

`.github/workflows/benchmarks.yml` runs the fixed-rate driver weekly, on manual
dispatch, and for every published GitHub release. It produces separate
schema-validated artifacts for the hello and Chirp-shaped workloads on:

- standard Python 3.14, where Pounce process workers are compared with
  uvicorn, Hypercorn, and Granian;
- Python 3.14t, where Pounce thread workers are compared with uvicorn and
  Hypercorn. Granian is omitted from this lane because it is a native
  benchmark-only comparison and does not define Pounce's free-threaded contract.

Each sample defaults to 120 seconds at a scheduled 1,000 requests/second, with
three repeated samples and four persistent connections for four workers. The
equal connection/worker count matters for Pounce's free-threaded sync mode,
where each worker owns one connection at a time; using 100 persistent
connections with four workers would measure connection admission timeouts, not
the same active request capacity. The artifact records p50, p99, p999, errors,
aggregate RSS/CPU time series, raw driver output, versions, commands, and variance.
Workflow artifacts are retained by Actions; release-triggered artifacts are
also attached directly to the GitHub release.

## Regression Gate

The runner can compare a fresh run against a committed baseline artifact and
fail when a key metric regresses. This is the gate that would have caught a
keep-alive RPS collapse before it shipped.

```bash
# 1. Record a baseline once (repeat for stable variance), commit it.
python benchmarks/run_benchmark.py --workload chirp --workers 4 --repeat 5 \
    --artifact-output benchmarks/artifacts/<date>/chirp-baseline.json

# 2. On a later run, gate against that baseline. Exits non-zero on regression.
python benchmarks/run_benchmark.py --workload chirp --workers 4 --repeat 5 \
    --artifact-output /tmp/chirp-candidate.json \
    --compare-baseline benchmarks/artifacts/<date>/chirp-baseline.json
```

For each `(server, workload, workers)` group present in both artifacts the gate
compares **median `req_per_sec`** and **median `p99_latency_ms`**:

- It fails when median req/s drops by more than `--rps-tolerance` (default 10%)
  **or** median p99 latency rises by more than `--p99-tolerance` (default 20%).
- Groups with `sample_count < 2` in either artifact are **skipped** (snapshots,
  not regression evidence) and never fail the gate.
- Candidate groups absent from the baseline are reported but do not gate.

Use a `--repeat` of at least 2 (ideally 5) so groups carry real variance; a
single-sample run is treated as a snapshot and skipped by the gate. A
`workflow_dispatch`/cron CI job (never per-PR) can run Bengal + Chirp + hello
against committed baselines on a free-threaded build.

## Profiles

Beyond steady-state throughput, four profiles capture flagship behavior as
artifact-schema JSON:

```bash
# Sustained streaming: hold N SSE streams through the real CLI, record
# per-stream time-to-first-event, inter-event latency, and RSS/CPU over time.
python benchmarks/streaming_profile.py --streams 100 --duration 15 \
    --artifact-output benchmarks/artifacts/<date>/streaming.json

# Worker-mode comparison: drive thread and subinterpreter modes through the
# SAME Supervisor machinery and emit one variance group per mode.
python benchmarks/worker_modes.py --requests 2000 --concurrency 20 --workers 4 \
    --artifact-output benchmarks/artifacts/<date>/worker-modes.json

# Reload/drain under load: drive keep-alive /fast + in-flight /slow + /stream
# through the real CLI, fire SIGHUP then SIGTERM, and record in-flight
# completion, the 503/disconnect rate, drain duration, and orphan-worker
# absence (one variance group per worker mode).
python benchmarks/drain_profile.py --worker-mode async --workers 2 \
    --artifact-output benchmarks/artifacts/<date>/drain.json

# HTTP/3: drive persistent QUIC connections through the real CLI and record
# throughput, response latency, variance, and process telemetry.
python benchmarks/h3_profile.py --connections 4 --duration 5 --repeat 5 \
    --artifact-output benchmarks/artifacts/<date>/http3-local.json
```

All four emit `artifact-schema.json`-compatible JSON, so their output feeds the
regression gate above (each worker mode is recorded as a distinct `server`). The
drain profile's per-sample `drain` block records the four drain-contract
metrics; `clean_drain` is true only when every in-flight request completed, no
new connection was silently dropped, the process exited within the timeout, and
no worker was orphaned. The cross-worker-mode drain artifact (async / sync /
subinterpreter / process) is generated on the free-threaded 3.14t CI lane — the
sync execution path only activates in thread mode there.

## Pytest Benchmarks

Run in-process benchmarks via pytest:

```bash
uv run pytest benchmarks/ -m benchmark -v -s
```

### What the pytest suite tests

| Test | File | What it validates |
|------|------|-------------------|
| Single-worker throughput | `test_throughput.py` | Baseline req/s with one worker |
| Multi-worker throughput | `test_throughput.py` | Multiple workers handle concurrent load |
| Thread worker memory | `test_memory.py` | RSS with 4 thread workers (shared interpreter) |
| Process worker memory | `test_memory.py` | RSS with 4 process workers (forked) |
| Thread vs process comparison | `test_memory.py` | Thread mode doesn't blow up RSS |
| SSE stress test | `test_sse_stress.py` | 100 concurrent streams with ordered ticks through 10s and bounded peak RSS growth |
| Chirp compatibility | `test_chirp_compat.py` | Chirp App serves via pounce Worker (skips if chirp not installed) |

## Manual Benchmarks (wrk / hey)

For ad-hoc testing without the runner:

```bash
# Start pounce
pounce benchmarks.apps.hello:app --workers 0 --no-access-log --no-compression

# In another terminal
wrk -t4 -c100 -d10s http://127.0.0.1:8000/
```

### Comparison Benchmarks

#### Single worker

```bash
# Pounce (1 worker)
pounce benchmarks.apps.hello:app --workers 1 --no-access-log --no-compression

# Uvicorn (1 worker)
uvicorn benchmarks.apps.hello:app --host 127.0.0.1 --port 8001 --no-access-log
```

#### Multi-worker

```bash
# Pounce (4 workers, threads on nogil)
pounce benchmarks.apps.hello:app --workers 4 --no-access-log --no-compression

# Uvicorn (4 workers, processes)
uvicorn benchmarks.apps.hello:app --host 127.0.0.1 --port 8001 --workers 4 --no-access-log
```

## Performance Targets (Phase 4)

| Metric | Target |
|--------|--------|
| Single-worker req/s | > 15,000 |
| 4-worker req/s (nogil) | > 50,000 |
| p99 latency at 10k req/s | < 5ms |
| Memory (1 worker) | < 20MB RSS |
| Memory (4 workers, threads) | < 30MB RSS |

## Profiling

### Hot-path flame graph

```bash
# Start pounce under load, then attach py-spy
pounce benchmarks.apps.hello:app --workers 1 --no-access-log --no-compression &
PID=$!
wrk -t4 -c100 -d30s http://127.0.0.1:8000/ &
py-spy record -o flame.svg --pid $PID --duration 20
kill $PID
```

### Memory profiling

```bash
python benchmarks/profile_memory.py --workers 4 --duration 30
```

## Full-stack page delivery

Run this from the checkout on Python 3.14t with the GIL disabled.

```sh
PYTHON_GIL=0 uv run --python 3.14t --isolated --no-project --with . \
  --with bengal-chirp==0.14.0 --with plume-pages==0.1.0 --with kida-templates==0.15.0 \
  python -m benchmarks.stack_profile --workers 2 --pages 100 --repeat 5 \
  --artifact-output stack.json
```

Each sample opens one new HTTP/1.1 connection per page in a concurrent burst.
The Suspense route waits 25 ms for simulated data. The client checks that the
pending shell precedes the final fragment. The Plume route renders a typed list.
Both run through Chirp and Kida. Timings include TCP setup and exclude server
startup and a warm-up request. First body measures received HTTP body bytes,
not browser paint. Burst throughput is not a sustained request rate.

CI and release builds require complete, correct responses, clean process exit
and a valid versioned artifact. To check speed on the same runner, keep a
baseline artifact and add `--compare-baseline stack.json` with a different output
path. Compare the same Python build and machine under similar load. The runner
rejects mismatched settings and single samples, then applies the existing
median throughput and p99 tolerances to both routes. Hardware-sensitive timing
is not a publishing gate on shared CI hosts.
