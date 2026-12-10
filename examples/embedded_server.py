"""
In-process embedded server.

``pounce.embedded`` runs one async worker on a background thread. ``start()``
returns after lifespan and worker startup, and ``stop()`` drains the listener
without installing signal handlers or printing a startup banner.

Run it:
    python examples/embedded_server.py

"""

import socket
from typing import Any

import pounce

type Scope = dict[str, Any]
type Receive = Any
type Send = Any

_BODY = b"Hello from embedded pounce!"
_HEADERS = [
    (b"content-type", b"text/plain; charset=utf-8"),
    (b"content-length", str(len(_BODY)).encode("ascii")),
]


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    """Return a short greeting for HTTP requests."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
        return

    # Worker startup, drain, and shutdown scopes are not HTTP requests.
    if scope["type"] != "http":
        return

    await receive()
    await send({"type": "http.response.start", "status": 200, "headers": _HEADERS})
    await send({"type": "http.response.body", "body": _BODY})


def main() -> None:
    """Serve one request on an ephemeral port, then stop."""
    with pounce.embedded(app) as server:
        print(server.url)
        with socket.create_connection((server.host, server.port), timeout=2) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            print(sock.recv(4096).decode())


if __name__ == "__main__":
    main()
