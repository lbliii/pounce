"""Exercise real HTTP/2 frames through worker ALPN dispatch and stream teardown."""

import asyncio
import socket
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

from pounce import ServerConfig
from pounce.lifecycle import BufferedCollector, ConnectionCompleted, ConnectionOpened
from pounce.worker import Worker

connection = pytest.importorskip("h2.connection")
events = pytest.importorskip("h2.events")
settings = pytest.importorskip("h2.settings")


class _Client:
    def __init__(self):
        self.h2 = connection.H2Connection()
        self.h2.initiate_connection()
        self.incoming = asyncio.StreamReader()
        self.frames = []
        self.arrived = asyncio.Event()

    def receive(self, data):
        self.frames.extend(self.h2.receive_data(data))
        self.arrived.set()

    def flush(self):
        data = self.h2.data_to_send()
        if data:
            self.incoming.feed_data(data)

    def headers(self, stream, path, *, websocket=False, extra=()):
        headers = [
            (":method", "CONNECT" if websocket else "GET"),
            (":scheme", "https"),
            (":authority", "localhost"),
            (":path", path),
        ]
        if websocket:
            headers.append((":protocol", "websocket"))
        self.h2.send_headers(stream, [*headers, *extra], end_stream=not websocket)

    async def wait_for(self, kind, stream=None):
        async with asyncio.timeout(2):
            while True:
                for event in self.frames:
                    if isinstance(event, kind) and (stream is None or event.stream_id == stream):
                        return event
                self.arrived.clear()
                await self.arrived.wait()

    def body(self, stream):
        return b"".join(
            event.data
            for event in self.frames
            if isinstance(event, events.DataReceived) and event.stream_id == stream
        )


@asynccontextmanager
async def _connected(app, **options):
    client = _Client()
    tls = MagicMock()
    tls.selected_alpn_protocol.return_value = "h2"
    writer = MagicMock(spec=asyncio.StreamWriter)
    writer.get_extra_info.side_effect = lambda name: {
        "ssl_object": tls,
        "peername": ("127.0.0.1", 3000),
    }.get(name)
    writer.write.side_effect = client.receive
    collector = BufferedCollector()
    config = ServerConfig(access_log=False, server_timing=True, **options)
    with socket.socket() as listener:
        worker = Worker(config, app, listener, lifecycle_collector=collector)
        worker.set_lifespan_state({"resource": "shared"})
        server = asyncio.create_task(
            worker._handle_connection(client.incoming, writer, peer_disconnected=asyncio.Event())
        )
        try:
            client.flush()
            await client.wait_for(events.SettingsAcknowledged)
            yield client
        finally:
            client.incoming.feed_eof()
            await asyncio.wait_for(server, 2)
        assert worker.is_idle()
        writer.wait_closed.assert_awaited_once()
        opened, closed = collector.flush()
        assert isinstance(opened, ConnectionOpened)
        assert opened.protocol == "h2"
        assert isinstance(closed, ConnectionCompleted)
        assert opened.connection_id == closed.connection_id


async def test_application_error_does_not_take_out_sibling_stream():
    async def app(scope, receive, send):
        assert scope["http_version"] == "2"
        assert scope["state"] == {"resource": "shared"}
        scope["state"]["path"] = scope["path"]
        if scope["path"] == "/failed":
            raise RuntimeError("application fixture failure")
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"healthy"})

    async with _connected(app) as client:
        client.headers(1, "/failed")
        client.headers(3, "/ok", extra=[("priority", "u=1, i")])
        client.flush()
        await client.wait_for(events.StreamEnded, 1)
        await client.wait_for(events.StreamEnded, 3)
        failed = await client.wait_for(events.ResponseReceived, 1)
        assert dict(failed.headers)[b":status"] == b"500"
        assert client.body(1) == b"Internal Server Error"
        assert client.body(3) == b"healthy"


@pytest.mark.parametrize("reset", [True, False])
async def test_peer_reset_and_eof_cancel_inflight_subscription(reset):
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def app(scope, receive, send):
        if scope["path"] == "/pending":
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()
        else:
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b"next"})

    async with _connected(app) as client:
        client.headers(1, "/pending")
        client.flush()
        await asyncio.wait_for(entered.wait(), 1)
        if reset:
            client.h2.reset_stream(1)
            client.headers(3, "/next")
            client.flush()
            await client.wait_for(events.StreamEnded, 3)
            assert client.body(3) == b"next"
            assert closed.is_set()
    assert closed.is_set()


async def test_zero_flow_control_window_resets_stalled_stream_only():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"ok"})

    async with _connected(app, write_timeout=0.1) as client:
        client.h2.update_settings({settings.SettingCodes.INITIAL_WINDOW_SIZE: 0})
        client.headers(1, "/blocked")
        client.flush()
        await client.wait_for(events.StreamReset, 1)
        assert not client.body(1)
        client.h2.update_settings({settings.SettingCodes.INITIAL_WINDOW_SIZE: 128})
        client.headers(3, "/ok")
        client.flush()
        await client.wait_for(events.StreamEnded, 3)
        assert client.body(3) == b"ok"


async def test_extended_connect_exchanges_binary_frames_and_subprotocol():
    ws = pytest.importorskip("wsproto.connection")
    ws_events = pytest.importorskip("wsproto.events")
    peer = ws.Connection(ws.ConnectionType.CLIENT)

    async def app(scope, receive, send):
        assert scope["type"] == "websocket"
        assert await receive() == {"type": "websocket.connect"}
        await send({"type": "websocket.accept", "subprotocol": "chat"})
        message = await receive()
        await send({"type": "websocket.send", "bytes": message["bytes"] + b"!"})
        await send({"type": "websocket.close", "code": 1000})

    async with _connected(app) as client:
        client.headers(1, "/live", websocket=True, extra=[("sec-websocket-protocol", "chat")])
        client.flush()
        response = await client.wait_for(events.ResponseReceived, 1)
        assert dict(response.headers)[b"sec-websocket-protocol"] == b"chat"
        data = peer.send(ws_events.Ping(payload=b"alive"))
        data += peer.send(ws_events.BytesMessage(data=b"hello"))
        client.h2.send_data(1, data)
        client.flush()
        await client.wait_for(events.StreamEnded, 1)
        peer.receive_data(client.body(1))
        pong, reply, close = peer.events()
        assert isinstance(pong, ws_events.Pong)
        assert pong.payload == b"alive"
        assert reply.data == b"hello!"
        assert close.code == 1000


async def test_extended_connect_rejected_with_multi_part_http_body():
    pytest.importorskip("wsproto")

    async def app(scope, receive, send):
        await receive()
        await send({"type": "websocket.http.response.start", "status": 403})
        await send({"type": "websocket.http.response.body", "body": b"join ", "more_body": True})
        await send({"type": "websocket.http.response.body", "body": b"first"})

    async with _connected(app) as client:
        client.headers(1, "/room", websocket=True)
        client.flush()
        await client.wait_for(events.StreamEnded, 1)
        response = await client.wait_for(events.ResponseReceived, 1)
        assert dict(response.headers)[b":status"] == b"403"
        assert client.body(1) == b"join first"


@pytest.mark.parametrize("client_close", [True, False])
async def test_extended_connect_peer_closes_release_receiver(client_close):
    ws = pytest.importorskip("wsproto.connection")
    ws_events = pytest.importorskip("wsproto.events")
    peer = ws.Connection(ws.ConnectionType.CLIENT)
    released = asyncio.Event()

    async def app(scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        try:
            await receive()
        finally:
            released.set()

    async with _connected(app) as client:
        client.headers(1, "/session", websocket=True)
        client.flush()
        await client.wait_for(events.ResponseReceived, 1)
        payload = peer.send(ws_events.CloseConnection(code=1000)) if client_close else b""
        client.h2.send_data(1, payload, end_stream=True)
        client.flush()
        await asyncio.wait_for(released.wait(), 1)


@pytest.mark.parametrize("encoded", [True, False])
async def test_compression_preserves_preencoded_or_event_stream_body(encoded):
    async def app(scope, receive, send):
        header = (
            (b"content-encoding", b"custom") if encoded else (b"content-type", b"text/event-stream")
        )
        await send({"type": "http.response.start", "status": 200, "headers": [header]})
        await send({"type": "http.response.body", "body": b"raw"})

    async with _connected(app, compression=True, compression_min_size=0) as client:
        client.headers(1, "/body", extra=[("accept-encoding", "gzip")])
        client.flush()
        await client.wait_for(events.StreamEnded, 1)
        response = await client.wait_for(events.ResponseReceived, 1)
        assert dict(response.headers).get(b"content-encoding") == (b"custom" if encoded else None)
        assert client.body(1) == b"raw"
