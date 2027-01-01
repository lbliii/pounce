"""Integration tests: Unix-socket peer credentials in the ASGI scope (pounce#334).

Runs a real server on a Unix socket in the async and sync worker modes. The
rejection case uses a real peer: uds_allowed_uids is set to a uid that is not
this process's, so no uid is faked.
"""

import contextlib
import json
import logging
import os
import socket
import tempfile
import threading
import time

import pytest

from pounce.net.listener import peer_credentials_supported
from pounce.testing import TestServer

pytestmark = [
    pytest.mark.skipif(
        not (hasattr(socket, "AF_UNIX") and peer_credentials_supported()),
        reason="platform has no Unix-socket peer-credential API (Linux and macOS only)",
    ),
    pytest.mark.timeout(30),
]

MODES = ["async", "sync"]


class _PeerApp:
    """Echo scope["extensions"].get("pounce.peer") as JSON; count calls."""

    def __init__(self) -> None:
        self.calls = 0
        self._lock = threading.Lock()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] not in ("http", "websocket"):
            return  # pounce.worker.* hook scopes
        with self._lock:
            self.calls += 1
        payload = json.dumps(
            {
                "peer": scope.get("extensions", {}).get("pounce.peer"),
                "client": list(scope["client"]),
            }
        ).encode()
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": payload.decode()})
            await send({"type": "websocket.close"})
            return
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})


@pytest.fixture
def sock_path():
    # Short path: AF_UNIX paths are limited to about 104 bytes on macOS.
    path = os.path.join(tempfile.gettempdir(), f"pp-{os.getpid()}-{time.monotonic_ns() % 10**8}")
    yield path
    if os.path.exists(path):
        os.unlink(path)


def _connect(path: str) -> socket.socket:
    deadline = time.monotonic() + 5
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        try:
            s.connect(path)
            return s
        except OSError:
            s.close()
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _recv_all(s: socket.socket) -> bytes:
    chunks = []
    while True:
        try:
            data = s.recv(65536)
        except ConnectionResetError:
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


_GET = b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"


def _http_unix(path: str) -> dict:
    s = _connect(path)
    try:
        s.sendall(_GET)
        raw = _recv_all(s)
    finally:
        s.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    assert b" 200 " in head.split(b"\r\n", 1)[0], raw
    return json.loads(body)


@pytest.mark.parametrize("mode", MODES)
def test_unix_peer_in_scope(mode: str, sock_path: str) -> None:
    app = _PeerApp()
    with TestServer(app, uds=sock_path, worker_mode=mode):
        data = _http_unix(sock_path)
    peer = data["peer"]
    assert peer is not None
    assert peer["uid"] == os.geteuid()
    assert peer["gid"] == os.getegid()
    assert peer["pid"] is None or peer["pid"] == os.getpid()
    assert isinstance(peer["pid"], int)  # Linux and macOS both report it
    # scope["client"] keeps its ASGI (host, port) shape.
    assert len(data["client"]) == 2


@pytest.mark.parametrize("mode", MODES)
def test_tcp_has_no_peer(mode: str) -> None:
    app = _PeerApp()
    with TestServer(app, worker_mode=mode) as srv:
        s = socket.create_connection((srv.host, srv.port), timeout=5)
        try:
            s.sendall(_GET)
            raw = _recv_all(s)
        finally:
            s.close()
    body = raw.partition(b"\r\n\r\n")[2]
    assert json.loads(body)["peer"] is None


@pytest.mark.parametrize("mode", MODES)
def test_allowlist_with_own_uid_serves(mode: str, sock_path: str) -> None:
    app = _PeerApp()
    with TestServer(
        app, uds=sock_path, worker_mode=mode, uds_allowed_uids=frozenset({os.geteuid()})
    ):
        data = _http_unix(sock_path)
    assert data["peer"]["uid"] == os.geteuid()
    assert app.calls == 1


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.mark.parametrize("mode", MODES)
def test_allowlist_without_own_uid_closes_before_app(mode: str, sock_path: str) -> None:
    app = _PeerApp()
    handler = _Collect()
    net_logger = logging.getLogger("pounce.net")
    net_logger.addHandler(handler)
    try:
        with TestServer(
            app,
            uds=sock_path,
            worker_mode=mode,
            uds_allowed_uids=frozenset({os.geteuid() + 1}),
        ):
            s = _connect(sock_path)
            try:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    s.sendall(_GET)
                raw = _recv_all(s)
            finally:
                s.close()
            # A follow-up connection is refused the same way.
            s2 = _connect(sock_path)
            try:
                assert _recv_all(s2) == b""
            finally:
                s2.close()
    finally:
        net_logger.removeHandler(handler)
    assert raw == b""
    assert app.calls == 0
    assert any("uid not in uds_allowed_uids" in m for m in handler.messages)


def _ws_text(path: str) -> dict:
    s = _connect(path)
    try:
        s.sendall(
            b"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            b"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(4096)
            assert chunk, buf
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        assert b" 101 " in head.split(b"\r\n", 1)[0], head
        while len(rest) < 2:
            rest += s.recv(4096)
        assert rest[0] & 0x0F == 0x1  # text frame
        length = rest[1] & 0x7F
        offset = 2
        if length == 126:
            while len(rest) < 4:
                rest += s.recv(4096)
            length = int.from_bytes(rest[2:4], "big")
            offset = 4
        while len(rest) < offset + length:
            rest += s.recv(4096)
        return json.loads(rest[offset : offset + length])
    finally:
        s.close()


@pytest.mark.parametrize("mode", MODES)
def test_websocket_scope_carries_peer(mode: str, sock_path: str) -> None:
    pytest.importorskip("wsproto")
    app = _PeerApp()
    with TestServer(app, uds=sock_path, worker_mode=mode):
        data = _ws_text(sock_path)
    assert data["peer"]["uid"] == os.geteuid()


def test_embedded_mode_reports_peer(sock_path: str) -> None:
    import pounce

    app = _PeerApp()
    with pounce.embedded(app, uds=sock_path, uds_allowed_uids=frozenset({os.geteuid()})):
        data = _http_unix(sock_path)
    assert data["peer"]["uid"] == os.geteuid()
