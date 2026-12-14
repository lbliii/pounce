"""Synchronous worker startup, retirement and socket ownership contracts."""

import asyncio
import queue
import selectors
import socket
import ssl
import threading
from unittest.mock import MagicMock

import pytest

from pounce import ServerConfig
from pounce.async_pool import AsyncPool, StreamingHandoff
from pounce.lifecycle import BufferedCollector, StreamClosed
from pounce.sync_worker import SyncWorker
from pounce.worker import Worker


async def _unused(scope, receive, send):
    pytest.fail("Connection dispatched unexpectedly")


def test_rollback_preserves_preaccepted_connection_for_replacement():
    stop = threading.Event()
    statuses = queue.Queue()
    gate = threading.Event()
    gate.set()
    pending = queue.Queue()
    hooks = []

    async def app(scope, receive, send):
        hooks.append((scope["type"], scope.get("reason")))
        assert await receive() == {"type": "http.disconnect"}
        await send({"type": "ignored"})

    worker = SyncWorker(ServerConfig(), app, None, conn_queue=pending, shutdown_event=stop)
    worker.prepare_replacement(statuses, gate)
    worker.start_draining()
    conn, peer = socket.socketpair()
    with conn, peer:
        pending.put((conn, ("localhost", 1)))
        worker.run()
        assert pending.get_nowait()[0] is conn
        assert conn.fileno() != -1
    assert statuses.get_nowait() == ("prepared", 0, None)
    assert statuses.empty()
    assert not stop.is_set()
    assert hooks == [
        ("pounce.worker.startup", None),
        ("pounce.worker.draining", "reload"),
        ("pounce.worker.shutdown", None),
    ]


@pytest.mark.parametrize("worker_type", [SyncWorker, Worker])
async def test_startup_timeout_cancels_hook_before_return(worker_type, caplog):
    cleanup = asyncio.Event()

    async def app(scope, receive, send):
        try:
            await asyncio.Event().wait()
        finally:
            cleanup.set()

    config = ServerConfig(startup_timeout=0.05)
    with socket.socket() as listener:
        worker = worker_type(config, app, listener)
        assert not await worker._run_worker_startup_hook()
        assert cleanup.is_set()
        assert "timed out" in caplog.text


def test_replacement_startup_failure_does_not_stop_current_generation():
    async def fail(scope, receive, send):
        raise RuntimeError("startup fixture failure")

    stop = threading.Event()
    statuses = queue.Queue()
    worker = SyncWorker(
        ServerConfig(worker_startup_failure="shutdown"), fail, None, shutdown_event=stop
    )
    worker.prepare_replacement(statuses, threading.Event())
    worker.run()
    assert statuses.get_nowait()[0] == "error"
    assert not stop.is_set()


def test_final_shutdown_serves_queued_request_before_cleanup(caplog):
    pending = queue.Queue()
    shutdown = threading.Event()
    shutdown.set()
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["type"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b"done"})
        if scope["type"] in {"pounce.worker.draining", "pounce.worker.shutdown"}:
            raise RuntimeError("cleanup fixture failure")

    config = ServerConfig(access_log=False)
    worker = SyncWorker(config, app, None, conn_queue=pending, shutdown_event=shutdown)
    conn, peer = socket.socketpair()
    with conn, peer:
        peer.settimeout(1)
        peer.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        pending.put((conn, ("localhost", 1)))
        worker.run()
        wire = b"".join(iter(lambda: peer.recv(4096), b""))
    assert b"connection: close" in wire.lower()
    assert wire.endswith(b"done")
    assert "shutdown hook raised" in caplog.text
    assert calls == [
        "pounce.worker.startup",
        "http",
        "pounce.worker.draining",
        "pounce.worker.shutdown",
    ]
    assert worker.is_idle()


def test_shutdown_reaps_promoted_stream_before_worker_shutdown():
    shutdown = threading.Event()
    shutdown.set()
    pending = queue.Queue()
    order = []

    async def app(scope, receive, send):
        if scope["type"] == "http":
            try:
                await send({"type": "http.response.start", "status": 200})
                await send({"type": "http.response.body", "body": b"start", "more_body": True})
                await asyncio.Event().wait()
            finally:
                order.append("released")
        elif scope["type"] == "pounce.worker.shutdown":
            order.append("closed")

    config = ServerConfig(access_log=False, shutdown_timeout=0.1)
    pool = AsyncPool(config, app)
    worker = SyncWorker(
        config, app, None, async_pool=pool, conn_queue=pending, shutdown_event=shutdown
    )
    conn, peer = socket.socketpair()
    with conn, peer:
        peer.settimeout(1)
        peer.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        pending.put((conn, ("localhost", 1)))
        worker.run()
        assert b"start" in b"".join(iter(lambda: peer.recv(4096), b""))
    assert order == ["released", "closed"]
    assert worker.is_idle()
    assert not worker._live_streams


def test_accept_errors_only_suppressed_during_retirement():
    listener = MagicMock(spec=socket.socket)
    worker = SyncWorker(ServerConfig(), _unused, listener)
    listener.accept.side_effect = TimeoutError
    assert worker._accept_one() is None
    listener.accept.side_effect = OSError("listener closed")
    with pytest.raises(OSError, match="listener closed"):
        worker._accept_one()
    worker.start_draining()
    assert worker._accept_one() is None


def test_failed_tls_handshake_releases_accepted_socket():
    listener = MagicMock(spec=socket.socket)
    context = MagicMock(spec=ssl.SSLContext)
    context.wrap_socket.side_effect = ssl.SSLError("handshake failed")
    worker = SyncWorker(ServerConfig(), _unused, listener, ssl_context=context)
    conn, peer = socket.socketpair()
    with conn, peer:
        listener.accept.return_value = (conn, ("localhost", 1))
        assert worker._accept_one() is None
        assert conn.fileno() == -1


async def test_selector_without_descriptor_still_services_live_streams():
    ready = asyncio.Event()
    asyncio.get_running_loop().call_soon(ready.set)
    with selectors.SelectSelector() as selector:
        await SyncWorker._wait_with_streams(selector, 0.01)
    assert ready.is_set()


def test_partial_upload_exhausting_receive_buffer_returns_debug_guidance():
    worker = SyncWorker(ServerConfig(debug=True), _unused, None)
    worker._recv_buf = bytearray(100)
    conn, peer = socket.socketpair()
    with conn, peer:
        conn.settimeout(1)
        peer.settimeout(1)
        peer.sendall(
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 500\r\n\r\n".ljust(100, b"x")
        )
        assert worker._recv_request_fast(conn) == (None, b"")
        wire = peer.recv(4096)
        assert b"HTTP/1.1 413" in wire
        assert b"POUNCE_LIMIT_REQUEST_TOO_LARGE" in wire
        assert b"Hint:" in wire
        assert worker._recv_buf_len == 0


@pytest.mark.parametrize("action", ["complete", "error", "drain"])
async def test_handoff_records_one_terminal_reason(action):
    collector = BufferedCollector()

    async def app(scope, receive, send):
        assert (await receive())["body"] == b"hello"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        if action == "error":
            raise RuntimeError("stream fixture failure")
        if action == "drain":
            pool.request_shutdown()
        await send({"type": "http.response.body", "body": b""})

    pool = AsyncPool(ServerConfig(), app, lifecycle_collector=collector)
    scope = {"type": "http", "method": "POST", "path": "/stream", "raw_path": "/stream"}
    conn, peer = socket.socketpair()
    with conn, peer:
        peer.setblocking(False)
        await asyncio.wait_for(
            pool._handle_handoff_async(StreamingHandoff(conn, scope, b"hello", None)), 1
        )
        wire = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(peer, 4096), 1)
        assert b"first" in wire
        assert wire.count(b"HTTP/1.1") == 1
    assert [event.reason for event in collector.flush() if isinstance(event, StreamClosed)] == [
        action
    ]


async def test_lost_supervisor_drains_before_notifying_worker(monkeypatch, caplog):
    import os

    with socket.socket() as listener:
        worker = Worker(ServerConfig(), _unused, listener, drain_on_shutdown=True)
        worker._async_shutdown = asyncio.Event()
        monkeypatch.setattr(os, "getppid", lambda: os.getpid() + 1)
        await asyncio.wait_for(worker._bridge_shutdown(threading.Event()), 1)
        await asyncio.wait_for(worker._async_shutdown.wait(), 1)
        assert worker._draining
        assert "supervisor process" in caplog.text


async def test_retiring_pool_completes_already_queued_work_and_releases_slot():
    releases = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"admitted"})

    pool = AsyncPool(ServerConfig(shutdown_timeout=0.1), _unused)
    pool.set_app(app)
    pool.request_shutdown()
    conn, peer = socket.socketpair()
    with conn, peer:
        peer.setblocking(False)
        pool.accept_handoff(
            StreamingHandoff(
                conn,
                {"method": "GET", "path": "/"},
                b"",
                None,
                release=lambda: releases.append("done"),
            )
        )
        await asyncio.wait_for(pool._wait_for_handoff(), 1)
        await asyncio.wait_for(pool._serve(), 2)
        assert releases == ["done"]
        assert not pool._handoff_tasks
        wire = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(peer, 4096), 1)
        assert b"admitted" in wire


@pytest.mark.parametrize("timeout", [False, True])
async def test_finalizer_failure_is_logged_without_extending_shutdown(timeout, caplog):
    hooks = []

    async def app(scope, receive, send):
        hooks.append(scope["type"])
        if timeout:
            await asyncio.Event().wait()
        raise RuntimeError("cleanup fixture failure")

    with socket.socket() as listener:
        worker = Worker(ServerConfig(), app, listener)
        await worker.finish_shutdown(asyncio.get_running_loop().time() + 0.05)
    assert hooks == ["pounce.worker.shutdown"]
    assert ("remaining drain budget" if timeout else "shutdown hook raised") in caplog.text


async def test_drain_notification_tolerates_already_closed_event_loop():
    with socket.socket() as listener:
        worker = Worker(ServerConfig(), _unused, listener)
        worker._async_shutdown = asyncio.Event()
        worker._loop = asyncio.new_event_loop()
        worker._loop.close()
        worker.start_draining()
        assert worker._draining
        assert not worker._async_shutdown.is_set()


@pytest.mark.parametrize("peer_admitted", [True, False])
def test_unix_connection_resets_peer_context_on_retirement(monkeypatch, peer_admitted):
    from pounce import sync_worker
    from pounce.asgi import connection_peer

    peer = MagicMock()
    peer.as_scope.return_value = {"pid": 5, "uid": 20, "gid": 25}
    monkeypatch.setattr(sync_worker, "admit_unix_peer", lambda conn, config: (peer_admitted, peer))
    worker = SyncWorker(ServerConfig(uds="/tmp/local.sock"), _unused, None)
    original = connection_peer()
    conn, client = socket.socketpair()
    with conn, client, asyncio.Runner() as runner:
        session = worker._connection_session(conn, ("unix", 0), runner, park_first=True)
        if peer_admitted:
            next(session)
            assert connection_peer() == peer.as_scope.return_value
            assert not worker.is_idle()
            session.close()
        else:
            assert list(session) == []
        assert conn.fileno() == -1
        assert worker.is_idle()
        assert connection_peer() is original
