---
title: "Pounce documentation for serving Python ASGI apps"
description: "Run an ASGI application, check a response and choose worker and deployment settings for your server."
draft: false
weight: 10
lang: en
type: doc
keywords: [pounce, python asgi server, documentation, deployment, uvicorn migration]
category: overview

cascade:
  type: doc
nav_title: "Documentation"
---

## Learn Pounce

[Serve your app](/docs/get-started/) with the same import path you use
with Uvicorn. Starting from scratch? [Write one Python file](/docs/get-started/quickstart/)
and see `Hello from Pounce!` in your terminal.

- [Set up Python](/docs/get-started/installation/) with pip or uv.
- [Move from Uvicorn](/docs/tutorials/migrate-from-uvicorn/) by comparing the same route on two ports.
- [Test an endpoint](/docs/testing/) over a real connection.
- [Watch a stream](/use-cases/streaming/) and check whether a proxy buffers it.

## Go Deeper

| Task | Where to look |
| --- | --- |
| Change a server setting | [CLI flags](/docs/configuration/cli/), [configuration files](/docs/configuration/) and [ServerConfig](/docs/configuration/server-config/) |
| Add a protocol | [HTTP/1.1, HTTP/2, WebSocket and HTTP/3](/docs/protocols/) |
| Deploy a service | [Production setup](/docs/deployment/), [workers](/docs/deployment/workers/) and [shutdown](/docs/deployment/lifecycle/) |
| Run inside another program | [Embed a server](/docs/deployment/embedded/) or [integrate a framework](/docs/deployment/embedding/) |
| Work with requests | [Static files, middleware and logging](/docs/features/) |
| Compare servers | [Architecture](/docs/about/), [benchmarks](/docs/about/performance/) and [worker models](/docs/deployment/workers/) |
| Write an integration | [Python reference](/docs/reference/) and [ASGI internals](/docs/extending/) |

## Troubleshooting

[Diagnose a startup or connection problem](/docs/troubleshooting/) or
[look up an exception](/docs/reference/errors/). For version changes,
see the [release notes](/releases/).
