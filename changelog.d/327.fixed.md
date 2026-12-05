Fixed an intermittent stall when a client reused an async HTTP/1.1 connection
while the previous ASGI request was finishing. The next request now reaches
the application even when it arrives during post-response cleanup.
