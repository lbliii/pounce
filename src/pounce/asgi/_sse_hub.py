"""Opt-in broadcast of immutable SSE data across one process's async workers."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar, copy_context
from threading import Lock

from pounce.asgi._fanout import MAX_BODY, SSEFanout, WriteSlot, _Frame, _frame, _Framer

type _Publication = tuple[tuple[bytes, ...], _Frame]


_reader: ContextVar[Subscription | None] = ContextVar("pounce_sse_reader", default=None)


class _Channel:
    """Only the owner loop mutates delivery state. Hub lock protects scheduled and users."""

    def __init__(self, hub: SSEHub, sequence: int) -> None:
        self.hub = hub
        self.group = SSEFanout()
        self.sequence = sequence
        self.frames: tuple[_Frame, ...] = ()
        self.pulse = asyncio.Event()
        self.scheduled = False
        self.users = 0
        self.sinks: set[_Sink] = set()
        self.targets: tuple[_Sink, ...] = ()
        self.batch: tuple[int, bytes, int] | None = None

    def wake(self) -> None:
        previous = self.sequence
        with self.hub._lock:
            self.scheduled = False
            if not self.users:
                return
            self.frames = tuple(self.hub._frames)
            self.sequence = self.hub._sequence
            publication = self.hub._latest
        if len(self.sinks) < self.users:
            pulse, self.pulse = self.pulse, asyncio.Event()
            pulse.set()
        # Group only the already available suffix. Never wait to fill a batch.
        count = self.sequence - previous
        if publication is not None and len(publication[0]) == count and self.sinks:
            # The complete live audience sees one immutable publication. A
            # late join or a reader catching up still uses its own cursor.
            self.group._last = publication[1]
            if not self.targets:
                self.targets = tuple(self.sinks)
            for sink in self.targets:
                sink.push(publication, previous)
            return
        if self.hub._framer is not None and 1 < count <= min(8, len(self.frames)):
            frames = self.frames[-count:]
            if sum(len(f[3]) for f in frames) <= MAX_BODY:
                self.batch = (
                    previous,
                    b"".join(f[3] for f in frames),
                    sum(len(f[0].data) for f in frames),
                )
        try:
            for sink in tuple(self.sinks):
                sink.push()
        finally:
            self.batch = None


class _Sink:
    """One parked sender. Only exceptional paths and completion wake its task."""

    def __init__(
        self, reader: Subscription, slot: WriteSlot, authorize: Callable[[bytes], bool], limit: int
    ) -> None:
        self.reader = reader
        self.slot = slot
        self.authorize = authorize
        self.limit = limit
        self.context = copy_context()
        factory = reader._channel.hub._framer
        self.framer = factory(slot.protocol) if factory is not None else None
        self.ready: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

    def push(self, publication: _Publication | None = None, start: int = 0) -> None:
        if self.ready.done():
            return  # Already cancelled, draining or finishing.
        try:
            if (
                publication is not None
                and self.reader._sequence == start
                and self.framer is not None
            ):
                self.context.run(self._send_publication, publication, self.framer)
            else:
                self.context.run(self._deliver)
        except (Exception, asyncio.CancelledError) as exc:
            if not self.ready.done():
                # Futures cannot transport StopIteration from a sync policy.
                if isinstance(exc, StopIteration):
                    exc = RuntimeError("SSE delivery raised StopIteration.")
                self.ready.set_exception(exc)

    def _send_publication(
        self, publication: _Publication, framer: Callable[[_Frame], bytes]
    ) -> None:
        bodies, frame = publication
        reader, slot = self.reader, self.slot
        writer = slot.writer
        if reader._closed or slot.state.client_disconnected or writer.is_closing():
            self.ready.set_result(False)
            return
        start = reader._sequence
        for body in bodies:
            reader._sequence += 1
            allowed = self.authorize(body)
            if self.ready.done():
                return
            if slot.state.client_disconnected or writer.is_closing():
                self.ready.set_result(False)
                return
            if allowed is not True:
                if asyncio.iscoroutine(allowed):
                    allowed.close()
                # Never give this socket the combined buffer on partial access.
                approved = reader._sequence - start - 1
                if approved:
                    prefix = b"".join(bodies[:approved])
                    writer.write(framer(_frame(prefix)))
                    slot.state.bytes_sent += len(prefix)
                self.ready.set_result(False)
                return
        writer.write(framer(frame))
        slot.state.bytes_sent += len(frame[0].data)
        transport = writer.transport
        if transport is not None and transport.get_write_buffer_size() > self.limit:
            self.ready.set_result(True)

    def _deliver(self) -> None:
        reader, slot = self.reader, self.slot
        channel, writer = reader._channel, slot.writer
        while reader._sequence < channel.sequence:
            if reader._closed or slot.state.client_disconnected or writer.is_closing():
                self.ready.set_result(False)
                return
            frame = reader._next_frame()
            body = frame[0].data
            allowed = self.authorize(body)
            if self.ready.done():
                return
            if slot.state.client_disconnected or writer.is_closing():
                self.ready.set_result(False)
                return
            if allowed is not True:
                if asyncio.iscoroutine(allowed):
                    allowed.close()
                self.ready.set_result(False)
                return
            if self.framer is None:
                writer.write(channel.group._wire(slot.protocol, body))
                slot.state.bytes_sent += len(body)
            else:
                raw = self.framer(frame)
                batch = channel.batch
                if batch and reader._sequence == batch[0] + 1 and raw is frame[3]:
                    self._write_batch(batch, self.framer)
                    if self.ready.done():
                        return
                else:
                    writer.write(raw)
                    slot.state.bytes_sent += len(body)
            transport = writer.transport
            if transport is not None and transport.get_write_buffer_size() > self.limit:
                self.ready.set_result(True)
                return

    def _write_batch(
        self, batch: tuple[int, bytes, int], framer: Callable[[_Frame], bytes]
    ) -> None:
        """The first frame is authorized and its encoder matched the shared chunk."""
        start, wire, size = batch
        reader, slot = self.reader, self.slot
        channel = reader._channel
        while reader._sequence < channel.sequence:
            frame = reader._next_frame()
            allowed = self.authorize(frame[0].data)
            if self.ready.done() or slot.state.client_disconnected or slot.writer.is_closing():
                if not self.ready.done():
                    self.ready.set_result(False)
                return
            if allowed is not True:
                if asyncio.iscoroutine(allowed):
                    allowed.close()
                # Only the authorized prefix, never the denied frame or suffix.
                prefix = channel.frames[
                    -(channel.sequence - start) : reader._sequence - 1 - channel.sequence
                ]
                slot.writer.write(b"".join(f[3] for f in prefix))
                slot.state.bytes_sent += sum(len(f[0].data) for f in prefix)
                self.ready.set_result(False)
                return
            if framer(frame) is not frame[3]:
                raise RuntimeError("SSE framing changed during a chunked response.")
        slot.writer.write(wire)
        slot.state.bytes_sent += size


class Subscription:
    """Single consumer. Losing the bounded history invalidates only this cursor."""

    def __init__(self, channel: _Channel, sequence: int) -> None:
        self._channel = channel
        self._sequence = sequence
        self._closed = False
        self._waiting = False
        self._sink: _Sink | None = None

    @staticmethod
    def current() -> Subscription | None:
        return _reader.get()

    def __aiter__(self) -> Subscription:
        return self

    def _check_consumer(self) -> None:
        if asyncio.get_running_loop() is not self._channel.group._loop:
            raise RuntimeError("Read each SSE subscription on its owning event loop.")
        if self._waiting:
            raise RuntimeError("Only one consumer can wait on an SSE subscription.")

    async def _forward(
        self,
        slot: WriteSlot,
        authorize: Callable[[bytes], bool],
        limit: int,
        timeout: float,
        drain: Callable[[asyncio.StreamWriter, float], Awaitable[None]],
    ) -> None:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            await asyncio.sleep(0)
        self._check_consumer()
        if self._closed:
            raise RuntimeError("Cannot forward a closed SSE subscription.")
        sink = self._sink = _Sink(self, slot, authorize, limit)
        self._waiting = True
        self._channel.sinks.add(sink)
        self._channel.targets = ()
        try:
            while not self._closed:
                sink.push()  # Catch up after registration or a slow write.
                if not await sink.ready:
                    return
                await drain(slot.writer, timeout)
                sink.ready = asyncio.get_running_loop().create_future()
        finally:
            self._channel.sinks.remove(sink)
            self._channel.targets = ()
            self._sink = None
            self._waiting = False

    async def __anext__(self) -> bytes:
        self._check_consumer()
        channel = self._channel
        while not self._closed and self._sequence >= channel.sequence:
            self._waiting = True
            try:
                await channel.pulse.wait()
            finally:
                self._waiting = False
        if self._closed:
            raise StopAsyncIteration
        return self._next_frame()[0].data

    def _next_frame(self) -> _Frame:
        channel = self._channel
        behind = channel.sequence - self._sequence
        if behind > len(channel.frames):
            self._closed = True
            raise OverflowError(
                "SSE reader exceeded the retained history. Reconnect for a snapshot."
            )
        frame = channel.frames[-behind]
        self._sequence += 1
        # The regular iterator and direct paths use this as a framing hint.
        channel.group._last = frame
        return frame


class SSEHub:
    """Own one bounded history per output policy across worker threads.

    The lock orders publishers, subscriptions and snapshots. No transport,
    application callbacks or network I/O run under it. Only the immutable
    frame is shared. Create a separate hub for each authorization domain.
    """

    def __init__(self, *, history: int = 8, framer: _Framer | None = None) -> None:
        # Trusted server configuration only. Each forwarding call gets a
        # fresh encoder scoped to that response, never one from an ASGI message.
        self._framer = framer
        if history < 1:
            raise ValueError("An SSE hub must retain at least one frame.")
        self._lock = Lock()
        self._channels: dict[asyncio.AbstractEventLoop, _Channel] = {}
        self._latest: _Publication | None = None
        self._frames: deque[_Frame] = deque(maxlen=history)
        self._sequence = 0

    @contextmanager
    def subscribe(self) -> Iterator[Subscription]:
        """Bind the response before ASGI response start. No history replay on join."""
        loop = asyncio.get_running_loop()
        with self._lock:
            channel = self._channels.get(loop)
            if channel is None:
                channel = self._channels[loop] = _Channel(self, self._sequence)
            channel.users += 1
            reader = Subscription(channel, self._sequence)
        try:
            with channel.group.bind(), _reader.set(reader):
                yield reader
        finally:
            reader._closed = True
            if reader._sink is not None:
                if not reader._sink.ready.done():
                    reader._sink.ready.set_result(False)
            elif reader._waiting:
                pulse, channel.pulse = channel.pulse, asyncio.Event()
                pulse.set()
            with self._lock:
                channel.users -= 1
                if not channel.users:
                    self._channels.pop(loop, None)
                    channel.frames = ()
                    channel.group._last = None
                if not self._channels:
                    self._frames.clear()
                    self._latest = None

    def publish(self, body: bytes) -> None:
        """Publish once from any thread, coalescing outstanding loop notifications."""
        self._publish((_frame(body),), None)

    def publish_many(self, bodies: tuple[bytes, ...]) -> None:
        """Publish a bounded group as one unit, retaining individual history entries."""
        if type(bodies) is not tuple or not 1 <= len(bodies) <= 8:
            raise ValueError("Publish a tuple of one to eight SSE events.")
        if self._frames.maxlen is not None and len(bodies) > self._frames.maxlen:
            raise ValueError("The SSE publication must fit the hub history.")
        frames = tuple(_frame(body) for body in bodies)
        if sum(map(len, bodies)) > MAX_BODY:
            raise ValueError("The combined SSE publication exceeds the 64 KiB limit.")
        combined = frames[0] if len(bodies) == 1 else _frame(b"".join(bodies))
        self._publish(frames, (bodies, combined))

    def _publish(self, frames: tuple[_Frame, ...], latest: _Publication | None) -> None:
        with self._lock:
            if not self._channels:
                return
            self._sequence += len(frames)
            self._frames.extend(frames)
            self._latest = latest
            for loop, channel in tuple(self._channels.items()):
                if loop.is_closed():
                    del self._channels[loop]
                    continue
                if channel.scheduled:
                    continue
                try:
                    loop.call_soon_threadsafe(channel.wake, context=Context())
                except RuntimeError:
                    if not loop.is_closed():
                        raise
                    del self._channels[loop]
                else:
                    channel.scheduled = True
            if not self._channels:
                self._frames.clear()
                self._latest = None
