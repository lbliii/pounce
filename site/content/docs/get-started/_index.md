---
title: Get Started
description: Serve an existing ASGI app on localhost and check the response.
draft: false
weight: 10
lang: en
type: doc
tags: [getting-started, installation, quickstart]
keywords: [install, setup, quickstart, python asgi server, uvicorn migration]
category: onboarding
icon: rocket

cascade:
  type: doc
---

No app yet? [Run a tiny Python example](/docs/get-started/quickstart/).
For a fresh environment, [set up Python and pip](/docs/get-started/installation/).

## Run your app

Open a terminal in your project and activate its Python 3.14+ environment.
If you use `uvicorn myapp:app`, keep `myapp:app`. Otherwise, substitute the
module and name of your ASGI callable.

```bash
python -m pip install bengal-pounce
pounce serve --app myapp:app
```

| Where your app lives | Value for `--app` |
| --- | --- |
| `myapp.py` defines `app` | `myapp:app` |
| `api/main.py` defines `app` | `api.main:app` |
| Django’s `project/asgi.py` defines `application` | `project.asgi:application` |
| `myapp.py` defines a factory named `create_app` | `'myapp:create_app()'` |

For a project managed by uv, use `uv add bengal-pounce` and
`uv run pounce serve --app myapp:app`.

## Check a response

Leave the server running. From another terminal, request a page you know.

```bash
curl -i http://127.0.0.1:8000/
```

Check the status, content type and body against your app’s usual response.
A 404 means the server answered. Try a route your app defines, such as
`/health`. Press Ctrl+C in the server terminal to stop it.

- **Import failed?** Run `python -c "from myapp import app"` with your module and name. Check the directory and active environment.
- **Port in use?** Add `--port 8001` and change the URL to match.
- **Changing code?** Restart with `--reload` and [try an edit](/docs/get-started/quickstart/#enable-development-reload).

## Before you switch servers

[Compare responses with Uvicorn](/docs/tutorials/migrate-from-uvicorn/),
[add a protocol](/docs/get-started/installation/#optional-extras) or
[test your app over HTTP](/docs/testing/).
