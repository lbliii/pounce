"""Built-in fixed-rate HTTP/1.1 load driver for sustained benchmark evidence.

The external ``wrk``/``hey`` path remains useful for saturation throughput.
This driver serves a different purpose: schedule requests at a fixed rate,
include scheduler delay in latency (avoiding coordinated omission), and retain
enough samples to report p50, p99, and p999 without an external binary.
"""

from __future__ import annotations

import http.client
import json
import queue
import statistics
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from math import ceil
from urllib.parse import urlsplit


@dataclass(slots=True)
class _Counters:
    completed: int = 0
    bytes_received: int = 0
    status_errors: int = 0
    transport_errors: int = 0
    response_errors: int = 0


@dataclass(frozen=True, slots=True)
class FixedRateRequest:
    """One request variant rotated by the fixed-rate load driver."""

    method: str = "GET"
    body: bytes | None = None
    headers: Mapping[str, str] = field(default_factory=dict)


def _percentile_ms(latencies_ns: list[int], percentile: float) -> float:
    """Return a nearest-rank latency percentile in milliseconds."""
    if not latencies_ns:
        return 0.0
    ordered = sorted(latencies_ns)
    rank = max(1, ceil(percentile * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1] / 1_000_000


@dataclass(slots=True)
class _DriverTiming:
    """Producer owns schedule data. Workers append attempts under the result lock."""

    lateness_ns: list[int] = field(default_factory=list)
    attempts: list[tuple[int, int, int]] = field(default_factory=list)
    first_drop: tuple[int, int] | None = None

    def report(self, capacity: int) -> dict:
        """Summarize after all workers join, using the same monotonic clock."""

        def distribution(values: list[int]) -> dict:
            return {
                "samples": len(values),
                "p99_ms": _percentile_ms(values, 0.99),
                "max_ms": max(values, default=0) / 1_000_000,
            }

        first = None
        if self.first_drop is not None:
            index, at = self.first_drop
            # The producer can wake late and immediately fill an idle queue.
            # Keep the lead-up and count overlapping calls without assigning blame.
            window = self.lateness_ns[max(0, index - capacity) : index + 1]
            first = {
                "index": index,
                "max_recent_lateness_ms": max(window) / 1_000_000,
                "requests_in_flight": sum(start <= at < end for _, start, end in self.attempts),
            }
        return {
            "scheduler": distribution(self.lateness_ns),
            "client_queue": distribution([start - queued for queued, start, _ in self.attempts]),
            "http": distribution([end - start for _, start, end in self.attempts]),
            "first_drop": first,
        }


def run_fixed_rate(
    url: str,
    *,
    duration: float,
    connections: int,
    rate: int,
    method: str = "GET",
    body_size: str | None = None,
    requests: Sequence[FixedRateRequest] | None = None,
    expected_body: bytes | None = None,
    driver_timing: bool = False,
) -> dict:
    """Drive *url* at ``rate`` scheduled requests/second.

    Each worker owns one persistent ``HTTPConnection``. The bounded schedule
    queue records overload as dropped requests instead of silently extending
    the run and turning a fixed-rate test into a saturation test. Latency is
    measured from the intended schedule time through the complete response,
    so queueing delay remains visible in tail percentiles. Set expected_body
    to require HTTP 200 and an exact payload match for every response.
    """
    if duration <= 0:
        raise ValueError("duration must be > 0")
    if connections < 1:
        raise ValueError("connections must be >= 1")
    if rate < 1:
        raise ValueError("rate must be >= 1")
    if requests is not None and not requests:
        raise ValueError("requests must contain at least one request variant")

    parsed = urlsplit(url)
    hostname = parsed.hostname
    if parsed.scheme != "http" or hostname is None:
        raise ValueError("fixed-rate driver supports http:// URLs only")
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    body = b"x" * int(body_size) if body_size and method == "POST" else None
    headers = {"content-type": "application/octet-stream"} if body is not None else {}
    request_plan = (
        tuple(requests) if requests is not None else (FixedRateRequest(method, body, headers),)
    )

    timing = _DriverTiming() if driver_timing else None
    schedule: queue.Queue[tuple[int, int, int] | None] = queue.Queue(
        maxsize=max(2, connections * 2)
    )
    latencies_ns: list[int] = []
    counters = _Counters()
    result_lock = threading.Lock()

    def worker() -> None:
        connection: http.client.HTTPConnection | None = None
        try:
            while True:
                scheduled = schedule.get()
                try:
                    if scheduled is None:
                        return
                    scheduled_ns, request_index, queued_ns = scheduled
                    request = request_plan[request_index % len(request_plan)]
                    if connection is None:
                        connection = http.client.HTTPConnection(
                            hostname,
                            parsed.port or 80,
                            timeout=max(5.0, duration),
                        )
                    send_ns = time.perf_counter_ns() if timing is not None else 0
                    try:
                        connection.request(
                            request.method,
                            target,
                            body=request.body,
                            headers=dict(request.headers),
                        )
                        response = connection.getresponse()
                        payload = response.read()
                        finished_ns = time.perf_counter_ns()
                        latency_ns = finished_ns - scheduled_ns
                        with result_lock:
                            if timing is not None:
                                timing.attempts.append((queued_ns, send_ns, finished_ns))
                            counters.completed += 1
                            counters.bytes_received += len(payload)
                            if response.status >= 400:
                                counters.status_errors += 1
                            elif expected_body is not None and (
                                response.status != 200 or payload != expected_body
                            ):
                                counters.response_errors += 1
                            latencies_ns.append(latency_ns)
                    except (OSError, http.client.HTTPException, TimeoutError):  # fmt: skip
                        failed_ns = time.perf_counter_ns() if timing is not None else 0
                        connection.close()
                        connection = None
                        with result_lock:
                            if timing is not None:
                                timing.attempts.append((queued_ns, send_ns, failed_ns))
                            counters.transport_errors += 1
                finally:
                    schedule.task_done()
        finally:
            if connection is not None:
                connection.close()

    workers = [threading.Thread(target=worker, daemon=True) for _ in range(connections)]
    for thread in workers:
        thread.start()

    started = time.perf_counter()
    started_ns = time.perf_counter_ns()
    interval_ns = 1_000_000_000 / rate
    scheduled = 0
    dropped = 0
    target_count = max(1, int(duration * rate))
    for request_index in range(target_count):
        due_ns = started_ns + int(request_index * interval_ns)
        remaining_ns = due_ns - time.perf_counter_ns()
        if remaining_ns > 0:
            time.sleep(remaining_ns / 1_000_000_000)
        queued_ns = 0
        if timing is not None:
            queued_ns = time.perf_counter_ns()
            timing.lateness_ns.append(queued_ns - due_ns)
        try:
            schedule.put_nowait((due_ns, request_index, queued_ns))
            scheduled += 1
        except queue.Full:
            if timing is not None and timing.first_drop is None:
                timing.first_drop = (request_index, queued_ns)
            dropped += 1

    schedule.join()
    elapsed = max(time.perf_counter() - started, duration)
    for _ in workers:
        schedule.put(None)
    schedule.join()
    for thread in workers:
        thread.join(timeout=1.0)

    errors = dropped + counters.status_errors + counters.transport_errors + counters.response_errors
    avg_latency_ms = statistics.fmean(latencies_ns) / 1_000_000 if latencies_ns else 0.0
    raw: dict = {
        "target_rps": rate,
        "scheduled": scheduled,
        "completed": counters.completed,
        "dropped": dropped,
        "status_errors": counters.status_errors,
        "transport_errors": counters.transport_errors,
        "response_errors": counters.response_errors,
        "elapsed_seconds": round(elapsed, 6),
    }
    if timing is not None:
        raw["driver_timing"] = timing.report(schedule.maxsize)
    return {
        "req_per_sec": counters.completed / elapsed,
        "avg_latency_ms": avg_latency_ms,
        "p50_latency_ms": _percentile_ms(latencies_ns, 0.50),
        "p99_latency_ms": _percentile_ms(latencies_ns, 0.99),
        "p999_latency_ms": _percentile_ms(latencies_ns, 0.999),
        "transfer_per_sec": f"{counters.bytes_received / elapsed:.0f}B",
        "total_requests": counters.completed,
        "errors": errors,
        "load_tool_stdout": json.dumps(raw, sort_keys=True),
        "load_tool_stderr": "",
    }
