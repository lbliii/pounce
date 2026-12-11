"""
ASGI protocol bridge.

Translates between pounce's internal connection handling and the ASGI 3.0
protocol that applications expect (scope, receive, send).

Modules:
- bridge: Constructs ASGI scope/receive/send for HTTP requests
- ws_bridge: Constructs ASGI scope/receive/send for WebSocket connections
- lifespan: ASGI lifespan protocol (startup/shutdown events)

"""

from pounce.asgi._scope import connection_peer, reset_connection_peer, set_connection_peer
from pounce.asgi.bridge import SendState, build_scope, create_receive, create_send
from pounce.asgi.h2_bridge import build_h2_scope, create_h2_receive, create_h2_send
from pounce.asgi.lifespan import run_lifespan
from pounce.asgi.ws_bridge import build_ws_scope, create_ws_receive, create_ws_send

__all__ = [
    "SendState",
    "build_h2_scope",
    "build_scope",
    "build_ws_scope",
    "connection_peer",
    "create_h2_receive",
    "create_h2_send",
    "create_receive",
    "create_send",
    "create_ws_receive",
    "create_ws_send",
    "reset_connection_peer",
    "run_lifespan",
    "set_connection_peer",
]
