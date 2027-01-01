"""Differential fuzz: pounce request-head parser vs h11 (tests only).

Invariant: pounce must never accept a request head that h11 rejects for
framing reasons. Cases where pounce is deliberately stricter are listed
in ``STRICTER_THAN_H11`` with an RFC citation.
"""

from __future__ import annotations

import h11
import hypothesis.strategies as st
import pytest
from hypothesis import given, settings

from pounce._errors import ParseError
from pounce.protocols.h1_parse import parse_request_head

# Pounce rejects these even when h11 accepts. Each entry is a predicate
# on the raw request bytes plus the RFC rule that justifies the stricter
# check.
STRICTER_THAN_H11: tuple[tuple[str, str], ...] = (
    ("obs-fold", "RFC 9112 §5.2: a server MUST reject a request with obs-fold"),
    (
        "duplicate-content-length",
        "RFC 9110 §8.6: identical duplicate Content-Length may be combined; pounce rejects every duplicate",
    ),
    (
        "content-length-with-transfer-encoding",
        "RFC 9112 §6.1: a server ought to reject a message that has both Content-Length and Transfer-Encoding",
    ),
    ("http-1.2", "RFC 9112 §2.3: pounce accepts only HTTP/1.0 and HTTP/1.1 on this listener"),
    (
        "ctl-in-field-value",
        "RFC 9110 §5.5: field values are VCHAR / obs-text / SP / HTAB; other CTL is invalid",
    ),
    (
        "bare-lf",
        "RFC 9112 §2.2: pounce requires CRLF line endings; h11 accepts bare LF",
    ),
)


def _h11_accepts_head(raw: bytes) -> bool:
    conn = h11.Connection(h11.SERVER)
    try:
        conn.receive_data(raw)
        event = conn.next_event()
    except h11.RemoteProtocolError:
        return False
    return isinstance(event, h11.Request)


def _pounce_accepts_head(raw: bytes) -> bool:
    try:
        parsed = parse_request_head(raw, max_header_size=65_536)
    except ParseError:
        return False
    return parsed is not None


def _is_obs_fold(raw: bytes) -> bool:
    head, _, _ = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    return any(line[:1] in (b" ", b"\t") for line in lines[1:])


def _content_length_with_transfer_encoding(raw: bytes) -> bool:
    head, _, _ = raw.partition(b"\r\n\r\n")
    has_cl = False
    has_te = False
    for line in head.split(b"\r\n")[1:]:
        name, sep, _value = line.partition(b":")
        if not sep:
            continue
        lowered = name.lower()
        if lowered == b"content-length":
            has_cl = True
        elif lowered == b"transfer-encoding":
            has_te = True
    return has_cl and has_te


def _duplicate_content_length(raw: bytes) -> bool:
    head, _, _ = raw.partition(b"\r\n\r\n")
    count = 0
    for line in head.split(b"\r\n")[1:]:
        name, sep, _value = line.partition(b":")
        if sep and name.lower() == b"content-length":
            count += 1
    return count > 1


def _http_12(raw: bytes) -> bool:
    request_line = raw.split(b"\r\n", 1)[0]
    return request_line.endswith(b" HTTP/1.2")


def _ctl_in_field_value(raw: bytes) -> bool:
    head, _, _ = raw.partition(b"\r\n\r\n")
    for line in head.split(b"\r\n")[1:]:
        _name, sep, value = line.partition(b":")
        if not sep:
            continue
        for byte in value:
            if byte == 0x7F or (byte < 0x20 and byte != 0x09):
                return True
    return False


def _bare_lf(raw: bytes) -> bool:
    return b"\n" in raw.replace(b"\r\n", b"") or b"\r" in raw.replace(b"\r\n", b"")


def _allowlisted_stricter(raw: bytes) -> bool:
    return (
        _is_obs_fold(raw)
        or _content_length_with_transfer_encoding(raw)
        or _duplicate_content_length(raw)
        or _http_12(raw)
        or _ctl_in_field_value(raw)
        or _bare_lf(raw)
    )


_method = st.sampled_from([b"GET", b"POST", b"HEAD", b"PUT", b"QUERY"])
_target = st.sampled_from(
    [b"/", b"/items", b"/api/v1/items?limit=50", b"/\x80", b"/\xff", b"/foo\x7f"]
)
_version = st.sampled_from([b"HTTP/1.1", b"HTTP/1.0", b"HTTP/1.2"])
_token_name = st.sampled_from(
    [b"Host", b"Accept", b"X-Trace", b"Content-Length", b"Transfer-Encoding"]
)
_value = st.sampled_from(
    [
        b"localhost",
        b"text/plain",
        b"5",
        b"+5",
        b" 5 ",
        b"  bar",
        b"\tbar\t",
        b"chunked",
        b"chunked, gzip",
        b"abc",
        b"a\x01b",
        b"1" * 20,
        b"1" * 21,
    ]
)
_header = st.tuples(_token_name, _value)
_headers = st.lists(_header, max_size=6)
_fold = st.booleans()
_nocolon = st.booleans()


def _build(
    method: bytes,
    target: bytes,
    version: bytes,
    headers: list[tuple[bytes, bytes]],
    fold: bool,
    nocolon: bool,
) -> bytes:
    lines = [method + b" " + target + b" " + version]
    if not any(name.lower() == b"host" for name, _ in headers) and version != b"HTTP/1.0":
        lines.append(b"Host: localhost")
    for name, value in headers:
        lines.append(name + b": " + value)
    if fold:
        lines.append(b" X-Fold: yes")
    if nocolon:
        lines.append(b"NotAHeader")
    return b"\r\n".join(lines) + b"\r\n\r\n"


class TestDifferentialAgainstH11:
    """pounce never accepts a head that h11 rejects for framing."""

    @given(
        method=_method,
        target=_target,
        version=_version,
        headers=_headers,
        fold=_fold,
        nocolon=_nocolon,
    )
    @settings(max_examples=250)
    def test_pounce_never_accepts_h11_framing_reject(
        self,
        method: bytes,
        target: bytes,
        version: bytes,
        headers: list[tuple[bytes, bytes]],
        fold: bool,
        nocolon: bool,
    ) -> None:
        raw = _build(method, target, version, headers, fold, nocolon)
        pounce_ok = _pounce_accepts_head(raw)
        h11_ok = _h11_accepts_head(raw)
        if pounce_ok and not h11_ok:
            raise AssertionError(f"pounce accepted a head h11 rejected: {raw!r}")
        if h11_ok and not pounce_ok:
            assert _allowlisted_stricter(raw), (
                f"pounce rejected a head h11 accepted, and the case is not allowlisted: {raw!r}"
            )

    def test_allowlist_documents_rfc_citations(self) -> None:
        assert STRICTER_THAN_H11
        for name, citation in STRICTER_THAN_H11:
            assert name
            assert "RFC" in citation

    @pytest.mark.parametrize(
        "raw",
        [
            b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Foo:   bar\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Foo: \tbar\t\r\n\r\n",
            b"GET /\x80 HTTP/1.1\r\nHost: localhost\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + b"1" * 21 + b"\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: " + b"1" * 20 + b"\r\n\r\n",
        ],
    )
    def test_probe_cases_match_h11_accept_reject(self, raw: bytes) -> None:
        pounce_ok = _pounce_accepts_head(raw)
        h11_ok = _h11_accepts_head(raw)
        if pounce_ok and not h11_ok:
            raise AssertionError(f"pounce accepted a head h11 rejected: {raw!r}")
        if h11_ok and not pounce_ok:
            assert _allowlisted_stricter(raw), (
                f"pounce rejected a head h11 accepted, and the case is not allowlisted: {raw!r}"
            )
