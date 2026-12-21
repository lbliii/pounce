---
title: "Install bengal-pounce and optional protocol extras"
description: Set up Python, install Pounce with pip or uv and add optional protocols.
draft: false
weight: 20
lang: en
type: doc
tags: [installation, setup]
keywords: [install, pip, uv, extras, h2, websocket, tls]
category: onboarding
nav_title: "Installation"
---

## Prerequisites

Check `python --version`. Use Python 3.14 or later. Both standard and
free-threaded builds work. If your project already has a virtual environment,
activate it and [install Pounce](#install).

For a new project on macOS or Linux, run these commands in an empty directory.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
```

On Windows with PowerShell, use `py -3.14 -m venv .venv` and
`.\.venv\Scripts\Activate.ps1`.

## Install

```bash
python -m pip install bengal-pounce
```

In a uv project, use `uv add bengal-pounce` instead. Prefix the commands
in this guide with `uv run`, as in `uv run pounce --help`.

To work on Pounce itself, clone the development branch. It can include
changes that haven’t reached PyPI.

```bash
git clone https://github.com/lbliii/pounce.git
cd pounce
uv sync --group dev
```

## Verify

```bash
pounce --help
```

Look for `serve` in the command list. If the shell cannot find `pounce`,
check `python -m pip show bengal-pounce` in the same environment or
[check your PATH](/docs/troubleshooting/).

## Optional Extras

The base package serves HTTP/1.1 and depends directly on `h11` and `milo-cli`.
For other protocols, quote the brackets so your shell passes them to pip.

| Needed for | Install |
| --- | --- |
| [HTTP/2](/docs/protocols/http2/) | `python -m pip install 'bengal-pounce[h2]'` |
| [WebSocket](/docs/protocols/websocket/) | `python -m pip install 'bengal-pounce[ws]'` |
| [TLS with truststore](/docs/configuration/tls/) | `python -m pip install 'bengal-pounce[tls]'` |
| [HTTP/3 over QUIC](/docs/protocols/http3/) with TLS | `python -m pip install 'bengal-pounce[h3]'` |
| All four extras | `python -m pip install 'bengal-pounce[full]'` |

WebSocket over HTTP/2 needs both `h2` and `ws`. For all extras in a uv
project, run `uv add "bengal-pounce[full]"`.

## Next Steps

[Serve your app](/docs/get-started/) or [try a single file](/docs/get-started/quickstart/).
