---
title: "Where does Pounce fit?"
description: "Pounce sits between your Python application and its clients. It accepts connections, runs your ASGI callable and sends each response back over the network."
layout: page
type: doc
weight: 10
---

## [ASGI and protocols](/product/server/)

A browser requests an order status. Pounce turns the connection into an ASGI call, then writes the response your app sends back.

## [Worker models](/product/workers/)

The same worker count can mean separate processes or threads in one process. Your Python runtime and the selected mode determine what is shared.

## [Startup and shutdown](/product/lifecycle/)

A deploy starts while someone is downloading a report. Give active work time to finish and make sure a replacement can serve the next request.


## What stays in your application?

Your framework owns routes, authentication and business logic. Pounce owns the network listener, the worker lifecycle and the connection to the client. If a reverse proxy sits in front, it has its own buffering and timeout settings.

Start with an ASGI application you already run. For a Python web framework that renders HTML on the server, [explore Chirp](https://lbliii.github.io/chirp/).

[Run a local app](/docs/get-started/quickstart/) · [See deployment scenarios](/use-cases/)
