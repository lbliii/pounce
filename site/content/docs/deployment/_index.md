---
title: "Deploy a Python ASGI application with Pounce"
description: "Choose a worker model, configure a proxy and plan for shutdown, monitoring and production traffic."
draft: false
weight: 50
lang: en
type: doc
tags: [deployment, production, workers, compression, security, observability]
keywords: [deployment, production, workers, compression, scaling, security, monitoring]
category: how-to
icon: server

cascade:
  type: doc
nav_title: "Deployment"
---

[Start behind a proxy](./production/), [check which forwarded headers to trust](./security/)
and [verify readiness](./observability/). Before adding workers, check
[where your app opens database connections](./workers/). Test an open
request during [shutdown](./lifecycle/).

:::{cards}
:columns: 2
:gap: medium

:::{card} Production
:icon: shield
:link: ./production
Hardening, reverse proxy, and scaling patterns.
:::{/card}

:::{card} Workers
:icon: cpu
:link: ./workers
Configuring worker count, thread vs process mode.
:::{/card}

:::{card} Railway
:icon: cloud
:link: ./railway
Check TLS, proxy headers and open requests during a deploy.
:::{/card}

:::{card} Framework Embedding
:icon: plug
:link: ./embedding
Set up a framework launcher and choose which proxies to trust.
:::{/card}

:::{card} Embedded Server
:icon: monitor
:link: ./embedded
Start a local server with a desktop tool and stop it on exit.
:::{/card}

:::{card} Compression
:icon: minimize-2
:link: ./compression
Zstd, gzip, and content negotiation.
:::{/card}

:::{card} Security
:icon: lock
:link: ./security
Proxy headers, CRLF protection, request smuggling.
:::{/card}

:::{card} Observability
:icon: activity
:link: ./observability
Health checks, metrics, OpenTelemetry, Sentry.
:::{/card}

:::{card} Server Lifecycle
:icon: refresh-cw
:link: ./lifecycle
Graceful reload, hot deploy, and shutdown.
:::{/card}

:::{card} Backpressure
:icon: shield-off
:link: ./backpressure
Rate limiting and request queueing.
:::{/card}

:::{/cards}
