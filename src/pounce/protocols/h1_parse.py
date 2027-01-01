"""Strict single-pass HTTP/1.1 request-head parser.

Every worker path — sync ``parse_request``, async ``H1Protocol``, and
pipelined follow-ups — uses this module. Framing, token, Host, and limit
checks live here so the two former parsers cannot disagree.

The happy path validates the whole header block with C-level scans
(CR/LF counts and one precompiled regex), then splits once and
partitions each line. A failed regex walks the lines only to choose the
specific ``POUNCE_PARSE_*`` code. Incomplete heads return ``None``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from pounce._errors import ParseError
from pounce.protocols._base import RequestReceived

DEFAULT_MAX_HEADERS = 100
DEFAULT_MAX_HEADER_SIZE = 65_536

_CRLF: Final = b"\r\n"
_CRLFCRLF: Final = b"\r\n\r\n"
_COLON: Final = b":"
_COLON_SPACE: Final = b": "
_SPACE: Final = b" "
_HTTP_1_1: Final = "1.1"
_HTTP_1_0: Final = "1.0"
_CONTENT_LENGTH: Final = b"content-length"
_TRANSFER_ENCODING: Final = b"transfer-encoding"
_HOST: Final = b"host"
_CHUNKED: Final = b"chunked"

_TCHAR: Final = rb"[!#$%&'*+\-.^_`|~0-9A-Za-z]"
_COMMON_METHODS: Final = frozenset(
    (b"GET", b"POST", b"HEAD", b"PUT", b"DELETE", b"OPTIONS", b"PATCH")
)
_METHOD_RE: Final = re.compile(rb"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")
# One C-level syntax check for the whole head, including the CRLFCRLF terminator.
# Field values allow HTAB, SP, VCHAR, and obs-text. Targets are VCHAR (RFC 9112).
_HEAD_RE: Final = re.compile(
    _TCHAR
    + rb"+ [\x21-\x7e]+ HTTP/1\.[01]"
    + rb"(?:\r\n"
    + _TCHAR
    + rb"+:[ \t]*[\x09\x20-\x7e\x80-\xff]*)*"
    + rb"\r\n\r\n"
)
_TCHAR_BYTES: Final = (
    b"!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)
_VALUE_OK: Final = bytes((0x09, *range(0x20, 0x7F), *range(0x80, 0x100)))
_TARGET_BAD: Final = bytes((*range(0x20), *range(0x7F, 0x100)))
_MAX_CONTENT_LENGTH_DIGITS: Final = 20


@dataclass(frozen=True, slots=True)
class ParsedRequestHead:
    """A validated request head and the framing fields derived from it."""

    request: RequestReceived
    header_end: int
    content_length: int
    chunked: bool


def _as_bytes(buf: bytes | bytearray | memoryview, length: int | None) -> bytes:
    """Return the readable prefix of *buf* as ``bytes``."""
    if isinstance(buf, memoryview):
        view = buf if length is None else buf[:length]
        return view.tobytes()
    data = buf if isinstance(buf, bytes) else bytes(buf)
    if length is None or length == len(data):
        return data
    return data[:length]


def _enforce_header_block_size(size: int, max_header_size: int) -> None:
    """Reject a header block larger than ``max_header_size``."""
    if size > max_header_size:
        raise ParseError(
            "Request headers too large",
            code="POUNCE_PARSE_HEADERS_TOO_LARGE",
            hint=f"Increase max_header_size (current: {max_header_size} bytes).",
        )


def _crlf_block_ok(head: bytes) -> bool:
    """Return True when every CR and LF in *head* belongs to a CRLF pair."""
    pairs = head.count(_CRLF)
    return head.count(b"\r") == pairs and head.count(b"\n") == pairs


def _parse_content_length(value: bytes, current: int) -> int:
    """Return the Content-Length integer, rejecting duplicates and non-digits."""
    if current != -1:
        raise ParseError(
            "Duplicate Content-Length header",
            code="POUNCE_PARSE_DUPLICATE_CONTENT_LENGTH",
        )
    # RFC 9112 ignores leading/trailing OWS; RFC 9110 §8.6 then requires 1*DIGIT.
    cl_value = value.strip(b" \t")
    if cl_value.startswith(b"-") and cl_value[1:].isdigit():
        raise ParseError(
            "Negative Content-Length",
            code="POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
        )
    if not cl_value or len(cl_value) > _MAX_CONTENT_LENGTH_DIGITS or not cl_value.isdigit():
        raise ParseError(
            "Invalid Content-Length value",
            code="POUNCE_PARSE_BAD_CONTENT_LENGTH",
        )
    return int(cl_value)


def _validate_parsed_headers(
    headers: Sequence[tuple[bytes, bytes]],
    *,
    max_headers: int,
) -> tuple[int, bool]:
    """Apply framing and limit checks to an already parsed header list.

    Runtime request parsing uses the single-pass head parser. This helper
    keeps the historical policy entry point for tests.
    """
    if len(headers) > max_headers:
        raise ParseError(
            "Too many headers",
            code="POUNCE_PARSE_TOO_MANY_HEADERS",
            hint=f"Increase max_headers (current: {max_headers}).",
        )

    content_length = -1
    transfer_count = 0
    transfer_encoding: bytes | None = None
    host_count = 0
    for name, value in headers:
        name_lower = name.lower()
        if name_lower == _CONTENT_LENGTH:
            content_length = _parse_content_length(value, content_length)
        elif name_lower == _TRANSFER_ENCODING:
            transfer_count += 1
            transfer_encoding = value
        elif name_lower == _HOST:
            host_count += 1
            if host_count > 1:
                raise ParseError(
                    "Duplicate Host header",
                    code="POUNCE_PARSE_DUPLICATE_HOST",
                )

    chunked = False
    if transfer_count:
        if content_length >= 0:
            raise ParseError(
                "Content-Length with Transfer-Encoding",
                code="POUNCE_PARSE_SMUGGLING_CL_TE",
                hint="RFC 9112 forbids both headers on the same request.",
            )
        if (
            transfer_count != 1
            or transfer_encoding is None
            or transfer_encoding.strip().lower() != _CHUNKED
        ):
            raise ParseError(
                "Transfer-Encoding final coding is not chunked",
                code="POUNCE_PARSE_BAD_TRANSFER_ENCODING",
                hint="HTTP/1.1 request bodies need chunked as the final coding.",
            )
        chunked = True
    return content_length, chunked


def parse_request_head(
    buf: bytes | bytearray | memoryview,
    length: int | None = None,
    *,
    max_headers: int = DEFAULT_MAX_HEADERS,
    max_header_size: int = DEFAULT_MAX_HEADER_SIZE,
) -> ParsedRequestHead | None:
    """Parse and validate one HTTP/1.1 request head.

    Returns:
        The parsed head, or ``None`` when the header block is incomplete.

    Raises:
        ParseError: The request head is malformed or exceeds a limit.
    """
    parsed = read_request_head(
        buf,
        length,
        max_headers=max_headers,
        max_header_size=max_header_size,
    )
    if parsed is None:
        return None
    request, header_end, content_length, chunked = parsed
    return ParsedRequestHead(
        request=request,
        header_end=header_end,
        content_length=content_length,
        chunked=chunked,
    )


def read_request_head(
    buf: bytes | bytearray | memoryview,
    length: int | None = None,
    *,
    max_headers: int = DEFAULT_MAX_HEADERS,
    max_header_size: int = DEFAULT_MAX_HEADER_SIZE,
) -> tuple[RequestReceived, int, int, bool] | None:
    """Parse a request head and return ``(request, header_end, content_length, chunked)``.

    Same validation as :func:`parse_request_head`, without the result dataclass.
    """
    data = _as_bytes(buf, length)
    header_end = data.find(_CRLFCRLF)
    if header_end == -1:
        _enforce_header_block_size(len(data), max_header_size)
        return None

    _enforce_header_block_size(header_end, max_header_size)
    request, content_length, chunked = _read_validated_head(
        data, header_end, max_headers=max_headers
    )
    return request, header_end, content_length, chunked


def _read_validated_head(
    data: bytes,
    header_end: int,
    *,
    max_headers: int,
) -> tuple[RequestReceived, int, bool]:
    """Validate *data* through *header_end* and build the request."""
    head = data[:header_end]
    matched = _HEAD_RE.match(data, 0, header_end + 4)
    if matched is None or matched.end() != header_end + 4:
        _reject_malformed_head(head)
    return _parse_validated_head(head, max_headers=max_headers)


def _parse_validated_head(head: bytes, *, max_headers: int) -> tuple[RequestReceived, int, bool]:
    """Build the request from a head that already passed the block regex."""
    lines = head.split(_CRLF)
    first_line = lines[0]
    sp1 = first_line.find(_SPACE)
    sp2 = first_line.find(_SPACE, sp1 + 1)
    method = first_line[:sp1]
    target = first_line[sp1 + 1 : sp2]
    http_version = _HTTP_1_1 if first_line[sp2 + 1 :] == b"HTTP/1.1" else _HTTP_1_0

    headers: list[tuple[bytes, bytes]] = []
    headers_append = headers.append
    content_length = -1
    transfer_encoding: bytes | None = None
    transfer_count = 0
    host_count = 0

    for line in lines[1:]:
        if len(headers) >= max_headers:
            raise ParseError(
                "Too many headers",
                code="POUNCE_PARSE_TOO_MANY_HEADERS",
                hint=f"Increase max_headers (current: {max_headers}).",
            )
        name, sep, value = line.partition(_COLON_SPACE)
        if not sep:
            name, _sep, value = line.partition(_COLON)
        # RFC 9110 §5.5: exclude leading and trailing SP/HTAB from the field value.
        # partition(_COLON_SPACE) consumes only the first SP after the colon.
        value = value.lstrip(b" \t")
        if value.endswith((b" ", b"\t")):
            value = value.rstrip(b" \t")
        name_lower = name.lower()
        if name_lower == _CONTENT_LENGTH:
            content_length = _parse_content_length(value, content_length)
        elif name_lower == _TRANSFER_ENCODING:
            transfer_count += 1
            transfer_encoding = value
        elif name_lower == _HOST:
            host_count += 1
            if host_count > 1:
                raise ParseError(
                    "Duplicate Host header",
                    code="POUNCE_PARSE_DUPLICATE_HOST",
                )
        headers_append((name_lower, value))

    if http_version == _HTTP_1_1 and host_count == 0:
        raise ParseError(
            "Missing Host header",
            code="POUNCE_PARSE_MISSING_HOST",
            hint="HTTP/1.1 requests must include exactly one Host header.",
        )

    chunked = False
    if transfer_count:
        if content_length >= 0:
            raise ParseError(
                "Content-Length with Transfer-Encoding",
                code="POUNCE_PARSE_SMUGGLING_CL_TE",
                hint="RFC 9112 forbids both headers on the same request.",
            )
        # h11 only accepts a single Transfer-Encoding: chunked. Match that
        # framing so an accepted head can still be decoded on the async path.
        if (
            transfer_count != 1
            or transfer_encoding is None
            or transfer_encoding.strip().lower() != _CHUNKED
        ):
            raise ParseError(
                "Transfer-Encoding final coding is not chunked",
                code="POUNCE_PARSE_BAD_TRANSFER_ENCODING",
                hint="HTTP/1.1 request bodies need chunked as the final coding.",
            )
        chunked = True

    return (
        RequestReceived(
            method=method,
            target=target,
            headers=tuple(headers),
            http_version=http_version,
        ),
        content_length,
        chunked,
    )


def _reject_malformed_head(head: bytes) -> None:
    """Raise the specific parse error for a head that failed the block regex."""
    if not _crlf_block_ok(head):
        raise ParseError(
            "Bare CR or LF in header block",
            code="POUNCE_PARSE_BAD_LINE_ENDING",
        )
    lines = head.split(_CRLF)
    _reject_request_line(lines[0])
    for line in lines[1:]:
        _reject_header_line(line)
    raise ParseError(
        "Malformed request head",
        code="POUNCE_PARSE_MALFORMED_REQUEST_LINE",
    )


def _reject_request_line(first_line: bytes) -> None:
    """Raise when the request line is the reason the block regex failed."""
    sp1 = first_line.find(_SPACE)
    if sp1 == -1:
        raise ParseError(
            "Malformed request line",
            code="POUNCE_PARSE_MALFORMED_REQUEST_LINE",
        )
    sp2 = first_line.find(_SPACE, sp1 + 1)
    if sp2 == -1:
        # Same semantic (request line has fewer than two spaces); shared code is intentional.
        raise ParseError(
            "Malformed request line",
            code="POUNCE_PARSE_MALFORMED_REQUEST_LINE",
        )

    method = first_line[:sp1]
    if method not in _COMMON_METHODS and not _METHOD_RE.fullmatch(method):
        raise ParseError("Malformed HTTP method", code="POUNCE_PARSE_BAD_METHOD")

    target = first_line[sp1 + 1 : sp2]
    if not target or target.translate(None, _TARGET_BAD) != target:
        raise ParseError(
            "Invalid characters in request target",
            code="POUNCE_PARSE_BAD_TARGET",
        )

    version_part = first_line[sp2 + 1 :]
    if version_part not in (b"HTTP/1.1", b"HTTP/1.0"):
        raise ParseError(
            "Unsupported HTTP version",
            code="POUNCE_PARSE_BAD_VERSION",
            hint="Pounce supports HTTP/1.0 and HTTP/1.1 on this listener.",
        )


def _reject_header_line(line: bytes) -> None:
    """Raise when *line* is the reason the block regex failed."""
    if not line:
        raise ParseError(
            "Malformed header line",
            code="POUNCE_PARSE_BAD_HEADER_LINE",
        )
    first = line[0]
    if first == 0x20 or first == 0x09:
        raise ParseError(
            "Obsolete folded header line",
            code="POUNCE_PARSE_OBS_FOLD",
            hint="Unfold the header; obs-fold is obsolete in RFC 9112.",
        )

    name, sep, value = line.partition(_COLON_SPACE)
    if not sep:
        name, sep, value = line.partition(_COLON)
        if not sep:
            raise ParseError(
                "Header line missing colon",
                code="POUNCE_PARSE_BAD_HEADER_LINE",
            )
        if name.endswith((_SPACE, b"\t")):
            raise ParseError(
                "Whitespace before header colon",
                code="POUNCE_PARSE_BAD_HEADER_NAME",
            )
        value = value.lstrip(b" \t")

    if not name or name.translate(None, _TCHAR_BYTES):
        raise ParseError("Invalid header name", code="POUNCE_PARSE_BAD_HEADER_NAME")

    if value.endswith((b" ", b"\t")):
        value = value.rstrip(b" \t")
    if value.translate(None, _VALUE_OK):
        raise ParseError(
            "Invalid characters in header value",
            code="POUNCE_PARSE_BAD_HEADER_VALUE",
        )
