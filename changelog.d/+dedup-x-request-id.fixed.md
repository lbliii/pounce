Response bridges add ``x-request-id`` only when the ASGI application did not already set that header, so Chirp apps no longer emit duplicates.
