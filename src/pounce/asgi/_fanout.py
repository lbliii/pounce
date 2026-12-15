"""Experimental, explicit HTTP/1 SSE buffer sharing on one event loop.

No subscriber registry. Each authorized ASGI send supplies its own writer,
protocol and original bytes. Only immutable data and framing are reused.
"""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import h11

from pounce.protocols import H1Protocol

if TYPE_CHECKING:
    from pounce.asgi.bridge import SendState

_active: ContextVar[SSEFanout | None] = ContextVar("pounce_sse_fanout", default=None)
MAX_BODY = 65536
MAX_WRITERS = 128


type _Frame = tuple[h11.Data, bytes, bytes, bytes]
type _Framer = Callable[[H1Protocol], Callable[[_Frame], bytes]]


def _frame(body: bytes) -> _Frame:
    if type(body) is not bytes or not body.startswith(b"data:") or len(body) > MAX_BODY:
        raise ValueError("Publish an immutable SSE data frame of at most 64 KiB.")
    head = f"{len(body):x}\r\n".encode("ascii")
    return h11.Data(data=body), head, b"\r\n", head + body + b"\r\n"


@dataclass(slots=True, eq=False)
class WriteSlot:
    """One per response. Only the owning loop touches it, never another sender."""

    writer: asyncio.StreamWriter
    state: SendState
    protocol: H1Protocol
    task: asyncio.Task[Any] | None = None
    cancellations: int = 0
    wire: bytes = b""
    error: BaseException | None = None
    accepted: bool = False
    encoder: Callable[[_Frame], bytes] | None = None


class SSEFanout:
    """Own one bounded last-chunk cache and an optional one-turn write queue.

    Construct once per loop and audience. The caller scopes participation
    explicitly around its ASGI app. No writer is kept after its batch.
    """

    def __init__(self, *, batch: bool = False, framer: _Framer | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        self.batch = batch
        self._framer = framer
        self._last: _Frame | None = None
        self._pending: list[WriteSlot] = []
        self._scheduled: asyncio.Handle | None = None

    @contextmanager
    def bind(self) -> Iterator[None]:
        """Bind only to the current ASGI context, never to other requests."""
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("This SSEFanout belongs to another event loop. Create one per loop.")
        with _active.set(self):
            yield

    @staticmethod
    def current() -> SSEFanout | None:
        group = _active.get()
        if group is not None and asyncio.get_running_loop() is group._loop:
            return group
        return None

    def _wire(self, protocol: H1Protocol, body: bytes) -> bytes:
        # Data is frozen. Each h11 machine still validates its own transition
        # and produces its own framing (including non-chunked HTTP/1.0).
        last = self._last
        event = last[0] if last is not None and last[0].data is body else h11.Data(data=body)
        parts = protocol.send_data_parts(event)
        if len(parts) != 3 or parts[1] is not body:
            return b"".join(parts)
        head, _, tail = parts
        if last is not None and last[0] is event and last[1] == head and last[2] == tail:
            return last[3]
        wire = b"".join(parts)
        self._last = event, head, tail, wire
        return wire

    def submit(self, slot: WriteSlot, body: bytes, task: asyncio.Task[Any] | None) -> None:
        """Write inline or queue this response's slot before the sender yields."""
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError("Write shared SSE bytes on their owning loop.")
        if self._framer is None:
            raw = self._wire(slot.protocol, body)
        else:
            # Each response proves its own framing, even on a cache hit.
            if slot.encoder is None:
                slot.encoder = self._framer(slot.protocol)
            frame = self._last
            if frame is None or frame[0].data is not body:
                frame = self._last = _frame(body)
            raw = slot.encoder(frame)
        if task is None:
            slot.writer.write(raw)
            slot.accepted = True
            return

        slot.task = task
        slot.wire = raw
        slot.accepted = False
        self._pending.append(slot)
        if self._scheduled is None:
            self._scheduled = self._loop.call_soon(self._flush, context=Context())
        elif len(self._pending) >= MAX_WRITERS:
            self._scheduled.cancel()
            Context().run(self._flush)

    def discard(self, slot: WriteSlot) -> None:
        """Detach an interrupted sender that resumed before the flush."""
        self._pending.remove(slot)
        slot.task = None
        slot.wire = b""

    def _flush(self) -> None:
        pending, self._pending = self._pending, []
        self._scheduled = None
        for slot in pending:
            try:
                task = slot.task
                if task is None or task.cancelling() > slot.cancellations:
                    continue
                if slot.state.client_disconnected or slot.writer.is_closing():
                    continue
                slot.writer.write(slot.wire)
                slot.accepted = True
            except (Exception, asyncio.CancelledError) as exc:
                slot.error = exc
            finally:
                slot.wire = b""
                slot.task = None
