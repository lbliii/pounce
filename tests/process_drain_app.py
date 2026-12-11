"""Process-mode drain probe app for the SIGTERM drain contract (#316).

- ``pounce.worker.*`` lifecycle scopes are appended to ``$PROCESS_DRAIN_LOG``
  as ``<scope-type>:<drain_reason> <pid>`` so the test can count them per
  worker process.
- ``GET /sse`` streams for about 1.5s; the first event carries the serving pid.
- Everything else returns 200 ``ok``.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any


def _record(event: str) -> None:
    with open(os.environ["PROCESS_DRAIN_LOG"], "a", encoding="utf-8") as fh:
        fh.write(f"{event} {os.getpid()}\n")


async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    kind = scope["type"]
    if kind == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if kind.startswith("pounce.worker."):
        _record(f"{kind}:{scope.get('reason', '')}")
        return
    if kind != "http":
        return
    if scope["path"] == "/sse":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        first = f"data: pid={os.getpid()}\n\n".encode("ascii")
        await send({"type": "http.response.body", "body": first, "more_body": True})
        for _ in range(15):
            await asyncio.sleep(0.1)
            await send({"type": "http.response.body", "body": b"data: x\n\n", "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        return
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", b"2")],
        }
    )
    await send({"type": "http.response.body", "body": b"ok"})
