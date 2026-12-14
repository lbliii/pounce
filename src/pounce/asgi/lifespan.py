"""
ASGI lifespan handler.

Manages the ASGI lifespan protocol — sends startup/shutdown events to the
application and waits for completion. Used as an async context manager so
the server can bracket its run loop with lifespan events.

Handles apps that don't support lifespan — whether they raise an
exception or silently return for non-HTTP scopes.

"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

from pounce._errors import LifespanError
from pounce._types import ASGIApp
from pounce.config import ServerConfig

logger = logging.getLogger("pounce.lifespan")


@asynccontextmanager
async def run_lifespan(
    app: ASGIApp,
    config: ServerConfig,
    *,
    shutdown_deadline: Callable[[], float | None] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run the ASGI lifespan protocol as an async context manager.

    Sends lifespan.startup on entry, waits for the app to respond with
    lifespan.startup.complete, yields control to the caller, then sends
    lifespan.shutdown on exit.

    If the app doesn't support lifespan (raises an exception or returns
    silently during startup), the lifespan is treated as a no-op.

    The lifespan scope includes a "state" dict that the app can populate
    during startup. The caller receives this dict. Each request gets a shallow
    copy so that top-level keys are local and nested resources stay shared.

    Args:
        app: The ASGI application.
        config: Server configuration.
        shutdown_deadline: Absolute loop deadline shared with worker drain.

    Yields:
        dict[str, Any] — The startup namespace copied into each request scope.

    Raises:
        LifespanError: On startup failure or timeout.

    """
    startup_complete = asyncio.Event()
    shutdown_complete = asyncio.Event()
    startup_failed = False
    failure_message = ""
    app_finished = asyncio.Event()

    receive_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def receive() -> dict[str, Any]:
        return await receive_queue.get()

    async def send(message: dict[str, Any]) -> None:
        nonlocal startup_failed, failure_message

        msg_type = message["type"]

        if msg_type == "lifespan.startup.complete":
            startup_complete.set()
        elif msg_type == "lifespan.startup.failed":
            startup_failed = True
            failure_message = message.get("message", "")
            startup_complete.set()  # Unblock the waiter
        elif msg_type == "lifespan.shutdown.complete":
            shutdown_complete.set()

    # Create state dict that app can populate during startup
    # Request scope builders shallow-copy this namespace.
    state: dict[str, Any] = {}

    scope: dict[str, Any] = {
        "type": "lifespan",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "state": state,
    }

    # Run the app in a background task
    async def _run_app() -> None:
        try:
            await app(scope, receive, send)
        except Exception:
            # App raised during lifespan — not unusual, many apps
            # don't implement the lifespan protocol at all.  Log it
            # so startup failures aren't silently swallowed.
            logger.warning(
                "Application raised during lifespan protocol",
                exc_info=True,
            )
        finally:
            # If the app returned or raised without completing startup,
            # treat it as "lifespan not supported" and unblock the server.
            # This handles frameworks (like chirp) that silently return
            # for non-HTTP scopes instead of raising.
            if not startup_complete.is_set():
                startup_complete.set()
            app_finished.set()

    task = asyncio.create_task(_run_app())
    started = False

    try:
        # Send startup event
        await receive_queue.put({"type": "lifespan.startup"})

        # Wait for startup response with timeout
        try:
            await asyncio.wait_for(startup_complete.wait(), timeout=config.startup_timeout)
        except TimeoutError:
            startup_failed = True
            failure_message = (
                f"Lifespan startup timed out after {config.startup_timeout:.1f}s. "
                "Complete application startup within the configured timeout."
            )

        if startup_failed:
            raise LifespanError(
                f"Lifespan startup failed: {failure_message}"
                if failure_message
                else "Lifespan startup failed",
                code="POUNCE_LIFESPAN_STARTUP_FAILED",
                hint="Check your ASGI app's lifespan handler for exceptions at startup.",
            )

        started = True
        logger.info("Lifespan startup complete")
        yield state

    finally:
        # Send shutdown event
        if started and not app_finished.is_set():
            await receive_queue.put({"type": "lifespan.shutdown"})

            deadline = shutdown_deadline() if shutdown_deadline else None
            remaining = config.shutdown_timeout
            if deadline is not None:
                remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            try:
                async with asyncio.timeout(remaining):
                    await shutdown_complete.wait()
                logger.info("Lifespan shutdown complete")
            except TimeoutError:
                logger.warning(
                    "Lifespan shutdown timed out after %.1fs",
                    remaining,
                )

        # Cancel the app task if still running
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
