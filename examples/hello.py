"""
Minimal ASGI "Hello, World!" application.

Serve this file from the repository root with Python 3.14+ and bengal-pounce.

Run it:
    pounce serve --app examples.hello:app

Then visit http://127.0.0.1:8000/ in a browser or:
    curl http://127.0.0.1:8000/

"""

from typing import Any

type Scope = dict[str, Any]
type Receive = Any
type Send = Any


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    """Return the same greeting for every HTTP request."""
    if scope["type"] != "http":
        return

    headers = [(b"content-type", b"text/plain; charset=utf-8")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"Hello, World!"})
