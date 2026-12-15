"""One worker-local ASGI feed, optionally linked via a single process-wide hub."""

import asyncio
import json
import os
import sys
import sysconfig
import threading
from time import perf_counter_ns, process_time_ns, thread_time_ns

from benchmarks.apps.fanout import READY, Feed, frame

if os.environ.get("SSE_SHARED") == "1":
    from pounce._response_frame import ChunkedSSE
    from pounce.asgi._sse_hub import SSEHub

    HUB = SSEHub(framer=ChunkedSSE if os.environ.get("SSE_CHUNKS") == "1" else None)
else:
    HUB = None

LOCAL = threading.local()
END = b"data: finish\n\n"


GROUPED = os.environ.get("SSE_GROUPED") == "1"
DIRECT = os.environ.get("SSE_DIRECT") == "1"


def allowed(data):
    return data is not END


PHASES = os.environ.get("SSE_PHASES") == "1"


class Worker(Feed):
    def __init__(self):
        super().__init__()
        self.timeline = []

    group = None
    resumes = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await super().__call__(scope, receive, send)
        await receive()
        path = scope["path"]
        if path == "/live":
            if HUB is None:
                await self.live(send)
            else:
                await self.shared(send, HUB)
            return
        reply = b"ok"
        if path == "/worker":
            loop = type(asyncio.get_running_loop())
            last = self.group._last if self.group is not None else None
            reply = json.dumps(
                {
                    "pid": os.getpid(),
                    "thread": threading.get_native_id(),
                    "loop": f"{loop.__module__}.{loop.__name__}",
                    "python": sys.version,
                    "gil": sys._is_gil_enabled(),
                    "free_threaded": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
                    "shared": HUB is not None,
                    "active": self.active,
                    "body": id(last[0].data) if last else None,
                    "wire": id(last[3]) if last else None,
                    "resumes": self.resumes,
                    "phases": self.timeline,
                    "direct": DIRECT,
                    "grouped": GROUPED,
                    "chunks": HUB is not None and HUB._framer is not None,
                    "cpu": process_time_ns(),
                    "thread_cpu": thread_time_ns(),
                }
            ).encode()
            self.timeline.clear()
        elif path in ("/tick", "/finish"):
            if path == "/finish":
                body = END if HUB else b""
            else:
                raw_size, _, raw_count = scope["query_string"].partition(b",")
                size, count = int(raw_size), int(raw_count or b"1")
                if not 1 <= count <= 8:
                    raise ValueError("Unsupported burst size")
                if count == 1:
                    body = frame(self.seq + 1, size)
                else:
                    body = tuple(frame(self.seq + i + 1, size) for i in range(count))
                self.seq += count
            if PHASES:
                started = perf_counter_ns()
            if HUB is None:
                self.publish(body)
            elif GROUPED:
                HUB.publish_many(body if isinstance(body, tuple) else (body,))
            elif isinstance(body, tuple):
                for event in body:
                    HUB.publish(event)
            else:
                HUB.publish(body)
            if PHASES:
                self.timeline.append(("publish", started, perf_counter_ns()))
        else:
            raise ValueError(f"Unexpected benchmark path {path}")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(reply)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": reply})

    async def shared(self, send, hub):
        with hub.subscribe() as reader:
            self.group = reader._channel.group
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"text/event-stream"),
                        (b"cache-control", b"no-cache"),
                    ],
                }
            )
            self.active += 1
            try:
                await send({"type": "http.response.body", "body": READY, "more_body": True})
                if DIRECT:
                    await send(
                        {
                            "type": "pounce.sse.forward",
                            "subscription": reader,
                            "authorize": allowed,
                        }
                    )
                else:
                    async for data in reader:
                        if not allowed(data):
                            break
                        await send({"type": "http.response.body", "body": data, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
            finally:
                self.active -= 1


async def app(scope, receive, send):
    if not hasattr(LOCAL, "feed"):
        LOCAL.feed = Worker()
    await LOCAL.feed(scope, receive, send)


if HUB is not None and os.environ.get("SSE_TRACE") == "1":
    # Diagnostic runs only. Count actual resumptions of the ASGI stream,
    # excluding establishment, warmup and finalization via /worker deltas.
    def count_resume(code, offset):
        LOCAL.feed.resumes += 1

    monitor = sys.monitoring
    tool = monitor.PROFILER_ID
    monitor.use_tool_id(tool, "SSE wakeups")
    monitor.register_callback(tool, monitor.events.PY_RESUME, count_resume)
    monitor.set_local_events(tool, Worker.shared.__code__, monitor.events.PY_RESUME)


if HUB is not None and PHASES:
    from unittest.mock import patch

    from pounce.asgi._sse_hub import _Channel

    original_wake = _Channel.wake

    def timed_wake(channel):
        start = perf_counter_ns()
        cpu = thread_time_ns()
        original_wake(channel)
        end = perf_counter_ns()
        LOCAL.feed.timeline.append(("wake", start, end, thread_time_ns() - cpu, channel.sequence))

    patch.object(_Channel, "wake", timed_wake).start()
