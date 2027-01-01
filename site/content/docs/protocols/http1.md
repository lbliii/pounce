---
title: "How Pounce parses HTTP/1.1 requests"
description: "Compare the h11 path with the built-in parser and check which implementation handles an incoming request."
draft: false
weight: 10
lang: en
type: doc
tags: [http, h11, protocol]
keywords: [http, http1, h11, keep-alive, chunked]
category: reference
nav_title: "HTTP/1.1"
---

## Overview

HTTP/1.1 is Pounce's default and only required protocol. Every worker parses
the request head with the built-in parser in `pounce.protocols.h1_parse`.
h11 still frames request bodies (including chunked decoding on async workers)
and serializes responses.

## Built-in request-head parser

The shared parser does one pass over the header block and rejects malformed
input with a `POUNCE_PARSE_*` code:

- Method-token validation (rejects malformed tokens; valid extension methods pass through)
- Control characters in the request target
- Header lines with no colon, obs-fold, whitespace before the colon, bare CR/LF, non-token names, and CTL in values
- `Content-Length` that is not `1*DIGIT`
- Duplicate `Content-Length` and duplicate `Host`
- Missing `Host` on HTTP/1.1
- `Content-Length` together with `Transfer-Encoding`
- `Transfer-Encoding` whose final coding is not `chunked`
- `max_headers` and `max_header_size`

## h11 after the head

h11 remains the body and response state machine: Content-Length and chunked
body decoding, `Expect: 100-continue`, keep-alive cycles, and response
serialization. Request-head accept/reject decisions no longer go through h11.

## Extension Methods and `QUERY`

Pounce preserves syntactically valid HTTP method tokens instead of maintaining
an allowlist. In particular, `QUERY` requests and their bodies reach the ASGI
application with `scope["method"] == "QUERY"` on HTTP/1.1, HTTP/2, and HTTP/3.
This behavior is tested through each protocol path.

`QUERY` remains defined by an
[active IETF Internet-Draft](https://datatracker.ietf.org/doc/draft-ietf-httpbis-safe-method-w-body/),
not a published RFC. Pounce supplies transport and ASGI forwarding only: the
application owns query semantics, media-type validation, caching, authorization,
and any `Accept-Query` response field. Intermediaries in front of Pounce must
also be configured to pass the method and request body.

## Keep-Alive

Pounce reuses TCP connections between requests (HTTP/1.1 keep-alive). The timeout is configurable:

```python
pounce.run("myapp:app", keep_alive_timeout=5.0)  # seconds
```

After the timeout, idle connections are closed. Set `max_requests_per_connection` to limit requests per connection (0 = unlimited).

## Chunked Transfer

Pounce handles chunked transfer encoding transparently. When your ASGI app sends multiple `http.response.body` events with `more_body=True`, Pounce uses chunked encoding automatically.

## Expect: 100-continue

When a client sends an `Expect: 100-continue` request header, it withholds the
request body until the server acknowledges with an interim `100 Continue`
status line. Pounce emits that interim response before reading the body on both
the async and sync HTTP/1.1 worker paths, so clients that
wait for it do not stall. This is HTTP/1.1 only; HTTP/2 and HTTP/3 use their own
flow-control mechanisms instead.

## Trailers

HTTP/1.1 trailing headers (sent after a chunked body) are not supported. Pounce
does not surface request trailers to the ASGI app and does not emit response
trailers. Applications that rely on trailers should not depend on them with
Pounce.

## Limits

| Setting | Default | Description |
|---------|---------|-------------|
| `max_request_size` | 1 MB | Maximum request body size |
| `max_header_size` | 64 KB | Maximum total header size |
| `max_headers` | 100 | Maximum number of headers |
| `h11_max_incomplete_event_size` | 16 KB | h11 parser buffer limit |

## See Also

- [[docs/protocols/http2|HTTP/2]] — Stream multiplexing and header compression
- [[docs/configuration/server-config|ServerConfig]] — All configuration options
