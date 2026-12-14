"""Generated HTTP/1.1 round trips through one real, embedded ASGI server."""

import asyncio
from collections.abc import Iterator
from http.client import HTTPConnection

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pounce import Receive, Scope, Send, embedded
from tests.conftest import with_lifespan


@with_lifespan
async def _roundtrip(scope: Scope, receive: Receive, send: Send) -> None:
    """Read the entire request, then reply inline or in several ASGI messages."""
    body = bytearray()
    while True:
        message = await receive()
        assert message["type"] == "http.request"
        body.extend(message.get("body", b""))
        if not message.get("more_body", False):
            break

    payload = scope["path"].encode() + b":" + body
    streaming = scope["path"].startswith("/stream/")
    headers = [] if streaming else [(b"content-length", str(len(payload)).encode())]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    if streaming:
        split = len(payload) // 2
        await send({"type": "http.response.body", "body": payload[:split], "more_body": True})
        await asyncio.sleep(0)
        payload = payload[split:]
    await send({"type": "http.response.body", "body": payload})


@pytest.fixture(scope="module")
def endpoint() -> Iterator[tuple[str, int]]:
    with embedded(_roundtrip, compression=False) as server:
        yield server.host, server.port


@settings(max_examples=100, deadline=None)
@given(
    exchanges=st.lists(
        st.tuples(
            st.sampled_from(["inline", "stream"]),
            st.booleans(),
            st.lists(st.binary(min_size=1, max_size=512), min_size=1, max_size=6),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_generated_streams_preserve_bytes_and_keepalive(
    endpoint: tuple[str, int], exchanges: list[tuple[str, bool, list[bytes]]]
) -> None:
    """Vary upload and response framing independently, then verify a final read."""
    client = HTTPConnection(*endpoint, timeout=3)
    try:
        client.connect()
        connection = client.sock
        for index, (mode, chunked, chunks) in enumerate(exchanges):
            path = f"/{mode}/{index}"
            body = b"".join(chunks)
            client.request("POST", path, chunks if chunked else body, encode_chunked=chunked)
            response = client.getresponse()
            assert response.status == 200
            assert response.read() == path.encode() + b":" + body
            assert client.sock is connection

        client.request("GET", "/done")
        final = client.getresponse()
        assert final.status == 200
        assert final.read() == b"/done:"
        assert client.sock is connection
    finally:
        client.close()
