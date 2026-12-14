Idle HTTP/1 connections and speculative browser connections no longer occupy a synchronous worker between requests. Single-worker servers now enforce the configured connection limit, refuse readiness on lifespan startup timeout, and retire idle connections during shutdown. Worker and application cleanup share the single-worker shutdown budget.

Synchronous workers isolate request context on reused event loops. Browser EventSource requests with an explicit event-stream Accept header can enter the async pool before application dispatch, and disconnected clients release their subscriptions.

Synchronous workers now wake the streaming and WebSocket pool as soon as a connection is ready, removing the polling delay before the first event.
