---
title: "Run ASGI integration tests against a Pounce server"
description: "Start a real server for an integration test and exercise the application over a connection."
draft: false
weight: 80
lang: en
type: doc
tags: [testing, pytest, integration]
keywords: [testing, pytest, testserver, integration]
category: guide
nav_title: "Testing"
---

Use `TestServer` to send a request through the listener and worker.
Save this as `test_myapp.py` next to the [quickstart app](/docs/get-started/quickstart/).
The test starts its own server on an available port and stops it on exit.

## Context Manager

```python
from urllib.request import urlopen

from myapp import app
from pounce.testing import TestServer


def test_app():
    with TestServer(app) as server:
        with urlopen(server.url, timeout=5) as response:
            assert response.status == 200
            assert response.read() == b"Hello from Pounce!\n"
```

Run this against the original greeting. If you edited the text, update the
expected body too.

```bash
python -m pip install pytest
python -m pytest test_myapp.py
```

## Pytest Fixture

Installing `bengal-pounce` registers the `pounce_server` pytest fixture through
the package entry point. The fixture starts the server and stops it when
the test finishes. Use the returned server directly.

```python
from myapp import app


def test_with_fixture(pounce_server):
    server = pounce_server(app)
    assert server.is_running
```

The helper uses Pounce's normal listener, worker, lifespan, and shutdown paths,
so it catches integration bugs that a direct ASGI harness would miss.

## Multi-instance SSE

`RoundRobinTestProxy` pins each incoming TCP connection to the next real
`TestServer`. It preserves long-lived response bytes and is intended for tests
such as cross-instance EventStream fan-out; it is not a production proxy and
does not add forwarding headers.

```python
from pounce.testing import RoundRobinTestProxy, TestServer


with (
    TestServer(app_a) as instance_a,
    TestServer(app_b) as instance_b,
    RoundRobinTestProxy([instance_a, instance_b]) as proxy,
):
    assert proxy.url.startswith("http://")
    # Open SSE clients through proxy.url; successive TCP connections alternate
    # between instance_a and instance_b.
```
