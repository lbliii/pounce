"""A slow close must not hold a worker slot open."""

import asyncio
from unittest.mock import Mock

import pytest

from pounce.transport import close_writer


@pytest.mark.parametrize("outcome", ["cancel", "timeout", "flush"])
async def test_close_writer_bounds_flush_and_propagates_cancellation(outcome: str) -> None:
    writer = Mock(spec=asyncio.StreamWriter)
    entered = asyncio.Event()
    released = asyncio.Event()

    async def flush():
        entered.set()
        await released.wait()

    writer.wait_closed.side_effect = flush
    close = asyncio.create_task(close_writer(writer, 0.01 if outcome == "timeout" else 1))
    await asyncio.wait_for(entered.wait(), 1)
    if outcome == "cancel":
        close.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close
    else:
        if outcome == "flush":
            released.set()
        await asyncio.wait_for(close, 1)
    writer.close.assert_called_once_with()
    if outcome == "flush":
        writer.transport.abort.assert_not_called()
    else:
        writer.transport.abort.assert_called_once_with()
