"""Unit tests for the shared strict HTTP/1.1 request-head parser."""

from __future__ import annotations

import pytest

from pounce._errors import ParseError
from pounce.protocols.h1_parse import parse_request_head


def test_parse_simple_get() -> None:
    parsed = parse_request_head(b"GET / HTTP/1.1\r\nHost: example.test\r\n\r\n")
    assert parsed is not None
    assert parsed.request.method == b"GET"
    assert parsed.request.target == b"/"
    assert parsed.request.http_version == "1.1"
    assert parsed.request.headers == ((b"host", b"example.test"),)
    assert parsed.content_length == -1
    assert parsed.chunked is False


def test_memoryview_and_incomplete() -> None:
    raw = b"GET / HTTP/1.1\r\nHost: example.test\r\n\r\n"
    parsed = parse_request_head(memoryview(raw), len(raw))
    assert parsed is not None
    assert parse_request_head(b"GET / HTTP/1.1\r\nHost:") is None


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"GET /\r\nHost: x\r\n\r\n", "POUNCE_PARSE_MALFORMED_REQUEST_LINE"),
        (b"GET / HTTP/1.1\r\nHost: x\r\nBadHeader\r\n\r\n", "POUNCE_PARSE_BAD_HEADER_LINE"),
        (b"GET / HTTP/1.1\r\nHost: x\r\n Foo: bar\r\n\r\n", "POUNCE_PARSE_OBS_FOLD"),
        (b"GET / HTTP/1.1\r\nHost : x\r\n\r\n", "POUNCE_PARSE_BAD_HEADER_NAME"),
        (b"GET / HTTP/1.1\r\nHost: x\r\nX: a\x01b\r\n\r\n", "POUNCE_PARSE_BAD_HEADER_VALUE"),
        (b"GET / HTTP/1.1\r\nHost: x\nY: z\r\n\r\n", "POUNCE_PARSE_BAD_LINE_ENDING"),
        (b"GET / HTTP/1.1\r\n\r\n", "POUNCE_PARSE_MISSING_HOST"),
        (b"GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n", "POUNCE_PARSE_DUPLICATE_HOST"),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: +5\r\n\r\nhello",
            "POUNCE_PARSE_BAD_CONTENT_LENGTH",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 1_0\r\n\r\nxxxxxxxxxx",
            "POUNCE_PARSE_BAD_CONTENT_LENGTH",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length:\r\n\r\n",
            "POUNCE_PARSE_BAD_CONTENT_LENGTH",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: -5\r\n\r\n",
            "POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nhello",
            "POUNCE_PARSE_DUPLICATE_CONTENT_LENGTH",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n",
            "POUNCE_PARSE_SMUGGLING_CL_TE",
        ),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked, gzip\r\n\r\n",
            "POUNCE_PARSE_BAD_TRANSFER_ENCODING",
        ),
        (b"GET / HTTP/1.2\r\nHost: x\r\n\r\n", "POUNCE_PARSE_BAD_VERSION"),
        (b"GET( / HTTP/1.1\r\nHost: x\r\n\r\n", "POUNCE_PARSE_BAD_METHOD"),
        (b"GET /foo\x00 HTTP/1.1\r\nHost: x\r\n\r\n", "POUNCE_PARSE_BAD_TARGET"),
        (b"GET /\x80 HTTP/1.1\r\nHost: x\r\n\r\n", "POUNCE_PARSE_BAD_TARGET"),
        (b"GET /\xff HTTP/1.1\r\nHost: x\r\n\r\n", "POUNCE_PARSE_BAD_TARGET"),
        (
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: " + b"1" * 21 + b"\r\n\r\n",
            "POUNCE_PARSE_BAD_CONTENT_LENGTH",
        ),
    ],
)
def test_rejects_strict_cases(raw: bytes, code: str) -> None:
    with pytest.raises(ParseError) as exc:
        parse_request_head(raw)
    assert exc.value.code == code
    assert exc.value.status_code == 400


def test_http10_allows_missing_host() -> None:
    parsed = parse_request_head(b"GET / HTTP/1.0\r\n\r\n")
    assert parsed is not None
    assert parsed.request.http_version == "1.0"


def test_query_method_token_accepted() -> None:
    parsed = parse_request_head(b"QUERY /catalog HTTP/1.1\r\nHost: example.test\r\n\r\n")
    assert parsed is not None
    assert parsed.request.method == b"QUERY"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            b"GET / HTTP/1.1\r\nHost: example.test\r\nX-Foo:   bar\r\n\r\n",
            b"bar",
        ),
        (
            b"GET / HTTP/1.1\r\nHost: example.test\r\nX-Foo: \tbar\t\r\n\r\n",
            b"bar",
        ),
        (
            b"GET / HTTP/1.1\r\nHost: example.test\r\nX-Foo:\tbar\t\r\n\r\n",
            b"bar",
        ),
    ],
)
def test_header_values_strip_leading_and_trailing_ows(raw: bytes, expected: bytes) -> None:
    parsed = parse_request_head(raw)
    assert parsed is not None
    headers = dict(parsed.request.headers)
    assert headers[b"x-foo"] == expected


def test_twenty_digit_content_length_accepted() -> None:
    digits = b"1" * 20
    parsed = parse_request_head(
        b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: " + digits + b"\r\n\r\n"
    )
    assert parsed is not None
    assert parsed.content_length == int(digits)


def test_max_headers_enforced_during_pass() -> None:
    lines = [b"GET / HTTP/1.1", b"Host: x"]
    lines.extend(f"X-H-{i}: v".encode() for i in range(3))
    raw = b"\r\n".join(lines) + b"\r\n\r\n"
    with pytest.raises(ParseError) as exc:
        parse_request_head(raw, max_headers=3)
    assert exc.value.code == "POUNCE_PARSE_TOO_MANY_HEADERS"
