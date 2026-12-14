"""Deterministic worker startup, handoff and recovery without forking pytest."""

import multiprocessing
import queue
import signal
import socket
import threading
from unittest.mock import Mock, call

import pytest

from pounce._errors import SupervisorError, WorkerError
from pounce._runtime import WorkerMode
from pounce.config import ServerConfig
from pounce.supervisor import Supervisor, _H3WorkerHandle, _target_id, _WorkerHandle


def _supervisor(mode: WorkerMode = WorkerMode.THREAD, **kwargs) -> Supervisor:
    return Supervisor(
        ServerConfig(workers=2, worker_mode="async", **kwargs),
        Mock(),
        mode=mode,
        app_path="example:app",
    )


@pytest.mark.parametrize(("limit", "expected"), [(5, [3, 2]), (0, [0, 0])])
def test_startup_partitions_connection_budget_then_drains_on_interrupt(
    monkeypatch: pytest.MonkeyPatch, limit: int, expected: list[int]
) -> None:
    sup = _supervisor(max_connections=limit)
    limits = []
    lifecycle = []

    def start(owner, worker_id):
        worker = owner._create_worker(worker_id, worker_id)
        try:
            limits.append(worker._max_connections)
            owner._startup_status_queue.put(("serving", worker_id, None))
        finally:
            worker._sock.close()

    monkeypatch.setattr(Supervisor, "_install_signals", Mock())
    monkeypatch.setattr(Supervisor, "_spawn_worker", start)
    monkeypatch.setattr(
        Supervisor, "_spawn_h3_worker", lambda _, idx: lifecycle.append(("udp", idx))
    )
    monkeypatch.setattr(Supervisor, "_watch", Mock(side_effect=KeyboardInterrupt))
    with socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as udp:
        sup.run([listener] * 2, [udp] * 2)
        assert listener.fileno() >= 0
        assert udp.fileno() >= 0
    assert limits == expected
    assert lifecycle == [("udp", 0), ("udp", 1)]
    assert sup._shutdown_event.is_set()


def test_udp_listener_count_mismatch_reports_operator_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _supervisor()
    monkeypatch.setattr(Supervisor, "_install_signals", Mock())
    monkeypatch.setattr(Supervisor, "_spawn_worker", Mock())
    with (
        socket.socket() as listener,
        socket.socket(type=socket.SOCK_DGRAM) as udp,
        pytest.raises(SupervisorError) as error,
    ):
        sup.run([listener] * 2, [udp])
    assert error.value.code == "POUNCE_SUPERVISOR_UDP_SOCKET_COUNT_MISMATCH"


def test_initial_startup_ignores_duplicate_and_unrelated_worker_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _supervisor(startup_timeout=1)
    # Advance only the supervisor clock, never sleep or patch global time.
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0, 0, 0, 0, 0, 0, 1]
    monkeypatch.setattr("pounce.supervisor.time", clock)
    reports = Mock()
    reports.get.side_effect = [
        ("serving", 0, None),
        ("serving", 0, None),
        ("serving", 99, None),
        queue.Empty,
    ]
    sup._startup_status_queue = reports
    with pytest.raises(WorkerError, match=r"1\.0s: 1$") as error:
        sup._await_initial_workers_ready()
    assert error.value.code == "POUNCE_WORKER_STARTUP_FAILED"
    assert sup._shutdown_event.is_set()


def test_subinterpreter_startup_error_propagates_and_shutdown_reaches_survivors() -> None:
    sup = _supervisor(WorkerMode.SUBINTERPRETER)
    dead = Mock()
    dead.put.side_effect = RuntimeError("interpreter no longer bound")
    survivor = queue.Queue()
    status = queue.Queue()
    status.put(("error", "service initialization failed"))
    sup._iic_queues = [(dead, status), (survivor, queue.Queue())]
    with pytest.raises(WorkerError, match="service initialization failed"):
        sup._await_initial_workers_ready()
    sup._drain()
    assert survivor.get_nowait() == ("drain",)
    assert survivor.get_nowait() == ("shutdown",)
    assert sup._shutdown_event.is_set()


def test_subinterpreter_handoff_timeout_keeps_serving_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _supervisor(WorkerMode.SUBINTERPRETER, startup_timeout=1)
    clock = Mock()
    clock.monotonic.side_effect = [0, 2, 3]
    monkeypatch.setattr("pounce.supervisor.time", clock)
    statuses = queue.Queue()
    statuses.put(("serving",))
    queues = [(Mock(), statuses), (Mock(), queue.Queue())]
    result = sup._wait_for_subinterpreter_generation_ready(queues)
    assert result is not None
    assert result.endswith(": 1")
    assert not sup._shutdown_event.is_set()
    sup.shutdown()
    assert "shutdown requested" in (sup._wait_for_subinterpreter_generation_ready(queues) or "")


def test_replacement_timeout_and_shutdown_are_distinct(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _supervisor()
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0, 2]
    monkeypatch.setattr("pounce.supervisor.time", clock)
    reports = Mock()
    reports.get.side_effect = [("prepared", 0, None), ("starting", 1, None), queue.Empty]
    result = sup._await_replacement_phase(reports, {0, 1}, "prepared", 1)
    assert result == "replacement timeout waiting for prepared from [1]"
    assert not sup._shutdown_event.is_set()
    sup.shutdown()
    assert (
        sup._await_replacement_phase(reports, {1}, "serving", 1)
        == "shutdown requested during replacement startup"
    )


@pytest.mark.parametrize("failure", ["import", "spawn", "worker"])
def test_failed_reload_retains_application_and_generation(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    sup = _supervisor()
    original = sup._app
    old = Mock()
    sup._handles = [_WorkerHandle(0, Mock(), old)]
    loader = Mock(side_effect=ImportError("broken dependency") if failure == "import" else None)
    monkeypatch.setattr("pounce._importer.reimport_app", loader)
    # Preserve the concrete readiness protocol when simulating a crash.
    from pounce.worker import Worker

    replacement = Mock(spec=Worker)
    replacement.run.side_effect = RuntimeError("listener failed")
    create = Mock(
        side_effect=[replacement, OSError("socket unavailable")]
        if failure == "spawn"
        else [replacement, replacement]
    )
    monkeypatch.setattr(Supervisor, "_create_worker", create)
    sup.graceful_reload()
    assert sup._app is original
    assert sup._generation == 0
    assert sup._handles[0].worker is old
    assert not sup._shutdown_event.is_set()
    old.start_draining.assert_not_called()
    if failure == "import":
        create.assert_not_called()
    else:
        replacement.start_draining.assert_called()


@pytest.mark.parametrize("stuck", [True, False])
def test_restart_never_overlaps_stuck_tcp_or_quic_worker(
    monkeypatch: pytest.MonkeyPatch, stuck: bool
) -> None:
    sup = _supervisor(shutdown_timeout=0.5)
    app = sup._app
    tcp, quic, pool, distributor = [Mock(spec=threading.Thread) for _ in range(4)]
    for target in [tcp, quic, pool]:
        target.is_alive.return_value = stuck
    sup._handles = [_WorkerHandle(0, tcp, Mock())]
    sup._h3_handles = [_H3WorkerHandle(0, quic)]
    sup._udp_sockets = [Mock(), Mock()]
    draining = threading.Event()
    sup._accept_distributor_drain = draining
    sup._accept_distributor_handle = distributor
    sup._async_pool_handle = pool
    spawn, spawn_h3 = Mock(), Mock()
    monkeypatch.setattr(Supervisor, "_spawn_worker", spawn)
    monkeypatch.setattr(Supervisor, "_spawn_h3_worker", spawn_h3)
    monkeypatch.setattr(
        "pounce._importer.reimport_app", Mock(side_effect=ImportError("unavailable"))
    )
    sup.restart_workers()
    assert draining.is_set()
    for target in (tcp, quic, pool, distributor):
        target.join.assert_called_once_with(timeout=0.5)
    assert sup._app is app
    if stuck:
        spawn.assert_not_called()
        spawn_h3.assert_not_called()
        assert sup._shutdown_event.is_set()
    else:
        assert spawn.call_args_list == spawn_h3.call_args_list == [call(0), call(1)]
        assert not sup._shutdown_event.is_set()


def test_concurrent_reload_blocks_respawn_and_another_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _supervisor()
    spawn = Mock()
    monkeypatch.setattr(Supervisor, "_spawn_worker", spawn)
    monkeypatch.setattr(Supervisor, "_create_worker", Mock(side_effect=AssertionError))
    sup._reload_in_progress = True
    sup._respawn_worker(0)
    sup.restart_workers()
    sup.graceful_reload()
    sup._reload_in_progress = False
    sup._respawn_worker(10)
    spawn.assert_not_called()
    assert not sup._shutdown_event.is_set()
    assert sup._generation == 0


def test_process_fallback_on_platform_without_fork(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "pounce.supervisor.multiprocessing", Mock(get_context=Mock(side_effect=ValueError))
    )
    with pytest.raises(SupervisorError) as error:
        _supervisor(WorkerMode.PROCESS)
    assert error.value.code == "POUNCE_SUPERVISOR_FORK_UNAVAILABLE"
    assert "free-threaded" in (error.value.hint or "")


def test_process_handoff_keeps_canonical_socket_and_no_thread_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = Mock()
    ctx.Event.return_value = threading.Event()
    process = Mock(spec=multiprocessing.Process)
    process.pid = 332
    ctx.Process.return_value = process
    monkeypatch.setattr("pounce.supervisor._get_fork_context", lambda: ctx)
    sup = _supervisor(WorkerMode.PROCESS)
    with socket.socket() as sock:
        sup._sockets = [sock]
        sup._spawn_worker(0)
        process.start.assert_called_once()
        worker = ctx.Process.call_args.kwargs["target"].__self__
        assert worker._sock is sock
        assert worker._ext_shutdown is sup._shutdown_event
        assert worker._drain_on_shutdown
        assert sup._handles[0].worker is None
        assert _target_id(sup._handles[0].target) == "332"
        restart = Mock()
        monkeypatch.setattr(Supervisor, "restart_workers", restart)
        sup.graceful_reload()
        restart.assert_called_once()


@pytest.mark.parametrize("process", [False, True])
def test_watchdog_reports_dead_worker_and_skips_healthy_peers(
    monkeypatch: pytest.MonkeyPatch, process: bool
) -> None:
    sup = _supervisor()
    target = Mock(spec=multiprocessing.Process if process else threading.Thread)
    target.is_alive.return_value = False
    target.exitcode = 7
    handle = _WorkerHandle(1, target, None)
    if not process:
        handle._exc_holder = [RuntimeError("startup failed")]
    sup._handles = [_WorkerHandle(0, Mock(), None), handle]
    restart = Mock(side_effect=lambda _: sup.shutdown())
    monkeypatch.setattr(Supervisor, "_respawn_worker", restart)
    monkeypatch.setattr("pounce.supervisor._HEALTH_CHECK_INTERVAL", 0)
    sup._watch()
    restart.assert_called_once_with(1)
    if process:
        assert handle.last_exception is None
    else:
        assert isinstance(handle.last_exception, RuntimeError)
        assert _target_id(threading.current_thread()) == str(threading.get_ident())


@pytest.mark.parametrize("survives", [True, False])
def test_process_kill_only_after_unanswered_termination(survives: bool) -> None:
    sup = _supervisor()
    target = Mock(spec=multiprocessing.Process)
    target.is_alive.return_value = survives
    sup._force_stop(_WorkerHandle(0, target, None), 0.5)
    target.terminate.assert_called_once()
    target.join.assert_called_once_with(timeout=2.0)
    assert target.kill.call_count == int(survives)


def test_signal_handler_requests_shutdown_without_touching_real_signals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _supervisor()
    handlers = {}
    signals = Mock(SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT, Signals=signal.Signals)
    signals.signal.side_effect = handlers.__setitem__
    monkeypatch.setattr("pounce.supervisor.signal", signals)
    sup._install_signals()
    assert set(handlers) == {signal.SIGTERM, signal.SIGINT}
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert sup._shutdown_event.is_set()
