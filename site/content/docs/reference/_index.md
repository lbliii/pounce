---
title: "Pounce CLI and Python API reference"
description: "Look up a server command, Python function, configuration field or exception by name."
draft: false
weight: 70
lang: en
type: doc
tags: [reference, api, errors]
keywords: [reference, api, errors, types, configuration]
category: reference
icon: file-text

cascade:
  type: doc
nav_title: "Reference"
---

## Commands and settings

- [CLI reference](/docs/configuration/cli/) lists flags for `pounce serve`.
- [Configuration files](/docs/configuration/) keep settings across restarts.
- [ServerConfig](/docs/configuration/server-config/) lists defaults, types and stability.
- [Protocol extras](/docs/get-started/installation/#optional-extras) lists the package names.

## Python

[Start a server](/docs/reference/api/#pouncerun), [embed one](/docs/reference/api/#pounceembedded)
or [test an endpoint](/docs/testing/). The [API reference](/docs/reference/api/)
covers the ASGI types and events available to your code.

## Errors and versions

Look up the [exception class](/docs/reference/errors/) or
[diagnose the symptom](/docs/troubleshooting/). Check [release notes](/releases/)
before upgrading. Run `pounce serve --help` for the flags your version accepts.
To print a configuration template with defaults, run the following command.

```bash
pounce config schema --output-format toml-template
```
