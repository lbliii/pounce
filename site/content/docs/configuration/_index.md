---
title: "Configure the Pounce ASGI server"
description: "Change the port for a single run, save project defaults or find a setting in the Python configuration API."
draft: false
weight: 40
lang: en
type: doc
tags: [configuration, settings, cli, tls]
keywords: [configuration, settings, serverconfig, cli, tls, ssl, display]
category: reference
icon: sliders

cascade:
  type: doc
nav_title: "Configuration"
---

## Try a setting

Add a [CLI flag](/docs/configuration/cli/) to change one run. For example,
to serve [the sample app](/docs/get-started/quickstart/) on port 8001, run
the following command.

```bash
pounce serve --app myapp:app --port 8001
```

Check `http://127.0.0.1:8001/`. Stop the server with Ctrl+C.

## Keep the setting

Save this line in `pounce.toml` in the directory where you start Pounce.

```toml
port = 8001
```

Alternatively, put the line under `[tool.pounce]` in `pyproject.toml`.
Pounce checks `pounce.toml` first. Start it again with
`pounce serve --app myapp:app` and check the port. Explicit flags override
file settings. Use `--config` to select a file elsewhere.

## Look up a setting

- [ServerConfig](./server-config/) lists types, defaults and beta fields.
- [TLS](./tls/) covers certificates and HTTP/2 negotiation.
- [Display and signage](./display/) controls the startup banner.
- [Python API](/docs/reference/api/#pouncerun) shows how to pass settings from a script.
