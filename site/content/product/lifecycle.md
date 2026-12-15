---
title: "What happens to an open request?"
description: "A deploy starts while someone is downloading a report. Give active work time to finish and make sure a replacement can serve the next request."
layout: page
type: doc
weight: 30
---

## Start before taking traffic

Load resources the application needs during startup. Separate application lifespan work from resources each worker must create. Check that a request reaching the replacement can actually use those resources.

## Observe a request in flight

Start a slow response in a test environment. Record when the first bytes arrive and when the last bytes arrive. Use [lifecycle logging](/docs/features/lifecycle-logging/) to match client behavior with server events.

## Drain with a deadline

During a graceful stop, leaving workers stop taking new work and give active connections time to finish. A finite shutdown timeout still applies. Compare it with the grace period your host provides and the time a typical response takes.

Repeat the test with a connection that outlives the deadline. Decide what the client will do when interrupted. Reload behavior depends on worker mode, so check the [lifecycle guide](/docs/deployment/lifecycle/) for your exact setup.

[Try a slow response](/use-cases/streaming/) · [Inspect health and metrics](/docs/deployment/observability/)
