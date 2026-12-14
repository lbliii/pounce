---
title: Pounce in the Bengal stack
description: How Pounce connects to the other Python libraries and when to use each one.
weight: 50
tags: [about, ecosystem]
---

Pounce runs ASGI applications. Start with the server if you already have an app and want to control streaming, worker settings or graceful shutdown. Choose Chirp when you also need routing and page rendering.

## Choose a starting point

- [Publish documentation with Furatena](https://github.com/lbliii/furatena) to turn a guide into HTML, Markdown and a searchable catalog.
- [Build a web app with Chirp](https://lbliii.github.io/chirp/) to serve a page and update individual parts of it from Python.

## Work on a single layer

| Task | Project |
| --- | --- |
| Render components with named slots | [Kida](https://lbliii.github.io/kida/) |
| Serve an ASGI app | [Pounce](https://lbliii.github.io/pounce/) |
| Parse Markdown into a typed tree | [Patitas](https://lbliii.github.io/patitas/) |
| Highlight code | [Rosettes](https://lbliii.github.io/rosettes/) |
| Drive QUIC and HTTP/3 | [Zoomies](https://lbliii.github.io/zoomies/) |
| Expose a command to a terminal and an MCP client | [Milo](https://lbliii.github.io/milo-cli/) |
| Validate and render a page from a single file | [Plume](https://github.com/lbliii/plume) |
