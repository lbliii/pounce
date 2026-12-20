---
title: Quickstart with a tiny app
description: Run a one-file app with no framework and see the response change after an edit.
draft: false
weight: 10
lang: en
type: doc
tags: [quickstart, tutorial]
keywords: [quickstart, asgi, hello world, first app]
category: onboarding
---

Already have an app? [Use its import path](/docs/get-started/).

## Create an ASGI App

In an empty directory, save this as `myapp.py`. Use a
[Python 3.14+ virtual environment](/docs/get-started/installation/).

```python
async def app(scope, receive, send):
    if scope["type"] != "http":
        return

    headers = [(b"content-type", b"text/plain")]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"Hello from Pounce!\n"})
```

The app handles HTTP requests and ignores other events. It sends the status
and headers first, then the body. Pounce listens for connections and calls
`app` for each request.

## Serve It

From the directory containing `myapp.py`, run these commands.

```bash
python -m pip install bengal-pounce
pounce serve --app myapp:app
```

`myapp:app` means “import `app` from `myapp`.” Leave Pounce running.
Open [the local page](http://127.0.0.1:8000/) or use a second terminal.

```bash
curl -i http://127.0.0.1:8000/
```

Look for `HTTP/1.1 200`, `content-type: text/plain` and this body.

```text
Hello from Pounce!
```

Press Ctrl+C in the server terminal to stop. If startup failed, check
[the import path and port](/docs/get-started/#check-a-response).

## Enable Development Reload

```bash
pounce serve --app myapp:app --reload
```

Change `Hello from Pounce!` to `Hello again!` and save. Once Pounce
restarts, repeat the request. You’ll see your new greeting.

Pounce watches the working directory, static mounts and extra `--reload-dir`
paths. Python, configuration, Markdown, HTML, CSS, JS and SVG files already
trigger reloads. Add `--reload-include ".rst,.scss"` for other extensions.
See the [file list](/docs/configuration/cli/#features).

## Configure Workers

The default single worker is enough for this example. Before adding workers,
[choose a count and check what they share](/docs/deployment/workers/).

## Next Steps

- [Launch from Python](/docs/reference/api/#pouncerun) with `pounce.run("myapp:app")`.
- [Use an app factory](/docs/configuration/cli/#usage) if your app needs a setup function.
- [Send the response in two parts](/use-cases/streaming/) and watch them arrive.
