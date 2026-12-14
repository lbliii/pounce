"""Wire contracts for live stream promotion and admission."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from pounce._types import ASGIApp, Receive, Scope, Send
from pounce.async_pool import AsyncPool, StreamingHandoff
from pounce.config import ServerConfig
from pounce.net.listener import create_listener
from pounce.sync_worker import SyncWorker


@contextmanager
def _serve(app: ASGIApp) -> Iterator[tuple[tuple[str, int], SyncWorker]]:
    config = ServerConfig(
        host="127.0.0.1", port=0, access_log=False, shutdown_timeout=1, write_timeout=0.2
    )
    pool = AsyncPool(config, app)
    with create_listener(config) as listener:
        worker = SyncWorker(config, app, listener, async_pool=pool, max_connections=1)
        serving = threading.Thread(target=worker.run, daemon=True)
        streaming = threading.Thread(target=pool.run, daemon=True)
        streaming.start()
        serving.start()
        try:
            yield listener.getsockname(), worker
        finally:
            worker.start_draining()
            serving.join(3)
            pool.request_shutdown()
            streaming.join(3)
            assert not serving.is_alive()
            assert not streaming.is_alive()
            assert worker.is_idle()


def _read_until(sock: socket.socket, marker: bytes) -> bytes:
    data = b""
    while marker not in data:
        part = sock.recv(4096)
        assert part, data
        data += part
    return data


@pytest.mark.parametrize("interim", [False, True])
def test_late_stream_continues_original_post_once(interim: bool) -> None:
    writes: list[bytes] = []
    finished = threading.Event()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        await asyncio.sleep(0)
        writes.append((await receive())["body"])
        scope["state"]["posted"] = True
        task = asyncio.current_task()
        if interim:
            await send({"type": "http.response.start", "status": 103, "headers": []})
        await send({"type": "http.response.start", "status": 201, "headers": [(b"x-id", b"one")]})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        await asyncio.sleep(0.01)
        assert asyncio.current_task() is task
        assert scope["state"]["posted"]
        await send({"type": "http.response.body", "body": b"last"})
        finished.set()

    with _serve(app) as (address, _), socket.create_connection(address, timeout=3) as client:
        client.sendall(b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\n\r\npost")
        wire = _read_until(client, b"last")
        assert wire.count(b"HTTP/1.1 103") == int(interim)
        assert wire.count(b"HTTP/1.1 201") == 1
        assert b"x-id: one" in wire.lower()
        assert wire.index(b"first") < wire.index(b"last")
        assert finished.wait(1)
    assert writes == [b"post"]


@pytest.mark.parametrize("advertise", [False, True])
def test_admission_survives_handoff_until_peer_disconnect(advertise: bool) -> None:
    released = threading.Event()
    subscriptions: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        await receive()
        await send({"type": "http.response.start", "status": 200})
        if scope["path"] != "/events":
            await send({"type": "http.response.body", "body": b"recovered"})
            return
        subscriptions.append(scope["path"])
        try:
            await send({"type": "http.response.body", "body": b"ready", "more_body": True})
            await asyncio.Event().wait()
        finally:
            released.set()

    request = b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
    with _serve(app) as (address, worker):
        with socket.create_connection(address, timeout=3) as client:
            header = b"Accept: text/event-stream\r\n" if advertise else b""
            client.sendall(b"GET /events HTTP/1.1\r\nHost: localhost\r\n" + header + b"\r\n")
            _read_until(client, b"ready")
            with socket.create_connection(address, timeout=3) as other:
                other.sendall(request)
                _read_until(other, b"HTTP/1.1 503")
            assert not released.is_set()
            assert not worker.is_idle()
        assert released.wait(2)
        deadline = time.monotonic() + 1
        while not worker.is_idle() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert worker.is_idle()
        with socket.create_connection(address, timeout=3) as other:
            other.sendall(request)
            _read_until(other, b"recovered")
    assert subscriptions == ["/events"]


def test_handoff_cancelled_before_start_releases_once() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        pytest.fail("Cancelled handoff reached ASGI")

    async def cancel() -> None:
        releases: list[int] = []
        pool = AsyncPool(ServerConfig(), app)
        conn, peer = socket.socketpair()
        with conn, peer:
            request = StreamingHandoff(conn, {}, b"", None, release=lambda: releases.append(1))
            pool._start_handoff(request)
            task = next(iter(pool._handoff_tasks))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert releases == [1]
            assert conn.fileno() == -1

    asyncio.run(cancel())


@pytest.mark.parametrize("advertise", [False, True])
def test_unresponsive_reader_cannot_hold_slot_after_write_timeout(advertise: bool) -> None:
    """A TCP peer may leave its connection open while refusing further reads."""
    released = threading.Event()
    completed = threading.Event()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        await receive()
        try:
            await send({"type": "http.response.start", "status": 200})
            chunk = b"x" * 65536
            for _ in range(256):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            completed.set()
        finally:
            released.set()

    with _serve(app) as (address, worker), socket.socket() as client:
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        client.settimeout(3)
        client.connect(address)
        header = b"Accept: text/event-stream\r\n" if advertise else b""
        client.sendall(b"GET /events HTTP/1.1\r\nHost: localhost\r\n" + header + b"\r\n")
        assert released.wait(2)
        assert not completed.is_set()
        deadline = time.monotonic() + 1
        while not worker.is_idle() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert worker.is_idle()
