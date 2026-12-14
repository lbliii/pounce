"""
AcceptDistributor — single-thread accept feeding a shared worker queue.

Eliminates thundering herd on macOS/Windows where SO_REUSEPORT is
unavailable. One thread accepts connections and enqueues them into a
single shared queue from which all SyncWorkers pull.

"""

import contextlib
import logging
import queue
import socket
import ssl
import threading

from pounce._drain import write_drain_503_sync, write_drain_response_sync
from pounce.config import ServerConfig

logger = logging.getLogger("pounce.accept_distributor")


CAPACITY_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Retry-After: 5\r\n"
    b"Content-Length: 19\r\n"
    b"Content-Type: text/plain\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    b"Service Unavailable"
)


def is_shared_socket(sockets: list[socket.socket]) -> bool:
    """True if all workers share the same socket (no SO_REUSEPORT)."""
    if len(sockets) < 2:
        return False
    first_id = id(sockets[0])
    return all(id(s) == first_id for s in sockets)


class ConnectionQueue(queue.Queue[tuple[socket.socket, object]]):
    """Make a nonempty queue readable alongside parked client sockets.

    Queue calls both hooks under its mutex. A single byte represents the
    nonempty state, regardless of backlog size or competing consumers.
    """

    def __init__(self) -> None:
        super().__init__()
        self.reader, self._writer = socket.socketpair()

    def _put(self, item: tuple[socket.socket, object]) -> None:
        super()._put(item)
        if self._qsize() == 1:
            self._writer.sendall(b"1")

    def _get(self) -> tuple[socket.socket, object]:
        item = super()._get()
        if self._qsize() == 0:
            self.reader.recv(1)
        return item

    def close(self) -> None:
        self.reader.close()
        self._writer.close()


class AcceptDistributor:
    """Single thread that accepts connections and feeds a shared queue.

    Used when SO_REUSEPORT is unavailable (macOS, Windows). Avoids
    thundering herd where all workers block on accept() on the same fd.

    All SyncWorkers pull from the same shared queue so the first idle
    worker handles the next connection — no head-of-line blocking.

    """

    __slots__ = (
        "_config",
        "_conn_queue",
        "_drain_event",
        "_ext_shutdown",
        "_logger",
        "_sock",
        "_ssl_context",
    )

    def __init__(
        self,
        sock: socket.socket,
        conn_queue: queue.Queue[tuple[socket.socket, object]],
        *,
        config: ServerConfig | None = None,
        shutdown_event: threading.Event | None = None,
        drain_event: threading.Event | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._sock = sock
        self._config = config
        self._conn_queue = conn_queue
        self._ext_shutdown = shutdown_event
        self._drain_event = drain_event
        self._ssl_context = ssl_context
        self._logger = logging.getLogger("pounce.accept_distributor")

    def run(self) -> None:
        """Accept connections and enqueue for workers until shutdown."""
        self._sock.setblocking(True)
        accept_poll_interval = 0.25

        while not (self._ext_shutdown and self._ext_shutdown.is_set()):
            self._sock.settimeout(accept_poll_interval)
            try:
                conn, addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._ext_shutdown and self._ext_shutdown.is_set():
                    break
                raise

            conn.setblocking(True)
            if conn.family in (socket.AF_INET, socket.AF_INET6):
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if self._ssl_context:
                try:
                    conn = self._ssl_context.wrap_socket(conn, server_side=True)
                except ssl.SSLError:
                    conn.close()
                    continue

            # Drain (issue #101): once draining, never add a new connection to
            # the shared queue (it would be orphaned at process exit). Answer
            # the client with a bounded, actionable 503 and close.
            if self._drain_event is not None and self._drain_event.is_set():
                if self._config is None:
                    write_drain_503_sync(conn)
                else:
                    write_drain_response_sync(
                        conn,
                        self._config,
                        worker_id=0,
                        active_connections=0,
                    )
                with contextlib.suppress(OSError):
                    conn.close()
                continue

            self._conn_queue.put((conn, addr))
