"""Server handoff, signal routing, observability and optional listener ownership."""

import asyncio
import json
import logging
import signal
import socket
import threading
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from pounce._runtime import WorkerMode
from pounce._types import Receive, Scope, Send
from pounce.config import ServerConfig
from pounce.display import DisplayConfig
from pounce.lifecycle import LoggingCollector, ResponseCompleted, StreamClosed, StreamOpened
from pounce.server import Server
from pounce.supervisor import Supervisor


async def _app(scope: Scope, receive: Receive, send: Send) -> None:
    if scope["type"] == "lifespan":
        assert (await receive())["type"] == "lifespan.startup"
        scope["state"]["ready"] = True
        await send({"type": "lifespan.startup.complete"})
        assert (await receive())["type"] == "lifespan.shutdown"
        await send({"type": "lifespan.shutdown.complete"})


@pytest.mark.asyncio
@pytest.mark.parametrize("supervised", [False, True])
async def test_first_signal_drains_second_escalates(
    monkeypatch: pytest.MonkeyPatch, supervised: bool
) -> None:
    """Invoke captured callbacks only. Never install handlers in the test runner."""
    loop = asyncio.get_running_loop()
    handlers = {}
    monkeypatch.setattr(loop, "add_signal_handler", handlers.__setitem__)
    monkeypatch.setattr(loop, "remove_signal_handler", handlers.pop)
    exit_now = Mock()
    server = Server(ServerConfig(port=0, worker_mode="async"), _app)
    monkeypatch.setattr("pounce.server.os", Mock(_exit=exit_now))
    reload_done = threading.Event()
    supervisor = Mock(spec=Supervisor)
    supervisor.graceful_reload.side_effect = reload_done.set

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        if supervised:
            await server._run_lifespan_then_supervise(supervisor, [listener])
            supervisor.set_lifespan_state.assert_called_once_with({"ready": True})
            supervisor.run.assert_called_once_with([listener], None)
            if hasattr(signal, "SIGHUP"):
                handlers[signal.SIGHUP]()
                assert await asyncio.to_thread(reload_done.wait, 2)
        else:
            serving = asyncio.create_task(server._run_single_async(listener))
            try:
                assert await asyncio.to_thread(server._started_event.wait, 2)
                handlers[signal.SIGINT]()
            finally:
                if not server._shutdown_event.is_set():
                    server.shutdown()
                await asyncio.wait_for(serving, 2)
            assert server._shutdown_event.is_set()

        if supervised:
            handlers[signal.SIGINT]()
            supervisor.shutdown.assert_called_once_with()
        exit_now.assert_not_called()
        handlers[signal.SIGTERM]()
        exit_now.assert_called_once_with(1)


def test_watcher_restarts_supervisor_and_stops_on_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stopped = threading.Event()
    restarted = threading.Event()
    config = ServerConfig(
        port=0, workers=2, reload=True, reload_dirs=(str(tmp_path),), reload_include=(".html",)
    )
    server = Server(config, _app, install_signal_handlers=False)
    supervisor = Mock(spec=Supervisor)
    supervisor.restart_workers.side_effect = restarted.set
    monkeypatch.setattr("pounce.server.Supervisor", Mock(return_value=supervisor))
    observed = {}

    def watch(dirs, on_change, *, stop_event, extra_extensions):
        observed.update(dirs=dirs, extensions=extra_extensions)
        on_change()
        if stop_event.wait(3):
            stopped.set()

    async def interrupted(self, owner, listeners, udp):
        observed["listeners"] = listeners
        assert owner is supervisor
        assert await asyncio.to_thread(restarted.wait, 2)
        raise KeyboardInterrupt

    monkeypatch.setattr("pounce._reload.watch_for_changes", watch)
    monkeypatch.setattr(Server, "_run_lifespan_then_supervise", interrupted)
    server._run_multi(2, WorkerMode.THREAD)
    assert stopped.wait(2)
    supervisor.shutdown.assert_called()
    supervisor.restart_workers.assert_called_once()
    assert tmp_path in observed["dirs"]
    assert observed["extensions"] == (".html",)
    assert all(sock.fileno() == -1 for sock in observed["listeners"])


def test_close_shared_listeners_survives_invalid_handles() -> None:
    broken, first, alias, last = Mock(), Mock(), Mock(), Mock()
    broken.fileno.side_effect = OSError("detached")
    first.fileno.return_value = alias.fileno.return_value = 45
    first.close.side_effect = OSError("already closed")
    last.fileno.return_value = 46
    Server._close_sockets([broken, first, alias, last])
    broken.close.assert_not_called()
    first.close.assert_called_once()
    alias.close.assert_not_called()
    last.close.assert_called_once()


def _quic_config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
        host="127.0.0.1",
        port=0,
        ssl_certfile=str(tmp_path / "certificate"),
        ssl_keyfile=str(tmp_path / "key"),
        http3_enabled=True,
        http3_zero_rtt_enabled=True,
        root_path="/test",
        compression=False,
        display=DisplayConfig(name="Example"),
    )


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("multi", [True, False])
def test_udp_uses_selected_tcp_port_or_disables_http3(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, available: bool, multi: bool
) -> None:
    config = _quic_config(tmp_path)
    server = Server(config, _app)
    monkeypatch.setattr("pounce.protocols.h3.is_h3_available", lambda: available)
    bind = Mock()
    target = "create_udp_listeners" if multi else "create_udp_listener"
    monkeypatch.setattr(f"pounce.server.{target}", bind)
    addr = ("127.0.0.1", 32145)
    result = (
        server._create_udp_listeners_if_h3(addr, 2)
        if multi
        else server._create_udp_listener_if_h3(addr)
    )
    if available:
        assert result is bind.return_value
        assert bind.call_args.args[0].port == addr[1]
        assert bind.call_args.args[1:] == ((2,) if multi else ())
    else:
        bind.assert_not_called()
        assert not result
        assert not server._config.http3_enabled
    assert config.port == 0
    assert config.http3_enabled


@pytest.mark.asyncio
async def test_datagram_setup_requires_readable_files_and_closes_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify the adapter's arguments without TLS negotiation or sending packets."""
    core = pytest.importorskip("zoomies.core")
    config = _quic_config(tmp_path)
    server = Server(config, _app)
    server._async_shutdown = asyncio.Event()
    server._async_shutdown.set()
    transport = Mock()
    create_endpoint = AsyncMock(return_value=(transport, Mock()))
    monkeypatch.setattr(asyncio.get_running_loop(), "create_datagram_endpoint", create_endpoint)
    quic = Mock()
    factory = Mock()
    monkeypatch.setattr("pounce.protocols.h3.is_h3_available", lambda: True)
    monkeypatch.setattr(core, "QuicConfiguration", quic)
    monkeypatch.setattr("pounce._h3_handler.create_zoomies_datagram_protocol_factory", factory)
    state = {"catalog": object()}
    with socket.socket(type=socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", 0))
        for name in ["certificate", "key"]:
            await server._run_single_h3(udp, state)
            create_endpoint.assert_not_awaited()
            quic.assert_not_called()
            (tmp_path / name).write_bytes(name.encode())
        await server._run_single_h3(udp, state)
        assert quic.call_args.kwargs["certificate"] == b"certificate"
        assert quic.call_args.kwargs["private_key"] == b"key"
        assert quic.call_args.kwargs["zero_rtt_policy"] is not None
        assert factory.call_args.kwargs["lifespan_state"] is state
        assert factory.call_args.args[3] == udp.getsockname()
        create_endpoint.assert_awaited_once_with(factory.return_value, sock=udp)
        transport.close.assert_called_once()


def test_tls_banner_exposes_capabilities_without_key_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = Server(_quic_config(tmp_path), _app)
    monkeypatch.setattr("pounce.server.configure_logging", Mock())
    monkeypatch.setattr("pounce.server.create_tls_context", Mock())
    monkeypatch.setattr("pounce.server.pounce_logging.is_json", lambda: True)
    monkeypatch.setattr(Server, "_run_single", Mock())
    server.run()
    raw = capsys.readouterr().err
    payload = json.loads(raw.splitlines()[-1])
    assert payload["url"].startswith("https://")
    assert payload["http3"]
    assert payload["tls"]
    assert payload["root_path"] == "/test"
    assert payload["app"]["name"] == "Example"
    assert "compression" not in payload
    assert str(tmp_path) not in raw


def test_stream_lifecycle_logs_drain_and_excludes_long_streams_from_slow_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = Server(
        ServerConfig(lifecycle_logging=True, log_format="json", log_slow_requests_threshold=0.25),
        _app,
    )
    server._apply_integrations()
    collector = server._lifecycle_collector
    assert isinstance(collector, LoggingCollector)
    log = Mock()
    monkeypatch.setattr(collector._logger, "log", log)
    collector.record(
        StreamOpened(connection_id=11, worker_id=2, method="GET", path="/events", timestamp_ns=1)
    )
    for streaming in (True, False):
        collector.record(
            ResponseCompleted(
                connection_id=11,
                worker_id=2,
                status=200,
                bytes_sent=5,
                duration_ms=250,
                timestamp_ns=2,
                streaming=streaming,
            )
        )
    collector.record(
        StreamClosed(connection_id=11, worker_id=2, reason="drain", duration_ms=250, timestamp_ns=3)
    )
    assert [entry.args[0] for entry in log.call_args_list] == [
        logging.DEBUG,
        logging.DEBUG,
        logging.INFO,
        logging.INFO,
    ]
    events = [json.loads(entry.args[2]) for entry in log.call_args_list]
    assert all(event["connection_id"] == 11 for event in events)
    assert "slow" not in events[1]
    assert events[2]["slow"]
    assert events[-1]["reason"] == "drain"


@pytest.mark.asyncio
async def test_prometheus_wrapper_only_intercepts_configured_endpoint() -> None:
    app = AsyncMock()
    server = Server(ServerConfig(metrics_enabled=True, metrics_path="/internal/metrics"), app)
    server._apply_integrations()
    receive, send = AsyncMock(), AsyncMock()
    await server._app({"type": "http", "path": "/internal/metrics"}, receive, send)
    assert send.await_args_list[0].args[0]["status"] == 200
    assert b"# HELP" in send.await_args_list[1].args[0]["body"]
    app.assert_not_called()
    scope = {"type": "http", "path": "/metrics"}
    await server._app(scope, receive, send)
    app.assert_awaited_once_with(scope, receive, send)


@pytest.mark.parametrize("status", ["present", "missing", "error"])
def test_optional_observability_never_blocks_startup(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    config = ServerConfig(
        otel_endpoint="http://localhost:4318",
        otel_service_name="example",
        sentry_dsn="test",
        sentry_environment="test",
        sentry_release="release",
    )
    server = Server(config, _app)
    error = RuntimeError("unavailable") if status == "error" else None
    init, configure, wrap = Mock(side_effect=error), Mock(side_effect=error), Mock()
    monkeypatch.setattr("pounce._otel.is_otel_available", lambda: status != "missing")
    monkeypatch.setattr("pounce._otel.configure_otel", configure)
    monkeypatch.setattr("pounce._sentry.is_sentry_available", lambda: status != "missing")
    monkeypatch.setattr("pounce._sentry.init_sentry", init)
    monkeypatch.setattr("pounce._sentry.create_sentry_wrapper", wrap)
    server._apply_integrations()
    if status == "missing":
        init.assert_not_called()
        configure.assert_not_called()
    else:
        configure.assert_called_once_with(endpoint=config.otel_endpoint, service_name="example")
        assert init.call_args.kwargs["release"] == "release"
    if status == "present":
        wrap.assert_called_once_with(_app)
        assert server._app is wrap.return_value
    else:
        wrap.assert_not_called()
        assert server._app is _app


@pytest.mark.parametrize("reload", [False, True])
def test_interrupt_closes_tcp_and_udp_and_preserves_app_on_failed_reimport(
    monkeypatch: pytest.MonkeyPatch, reload: bool
) -> None:
    server = Server(ServerConfig(port=0, reload=reload), _app, app_path="example:app")
    callback = []
    watching, stopped = threading.Event(), threading.Event()
    sockets = []

    def watch(dirs, on_change, *, stop_event, extra_extensions):
        callback.append(on_change)
        watching.set()
        if stop_event.wait(3):
            stopped.set()

    async def serve(self, listener, udp):
        sockets.extend([listener, udp])
        if reload and len(sockets) == 2:
            assert await asyncio.to_thread(watching.wait, 2)
            callback[0]()
            return
        raise KeyboardInterrupt

    reimport = Mock(side_effect=ImportError("missing dependency"))
    monkeypatch.setattr("pounce._reload.watch_for_changes", watch)
    monkeypatch.setattr("pounce._importer.reimport_app", reimport)
    monkeypatch.setattr(Server, "_run_single_async", serve)
    monkeypatch.setattr(
        Server, "_create_udp_listener_if_h3", lambda *_: socket.socket(type=socket.SOCK_DGRAM)
    )
    server._run_single()
    assert server._app is _app
    assert all(sock.fileno() == -1 for sock in sockets)
    if reload:
        assert stopped.wait(2)
        reimport.assert_called_once_with("example:app")
        assert len(sockets) == 4
    else:
        reimport.assert_not_called()
        assert len(sockets) == 2


@pytest.mark.asyncio
async def test_required_worker_timeout_preserves_original_exception_without_readiness() -> None:
    from pounce._errors import WorkerError

    timeout = TimeoutError("pool initialization timed out")

    async def slow_pool(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.startup":
            raise timeout
        await _app(scope, receive, send)

    server = Server(
        ServerConfig(worker_startup_failure="shutdown"), slow_pool, install_signal_handlers=False
    )
    with socket.socket() as listener, pytest.raises(WorkerError) as caught:
        await server._run_single_async(listener)
    assert caught.value.__cause__ is timeout
    assert server._startup_error is timeout
    assert server._startup_failed.is_set()
    assert not server._started_event.is_set()


@pytest.mark.asyncio
async def test_datagram_task_releases_transport_before_worker_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "pounce.worker.shutdown":
            events.append("worker closed")
        await _app(scope, receive, send)

    async def run_h3(self, udp, state):
        assert state["ready"]
        self.shutdown()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("datagram closed")

    monkeypatch.setattr(Server, "_run_single_h3", run_h3)
    server = Server(ServerConfig(port=0), app, install_signal_handlers=False)
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.bind(("127.0.0.1", 0))
        await asyncio.wait_for(server._run_single_async(tcp, udp), 2)
    assert events == ["datagram closed", "worker closed"]
