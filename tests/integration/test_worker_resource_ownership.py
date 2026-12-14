"""Exercise real listener handoff with resources that belong to one event loop."""

import asyncio
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest

from pounce._runtime import WorkerMode
from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.embedded import embedded
from pounce.net.listener import create_listener
from pounce.supervisor import Supervisor
from pounce.worker import Worker

pytestmark = pytest.mark.integration


def _get(listener: socket.socket, path: str = "/") -> bytes:
    host, port = listener.getsockname()
    client = HTTPConnection(host, port, timeout=3)
    try:
        client.request("GET", path, headers={"Connection": "close"})
        response = client.getresponse()
        assert response.status == 200
        return response.read()
    finally:
        client.close()


class _LoopClient:
    """Record violations because the server deliberately logs shutdown errors."""

    def __init__(self, generation: int) -> None:
        self.loop = asyncio.get_running_loop()
        self.generation = generation
        self.closed = False
        self.history: list[str] = []

    def record(self, event: str) -> None:
        if self.closed or asyncio.get_running_loop() is not self.loop:
            self.history.append("invalid use")
        self.history.append(event)
        self.closed = event == "closed"


def test_reload_holds_old_listener_until_ready_and_preserves_inflight_work() -> None:
    clients: dict[int, _LoopClient] = {}
    active, finish = threading.Event(), threading.Event()
    initializing, ready, retiring = threading.Event(), threading.Event(), threading.Event()
    local = threading.local()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.startup":
            generation = scope["generation"]
            local.client = clients[generation] = _LoopClient(generation)
            if generation == 1:
                initializing.set()
                while not ready.is_set():
                    await asyncio.sleep(0.005)
            return
        client: _LoopClient = local.client
        if scope["type"] == "pounce.worker.draining":
            client.record(scope["reason"])
            retiring.set()
        elif scope["type"] == "pounce.worker.shutdown":
            client.record(
                "closed" if scope["generation"] == client.generation else "wrong generation"
            )
        elif scope["type"] == "http":
            client.record(scope["path"])
            if scope["path"] == "/active":
                active.set()
                while not finish.is_set():
                    await asyncio.sleep(0.005)
                client.record("finished")
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": str(client.generation).encode()})

    config = ServerConfig(port=0, workers=1, worker_mode="async", shutdown_timeout=4)
    sup = Supervisor(config, app, mode=WorkerMode.THREAD)
    with create_listener(config) as sock, ThreadPoolExecutor(max_workers=2) as pool:
        sup._sockets = [sock]
        sup._spawn_worker(0)
        try:
            sup._await_initial_workers_ready()
            request = pool.submit(_get, sock, "/active")
            assert active.wait(2)
            reload_future = pool.submit(sup.graceful_reload)
            assert initializing.wait(2)
            assert _get(sock, "/initializing") == b"0"
            assert not retiring.is_set()
            ready.set()
            assert retiring.wait(2)
            assert _get(sock, "/replacement") == b"1"
            finish.set()
            assert request.result(timeout=2) == b"0"
            reload_future.result(timeout=3)
        finally:
            finish.set()
            ready.set()
            sup._drain()
    assert clients[0].history == ["/active", "/initializing", "reload", "finished", "closed"]
    assert clients[1].history == ["/replacement", "shutdown", "closed"]
    assert all(client.loop.is_closed() for client in clients.values())


@pytest.mark.parametrize("mode", ["async", "sync"])
def test_strict_replacement_failure_leaves_old_generation_healthy(mode: str) -> None:
    fail = threading.Event()
    fail.set()
    local = threading.local()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.startup":
            local.generation = scope["generation"]
            if local.generation and fail.is_set():
                raise RuntimeError("replacement refused initialization")
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": str(local.generation).encode()})

    config = ServerConfig(
        port=0,
        workers=1,
        worker_mode=mode,
        worker_startup_failure="shutdown",
        startup_timeout=2,
        shutdown_timeout=2,
    )
    sup = Supervisor(config, app, mode=WorkerMode.THREAD)
    with create_listener(config) as sock:
        sup._sockets = [sock]
        if sup._uses_sync_infrastructure():
            sup._setup_sync_infrastructure()
        sup._spawn_worker(0)
        try:
            sup._await_initial_workers_ready()
            sup.graceful_reload()
            assert not sup._shutdown_event.is_set()
            assert _get(sock) == b"0"
            fail.clear()
            sup.graceful_reload()
            assert _get(sock) == b"1"
        finally:
            sup._drain()


@pytest.mark.asyncio
async def test_listener_error_unwinds_worker_resources_on_startup_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        events.append((scope["type"], scope["generation"], asyncio.get_running_loop()))

    async def fail_listen(self: Worker) -> asyncio.Server:
        raise OSError("listener failed")

    monkeypatch.setattr(Worker, "_listen", fail_listen)
    loop = asyncio.get_running_loop()
    with socket.socket() as sock, pytest.raises(OSError, match="listener failed"):
        await Worker(ServerConfig(), app, sock, generation=7)._serve()
    assert events == [("pounce.worker.startup", 7, loop), ("pounce.worker.shutdown", 7, loop)]


def test_cooperative_shutdown_hook_shares_drain_deadline() -> None:
    closing = threading.Event()
    closed = threading.Event()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.shutdown":
            closing.set()
            try:
                await asyncio.sleep(3)
            finally:
                closed.set()

    config = ServerConfig(port=0, workers=1, worker_mode="async", shutdown_timeout=0.2)
    sup = Supervisor(config, app, mode=WorkerMode.THREAD)
    with create_listener(config) as sock:
        sup._sockets = [sock]
        sup._spawn_worker(0)
        try:
            sup._await_initial_workers_ready()
            started = time.monotonic()
            worker = sup._handles[0].worker
            assert worker is not None
            worker.start_draining()
            assert closing.wait(1)
            assert closed.wait(1)
            assert time.monotonic() - started < 1.5
        finally:
            sup._drain()


def test_partial_upload_releases_request_before_worker_shutdown() -> None:
    started = threading.Event()
    events: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            assert (await receive())["body"] == b"a"
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                events.append("request finished")
        if scope["type"] == "pounce.worker.shutdown":
            events.append("worker closed")

    server = embedded(app, shutdown_timeout=0.15)
    server.start(timeout=3)
    try:
        with socket.create_connection((server.host, server.port), timeout=2) as client:
            client.sendall(b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\n\r\na")
            assert started.wait(2)
            server.stop(timeout=2)
    finally:
        server.stop(timeout=2)
    assert events == ["request finished", "worker closed"]
