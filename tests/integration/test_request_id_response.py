"""Integration tests for a single response ``x-request-id`` header.

Each response bridge must inject ``x-request-id`` when the ASGI app omitted
it, and must leave a single header when the app already set one.
"""

from __future__ import annotations

import datetime
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from pounce._runtime import is_gil_enabled
from pounce._types import ASGIApp, Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.net.listener import create_listeners
from pounce.protocols.h2 import is_h2_available
from pounce.supervisor import Supervisor
from pounce.testing import TestServer
from tests.conftest import _wait_for_ready, send_raw_request, with_lifespan

_APP_REQUEST_ID = b"app-owned-id"


@with_lifespan
async def _app_sets_request_id(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(body)).encode()),
                (b"X-Request-ID", _APP_REQUEST_ID),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


@with_lifespan
async def _app_omits_request_id(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    body = b"ok"
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _h1_request_ids(raw: bytes) -> list[bytes]:
    head, _, _ = raw.partition(b"\r\n\r\n")
    values: list[bytes] = []
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.lower() == b"x-request-id":
            values.append(value.strip())
    return values


def _h1_get(host: str, port: int) -> bytes:
    return send_raw_request(
        (host, port),
        b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
    )


@contextmanager
def _running_sync_workers(app: ASGIApp) -> Iterator[tuple[str, int]]:
    """Start two sync thread workers that share one ASGI app."""
    config = ServerConfig(
        host="127.0.0.1",
        port=0,
        workers=2,
        worker_mode="sync",
        access_log=False,
        log_level="warning",
        reload=False,
    )
    sockets = create_listeners(config, 2, shared=True)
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
            sock.close()


def _generate_tls_files(directory: Path) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.UTC))
        .not_valid_after(datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_file = directory / "cert.pem"
    key_file = directory / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


def test_async_worker_keeps_single_app_request_id() -> None:
    """H1 async bridge emits one ``x-request-id`` when the app already set it."""
    with TestServer(_app_sets_request_id, worker_mode="async") as server:
        raw = _h1_get(server.host, server.port)
    assert b"200" in raw
    assert _h1_request_ids(raw) == [_APP_REQUEST_ID]


def test_async_worker_injects_request_id_when_absent() -> None:
    """H1 async bridge still injects ``x-request-id`` when the app omitted it."""
    with TestServer(_app_omits_request_id, worker_mode="async") as server:
        raw = _h1_get(server.host, server.port)
    ids = _h1_request_ids(raw)
    assert b"200" in raw
    assert len(ids) == 1
    assert ids[0]


@pytest.mark.skipif(is_gil_enabled(), reason="sync workers require free-threaded Python")
def test_sync_worker_keeps_single_app_request_id() -> None:
    """Sync worker emits one ``x-request-id`` when the app already set it."""
    with _running_sync_workers(_app_sets_request_id) as addr:
        raw = _h1_get(addr[0], addr[1])
    assert b"200" in raw
    assert _h1_request_ids(raw) == [_APP_REQUEST_ID]


@pytest.mark.skipif(is_gil_enabled(), reason="sync workers require free-threaded Python")
def test_sync_worker_injects_request_id_when_absent() -> None:
    """Sync worker still injects ``x-request-id`` when the app omitted it."""
    with _running_sync_workers(_app_omits_request_id) as addr:
        raw = _h1_get(addr[0], addr[1])
    ids = _h1_request_ids(raw)
    assert b"200" in raw
    assert len(ids) == 1
    assert ids[0]


@pytest.mark.skipif(not is_h2_available(), reason="h2 extra is not installed")
def test_h2_bridge_keeps_single_app_request_id(tmp_path: Path) -> None:
    """H2 bridge emits one ``x-request-id`` when the app already set it."""
    cert_file, key_file = _generate_tls_files(tmp_path)
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    ssl_context.set_alpn_protocols(["h2"])

    with (
        TestServer(
            _app_sets_request_id,
            worker_mode="async",
            ssl_certfile=str(cert_file),
            ssl_keyfile=str(key_file),
        ) as server,
        httpx.Client(http2=True, verify=ssl_context) as client,
    ):
        response = client.get(f"https://{server.host}:{server.port}/")

    assert response.status_code == 200
    assert response.http_version == "HTTP/2"
    assert response.headers.get_list("x-request-id") == [_APP_REQUEST_ID.decode()]


@pytest.mark.skipif(not is_h2_available(), reason="h2 extra is not installed")
def test_h2_bridge_injects_request_id_when_absent(tmp_path: Path) -> None:
    """H2 bridge still injects ``x-request-id`` when the app omitted it."""
    cert_file, key_file = _generate_tls_files(tmp_path)
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    ssl_context.set_alpn_protocols(["h2"])

    with (
        TestServer(
            _app_omits_request_id,
            worker_mode="async",
            ssl_certfile=str(cert_file),
            ssl_keyfile=str(key_file),
        ) as server,
        httpx.Client(http2=True, verify=ssl_context) as client,
    ):
        response = client.get(f"https://{server.host}:{server.port}/")

    ids = response.headers.get_list("x-request-id")
    assert response.status_code == 200
    assert response.http_version == "HTTP/2"
    assert len(ids) == 1
    assert ids[0]
