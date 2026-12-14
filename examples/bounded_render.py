"""Share a small, bounded CPU pool across Pounce's async worker threads.

Run with free-threaded Python and the chirp extra installed:
    PYTHON_GIL=0 python examples/bounded_render.py

Compare GET /health with GET /report while several reports are rendering.
Use this pattern for pure full-page renders with explicit immutable inputs.
Chirp's normal Template/Page path handles automatic context, partial responses
and view tracing. Keep those handlers on their normal path.
"""

import asyncio
import logging
import sys
from collections.abc import Callable
from contextvars import Context
from threading import BoundedSemaphore, Event

import pounce
from pounce.executor import RequestExecutor

_log = logging.getLogger(__name__)


class RenderBusyError(Exception):
    """All render slots are occupied."""


class RenderPool:
    """One pool for the app. Only submitted jobs count against capacity."""

    def __init__(self, workers: int, capacity: int) -> None:
        if capacity < workers:
            raise ValueError("Render capacity must cover all render workers")
        self._slots = BoundedSemaphore(capacity)
        self._executor = RequestExecutor(workers, thread_name_prefix="render")

    async def run(self, render: Callable[[str], str], label: str) -> str:
        if not self._slots.acquire(blocking=False):
            raise RenderBusyError
        abandoned = Event()

        def work() -> str:
            # A queued job can be skipped. An active render must finish.
            if abandoned.is_set():
                return ""
            return render(label)

        try:
            job = self._executor.submit(work)
        except BaseException:
            self._slots.release()
            raise
        # Cancelling an asyncio waiter cannot remove its queued work item.
        # Return the slot only when the executor is done with the job.
        job.add_done_callback(lambda _: self._slots.release())
        result = asyncio.wrap_future(job)
        try:
            return await asyncio.shield(result)
        except asyncio.CancelledError:
            abandoned.set()
            result.add_done_callback(_report_failure, context=Context())
            raise

    def close(self) -> None:
        """Drain running work after the server stops accepting requests."""
        self._executor.shutdown(wait=True, cancel_futures=True)


def _report_failure(result: asyncio.Future[str]) -> None:
    if not result.cancelled() and (error := result.exception()) is not None:
        _log.error("Abandoned render failed", exc_info=error)


def create_app(pool: RenderPool):
    from chirp import App, Request, Response
    from kida import DictLoader, Environment

    env = Environment(
        loader=DictLoader(
            {"report.html": "<h1>{{ label }}</h1>{% for row in rows %}<p>{{ row }}</p>{% end %}"}
        ),
        autoescape=True,
        auto_reload=False,
    )
    template = env.get_template("report.html")
    rows = tuple(f"Example row {i}" for i in range(10_000))

    def render(label: str) -> str:
        # No ambient request, session, socket, mutable state or I/O here.
        return template.render(label=label, rows=rows)

    app = App()

    @app.route("/health")
    async def health() -> str:
        return "ready"

    @app.route("/report")
    async def report(request: Request) -> Response:
        # Authorize and select the data on the request loop before submitting.
        label = request.headers.get("x-report-label", "Report")[:100]
        try:
            html = await pool.run(render, label)
        except RenderBusyError:
            return Response(status=503, body="Report capacity reached. Retry later.")
        return Response(
            body=html, content_type="text/html; charset=utf-8", render_intent="full_page"
        )

    return app


if __name__ == "__main__":
    if sys._is_gil_enabled():
        raise SystemExit("Run this example under free-threaded Python with PYTHON_GIL=0.")
    # Illustrative limits for two async worker loops plus two render threads.
    pool = RenderPool(workers=2, capacity=20)
    try:
        pounce.run(create_app(pool), host="127.0.0.1", port=8000, workers=2, worker_mode="async")
    finally:
        pool.close()
