---
title: "A server inside your tool."
description: "A desktop app needs a local web view. Let the host own the server’s lifetime and use the URL it receives when startup finishes."
layout: page
type: doc
weight: 30
---

## Let the host own startup

For a tool that already has an ASGI app, `pounce.embedded` runs one async worker in the current process. The context manager waits for startup and a listening socket before handing control back.

```python
from urllib.request import urlopen
import pounce
from myapp import app

with pounce.embedded(app) as server:
    with urlopen(server.url + "/") as response:
        print(response.status)
```

This example expects an app with a successful root route. For a desktop host, open the web view at `server.url` and keep the context open while the window uses it.

## Close the window cleanly

Exit the context when the host is finished. The server drains active work within its configured timeout and joins its thread. Keep the GUI event loop responsive while coordinating shutdown.

## Test the failure path

Make startup fail in a test app. Check that the host receives the error before it tries to open the web view. Then restore startup, request a page and close the tool while a stream is active.

[Read the embedding contract](/docs/deployment/embedded/) · [Test with a real listener](/docs/testing/)
