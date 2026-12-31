"""Shared HTTP/1.1 request-header policy for the sync and async parsers.

The sync worker parses with ``_fast_h1``; the async worker parses with h11.
Both call these checks so smuggling and limit rejections stay in lockstep.
"""

from collections.abc import Sequence

from pounce._errors import ParseError

# Defaults match ServerConfig.max_headers / max_header_size.
DEFAULT_MAX_HEADERS = 100
DEFAULT_MAX_HEADER_SIZE = 65_536


def _enforce_header_block_size(size: int, max_header_size: int) -> None:
    """Reject a header block larger than ``max_header_size``.

    Args:
        size: Header-block length in bytes, excluding the terminating CRLFCRLF
            when the block is complete, or the bytes received so far when it
            is still incomplete.
        max_header_size: Configured ceiling.

    Raises:
        ParseError: ``size`` exceeds ``max_header_size``.
    """
    if size > max_header_size:
        raise ParseError(
            "Request headers too large",
            code="POUNCE_PARSE_HEADERS_TOO_LARGE",
            hint=f"Increase max_header_size (current: {max_header_size} bytes).",
        )


def _validate_parsed_headers(
    headers: Sequence[tuple[bytes, bytes]],
    *,
    max_headers: int,
) -> tuple[int, bool]:
    """Apply framing and limit checks to a parsed header list.

    Header names may be mixed case; comparisons are case-insensitive.

    Returns:
        ``(content_length, chunked)`` where *content_length* is ``-1`` when
        the header is absent.

    Raises:
        ParseError: The header set violates a pounce parse policy.
    """
    if len(headers) > max_headers:
        raise ParseError(
            "Too many headers",
            code="POUNCE_PARSE_TOO_MANY_HEADERS",
            hint=f"Increase max_headers (current: {max_headers}).",
        )

    content_length = -1
    has_transfer_encoding = False
    chunked = False
    host_count = 0

    for name, value in headers:
        name_lower = name.lower()
        if name_lower == b"content-length":
            if content_length != -1:
                raise ParseError(
                    "Duplicate Content-Length header",
                    code="POUNCE_PARSE_DUPLICATE_CONTENT_LENGTH",
                )
            # RFC 9112 ignores leading/trailing OWS; RFC 9110 §8.6 then
            # requires 1*DIGIT. int() also accepts '+5', '1_0', and ' 5 '.
            cl_value = value.strip(b" \t")
            if not cl_value or not cl_value.isdigit():
                if cl_value.startswith(b"-") and cl_value[1:].isdigit():
                    raise ParseError(
                        "Negative Content-Length",
                        code="POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
                    )
                raise ParseError(
                    "Invalid Content-Length value",
                    code="POUNCE_PARSE_BAD_CONTENT_LENGTH",
                )
            content_length = int(cl_value)
        elif name_lower == b"transfer-encoding":
            has_transfer_encoding = True
            if b"chunked" in value.lower():
                chunked = True
        elif name_lower == b"host":
            # Duplicate Host is a request-smuggling / routing-desync vector
            # (RFC 9112 §3.2).
            host_count += 1
            if host_count > 1:
                raise ParseError(
                    "Duplicate Host header",
                    code="POUNCE_PARSE_DUPLICATE_HOST",
                )

    # CL + TE together is a smuggling vector (RFC 7230 §3.3.3)
    if content_length >= 0 and has_transfer_encoding:
        raise ParseError(
            "Content-Length with Transfer-Encoding",
            code="POUNCE_PARSE_SMUGGLING_CL_TE",
            hint="RFC 7230 §3.3.3 forbids both headers on the same request.",
        )

    return content_length, chunked
