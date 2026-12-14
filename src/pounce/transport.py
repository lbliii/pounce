"""Shared cleanup for asyncio stream transports."""

import asyncio


async def close_writer(writer: asyncio.StreamWriter, timeout: float) -> None:
    """Allow a final flush, aborting if the peer stops reading or drain is cancelled."""
    try:
        writer.close()
        async with asyncio.timeout(timeout):
            await writer.wait_closed()
    except TimeoutError:
        writer.transport.abort()
    except asyncio.CancelledError:
        writer.transport.abort()
        raise
    except OSError:
        # A reset after the response is already a terminal connection outcome.
        return
