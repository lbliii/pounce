# HTTP/1 SSE transport experiment

Private async-worker experiment for streams that send the same immutable SSE frame to many clients. Disabled unless an application opts in. No server setting, response header or client input enables it.

## Use

Create one `SSEFanout` on the worker's running event loop for a group of viewers with a common output policy. Keep it with the application object that owns the feed. Release it when the feed closes. Set `batch=False` for immediate writes with buffer reuse, or `batch=True` to gather ready writes for one loop turn.

```python
from pounce.asgi._fanout import SSEFanout


def wrap_feed(app, *, batch=False):
    # Call on the serving loop, once per feed. Mount only on its SSE route.
    group = SSEFanout(batch=batch)

    async def feed(scope, receive, send):
        with group.bind():
            await app(scope, receive, send)

    return feed
```

Keep authorizing each recipient in the application before each send. The binding is captured at response start. It never selects recipients or delivers data to a connection that did not submit its own body. Use a separate group for each loop and policy. Await each send in order. A queued send waits for its own write, and an overlapping send during this wait raises a runtime error.

## What can be shared

For a streaming 200 GET with MIME type `text/event-stream`, no fixed length or content encoding, and no active compressor, the async h11 bridge accepts immutable `bytes` starting with `data:` up to 64 KiB. Pending response heads, final frames and other messages use the ordinary path. Headers, keep-alive cycles and EndOfMessage stay private to each connection.

The group prepares one frozen `h11.Data` event for an identical immutable body and reuses it on consecutive hits. By default each participant runs its own h11 passthrough serializer and consumes the returned parts directly. No connection borrows another connection's state machine. Only an identical body object with equal prefix and suffix can hit the one-entry cache of joined bytes. Other framing goes through its own join. Interleaved events can evict the previous entry. The group retains the last cacheable body and its chunk until replacement or group disposal. The cached body can contain application data, so scope the group accordingly.

To integrate with Chirp's private Burrow direct streams, import `ChunkedSSE` from `pounce._response_frame` and pass `SSEFanout(framer=ChunkedSSE).bind` as the `transport` argument to `watch.share_rows`. Create it once on the serving loop. Each response verifies its first eligible HTTP chunk independently. Matching HTTP/1.1 connections can then skip repeated serialization while h11 remains in SEND_BODY. Nonmatching connections keep using h11. Chirp binds only during response start and continues to check asynchronous permissions per viewer. Reserve the hub below for feeds with synchronous policy and identical updates.

Batching schedules one callback with an empty context for up to 128 ready writes. A full batch flushes immediately. The queue is detached before writing. Each response owns one reusable write slot. When the slot is still queued, the existing ASGI sender yields via `asyncio.sleep(0)` behind the callback and checks its own result on resumption. The sender that fills the batch can complete inline. A cancelled task, a closing writer or a disconnected peer cannot cancel the batch. Pending task cancellations get a checkpoint before enqueueing. The flush also checks for new cancellation requests after enqueueing. A cancellation after a transport accepts bytes cannot retract them. An exception returns only to the affected sender. Drains and write timeouts run back in individual connection tasks, outside the flush. Keep the normal transport limits and timeouts.

Each writer still receives one call per event. This saves repeated construction of the joined HTTP chunk and groups the write calls. Queued senders still resume individually. The batch allocates no per-event completion futures or per-recipient queue records. The normal body path also waits until a sequencing error before formatting the diagnostic request method and path. It does not merge sockets, eliminate TCP bytes, guarantee kernel zero-copy or report client receipt. No changes to sync, HTTP/2 or HTTP/3 workers.

## Reproduce locally

Run `python -m pytest tests/unit/test_sse_fanout.py tests/integration/test_sse_transport.py` in Pounce. The integration case stops reading one TCP stream while a sibling receives events during backpressure and after timeout.

Use the companion Burrow worktree in Chirp with its browser test dependencies and Chromium installed. Point `PYTHONPATH` to this checkout and use a free-threaded CPython 3.14 environment. Run once per row type.

```sh
PYTHONPATH="$POUNCE/src" PYTHON_GIL=0 python -m benchmarks.burrow_transport --output plain.json
PYTHONPATH="$POUNCE/src" PYTHON_GIL=0 python -m benchmarks.burrow_transport --rich --output rich.json
```

The benchmark compares ordinary Pounce, immediate reuse batched reuse and verified framing on the same direct Chirp path. Inspect both the time to the last browser mutation and worker thread CPU between edits. The time between first and last write alone leaves out queueing before the first write and sender resumptions after the last. Results apply to this synthetic loopback workload only.

## Compare iterations

To compare two revisions, run both commands above with `--modes batch --steps 30 --repeats 1` and select each source tree with `PYTHONPATH`. Give each run its own output. Alternate the order and verify the source fingerprints, body digests, GIL state and connection counts before pooling.

For a separate control without Chirp, run from the current Pounce root with its development environment. Select the old or new server package independently of the benchmark driver.

```sh
PYTHONPATH="$POUNCE/src" PYTHON_GIL=0 python -m benchmarks.fanout_profile --output control.json
```

This measures simple keep-alive GET throughput plus synthetic SSE broadcasts to 16, 128 and 512 readers. The first 16 connections can handshake concurrently. Each completed handshake frees a place until all streams are ready. One trigger releases all readers, and the client verifies each full chunk before the next trigger. Use `--reverse` to switch the order of ordinary and batched SSE. The driver and async server use separate threads on the same host. Treat the results as local snapshots. Neither profile measures competing servers, remote network latency or cross-worker fanout.

## One publication across async thread workers

The private `SSEHub` experiment uses free-threaded Pounce with `--worker-mode async`.
Construct one hub in the shared application for each audience and rendering policy.
It cannot cross process or subinterpreter boundaries. The application still authenticates
and authorizes clients. Recheck access before sending each event and end a revoked
subscription. This example assumes that the application has authorized the initial request.

```python
from pounce.asgi._sse_hub import SSEHub

feed = SSEHub(history=8)


async def events(send, still_authorized):
    with feed.subscribe() as updates:
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/event-stream")],
        })
        await send({"type": "http.response.body", "body": b": ready\n\n", "more_body": True})
        try:
            async for body in updates:
                if not await still_authorized():
                    break
                await send({"type": "http.response.body", "body": body, "more_body": True})
        except OverflowError:
            # This application asks the client to fetch a fresh snapshot.
            if await still_authorized():
                await send({"type": "http.response.body", "body": b"event: reset\ndata: stale\n\n"})
                return
        await send({"type": "http.response.body", "body": b""})


# Publish a complete, already encoded SSE data message from any thread.
feed.publish(b"data: updated\n\n")
```

Each publication appends one immutable frame to a bounded history. A lock orders
publications and joins. Each participating event loop has at most one queued wakeup.
Only that loop wakes its tasks, accesses its transports and handles timeouts. No
connection waits for another connection to drain. The body, frozen h11 Data event
and candidate HTTP chunk can share identity across threads. The per-connection
h11 serializer must still return matching parts before the bridge reuses the chunk.
Each reader starts at the live edge and has an independent cursor. Falling behind the
history invalidates that reader. This is live delivery with bounded buffering and no
durable replay. Use an application snapshot for recovery. Frame size is capped at 64 KiB.
Coalescing applies to wakeups only. The write batching experiment stays off.

## Direct delivery on a hub

An application using the private async HTTP/1 hub can explicitly delegate
identical writes after the initial SSE greeting. Inside the same subscription
as response start, replace the iterator in the example above with this call.
Keep the existing overflow handling and final ASGI body.

```python
await send({
    "type": "pounce.sse.forward",
    "subscription": updates,
    "authorize": lambda body: membership.is_active(),
})
```

Use one hub per audience. The synchronous callback runs for every event in
a private copy of the request context on the owning loop. Only literal
`True` permits the write. Any other result consumes that event, ends
forwarding and returns control to the application. A policy exception goes
to that sender. Keep checks local, fast and nonblocking. A blocking callback
delays the entire worker. The callback runs outside the parked request task
and must not depend on task identity. Forwarded events bypass per-body ASGI
middleware. Keep the iterator for async checks, transformations, per-message
middleware, heartbeats driven by the app or unsupported servers.

Each connection retains its writer, protocol, byte count, cursor and one
waiting future. The loop dispatches available frames directly to eligible
writers without scheduling a task per write. Each slow sender resumes for its
own timed drain, then catches up from the bounded history or raises overflow.
Cancellation or disconnect stops delivery for that connection. Already
accepted bytes cannot be withdrawn. Per-peer serialization, socket writes
and network traffic still scale with audience size. There is no automatic
fallback for a mismatched subscription or ineligible response.

Run `python -m pytest tests/unit/test_sse_hub.py tests/integration/test_sse_hub.py`
to exercise mixed iterators and direct listeners, revocation, cancellation,
backpressure, overflow and a stalled TCP reader across worker threads.

## Verified chunk reuse and short bursts

Use this private experiment only with the direct HTTP/1 forwarding call above.
The trusted application constructs the hub once. Keep the encoder choice out of
ASGI messages, request headers and query parameters.

```python
from pounce._response_frame import ChunkedSSE
from pounce.asgi._sse_hub import SSEHub

feed = SSEHub(history=8, framer=ChunkedSSE)
```

The bridge still sends the greeting and the final body through h11. Each
forwarding call gets a new encoder. The first authorized event goes through
the connection's own h11 writer. Only an identical body object and an exact
chunk prefix and suffix qualify. Until the exclusive forwarding call
returns, subsequent nonempty data chunks have no length counter to update.
The encoder checks the connection's SEND_BODY state on each event. Other
framing, including HTTP/1.0, stays with h11. Ordinary fixed-length, encoded
and compressed responses remain ineligible. Never reuse an encoder beyond
the call that owns the response.

When two to eight events are already waiting at a loop notification and
their combined wire size is at most 64 KiB, that loop prepares one immutable
buffer containing the individual HTTP chunks. There is no timer. Only a
reader starting at the exact beginning of that batch can use the combined
write. Every event still requires the recipient's own policy check. Denial
sends at most the approved prefix and ends forwarding. An exception or
cancellation can discard an unflushed prefix. Expect snapshot recovery on
disconnect or overflow. A different worker can see a different grouping
of the same events. Slow readers resume and drain independently.

Run the SSE hub checks and `tests/unit/test_response_frame.py` for accounting,
authorization, fallback, size limits and keep-alive coverage.

## Publishing one burst across loops

For a bounded burst that is already available, the publisher can prepare
one combined HTTP chunk for all eligible loops. This private API works with
the same direct forwarding call and `ChunkedSSE` configuration above.

```python
feed.publish_many((b"data: first\n\n", b"data: second\n\n"))
```

Pass a tuple of one to eight complete immutable data events, at most 64 KiB
combined and no more events than the history holds. The hub validates the
whole group before publishing. It orders the group as a unit with respect
to joins and other publishers. It never adds a timer or waits for more data.

The hub retains individual events for ordinary iterators, lagging readers
and coalesced notifications. A loop that sees exactly one new publication
can use the publisher's combined body. The loop caches its own recipient
tuple only until membership changes. An aligned reader authorizes events
in order in its own context. Denial sends at most the allowed prefix using
fresh framing. A failing policy or cancellation can discard pending data.
The request's h11 encoder checks framing, accounts for the combined body
where required and sends the same SSE bytes with fewer HTTP chunk boundaries.
A late subscriber cannot receive an earlier publication.

Connections never move between loops. Each still owns its protocol state,
writer, backpressure, timeout, response byte count and cancellation. An
application needing a distinct drain or intervention between events can
keep publishing one at a time or use the iterator. The combined immutable
body adds up to 64 KiB plus framing alongside the bounded individual history.
