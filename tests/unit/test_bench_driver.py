"""Contracts for the local benchmark driver, with no real load or subprocesses."""

import http.client
import io
import subprocess
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call

import pytest

from pounce import _bench, _cli


def test_rss_prefers_linux_current_resident_memory(monkeypatch):
    reader = Mock(return_value=io.StringIO("VmSize: 10240 kB\nVmRSS: 2560 kB\n"))
    monkeypatch.setattr(_bench, "open", reader, raising=False)
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert _bench._get_rss_mb(42) == 2.5
    reader.assert_called_once_with("/proc/42/status")
    run.assert_not_called()


@pytest.mark.parametrize(
    ("ps", "expected"),
    [
        (subprocess.CompletedProcess([], 0, stdout=" 3072\n"), 3),
        (subprocess.CompletedProcess([], 1, stdout="3072"), 0),
        (subprocess.CompletedProcess([], 0, stdout="unavailable"), 0),
        (FileNotFoundError(), 0),
        (subprocess.TimeoutExpired("ps", 5), 0),
    ],
)
def test_rss_falls_back_to_bounded_ps_query(monkeypatch, ps, expected):
    reader = Mock(side_effect=PermissionError())
    if expected:
        reader = Mock(return_value=io.StringIO("VmRSS: unavailable\n"))
    monkeypatch.setattr(_bench, "open", reader, raising=False)
    run = Mock(side_effect=[ps])
    monkeypatch.setattr(subprocess, "run", run)
    assert _bench._get_rss_mb(42) == expected
    run.assert_called_once_with(
        ["ps", "-o", "rss=", "-p", "42"], capture_output=True, text=True, timeout=5
    )


@pytest.mark.parametrize("ready", [True, False])
def test_readiness_retries_refusal_and_incomplete_response_until_deadline(monkeypatch, ready):
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0.1, 0.2 if ready else 1]
    monkeypatch.setattr(_bench, "time", clock)
    probe = Mock()
    connect = Mock(side_effect=[ConnectionRefusedError(), http.client.BadStatusLine(""), probe])
    monkeypatch.setattr(http.client, "HTTPConnection", connect)
    assert _bench._wait_for_server("localhost", 8181, timeout=1) is ready
    assert clock.sleep.call_args_list == [call(0.1), call(0.1)]
    if ready:
        probe.request.assert_called_once_with("GET", "/hello")
        probe.getresponse.return_value.read.assert_called_once_with()
        probe.close.assert_called_once_with()
    else:
        assert connect.call_count == 2


@pytest.mark.parametrize("body", [None, b"abc"])
def test_load_driver_reconnects_and_counts_only_completed_responses(monkeypatch, body):
    # Stop the real worker only after its first complete read. No sleeps or
    # assumptions about how many requests fit in a time slice.
    stop = threading.Event()
    monkeypatch.setattr(
        _bench,
        "threading",
        SimpleNamespace(Thread=threading.Thread, Lock=threading.Lock, Event=lambda: stop),
    )
    clock = Mock()
    clock.sleep.side_effect = lambda _seconds: stop.wait(3)
    clock.perf_counter.side_effect = [0, 1, 1.125]
    monkeypatch.setattr(_bench, "time", clock)
    broken, recovered = Mock(), Mock()
    broken.request.side_effect = ConnectionResetError()
    recovered.getresponse.return_value.read.side_effect = stop.set
    monkeypatch.setattr(http.client, "HTTPConnection", Mock(side_effect=[broken, recovered]))
    method = "POST" if body else "GET"
    counts = _bench._drive_load("localhost", 8181, "/body", method, body, 1, 1)
    assert counts == (1, 1, [125.0])
    headers = {"Content-Length": "3", "Content-Type": "application/octet-stream"} if body else {}
    for conn in (broken, recovered):
        conn.request.assert_called_once_with(method, "/body", body=body, headers=headers)
        conn.close.assert_called_once_with()


def test_suite_preserves_workload_order_and_reaps_slow_server(monkeypatch, tmp_path):
    import tempfile

    # Only create the benchmark app under this test's own directory.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    proc = Mock(pid=42)
    proc.wait.side_effect = [subprocess.TimeoutExpired("pounce", 5), 0]
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(_bench, "_wait_for_server", Mock(return_value=True))
    monkeypatch.setattr(_bench, "_get_rss_mb", Mock(side_effect=[10, 11, 12]))

    def drive(host, port, path, method, body, duration, connections):
        script = next(tmp_path.glob("pounce_bench_*/_bench_app.py"))
        assert "async def app(" in script.read_text()
        assert (host, port, duration, connections) == ("localhost", 8181, 3, 2)
        if path == "/body":
            assert method == "POST"
            assert body == b"x" * 1024
        else:
            assert method == "GET"
            assert body is None
        return 12, 1, [2.5] * 12

    load = Mock(side_effect=drive)
    monkeypatch.setattr(_bench, "_drive_load", load)
    suite = _bench._run_bench(["pounce", "serve"], "local", 3, 2, "localhost", 8181)
    assert [c.args[2] for c in load.call_args_list] == ["/hello", "/json", "/body"]
    assert [(w.name, w.rss_mb) for w in suite.workloads] == [
        ("hello", 10),
        ("json", 11),
        ("body", 12),
    ]
    assert all((w.rps, w.errors, w.p99) == (4, 1, 2.5) for w in suite.workloads)
    assert proc.method_calls == [
        call.terminate(),
        call.wait(timeout=5),
        call.kill(),
        call.wait(timeout=5),
    ]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("installed", [True, False])
def test_bench_cli_comparison_uses_distinct_ports_or_explains_missing_extra(
    monkeypatch, capsys, installed
):
    monkeypatch.setitem(sys.modules, "uvicorn", ModuleType("uvicorn") if installed else None)
    monkeypatch.setattr(_bench, "_find_free_port", Mock(side_effect=[8181, 8182]))

    def suite(cmd, label, duration, connections, host, port):
        assert cmd[:3] == [sys.executable, "-m", label]
        assert host == "127.0.0.1"
        assert cmd[cmd.index("--port") + 1] == str(port)
        assert cmd[cmd.index("--workers") + 1] == "3"
        assert (duration, connections) == (5, 7)
        return _bench.BenchSuite(label, 0, connections, duration)

    run = Mock(side_effect=suite)
    monkeypatch.setattr(_bench, "_run_bench", run)
    _cli.cli.run(["bench", "--workers", "3", "--duration", "5", "--connections", "7", "--compare"])
    report = capsys.readouterr().err
    assert "LOCAL SNAPSHOT" in report
    assert "Server: pounce" in report
    if installed:
        assert "Server: uvicorn" in report
        assert [c.args[-1] for c in run.call_args_list] == [8181, 8182]
    else:
        assert "pip install uvicorn" in report
        run.assert_called_once()
