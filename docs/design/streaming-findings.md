# HTTP startup and partial response writes

Headless HTTP/1.1 servers now load optional features on demand. Sync
workers close a connection after a failed partial write to avoid replaying
bytes. The accept distributor, worker model and stream handoff are unchanged.

## What changed

- **Response integrity.** A short `sendmsg` can succeed on the header
  or part of the body. If the subsequent write failed, the outer fallback
  could send a second status line after that prefix. A plain `sendall`
  can also fail after sending an unknown number of bytes. Only a failure
  of the initial `sendmsg` before it reports progress can use the full
  fallback. Timeouts and later failures close the connection. The
  [regression tests](../../tests/unit/test_sync_worker.py) cover short
  headers and bodies, sockets without `sendmsg`, and timeouts.
- **Headless HTTP/1.1.** The lifecycle store dispatches synchronously
  and schedules no background effects. Its explicit executor size avoids
  loading Kida for automatic sizing. This does not set the server worker
  count. HTTP/2 and WebSocket handlers load when their exports are read.
  [Fresh-interpreter tests](../../tests/unit/test_package_exports.py)
  check discovery, import identity and pretty output after JSON logging.
  Applications already using these modules can expect smaller savings.

## Isolated comparison with main

Local snapshot, December 15, 2026. The baseline was Pounce main at
`88dbc17721469d7ae76ff3e71e528ed568e6d86a`. Only the write fallback,
protocol exports and lifecycle store differed in the candidate runtime.
These engineering diagnostics are outside the release artifact schema.
They do not change published rankings.

[Startup observations and probe](streaming-findings/startup.json.gz).
Ten alternating pairs per interpreter on macOS arm64 with CPython
3.14.8, Milo 0.5.1 and Kida 0.15.0. Each fresh interpreter imports the
CLI and server, configures JSON logging and dispatches READY. The probe
uses macOS process high-water RSS in bytes. It opens no listener.
The ranges did not overlap on either interpreter. The startup file
includes the exact Python probe in its `command` field. Run it in a
fresh process for each observation with each version installed in turn.

| Python | Main peak MiB, median [range] | Candidate peak MiB, median [range] |
|---|---:|---:|
| Standard | 44.85 [44.38–45.06] | 39.80 [39.33–39.97] |
| Free-threaded | 49.69 [49.66–49.78] | 43.23 [43.06–43.45] |

[Paired load samples, raw driver output and source hashes](streaming-findings/paired.json.gz).
Four alternating pairs of fresh servers per row on the same busy Mac,
GIL disabled, four workers and a one-second HTTP warmup. Forum and
1 KiB echo used oha 1.17.0 with 32 connections for three seconds.
Mixed used 32 SSE clients and four page connections offering 500 pages/s
for two seconds. Each stream delivered 31 ordered events. First events
arrive before the page phase. RSS here is sampled process-tree peak,
which differs from the startup probe. Each entry shows main → candidate
medians. The last column counts pairs with lower candidate memory.

| Workload | Peak MiB | Requests/s | Requests/server CPU s | HTTP p99 ms | Lower RSS |
|---|---:|---:|---:|---:|---:|
| Forum | 63.55 → 46.61 | 19,627 → 20,068 | 10,503 → 10,551 | 6.94 → 7.48 | 4/4 |
| Echo | 62.94 → 52.94 | 14,223 → 22,015 | 11,537 → 11,599 | 15.58 → 6.39 | 3/4 |
| Mixed | 62.45 → 49.03 | 486 → 500 | 3,654 → 3,456 | 23.51 → 9.11 | 4/4 |

**The repeatable benefit was lower memory.** Forum and echo CPU efficiency
changed by less than 1%. Wall rates varied widely. Forum page p99 rose.
Mixed first-event p99 went from 10.49 to 9.03 ms but split the pairs
evenly. The client missed 179 of 4,000 page slots on main and two on
the candidate. All sent requests passed validation. Mixed efficiency
includes the CPU spent on streams even when page slots went unsent.
These runs cannot establish a latency or throughput improvement.

## Where to resume

**Paused on December 15, 2026.** Keep the current accept distributor and
shared async pool. Use the [published comparison](../../benchmarks/RESULTS.md)
as the reference for what shipped. The local scheduling prototypes used a
different worker and a busy shared host. Their results guide experiments
only.

### First priority if work resumes

Find out where the slowest new connection waits. In the experimental
worker that kept each socket, much of the delay occurred before a worker
picked up the connection or after its first write. The trace could not
tell whether the worker was busy or waiting for CPU time.

1. Compare current main with the experimental worker that takes a queued
   socket and keeps it for its lifetime. Use a dedicated Linux server,
   a separate load generator and fixed CPU and memory budgets. Alternate
   the order for at least five paired trials.
2. Measure the first burst before any HTTP request, the first burst after
   HTTP warmup and repeated bursts on the same server. Run each with
   fresh and reused client threads. The [mixed test](../../benchmarks/mixed.py)
   opens streams before page traffic starts. Add a separate case that
   opens streams while pages and updates are already flowing.
3. On the server, time accept, queue pickup and first write. Record worker
   CPU time and event-loop delay alongside elapsed time. On the client,
   time connection start through the first complete event. Keep the two
   clocks separate. With 32 clients, first-event p99 is the slowest start.

### Independent application experiment

For public live views, render each update once per audience, wake each
subscribed event loop once and let viewers pull from a bounded history
using independent cursors. Local trials reduced CPU work for identical
views. The application knows which viewers may see identical bytes.
Keep personalized output separate and make missed history explicit on
reconnect.

Compare per-viewer and shared rendering on unchanged servers. Give every
server the same application optimization. Include one viewer, many viewers,
distinct permissions, slow readers and reconnects. Check the bytes and
sequence for every viewer. Measure correct deliveries per CPU second and
time to the last viewer.

### What would justify a server change

Worker-delivered first events, permanent socket ownership with direct
nonblocking callbacks, direct listener acceptance and taking several
connections per wakeup all had trade-offs. One promising first-event
result reversed in the wider comparison. Revisit these designs only
when a trace identifies the wait they would remove.

Require a repeatable improvement in client first-event p99 on fresh and
active servers. Preserve warm forum and upload throughput, CPU efficiency,
memory use, page p99 and event spacing. Count unsent page requests,
disconnects and delivery errors. Reject any change that leaks content,
replays bytes or silently loses ordered events. Rerun the
[full comparison](../../benchmarks/README.md#benchmark-results) before
changing defaults or updating public scores.
