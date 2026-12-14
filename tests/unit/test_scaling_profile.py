"""Keep failed, dropped and invalid responses out of CPU efficiency estimates."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from benchmarks.fixed_rate import run_fixed_rate
from benchmarks.scaling_profile import _efficiency


def test_wrong_success_body_is_not_counted() -> None:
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
            )
        finally:
            thread.join(timeout=3)
    assert result["errors"] == 1
    row = _efficiency(result, {1: 0}, {1: 1})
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
