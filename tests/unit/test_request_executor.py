"""Worker threads must outlive requests without retaining their bindings."""

import asyncio
import gc
import weakref
from contextvars import ContextVar
from http.client import HTTPConnection

from pounce import embedded
from pounce.executor import RequestExecutor


class Snapshot:
    pass


async def test_executor_releases_first_request_and_preserves_explicit_context():
    current = ContextVar[Snapshot | None]("current", default=None)
    loop = asyncio.get_running_loop()
    with RequestExecutor(max_workers=1) as pool:
        loop.set_default_executor(pool)
        first = Snapshot()
        reference = weakref.ref(first)
        with current.set(first):
            assert await asyncio.to_thread(current.get) is first
            assert await loop.run_in_executor(None, current.get) is None
        del first
        await asyncio.sleep(0)
        gc.collect()
        assert reference() is None


def test_executor_jobs_cannot_leave_context_for_the_next_job():
    current = ContextVar[str]("name", default="unset")

    def update(*, name: str) -> str:
        current.set(name)
        return current.get()

    with RequestExecutor(max_workers=1) as pool:
        assert pool.submit(update, name="local").result(timeout=2) == "local"
        assert pool.submit(current.get).result(timeout=2) == "unset"


def test_embedded_pool_never_inherits_first_request_context():
    current = ContextVar("request", default="unset")

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
        elif scope["type"] == "http":
            with current.set(scope["path"]):
                explicit = await asyncio.to_thread(current.get)
                implicit = await asyncio.get_running_loop().run_in_executor(None, current.get)
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": f"{explicit} {implicit}".encode()})

    with embedded(app, executor_threads_per_worker=1) as server:
        client = HTTPConnection(server.host, server.port, timeout=3)
        try:
            for path in ("/first", "/second"):
                client.request("GET", path)
                response = client.getresponse()
                assert response.status == 200
                assert response.read() == f"{path} unset".encode()
        finally:
            client.close()
