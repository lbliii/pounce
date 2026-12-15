"""
Protocol handlers for HTTP/1.1, HTTP/2, and WebSocket.

Each protocol module translates between raw bytes on the wire and typed
protocol events. Protocol handlers are sans-I/O — they accept bytes and
return bytes, never touching sockets or asyncio directly.

Modules:
- _base: Event types and ProtocolHandler contract
- h1: HTTP/1.1 via h11 (phase 1)
- h2: HTTP/2 via h2 library (phase 3)
- ws: WebSocket via wsproto (phase 3)

"""

from typing import TYPE_CHECKING, Any

from pounce.protocols._base import (
    BodyReceived,
    ConnectionClosed,
    ProtocolEvent,
    ProtocolHandler,
    RequestReceived,
    Upgraded,
    WebSocketConnected,
    WebSocketDataReceived,
    WebSocketDisconnected,
)
from pounce.protocols.h1 import H1Protocol

if TYPE_CHECKING:
    from pounce.protocols.h2 import (
        H2BodyReceived,
        H2Connection,
        H2GoAway,
        H2RequestReceived,
        H2StreamReset,
        H2WebSocketRequest,
        H2WindowUpdated,
    )
    from pounce.protocols.ws import WSProtocol


def __getattr__(name: str) -> Any:
    """Leave the optional protocol stacks unloaded on HTTP/1.1-only servers."""
    if name == "WSProtocol":
        from pounce.protocols.ws import WSProtocol

        return WSProtocol
    if name.startswith("H2") and name in __all__:
        from pounce.protocols import h2

        return getattr(h2, name)
    raise AttributeError(f"The protocol module {__name__!r} has no attribute {name!r}.")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "BodyReceived",
    "ConnectionClosed",
    "H1Protocol",
    "H2BodyReceived",
    "H2Connection",
    "H2GoAway",
    "H2RequestReceived",
    "H2StreamReset",
    "H2WebSocketRequest",
    "H2WindowUpdated",
    "ProtocolEvent",
    "ProtocolHandler",
    "RequestReceived",
    "Upgraded",
    "WSProtocol",
    "WebSocketConnected",
    "WebSocketDataReceived",
    "WebSocketDisconnected",
]
