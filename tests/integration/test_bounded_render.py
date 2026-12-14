"""Real HTTP and worker ownership checks for the opt-in render example."""

import asyncio
from contextvars import ContextVar
from http.client import HTTPConnection
from threading import Event

import pytest

import pounce
from examples.bounded_render import RenderBusyError, RenderPool, create_app


@pytest.mark.timeout(15)
def test_report_escapes_the_request_label_over_http() -> None:
    pytest.importorskip("chirp")
    pool = RenderPool(workers=1, capacity=1)
    try:
        with pounce.embedded(create_app(pool)) as server:
            client = HTTPConnection(server.host, server.port, timeout=5)
            try:
                for label in ("a", "b"):
                    client.request("GET", "/report", headers={"X-Report-Label": f"<{label}>"})
                    response = client.getresponse()
                    assert response.status == 200
                    assert response.read().startswith(f"<h1>&lt;{label}&gt;</h1>".encode())
            finally:
                client.close()
    finally:
        pool.close()


@pytest.mark.timeout(15)
def test_cancellation_preserves_capacity_and_request_isolation() -> None:
    pool = RenderPool(workers=1, capacity=2)
    release = Event()
    entered = Event()
    viewer = ContextVar("viewer", default="unset")
    rendered = []

    def render(label: str) -> str:
        assert viewer.get() == "unset"
        viewer.set(label)
        rendered.append(label)
        if label == "first":
            entered.set()
            assert release.wait(timeout=5)
        return label

    async def run() -> None:
        viewer.set("request")
        running = asyncio.create_task(pool.run(render, "first"))
        assert await asyncio.to_thread(entered.wait, 5)
        queued = asyncio.create_task(pool.run(render, "second"))
        await asyncio.sleep(0)
        for task in (running, queued):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        with pytest.raises(RenderBusyError):
            await pool.run(render, "third")

        release.set()
        async with asyncio.timeout(5):
            while True:
                try:
                    assert await pool.run(render, "last") == "last"
                except RenderBusyError:
                    await asyncio.sleep(0)
                else:
                    break
        assert rendered == ["first", "last"]
        assert viewer.get() == "request"

    try:
        asyncio.run(run())
    finally:
        release.set()
        pool.close()


@pytest.mark.timeout(15)
def test_full_render_pool_rejects_reports_but_serves_health() -> None:
    pytest.importorskip("chirp")
    pool = RenderPool(workers=1, capacity=1)
    entered = Event()
    release = Event()

    def blocked(label: str) -> str:
        entered.set()
        assert release.wait(timeout=5)
        return label

    async def exercise() -> None:
        active = asyncio.create_task(pool.run(blocked, "active"))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            with pounce.embedded(create_app(pool)) as server:
                client = HTTPConnection(server.host, server.port, timeout=3)
                try:
                    client.request("GET", "/report")
                    response = client.getresponse()
                    assert response.status == 503
                    assert b"Retry later" in response.read()
                    client.request("GET", "/health")
                    response = client.getresponse()
                    assert response.status == 200
                    assert response.read() == b"ready"
                finally:
                    client.close()
        finally:
            release.set()
            assert await active == "active"

    try:
        asyncio.run(exercise())
    finally:
        pool.close()
