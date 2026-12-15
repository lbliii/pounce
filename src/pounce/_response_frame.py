"""Pre-built HTTP response framing for the fused sync and opt-in SSE paths.

Bypasses H1Protocol/h11 for the hot path — serializes response directly
to avoid protocol state machine overhead. Date header cached per-second
(RFC 7231 allows 1s resolution).
"""

from email.utils import formatdate
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import h11

    from pounce.protocols import H1Protocol


class HeaderInjectionError(ValueError):
    """Raised when a header name or value contains CR/LF characters.

    Prevents response-splitting attacks when callers forward untrusted
    data into response headers.
    """


def _validate_header_bytes(name: bytes, value: bytes) -> None:
    """Reject CR/LF in header names or values (RFC 9110 §5.5)."""
    if b"\r" in name or b"\n" in name or b":" in name:
        raise HeaderInjectionError(f"invalid header name: {name!r}")
    if b"\r" in value or b"\n" in value:
        raise HeaderInjectionError(f"invalid header value for {name!r}: {value!r}")


def serialize_raw_response(
    status: int,
    headers: tuple[tuple[bytes, bytes], ...],
    body: bytes,
    *,
    server_header: str = "pounce",
    date_header: bytes | None = None,
) -> bytes:
    """Serialize a full HTTP/1.1 response without using h11.

    Args:
        status: HTTP status code.
        headers: Response headers as (name, value) byte pairs.
        body: Response body bytes.
        server_header: Value for Server header.
        date_header: Pre-formatted Date header (e.g. b"date: Wed, 11 Mar 2025 12:00:00 GMT\\r\\n").
            If None, omitted (client may cache less effectively).

    Returns:
        Complete HTTP/1.1 response bytes ready for socket.sendall().
    """
    head, _ = serialize_raw_response_parts(
        status, headers, body, server_header=server_header, date_header=date_header
    )
    return head + body


def serialize_raw_response_parts(
    status: int,
    headers: tuple[tuple[bytes, bytes], ...],
    body: bytes,
    *,
    server_header: str = "pounce",
    date_header: bytes | None = None,
) -> tuple[bytes, bytes]:
    """Serialize HTTP/1.1 response as (head, body) for scatter-gather send.

    Use with socket.sendmsg([head, body]) to avoid concatenation.
    """
    parts: list[bytes] = []
    reason = _STATUS_REASONS.get(status, b"OK")
    parts.append(b"HTTP/1.1 " + str(status).encode() + b" " + reason + b"\r\n")
    parts.append(b"server: " + server_header.encode() + b"\r\n")
    if date_header is not None:
        parts.append(date_header)
    for name, value in headers:
        _validate_header_bytes(name, value)
        parts.append(name + b": " + value + b"\r\n")
    parts.append(b"\r\n")
    head = b"".join(parts)
    return (head, body)


def get_date_header_bytes() -> bytes:
    """RFC 7231 Date header value, e.g. b'date: Wed, 11 Mar 2025 12:00:00 GMT\\r\\n'."""
    return b"date: " + formatdate(usegmt=True).encode() + b"\r\n"


# Common status reason phrases — avoid dict lookup for 200
_STATUS_REASONS: dict[int, bytes] = {
    200: b"OK",
    201: b"Created",
    204: b"No Content",
    301: b"Moved Permanently",
    302: b"Found",
    303: b"See Other",
    304: b"Not Modified",
    400: b"Bad Request",
    401: b"Unauthorized",
    403: b"Forbidden",
    404: b"Not Found",
    405: b"Method Not Allowed",
    413: b"Content Too Large",
    422: b"Unprocessable Entity",
    500: b"Internal Server Error",
    501: b"Not Implemented",
    502: b"Bad Gateway",
    503: b"Service Unavailable",
}


class ChunkedSSE:
    """Reuse verified SSE chunks only inside one HTTP/1 response.

    The first data event must prove this socket uses h11's chunked encoding.
    Chunked data has no outstanding length counter and leaves SEND_BODY
    unchanged. Never reuse this object across forwarding calls or responses.
    The bridge still owns the greeting, EndOfMessage and keep-alive cycle.
    """

    __slots__ = ("_chunked", "_protocol", "_sending")

    def __init__(self, protocol: H1Protocol) -> None:
        import h11

        self._protocol = protocol
        self._sending = h11.SEND_BODY
        self._chunked = False

    def __call__(self, frame: tuple[h11.Data, bytes, bytes, bytes]) -> bytes:
        protocol = self._protocol
        if self._chunked and protocol.our_state is self._sending:
            return frame[3]

        event, head, tail, wire = frame
        parts = protocol.send_data_parts(event)
        if len(parts) == 3 and parts[1] is event.data and parts[0] == head and parts[2] == tail:
            self._chunked = True
            return wire
        return b"".join(parts)
