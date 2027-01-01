#!/usr/bin/env python3
"""Interleaved A/B microbenchmark: previous sync parser vs unified h1_parse.

Measures ``parse_request`` on a 9-header GET and a Content-Length POST.
Same process, warmed up, 21 interleaved rounds. Reports median, IQR, range.

This is a local snapshot, not a public performance claim.
"""

from __future__ import annotations

import argparse
import logging
import re as _re
import statistics
import time
from collections.abc import Callable
from typing import Final

from pounce._errors import ParseError
from pounce._fast_h1 import parse_request as new_parse_request
from pounce.protocols._base import RequestReceived

# --- frozen copy of the pre-unification sync parser (main 534b09f) ----------

logger = logging.getLogger("pounce.parser")

_CRLF: Final = b"\r\n"
_CRLFCRLF: Final = b"\r\n\r\n"
_COLON_SPACE: Final = b": "
_COLON: Final = b":"
_SPACE: Final = b" "
_HTTP_1_1: Final = "1.1"
_HTTP_1_0: Final = "1.0"
_METHOD_RE: Final = _re.compile(rb"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")
_MAX_HEADER_SIZE: Final = 16384


def _legacy_enforce_header_block_size(size: int, max_header_size: int) -> None:
    if size > max_header_size:
        raise ParseError(
            "Request headers too large",
            code="POUNCE_PARSE_HEADERS_TOO_LARGE",
            hint=f"Increase max_header_size (current: {max_header_size} bytes).",
        )


def _legacy_validate_parsed_headers(
    headers: list[tuple[bytes, bytes]],
    *,
    max_headers: int,
) -> tuple[int, bool]:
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
            try:
                content_length = int(value)
            except ValueError:
                raise ParseError(
                    "Invalid Content-Length value",
                    code="POUNCE_PARSE_BAD_CONTENT_LENGTH",
                ) from None
            if content_length < 0:
                raise ParseError(
                    "Negative Content-Length",
                    code="POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
                )
        elif name_lower == b"transfer-encoding":
            has_transfer_encoding = True
            if b"chunked" in value.lower():
                chunked = True
        elif name_lower == b"host":
            host_count += 1
            if host_count > 1:
                raise ParseError(
                    "Duplicate Host header",
                    code="POUNCE_PARSE_DUPLICATE_HOST",
                )
    if content_length >= 0 and has_transfer_encoding:
        raise ParseError(
            "Content-Length with Transfer-Encoding",
            code="POUNCE_PARSE_SMUGGLING_CL_TE",
            hint="RFC 7230 §3.3.3 forbids both headers on the same request.",
        )
    return content_length, chunked


def legacy_parse_request(
    buf: memoryview,
    length: int,
    *,
    max_headers: int = 100,
    max_header_size: int = _MAX_HEADER_SIZE,
) -> tuple[RequestReceived | None, bytes, int, bool]:
    data = bytes(buf[:length])
    header_end = data.find(_CRLFCRLF)
    if header_end == -1:
        _legacy_enforce_header_block_size(length, max_header_size)
        return (None, b"", 0, False)
    _legacy_enforce_header_block_size(header_end, max_header_size)
    head = data[:header_end]
    body_start = header_end + 4
    first_line_end = head.find(_CRLF)
    first_line = head if first_line_end == -1 else head[:first_line_end]
    sp1 = first_line.find(_SPACE)
    if sp1 == -1:
        raise ParseError("Malformed request line", code="POUNCE_PARSE_MALFORMED_REQUEST_LINE")
    sp2 = first_line.find(_SPACE, sp1 + 1)
    if sp2 == -1:
        raise ParseError("Malformed request line", code="POUNCE_PARSE_MALFORMED_REQUEST_LINE")
    method = first_line[:sp1]
    if not _METHOD_RE.match(method):
        raise ParseError("Malformed HTTP method", code="POUNCE_PARSE_BAD_METHOD")
    target = first_line[sp1 + 1 : sp2]
    if b"\x00" in target or b"\r" in target or b"\n" in target:
        raise ParseError(
            "Invalid characters in request target",
            code="POUNCE_PARSE_BAD_TARGET",
        )
    version_part = first_line[sp2 + 1 :]
    if version_part == b"HTTP/1.1":
        http_version = _HTTP_1_1
    elif version_part == b"HTTP/1.0":
        http_version = _HTTP_1_0
    else:
        raise ParseError(
            "Unsupported HTTP version",
            code="POUNCE_PARSE_BAD_VERSION",
            hint="Pounce supports HTTP/1.0 and HTTP/1.1 on this listener.",
        )
    header_start = first_line_end + 2 if first_line_end != -1 else len(head)
    header_block = head[header_start:]
    headers: list[tuple[bytes, bytes]] = []
    pos = 0
    block_len = len(header_block)
    while pos < block_len:
        line_end = header_block.find(_CRLF, pos)
        if line_end == -1:
            line_end = block_len
        line = header_block[pos:line_end]
        pos = line_end + 2
        colon = line.find(_COLON_SPACE)
        if colon != -1:
            name = line[:colon]
            value = line[colon + 2 :]
        else:
            colon = line.find(_COLON)
            if colon == -1:
                logger.debug("Skipping malformed header line (no colon): %r", line)
                continue
            name = line[:colon]
            value = line[colon + 1 :].lstrip()
        if b" " in name or b"\x00" in name:
            raise ParseError("Invalid header name", code="POUNCE_PARSE_BAD_HEADER_NAME")
        headers.append((name.lower(), value))
    content_length, chunked = _legacy_validate_parsed_headers(headers, max_headers=max_headers)
    if chunked:
        body_length = 0
    elif content_length >= 0:
        body_length = content_length
    else:
        body_length = 0
    consumed = body_start + body_length
    if consumed > length:
        return (None, b"", 0, False)
    body = data[body_start : body_start + body_length] if body_length > 0 else b""
    request = RequestReceived(
        method=method,
        target=target,
        headers=tuple(headers),
        http_version=http_version,
    )
    return (request, body, consumed, chunked)


GET_9 = (
    b"GET /api/v1/items?limit=50&offset=100 HTTP/1.1\r\n"
    b"Host: example.test\r\n"
    b"User-Agent: pounce-bench/1.0\r\n"
    b"Accept: application/json\r\n"
    b"Accept-Encoding: gzip, deflate\r\n"
    b"Accept-Language: en-US,en;q=0.9\r\n"
    b"Connection: keep-alive\r\n"
    b"Cookie: session=abc123; theme=dark\r\n"
    b"Referer: https://example.test/items\r\n"
    b"Cache-Control: no-cache\r\n"
    b"\r\n"
)
POST_CL = (
    b"POST /api/v1/items HTTP/1.1\r\n"
    b"Host: example.test\r\n"
    b"Content-Type: application/json\r\n"
    b"Content-Length: 27\r\n"
    b"\r\n"
    b'{"name":"widget","qty":2}'
)


def _time_parse(
    parse: Callable[..., tuple[RequestReceived | None, bytes, int, bool]],
    raw: bytes,
    iterations: int,
) -> float:
    buf = memoryview(raw)
    length = len(raw)
    start = time.perf_counter()
    for _ in range(iterations):
        parse(buf, length)
    elapsed = time.perf_counter() - start
    return elapsed / iterations * 1_000_000


def _summarize(samples: list[float]) -> str:
    ordered = sorted(samples)
    q1 = statistics.quantiles(ordered, n=4)[0]
    q3 = statistics.quantiles(ordered, n=4)[2]
    return (
        f"median={statistics.median(ordered):.3f} µs  "
        f"IQR={q3 - q1:.3f} µs  "
        f"range={ordered[0]:.3f}-{ordered[-1]:.3f} µs"
    )


def run_ab(raw: bytes, *, rounds: int, iterations: int) -> tuple[list[float], list[float]]:
    old_samples: list[float] = []
    new_samples: list[float] = []
    for _ in range(rounds):
        old_samples.append(_time_parse(legacy_parse_request, raw, iterations))
        new_samples.append(_time_parse(new_parse_request, raw, iterations))
    return old_samples, new_samples


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=21)
    parser.add_argument("--iterations", type=int, default=8000)
    parser.add_argument("--warmup", type=int, default=2000)
    args = parser.parse_args()
    if args.rounds < 21:
        parser.error("--rounds must be >= 21")

    for raw in (GET_9, POST_CL):
        buf = memoryview(raw)
        for _ in range(args.warmup):
            legacy_parse_request(buf, len(raw))
            new_parse_request(buf, len(raw))

    print("local snapshot; not a public performance claim")
    print(f"rounds={args.rounds} iterations/round={args.iterations} warmup={args.warmup}")
    for label, raw in (("GET-9-header", GET_9), ("POST-Content-Length", POST_CL)):
        old_samples, new_samples = run_ab(raw, rounds=args.rounds, iterations=args.iterations)
        print(f"{label} old {_summarize(old_samples)}")
        print(f"{label} new {_summarize(new_samples)}")


if __name__ == "__main__":
    main()
