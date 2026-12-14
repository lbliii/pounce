"""Socket-level fairness, admission and shutdown on loopback."""

import asyncio
import socket
import threading
import time
from contextlib import ExitStack, closing
from http.client import HTTPConnection

import pytest

from pounce import Receive, Scope, Send, ServerConfig, embedded
from pounce.accept_distributor import AcceptDistributor, ConnectionQueue
from pounce.sync_worker import SyncWorker
from tests.conftest import with_lifespan


@with_lifespan
async def _page(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    body = scope["path"].encode()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _read(client: HTTPConnection, path: str, status: int = 200) -> None:
    client.request("GET", path)
    response = client.getresponse()
    assert response.status == status
    payload = response.read()
    if status == 200:
        assert payload == path.encode()
    else:
        assert response.getheader("retry-after") == "5"


@pytest.mark.parametrize("distributed", [False, True])
def test_idle_and_speculative_sockets_release_sync_worker(distributed: bool) -> None:
    config = ServerConfig(
        header_timeout=8,
        keep_alive_timeout=8,
        max_requests_per_connection=2,
        compression=False,
        access_log=False,
        shutdown_timeout=1,
    )
    stop = threading.Event()
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        shared = None
        threads = []
        if distributed:
            shared = stack.enter_context(closing(ConnectionQueue()))
            distributor = AcceptDistributor(listener, shared, shutdown_event=stop)
            threads.append(threading.Thread(target=distributor.run, daemon=True))
        worker = SyncWorker(
            config,
            _page,
            None if distributed else listener,
            conn_queue=shared,
            max_connections=3,
            shutdown_event=stop,
        )
        threads.append(threading.Thread(target=worker.run, daemon=True))
        for thread in threads:
            thread.start()
        try:
            with ExitStack() as clients:

                def connect() -> HTTPConnection:
                    return clients.enter_context(
                        closing(HTTPConnection(*listener.getsockname(), timeout=2))
                    )

                speculative = connect()
                speculative.connect()
                first, second = connect(), connect()
                _read(first, "/one")
                original = first.sock
                assert original is not None
                _read(second, "/two")
                _read(connect(), "/busy", 503)
                _read(speculative, "/three")
                _read(first, "/four")
                # The second response owns the per-connection request limit.
                assert first.sock is None
                assert original.fileno() == -1
                assert second.sock is not None
                stop.set()
                for thread in threads:
                    thread.join(3)
                    assert not thread.is_alive()
                assert worker.is_idle()
        finally:
            stop.set()
            for thread in threads:
                thread.join(3)


def test_admission_releases_capacity_after_peer_close() -> None:
    with (
        embedded(_page, max_connections=1) as server,
        closing(HTTPConnection(server.host, server.port, timeout=2)) as first,
        closing(HTTPConnection(server.host, server.port, timeout=2)) as second,
    ):
        _read(first, "/one")
        _read(second, "/busy", 503)
        _read(first, "/reuse")
        first.close()
        deadline = time.monotonic() + 2
        while True:
            second.request("GET", "/recovered")
            response = second.getresponse()
            payload = response.read()
            if response.status == 200:
                assert payload == b"/recovered"
                break
            assert response.status == 503
            assert time.monotonic() < deadline
            time.sleep(0.01)


def test_drain_retires_idle_socket_and_shares_cleanup_budget() -> None:
    shutdown_started = threading.Event()
    lifespan_stopped = threading.Event()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.shutdown":
            shutdown_started.set()
            await asyncio.sleep(5)
        elif scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            lifespan_stopped.set()
            await send({"type": "lifespan.shutdown.complete"})
        elif scope["type"] == "http":
            await _page(scope, receive, send)

    with (
        embedded(app, shutdown_timeout=0.3, keep_alive_timeout=8) as server,
        closing(HTTPConnection(server.host, server.port, timeout=2)) as client,
    ):
        _read(client, "/one")
        assert client.sock is not None
        server.stop(timeout=1.5)
        assert client.sock.recv(1) == b""
        assert shutdown_started.is_set()
        assert lifespan_stopped.is_set()
