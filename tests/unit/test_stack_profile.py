"""Contracts for streaming benchmark evidence."""

from copy import deepcopy

import pytest

from benchmarks.run_benchmark import build_profile_artifact
from benchmarks.stack_profile import check_regression, validate_page


@pytest.mark.issue(323)
def test_check_streamed_body() -> None:
    validate_page("/suspense", b"waiting-for-panel ... panel-complete")
    for data in (b"", b"waiting-for-panel", b"panel-complete waiting-for-panel"):
        with pytest.raises(ValueError, match="Suspense"):
            validate_page("/suspense", data)
    with pytest.raises(ValueError, match="Plume"):
        validate_page("/updates/", b"<html>error</html>")


def artifact(repeat: int = 3, latency: float = 10.0) -> dict:
    samples = [
        {
            "server": "pounce",
            "workload": path,
            "workers": 2,
            "req_per_sec": 100.0,
            "p99_latency_ms": latency,
        }
        for path in ("suspense", "updates")
        for _ in range(repeat)
    ]
    return build_profile_artifact(
        profile="stack",
        command=["bench"],
        server_command={"pounce": "serve"},
        samples=samples,
        workers=2,
        duration=1,
        connections=100,
        threads=1,
        load_tool="stack_profile.py",
        load_tool_version="1",
    )


def test_stack_gate_rejects_slow_or_incomparable_samples() -> None:
    baseline = artifact()
    check_regression(baseline, deepcopy(baseline))
    with pytest.raises(RuntimeError, match="stack regression"):
        check_regression(baseline, artifact(latency=40))
    with pytest.raises(ValueError, match="repeated"):
        check_regression(baseline, artifact(repeat=1))
    with pytest.raises(ValueError, match="connections"):
        check_regression(baseline, {**baseline, "connections": 5})
