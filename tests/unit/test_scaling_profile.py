"""Keep failed, dropped and invalid responses out of CPU efficiency estimates."""

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from benchmarks.fixed_rate import _DriverTiming, run_fixed_rate
from benchmarks.scaling_profile import _efficiency


@pytest.mark.parametrize("driver_timing", [False, True])
def test_wrong_success_body_is_not_counted(driver_timing: bool) -> None:
    class WrongBody(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"wrong")

    with HTTPServer(("127.0.0.1", 0), WrongBody) as server:
        server.timeout = 2
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        try:
            result = run_fixed_rate(
                f"http://127.0.0.1:{server.server_port}",
                duration=0.05,
                rate=20,
                connections=1,
                expected_body=b"right",
                driver_timing=driver_timing,
            )
        finally:
            thread.join(timeout=3)
    assert result["errors"] == 1
    row = _efficiency(result, {1: 0}, {1: 1})
    if driver_timing:
        timing = row["driver_timing"]
        assert timing["first_drop"] is None
        for key in ("scheduler", "client_queue", "http"):
            assert timing[key]["samples"] == 1
            assert timing[key]["max_ms"] >= 0
    else:
        assert "driver_timing" not in row
    assert row["response_errors"] == 1
    assert row["successful_per_cpu_second"] == 0


def test_count_only_successful_responses_across_processes() -> None:
    raw = {
        "completed": 10,
        "status_errors": 1,
        "response_errors": 1,
        "transport_errors": 1,
        "dropped": 1,
        "elapsed_seconds": 2,
    }
    result = {"load_tool_stdout": json.dumps(raw), "p99_latency_ms": 3.0, "errors": 4}
    row = _efficiency(result, {1: 2, 2: 4}, {1: 3, 2: 7})
    assert row["successful_per_cpu_second"] == 2
    assert row["successful_per_second"] == 4
    assert row["scheduled_p99_ms"] == 3
    with pytest.raises(RuntimeError, match="process tree"):
        _efficiency(result, {1: 0}, {1: 1, 2: 1})
    with pytest.raises(RuntimeError, match="counter"):
        _efficiency(result, {1: 1}, {1: 1})


def test_drop_evidence_uses_queue_window_and_half_open_intervals() -> None:
    timing = _DriverTiming(
        lateness_ns=[99_000_000, 8_000_000, 4_000_000, 0],
        attempts=[(1, 2, 5), (2, 5, 9), (4, 6, 10)],
        first_drop=(3, 5),
    )
    report = timing.report(capacity=2)
    assert report["scheduler"] == {"samples": 4, "p99_ms": 99, "max_ms": 99}
    assert report["first_drop"] == {
        "index": 3,
        "requests_in_flight": 1,
        "max_recent_lateness_ms": 8,
    }
    assert report["http"]["p99_ms"] == 4 / 1_000_000
    assert report["client_queue"]["p99_ms"] == 3 / 1_000_000


def test_queue_overload_still_fails_without_client_attempts(monkeypatch) -> None:
    def full(self, item):
        raise queue.Full

    monkeypatch.setattr(queue.Queue, "put_nowait", full)
    result = run_fixed_rate(
        "http://127.0.0.1:1/", duration=0.02, connections=1, rate=100, driver_timing=True
    )
    row = _efficiency(result, {1: 0}, {1: 1})
    assert row["errors"] == row["dropped"] == 2
    assert row["successful"] == 0
    timing = row["driver_timing"]
    assert timing["first_drop"]["index"] == 0
    assert timing["first_drop"]["requests_in_flight"] == 0
    assert timing["scheduler"]["samples"] == 2
    assert timing["http"]["samples"] == timing["client_queue"]["samples"] == 0


def test_transport_failure_keeps_diagnostic_and_error(monkeypatch) -> None:
    from http.client import HTTPConnection

    def disconnected(self, *args, **kwargs):
        raise ConnectionResetError("simulated test disconnect")

    monkeypatch.setattr(HTTPConnection, "request", disconnected)
    result = run_fixed_rate(
        "http://127.0.0.1:1/", duration=0.01, connections=1, rate=100, driver_timing=True
    )
    row = _efficiency(result, {1: 0}, {1: 1})
    assert row["errors"] == row["transport_errors"] == 1
    assert row["completed"] == row["dropped"] == 0
    assert row["driver_timing"]["http"]["samples"] == 1
    assert row["driver_timing"]["first_drop"] is None
