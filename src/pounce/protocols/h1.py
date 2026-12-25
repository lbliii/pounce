"""
HTTP/1.1 protocol handler — sans-I/O wrapper around h11.

Translates between raw bytes and typed ProtocolEvents. The worker feeds
bytes in via receive_data() and reads serialized bytes out via send_response()
and send_body().

All state is per-connection, per-request-cycle. No shared mutable state.

"""

from typing import Any, cast

import h11

from pounce._errors import ParseError
from pounce._sendfile import SendfileRegion
from pounce.protocols._base import (
    BodyReceived,
    ConnectionClosed,
    ProtocolEvent,
    RequestReceived,
)
from pounce.protocols.h1_policy import (
    DEFAULT_MAX_HEADER_SIZE,
    DEFAULT_MAX_HEADERS,
    _enforce_header_block_size,
    _validate_parsed_headers,
)

_CRLFCRLF = b"\r\n\r\n"


class H1Protocol:
    """HTTP/1.1 protocol handler backed by h11.

    Implements the ProtocolHandler contract. Each instance manages a single
    TCP connection through one or more request-response cycles (keep-alive).

    Args:
        max_incomplete_event_size: Maximum bytes h11 will buffer for an
            incomplete event. None uses h11's default (16 KB).
        max_headers: Maximum number of request headers. Matches
            ``ServerConfig.max_headers``.
        max_header_size: Maximum request header-block size in bytes. Matches
            ``ServerConfig.max_header_size``.

    """

    __slots__ = (
        "_conn",
        "_header_scan",
        "_max_header_size",
        "_max_headers",
        "_pending_parse_error",
        "_scanning_headers",
    )

    def __init__(
        self,
        *,
        max_incomplete_event_size: int | None = None,
        max_headers: int = DEFAULT_MAX_HEADERS,
        max_header_size: int = DEFAULT_MAX_HEADER_SIZE,
    ) -> None:
        kwargs: dict[str, int] = {}
        if max_incomplete_event_size is not None:
            kwargs["max_incomplete_event_size"] = max_incomplete_event_size
        self._conn = h11.Connection(h11.SERVER, **kwargs)
        self._max_headers = max_headers
        self._max_header_size = max_header_size
        self._header_scan = bytearray()
        self._scanning_headers = True
        self._pending_parse_error: ParseError | None = None

    # -- ProtocolHandler interface ------------------------------------------

    def receive_data(self, data: bytes) -> list[ProtocolEvent]:
        """Feed raw bytes from the socket, return parsed protocol events.

        Args:
            data: Raw bytes received from the network. Empty input is EOF to
                h11, not a flush of events already buffered.

        Returns:
            List of protocol events parsed from the input.

        Raises:
            ParseError: If h11 encounters malformed HTTP.
            LimitError: If the request exceeds configured size limits.

        """
        self.feed(data)
        return self.next_events()

    def feed(self, data: bytes) -> None:
        """Buffer socket bytes without parsing them.

        Parsing is :meth:`pull_events`. Never pass ``b""`` to flush: h11
        treats empty input as end of stream.
        """
        self._note_header_bytes(data)
        self._conn.receive_data(data)

    def next_events(self) -> list[ProtocolEvent]:
        """Return events h11 can already produce without reading the socket.

        Call this immediately after :meth:`start_new_cycle`. A pipelined or
        coalesced follow-up request may already sit in h11's buffer, read
        together with the tail of the previous request. Waiting on the socket
        instead would stall until the client sends more bytes, which it never
        does while it waits for the reply. Never use ``receive_data(b"")`` to
        flush: h11 treats empty input as end of stream.

        Returns:
            Protocol events parsed from buffered bytes, possibly empty when
            h11 needs more data or the cycle is paused.

        Raises:
            ParseError: If h11 encounters malformed HTTP.

        """
        events, _stopped = self.pull_events()
        return events

    def pull_events(self) -> tuple[list[ProtocolEvent], str]:
        """Pull events until h11 refuses to parse further.

        The stop reason tells the read owner what to do next:

        - ``need_data``: the buffer cannot produce another event. Read the
          socket, :meth:`feed` the bytes, then pull again.
        - ``paused``: the peer finished this cycle and further bytes (often
          the next pipelined request, or a WebSocket frame after upgrade)
          must not be parsed yet. Finish the response, call
          :meth:`start_new_cycle`, then pull again. Do not read the socket
          in between.
        - ``must_close``: the peer asked to close, or h11 reported
          ``ConnectionClosed``. Bytes after a ``Connection: close`` request
          stay unparsed; calling ``next_event`` on them raises.

        Never use ``receive_data(b"")`` to flush. Empty input is EOF.

        Raises:
            ParseError: If h11 encounters malformed HTTP.

        """
        events: list[ProtocolEvent] = []
        self._raise_pending_parse_error()

        while True:
            # MUST_CLOSE plus leftover bytes raises "Got data when expecting
            # EOF". Stop before that call so a pipelined follow-up cannot
            # turn a valid close request into a 400.
            if self._conn.their_state is h11.MUST_CLOSE:
                return events, "must_close"
            try:
                event = self._conn.next_event()
            except h11.RemoteProtocolError as exc:
                raise ParseError(str(exc), code="POUNCE_PARSE_H11_REJECTED") from exc

            if event is h11.NEED_DATA:
                return events, "need_data"
            if event is h11.PAUSED:
                return events, "paused"

            match event:
                case h11.Request():
                    headers = tuple((name, value) for name, value in event.headers)
                    self._validate_request_headers(headers)
                    events.append(
                        RequestReceived(
                            method=event.method,
                            target=event.target,
                            headers=headers,
                            http_version=event.http_version.decode("ascii"),
                        )
                    )
                case h11.Data():
                    events.append(BodyReceived(data=event.data, more=True))
                case h11.EndOfMessage():
                    events.append(BodyReceived(data=b"", more=False))
                case h11.ConnectionClosed():
                    events.append(ConnectionClosed(reason="client closed"))
                    return events, "must_close"
                case _:
                    # Server-role h11 only emits the events above. Stop rather
                    # than spinning if a future h11 build adds another one.
                    return events, "need_data"

    def buffered_trailer(self) -> tuple[bytes, bool]:
        """Return bytes h11 holds and whether the receive side saw EOF.

        A protocol switch (WebSocket upgrade) must pass these to the next
        reader. h11 has already taken them out of the socket buffer, and
        dropping them loses frames that arrived in the same segment as the
        upgrade request. The bool is h11's trailing-data closed flag.
        """
        data, closed = self._conn.trailing_data
        return data, closed

    def send_response(self, status: int, headers: list[tuple[bytes, bytes]]) -> bytes:
        """Serialize a response status line and headers into bytes.

        Args:
            status: HTTP status code.
            headers: Response headers as (name, value) byte pairs.

        Returns:
            Serialized HTTP/1.1 response head bytes.

        """
        response = h11.Response(
            status_code=status,
            headers=headers,
        )
        return self._conn.send(response)

    def send_informational(self, status: int, headers: list[tuple[bytes, bytes]]) -> bytes:
        """Serialize a 1xx informational response (e.g. 103 Early Hints).

        h11 models interim 1xx responses as :class:`h11.InformationalResponse`,
        which does not terminate the request-response cycle, so the final
        response is still serialized and sent afterwards. Modern browsers
        (Chrome 103+, Firefox) honour 103 Early Hints over HTTP/1.1.

        Args:
            status: 1xx HTTP status code.
            headers: Response headers as (name, value) byte pairs.

        Returns:
            Serialized interim response head bytes.

        """
        return self._conn.send(h11.InformationalResponse(status_code=status, headers=headers))

    def send_100_continue(self) -> bytes:
        """Serialize an interim ``100 Continue`` informational response.

        A client that sends ``Expect: 100-continue`` withholds the request
        body until it observes this interim status line. h11 models it as an
        :class:`h11.InformationalResponse` (status 1xx), which does not
        terminate the request-response cycle, so the final response is still
        sent normally afterwards.

        Returns:
            Serialized ``HTTP/1.1 100 Continue`` head bytes.

        """
        return self._conn.send(
            h11.InformationalResponse(status_code=100, headers=[], reason=b"Continue")
        )

    def send_body(self, data: bytes, more: bool = False) -> bytes:
        """Serialize a response body chunk into bytes.

        Args:
            data: Body bytes to send.
            more: True if more body chunks will follow.

        Returns:
            Serialized bytes to write to the socket.

        """
        payload = self._conn.send(h11.Data(data=data)) if data else b""
        if more:
            return payload
        # h11 must always finish its accounting. Fixed-length responses
        # produce no final bytes, so pass the payload through without a copy.
        ending = self._conn.send(h11.EndOfMessage())
        return payload + ending if ending else payload

    def send_data_parts(self, event: h11.Data) -> list[bytes]:
        """Account for a prepared immutable bytes event on this connection.

        Data never closes a cycle. Return h11's own list without copying it.
        """
        parts = self._conn.send_with_data_passthrough(event)
        assert parts is not None
        return parts

    def send_body_parts(
        self,
        data: bytes | SendfileRegion,
        more: bool = False,
    ) -> list[bytes | SendfileRegion]:
        """Serialize a response body chunk without combining passthrough data.

        h11's ``send_with_data_passthrough`` preserves the exact object passed
        as ``Data.data`` while still applying Content-Length or chunked writer
        accounting. The ASGI bridge uses this for protocol-owned sendfile:
        h11 validates the declared body length, and the bridge writes any
        framing bytes around the file transfer in order.
        """
        parts: list[bytes | SendfileRegion] = []
        if data:
            data_parts = self._conn.send_with_data_passthrough(h11.Data(data=cast(Any, data)))
            if data_parts:
                parts.extend(cast("list[bytes | SendfileRegion]", data_parts))
        if not more:
            parts.append(self._conn.send(h11.EndOfMessage()))
        return parts

    def start_new_cycle(self) -> None:
        """Prepare for the next request on keep-alive connections."""
        self._conn.start_next_cycle()
        self._scanning_headers = True
        self._header_scan.clear()
        trailing, _closed = self._conn.trailing_data
        if trailing:
            # Pipelined bytes are already inside h11; scan them for the next
            # header block without feeding h11 a second time.
            self._note_header_bytes(trailing)

    def _note_header_bytes(self, data: bytes) -> None:
        """Track the current request head so ``max_header_size`` can be enforced."""
        if not self._scanning_headers or self._pending_parse_error is not None:
            return
        self._header_scan.extend(data)
        header_end = self._header_scan.find(_CRLFCRLF)
        try:
            if header_end == -1:
                _enforce_header_block_size(len(self._header_scan), self._max_header_size)
                return
            _enforce_header_block_size(header_end, self._max_header_size)
        except ParseError as exc:
            self._pending_parse_error = exc
            return
        self._scanning_headers = False
        self._header_scan.clear()

    def _validate_request_headers(self, headers: tuple[tuple[bytes, bytes], ...]) -> None:
        """Apply the shared header policy after h11 has parsed a request."""
        try:
            _validate_parsed_headers(headers, max_headers=self._max_headers)
        except ParseError as exc:
            self._pending_parse_error = exc
            raise

    def _raise_pending_parse_error(self) -> None:
        """Raise a parse error recorded while scanning or validating headers."""
        pending = self._pending_parse_error
        if pending is not None:
            raise pending

    # -- Introspection ------------------------------------------------------

    @property
    def their_state(self) -> Any:
        """Current h11 client-side state (for diagnostics)."""
        return self._conn.their_state

    @property
    def our_state(self) -> Any:
        """Current h11 server-side state (for diagnostics)."""
        return self._conn.our_state

    @property
    def client_is_waiting_for_100_continue(self) -> bool:
        """True if the client sent Expect: 100-continue."""
        return self._conn.client_is_waiting_for_100_continue

    def has_pending_data(self) -> bool:
        """True if h11 has buffered data from a pipelined request.

        After ``start_new_cycle()``, h11 may still have unconsumed
        bytes from a previous read.  Check this before doing another
        socket read to avoid blocking when data is already available.

        """
        trailing, _ = self._conn.trailing_data
        return bool(trailing)
