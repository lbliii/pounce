---
title: "Change the server first."
description: "Keep your routes and application code in place. Run Pounce on a second port, compare responses and check the behavior your clients rely on."
layout: page
type: doc
weight: 20
---

## Choose a read-only request

Keep the existing server on port 8000 in a test environment. Install Pounce in the same project environment and point it at the same application. Use test data and disable duplicate background jobs before starting another instance.

```bash
pounce serve --app myapp:app --workers 1 --port 8001
```

## Compare the client experience

For an app with a `/health` endpoint, run these requests. Substitute a known read-only route if needed.

```bash
curl -i http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8001/health
```

Compare status, content type and body. Follow with a redirect, an error and a long response. A successful health check alone tells you little about how a stream or WebSocket behaves.

## Rehearse the switch

Map server flags using the [migration guide](/docs/tutorials/migrate-from-uvicorn/). Check optional protocols, proxy headers and startup resources. Repeat with your intended [worker model](/product/workers/) before switching traffic.

Observe an in-flight request during a graceful stop. Keep the previous deployment available until the replacement meets your error and latency targets.

[Review the lifecycle](/product/lifecycle/) · [Plan monitoring](/docs/deployment/observability/)
