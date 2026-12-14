"""Exercise connection ownership through real loopback test servers."""

import asyncio
import socket

import httpx
import pytest

from pounce.testing import RoundRobinTestProxy, TestServer, serve
from tests.conftest import with_lifespan


def _backend(name: bytes):
    @with_lifespan
    async def app(scope, receive, send):
        await receive()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", str(len(name)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": name})

    return app


async def test_backend_pinned_until_disconnect_and_reset_on_restart():
    async with TestServer(_backend(b"first")) as first, serve(_backend(b"second")) as second:
        proxy = RoundRobinTestProxy([first, second])
        with proxy:
            with pytest.raises(RuntimeError, match="already running"):
                proxy.start()
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(proxy.url)).content == b"first"
                assert (await client.get(proxy.url)).content == b"first"
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(proxy.url)).content == b"second"
            # Stop after an odd number of connections so the reset is observable.
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(proxy.url)).content == b"first"
        assert not proxy.is_running
        with pytest.raises(RuntimeError, match="not started"):
            _ = proxy.port

        with proxy:
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(proxy.url)).content == b"first"
    assert not first.is_running
    assert not second.is_running


def test_listener_failure_preserves_cause_and_allows_retry():
    with TestServer(_backend(b"ready")) as backend:
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            proxy = RoundRobinTestProxy([backend], port=occupied.getsockname()[1])
            with pytest.raises(RuntimeError, match="could not start") as failed:
                proxy.start()
            assert isinstance(failed.value.__cause__, OSError)
            assert not proxy.is_running
        with proxy:
            assert proxy.is_running


async def test_stop_releases_active_client_without_backend_shutdown():
    async with serve(_backend(b"ok")) as backend:
        proxy = RoundRobinTestProxy([backend])
        with proxy:
            reader, writer = await asyncio.open_connection(proxy.host, proxy.port)
            try:
                writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                await writer.drain()
                async with asyncio.timeout(5):
                    await reader.readuntil(b"\r\n\r\n")
                    assert await reader.readexactly(2) == b"ok"
                    proxy.stop()
                    assert await reader.read() == b""
            finally:
                writer.close()
                await writer.wait_closed()
        assert backend.is_running
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(backend.url)).content == b"ok"
