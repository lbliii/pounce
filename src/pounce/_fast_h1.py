"""
Complete HTTP/1.1 request reader for the sync worker.

Request-head parsing and policy live in ``pounce.protocols.h1_parse``.
This module keeps the historical ``parse_request`` helper: it waits for a
complete Content-Length body and reports leftover bytes for pipelining.
Chunked bodies are flagged so the sync worker can reject them.
"""

from typing import Final

from pounce._errors import ParseError
from pounce.protocols._base import RequestReceived
from pounce.protocols.h1_parse import DEFAULT_MAX_HEADERS, read_request_head

# Historical sync-parser default; ServerConfig.max_header_size is 64 KiB
# and the worker always passes the configured value.
_MAX_HEADER_SIZE: Final = 16384

__all__ = ["ParseError", "parse_request"]


def parse_request(
    buf: memoryview,
    length: int,
    *,
    max_headers: int = DEFAULT_MAX_HEADERS,
    max_header_size: int = _MAX_HEADER_SIZE,
) -> tuple[RequestReceived | None, bytes, int, bool]:
    """Parse an HTTP request from a buffer.

    Returns:
        (request, body, consumed, chunked) on success.
        (None, b"", 0, False) if the buffer doesn't contain a complete
        request yet (need more data).

    Raises:
        ParseError: The request is malformed — caller should send 400
        and close the connection.

    The *consumed* count tells the caller how many bytes were used,
    allowing leftover data to be carried forward for pipelining.
    The *chunked* flag indicates Transfer-Encoding: chunked was present.
    """
    parsed = read_request_head(
        buf,
        length,
        max_headers=max_headers,
        max_header_size=max_header_size,
    )
    if parsed is None:
        return (None, b"", 0, False)

    request, header_end, content_length, chunked = parsed
    body_start = header_end + 4
    if chunked:
        body_length = 0
    elif content_length >= 0:
        body_length = content_length
    else:
        body_length = 0

    consumed = body_start + body_length
    if consumed > length:
        return (None, b"", 0, False)

    body = bytes(buf[body_start : body_start + body_length]) if body_length > 0 else b""
    return (request, body, consumed, chunked)
