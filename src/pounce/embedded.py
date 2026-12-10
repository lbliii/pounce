"""In-process server for one async worker.

Desktop and tool hosts use :func:`embedded` when they need a real ready signal
and :meth:`EmbeddedServer.stop`. The server runs on a daemon thread, waits until
lifespan startup and ``pounce.worker.startup`` succeed, and does not install
signal handlers or print the ``Server.run`` banner.

This helper serves one async worker. Reload, subinterpreter mode, sync worker
mode, and HTTP/3 listeners are rejected. HTTP/2 stays off unless the caller
opts in. ``Server.run`` is unchanged.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Collection
from dataclasses import replace
from typing import Any, cast

from pounce._middleware import Middleware, Response
from pounce._types import ASGIApp
from pounce.config import ServerConfig
from pounce.server import Server

logger = logging.getLogger("pounce.embedded")

_THREAD_NAME = "pounce-embedded"
_DESKTOP_DEFAULTS: dict[str, Any] = {
    "host": "127.0.0.1",
    "port": 0,
    "workers": 1,
    "worker_mode": "async",
    "reload": False,
    "access_log": False,
    "log_level": "warning",
    "log_format": "text",
    "worker_startup_failure": "shutdown",
    "http2_enabled": False,
    "http3_enabled": False,
}
_INVALID_HOST_BODY = b"Invalid Host header."


def embedded(
    app: ASGIApp,
    *,
    config: ServerConfig | None = None,
    shutdown_reason: str = "shutdown",
    allowed_hosts: Collection[str] | None = None,
    **kwargs: Any,
) -> EmbeddedServer:
    """Return an in-process server for one async worker.

    The object is a context manager. Entering it calls
    :meth:`EmbeddedServer.start` and waits until lifespan startup,
    ``pounce.worker.startup``, and the listener are ready. Exiting it calls
    :meth:`EmbeddedServer.stop`.

    Args:
        app: ASGI application callable.
        config: Pre-built configuration. Do not combine with keyword overrides.
        shutdown_reason: Value sent on ``pounce.worker.draining``.
        allowed_hosts: Host names accepted in the HTTP ``Host`` header, or
            ``None`` to skip the check.
        **kwargs: :class:`~pounce.config.ServerConfig` overrides. Desktop
            defaults bind ``127.0.0.1`` on an ephemeral port, use one async
            worker, and leave reload, access logs, HTTP/2, and HTTP/3 off.

    """
    return EmbeddedServer(
        app,
        config=config,
        shutdown_reason=shutdown_reason,
        allowed_hosts=allowed_hosts,
        **kwargs,
    )


class EmbeddedServer:
    """One async worker running inside the current process.

    ``start()`` returns only after the listener can accept connections and
    both lifespan startup and ``pounce.worker.startup`` have finished. A
    failed startup raises the original exception on the caller. ``stop()``
    drains open streams, closes the listener, and joins the server thread
    within ``shutdown_timeout``.

    Call ``start`` and ``stop`` from the host thread. The server itself runs
    on a daemon thread named ``pounce-embedded`` and does not replace
    ``SIGINT`` or ``SIGTERM`` handlers.

    """

    __slots__ = (
        "_app",
        "_config",
        "_failure",
        "_ready",
        "_server",
        "_shutdown_reason",
        "_stopped",
        "_thread",
    )

    def __init__(
        self,
        app: ASGIApp,
        *,
        config: ServerConfig | None = None,
        shutdown_reason: str = "shutdown",
        allowed_hosts: Collection[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self._app = _require_app(app)
        self._shutdown_reason = _require_shutdown_reason(shutdown_reason)
        self._config = _prepare_config(config, kwargs, _normalize_allowed_hosts(allowed_hosts))
        self._server: Server | None = None
        self._thread: threading.Thread | None = None
        self._failure: BaseException | None = None
        self._stopped = threading.Event()
        self._ready = threading.Event()

    def __enter__(self) -> EmbeddedServer:
        self.start()
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: object,
    ) -> None:
        self.stop()

    def start(self, *, timeout: float | None = None) -> str:
        """Start the server and return its URL or Unix socket path once ready.

        Args:
            timeout: Seconds to wait for readiness. Defaults to ``startup_timeout``.

        Returns:
            ``http://host:port`` for TCP, or the socket path for a Unix listener.

        Raises:
            RuntimeError: The server is already running.
            TimeoutError: Readiness did not arrive within *timeout*.
            Exception: The original lifespan or worker-startup failure.

        """
        thread = self._thread
        if thread is not None and thread.is_alive():
            raise RuntimeError(
                "Embedded server is already running. Call stop() before starting it again."
            )
        self._failure = None
        self._stopped.clear()
        self._ready.clear()
        self._server = Server(
            self._config,
            self._app,
            quiet=True,
            install_signal_handlers=False,
            drain_reason=self._shutdown_reason,
        )
        worker = threading.Thread(target=self._serve, name=_THREAD_NAME, daemon=True)
        self._thread = worker
        try:
            worker.start()
            self.wait_ready(timeout=timeout)
        except BaseException:
            self._stop_after_failed_start()
            raise
        return self._endpoint_string()

    def stop(self, *, timeout: float | None = None) -> None:
        """Drain open streams, close the listener, and join the server thread.

        A stream that ends when it receives ``pounce.worker.draining`` finishes
        inside this wait. ``stop()`` can be called more than once.

        Args:
            timeout: Seconds to wait for the thread. Defaults to ``shutdown_timeout``.

        Raises:
            TimeoutError: The thread was still alive when *timeout* elapsed.
                The server object stays running so ``stop()`` can be retried.

        """
        server = self._server
        thread = self._thread
        if server is None and thread is None:
            return
        budget: float | None = None
        if thread is not None and thread.is_alive():
            budget = _positive_timeout(timeout, default=self._config.shutdown_timeout)
        if server is not None:
            server.shutdown()
        if thread is not None and budget is not None:
            thread.join(budget)
            if thread.is_alive():
                raise TimeoutError(
                    "Embedded server did not stop within the shutdown timeout. "
                    "Call stop() again after in-flight responses finish, "
                    "or increase shutdown_timeout."
                )
        self._server = None
        self._thread = None
        self._ready.clear()

    def wait_ready(self, *, timeout: float | None = None) -> None:
        """Block until lifespan, worker startup, and the listener are ready.

        Args:
            timeout: Seconds to wait. Defaults to ``startup_timeout``.

        Raises:
            RuntimeError: The server was not started, or it exited before ready.
            TimeoutError: Readiness did not arrive within *timeout*.
            Exception: The original lifespan or worker-startup failure.

        """
        self._running_server()
        deadline = time.monotonic() + _positive_timeout(
            timeout,
            default=self._config.startup_timeout,
        )
        while True:
            self._raise_if_failed()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._raise_if_failed()
                raise TimeoutError(
                    "Embedded server was not ready before the timeout. "
                    "Lifespan and pounce.worker.startup must finish, "
                    "and the listener must accept connections."
                )
            server = self._running_server()
            if server._started_event.wait(min(0.05, remaining)):
                self._raise_if_failed()
                self._ready.set()
                return

    @property
    def url(self) -> str:
        """HTTP base URL for a TCP listener."""
        host, port = self._tcp_bound()
        return _format_http_url(host, port)

    @property
    def host(self) -> str:
        """Bound TCP host. This is the address the listener actually accepted."""
        return self._tcp_bound()[0]

    @property
    def port(self) -> int:
        """Bound TCP port. Ephemeral binds report the port the OS chose."""
        return self._tcp_bound()[1]

    @property
    def socket_path(self) -> str:
        """Unix socket path. Raises when the listener is TCP."""
        return self._require_socket_path()

    def _serve(self) -> None:
        """Run ``Server.run`` and keep the original failure for the host thread."""
        server = self._server
        if server is None:
            self._stopped.set()
            return
        try:
            server.run()
        except BaseException as exc:
            # The host thread re-raises this from start()/wait_ready(). Raising
            # again here would only dump a thread traceback.
            if server._startup_error is not None:
                self._failure = server._startup_error
            else:
                self._failure = exc
            logger.debug("Embedded server thread stored a startup failure", exc_info=exc)
        finally:
            self._stopped.set()

    def _stop_after_failed_start(self) -> None:
        """Join a server that failed before ready, then keep the original error."""
        try:
            self.stop()
        except TimeoutError:
            logger.warning(
                "Embedded server thread was still running after a failed start; "
                "raising the original startup error"
            )

    def _running_server(self) -> Server:
        server = self._server
        thread = self._thread
        if server is None or thread is None:
            raise RuntimeError(
                "Embedded server is not started. Call start() before waiting for readiness."
            )
        return server

    def _require_started(self) -> Server:
        server = self._server
        if server is None or not self._ready.is_set():
            raise RuntimeError(
                "Embedded server is not started. Call start() and use the address "
                "it returns after the server is ready."
            )
        return server

    def _tcp_bound(self) -> tuple[str, int]:
        server = self._require_started()
        if server._config.uds is not None:
            raise RuntimeError(
                "This embedded server listens on a Unix domain socket. "
                "Read socket_path instead of the HTTP url."
            )
        addr = server.bound_addr
        if addr is None:
            raise RuntimeError(
                "Embedded server is ready but has no TCP address. "
                "Check that start() finished without an error."
            )
        return addr

    def _require_socket_path(self) -> str:
        server = self._require_started()
        path = server._config.uds
        if not path:
            raise RuntimeError(
                "This embedded server listens on TCP. Read url, host, and port "
                "instead of socket_path."
            )
        return path

    def _endpoint_string(self) -> str:
        server = self._require_started()
        if server._config.uds is not None:
            return self._require_socket_path()
        host, port = self._tcp_bound()
        return _format_http_url(host, port)

    def _raise_if_failed(self) -> None:
        """Re-raise the original startup error on the host thread.

        Worker-hook failures are stored on the server before ``Server.run``
        wraps them. Lifespan failures propagate as themselves. Either one is
        raised here instead of a readiness timeout.
        """
        server = self._server
        if server is None:
            return
        started = server._started_event.is_set()
        failed = server._startup_failed.is_set()
        stopped_early = self._stopped.is_set() and not started
        if not failed and not stopped_early:
            return
        exc = server._startup_error if server._startup_error is not None else self._failure
        if exc is not None:
            raise exc
        raise RuntimeError(
            "Embedded server exited before it accepted connections. "
            "Check the application lifespan and the pounce.worker.startup hook."
        )


def _require_app(app: ASGIApp) -> ASGIApp:
    if isinstance(app, str):
        raise TypeError(
            "embedded() expects an ASGI callable. "
            "Use pounce.run for an import string such as 'myapp:app'."
        )
    if not callable(app):
        raise TypeError(
            "embedded() expects an ASGI callable. "
            "Pass the application object, not a configuration value."
        )
    return app


def _require_shutdown_reason(reason: str) -> str:
    if not isinstance(reason, str):
        raise TypeError(
            "shutdown_reason must be a non-empty string so drain hooks can "
            "report why the embedded server is stopping."
        )
    text = reason.strip()
    if not text:
        raise ValueError(
            "shutdown_reason must be a non-empty string so drain hooks can "
            "report why the embedded server is stopping."
        )
    return text


def _positive_timeout(timeout: float | None, *, default: float) -> float:
    if timeout is None:
        return default
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
        raise ValueError(
            "timeout must be a positive number of seconds so startup or shutdown can be bounded."
        )
    return float(timeout)


def _prepare_config(
    config: ServerConfig | None,
    kwargs: dict[str, Any],
    allowed_hosts: frozenset[str] | None,
) -> ServerConfig:
    if config is not None and kwargs:
        raise TypeError(
            "Pass a ServerConfig or keyword overrides to embedded(), not both. "
            "Put every setting in the config object when you build one."
        )
    if config is None:
        merged = dict(_DESKTOP_DEFAULTS)
        merged.update(kwargs)
        config = ServerConfig(**merged)
    _check_desktop_limits(config)
    if allowed_hosts is None:
        return config
    middleware: list[Middleware] = [_host_guard(allowed_hosts), *config.middleware]
    return replace(config, middleware=middleware)


def _check_desktop_limits(config: ServerConfig) -> None:
    workers = config.resolve_workers()
    if workers != 1:
        raise ValueError(
            f"embedded mode serves one async worker (got {workers}). "
            "Use pounce.run for multi-worker serving."
        )
    if config.worker_mode in {"sync", "subinterpreter"}:
        raise ValueError(
            "embedded mode serves one async worker "
            f"(worker_mode={config.worker_mode!r}). "
            "Use worker_mode 'async' or 'auto', or pounce.run for other modes."
        )
    if config.reload:
        raise ValueError(
            "embedded mode does not reload application code. "
            "Start a new EmbeddedServer after the app changes, or use pounce.run "
            "with reload."
        )
    if config.http3_enabled:
        raise ValueError(
            "embedded mode does not open an HTTP/3 listener. "
            "Use pounce.run when the host needs HTTP/3."
        )


def _normalize_allowed_hosts(allowed_hosts: Collection[str] | None) -> frozenset[str] | None:
    if allowed_hosts is None:
        return None
    if isinstance(allowed_hosts, str):
        raise TypeError(
            "allowed_hosts must be a collection of host names, not a single string. "
            "Pass a list such as ['app.local']."
        )
    normalized: set[str] = set()
    for host in allowed_hosts:
        if not isinstance(host, str):
            raise TypeError(
                "allowed_hosts entries must be host names, such as 'app.local' or '[::1]'."
            )
        text = host.strip().lower()
        if text:
            normalized.add(text)
    if not normalized:
        raise ValueError(
            "allowed_hosts must list at least one host name when the check is enabled. "
            "Pass None to accept any Host header."
        )
    return frozenset(normalized)


def _host_guard(allowed: frozenset[str]) -> Middleware:
    async def guard(scope: dict[str, Any]) -> dict[str, Any] | Response:
        hosts = _host_header_values(scope)
        if hosts and all(_host_allowed(value, allowed) for value in hosts):
            return scope
        return Response(
            status=400,
            headers=[
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(_INVALID_HOST_BODY)).encode("ascii")),
            ],
            body=_INVALID_HOST_BODY,
        )

    return cast("Middleware", guard)


def _host_header_values(scope: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for name, value in scope.get("headers") or ():
        if name == b"host" and isinstance(value, bytes):
            values.append(value.decode("latin-1"))
    return values


def _host_allowed(value: str, allowed: frozenset[str]) -> bool:
    candidate = value.strip().lower()
    if candidate in allowed:
        return True
    return _hostname_from_host(candidate) in allowed


def _hostname_from_host(value: str) -> str:
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return value
        return value[: end + 1]
    if value.count(":") == 1:
        host, _port = value.split(":", 1)
        return host
    return value


def _format_http_url(host: str, port: int) -> str:
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{display_host}:{port}"
