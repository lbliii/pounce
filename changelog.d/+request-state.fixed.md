HTTP and WebSocket requests now receive shallow copies of the ASGI lifespan namespace. Each request owns its top-level keys. Applications that need shared updates can store a synchronized object in lifespan state during startup.

Pounce worker pools now release request context after thread work finishes, including on free-threaded Python. Use `asyncio.to_thread` to propagate context variables into a specific job.
