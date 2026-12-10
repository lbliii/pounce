"""In-process embedded server acceptance tests (issue #332)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from pounce import LifespanError, embedded

_GET = b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"


async def _ok_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """Serve a tiny body after acknowledging lifespan and worker hooks."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
        return
    if scope["type"] != "http":
        return
    await receive()
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", b"2"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class _ReadyApp:
    """Record lifespan and worker startup before the first HTTP response."""

    def __init__(self) -> None:
        self.lifespan_started = False
        self.worker_started = False

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    self.lifespan_started = True
                    scope["state"]["booted"] = True
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        if kind == "pounce.worker.startup":
            self.worker_started = True
            return
        if kind in {"pounce.worker.draining", "pounce.worker.shutdown"}:
            return
        if kind != "http":
            return
        await receive()
        booted = bool((scope.get("state") or {}).get("booted"))
        body = b"ready" if self.lifespan_started and self.worker_started and booted else b"early"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _DrainAwareSSE:
    """Keep an SSE response open until ``pounce.worker.draining`` arrives."""

    def __init__(self) -> None:
        self._close_stream: asyncio.Event | None = None
        self.draining_reason: str | None = None

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        if kind == "pounce.worker.startup":
            return
        if kind == "pounce.worker.draining":
            self.draining_reason = str(scope.get("reason"))
            if self._close_stream is not None:
                self._close_stream.set()
            return
        if kind == "pounce.worker.shutdown":
            return
        if kind != "http":
            return
        await receive()
        self._close_stream = asyncio.Event()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": b"event: ready\ndata: 1\n\n",
                "more_body": True,
            }
        )
        await self._close_stream.wait()
        await send(
            {
                "type": "http.response.body",
                "body": b"event: pounce-close\ndata: window-close\n\n",
                "more_body": False,
            }
        )


async def _failed_lifespan(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """Report a lifespan startup failure with a caller-visible message."""
    if scope["type"] != "lifespan":
        return
    message = await receive()
    if message["type"] == "lifespan.startup":
        await send({"type": "lifespan.startup.failed", "message": "database is down"})


def _http(host: str, port: int, *, host_header: str | None = None, timeout: float = 2.0) -> bytes:
    header = host if host_header is None else host_header
    payload = (
        b"GET / HTTP/1.1\r\nHost: " + header.encode("ascii") + b"\r\nConnection: close\r\n\r\n"
    )
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        sock.close()


def _read_until(sock: socket.socket, marker: bytes, *, timeout: float = 2.0) -> bytes:
    sock.settimeout(0.2)
    data = b""
    deadline = time.monotonic() + timeout
    while marker not in data and time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        if not chunk:
            break
        data += chunk
    return data


def _fd_count() -> int:
    if os.path.isdir("/dev/fd"):
        return len(os.listdir("/dev/fd"))
    return len(os.listdir(f"/proc/{os.getpid()}/fd"))


def _thread_names() -> tuple[str, ...]:
    return tuple(sorted(thread.name for thread in threading.enumerate()))


def _embedded_threads() -> list[threading.Thread]:
    return [
        thread
        for thread in threading.enumerate()
        if thread.name == "pounce-embedded" and thread.is_alive()
    ]


def _assert_port_free(port: int) -> None:
    probe = socket.socket()
    probe.settimeout(0.5)
    try:
        with pytest.raises(ConnectionRefusedError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()
    rebound = socket.socket()
    try:
        rebound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        rebound.bind(("127.0.0.1", port))
    finally:
        rebound.close()


@pytest.mark.issue(332)
@pytest.mark.timeout(20)
def test_ready_waits_for_lifespan_and_worker_startup() -> None:
    app = _ReadyApp()
    server = embedded(app)
    before_int = signal.getsignal(signal.SIGINT)
    before_term = signal.getsignal(signal.SIGTERM)
    endpoint = server.start(timeout=5)
    try:
        assert signal.getsignal(signal.SIGINT) is before_int
        assert signal.getsignal(signal.SIGTERM) is before_term
        assert server._server is not None
        assert server._server._quiet is True
        assert server._server._install_signal_handlers is False
        assert server._server._drain_reason == "shutdown"
        assert endpoint == server.url
        response = _http(server.host, server.port)
        assert b"HTTP/1.1 200" in response
        assert b"\r\n\r\nready" in response
        assert app.lifespan_started is True
        assert app.worker_started is True
    finally:
        server.stop()
    assert _embedded_threads() == []


@pytest.mark.issue(332)
@pytest.mark.timeout(20)
def test_startup_failure_raises_the_original_error() -> None:
    from tests.startup_failure_app import app

    with pytest.raises(RuntimeError, match="required worker initialization failed") as caught:
        embedded(app).start(timeout=5)
    assert type(caught.value) is RuntimeError
    assert _embedded_threads() == []


@pytest.mark.issue(332)
@pytest.mark.timeout(20)
def test_lifespan_failure_raises_the_original_lifespan_error() -> None:
    with pytest.raises(LifespanError, match="database is down") as caught:
        embedded(_failed_lifespan).start(timeout=5)
    assert "timeout" not in str(caught.value).lower()
    assert _embedded_threads() == []


@pytest.mark.issue(332)
@pytest.mark.timeout(120)
def test_one_hundred_start_stop_cycles_leak_no_threads_fds_or_ports() -> None:
    def cycle() -> int:
        server = embedded(_ok_app)
        server.start(timeout=5)
        try:
            response = _http(server.host, server.port)
            assert b"HTTP/1.1 200" in response
            assert b"ok" in response
            return server.port
        finally:
            server.stop()

    cycle()
    before_fds = _fd_count()
    before_threads = _thread_names()
    last_port = 0
    for _ in range(100):
        last_port = cycle()
    assert _fd_count() == before_fds
    assert _thread_names() == before_threads
    assert _embedded_threads() == []
    _assert_port_free(last_port)


@pytest.mark.issue(332)
@pytest.mark.timeout(20)
def test_stop_finishes_open_sse_within_shutdown_timeout() -> None:
    shutdown_timeout = 3.0
    app = _DrainAwareSSE()
    server = embedded(
        app,
        shutdown_timeout=shutdown_timeout,
        shutdown_reason="window-close",
    )
    server.start(timeout=5)
    sock = socket.socket()
    tail: list[bytes] = []

    def _read_close() -> None:
        # Keep reading while stop() runs so the final SSE write can finish.
        tail.append(_read_until(sock, b"event: pounce-close", timeout=shutdown_timeout))

    try:
        sock.connect((server.host, server.port))
        sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n\r\n")
        prelude = _read_until(sock, b"event: ready")
        assert b"event: ready" in prelude
        reader = threading.Thread(target=_read_close, name="sse-reader", daemon=True)
        reader.start()
        started = time.monotonic()
        server.stop()
        elapsed = time.monotonic() - started
        reader.join(timeout=shutdown_timeout)
        assert elapsed < shutdown_timeout
        assert not reader.is_alive()
        body = prelude + b"".join(tail)
        assert b"event: pounce-close" in body
        assert app.draining_reason == "window-close"
    finally:
        sock.close()
        server.stop()


@pytest.mark.issue(332)
@pytest.mark.timeout(20)
def test_embedded_imports_no_kida_and_prints_no_banner() -> None:
    script = textwrap.dedent(
        """
        import socket
        import sys
        from urllib.parse import urlparse

        def _fail(reason: str) -> None:
            names = ", ".join(sorted(name for name in sys.modules if "kida" in name))
            raise SystemExit(f"{reason}: {names}")

        if "kida" in sys.modules:
            _fail("kida imported before pounce")
        import pounce
        if "kida" in sys.modules:
            _fail("kida imported by import pounce")

        async def app(scope, receive, send):
            if scope["type"] == "lifespan":
                while True:
                    message = await receive()
                    if message["type"] == "lifespan.startup":
                        await send({"type": "lifespan.startup.complete"})
                    elif message["type"] == "lifespan.shutdown":
                        await send({"type": "lifespan.shutdown.complete"})
                        return
                return
            if scope["type"] != "http":
                return
            await receive()
            body = b"ok"
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-length", b"2"),
                ],
            })
            await send({"type": "http.response.body", "body": body})

        server = pounce.embedded(app, log_level="info")
        endpoint = server.start(timeout=5)
        if "kida" in sys.modules:
            _fail("kida imported by start")
        parsed = urlparse(endpoint)
        sock = socket.create_connection((parsed.hostname, parsed.port), timeout=2)
        try:
            sock.sendall(b"GET / HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nConnection: close\\r\\n\\r\\n")
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        finally:
            sock.close()
        if b"200" not in data:
            raise SystemExit(data)
        server.stop()
        if "kida" in sys.modules:
            _fail("kida imported by stop")
        print("EMBEDDED_QUIET_OK")
        """
    )
    env = os.environ.copy()
    env["POUNCE_APP_NAME"] = "FuratenaSignageProbe"
    env["POUNCE_APP_TAGLINE"] = "tagline-probe"
    env["POUNCE_APP_VERSION"] = "9.9.9"
    env["POUNCE_SIGNAGE"] = "full"
    src = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    combined = completed.stdout + completed.stderr
    assert "EMBEDDED_QUIET_OK" in completed.stdout
    assert "FuratenaSignageProbe" not in combined
    assert "tagline-probe" not in combined
    assert "pounce v" not in combined
    assert "9.9.9" not in combined


@pytest.mark.timeout(20)
def test_allowed_hosts_rejects_other_host_headers() -> None:
    server = embedded(_ok_app, allowed_hosts=["App.Local"])
    server.start(timeout=5)
    try:
        good = _http(server.host, server.port, host_header="app.local")
        assert b"HTTP/1.1 200" in good
        with_port = _http(server.host, server.port, host_header=f"APP.LOCAL:{server.port}")
        assert b"HTTP/1.1 200" in with_port
        bad = _http(server.host, server.port, host_header="evil.example")
        assert b"HTTP/1.1 400" in bad
        assert b"Invalid Host header" in bad
        assert b"evil.example" not in bad
    finally:
        server.stop()


@pytest.mark.timeout(20)
def test_restart_serves_again_after_the_port_is_free() -> None:
    server = embedded(_ok_app)
    server.start(timeout=5)
    first_port = server.port
    try:
        assert b"ok" in _http(server.host, first_port)
    finally:
        server.stop()
    _assert_port_free(first_port)
    server.start(timeout=5)
    try:
        assert b"ok" in _http(server.host, server.port)
    finally:
        server.stop()


@pytest.mark.timeout(20)
def test_unix_socket_serves_and_unlinks_on_stop() -> None:
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("this platform has no Unix domain sockets")
    path = f"/tmp/pe-{os.getpid()}"
    if os.path.exists(path):
        os.unlink(path)
    server = embedded(_ok_app, uds=path)
    try:
        assert server.start(timeout=5) == path
        assert server.socket_path == path
        with pytest.raises(RuntimeError, match="Unix domain socket"):
            _ = server.url
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(2)
            sock.connect(path)
            sock.sendall(_GET)
            data = _read_until(sock, b"ok")
            assert b"HTTP/1.1 200" in data
            assert b"ok" in data
        finally:
            sock.close()
    finally:
        server.stop()
        if os.path.exists(path):
            os.unlink(path)
    assert not os.path.exists(path)
