---
name: verify-pounce
description: Verify Pounce ASGI server, free-threaded Python, worker, or embedded startup edits with the narrowest relevant checks.
---

# Verify Pounce edits

1. Identify the runtime and package the change will actually use. Pounce supports
   stock Python 3.14 as well as 3.14t; the Verify hook is specifically for the
   free-threaded profile, not a requirement for stock apps. Confirm the
   installed package is the one you intend to test.
2. Run the project’s opted-in Pounce verification before claiming the installed
   Pounce import kept the GIL disabled. If loopback smoke is enabled, its one
   HTTP/1.1 request exercises a bundled ASGI app, not the user's application.
3. For worker or ASGI changes, use the relevant existing tests, for example
   the embedded startup/lifespan case in tests/integration/test_embedded.py.
   Start with the named happy path. Use the repository's normal preflight and
   CI for the broader release contract. One smoke request proves neither
   protocol conformance nor multi-worker behavior.
4. For performance changes, use the matched workloads in benchmarks/README.md
   outside the Stop hook. Record the interpreter, worker mode, protocol,
   workload and baseline. Do not invent a performance threshold or use the
   smoke request as a benchmark.

Do not install dependencies, change hook trust, import the user's app or
contact any deployed service without authorization. Report checks that
could not run, rather than implying they passed.
