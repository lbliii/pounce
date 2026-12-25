"""
Worker — the heart of pounce's request handling.

Runs a single asyncio event loop that accepts connections on a socket and
processes requests through the protocol → bridge → ASGI pipeline.

Each worker is self-contained: it owns its event loop, its set of active
connections, and its per-worker metrics.  The supervisor spawns workers as
threads (nogil) or processes (GIL) — the worker does not know which.

Connection flow (HTTP/1.1):
    socket.accept() → _H1ReadOwner (sole socket reader) → H1Protocol
    → build_scope() → app(scope, receive, send) → access_log()

HTTP/2 and WebSocket connections are delegated to dedicated handler
modules (``_h2_handler`` and ``_ws_handler``) to keep this file focused
on core lifecycle and HTTP/1.1 handling.

"""

import asyncio
import contextlib
import enum
import logging
import os
import socket
import ssl
import sys
import threading
import weakref
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Protocol, cast

import h11

from pounce._concurrency import wait_first_completed
from pounce._cpu_affinity import maybe_pin_worker
from pounce._dictionary_endpoint import use_as_dictionary_headers
from pounce._drain import write_drain_response_async
from pounce._errors import ParseError, RequestTimeoutError
from pounce._h2_handler import handle_h2_connection
from pounce._headers import is_websocket_upgrade as _is_websocket_upgrade
from pounce._profile import ProfileCollector, RequestProfile
from pounce._request_pipeline import (
    log_request,
    maybe_build_builtin_response,
    negotiate_compressor,
    prepare_request,
)
from pounce._sendfile import can_use_sendfile, create_sendfile_callable
from pounce._timeouts import drain_with_timeout
from pounce._timing import ServerTiming, elapsed_ms, monotonic_ns
from pounce._types import ASGIApp, Receive, Send
from pounce._ws_handler import handle_websocket
from pounce.accept_distributor import CAPACITY_RESPONSE
from pounce.asgi import set_connection_peer
from pounce.asgi.bridge import (
    SendState,
    create_disconnect_receive,
    create_receive_with_disconnect,
    create_send,
)
from pounce.config import ServerConfig
from pounce.executor import RequestExecutor
from pounce.lifecycle import (
    ClientDisconnected,
    ConnectionCompleted,
    ConnectionOpened,
    LifecycleCollector,
    NoopCollector,
    RequestStarted,
    ResponseCompleted,
    StreamClosed,
    StreamOpened,
    next_connection_id,
)
from pounce.lifecycle import (
    monotonic_ns as lifecycle_ns,
)
from pounce.net.listener import admit_unix_peer
from pounce.protocols._base import (
    BodyReceived,
    ConnectionClosed,
    RequestReceived,
)
from pounce.protocols.h1 import H1Protocol
from pounce.transport import close_writer

_DRAIN_HOOK_TIMEOUT = 1.0

# One socket read is at most 64 KiB. The body queue holds this many events
# before Queue.put blocks, which is what stops the read owner from calling
# reader.read. Four chunks is 256 KiB of unread body waiting on the app.
# The owner may already have parsed one further read that has not been
# queued yet ("queue bound + one chunk").
_H1_BODY_QUEUE_MAXSIZE = 4
_READ_SIZE = 65536

# An early response that never reads the body can still keep the connection
# when the remainder is small (a short POST answered with 303). 64 KiB is
# enough for that and small enough that an abandoned upload cannot pin the
# worker. The cap is the unread remainder, not the whole body. A declared
# remainder above the cap, a drain that grows past it, or a drain that
# exceeds request_timeout closes the connection instead of cancelling the
# read (#330). Chunked bodies have no declared size: they are drained up to
# the same cap, and closed if they run past it.
_EARLY_RESPONSE_DRAIN_LIMIT = 64 * 1024


class _H1CyclePhase(enum.Enum):
    """Per-cycle stages for one HTTP/1.1 connection.

    A cycle ends only when the request and the response are both done.
    These stay off the public lifecycle union; transitions are logged at
    debug. RequestStarted and ResponseCompleted still mark the head and
    the response on the collector.
    """

    REQUEST_HEAD = "request_head"
    BODY_STREAMING = "body_streaming"
    BODY_DRAINED = "body_drained"
    BODY_ABANDONED = "body_abandoned"
    RESPONSE_DONE = "response_done"
    CYCLE_END = "cycle_end"


def _is_chunked(headers: Sequence[tuple[bytes, bytes]]) -> bool:
    """Return True when the request body is chunked."""
    for name, value in headers:
        if name.lower() == b"transfer-encoding" and b"chunked" in value.lower():
            return True
    return False


async def _cancel_task(task: asyncio.Task[object]) -> None:
    """Cancel a task and wait until it has left the event loop."""
    if task.done():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class _ConnectionProtocol(asyncio.StreamReaderProtocol):
    """Observe peer closure without consuming the next HTTP request."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        on_connect: Callable[[asyncio.StreamReader, asyncio.StreamWriter], None],
        peer_disconnected: asyncio.Event,
    ) -> None:
        super().__init__(reader, on_connect)
        self._peer_disconnected = peer_disconnected

    def eof_received(self) -> bool | None:
        self._peer_disconnected.set()
        return super().eof_received()

    def connection_lost(self, exc: Exception | None) -> None:
        self._peer_disconnected.set()
        super().connection_lost(exc)


def _make_asyncio_server_wakeup_idempotent(server: asyncio.Server) -> None:
    """Guard CPython's server wakeup against a late second transport detach.

    CPython 3.14 tracks transports in a ``WeakSet``.  An abandoned transport
    can disappear from that set before its destructor calls ``_detach()``, so
    ``close()`` and the delayed detach can both call ``_wakeup()``.  The first
    call sets ``_waiters`` to ``None``; the unguarded second call tries to
    iterate it.  Patch only the affected standard-library implementation, not
    third-party event-loop server objects.

    Remove this compatibility guard after python/cpython#130141 is resolved.
    """
    if type(server) is not asyncio.Server:
        return

    server_internal = cast("Any", server)
    server_ref = weakref.ref(server_internal)
    wakeup = type(server_internal)._wakeup
    wakeup_lock = threading.Lock()

    def wakeup_once() -> None:
        with wakeup_lock:
            current = server_ref()
            if current is None or current._waiters is None:
                return
            wakeup(current)

    server_internal._wakeup = wakeup_once


def _create_h1_protocol(
    *,
    max_incomplete_event_size: int | None = None,
    max_headers: int = 100,
    max_header_size: int = 65_536,
) -> H1Protocol:
    """Create an HTTP/1.1 protocol handler."""
    return H1Protocol(
        max_incomplete_event_size=max_incomplete_event_size,
        max_headers=max_headers,
        max_header_size=max_header_size,
    )


def _declared_content_length(headers: Sequence[tuple[bytes, bytes]]) -> int | None:
    """Return the declared Content-Length, if present and parseable."""
    for name, value in headers:
        if name.lower() != b"content-length":
            continue
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _request_body_expected(headers: Sequence[tuple[bytes, bytes]]) -> bool:
    """Return True when headers indicate a request body may still arrive."""
    content_length = _declared_content_length(headers)
    if content_length is not None:
        return content_length > 0

    for name, value in headers:
        if name.lower() == b"transfer-encoding" and value.strip().lower() != b"identity":
            return True
    return False


class _H1ReadOwner:
    """Sole reader of one HTTP/1.1 connection.

    Invariants, in order:

    - One reader per socket. Only this object awaits ``reader.read`` and
      only it calls ``feed`` / ``receive_data`` / ``pull_events`` for
      HTTP/1.1 requests. The ASGI app consumes a queue.
    - Never await a socket read while h11 could still return something
      other than ``need_data``. ``paused`` means finish the response,
      ``start_new_cycle()``, then ``pull_events()`` again.
    - ``pull_events()`` runs immediately after every cycle reset. A
      pipelined follow-up already in h11 must not wait on the socket.
    - A cycle ends only when the request and the response are both done.
    - An early response with an unread body ends in a drain (up to
      ``_EARLY_RESPONSE_DRAIN_LIMIT``, also bounded by ``request_timeout``)
      or a close. The drain is not a task and is not cancelled (#330).
    - A finished body never produces ``http.disconnect``. A real EOF does,
      including while the app streams a response after the body completed.
      ``peer_disconnected`` is that signal: this owner sets it when a read
      returns EOF, and ``_ConnectionProtocol`` sets it when EOF arrives
      while the owner is paused (queue full, or waiting out a response).

    Empty ``receive_data(b"")`` is EOF to h11, not a flush. This owner
    never sends it.
    """

    __slots__ = (
        "_abandon",
        "_body_bytes",
        "_body_done",
        "_chunked",
        "_client",
        "_client_str",
        "_close_reason",
        "_conn_id",
        "_content_length",
        "_disconnect",
        "_peer_disconnected",
        "_phase",
        "_proto",
        "_queue",
        "_reader",
        "_request_count",
        "_reuse",
        "_server",
        "_timed_out",
        "_worker",
        "_writer",
    )

    def __init__(
        self,
        worker: Worker,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        proto: H1Protocol,
        peer_disconnected: asyncio.Event,
        *,
        connection_id: int,
        client: tuple[str, int],
        server: tuple[str, int],
        client_str: str,
    ) -> None:
        self._worker = worker
        self._reader = reader
        self._writer = writer
        self._proto = proto
        self._peer_disconnected = peer_disconnected
        self._conn_id = connection_id
        self._client = client
        self._server = server
        self._client_str = client_str
        self._phase = _H1CyclePhase.REQUEST_HEAD
        self._request_count = 0
        self._close_reason = "complete"
        self._queue: asyncio.Queue[BodyReceived] | None = None
        self._disconnect: asyncio.Event | None = None
        self._content_length: int | None = None
        self._chunked = False
        self._body_bytes = 0
        self._body_done = False
        self._abandon = False
        self._reuse = True
        self._timed_out = False

    @property
    def request_count(self) -> int:
        """HTTP requests dispatched on this connection, including upgrades."""
        return self._request_count

    @property
    def close_reason(self) -> str:
        """Reason recorded on ConnectionCompleted."""
        return self._close_reason

    def _set_phase(self, phase: _H1CyclePhase) -> None:
        if phase is self._phase:
            return
        self._worker._logger.debug("h1 cycle %s -> %s", self._phase.value, phase.value)
        self._phase = phase

    def _mark_peer_gone(self) -> None:
        """One disconnect signal for a real EOF or read error.

        A completed body must not call this. The ASGI receive path turns
        the event into ``http.disconnect`` only after the body is done.
        """
        self._peer_disconnected.set()
        if self._disconnect is not None:
            self._disconnect.set()

    def _response_should_close(self) -> bool:
        """True when the response head must carry ``Connection: close``.

        Called from the send path before h11 serializes the head. A known
        remainder above the drain limit cannot be kept alive. A chunked
        body has no declared size; force close only once this cycle has
        already accepted more body bytes than the cap (the rest is unknown
        and at least that large). Smaller unread bodies are drained.
        """
        if self._body_done:
            return False
        close = False
        if self._content_length is not None:
            remaining = self._content_length - self._body_bytes
            close = remaining > _EARLY_RESPONSE_DRAIN_LIMIT
        elif self._chunked and self._body_bytes > _EARLY_RESPONSE_DRAIN_LIMIT:
            close = True
        if close:
            self._abandon = True
            self._worker._logger.debug(
                "h1 unread body exceeds drain limit (%d bytes); closing",
                _EARLY_RESPONSE_DRAIN_LIMIT,
            )
        return close

    def _response_is_complete(self) -> bool:
        """True once h11 has accepted the whole response for this cycle."""
        ours = self._proto.our_state
        return ours is h11.DONE or ours is h11.MUST_CLOSE or ours is h11.ERROR

    def _note_body_finished(self) -> None:
        """Mark the body done when h11 has already framed the end of it.

        The app can return in the yield between parsing EndOfMessage and
        queueing it. Those events are not still in h11, so a later drain
        would wait for bytes that will never arrive.
        """
        if self._body_done:
            return
        their = self._proto.their_state
        if their is h11.DONE or their is h11.MUST_CLOSE:
            self._body_done = True

    def _must_not_reuse(self) -> bool:
        their = self._proto.their_state
        ours = self._proto.our_state
        return (
            their is h11.MUST_CLOSE
            or ours is h11.MUST_CLOSE
            or their is h11.ERROR
            or ours is h11.ERROR
        )

    async def run(self) -> None:
        """Serve keep-alive cycles until the connection should close."""
        while True:
            self._set_phase(_H1CyclePhase.REQUEST_HEAD)
            if self._worker._draining:
                break
            self._worker._idle_writers[self._conn_id] = self._writer
            try:
                pulled = await self._next_request()
            finally:
                del self._worker._idle_writers[self._conn_id]
            if pulled is None or self._worker._draining:
                break
            request, body = pulled
            self._request_count += 1
            if _is_websocket_upgrade(request):
                await self._handoff_websocket(request)
                return
            if await self._serve_request(request, body):
                break
            if self._worker._draining:
                break
            limit = self._worker._config.max_requests_per_connection
            if limit > 0 and self._request_count >= limit:
                break
            try:
                self._proto.start_new_cycle()
            except (h11.LocalProtocolError, RuntimeError):  # fmt: skip
                break
            # Pull before any further socket read. The follow-up may already
            # be sitting in h11 from the body read or a pipelined segment.
            self._set_phase(_H1CyclePhase.CYCLE_END)

    async def _next_request(
        self,
    ) -> tuple[RequestReceived, list[BodyReceived]] | None:
        """Read until one request head (and any body already buffered) is parsed.

        Idle time after a completed cycle uses ``keep_alive_timeout``. Once
        the first byte of a head arrives, ``header_timeout`` bounds the rest
        of that head from that byte so a client cannot reset it by trickling
        (slowloris). A brand-new connection uses ``header_timeout`` immediately.
        """
        loop = asyncio.get_running_loop()
        head_started: float | None = None
        config = self._worker._config
        while True:
            try:
                events, reason = self._proto.pull_events()
            except ParseError as exc:
                await self._reject_parse(exc)
                return None
            request, body, closed = _split_request(events)
            if request is not None:
                return request, body
            if closed or reason == "must_close":
                if closed and self._close_reason == "complete":
                    self._close_reason = "client_disconnect"
                return None
            if reason == "paused":
                return None
            if head_started is not None:
                timeout = max(0.0, head_started + config.header_timeout - loop.time())
            elif self._request_count > 0:
                timeout = config.keep_alive_timeout
            else:
                timeout = config.header_timeout
            try:
                data = await self._read_chunk(timeout)
            except TimeoutError:
                self._close_reason = "timeout"
                return None
            if data is None:
                if self._close_reason == "complete":
                    self._close_reason = "client_disconnect"
                return None
            if head_started is None:
                head_started = loop.time()
            self._proto.feed(data)

    async def _read_chunk(self, timeout: float) -> bytes | None:
        """Return the next socket chunk, or None on EOF or a read error."""
        try:
            data = await asyncio.wait_for(self._reader.read(_READ_SIZE), timeout)
        except TimeoutError:
            raise
        except (ConnectionError, OSError):  # fmt: skip
            self._mark_peer_gone()
            return None
        if not data:
            self._mark_peer_gone()
            return None
        return data

    async def _reject_parse(self, exc: ParseError) -> None:
        self._close_reason = "error"
        await self._worker._send_error(
            self._writer,
            self._proto,
            400,
            str(exc),
            code=exc.code,
            hint=exc.hint,
        )

    async def _handoff_websocket(self, request: RequestReceived) -> None:
        """Give the socket to the WebSocket handler, including h11's trailer.

        h11 already consumed the upgrade request. Bytes after it in the same
        segment are not in the StreamReader anymore; put them back before
        the handler awaits, or the first frame is lost.
        """
        trailing, closed = self._proto.buffered_trailer()
        if trailing:
            self._reader.feed_data(trailing)
        if closed:
            self._reader.feed_eof()
        await handle_websocket(
            cast("ASGIApp", self._worker._app),
            self._worker._config,
            self._worker._logger,
            request,
            self._reader,
            self._writer,
            self._client,
            self._server,
            self._client_str,
            worker_id=self._worker._worker_id,
            lifespan_state=self._worker._lifespan_state,
        )

    async def _serve_request(
        self,
        request: RequestReceived,
        initial_body: list[BodyReceived],
    ) -> bool:
        """Run one cycle. Return True when the connection must close."""
        self._begin_body(request, initial_body)
        profile = None
        if self._worker._profile.should_sample():
            profile = RequestProfile(read_ms=0.0, parse_ms=0.0)
        # A finished body has nothing to read concurrently, so the request
        # runs inline. Wrapping every GET in its own task showed up in
        # keep-alive throughput and is not needed for back-pressure.
        invoke = partial(
            self._worker._handle_request,
            request,
            self._proto,
            self._reader,
            self._writer,
            self._client,
            self._server,
            self._client_str,
            peer_disconnected=self._peer_disconnected,
            initial_body=initial_body if self._body_done else None,
            connection_id=self._conn_id,
            profile_ctx=profile,
            body_queue=None if self._body_done else self._queue,
            disconnect=self._disconnect,
            force_connection_close=self._response_should_close,
        )
        if self._body_done:
            self._set_phase(_H1CyclePhase.BODY_DRAINED)
            await invoke()
            if profile is not None:
                self._worker._profile.record(profile)
        else:
            app_task = asyncio.create_task(invoke())
            self._set_phase(_H1CyclePhase.BODY_STREAMING)
            try:
                await self._pump_body(app_task, initial_body)
            except BaseException:
                # A partial upload can still own an app coroutine when the
                # connection is aborted. Reap it before worker resources close.
                await _cancel_task(app_task)
                raise
            if not self._timed_out:
                # Awaiting a task we cancelled ourselves raises CancelledError
                # on this task. That is the app stopping, not this connection
                # being cancelled.
                if not app_task.done():
                    await app_task
                elif not app_task.cancelled():
                    app_task.result()
            if profile is not None and app_task.done() and not app_task.cancelled():
                self._worker._profile.record(profile)

        self._set_phase(_H1CyclePhase.RESPONSE_DONE)
        if self._timed_out or not self._reuse:
            if not self._body_done:
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
            self._set_phase(_H1CyclePhase.CYCLE_END)
            return True
        if self._abandon or self._must_not_reuse():
            if not self._body_done:
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
            self._set_phase(_H1CyclePhase.CYCLE_END)
            return True
        # The response is finished and the body is not. Drain or close.
        # This await is the drain itself; nothing cancels it (#330).
        if not self._body_done and not await self._drain_remaining():
            self._set_phase(_H1CyclePhase.CYCLE_END)
            return True
        self._set_phase(_H1CyclePhase.CYCLE_END)
        return False

    def _begin_body(self, request: RequestReceived, initial_body: list[BodyReceived]) -> None:
        self._content_length = _declared_content_length(request.headers)
        self._chunked = _is_chunked(request.headers)
        self._body_bytes = 0
        self._body_done = not _request_body_expected(request.headers)
        self._abandon = False
        self._reuse = True
        self._timed_out = False
        self._disconnect = asyncio.Event()
        self._queue = None
        for event in initial_body:
            if event.more:
                self._body_bytes += len(event.data)
            else:
                self._body_done = True
        if not self._body_done:
            self._queue = asyncio.Queue(maxsize=_H1_BODY_QUEUE_MAXSIZE)

    async def _pump_body(
        self,
        app_task: asyncio.Task[None],
        pending: list[BodyReceived],
    ) -> None:
        """Push body events until the body ends, the app returns, or the peer dies.

        ``await asyncio.sleep(0)`` before each read lets an early response
        run before the owner pulls in the rest of a large buffered upload.
        """
        queued = list(pending)
        # Events already parsed (the initial read, or a later pull) must be
        # queued before the next socket read. paused/must_close means do not
        # read again after the queue drains.
        stop_reading = False
        while not self._body_done and not app_task.done() and self._reuse:
            await asyncio.sleep(0)
            # The ASGI app can finish the response while _handle_request is
            # still unwinding. Stop reading as soon as that response is done
            # or has asked to close; the drain (or the close) happens after
            # the request task returns. Otherwise an early response keeps
            # pulling a large unread body into the queue.
            if self._abandon or self._response_is_complete():
                self._note_body_finished()
                return
            # No early exit on peer_disconnected: a client that half-closes
            # right after its body (or whose FIN arrives while the owner waits
            # on the queue) still delivers every byte it sent. EOF is the read
            # below returning b"" once h11 and the reader are both empty.
            if app_task.done() or self._body_done:
                self._note_body_finished()
                return
            if queued:
                # Already counted: initial events in _begin_body, later events
                # when they were parsed below.
                status = await self._put_body(queued[0], app_task, count=False)
                if status != "queued":
                    await self._apply_pump_status(status, app_task)
                    return
                queued.pop(0)
                if not queued and stop_reading:
                    self._body_done = True
                continue
            if stop_reading:
                self._body_done = True
                return
            try:
                events, reason = self._proto.pull_events()
            except ParseError as exc:
                self._reuse = False
                await self._reject_parse(exc)
                return
            if any(isinstance(event, ConnectionClosed) for event in events):
                await self._apply_pump_status("eof", app_task)
                return
            fresh = [event for event in events if isinstance(event, BodyReceived)]
            for event in fresh:
                if event.more:
                    self._body_bytes += len(event.data)
            queued.extend(fresh)
            if any(not event.more for event in fresh) or reason in {"paused", "must_close"}:
                stop_reading = True
                if not queued:
                    self._body_done = True
                continue
            # Queue what we just parsed before the next socket read. Reading
            # here would be a second chunk ahead of the body queue.
            if fresh:
                continue
            outcome = await self._read_body_chunk(app_task)
            if outcome == "fed":
                continue
            await self._apply_pump_status(outcome, app_task)
            return
        self._note_body_finished()

    async def _put_body(
        self,
        event: BodyReceived,
        app_task: asyncio.Task[None],
        *,
        count: bool = True,
    ) -> str:
        """Queue one body event. Block when the queue is full (back-pressure)."""
        assert self._queue is not None
        if app_task.done():
            return "app_done"
        # Not raced against peer_disconnected: this event holds bytes the
        # client sent before any FIN, so the app still gets them. The app
        # finishing (or being cancelled) is what stops a blocked put.
        put_task: asyncio.Task[None] = asyncio.create_task(self._queue.put(event))
        try:
            done, _pending = await asyncio.wait(
                {put_task, app_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            await _cancel_task(put_task)
            raise
        if put_task in done and not put_task.cancelled() and put_task.exception() is None:
            if event.more:
                if count:
                    self._body_bytes += len(event.data)
                if self._body_bytes > self._worker._config.max_request_size:
                    return "too_large"
            else:
                self._body_done = True
            return "queued"
        await _cancel_task(put_task)
        return "app_done"

    async def _apply_pump_status(self, status: str, app_task: asyncio.Task[None]) -> None:
        if status == "app_done":
            self._note_body_finished()
            return
        if status == "timeout":
            self._timed_out = True
            self._reuse = False
            self._close_reason = "timeout"
            await _cancel_task(app_task)
            if self._proto.our_state is h11.SEND_RESPONSE:
                await self._worker._send_error(
                    self._writer,
                    self._proto,
                    408,
                    "Request Timeout",
                    code="POUNCE_TIMEOUT_REQUEST_BODY",
                    hint=(
                        "Increase request_timeout only for clients that legitimately upload slowly."
                    ),
                )
            return
        if status == "too_large":
            self._reuse = False
            self._close_reason = "error"
            self._body_done = True
            await self._put_terminal(app_task)
            if self._disconnect is not None:
                self._disconnect.set()
            return
        # eof, or a read error already recorded by _read_chunk
        self._reuse = False
        if self._close_reason == "complete":
            self._close_reason = "client_disconnect"
        self._mark_peer_gone()
        await self._put_terminal(app_task)

    async def _put_terminal(self, app_task: asyncio.Task[None]) -> None:
        """Unblock an app waiting on the body without treating that as success."""
        if self._queue is None or app_task.done():
            self._body_done = True
            return
        put_task: asyncio.Task[None] = asyncio.create_task(
            self._queue.put(BodyReceived(data=b"", more=False))
        )
        try:
            await asyncio.wait({put_task, app_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _cancel_task(put_task)
        self._body_done = True

    async def _read_body_chunk(self, app_task: asyncio.Task[None]) -> str:
        """Read one body chunk, or report why the read stopped.

        The per-read limit is ``request_timeout``, matching the previous
        body reader: a client that keeps sending inside the window is not
        cut off, and a client that stalls is.
        """
        read_task: asyncio.Task[bytes] = asyncio.create_task(self._reader.read(_READ_SIZE))
        try:
            done, _pending = await asyncio.wait(
                {read_task, app_task},
                timeout=self._worker._config.request_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            await _cancel_task(read_task)
            raise
        if read_task not in done:
            await _cancel_task(read_task)
            if not done:
                return "timeout"
            return "app_done"
        try:
            data = read_task.result()
        except (ConnectionError, OSError):  # fmt: skip
            self._mark_peer_gone()
            return "eof"
        if not data:
            self._mark_peer_gone()
            return "eof"
        self._proto.feed(data)
        return "fed"

    async def _drain_remaining(self) -> bool:
        """Read an unread body after the response, up to the drain limit.

        Return True when the connection may serve another request. The
        response head is already on the wire: if the drain exceeds the cap
        or ``request_timeout``, the socket is closed afterwards because
        ``Connection: close`` can no longer be added.
        """
        if self._content_length is not None:
            remaining = self._content_length - self._body_bytes
            if remaining > _EARLY_RESPONSE_DRAIN_LIMIT:
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
        deadline = asyncio.get_running_loop().time() + self._worker._config.request_timeout
        drained = 0
        while not self._body_done:
            try:
                events, reason = self._proto.pull_events()
            except ParseError as exc:
                await self._reject_parse(exc)
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
            for event in events:
                if isinstance(event, BodyReceived):
                    drained += len(event.data)
                    if event.more:
                        self._body_bytes += len(event.data)
                    else:
                        self._body_done = True
                elif isinstance(event, ConnectionClosed):
                    self._mark_peer_gone()
                    self._close_reason = "client_disconnect"
                    self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                    return False
            if self._body_done:
                break
            if drained > _EARLY_RESPONSE_DRAIN_LIMIT:
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
            if reason == "paused":
                self._body_done = True
                break
            if reason == "must_close":
                self._body_done = True
                self._set_phase(_H1CyclePhase.BODY_DRAINED)
                return False
            timeout = deadline - asyncio.get_running_loop().time()
            if timeout <= 0:
                self._close_reason = "timeout"
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
            try:
                data = await self._read_chunk(timeout)
            except TimeoutError:
                self._close_reason = "timeout"
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
            if data is None:
                if self._close_reason == "complete":
                    self._close_reason = "client_disconnect"
                self._set_phase(_H1CyclePhase.BODY_ABANDONED)
                return False
            self._proto.feed(data)
        self._set_phase(_H1CyclePhase.BODY_DRAINED)
        return not self._must_not_reuse()


def _track_body_end(receive: Receive, body_consumed: asyncio.Event) -> Receive:
    """Wrap ``receive`` so ``body_consumed`` is set after the last body event."""

    async def tracked() -> dict[str, Any]:
        message = await receive()
        if message.get("type") == "http.request" and not message.get("more_body", False):
            body_consumed.set()
        return message

    return tracked


def _split_request(
    events: Sequence[object],
) -> tuple[RequestReceived | None, list[BodyReceived], bool]:
    """Split a pull into the first request, its body events, and a close flag."""
    request: RequestReceived | None = None
    body: list[BodyReceived] = []
    closed = False
    for event in events:
        if isinstance(event, RequestReceived) and request is None:
            request = event
        elif isinstance(event, BodyReceived) and request is not None:
            body.append(event)
        elif isinstance(event, ConnectionClosed):
            closed = True
    return request, body, closed


class ShutdownSignal(Protocol):
    """A settable flag shared with the supervisor.

    ``threading.Event`` in thread mode, ``multiprocessing.Event`` in process
    mode (it must survive fork to reach the worker process).
    """

    def is_set(self) -> bool: ...

    def set(self) -> None: ...


class Worker:
    """Single-threaded async worker that serves HTTP requests.

    Accepts connections from the provided socket and handles them using
    asyncio streams. Each connection is processed in its own task.

    Args:
        config: Server configuration.
        app: The ASGI application.
        sock: A bound, listening socket.
        worker_id: Numeric identifier for log differentiation.
        shutdown_event: Optional external ``threading.Event`` set by the
            supervisor to coordinate cross-thread shutdown.  When ``None``
            the worker manages its own shutdown lifecycle.
        drain_on_shutdown: Enter draining as soon as ``shutdown_event`` is
            set. Process workers are forked, so the supervisor cannot call
            ``start_draining()`` on them; for them a shutdown always means a
            full bounded drain (#316).
        max_connections: Per-worker connection limit for backpressure.
            ``0`` means no limit.

    """

    __slots__ = (
        "_active_connections",
        "_app",
        "_async_shutdown",
        "_config",
        "_conn_lock",
        "_connection_tasks",
        "_drain_on_shutdown",
        "_draining",
        "_ext_shutdown",
        "_generation",
        "_idle_writers",
        "_lifecycle",
        "_lifespan_state",
        "_logger",
        "_loop",
        "_max_connections",
        "_otel_span_manager",
        "_profile",
        "_replacement_gate",
        "_sock",
        "_ssl_context",
        "_startup_status_queue",
        "_supervisor_pid",
        "_worker_id",
    )

    def __init__(
        self,
        config: ServerConfig,
        app: ASGIApp,
        sock: socket.socket,
        *,
        worker_id: int = 0,
        generation: int = 0,
        shutdown_event: ShutdownSignal | None = None,
        drain_on_shutdown: bool = False,
        max_connections: int = 0,
        ssl_context: ssl.SSLContext | None = None,
        lifecycle_collector: LifecycleCollector | None = None,
        startup_status_queue: Any | None = None,
    ) -> None:
        self._config = config
        self._app = app

        self._sock = sock
        self._worker_id = worker_id
        self._generation = generation
        self._ext_shutdown = shutdown_event
        self._drain_on_shutdown = drain_on_shutdown
        # Capture before fork. The supervisor can die during a slow startup
        # hook, before the child starts polling its parent.
        self._supervisor_pid = os.getpid() if drain_on_shutdown else None
        self._replacement_gate: threading.Event | None = None
        self._async_shutdown: asyncio.Event | None = None  # created inside event loop
        self._loop: asyncio.AbstractEventLoop | None = None  # set in _serve
        self._active_connections = 0
        # asyncio.Server tracks clients weakly. Retain each accepted handler
        # task until its writer has detached so loop teardown never owns it.
        self._idle_writers: dict[int, asyncio.StreamWriter] = {}
        self._connection_tasks: set[asyncio.Task[None]] = set()
        self._conn_lock = threading.Lock()
        self._max_connections = max_connections
        self._ssl_context = ssl_context
        self._startup_status_queue = startup_status_queue
        self._logger = logging.getLogger(f"pounce.worker.{worker_id}")
        self._lifecycle: LifecycleCollector = (
            lifecycle_collector if lifecycle_collector is not None else NoopCollector()
        )
        self._lifespan_state: dict[str, Any] = {}  # Populated after lifespan startup
        self._draining = False  # Set to True during graceful reload

        self._profile = ProfileCollector(worker_id=worker_id)

        # Initialize OpenTelemetry span manager if configured
        if config.otel_endpoint:
            from pounce._otel import RequestSpanManager

            self._otel_span_manager: RequestSpanManager | None = RequestSpanManager(
                service_name=config.otel_service_name,
                enabled=True,
            )
        else:
            self._otel_span_manager = None

    def set_lifespan_state(self, state: dict[str, Any]) -> None:
        """Set the lifespan state dict to be shared with all requests.

        Args:
            state: The state dict populated during lifespan startup.

        """
        self._lifespan_state = state

    def prepare_replacement(self, status_queue: Any, gate: threading.Event) -> None:
        """Hold the replacement listener until all peers have initialized."""
        self._replacement_gate = gate
        self._startup_status_queue = status_queue

    def close_idle_connections(self) -> None:
        """Only the worker loop owns this set. Leave dispatched requests alone."""
        self._draining = True
        for writer in self._idle_writers.values():
            writer.close()

    def start_draining(self) -> None:
        """Mark this worker as draining.

        When draining, the worker finishes its existing connections but no
        longer serves *new* work. Used for both graceful reload (zero-downtime
        rolling restart) and full shutdown (SIGTERM).

        Setting ``_draining`` makes every brand-new connection that is still
        accepted take the bounded clean 503 path at the top of
        ``_handle_connection`` instead of being served. On a FULL shutdown the
        accept loop is deliberately kept open during the bounded drain window
        (see ``_serve``) so those new connections get that 503 rather than
        hanging unanswered in the listen backlog (#104). Waking ``_serve`` via
        ``_async_shutdown`` begins that window; the actual ``server.close()`` is
        deferred until the worker is idle or the window elapses.
        """
        self._draining = True
        loop = self._loop
        if loop is not None and self._async_shutdown is not None:
            try:
                loop.call_soon_threadsafe(self._async_shutdown.set)
            except RuntimeError:
                # A failed replacement may close its loop during rollback.
                if not loop.is_closed():
                    raise

    def _active_connection_count(self) -> int:
        """Return the active connection count under its free-threading lock."""
        with self._conn_lock:
            return self._active_connections

    async def _await_drain_idle(self, timeout: float) -> None:
        """Keep accepting (503ing new conns) until idle or *timeout* elapses.

        Runs only on a FULL shutdown while ``_draining`` is set. The asyncio
        server stays open so in-flight connections finish AND brand-new
        connections still land on ``_handle_connection`` and receive the bounded
        clean 503 (#104). Returns as soon as the worker is idle (no active
        connections) so a worker with nothing in flight exits promptly, or once
        the bounded window elapses — after which ``_serve`` closes the server
        and aborts any stragglers.
        """
        deadline = monotonic_ns() + int(timeout * 1_000_000_000)
        while monotonic_ns() < deadline:
            with self._conn_lock:
                active = self._active_connections
            if active == 0:
                return
            await asyncio.sleep(0.02)

    def is_idle(self) -> bool:
        """Check if worker has finished all connections and is idle.

        Returns:
            True if the worker has no active connections.

        """
        with self._conn_lock:
            return self._active_connections == 0

    def run(self) -> None:
        """Start the worker's event loop (blocking)."""
        maybe_pin_worker(self._worker_id, self._config)
        try:
            asyncio.run(self._serve())
        finally:
            # Also release the duplicated listener on pre-listen failures.
            self._sock.close()

    async def _serve(self) -> None:
        """Accept connections until shutdown is signaled."""
        self._loop = asyncio.get_running_loop()
        self._async_shutdown = asyncio.Event()

        # Per-worker ThreadPoolExecutor — prevents all workers from sharing
        # the process-wide default executor (critical in thread mode / 3.14t
        # where all workers live in one process).
        pool_size = self._config.executor_threads_per_worker
        if pool_size == 0:
            pool_size = min(32, (os.cpu_count() or 1) + 4)
        executor = RequestExecutor(
            max_workers=pool_size,
            thread_name_prefix=f"pounce-exec-{self._worker_id}",
        )
        self._loop.set_default_executor(executor)

        # Per-worker startup hook — runs on this worker's event loop so
        # any async resources (httpx clients, DB pools) bind to the
        # correct loop.
        #
        # The timeout catches apps that don't recognise the scope and
        # accidentally block (e.g. their HTTP handler calls receive()).
        # The _worker_lifecycle_receive helper returns http.disconnect
        # to unblock most handlers quickly; the timeout is a safety net.
        #
        # If the app raises, the default policy logs and proceeds — most
        # ASGI apps don't know about pounce.worker.startup and will
        # crash on it (e.g. KeyError on scope['method']).  This is
        # normal and should not prevent the worker from starting.
        #
        # Frameworks that intentionally use the hook can opt into
        # ``worker_startup_failure='shutdown'`` to fail loudly: the worker
        # refuses to serve and signals the supervisor to stop (issue #65).
        startup_ok = await self._run_worker_startup_hook()
        if not startup_ok and self._config.worker_startup_failure == "shutdown":
            self._report_startup_status(
                "error",
                "pounce.worker.startup hook raised or timed out",
            )
            self._logger.error(
                "Worker %d refusing to serve: pounce.worker.startup hook failed and "
                "worker_startup_failure='shutdown'",
                self._worker_id,
            )
            # Never start accepting connections.  Tell the supervisor (and
            # peer workers, via the shared event) to stop so the process
            # exits instead of serving with uninitialised worker state.
            if self._ext_shutdown is not None and self._replacement_gate is None:
                self._ext_shutdown.set()
            self._async_shutdown.set()
            # Tear down the per-worker executor we created above (the normal
            # cleanup in the serving ``finally`` is skipped by this early
            # return).  cancel_futures drops anything the failed startup hook
            # queued; wait=False keeps the abort prompt.  The
            # ``pounce.worker.shutdown`` hook is intentionally NOT run — the
            # worker never started, so there is no initialised state to tear
            # down, and the app's failing startup hook owns its own cleanup.
            executor.shutdown(wait=False, cancel_futures=True)
            return

        try:
            server = await self.listen_after_startup()
        except BaseException:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        _make_asyncio_server_wakeup_idempotent(server)
        if self._replacement_gate is not None:
            self._report_startup_status("prepared")
            while not self._replacement_gate.is_set():
                await asyncio.sleep(0.01)
            # The supervisor drains failed replacements before opening the
            # gate. Never let a failed generation accept even one request.
            if self._draining:
                self._async_shutdown.set()
            else:
                try:
                    await server.start_serving()
                except Exception:
                    server.close()
                    self._report_startup_status("error", "listener start failed")
                    await self.finish_shutdown(self._loop.time() + self._config.shutdown_timeout)
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
        if not self._draining:
            self._report_startup_status("serving")

        self._logger.debug("Worker %d started, accepting connections", self._worker_id)

        # If an external threading.Event was provided (multi-worker mode),
        # bridge it into the asyncio event loop so the supervisor can
        # trigger shutdown from its own thread.
        bridge_task: asyncio.Task[None] | None = None
        if self._ext_shutdown is not None:
            bridge_task = asyncio.create_task(self._bridge_shutdown(self._ext_shutdown))

        try:
            await self._async_shutdown.wait()
        finally:
            if bridge_task is not None:
                bridge_task.cancel()

            # Log connection draining status
            with self._conn_lock:
                active = self._active_connections
            if active > 0:
                self._logger.info(
                    "Worker %d draining %d active connection(s)...",
                    self._worker_id,
                    active,
                )
            else:
                self._logger.debug(
                    "Worker %d shutting down (no active connections)", self._worker_id
                )

            # Bounded drain-accept window (#104): on a FULL shutdown (SIGTERM)
            # keep the asyncio server ACCEPTING while in-flight connections
            # finish, so a brand-new connection lands on ``_handle_connection``
            # and gets the bounded clean 503 at the top of that method instead
            # of sitting unanswered in the listen backlog (a silent drop / HUNG).
            # On a GRACEFUL RELOAD the new generation owns the listener, so the
            # old worker must stop accepting immediately (close below) and merely
            # finish its existing connections; it must not 503 traffic the new
            # generation is meant to serve.
            full_shutdown = self._ext_shutdown is not None and self._ext_shutdown.is_set()
            drain_reason = (
                "shutdown"
                if self._drain_on_shutdown or full_shutdown or not self._draining
                else "reload"
            )
            timeout = self._config.shutdown_timeout
            if drain_reason == "reload":
                timeout = min(timeout, self._config.reload_timeout)
                # The replacement already owns the listener. A slow drain
                # hook must not race it for accepts on this duplicated fd.
                server.close()
            drain_deadline = self._loop.time() + timeout
            self.close_idle_connections()
            await self._run_worker_draining_hook(drain_reason, timeout)
            remaining = max(0.0, drain_deadline - asyncio.get_running_loop().time())
            if full_shutdown and self._draining:
                await self._await_drain_idle(remaining)
                remaining = max(0.0, drain_deadline - asyncio.get_running_loop().time())

            # Guard against shared-fd sockets: on macOS all workers share
            # the same socket fd.  When the first worker closes the asyncio
            # server it unregisters the fd from the selector.  The second
            # worker then tries to unregister the same (now-invalid) fd,
            # raising ``ValueError: Invalid file descriptor: -1``.
            try:
                server.close()  # Stop accepting new connections

                # Grace period: wait for in-flight connections to complete.
                # Without a timeout, keep-alive or long-lived connections
                # (WebSocket, SSE) block wait_closed() indefinitely, preventing
                # the worker thread from ever exiting.
                try:
                    await asyncio.wait_for(server.wait_closed(), timeout=remaining)
                except TimeoutError:
                    self._logger.warning(
                        "Worker %d: %d connection(s) still open after %.1fs "
                        "— aborting remaining transports",
                        self._worker_id,
                        self._active_connections,
                        timeout,
                    )
                    # Force-close lingering transports so the worker can exit
                    server.abort_clients()
            except (ValueError, OSError):  # fmt: skip
                pass  # fd already closed by another worker sharing the socket

            await self.finish_shutdown(drain_deadline)

            # Run executor shutdown on a dedicated pool — ``asyncio.to_thread`` /
            # ``run_in_executor(None, ...)`` would use this worker's default executor
            # (the same ``ThreadPoolExecutor`` we are closing).
            def _shutdown_sync() -> None:
                executor.shutdown(wait=True, cancel_futures=True)

            loop = asyncio.get_running_loop()
            shutdown_helper = ThreadPoolExecutor(max_workers=1)
            try:
                await asyncio.wait_for(
                    loop.run_in_executor(shutdown_helper, _shutdown_sync),
                    timeout=max(0.0, drain_deadline - loop.time()),
                )
            except TimeoutError:
                self._logger.warning(
                    "Worker %d: executor thread pool did not shut down within %.1fs — "
                    "aborting wait (stuck sync handlers may keep non-daemon threads alive)",
                    self._worker_id,
                    self._config.shutdown_timeout,
                )
                executor.shutdown(wait=False, cancel_futures=True)
            finally:
                shutdown_helper.shutdown(wait=False)

            # Flush any spans still queued in the BatchSpanProcessor so they are
            # exported rather than dropped when the worker process exits (#133).
            if self._otel_span_manager is not None:
                from pounce._otel import flush_otel

                flush_otel()

            self._logger.debug("Worker %d stopped", self._worker_id)

    async def listen_after_startup(self) -> asyncio.Server:
        """Unwind loop-local resources if opening a listener fails after startup."""
        try:
            return await self._listen()
        except BaseException:
            self._report_startup_status("error", "listener setup failed")
            await self.finish_shutdown(
                asyncio.get_running_loop().time() + self._config.shutdown_timeout
            )
            raise

    async def finish_shutdown(self, deadline: float) -> None:
        """Reap handlers before releasing their worker-local resources."""
        # Transport detach does not imply completion of application cleanup.
        tasks = tuple(self._connection_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            # A cancelled handler may await its own asynchronous finalizer.
            # Interrupt that wait at the same deadline, then reap the tasks.
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            _, pending = await asyncio.wait(tasks, timeout=remaining)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        # timeout_at allows synchronous cleanup even if draining exhausted
        # the budget. Never grant a second shutdown timeout to the hook.
        try:
            async with asyncio.timeout_at(deadline):
                await self._app(
                    {
                        "type": "pounce.worker.shutdown",
                        "worker_id": self._worker_id,
                        "generation": self._generation,
                    },
                    _worker_lifecycle_receive,
                    _worker_lifecycle_send,
                )
        except TimeoutError:
            self._logger.warning("Worker shutdown exceeded the remaining drain budget")
        except Exception:
            self._logger.warning("Worker shutdown hook raised — check your app", exc_info=True)

    def _report_startup_status(self, status: str, detail: str | None = None) -> None:
        """Report initial startup state to the owning supervisor."""
        if self._startup_status_queue is not None:
            self._startup_status_queue.put((status, self._worker_id, detail))

    async def _run_worker_startup_hook(self) -> bool:
        """Run the ``pounce.worker.startup`` hook. Return True on success.

        Generic ASGI apps that don't recognise the scope typically raise
        (e.g. ``KeyError`` on ``scope['method']``) — that is normal and
        returns ``False`` without being fatal unless
        ``worker_startup_failure='shutdown'`` (see :meth:`_serve`).  A
        timeout is also treated as a failure.
        """
        fatal = self._config.worker_startup_failure == "shutdown"
        level = logging.ERROR if fatal else logging.WARNING
        try:
            await asyncio.wait_for(
                self._app(
                    {
                        "type": "pounce.worker.startup",
                        "worker_id": self._worker_id,
                        "generation": self._generation,
                    },
                    _worker_lifecycle_receive,
                    _worker_lifecycle_send,
                ),
                timeout=self._config.startup_timeout,
            )
        except TimeoutError:
            self._logger.log(
                level,
                "Worker %d startup hook timed out after %.1fs",
                self._worker_id,
                self._config.startup_timeout,
            )
            return False
        except Exception:
            self._logger.log(
                level,
                "Worker startup hook raised — if this is unexpected, check your app",
                exc_info=True,
            )
            return False
        return True

    async def _run_worker_draining_hook(self, reason: str, timeout: float) -> None:
        """Notify the app that active streams should finish promptly."""
        try:
            await asyncio.wait_for(
                self._app(
                    {
                        "type": "pounce.worker.draining",
                        "worker_id": self._worker_id,
                        "generation": self._generation,
                        "reason": reason,
                        "timeout": timeout,
                    },
                    _worker_lifecycle_receive,
                    _worker_lifecycle_send,
                ),
                timeout=min(timeout, _DRAIN_HOOK_TIMEOUT),
            )
        except Exception:
            self._logger.debug(
                "Worker draining hook raised or timed out (expected for apps without it)",
                exc_info=True,
            )

    async def _bridge_shutdown(self, ext_event: ShutdownSignal) -> None:
        """Poll an external ``threading.Event`` and set the async shutdown.

        Runs as a background task inside the worker's event loop.  Polls
        the threading event every 50 ms for responsive shutdown without
        busy-waiting.

        """
        loop = asyncio.get_running_loop()
        # A forked process worker must not outlive its supervisor: if the
        # supervisor dies without a clean shutdown (SIGKILL, crash, OOM) the
        # child is re-parented and would keep the listener bound forever (#305).
        supervisor_pid = self._supervisor_pid
        while not ext_event.is_set():
            await asyncio.sleep(0.05)
            if supervisor_pid is not None and os.getppid() != supervisor_pid:
                self._logger.warning(
                    "Worker %d: supervisor process %d exited - draining and stopping",
                    self._worker_id,
                    supervisor_pid,
                )
                break
        if self._drain_on_shutdown:
            # Process worker: the shared shutdown event is the supervisor's
            # drain command. Mark draining BEFORE waking ``_serve`` so teardown
            # takes the bounded drain-accept window (503 for new connections)
            # and reports ``drain_reason='shutdown'`` (#316).
            self._draining = True
        # Trigger the asyncio-side shutdown
        if self._async_shutdown is not None:
            loop.call_soon(self._async_shutdown.set)

    def shutdown(self) -> None:
        """Signal the worker to stop accepting connections.

        Safe to call from any thread.  In multi-worker mode the
        supervisor sets the shared ``threading.Event`` which the bridge
        task picks up.  In single-worker mode we use
        ``call_soon_threadsafe`` to safely set the asyncio event from
        an external thread.

        """
        if self._ext_shutdown is not None:
            self._ext_shutdown.set()
        elif self._async_shutdown is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._async_shutdown.set)

    async def _listen(self) -> asyncio.Server:
        """Accept streams with passive peer-disconnect notification."""

        def connection_protocol() -> _ConnectionProtocol:
            peer_disconnected = asyncio.Event()
            return _ConnectionProtocol(
                asyncio.StreamReader(),
                partial(self._start_connection, peer_disconnected=peer_disconnected),
                peer_disconnected,
            )

        loop = asyncio.get_running_loop()
        return await loop.create_server(
            connection_protocol,
            sock=self._sock,
            ssl=self._ssl_context,
            start_serving=self._replacement_gate is None,
        )

    def _start_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer_disconnected: asyncio.Event,
    ) -> None:
        """Retain an accepted connection task through transport detach."""
        task = asyncio.create_task(
            self._run_connection(reader, writer, peer_disconnected=peer_disconnected)
        )
        self._connection_tasks.add(task)
        task.add_done_callback(self._connection_tasks.discard)

    async def _run_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer_disconnected: asyncio.Event,
    ) -> None:
        """Run one handler with unconditional writer ownership."""
        try:
            await self._handle_connection(reader, writer, peer_disconnected=peer_disconnected)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._logger.exception("Unhandled error before connection cleanup")
        finally:
            # A closing writer can still own a transport. Always wait for
            # detachment, including when dispatch exited before admission.
            await close_writer(writer, self._config.write_timeout)

    # ------------------------------------------------------------------
    # Connection dispatch
    # ------------------------------------------------------------------

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        peer_disconnected: asyncio.Event,
    ) -> None:
        """Handle a single TCP connection through request-response cycles.

        After TLS handshake, checks ALPN to determine protocol:
        - "h2" → HTTP/2 multiplexed connection handler
        - "http/1.1" or None → HTTP/1.1 keep-alive loop

        HTTP/1.1 also supports WebSocket upgrade mid-connection.

        """
        # Reject new connections when draining (graceful shutdown or reload).
        # Existing connections continue processing, but we stop accepting new
        # work to allow the worker to drain cleanly.
        if self._draining:
            await write_drain_response_async(
                reader,
                writer,
                self._config,
                worker_id=self._worker_id,
                active_connections=self._active_connection_count(),
            )
            return

        # Unix-socket peer credentials (pounce#334): read once at accept, before
        # any request bytes or the ASGI app. The value lives in this
        # connection task's context, so H1, H2, and WebSocket scopes see it.
        # TCP connections skip this entirely (no getsockopt on the TCP path).
        raw_sock = writer.get_extra_info("socket")
        if raw_sock is not None and raw_sock.family == socket.AF_UNIX:
            admitted, peer = admit_unix_peer(raw_sock, self._config)
            if not admitted:
                await close_writer(writer, self._config.write_timeout)
                return
            set_connection_peer(peer.as_scope() if peer is not None else None)

        # Connection backpressure — reject when at capacity.
        # Send a minimal HTTP 503 response with Retry-After instead of
        # silently closing, so clients get actionable feedback.
        with self._conn_lock:
            at_capacity = (
                self._max_connections > 0 and self._active_connections >= self._max_connections
            )
        if at_capacity:
            try:
                writer.write(CAPACITY_RESPONSE)
                await drain_with_timeout(writer, self._config.write_timeout)
            except (OSError, ConnectionError, RequestTimeoutError):  # fmt: skip
                pass
            finally:
                await close_writer(writer, self._config.write_timeout)
            return

        # Disable Nagle's algorithm for low-latency request-response
        if raw_sock is not None and raw_sock.family in (socket.AF_INET, socket.AF_INET6):
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        with self._conn_lock:
            self._active_connections += 1
        conn_id = next_connection_id()
        conn_start = lifecycle_ns()
        peername = writer.get_extra_info("peername")
        # Unix domain sockets: peername is a string path (or empty string)
        if peername and isinstance(peername, tuple) and len(peername) >= 2:
            client = (peername[0], peername[1])
        else:
            client = ("unix", 0)
        client_str = f"{client[0]}:{client[1]}"
        server_addr = writer.get_extra_info("sockname")
        if server_addr and isinstance(server_addr, tuple) and len(server_addr) >= 2:
            server = (server_addr[0], server_addr[1])
        elif self._config.uds is not None:
            server = (self._config.uds, 0)
        else:
            server = (self._config.host, self._config.port)

        # Determine protocol and emit ConnectionOpened
        detected_protocol = "h1"

        # Check ALPN negotiation result (only present on TLS connections)
        ssl_object = writer.get_extra_info("ssl_object")
        if ssl_object is not None:
            alpn = ssl_object.selected_alpn_protocol()
            if alpn == "h2":
                detected_protocol = "h2"
                self._lifecycle.record(
                    ConnectionOpened(
                        connection_id=conn_id,
                        worker_id=self._worker_id,
                        client_addr=client[0],
                        client_port=client[1],
                        server_addr=server[0],
                        server_port=server[1],
                        protocol="h2",
                        timestamp_ns=conn_start,
                    )
                )
                try:
                    await handle_h2_connection(
                        cast("ASGIApp", self._app),
                        self._config,
                        self._logger,
                        reader,
                        writer,
                        client,
                        server,
                        client_str,
                        worker_id=self._worker_id,
                        lifespan_state=self._lifespan_state,
                        is_draining=lambda: self._draining,
                    )
                except Exception:
                    self._logger.exception(
                        "Unhandled error on H2 connection from %s",
                        client_str,
                    )
                finally:
                    self._lifecycle.record(
                        ConnectionCompleted(
                            connection_id=conn_id,
                            worker_id=self._worker_id,
                            requests_served=0,
                            total_bytes_sent=0,
                            duration_ms=round(
                                (lifecycle_ns() - conn_start) / 1_000_000,
                                1,
                            ),
                            reason="complete",
                            timestamp_ns=lifecycle_ns(),
                        )
                    )
                    try:
                        await close_writer(writer, self._config.write_timeout)
                    finally:
                        # Idle means the transport has detached, not merely
                        # that application work has returned.
                        with self._conn_lock:
                            self._active_connections -= 1
                return

        self._lifecycle.record(
            ConnectionOpened(
                connection_id=conn_id,
                worker_id=self._worker_id,
                client_addr=client[0],
                client_port=client[1],
                server_addr=server[0],
                server_port=server[1],
                protocol=detected_protocol,
                timestamp_ns=conn_start,
            )
        )

        proto = _create_h1_protocol(
            max_incomplete_event_size=self._config.h11_max_incomplete_event_size,
            max_headers=self._config.max_headers,
            max_header_size=self._config.max_header_size,
        )

        request_count = 0
        total_bytes = 0
        close_reason = "complete"
        owner = _H1ReadOwner(
            self,
            reader,
            writer,
            proto,
            peer_disconnected,
            connection_id=conn_id,
            client=client,
            server=server,
            client_str=client_str,
        )

        try:
            await owner.run()
            close_reason = owner.close_reason
            request_count = owner.request_count
        except Exception as _conn_exc:
            close_reason = "error"
            self._logger.exception("Unhandled error on connection from %s", client_str)
            from pounce import _output

            _output.branded_traceback(_conn_exc, worker_id=self._worker_id)
        finally:
            request_count = owner.request_count
            self._lifecycle.record(
                ConnectionCompleted(
                    connection_id=conn_id,
                    worker_id=self._worker_id,
                    requests_served=request_count,
                    total_bytes_sent=total_bytes,
                    duration_ms=round(
                        (lifecycle_ns() - conn_start) / 1_000_000,
                        1,
                    ),
                    reason=close_reason,
                    timestamp_ns=lifecycle_ns(),
                )
            )
            try:
                await close_writer(writer, self._config.write_timeout)
            finally:
                # Keep the handler active through transport detach so worker
                # drain cannot return while asyncio still owns the socket.
                with self._conn_lock:
                    self._active_connections -= 1

    # ------------------------------------------------------------------
    # HTTP/1.1 request processing
    # ------------------------------------------------------------------

    async def _handle_request(
        self,
        request: RequestReceived,
        proto: H1Protocol,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        client: tuple[str, int],
        server: tuple[str, int],
        client_str: str,
        *,
        peer_disconnected: asyncio.Event,
        initial_body: list[BodyReceived] | None = None,
        connection_id: int = 0,
        profile_ctx: RequestProfile | None = None,
        body_queue: asyncio.Queue[BodyReceived] | None = None,
        disconnect: asyncio.Event | None = None,
        force_connection_close: Callable[[], bool] | None = None,
    ) -> None:
        """Process a single HTTP request through the ASGI pipeline."""
        request_start = monotonic_ns()

        if type(self._lifecycle) is not NoopCollector:
            self._lifecycle.record(
                RequestStarted(
                    connection_id=connection_id,
                    worker_id=self._worker_id,
                    method=request.method.decode("ascii", errors="replace"),
                    path=request.target.decode("ascii", errors="replace"),
                    http_version=request.http_version,
                    timestamp_ns=request_start,
                )
            )

        # Build ASGI scope and extract request ID
        scope, request_id = prepare_request(
            request, self._config, client, server, self._lifespan_state
        )
        scope.setdefault("extensions", {})["pounce.worker"] = {
            "version": 1,
            "worker_id": self._worker_id,
            "generation": self._generation,
        }

        compressor, dictionary = negotiate_compressor(
            self._config,
            request.headers,
            request_target=request.target.decode("ascii", errors="replace"),
        )

        if self._body_exceeds_limit(request, initial_body):
            await self._send_error(
                writer,
                proto,
                413,
                "Request body exceeds max_request_size",
                code="POUNCE_LIMIT_REQUEST_TOO_LARGE",
                hint=(
                    "Reduce the request body size or raise ServerConfig.max_request_size "
                    "for this deployment."
                ),
            )
            return

        # Advertise protocol-owned sendfile for static file serving. StaticFiles
        # emits a file-range intent; the h11 bridge keeps Content-Length and
        # chunk framing consistent before transferring bytes with os.sendfile.
        sendfile_fn = None
        if compressor is None and can_use_sendfile(writer):
            sendfile_fn = create_sendfile_callable(
                writer,
                write_timeout=self._config.write_timeout,
            )
            scope.setdefault("extensions", {})["pounce.sendfile"] = {"version": 1}

        # Built-in endpoints bypass ASGI; selection and response construction
        # are shared across H1/H2/H3 while each transport owns serialization.
        builtin = maybe_build_builtin_response(
            self._config,
            request.method,
            scope["path"],
            worker_id=self._worker_id,
            active_connections=self._active_connection_count,
            draining=self._draining,
        )
        if builtin is not None:
            send_state = SendState()
            send_state.status = builtin.status
            if force_connection_close is not None and force_connection_close():
                send_state.close_connection = True
            send_fn = create_send(
                proto,
                writer,
                send_state,
                request_method=request.method,
                request_id=request_id,
                config=self._config,
                server=server,
            )
            await send_fn(
                {
                    "type": "http.response.start",
                    "status": builtin.status,
                    "headers": builtin.headers,
                }
            )
            await send_fn({"type": "http.response.body", "body": builtin.body})
            return

        # Set up timing if enabled
        timing: ServerTiming | None = None
        if self._config.server_timing:
            timing = ServerTiming()
            timing.add("parse", elapsed_ms(request_start))

        # Honour ``Expect: 100-continue``: a compliant client withholds the
        # request body until it observes an interim ``100 Continue``. Emit it
        # via h11's InformationalResponse before we read the body, otherwise
        # such clients stall. h11 only reports this as True when a body is
        # actually expected, so the final response still flows normally after.
        # H1-only — H2/H3 do not use this mechanism. Trailers are unsupported.
        if proto.client_is_waiting_for_100_continue:
            writer.write(proto.send_100_continue())
            await drain_with_timeout(writer, self._config.write_timeout)

        # The read owner fills an external queue when the body is still
        # arriving. This method does not read the socket. A body that
        # already ended is queued here so the first receive() returns it.
        # A queue from the read owner means the body is still arriving.
        streaming_body = body_queue is not None
        if (
            body_queue is None
            and initial_body
            and len(initial_body) == 1
            and not initial_body[0].data
            and not initial_body[0].more
        ):
            # h11 also emits an EndOfMessage for a bodyless request.
            body_queue = None
        elif body_queue is None and initial_body:
            body_queue = asyncio.Queue()
            for body_event in initial_body:
                await body_queue.put(body_event)
        elif body_queue is None and _request_body_expected(request.headers):
            body_queue = asyncio.Queue()

        if disconnect is None:
            disconnect = asyncio.Event()
        body_consumed: asyncio.Event | None = None
        if body_queue is None:
            receive = create_disconnect_receive(disconnect)
        else:
            receive = create_receive_with_disconnect(body_queue, disconnect)
            if streaming_body:
                # A FIN can arrive while body bytes the client sent before it
                # are still buffered or queued. Report the peer close only
                # after the app has taken the final body event (#331), unless
                # the read owner itself saw EOF and set disconnect.
                body_consumed = asyncio.Event()
                receive = _track_body_end(receive, body_consumed)

        def _prepare_headers(
            headers: list[tuple[bytes, bytes]],
        ) -> list[tuple[bytes, bytes]]:
            if force_connection_close is not None and force_connection_close():
                send_state.close_connection = True
            return headers

        app_start = monotonic_ns()
        profile_app_start = app_start if profile_ctx is not None else 0
        send_state = SendState()
        stream_started_ns = 0

        def record_stream_started() -> None:
            nonlocal stream_started_ns
            if stream_started_ns:
                return
            stream_started_ns = lifecycle_ns()
            self._lifecycle.record(
                StreamOpened(
                    connection_id=connection_id,
                    worker_id=self._worker_id,
                    method=scope.get("method", "unknown"),
                    path=scope.get("path", "/"),
                    timestamp_ns=stream_started_ns,
                )
            )

        # Build Use-As-Dictionary advertisement headers for matching paths
        dict_advert_headers: list[tuple[bytes, bytes]] | None = None
        if self._config.compression_dictionaries:
            target_str = request.target.decode("ascii", errors="replace")
            dict_advert_headers = (
                use_as_dictionary_headers(
                    self._config.compression_dictionaries,
                    target_str,
                )
                or None
            )

        send = create_send(
            proto,
            writer,
            send_state,
            timing=timing,
            compressor=compressor,
            request_method=request.method,
            request_path=request.target,
            request_id=request_id,
            config=self._config,
            server=server,
            dictionary_hash=dictionary.sf_hash if dictionary else None,
            extra_headers=dict_advert_headers,
            sendfile_fn=sendfile_fn,
            compression_min_size=self._config.compression_min_size,
            on_stream_start=record_stream_started,
            prepare_headers=_prepare_headers,
        )

        # Create OpenTelemetry span for this request
        otel_span = None
        if self._otel_span_manager:
            otel_span = self._otel_span_manager.create_request_span(
                method=scope.get("method", "GET"),
                path=scope.get("path", "/"),
                headers=request.headers,
                scheme=scope.get("scheme", "http"),
                server_host=server[0],
                server_port=server[1],
            )
            otel_span.__enter__()

        try:
            # The read owner is the only socket reader. This task runs the
            # app and watches peer_disconnected; it does not read the body.
            await self._run_with_disconnect_monitor(
                scope,
                receive,
                send,
                send_state,
                writer,
                proto,
                disconnect,
                peer_disconnected=peer_disconnected,
                connection_id=connection_id,
                body_consumed=body_consumed,
            )
        except Exception as e:
            # Record exception in span
            if self._otel_span_manager and otel_span:
                self._otel_span_manager.record_exception(otel_span, e)
            raise
        finally:
            # Record response and end span
            if self._otel_span_manager and otel_span:
                self._otel_span_manager.record_response(
                    otel_span,
                    status_code=send_state.status or 500,
                    response_size=send_state.bytes_sent,
                )
                otel_span.__exit__(None, None, None)

        if timing:
            timing.add("app", elapsed_ms(app_start))

        if profile_ctx is not None:
            profile_ctx.app_ms = elapsed_ms(profile_app_start)

        if stream_started_ns:
            if self._draining:
                stream_reason = "drain"
            elif send_state.client_disconnected:
                stream_reason = "client_disconnect"
            elif send_state.response_complete:
                stream_reason = "complete"
            else:
                stream_reason = "error"
            self._lifecycle.record(
                StreamClosed(
                    connection_id=connection_id,
                    worker_id=self._worker_id,
                    duration_ms=round((lifecycle_ns() - stream_started_ns) / 1_000_000, 1),
                    reason=stream_reason,
                    timestamp_ns=lifecycle_ns(),
                )
            )

        # If app returned without sending http.response.start, send 500 now.
        # Do not treat empty-body responses (HEAD/204/304) as "no response".
        if not send_state.response_started:
            status = 500
            with contextlib.suppress(OSError, ConnectionError, h11.LocalProtocolError):
                await self._send_error(
                    writer,
                    proto,
                    status,
                    "Internal Server Error",
                    code="POUNCE_APP_NO_RESPONSE",
                    hint="The ASGI app returned without sending http.response.start.",
                )
            send_state.status = status

        # Record response lifecycle event
        if type(self._lifecycle) is not NoopCollector:
            self._lifecycle.record(
                ResponseCompleted(
                    connection_id=connection_id,
                    worker_id=self._worker_id,
                    status=send_state.status,
                    bytes_sent=send_state.bytes_sent,
                    duration_ms=elapsed_ms(request_start),
                    timestamp_ns=lifecycle_ns(),
                    method=scope.get("method", "unknown"),
                    streaming=send_state.streaming,
                )
            )

        # Flush the writer
        drain_start = monotonic_ns() if profile_ctx is not None else 0
        if (
            writer.transport is None
            or writer.transport.get_write_buffer_size()
            or writer.is_closing()
        ):
            with contextlib.suppress(ConnectionError, OSError, RequestTimeoutError):
                await drain_with_timeout(writer, self._config.write_timeout)
        if profile_ctx is not None:
            profile_ctx.drain_ms = elapsed_ms(drain_start)

        # Access log
        if self._config.access_log:
            log_request(
                self._config,
                request.method.decode("ascii", errors="replace"),
                request.target.decode("ascii", errors="replace"),
                send_state.status,
                send_state.bytes_sent,
                elapsed_ms(request_start),
                client_str,
                http_version=scope.get("http_version", "1.1"),
                request_id=request_id,
                worker_id=self._worker_id,
            )

    async def _run_app_with_error_handling(
        self,
        scope: dict,
        receive: Receive,
        send: Send,
        send_state: SendState,
        writer: asyncio.StreamWriter,
        proto: H1Protocol,
    ) -> None:
        """Run the ASGI app with branded traceback and error response handling."""
        try:
            await self._app(scope, receive, send)
        except RequestTimeoutError as exc:
            if exc.code != "POUNCE_TIMEOUT_WRITE":
                raise
            if send_state.status == 0:
                send_state.status = 408
        except Exception as _app_exc:
            self._logger.exception("ASGI app error on %s %s", scope["method"], scope["path"])
            from pounce import _output

            _output.branded_traceback(_app_exc, worker_id=self._worker_id)
            with contextlib.suppress(OSError, ConnectionError, h11.LocalProtocolError):
                if self._config.debug:
                    exc_info = sys.exc_info()
                    await self._send_debug_error(
                        writer,
                        proto,
                        (exc_info[0], exc_info[1], exc_info[2])
                        if exc_info[0] is not None and exc_info[1] is not None
                        else (Exception, Exception("Unknown error"), exc_info[2]),
                        request_method=scope.get("method", "GET"),
                        request_path=scope.get("path", "/"),
                        request_headers=scope.get("headers"),
                    )
                else:
                    await self._send_error(
                        writer,
                        proto,
                        500,
                        "Internal Server Error",
                        code="POUNCE_APP_E",
                        hint="Check worker logs for the application traceback.",
                    )
            if send_state.status == 0:
                send_state.status = 500

    async def _run_with_disconnect_monitor(
        self,
        scope: dict,
        receive: Receive,
        send: Send,
        send_state: SendState,
        writer: asyncio.StreamWriter,
        proto: H1Protocol,
        disconnect: asyncio.Event,
        *,
        peer_disconnected: asyncio.Event,
        connection_id: int = 0,
        body_consumed: asyncio.Event | None = None,
    ) -> None:
        """Run the ASGI app with concurrent client disconnect monitoring.

        Once the request body is complete, wait for the protocol's disconnect
        signal while the app runs. The connection loop retains all request bytes.

        ``body_consumed`` is set when the app has received the final body
        event of a body that was still arriving at dispatch. Until then a
        peer close only counts once the read owner sets ``disconnect`` (it
        has read every byte the client sent before EOF).

        """

        async def watch_peer_disconnect() -> None:
            if body_consumed is None:
                await peer_disconnected.wait()
            else:

                async def _peer_closed_after_body() -> None:
                    await peer_disconnected.wait()
                    await body_consumed.wait()

                waiters = [
                    asyncio.create_task(_peer_closed_after_body()),
                    asyncio.create_task(disconnect.wait()),
                ]
                try:
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in waiters:
                        await _cancel_task(waiter)
            disconnect.set()

        # A complete request and a small response can finish without ever
        # suspending. Keep Task context isolation, but create a disconnect
        # watcher only if the app actually yields to the event loop.
        coro = self._run_app_with_error_handling(scope, receive, send, send_state, writer, proto)
        loop = asyncio.get_running_loop()
        if body_consumed is None and loop.get_task_factory() is None:
            app_task = asyncio.Task(coro, loop=loop, eager_start=True)
            if app_task.done():
                disconnect.set()
                if not app_task.cancelled():
                    app_task.result()
                return
        else:
            app_task = asyncio.create_task(coro)
        monitor_task = asyncio.create_task(watch_peer_disconnect())

        try:
            # Race the app against the disconnect monitor. The loser is *not*
            # auto-cancelled here: if the client drops after the full response
            # was already flushed, the app must be allowed to finish its
            # post-response work, so the caller owns which task gets drained.
            done, _ = await wait_first_completed(app_task, monitor_task)

            # If the monitor won (client disconnected), emit event
            if monitor_task in done and app_task not in done:
                send_state.client_disconnected = True
                self._lifecycle.record(
                    ClientDisconnected(
                        connection_id=connection_id,
                        worker_id=self._worker_id,
                        during_streaming=send_state.bytes_sent > 0,
                        timestamp_ns=lifecycle_ns(),
                    )
                )
                if send_state.response_complete:
                    # Let the request own cancellation of both child tasks.
                    try:
                        await asyncio.shield(app_task)
                    except Exception:
                        if send_state.status == 0:
                            send_state.status = 500
                    return

            # Propagate app exceptions for status tracking
            if app_task in done:
                try:
                    app_task.result()
                except Exception:
                    if send_state.status == 0:
                        send_state.status = 500
        except Exception:
            self._logger.exception(
                "Unhandled error during request handling for %s",
                scope.get("path", "?"),
            )
            if send_state.status == 0:
                send_state.status = 500
        finally:
            # A completed or cancelled ASGI scope releases its own waiters
            # even when the transport remains open for another request.
            disconnect.set()
            unfinished = [task for task in (app_task, monitor_task) if not task.done()]
            for task in unfinished:
                task.cancel()
            for result in await asyncio.gather(*unfinished, return_exceptions=True):
                if isinstance(result, Exception):
                    self._logger.error(
                        "Error while cancelling request tasks for %s",
                        scope.get("path", "?"),
                        exc_info=result,
                    )
                    if send_state.status == 0:
                        send_state.status = 500

    def _body_exceeds_limit(
        self,
        request: RequestReceived,
        initial_body: list[BodyReceived] | None,
    ) -> bool:
        """Return True when a request body is known to exceed max_request_size."""
        max_body = self._config.max_request_size
        declared = _declared_content_length(request.headers)
        if declared is not None and declared > max_body:
            self._logger.warning(
                "Request Content-Length %d exceeds max_request_size (%d bytes)",
                declared,
                max_body,
            )
            return True

        if initial_body:
            total = sum(len(event.data) for event in initial_body)
            if total > max_body:
                self._logger.warning(
                    "Request body exceeds max_request_size (%d bytes)",
                    max_body,
                )
                return True
        return False

    # ------------------------------------------------------------------
    # Error responses
    # ------------------------------------------------------------------

    async def _send_error(
        self,
        writer: asyncio.StreamWriter,
        proto: H1Protocol,
        status: int,
        message: str,
        *,
        code: str | None = None,
        hint: str | None = None,
    ) -> None:
        """Send a plain-text error response.

        When *code* is set, adds the ``X-Pounce-Error-Code`` response header so
        callers can disambiguate identical-status failures. When
        ``config.debug`` is True, ``hint`` (and the code) are appended to the
        response body for easier debugging.
        """
        if self._config.debug and code is not None:
            parts = [message, "", f"Pounce error code: {code}"]
            if hint:
                parts.append(f"Hint: {hint}")
            body = "\n".join(parts).encode("utf-8")
        else:
            body = message.encode("utf-8")
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"connection", b"close"),
        ]
        if code is not None:
            headers.append((b"x-pounce-error-code", code.encode("ascii")))
        try:
            raw = proto.send_response(status, headers)
            writer.write(raw)
            writer.write(proto.send_body(body, more=False))
            await drain_with_timeout(writer, self._config.write_timeout)
        except Exception:  # noqa: S110 — best-effort error response on already-failing connection
            pass

    async def _send_debug_error(
        self,
        writer: asyncio.StreamWriter,
        proto: H1Protocol,
        exc_info: tuple[type[BaseException], BaseException, Any],
        *,
        request_method: str = "GET",
        request_path: str = "/",
        request_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        """Send a rich debug error response with traceback.

        Args:
            writer: Stream writer for sending response.
            proto: Protocol handler.
            exc_info: Exception info tuple (type, value, traceback).
            request_method: HTTP method.
            request_path: Request path.
            request_headers: Request headers.

        """
        from pounce._debug import create_debug_error_response

        try:
            status, headers, body = create_debug_error_response(
                *exc_info,
                request_method=request_method,
                request_path=request_path,
                request_headers=request_headers,
            )

            raw = proto.send_response(status, headers)
            writer.write(raw)
            writer.write(proto.send_body(body, more=False))
            await drain_with_timeout(writer, self._config.write_timeout)
        except Exception:
            # Fallback to simple error if debug page fails
            await self._send_error(
                writer,
                proto,
                500,
                "Internal Server Error",
                code="POUNCE_APP_DEBUG_PAGE_FAILED",
                hint="Debug error page rendering failed; see worker logs.",
            )


# ---------------------------------------------------------------------------
# Worker lifecycle scope helpers
# ---------------------------------------------------------------------------


async def _worker_lifecycle_receive() -> dict[str, Any]:
    """Receive callable for worker lifecycle scopes.

    Returns ``http.disconnect`` immediately so that apps which pass
    unrecognised scope types to their HTTP handler (and call
    ``receive()``) unblock and return quickly instead of hanging.
    """
    return {"type": "http.disconnect"}


async def _worker_lifecycle_send(message: dict[str, Any]) -> None:
    """No-op send for worker lifecycle scopes."""


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


# _is_websocket_upgrade imported from pounce._headers
