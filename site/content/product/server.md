---
title: "From socket to Python."
description: "A browser requests an order status. Pounce turns the connection into an ASGI call, then writes the response your app sends back."
layout: page
type: doc
weight: 10
---

## Point Pounce at your app

If `myapp.py` exports an ASGI callable named `app`, start a single worker from that directory.

```bash
pounce serve --app myapp:app --workers 1 --port 8000
```

Open a route your app handles. Pounce parses the request and supplies `scope`, `receive` and `send`. Your app reads request data, selects a route and sends the status, headers and body.

## Keep the connection useful

A short JSON response can finish in one write. A report can send multiple body messages and set `more_body` until the last chunk. For an interactive client that needs to send messages both ways, consider [WebSocket](/docs/protocols/websocket/).

## Select the protocol at the edge

HTTP/1.1 comes with the base install. Optional packages add [HTTP/2](/docs/protocols/http2/), WebSocket, [TLS](/docs/configuration/tls/) and [HTTP/3](/docs/protocols/http3/). When a proxy terminates the public connection, check the protocol it actually speaks to your application server.

[Compare delivery times](/use-cases/streaming/) · [Install protocol extras](/docs/get-started/installation/)
