"""Tests for HTTP security — smuggling prevention, CRLF injection, limits.

Verifies that h11 (via pounce's H1Protocol) correctly rejects ambiguous
framing that could enable request smuggling attacks.

RFC 9112 Section 6.1: If a message is received with both Transfer-Encoding
and Content-Length, the Transfer-Encoding overrides.  But a server SHOULD
reject such messages as malformed to prevent smuggling.

"""

import pytest

from pounce._errors import ParseError
from pounce._fast_h1 import ParseError as FastParseError
from pounce._fast_h1 import parse_request
from pounce._headers import strip_crlf
from pounce._proxy import apply_proxy_headers
from pounce._request_id import extract_or_generate
from pounce.protocols._base import RequestReceived
from pounce.protocols.h1 import H1Protocol
from pounce.protocols.h1_policy import _validate_parsed_headers


class TestContentLengthTransferEncodingConflict:
    """Requests with both CL and TE must be rejected or handled safely."""

    def test_cl_and_te_chunked_rejected(self):
        """CL.TE: both Content-Length and Transfer-Encoding must be rejected.

        h11 follows RFC 9112 and lets Transfer-Encoding override Content-Length.
        Pounce rejects the combination on every worker path (RFC 7230 §3.3.3)
        so a front-end that keys off Content-Length cannot desync from pounce.
        """
        proto = H1Protocol()
        raw = (
            b"POST / HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Length: 6\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"5\r\nhello\r\n0\r\n\r\n"
        )
        with pytest.raises(ParseError, match="Content-Length with Transfer-Encoding") as exc:
            proto.receive_data(raw)
        assert exc.value.code == "POUNCE_PARSE_SMUGGLING_CL_TE"
        assert exc.value.status_code == 400

    def test_duplicate_content_length_different_values_rejected(self):
        """Duplicate Content-Length headers with conflicting values are rejected."""
        proto = H1Protocol()
        raw = (
            b"POST / HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Length: 5\r\n"
            b"Content-Length: 10\r\n"
            b"\r\n"
            b"hello"
        )
        with pytest.raises(ParseError, match=r"[Cc]ontent-[Ll]ength"):
            proto.receive_data(raw)

    def test_duplicate_content_length_same_value_accepted(self):
        """Duplicate Content-Length with the same value is safely handled."""
        proto = H1Protocol()
        raw = (
            b"POST / HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Length: 5\r\n"
            b"Content-Length: 5\r\n"
            b"\r\n"
            b"hello"
        )
        # h11 may accept (deduplicate) or reject — both are safe
        try:
            events = proto.receive_data(raw)
            # If accepted, it must be a valid RequestReceived
            assert any(isinstance(e, RequestReceived) for e in events)
        except ParseError:
            pass  # Rejection is also safe

    def test_te_chunked_without_cl_accepted(self):
        """Transfer-Encoding: chunked alone is valid and accepted."""
        proto = H1Protocol()
        raw = (
            b"POST / HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
            b"5\r\nhello\r\n0\r\n\r\n"
        )
        events = proto.receive_data(raw)
        assert any(isinstance(e, RequestReceived) for e in events)

    def test_cl_without_te_accepted(self):
        """Content-Length alone is valid and accepted."""
        proto = H1Protocol()
        raw = b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\n\r\nhello"
        events = proto.receive_data(raw)
        assert any(isinstance(e, RequestReceived) for e in events)


_STRICT_CL_REJECT = (
    b"+5",
    b"1_0",
    b"+0",
    b"5_0",
    b"5 0",
)
_STRICT_CL_NEGATIVE = (b"-5", b"-0", b" -5 ")


class TestStrictContentLength:
    """Content-Length must be 1*DIGIT (RFC 9110 §8.6), not Python int() syntax."""

    @pytest.mark.parametrize("value", _STRICT_CL_REJECT)
    def test_policy_rejects_non_digit_content_length(self, value: bytes) -> None:
        headers = [(b"host", b"localhost"), (b"content-length", value)]
        with pytest.raises(ParseError, match="Invalid Content-Length") as exc:
            _validate_parsed_headers(headers, max_headers=100)
        assert exc.value.code == "POUNCE_PARSE_BAD_CONTENT_LENGTH"

    @pytest.mark.parametrize("value", _STRICT_CL_NEGATIVE)
    def test_policy_keeps_negative_code_for_minus_digits(self, value: bytes) -> None:
        headers = [(b"host", b"localhost"), (b"content-length", value)]
        with pytest.raises(ParseError, match="Negative Content-Length") as exc:
            _validate_parsed_headers(headers, max_headers=100)
        assert exc.value.code == "POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH"

    @pytest.mark.parametrize("value", [b"0", b"5", b"05", b" 5 ", b"5 ", b"\t5"])
    def test_policy_accepts_ascii_digits(self, value: bytes) -> None:
        headers = [(b"host", b"localhost"), (b"content-length", value)]
        content_length, chunked = _validate_parsed_headers(headers, max_headers=100)
        assert content_length == int(value.strip())
        assert chunked is False

    @pytest.mark.parametrize("value", [*_STRICT_CL_REJECT, b"-5", b"-0"])
    def test_fast_parser_rejects_non_digit_content_length(self, value: bytes) -> None:
        raw = (
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
            + value
            + b"\r\n\r\nhellohello"
        )
        with pytest.raises(FastParseError) as exc:
            parse_request(memoryview(raw), len(raw), max_headers=100)
        if value in {b"-5", b"-0"}:
            assert exc.value.code == "POUNCE_PARSE_NEGATIVE_CONTENT_LENGTH"
        else:
            assert exc.value.code == "POUNCE_PARSE_BAD_CONTENT_LENGTH"

    def test_fast_parser_accepts_ows_padded_digits(self) -> None:
        raw = b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length:  5 \r\n\r\nhello"
        request, body, consumed, chunked = parse_request(memoryview(raw), len(raw))
        assert request is not None
        assert body == b"hello"
        assert consumed == len(raw)
        assert chunked is False

    @pytest.mark.parametrize("value", [b"+5", b"1_0", b"+0", b"-0", b"-5"])
    def test_h1_protocol_rejects_non_digit_content_length(self, value: bytes) -> None:
        raw = (
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: "
            + value
            + b"\r\n\r\nhellohello"
        )
        with pytest.raises(ParseError):
            H1Protocol().receive_data(raw)

    def test_te_te_obfuscation_rejected(self):
        """TE.TE: Multiple Transfer-Encoding headers are rejected.

        Attackers may try:
            Transfer-Encoding: chunked
            Transfer-Encoding: identity
        """
        proto = H1Protocol()
        raw = (
            b"POST / HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Transfer-Encoding: identity\r\n"
            b"\r\n"
        )
        with pytest.raises(ParseError, match=r"[Tt]ransfer-[Ee]ncoding"):
            proto.receive_data(raw)

    def test_null_in_header_value_rejected(self):
        """Null bytes in header values are rejected."""
        proto = H1Protocol()
        raw = b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Injected: value\x00evil\r\n\r\n"
        with pytest.raises(ParseError):
            proto.receive_data(raw)

    def test_cr_without_lf_rejected(self):
        """Bare CR without LF in headers is rejected."""
        proto = H1Protocol()
        raw = b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Bad: value\rinjection\r\n\r\n"
        with pytest.raises(ParseError):
            proto.receive_data(raw)


class TestCRLFInjection:
    """CRLF injection prevention in proxy headers and request IDs."""

    def test_strip_crlf_removes_cr_lf(self):
        assert strip_crlf("good\r\nX-Injected: evil") == "goodX-Injected: evil"

    def test_strip_crlf_passthrough_clean(self):
        assert strip_crlf("clean-value") == "clean-value"

    def test_request_id_strips_crlf_from_trusted_header(self):
        """Trusted X-Request-ID with CRLF must be sanitized."""
        headers = ((b"x-request-id", b"evil\r\nX-Injected: yes"),)
        result = extract_or_generate(headers, trusted=True)
        assert "\r" not in result
        assert "\n" not in result
        assert result == "evilX-Injected: yes"

    def test_forwarded_for_strips_crlf(self):
        """X-Forwarded-For with CRLF must be sanitized."""
        scope = {
            "client": ("127.0.0.1", 12345),
            "headers": [
                [b"x-forwarded-for", b"1.2.3.4\r\nX-Injected: yes"],
            ],
        }
        result = apply_proxy_headers(scope, trusted_hosts=frozenset({"127.0.0.1"}))
        client_ip = result["client"][0]
        assert "\r" not in client_ip
        assert "\n" not in client_ip

    def test_forwarded_host_strips_crlf(self):
        """X-Forwarded-Host with CRLF must be sanitized."""
        scope = {
            "client": ("127.0.0.1", 12345),
            "server": ("localhost", 8000),
            "headers": [
                [b"x-forwarded-host", b"evil.com\r\nX-Injected: yes"],
            ],
        }
        result = apply_proxy_headers(scope, trusted_hosts=frozenset({"127.0.0.1"}))
        host = result["server"][0]
        assert "\r" not in host
        assert "\n" not in host


class TestMaxHeadersEnforcement:
    """H1 parsers must reject requests exceeding max_headers."""

    def _make_request(self, num_headers: int) -> bytes:
        headers = "".join(f"X-H-{i}: value{i}\r\n" for i in range(num_headers))
        return f"GET / HTTP/1.1\r\nHost: localhost\r\n{headers}\r\n".encode()

    def test_within_limit_accepted(self):
        raw = self._make_request(10)
        buf = memoryview(raw)
        result, _, _, _ = parse_request(buf, len(raw), max_headers=100)
        assert result is not None

    def test_exceeding_limit_rejected(self):
        raw = self._make_request(101)
        buf = memoryview(raw)
        with pytest.raises(FastParseError, match="Too many headers"):
            parse_request(buf, len(raw), max_headers=100)

    def test_exact_limit_accepted(self):
        """Exactly max_headers headers should be accepted (including Host)."""
        raw = self._make_request(99)  # 99 + Host = 100
        buf = memoryview(raw)
        result, _, _, _ = parse_request(buf, len(raw), max_headers=100)
        assert result is not None

    def test_h1_protocol_rejects_too_many_headers(self):
        """The async h11 path enforces the same max_headers ceiling."""
        raw = self._make_request(101)
        with pytest.raises(ParseError, match="Too many headers") as exc:
            H1Protocol(max_headers=100).receive_data(raw)
        assert exc.value.code == "POUNCE_PARSE_TOO_MANY_HEADERS"
        assert exc.value.status_code == 400

    def test_h1_protocol_accepts_exact_header_limit(self):
        raw = self._make_request(99)  # 99 + Host = 100
        events = H1Protocol(max_headers=100).receive_data(raw)
        assert any(isinstance(e, RequestReceived) for e in events)

    def test_h1_protocol_rejects_oversized_header_block(self):
        raw = b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Pad: " + b"A" * 200 + b"\r\n\r\n"
        with pytest.raises(ParseError, match="Request headers too large") as exc:
            H1Protocol(max_header_size=64).receive_data(raw)
        assert exc.value.code == "POUNCE_PARSE_HEADERS_TOO_LARGE"
        assert exc.value.status_code == 400


@pytest.mark.issue(257)
class TestFastParserExtensionMethods:
    """The sync hot path accepts valid extension-method tokens unchanged."""

    def test_query_with_body_is_preserved(self) -> None:
        body = b'{"category":"books"}'
        raw = (
            b"QUERY /catalog HTTP/1.1\r\n"
            b"Host: example.test\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )

        request, parsed_body, consumed, chunked = parse_request(memoryview(raw), len(raw))

        assert request is not None
        assert request.method == b"QUERY"
        assert request.target == b"/catalog"
        assert parsed_body == body
        assert consumed == len(raw)
        assert chunked is False


class TestDuplicateHostRejection:
    """Both worker paths must reject >1 Host header (RFC 9112 §3.2)."""

    def test_fast_parser_rejects_duplicate_host(self):
        """The sync fast parser raises ParseError on duplicate Host (#119)."""
        raw = b"GET / HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\n\r\n"
        buf = memoryview(raw)
        with pytest.raises(FastParseError, match=r"[Dd]uplicate Host") as exc:
            parse_request(buf, len(raw), max_headers=100)
        assert exc.value.code == "POUNCE_PARSE_DUPLICATE_HOST"
        assert exc.value.status_code == 400

    def test_fast_parser_accepts_single_host(self):
        """A single Host header is accepted by the fast parser."""
        raw = b"GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"
        buf = memoryview(raw)
        result, _, _, _ = parse_request(buf, len(raw), max_headers=100)
        assert result is not None

    def test_both_paths_reject_duplicate_host(self):
        """Parity: async (h11) and sync (fast) paths both reject duplicate Host."""
        raw = b"GET / HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\n\r\n"
        # Async path (h11) rejects with a ParseError.
        with pytest.raises(ParseError):
            H1Protocol().receive_data(raw)
        # Sync fast path rejects with a ParseError too.
        with pytest.raises(FastParseError):
            parse_request(memoryview(raw), len(raw), max_headers=100)
