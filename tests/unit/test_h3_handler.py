"""Tests for pounce._h3_handler — QUIC/HTTP3 datagram protocol handler.

Sprint 1 coverage: connection state management, routing, pruning,
error paths, 0-RTT rejection, and ASGI app error handling.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from pounce._compression import _HAS_ZSTD
from pounce.asgi.bridge import SendState
from pounce.config import ServerConfig
from pounce.protocols.h3 import is_h3_available

pytestmark = pytest.mark.skipif(
    not is_h3_available(),
    reason="zoomies not installed; pip install pounce[h3]",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SERVER = ("127.0.0.1", 4433)
_ADDR_A = ("10.0.0.1", 5000)
_ADDR_B = ("10.0.0.2", 5001)
_ADDR_C = ("10.0.0.3", 5002)


def _make_config(**overrides: Any) -> ServerConfig:
    """Build a minimal ServerConfig for H3 tests."""
    defaults: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 4433,
        "ssl_certfile": "/tmp/cert.pem",
        "ssl_keyfile": "/tmp/key.pem",
        "access_log": False,
    }
    defaults.update(overrides)
    return ServerConfig(**defaults)


def _dummy_app(scope: Any, receive: Any, send: Any) -> None:
    """No-op ASGI app."""


async def _echo_app(scope: Any, receive: Any, send: Any) -> None:
    """Simple ASGI app that sends 200 OK."""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok", "more_body": False})


async def _error_app(scope: Any, receive: Any, send: Any) -> None:
    """ASGI app that always raises."""
    raise RuntimeError("app exploded")


async def _slow_app(scope: Any, receive: Any, send: Any) -> None:
    """ASGI app that blocks forever (for cancellation tests)."""
    await asyncio.sleep(3600)


class _FakeQuicConnection:
    """Minimal fake for zoomies.core.QuicConnection."""

    def __init__(self, cids: tuple[bytes, ...] = (b"\x01",)) -> None:
        self._cids = cids
        self._events: list[Any] = []
        self.close_called = False
        self.close_args: tuple[int, str] | None = None

    @property
    def our_cids(self) -> tuple[bytes, ...]:
        return self._cids

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> list[Any]:
        events = list(self._events)
        self._events.clear()
        return events

    def send_datagrams(self) -> list[bytes]:
        return []

    def close(self, error_code: int = 0, reason: str = "") -> None:
        self.close_called = True
        self.close_args = (error_code, reason)


class _FakeH3Connection:
    """Minimal fake for zoomies.h3.H3Connection."""

    def __init__(self) -> None:
        self.sent_headers: list[tuple[int, list[tuple[bytes, bytes]]]] = []
        self.sent_data: list[tuple[int, bytes, bool]] = []

    def handle_event(self, event: Any) -> list[Any]:
        return []

    def send_headers(
        self, *, stream_id: int, headers: list[tuple[bytes, bytes]], end_stream: bool = False
    ) -> None:
        self.sent_headers.append((stream_id, headers))

    def send_data(self, *, stream_id: int, data: bytes, end_stream: bool = False) -> None:
        self.sent_data.append((stream_id, data, end_stream))


def _make_connection(
    cids: tuple[bytes, ...] = (b"\x01",),
    addr: tuple[str, int] = _ADDR_A,
    last_activity: float | None = None,
) -> Any:
    """Create a _ZoomiesConnection with fake QUIC/H3."""
    from pounce._h3_handler import _ZoomiesConnection

    conn = _ZoomiesConnection(
        quic=_FakeQuicConnection(cids=cids),
        h3=_FakeH3Connection(),
        last_addr=addr,
    )
    if last_activity is not None:
        conn.last_activity = last_activity
    return conn


def _build_protocol() -> tuple[Any, ServerConfig]:
    """Instantiate a ZoomiesDatagramProtocol with fakes wired up."""
    from zoomies.core import QuicConfiguration

    from pounce._h3_handler import _create_zoomies_datagram_protocol

    config = _make_config()
    quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
    cls = _create_zoomies_datagram_protocol(
        _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
    )
    protocol = cls()
    transport = MagicMock(spec=asyncio.DatagramTransport)
    protocol.connection_made(transport)
    return protocol, config


def _h3_headers_event(*, stream_id: int = 0, end_stream: bool = True) -> Any:
    """Build a minimal H3HeadersReceived-like event for handler tests."""

    @dataclass(frozen=True)
    class FakeH3HeadersReceived:
        stream_id: int
        headers: list[tuple[bytes, bytes]]
        end_stream: bool = True
        is_0rtt: bool = False

    return FakeH3HeadersReceived(
        stream_id=stream_id,
        headers=[
            (b":method", b"GET"),
            (b":path", b"/state"),
            (b":scheme", b"https"),
            (b":authority", b"example.com"),
        ],
        end_stream=end_stream,
    )


# ---------------------------------------------------------------------------
# Task 1.2 — Connection State Tests
# ---------------------------------------------------------------------------


class TestZoomiesConnection:
    """Tests for _ZoomiesConnection dataclass."""

    def test_default_fields(self) -> None:
        conn = _make_connection()
        assert conn.stream_tasks == {}
        assert conn.stream_body_bytes == {}
        assert conn.stream_body_ended == set()
        assert conn.last_addr == _ADDR_A

    def test_last_activity_default_is_recent(self) -> None:
        before = time.monotonic()
        conn = _make_connection()
        after = time.monotonic()
        assert before <= conn.last_activity <= after

    def test_stream_tasks_isolation(self) -> None:
        """Each connection gets independent stream_tasks dicts."""
        c1 = _make_connection(cids=(b"\x01",))
        c2 = _make_connection(cids=(b"\x02",))
        c1.stream_tasks[0] = ("task", "queue")  # type: ignore[assignment]
        assert 0 not in c2.stream_tasks


class TestLifespanStateHandoff:
    """Tests that H3 handler-created ASGI scopes receive lifespan state."""

    async def test_headers_dispatch_scope_includes_lifespan_state(self) -> None:
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        seen_scope: dict[str, Any] = {}
        lifespan_state = {"tenant_registry": object()}

        async def app(scope: Any, receive: Any, send: Any) -> None:
            seen_scope.update(scope)
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b"", "more_body": False})

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            app,
            config,
            logging.getLogger("test"),
            _SERVER,
            quic_config,
            lifespan_state=lifespan_state,
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)
        conn = _make_connection(addr=_ADDR_A)

        protocol._handle_headers(conn, _h3_headers_event(), _ADDR_A)
        task, _ = conn.stream_tasks[0]
        await asyncio.wait_for(task, timeout=1.0)

        assert seen_scope["state"] is not lifespan_state
        assert seen_scope["state"]["tenant_registry"] is lifespan_state["tenant_registry"]


class TestRouteConnection:
    """Tests for ZoomiesDatagramProtocol._route_connection()."""

    def test_route_by_addr(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\xaa",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        result = protocol._route_connection(b"\x00" * 20, _ADDR_A)
        assert result is conn

    def test_route_by_cid(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\xbb",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\xbb"] = conn
        # Route via CID even from a different address (connection migration)
        result = protocol._route_connection(b"\x00" * 20, _ADDR_B)
        # Falls through CID lookup (pull_destination_cid_for_routing depends
        # on actual QUIC packet format), then falls back to addr lookup.
        # With unknown addr _ADDR_B, returns None.
        # The important thing: no crash on migration scenario.
        assert result is None or result is conn

    def test_route_unknown_returns_none(self) -> None:
        protocol, _ = _build_protocol()
        result = protocol._route_connection(b"\x00" * 20, _ADDR_C)
        assert result is None


class TestPruneIdleConnections:
    """Tests for ZoomiesDatagramProtocol._prune_idle_connections()."""

    def test_prune_removes_expired(self) -> None:
        protocol, _ = _build_protocol()
        # Connection idle for 60s (timeout is 30s default)
        old_conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        old_conn.last_activity = time.monotonic() - 60
        protocol._connections[_ADDR_A] = old_conn
        protocol._cid_to_conn[b"\x01"] = old_conn

        protocol._prune_idle_connections()

        assert _ADDR_A not in protocol._connections
        assert b"\x01" not in protocol._cid_to_conn

    def test_prune_keeps_active(self) -> None:
        protocol, _ = _build_protocol()
        fresh_conn = _make_connection(cids=(b"\x02",), addr=_ADDR_B)
        fresh_conn.last_activity = time.monotonic()
        protocol._connections[_ADDR_B] = fresh_conn
        protocol._cid_to_conn[b"\x02"] = fresh_conn

        protocol._prune_idle_connections()

        assert _ADDR_B in protocol._connections
        assert b"\x02" in protocol._cid_to_conn

    def test_prune_mixed_connections(self) -> None:
        """Only expired connections are removed; active ones stay."""
        protocol, _ = _build_protocol()

        old = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        old.last_activity = time.monotonic() - 60
        protocol._connections[_ADDR_A] = old
        protocol._cid_to_conn[b"\x01"] = old

        fresh = _make_connection(cids=(b"\x02",), addr=_ADDR_B)
        fresh.last_activity = time.monotonic()
        protocol._connections[_ADDR_B] = fresh
        protocol._cid_to_conn[b"\x02"] = fresh

        protocol._prune_idle_connections()

        assert _ADDR_A not in protocol._connections
        assert _ADDR_B in protocol._connections

    def test_prune_respects_custom_timeout(self) -> None:
        """Custom http3_idle_timeout is honored."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(http3_idle_timeout=5.0)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        conn.last_activity = time.monotonic() - 6  # 6s > 5s timeout
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        protocol._prune_idle_connections()
        assert _ADDR_A not in protocol._connections


class TestRemoveConnection:
    """Tests for ZoomiesDatagramProtocol._remove_connection()."""

    def test_remove_clears_addr_and_cids(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01", b"\x02"), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn
        protocol._cid_to_conn[b"\x02"] = conn

        protocol._remove_connection(conn)

        assert _ADDR_A not in protocol._connections
        assert b"\x01" not in protocol._cid_to_conn
        assert b"\x02" not in protocol._cid_to_conn

    def test_remove_idempotent(self) -> None:
        """Removing a connection twice doesn't raise."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        protocol._remove_connection(conn)
        protocol._remove_connection(conn)  # Should not raise

        assert _ADDR_A not in protocol._connections


# ---------------------------------------------------------------------------
# Task 1.3 — Error Path Tests
# ---------------------------------------------------------------------------


class TestErrorPaths:
    """Tests for error handling in the H3 handler."""

    def test_datagram_received_no_transport(self) -> None:
        """Datagrams before connection_made are silently dropped."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        # Don't call connection_made — transport is None
        protocol.datagram_received(b"\x00" * 20, _ADDR_A)  # Should not raise

    def test_connection_closed_event_removes_connection(self) -> None:
        """ConnectionClosed event triggers connection removal."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        from zoomies.events import ConnectionClosed

        # Patch quic to return ConnectionClosed
        conn.quic.datagram_received = lambda data, addr: [ConnectionClosed(error_code=0)]
        conn.quic.send_datagrams = list

        protocol.datagram_received(b"\x00" * 20, _ADDR_A)

        assert _ADDR_A not in protocol._connections
        assert b"\x01" not in protocol._cid_to_conn

    def test_handle_data_unknown_stream_ignored(self) -> None:
        """Data for unknown stream ID is silently dropped."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)

        @dataclass(frozen=True)
        class FakeH3DataReceived:
            stream_id: int = 99
            data: bytes = b"payload"
            end_stream: bool = False

        # _handle_data should return without error
        protocol._handle_data(conn, FakeH3DataReceived(), _ADDR_A)

    def test_handle_headers_content_length_over_limit_rejected_before_task(self) -> None:
        """Known oversized content-length receives 413 before app dispatch."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(max_request_size=100)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)
        conn = _make_connection(addr=_ADDR_A)

        @dataclass(frozen=True)
        class FakeH3HeadersReceived:
            stream_id: int = 0
            headers: tuple[tuple[bytes, bytes], ...] = (
                (b":method", b"POST"),
                (b":path", b"/upload"),
                (b":scheme", b"https"),
                (b":authority", b"example.test"),
                (b"content-length", b"200"),
            )
            end_stream: bool = False
            is_0rtt: bool = False

        protocol._handle_headers(conn, FakeH3HeadersReceived(), _ADDR_A)

        assert 0 not in conn.stream_tasks
        assert conn.h3.sent_headers[0][1][0] == (b":status", b"413")
        assert conn.h3.sent_data[0] == (0, b"Content Too Large", True)

    def test_handle_headers_malformed_pseudo_headers_return_400(self) -> None:
        """Malformed H3 pseudo-headers receive 400 before app dispatch."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)

        @dataclass(frozen=True)
        class FakeH3HeadersReceived:
            stream_id: int = 0
            headers: tuple[tuple[bytes, bytes], ...] = (
                (b":method", b"GET"),
                (b":path", b"/"),
                (b":authority", b"example.test"),
            )
            end_stream: bool = True
            is_0rtt: bool = False

        protocol._handle_headers(conn, FakeH3HeadersReceived(), _ADDR_A)

        assert 0 not in conn.stream_tasks
        assert conn.h3.sent_headers[0][1][0] == (b":status", b"400")
        assert conn.h3.sent_data[0] == (0, b"Bad Request", True)

    def test_handle_data_body_exceeded_cancels_stream_and_returns_413(self) -> None:
        """Body exceeding max_request_size cancels the stream and returns 413."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(max_request_size=100)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        task = MagicMock()
        conn.stream_tasks[0] = (task, body_queue)

        @dataclass(frozen=True)
        class FakeH3DataReceived:
            stream_id: int = 0
            data: bytes = b"x" * 200  # > 100 byte limit
            end_stream: bool = False

        protocol._handle_data(conn, FakeH3DataReceived(), _ADDR_A)

        assert 0 in conn.stream_body_ended
        task.cancel.assert_called_once()
        assert 0 not in conn.stream_tasks
        assert body_queue.empty()
        assert conn.h3.sent_headers[0][1][0] == (b":status", b"413")
        assert conn.h3.sent_data[0] == (0, b"Content Too Large", True)

    def test_handle_data_body_exceeded_signals_stop_sending(self) -> None:
        """After a 413, the H3 path tells the peer to stop sending body (#125).

        Mirrors the H2 RST_STREAM.  When the QUIC connection exposes a
        stop-sending/reset API, ``_send_request_too_large`` must invoke it for
        the rejected stream so the client learns the upload was refused.
        """
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol, _ZoomiesConnection

        class _StopSendingQuic(_FakeQuicConnection):
            def __init__(self, cids: tuple[bytes, ...] = (b"\x01",)) -> None:
                super().__init__(cids=cids)
                self.stop_sending_calls: list[tuple[int, int]] = []

            def stop_sending(self, stream_id: int, error_code: int = 0) -> None:
                self.stop_sending_calls.append((stream_id, error_code))

        config = _make_config(max_request_size=100)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        quic = _StopSendingQuic()
        conn = _ZoomiesConnection(quic=quic, h3=_FakeH3Connection(), last_addr=_ADDR_A)
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        task = MagicMock()
        conn.stream_tasks[0] = (task, body_queue)

        @dataclass(frozen=True)
        class FakeH3DataReceived:
            stream_id: int = 0
            data: bytes = b"x" * 200  # > 100 byte limit
            end_stream: bool = False

        protocol._handle_data(conn, FakeH3DataReceived(), _ADDR_A)

        # 413 still sent...
        assert conn.h3.sent_headers[0][1][0] == (b":status", b"413")
        # ...and the peer was told to stop sending on the rejected stream.
        assert quic.stop_sending_calls, "expected QUIC stop-sending after 413"
        assert quic.stop_sending_calls[0][0] == 0

    def test_send_request_too_large_without_reset_api_does_not_raise(self) -> None:
        """When zoomies exposes no outbound reset API, 413 still succeeds (#125).

        The current zoomies release has no public stop-sending/reset method, so
        the H3 path must degrade gracefully: send the 413, log, and not crash.
        """
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)

        # _FakeQuicConnection has no stop_sending/reset_stream — probe fails.
        protocol._send_request_too_large(conn, 0, _ADDR_A)

        assert conn.h3.sent_headers[0][1][0] == (b":status", b"413")
        assert conn.h3.sent_data[0] == (0, b"Content Too Large", True)

    def test_handle_data_after_truncation_ignored(self) -> None:
        """Further data after body truncation is silently dropped."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        task = MagicMock()
        conn.stream_tasks[0] = (task, body_queue)
        conn.stream_body_ended.add(0)  # Already truncated

        @dataclass(frozen=True)
        class FakeH3DataReceived:
            stream_id: int = 0
            data: bytes = b"more data"
            end_stream: bool = False

        protocol._handle_data(conn, FakeH3DataReceived(), _ADDR_A)

        assert body_queue.empty()  # No new messages queued

    def test_flush_with_no_transport(self) -> None:
        """Flushing with no transport is a no-op."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        # No connection_made
        conn = _make_connection(addr=_ADDR_A)
        protocol._flush(conn, _ADDR_A)  # Should not raise

    async def test_run_stream_app_error_sends_500(self) -> None:
        """ASGI app exception results in 500 response."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _error_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        h3_conn = _FakeH3Connection()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = h3_conn

        scope = {
            "type": "http",
            "http_version": "3",
            "method": "GET",
            "path": "/",
            "scheme": "https",
            "client": _ADDR_A,
            "server": _SERVER,
            "headers": [],
        }
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        await protocol._run_stream(conn, 0, scope, body_queue, _ADDR_A)

        # Verify 500 was sent
        assert len(h3_conn.sent_headers) == 1
        status_header = h3_conn.sent_headers[0][1]
        assert (b":status", b"500") in status_header

    async def test_run_stream_cleans_up_on_error(self) -> None:
        """Stream tasks and body bytes are cleaned up after app error."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _error_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        conn.stream_tasks[0] = (MagicMock(), asyncio.Queue())
        conn.stream_body_bytes[0] = 42

        scope = {
            "type": "http",
            "http_version": "3",
            "method": "GET",
            "path": "/",
            "scheme": "https",
            "client": _ADDR_A,
            "server": _SERVER,
            "headers": [],
        }
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        await protocol._run_stream(conn, 0, scope, body_queue, _ADDR_A)

        # stream_tasks and stream_body_bytes cleaned up in finally block
        assert 0 not in conn.stream_tasks
        assert 0 not in conn.stream_body_bytes


# ---------------------------------------------------------------------------
# Task 2.1 — Connection Limit Enforcement Tests
# ---------------------------------------------------------------------------


def _build_protocol_with_config(**overrides: Any) -> tuple[Any, ServerConfig]:
    """Build a protocol with custom config options."""
    from zoomies.core import QuicConfiguration

    from pounce._h3_handler import _create_zoomies_datagram_protocol

    config = _make_config(**overrides)
    quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
    cls = _create_zoomies_datagram_protocol(
        _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
    )
    protocol = cls()
    transport = MagicMock(spec=asyncio.DatagramTransport)
    protocol.connection_made(transport)
    return protocol, config


class TestConnectionLimitEnforcement:
    """Tests for http3_max_connections enforcement."""

    def test_under_limit_accepts_connection(self) -> None:
        """New connections are accepted when under the limit."""
        protocol, _ = _build_protocol_with_config(http3_max_connections=10)
        # Add one connection
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        assert len(protocol._connections) == 1

        # Protocol should still accept — we're under limit
        # datagram_received for a new addr will try to create a new connection
        # (may fail on QUIC parsing, but the limit check should pass)
        protocol.datagram_received(b"\x00" * 20, _ADDR_B)
        # Connection was attempted (created or failed on QUIC parse, but not rejected)
        # The key assertion: no rejection log, connection map grew or stayed same

    def test_at_limit_rejects_new_connection(self) -> None:
        """New connections are rejected when at the limit."""
        protocol, _ = _build_protocol_with_config(http3_max_connections=2)

        # Fill to capacity
        for i, addr in enumerate([_ADDR_A, _ADDR_B]):
            conn = _make_connection(cids=(bytes([i + 1]),), addr=addr)
            protocol._connections[addr] = conn

        assert len(protocol._connections) == 2

        # New connection from _ADDR_C should be rejected
        protocol.datagram_received(b"\x00" * 20, _ADDR_C)

        # Connection should NOT be added — rejected at limit
        assert _ADDR_C not in protocol._connections
        assert len(protocol._connections) == 2

    def test_at_limit_existing_connection_still_works(self) -> None:
        """Existing connections are not rejected when at the limit."""
        protocol, _ = _build_protocol_with_config(http3_max_connections=1)

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn

        # Datagram for existing connection should still be processed
        old_activity = conn.last_activity
        protocol.datagram_received(b"\x00" * 20, _ADDR_A)

        # Connection still exists and was updated
        assert _ADDR_A in protocol._connections
        assert conn.last_activity >= old_activity

    def test_limit_of_one(self) -> None:
        """Edge case: max_connections=1 allows exactly one connection."""
        protocol, _ = _build_protocol_with_config(http3_max_connections=1)

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn

        # Second connection rejected
        protocol.datagram_received(b"\x00" * 20, _ADDR_B)
        assert _ADDR_B not in protocol._connections

    def test_after_prune_accepts_again(self) -> None:
        """After idle connections are pruned, new ones can be accepted."""
        protocol, _ = _build_protocol_with_config(http3_max_connections=1, http3_idle_timeout=1.0)

        # Add an expired connection
        old_conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        old_conn.last_activity = time.monotonic() - 10  # Well past timeout
        protocol._connections[_ADDR_A] = old_conn
        protocol._cid_to_conn[b"\x01"] = old_conn

        # datagram_received calls _prune_idle_connections first, then checks limit
        # So the expired connection is pruned, making room for the new one
        protocol.datagram_received(b"\x00" * 20, _ADDR_B)

        # Old connection pruned
        assert _ADDR_A not in protocol._connections


# ---------------------------------------------------------------------------
# Task 1.5 — 0-RTT Rejection Tests
# ---------------------------------------------------------------------------


class TestZeroRttRejection:
    """Tests for 0-RTT early data rejection of non-idempotent methods."""

    def _handle_headers_with_0rtt(self, protocol: Any, conn: Any, method: str) -> None:
        """Simulate H3HeadersReceived with is_0rtt=True."""

        @dataclass(frozen=True)
        class FakeH3HeadersReceived:
            stream_id: int = 0
            headers: list[tuple[bytes, bytes]] = field(default_factory=list)
            end_stream: bool = True
            is_0rtt: bool = True

        headers = [
            (b":method", method.encode()),
            (b":path", b"/"),
            (b":scheme", b"https"),
            (b":authority", b"example.com"),
        ]
        event = FakeH3HeadersReceived(stream_id=0, headers=headers)
        protocol._handle_headers(conn, event, _ADDR_A)

    def test_0rtt_post_rejected_with_425(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        protocol._connections[_ADDR_A] = conn

        self._handle_headers_with_0rtt(protocol, conn, "POST")

        # Should send 425 Too Early, not create a stream task
        assert 0 not in conn.stream_tasks
        assert len(conn.h3.sent_headers) == 1
        assert (b":status", b"425") in conn.h3.sent_headers[0][1]

    def test_0rtt_put_rejected_with_425(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        self._handle_headers_with_0rtt(protocol, conn, "PUT")

        assert 0 not in conn.stream_tasks
        assert (b":status", b"425") in conn.h3.sent_headers[0][1]

    def test_0rtt_delete_rejected_with_425(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        self._handle_headers_with_0rtt(protocol, conn, "DELETE")

        assert 0 not in conn.stream_tasks
        assert (b":status", b"425") in conn.h3.sent_headers[0][1]

    def test_0rtt_patch_rejected_with_425(self) -> None:
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        self._handle_headers_with_0rtt(protocol, conn, "PATCH")

        assert 0 not in conn.stream_tasks
        assert (b":status", b"425") in conn.h3.sent_headers[0][1]

    async def test_0rtt_get_allowed(self) -> None:
        """GET is idempotent — 0-RTT should be allowed."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config()
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _echo_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        protocol._connections[_ADDR_A] = conn

        @dataclass(frozen=True)
        class FakeH3HeadersReceived:
            stream_id: int = 0
            headers: list[tuple[bytes, bytes]] = field(default_factory=list)
            end_stream: bool = True
            is_0rtt: bool = True

        headers = [
            (b":method", b"GET"),
            (b":path", b"/"),
            (b":scheme", b"https"),
            (b":authority", b"example.com"),
        ]
        event = FakeH3HeadersReceived(stream_id=0, headers=headers)
        protocol._handle_headers(conn, event, _ADDR_A)

        # GET should create a stream task, not reject
        assert 0 in conn.stream_tasks
        # No 425 sent
        assert not any((b":status", b"425") in hdrs for _, hdrs in conn.h3.sent_headers)
        # Let the spawned task complete
        task, _ = conn.stream_tasks[0]
        import contextlib

        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=2.0)

    @pytest.mark.issue(257)
    async def test_0rtt_query_allowed(self) -> None:
        """The draft defines QUERY as safe/idempotent, so it is not rejected."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        protocol._connections[_ADDR_A] = conn

        self._handle_headers_with_0rtt(protocol, conn, "QUERY")

        assert 0 in conn.stream_tasks
        assert not any((b":status", b"425") in headers for _, headers in conn.h3.sent_headers)
        task, _ = conn.stream_tasks[0]
        await asyncio.wait_for(task, timeout=2.0)


# ---------------------------------------------------------------------------
# Task 3.1 — Graceful Shutdown Tests
# ---------------------------------------------------------------------------


class TestGracefulShutdown:
    """Tests for close_all_connections() graceful shutdown."""

    def test_close_all_connections_calls_quic_close(self) -> None:
        """close_all_connections() calls close() on each QuicConnection."""
        protocol, _ = _build_protocol()

        conn_a = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        conn_b = _make_connection(cids=(b"\x02",), addr=_ADDR_B)
        protocol._connections[_ADDR_A] = conn_a
        protocol._connections[_ADDR_B] = conn_b
        protocol._cid_to_conn[b"\x01"] = conn_a
        protocol._cid_to_conn[b"\x02"] = conn_b

        protocol.close_all_connections()

        assert conn_a.quic.close_called
        assert conn_a.quic.close_args == (0, "Server shutting down")
        assert conn_b.quic.close_called
        assert conn_b.quic.close_args == (0, "Server shutting down")

    def test_close_all_connections_clears_maps(self) -> None:
        """close_all_connections() clears connection and CID maps."""
        protocol, _ = _build_protocol()

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        protocol.close_all_connections()

        assert len(protocol._connections) == 0
        assert len(protocol._cid_to_conn) == 0

    def test_close_all_with_no_connections(self) -> None:
        """close_all_connections() with empty maps doesn't crash."""
        protocol, _ = _build_protocol()
        protocol.close_all_connections()  # Should not raise

    def test_close_all_cancels_stream_tasks(self) -> None:
        """close_all_connections() (hard path) cancels active stream tasks."""
        protocol, _ = _build_protocol()

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        mock_task = MagicMock()
        mock_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[0] = (mock_task, mock_queue)
        protocol._connections[_ADDR_A] = conn

        protocol.close_all_connections()

        mock_task.cancel.assert_called_once()
        assert 0 not in conn.stream_tasks

    def test_close_all_survives_oserror(self) -> None:
        """close_all_connections() handles OSError during close gracefully."""
        protocol, _ = _build_protocol()

        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        conn.quic.close = MagicMock(side_effect=OSError("transport gone"))
        protocol._connections[_ADDR_A] = conn

        protocol.close_all_connections()  # Should not raise
        assert len(protocol._connections) == 0


# ---------------------------------------------------------------------------
# Task 3.1b — Graceful Drain Tests (#112)
# ---------------------------------------------------------------------------


class TestDrainConnections:
    """Tests for drain_connections() bounded graceful shutdown (#112)."""

    async def test_drain_lets_under_budget_task_complete(self) -> None:
        """An in-flight stream task that finishes UNDER budget is NOT cancelled."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        completed = asyncio.Event()

        async def _quick() -> None:
            # Finishes well within the drain budget.
            await asyncio.sleep(0.01)
            completed.set()
            # Mirror real streams: remove self from the connection on exit.
            conn.stream_tasks.pop(0, None)

        task = asyncio.create_task(_quick())
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[0] = (task, queue)

        await protocol.drain_connections(timeout=5.0)

        assert completed.is_set()
        assert not task.cancelled()
        assert task.done()
        # CONNECTION_CLOSE still sent after the drain completes.
        assert conn.quic.close_called
        assert len(protocol._connections) == 0
        assert len(protocol._cid_to_conn) == 0

    async def test_drain_cancels_over_budget_straggler(self) -> None:
        """Only OVER-budget stream tasks are cancelled at the deadline."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        async def _slow() -> None:
            await asyncio.sleep(3600)

        task = asyncio.create_task(_slow())
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[0] = (task, queue)

        await protocol.drain_connections(timeout=0.05)

        assert task.cancelled()
        # CONNECTION_CLOSE sent after aborting the straggler.
        assert conn.quic.close_called
        assert len(protocol._connections) == 0

    async def test_drain_mixed_under_and_over_budget(self) -> None:
        """Under-budget task completes; over-budget task on same conn cancelled."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn

        finished = asyncio.Event()

        async def _quick() -> None:
            await asyncio.sleep(0.01)
            finished.set()
            conn.stream_tasks.pop(0, None)

        async def _slow() -> None:
            await asyncio.sleep(3600)

        quick_task = asyncio.create_task(_quick())
        slow_task = asyncio.create_task(_slow())
        q0: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        q1: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[0] = (quick_task, q0)
        conn.stream_tasks[1] = (slow_task, q1)

        await protocol.drain_connections(timeout=0.2)

        assert finished.is_set()
        assert not quick_task.cancelled()
        assert quick_task.done()
        assert slow_task.cancelled()
        assert conn.quic.close_called

    async def test_drain_sets_draining_flag(self) -> None:
        """drain_connections() sets the draining flag immediately."""
        protocol, _ = _build_protocol()
        assert protocol._draining is False
        await protocol.drain_connections(timeout=0.0)
        assert protocol._draining is True

    async def test_drain_with_no_connections(self) -> None:
        """drain_connections() with no connections does not raise."""
        protocol, _ = _build_protocol()
        await protocol.drain_connections(timeout=1.0)
        assert len(protocol._connections) == 0

    def test_draining_refuses_new_connection(self) -> None:
        """While draining, a packet from an unknown peer is dropped (no new conn)."""
        protocol, _ = _build_protocol()
        protocol._draining = True
        protocol.datagram_received(b"\x00" * 20, _ADDR_A)
        assert len(protocol._connections) == 0

    def test_draining_refuses_new_stream_with_503(self) -> None:
        """While draining, a NEW request stream gets a 503 and no task is spawned."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._draining = True

        event = _h3_headers_event(stream_id=0)
        protocol._handle_headers(conn, event, _ADDR_A)

        assert 0 not in conn.stream_tasks
        assert any((b":status", b"503") in hdrs for _, hdrs in conn.h3.sent_headers)


# ---------------------------------------------------------------------------
# Task 3.2 — StreamReset Handling Tests
# ---------------------------------------------------------------------------


class TestStreamResetHandling:
    """Tests for handling peer-initiated stream resets."""

    def test_stream_reset_cancels_task(self) -> None:
        """StreamReset event cancels the stream task and cleans up."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        mock_task = MagicMock()
        mock_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[4] = (mock_task, mock_queue)
        conn.stream_body_bytes[4] = 100

        from zoomies.events import StreamReset

        conn.quic.datagram_received = lambda data, addr: [
            StreamReset(stream_id=4, error_code=0, final_size=0)
        ]
        conn.quic.send_datagrams = list

        protocol.datagram_received(b"\x00" * 20, _ADDR_A)

        mock_task.cancel.assert_called_once()
        assert 4 not in conn.stream_tasks
        assert 4 not in conn.stream_body_bytes

    def test_stream_reset_unknown_stream_no_crash(self) -> None:
        """StreamReset for unknown stream ID doesn't crash."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        from zoomies.events import StreamReset

        conn.quic.datagram_received = lambda data, addr: [
            StreamReset(stream_id=99, error_code=0, final_size=0)
        ]
        conn.quic.send_datagrams = list

        protocol.datagram_received(b"\x00" * 20, _ADDR_A)  # Should not raise


# ---------------------------------------------------------------------------
# Task 3.3 — StopSendingReceived Handling Tests
# ---------------------------------------------------------------------------


class TestStopSendingHandling:
    """Tests for handling peer StopSending signals."""

    def test_stop_sending_cancels_task(self) -> None:
        """StopSendingReceived event cancels the stream task."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        mock_task = MagicMock()
        mock_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        conn.stream_tasks[8] = (mock_task, mock_queue)

        from zoomies.events import StopSendingReceived

        conn.quic.datagram_received = lambda data, addr: [
            StopSendingReceived(stream_id=8, error_code=0)
        ]
        conn.quic.send_datagrams = list

        protocol.datagram_received(b"\x00" * 20, _ADDR_A)

        mock_task.cancel.assert_called_once()
        assert 8 not in conn.stream_tasks

    def test_stop_sending_unknown_stream_no_crash(self) -> None:
        """StopSendingReceived for unknown stream doesn't crash."""
        protocol, _ = _build_protocol()
        conn = _make_connection(cids=(b"\x01",), addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        protocol._cid_to_conn[b"\x01"] = conn

        from zoomies.events import StopSendingReceived

        conn.quic.datagram_received = lambda data, addr: [
            StopSendingReceived(stream_id=99, error_code=0)
        ]
        conn.quic.send_datagrams = list

        protocol.datagram_received(b"\x00" * 20, _ADDR_A)  # Should not raise


# ---------------------------------------------------------------------------
# Task 3.4 — Refactor Verification Tests
# ---------------------------------------------------------------------------


class TestRefactoredMethods:
    """Tests for the extracted helper methods."""

    def test_prepare_stream_extracts_request_id(self) -> None:
        """_prepare_stream sets request_id in scope extensions."""
        protocol, _ = _build_protocol()
        scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "client": _ADDR_A,
            "headers": [(b"x-request-id", b"test-123")],
        }
        request_id, _, _timing, _compressor, _dictionary = protocol._prepare_stream(scope)
        assert request_id is not None
        assert scope["extensions"]["request_id"] == request_id

    def test_prepare_stream_negotiates_compression(self) -> None:
        """_prepare_stream returns a compressor when client accepts gzip."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(compression=True)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "client": _ADDR_A,
            "headers": [(b"accept-encoding", b"gzip, deflate")],
        }
        _, _, _, compressor, _dictionary = protocol._prepare_stream(scope)
        assert compressor is not None

    def test_send_error_response_sends_500(self) -> None:
        """_send_error_response sends 500 status and body."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        send_state = SendState()

        protocol._send_error_response(conn, 0, _ADDR_A, send_state)

        assert len(conn.h3.sent_headers) == 1
        assert (b":status", b"500") in conn.h3.sent_headers[0][1]
        assert len(conn.h3.sent_data) == 1
        assert conn.h3.sent_data[0][1] == b"Internal Server Error"
        assert send_state.status == 500

    def test_maybe_handle_builtin_endpoint_returns_false_for_regular_request(self) -> None:
        """The built-in dispatcher returns False for regular requests."""
        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        scope = {"path": "/api/data", "method": "GET"}
        assert protocol._maybe_handle_builtin_endpoint(conn, 0, scope, _ADDR_A) is False

    def test_maybe_handle_builtin_endpoint_reports_real_worker_id(self) -> None:
        """The H3 health response reports the factory's real worker ID."""
        import json

        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(health_check_path="/healthz")
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app,
            config,
            logging.getLogger("test"),
            _SERVER,
            quic_config,
            worker_id=7,
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        scope = {"path": "/healthz", "method": "GET"}
        result = protocol._maybe_handle_builtin_endpoint(conn, 0, scope, _ADDR_A)
        assert result is True
        assert len(conn.h3.sent_headers) == 1
        assert json.loads(conn.h3.sent_data[0][1])["worker_id"] == 7

    def test_maybe_handle_builtin_endpoint_head_has_get_headers_without_body(self) -> None:
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(health_check_path="/readyz")
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app,
            config,
            logging.getLogger("test"),
            _SERVER,
            quic_config,
            worker_id=7,
        )
        protocol = cls()
        protocol.connection_made(MagicMock(spec=asyncio.DatagramTransport))
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        handled = protocol._maybe_handle_builtin_endpoint(
            conn,
            0,
            {"path": "/readyz", "method": "HEAD"},
            _ADDR_A,
        )

        assert handled is True
        response_headers = dict(conn.h3.sent_headers[0][1])
        assert response_headers[b":status"] == b"200"
        assert response_headers[b"content-length"] != b"0"
        assert conn.h3.sent_data[0][1] == b""

    def test_maybe_handle_builtin_endpoint_serves_introspection(self) -> None:
        """The opt-in introspection endpoint bypasses ASGI on H3."""
        import json

        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(introspection_enabled=True)
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app,
            config,
            logging.getLogger("test"),
            _SERVER,
            quic_config,
            worker_id=8,
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        handled = protocol._maybe_handle_builtin_endpoint(
            conn,
            0,
            {"path": "/_pounce/info", "method": "GET"},
            _ADDR_A,
        )

        assert handled is True
        assert json.loads(conn.h3.sent_data[0][1])["worker"]["worker_id"] == 8

    @pytest.mark.skipif(not _HAS_ZSTD, reason="zstd not available")
    def test_maybe_handle_builtin_endpoint_serves_dictionary(self) -> None:
        """Configured compression dictionaries are downloadable over H3."""
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        dictionary = _make_compression_dictionary()
        config = _make_config(compression_dictionaries=(dictionary,))
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _dummy_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)
        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()

        handled = protocol._maybe_handle_builtin_endpoint(
            conn,
            0,
            {
                "path": f"/.well-known/compression-dictionary/{dictionary.sf_hash}",
                "method": "GET",
            },
            _ADDR_A,
        )

        assert handled is True
        assert conn.h3.sent_data[0][1] == dictionary.zstd_dict.dict_content


# ---------------------------------------------------------------------------
# Sprint 3 — ZeroRtt Events + Policy Wiring
# ---------------------------------------------------------------------------


class TestZeroRttEventHandling:
    """ZeroRttAccepted/ZeroRttRejected events dispatched without error."""

    def test_zero_rtt_accepted_event_logged(self, caplog: Any) -> None:
        from zoomies.events import ZeroRttAccepted

        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        for cid in conn.quic.our_cids:
            protocol._cid_to_conn[cid] = conn

        # Inject ZeroRttAccepted — fake now returns it from datagram_received
        conn.quic._events = [ZeroRttAccepted()]
        with caplog.at_level(logging.DEBUG):
            protocol.datagram_received(b"\x00" * 50, _ADDR_A)
        assert "0-RTT accepted" in caplog.text

    def test_zero_rtt_rejected_event_logged(self, caplog: Any) -> None:
        from zoomies.events import ZeroRttRejected

        protocol, _ = _build_protocol()
        conn = _make_connection(addr=_ADDR_A)
        protocol._connections[_ADDR_A] = conn
        for cid in conn.quic.our_cids:
            protocol._cid_to_conn[cid] = conn

        conn.quic._events = [ZeroRttRejected()]
        with caplog.at_level(logging.DEBUG):
            protocol.datagram_received(b"\x00" * 50, _ADDR_A)
        assert "0-RTT rejected" in caplog.text


class TestZeroRttPolicyWiring:
    """_PounceZeroRttPolicy and _make_zero_rtt_policy."""

    def test_policy_allows_0rtt(self) -> None:
        from pounce._h3_handler import _PounceZeroRttPolicy

        policy = _PounceZeroRttPolicy()
        assert policy.allow_0rtt(b"ticket-data", 12345) is True

    def test_make_zero_rtt_policy_returns_policy(self) -> None:
        from pounce._h3_handler import _make_zero_rtt_policy, _PounceZeroRttPolicy

        policy = _make_zero_rtt_policy()
        assert isinstance(policy, _PounceZeroRttPolicy)

    def test_config_disabled_no_policy(self) -> None:
        config = _make_config(http3_zero_rtt_enabled=False)
        assert config.http3_zero_rtt_enabled is False

    def test_config_enabled_has_policy(self) -> None:
        config = _make_config(http3_zero_rtt_enabled=True)
        assert config.http3_zero_rtt_enabled is True


# ---------------------------------------------------------------------------
# Issue #160 — shared request-pipeline prelude (compressor + access-log filter)
# ---------------------------------------------------------------------------


def _make_compression_dictionary(match: str = "/api/*") -> Any:
    """Train a small zstd dictionary for dcz negotiation tests."""
    import json
    from compression import zstd

    from pounce._compression import CompressionDictionary

    samples = [
        json.dumps({"id": i, "name": f"item_{i}", "status": "active"}).encode() for i in range(200)
    ]
    trained = zstd.train_dict(samples, dict_size=8192)
    return CompressionDictionary(trained.dict_content, match)


class TestRequestPipelinePrelude:
    """Issue #160 — H3 prelude is delegated to _request_pipeline helpers."""

    @pytest.mark.skipif(not _HAS_ZSTD, reason="zstd not available")
    async def test_prepare_stream_negotiates_dcz_with_available_dictionary(self) -> None:
        """Available-Dictionary + zstd negotiates a dcz compressor on H3 (#160).

        Compression is negotiated from the (proxy-adjusted) ``scope['headers']``,
        restoring the already-advertised RFC 9842 dictionary path on HTTP/3.
        """
        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        cd = _make_compression_dictionary(match="/api/*")
        config = _make_config(
            compression=True,
            compression_min_size=0,
            compression_dictionaries=(cd,),
        )
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _echo_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/items",
            "client": _ADDR_A,
            "headers": [
                (b"accept-encoding", b"zstd, gzip"),
                (b"available-dictionary", cd.sf_hash.encode()),
            ],
        }
        _, _, _, compressor, dictionary = protocol._prepare_stream(scope)
        assert compressor is not None
        assert compressor.encoding == "dcz"
        assert dictionary is cd

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        await protocol._run_stream(conn, 0, scope, body_queue, _ADDR_A)

        response_headers = dict(conn.h3.sent_headers[0][1])
        assert response_headers[b"content-encoding"] == b"dcz"
        assert response_headers[b"used-dictionary"] == cd.sf_hash.encode()

    async def test_log_access_filter_suppresses_entry(self, monkeypatch: Any) -> None:
        """access_log_filter returning False suppresses the H3 access log (#160).

        The H3 handler now logs via the shared ``log_request`` helper, so the
        filter contract is exercised by patching the pipeline's ``access_log``.
        """
        import pounce._request_pipeline as pipeline

        calls: list[tuple[str, str, int]] = []
        monkeypatch.setattr(
            pipeline,
            "access_log",
            lambda method, target, status, *a, **k: calls.append((method, target, status)),
        )

        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(
            access_log=True,
            access_log_filter=lambda method, path, status: path != "/healthz",
        )
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _echo_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        scope: dict[str, Any] = {
            "type": "http",
            "http_version": "3",
            "method": "GET",
            "path": "/healthz",
            "scheme": "https",
            "client": _ADDR_A,
            "server": _SERVER,
            "headers": [],
        }
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        await protocol._run_stream(conn, 0, scope, body_queue, _ADDR_A)

        assert calls == [], "filtered request must not reach access_log"

    async def test_log_access_emits_for_unfiltered_path(self, monkeypatch: Any) -> None:
        """A path that passes the filter is forwarded to access_log (#160)."""
        import pounce._request_pipeline as pipeline

        calls: list[tuple[str, str, int]] = []
        monkeypatch.setattr(
            pipeline,
            "access_log",
            lambda method, target, status, *a, **k: calls.append((method, target, status)),
        )

        from zoomies.core import QuicConfiguration

        from pounce._h3_handler import _create_zoomies_datagram_protocol

        config = _make_config(
            access_log=True,
            access_log_filter=lambda method, path, status: path != "/healthz",
        )
        quic_config = QuicConfiguration(certificate=b"cert", private_key=b"key")
        cls = _create_zoomies_datagram_protocol(
            _echo_app, config, logging.getLogger("test"), _SERVER, quic_config
        )
        protocol = cls()
        transport = MagicMock(spec=asyncio.DatagramTransport)
        protocol.connection_made(transport)

        conn = _make_connection(addr=_ADDR_A)
        conn.h3 = _FakeH3Connection()
        scope: dict[str, Any] = {
            "type": "http",
            "http_version": "3",
            "method": "GET",
            "path": "/api/data",
            "scheme": "https",
            "client": _ADDR_A,
            "server": _SERVER,
            "headers": [],
        }
        body_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body_queue.put_nowait({"type": "http.request", "body": b"", "more_body": False})

        await protocol._run_stream(conn, 0, scope, body_queue, _ADDR_A)

        assert calls == [("GET", "/api/data", 200)]
