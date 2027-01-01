"""Parse-policy parity across async and sync workers.

The default single worker is async. Multi-worker ``worker_mode='sync'``
uses the same request-head parser. Every worker type must reject the same
smuggling and limit cases with the same status, error code, and connection close.

``TestServer`` forces ``workers=1``, which always takes the single async
path, so these tests start ``Server`` directly.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress

import pytest

from pounce._types import ASGIApp, Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.net.listener import create_listeners
from pounce.server import Server
from pounce.supervisor import Supervisor
from tests.conftest import _wait_for_ready, with_lifespan

_TIMEOUT = 3.0

_WORKER_CASES = [
    pytest.param({"workers": 1, "worker_mode": "async"}, id="async-single"),
    pytest.param({"workers": 2, "worker_mode": "async"}, id="async-multi"),
    pytest.param({"workers": 2, "worker_mode": "sync"}, id="sync"),
]


@with_lifespan
async def _ok_app(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


@contextmanager
def _serve(
    app: ASGIApp,
    *,
    workers: int = 1,
    worker_mode: str = "async",
    max_headers: int = 100,
    max_header_size: int = 65_536,
) -> Iterator[tuple[str, int]]:
    config = ServerConfig(
        host="127.0.0.1",
        port=0,
        workers=workers,
        worker_mode=worker_mode,
        max_headers=max_headers,
        max_header_size=max_header_size,
        access_log=False,
        log_level="warning",
        reload=False,
    )
    if workers == 1:
        server = Server(config, app)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        if not server._started_event.wait(timeout=5.0):
            server.shutdown()
            thread.join(timeout=2.0)
            raise RuntimeError("server failed to start")
        addr = server.bound_addr
        if addr is None:
            server.shutdown()
            thread.join(timeout=2.0)
            raise RuntimeError("server started without a bound address")
        try:
            yield addr
        finally:
            server.shutdown()
            thread.join(timeout=5.0)
        return

    sockets = create_listeners(config, workers, shared=True)
    addr = sockets[0].getsockname()
    supervisor = Supervisor(config, app, mode="thread")
    thread = threading.Thread(target=supervisor.run, args=(sockets,), daemon=True)
    thread.start()
    try:
        _wait_for_ready(addr)
        yield addr
    finally:
        supervisor.shutdown()
        thread.join(timeout=5.0)
        for sock in sockets:
            with suppress(OSError):
                sock.close()


def _header_value(response: bytes, name: bytes) -> bytes | None:
    head, _, _ = response.partition(b"\r\n\r\n")
    for line in head.split(b"\r\n")[1:]:
        key, sep, val = line.partition(b":")
        if sep and key.strip().lower() == name.lower():
            return val.strip()
    return None


def _exchange(addr: tuple[str, int], request: bytes) -> tuple[bytes, bool]:
    """Send *request* and return ``(response, connection_closed)``."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(_TIMEOUT)
    try:
        sock.connect(addr)
        sock.sendall(request)
        response = b""
        closed = False
        while True:
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                break
            if not chunk:
                closed = True
                break
            response += chunk
        return response, closed
    finally:
        sock.close()


def _many_headers_request(extra_headers: int) -> bytes:
    lines = [b"GET / HTTP/1.1", b"Host: localhost"]
    lines.extend(f"X-H-{i}: v{i}".encode() for i in range(extra_headers))
    return b"\r\n".join(lines) + b"\r\n\r\n"


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_cl_te_smuggling_rejected_on_every_worker(server_kwargs: dict[str, object]) -> None:
    raw = (
        b"POST / HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"Content-Length: 6\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"\r\n"
        b"5\r\nhello\r\n0\r\n\r\n"
    )
    with _serve(_ok_app, **server_kwargs) as addr:
        response, closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 400"), response[:80]
    assert _header_value(response, b"x-pounce-error-code") == b"POUNCE_PARSE_SMUGGLING_CL_TE"
    assert closed, "smuggling rejection must close the connection"


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
@pytest.mark.parametrize(
    ("content_length", "body"),
    [
        (b"+5", b"hello"),
        (b"1_0", b"0123456789"),
        (b"+0", b""),
        (b"-0", b""),
    ],
)
def test_non_digit_content_length_rejected_on_every_worker(
    server_kwargs: dict[str, object],
    content_length: bytes,
    body: bytes,
) -> None:
    raw = (
        b"POST / HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"Content-Length: " + content_length + b"\r\n"
        b"\r\n" + body
    )
    with _serve(_ok_app, **server_kwargs) as addr:
        response, closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 400"), response[:80]
    code = _header_value(response, b"x-pounce-error-code")
    assert code in {
        b"POUNCE_PARSE_BAD_CONTENT_LENGTH",
        b"POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
        b"POUNCE_PARSE_H11_REJECTED",
    }, response
    assert closed, "invalid Content-Length rejection must close the connection"


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_ows_padded_content_length_accepted_on_every_worker(
    server_kwargs: dict[str, object],
) -> None:
    raw = (
        b"POST / HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"Content-Length:  5 \r\n"
        b"Connection: close\r\n"
        b"\r\n"
        b"hello"
    )
    with _serve(_ok_app, **server_kwargs) as addr:
        response, _closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 200"), response[:80]


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_too_many_headers_rejected_on_every_worker(server_kwargs: dict[str, object]) -> None:
    # Host + 150 extra fields = 151 headers, above the default max_headers=100.
    raw = _many_headers_request(150)
    with _serve(_ok_app, max_headers=100, **server_kwargs) as addr:
        response, closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 400"), response[:80]
    assert _header_value(response, b"x-pounce-error-code") == b"POUNCE_PARSE_TOO_MANY_HEADERS"
    assert closed, "header-limit rejection must close the connection"


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_max_headers_boundary_accepted_on_every_worker(server_kwargs: dict[str, object]) -> None:
    # Host + Connection + 98 extra fields = 100 headers.
    raw = _many_headers_request(98).replace(
        b"Host: localhost\r\n",
        b"Host: localhost\r\nConnection: close\r\n",
        1,
    )
    with _serve(_ok_app, max_headers=100, **server_kwargs) as addr:
        response, _closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 200"), response[:80]


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_oversized_headers_rejected_on_every_worker(server_kwargs: dict[str, object]) -> None:
    raw = (
        b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Pad: "
        + b"A" * 300
        + b"\r\nConnection: close\r\n\r\n"
    )
    with _serve(_ok_app, max_header_size=128, **server_kwargs) as addr:
        response, closed = _exchange(addr, raw)

    assert response.startswith(b"HTTP/1.1 400"), response[:80]
    assert _header_value(response, b"x-pounce-error-code") == b"POUNCE_PARSE_HEADERS_TOO_LARGE"
    assert closed, "header-size rejection must close the connection"


# Shared conformance table: every worker type must agree on status and code.
_CONFORMANCE_CASES: list[tuple[str, bytes, bytes, bytes | None]] = [
    (
        "simple-get",
        b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
        b"200",
        None,
    ),
    (
        "post-content-length",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello",
        b"200",
        None,
    ),
    (
        "no-colon",
        b"GET / HTTP/1.1\r\nHost: localhost\r\nBadHeader\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_HEADER_LINE",
    ),
    (
        "obs-fold",
        b"GET / HTTP/1.1\r\nHost: localhost\r\n X-Fold: yes\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_OBS_FOLD",
    ),
    (
        "space-before-colon",
        b"GET / HTTP/1.1\r\nHost : localhost\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_HEADER_NAME",
    ),
    (
        "missing-host",
        b"GET / HTTP/1.1\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_MISSING_HOST",
    ),
    (
        "cl-plus",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: +5\r\nConnection: close\r\n\r\nhello",
        b"400",
        b"POUNCE_PARSE_BAD_CONTENT_LENGTH",
    ),
    (
        "cl-underscore",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1_0\r\nConnection: close\r\n\r\nxxxxxxxxxx",
        b"400",
        b"POUNCE_PARSE_BAD_CONTENT_LENGTH",
    ),
    (
        "cl-ows",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length:  5 \r\nConnection: close\r\n\r\nhello",
        b"200",
        None,
    ),
    (
        "cl-empty",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length:\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_CONTENT_LENGTH",
    ),
    (
        "cl-negative",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: -5\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
    ),
    (
        "duplicate-cl-differing",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nContent-Length: 6\r\nConnection: close\r\n\r\nhello!",
        b"400",
        b"POUNCE_PARSE_DUPLICATE_CONTENT_LENGTH",
    ),
    (
        "cl-te",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\nhello",
        b"400",
        b"POUNCE_PARSE_SMUGGLING_CL_TE",
    ),
    (
        "te-final-not-chunked",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked, gzip\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_TRANSFER_ENCODING",
    ),
    (
        "duplicate-host",
        b"GET / HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_DUPLICATE_HOST",
    ),
    (
        "ctl-in-value",
        b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Bad: a\x01b\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_HEADER_VALUE",
    ),
    (
        "header-ows-extra-spaces",
        b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Foo:   bar\r\nConnection: close\r\n\r\n",
        b"200",
        None,
    ),
    (
        "header-ows-tab",
        b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Foo: \tbar\t\r\nConnection: close\r\n\r\n",
        b"200",
        None,
    ),
    (
        "target-obs-text",
        b"GET /\x80 HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_TARGET",
    ),
    (
        "cl-21-digits",
        b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
        + b"1" * 21
        + b"\r\nConnection: close\r\n\r\n",
        b"400",
        b"POUNCE_PARSE_BAD_CONTENT_LENGTH",
    ),
]


@pytest.mark.parametrize("server_kwargs", _WORKER_CASES)
def test_conformance_table_matches_on_every_worker(server_kwargs: dict[str, object]) -> None:
    with _serve(_ok_app, **server_kwargs) as addr:
        for case_id, raw, status, code in _CONFORMANCE_CASES:
            response, _closed = _exchange(addr, raw)
            assert response.startswith(b"HTTP/1.1 " + status), (case_id, response[:80])
            if code is not None:
                assert _header_value(response, b"x-pounce-error-code") == code, case_id
