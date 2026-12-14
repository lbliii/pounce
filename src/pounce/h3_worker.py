"""
HTTP/3 worker — runs QUIC/UDP datagram endpoint for HTTP/3.

Uses asyncio.create_datagram_endpoint with a pre-bound UDP socket.
Shares app, config, lifecycle with the TCP Worker model but serves
HTTP/3 over QUIC instead of HTTP/1.1 and HTTP/2 over TCP.

Requires the ``h3`` optional dependency (``pip install bengal-pounce[h3]``).

"""

import asyncio
import logging
import socket
import threading
from typing import Any

from pounce._cpu_affinity import maybe_pin_worker
from pounce._types import ASGIApp
from pounce.config import ServerConfig
from pounce.executor import RequestExecutor
from pounce.protocols.h3 import is_h3_available


class H3Worker:
    """Single-threaded async worker that serves HTTP/3 over QUIC/UDP.

    Uses create_datagram_endpoint with a pre-bound UDP socket.
    Zoomies provides sans-I/O QUIC; pounce owns the UDP loop and
    connection state.

    Args:
        config: Server configuration.
        app: The ASGI application.
        sock: A bound UDP socket.
        worker_id: Numeric identifier for log differentiation.
        shutdown_event: Optional external threading.Event for shutdown.
        ssl_certfile: Path to TLS certificate (required for QUIC).
        ssl_keyfile: Path to TLS private key (required for QUIC).
        reload_shutdown_event: Optional per-worker threading.Event that stops
            *this* worker without affecting siblings.  Used by
            ``graceful_reload`` to rotate a single H3 generation while the
            supervisor-wide ``shutdown_event`` keeps the rest of the server
            running.  When set, ``_serve`` exits exactly as it does for the
            shared event (drain in-flight streams, then close the transport).

    """

    __slots__ = (
        "_app",
        "_async_shutdown",
        "_config",
        "_ext_shutdown",
        "_lifespan_state",
        "_logger",
        "_loop",
        "_reload_shutdown",
        "_sock",
        "_worker_id",
    )

    def __init__(
        self,
        config: ServerConfig,
        app: ASGIApp,
        sock: socket.socket,
        *,
        worker_id: int = 0,
        shutdown_event: threading.Event | None = None,
        reload_shutdown_event: threading.Event | None = None,
        ssl_certfile: str,
        ssl_keyfile: str,
    ) -> None:
        self._config = config
        self._app = app
        self._sock = sock
        self._worker_id = worker_id
        self._ext_shutdown = shutdown_event
        self._reload_shutdown = reload_shutdown_event
        self._lifespan_state: dict[str, Any] = {}
        self._async_shutdown: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._logger = logging.getLogger(f"pounce.h3_worker.{worker_id}")

    def set_lifespan_state(self, state: dict[str, Any]) -> None:
        """Set the lifespan state dict injected into H3 request scopes."""
        self._lifespan_state = state

    def run(self) -> None:
        """Start the H3 worker's event loop (blocking)."""
        try:
            maybe_pin_worker(self._worker_id, self._config)
            asyncio.run(self._serve())
        finally:
            # The supervisor gives each H3 generation a dup'd UDP listener.
            # Keep closure under worker ownership even when setup fails before
            # asyncio creates a datagram transport.
            self._sock.close()

    async def _serve(self) -> None:
        """Run the QUIC datagram endpoint until shutdown."""
        if not is_h3_available():
            self._logger.error("zoomies not installed; HTTP/3 disabled")
            return

        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import (
            _make_zero_rtt_policy,
            create_zoomies_datagram_protocol_factory,
        )

        self._loop = asyncio.get_running_loop()
        self._loop.set_default_executor(
            RequestExecutor(max_workers=self._config.executor_threads_per_worker or None)
        )
        self._async_shutdown = asyncio.Event()

        bridge_task: asyncio.Task[None] | None = None
        if self._ext_shutdown is not None or self._reload_shutdown is not None:
            bridge_task = asyncio.create_task(
                self._bridge_shutdown(self._ext_shutdown),
            )

        cert_path = self._config.ssl_certfile or ""
        key_path = self._config.ssl_keyfile or ""
        try:
            with open(cert_path, "rb") as f:
                cert_bytes = f.read()
        except (FileNotFoundError, PermissionError, OSError) as exc:
            self._logger.error(
                "HTTP/3 setup failed: cannot read certificate at %s: %s", cert_path, exc
            )
            return
        try:
            with open(key_path, "rb") as f:
                key_bytes = f.read()
        except (FileNotFoundError, PermissionError, OSError) as exc:
            self._logger.error(
                "HTTP/3 setup failed: cannot read private key at %s: %s", key_path, exc
            )
            return

        zero_rtt_policy = _make_zero_rtt_policy() if self._config.http3_zero_rtt_enabled else None
        quic_config = QuicConfiguration(
            certificate=cert_bytes,
            private_key=key_bytes,
            idle_timeout=self._config.http3_idle_timeout,
            zero_rtt_policy=zero_rtt_policy,
        )

        server_addr = self._sock.getsockname()
        server = (str(server_addr[0]), int(server_addr[1]))

        protocol_factory = create_zoomies_datagram_protocol_factory(
            self._app,
            self._config,
            self._logger,
            server,
            quic_config,
            lifespan_state=self._lifespan_state,
            worker_id=self._worker_id,
        )

        transport, _protocol = await self._loop.create_datagram_endpoint(
            protocol_factory,
            sock=self._sock,
        )

        self._logger.debug(
            "H3 worker %d started on %s:%d",
            self._worker_id,
            server[0],
            server[1],
        )

        try:
            await self._async_shutdown.wait()
        finally:
            if bridge_task is not None:
                bridge_task.cancel()
            # Gracefully drain in-flight stream tasks within shutdown_timeout
            # before closing the transport (#112).  Falls back to the legacy
            # hard close if the protocol predates drain support.
            _drain = getattr(_protocol, "drain_connections", None)
            if _drain is not None:
                await _drain(self._config.shutdown_timeout)
            else:
                _close = getattr(_protocol, "close_all_connections", None)
                if _close is not None:
                    _close()
            transport.close()
            self._logger.info("H3 worker %d stopped", self._worker_id)

    async def _bridge_shutdown(self, ext_event: threading.Event | None) -> None:
        """Poll the shared and per-worker shutdown events; set async shutdown.

        Either the supervisor-wide ``ext_event`` (global shutdown / restart) or
        the per-worker ``_reload_shutdown`` (single-generation graceful reload)
        ends the QUIC loop.  Polling both keeps global shutdown working while
        letting ``graceful_reload`` retire one H3 generation in isolation.
        """
        reload_event = self._reload_shutdown
        while True:
            if ext_event is not None and ext_event.is_set():
                break
            if reload_event is not None and reload_event.is_set():
                break
            await asyncio.sleep(0.25)
        if self._async_shutdown is not None and self._loop is not None:
            self._loop.call_soon(self._async_shutdown.set)

    def shutdown(self) -> None:
        """Signal the worker to stop."""
        if self._ext_shutdown is not None:
            self._ext_shutdown.set()
        self._wake_async_shutdown()

    def shutdown_for_reload(self) -> None:
        """Stop only this H3 generation without signalling TCP workers."""
        if self._reload_shutdown is not None:
            self._reload_shutdown.set()
        self._wake_async_shutdown()

    def _wake_async_shutdown(self) -> None:
        """Wake the worker loop immediately instead of waiting for its poll tick."""
        async_shutdown = self._async_shutdown
        loop = self._loop
        if async_shutdown is None or loop is None:
            return
        try:
            loop.call_soon_threadsafe(async_shutdown.set)
        except RuntimeError:
            # A concurrently completed worker already owns socket cleanup.
            self._logger.debug("H3 worker loop already closed during shutdown")
