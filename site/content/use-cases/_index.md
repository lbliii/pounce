---
title: "What are you serving?"
description: "Choose a client and a deployment environment. Each walkthrough ends with something you can verify from outside the app."
layout: page
type: doc
weight: 11
---

## [Streaming responses](/use-cases/streaming/)

Your app writes two lines a second apart. If the client gets both at once, compare the direct connection with the route through your proxy.

## [Moving from Uvicorn](/use-cases/migration/)

Keep your routes and application code in place. Run Pounce on a second port, compare responses and check the behavior your clients rely on.

## [Embedded servers](/use-cases/desktop/)

A desktop app needs a local web view. Let the host own the server’s lifetime and use the URL it receives when startup finishes.


## What matters to your client?

A browser reading a stream cares when the first chunk arrives. An API client cares whether a deployment changes the response. A desktop host needs to know exactly when it can open a local URL.

Use [real server tests](/docs/testing/) to make those expectations repeatable. Follow the same path through your proxy before drawing conclusions from a local run.

[Explore the server](/product/) · [Plan a deployment](/docs/deployment/)
