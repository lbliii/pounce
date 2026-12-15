"""One loop-local ASGI feed for the subprocess SSE comparison."""

import asyncio
import json
import os
import sys
import sysconfig
from contextlib import nullcontext
from time import process_time_ns

READY = b": ready\n\n"


def frame(sequence: int, size: int) -> bytes:
    return b"data: %08d" % sequence + b"x" * (size - 16) + b"\n\n"


class Feed:
    def __init__(self):
        self.pulse = asyncio.Event()
        self.active = 0
        self.seq = 0
        self.body: bytes | tuple[bytes, ...] = b""
        self.cpu = []
        self.group = None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            return
        await receive()
        path = scope["path"]
        if path == "/live":
            await self.live(send)
            return
        reply = b"ok"
        if path == "/tick":
            self.cpu.append(process_time_ns())
            self.seq += 1
            self.publish(frame(self.seq, int(scope["query_string"])))
        elif path == "/finish":
            self.publish(b"")
        elif path == "/stats":
            loop = type(asyncio.get_running_loop())
            reply = json.dumps(
                {
                    "pid": os.getpid(),
                    "python": sys.version,
                    "gil": sys._is_gil_enabled(),
                    "free_threaded": bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
                    "loop": f"{loop.__module__}.{loop.__name__}",
                    "subscribers": self.active,
                    "seq": self.seq,
                    "cpu_ns": self.cpu,
                    "batch": self.group is not None,
                }
            ).encode()
            self.cpu = []
        else:
            raise ValueError(f"Unexpected path in the local fanout benchmark: {path}")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(reply)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": reply})

    def publish(self, body):
        # The driver waits for every complete frame before triggering the next.
        previous, self.pulse = self.pulse, asyncio.Event()
        self.body = body
        previous.set()

    async def live(self, send):
        if os.environ.get("POUNCE_BENCH_BATCH") == "1" and self.group is None:
            from pounce.asgi._fanout import SSEFanout

            self.group = SSEFanout(batch=True)
        with self.group.bind() if self.group is not None else nullcontext():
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
        pulse = self.pulse
        self.active += 1
        try:
            await send({"type": "http.response.body", "body": READY, "more_body": True})
            while True:
                await pulse.wait()
                pulse = self.pulse
                body = self.body
                if isinstance(body, tuple):
                    for event in body:
                        await send({"type": "http.response.body", "body": event, "more_body": True})
                    continue
                await send({"type": "http.response.body", "body": body, "more_body": bool(body)})
                if not body:
                    return
        finally:
            self.active -= 1


app = Feed()
