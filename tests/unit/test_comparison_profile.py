"""Ensure the comparison records useful work and reports the archived evidence."""

import json
import threading
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from benchmarks.comparison import CASES, command, score
from benchmarks.mixed import read_stream
from benchmarks.report import render, summarize
from benchmarks.run_benchmark import _server_version, load_artifact

ROOT = Path(__file__).resolve().parents[2] / "benchmarks"
SNAPSHOT = ROOT / "artifacts/2026-12-15-main"


def test_explicit_uvicorn_pair_and_async_override() -> None:
    assert command("uvicorn-h11", "chirp", 9010, 4)[-4:] == ["--http", "h11", "--loop", "asyncio"]
    assert command("uvicorn-native", "chirp", 9010, 4)[-4:] == [
        "--http",
        "httptools",
        "--loop",
        "uvloop",
    ]
    assert command("pounce-async", "chirp", 9010, 4)[-2:] == ["--worker-mode", "async"]
    assert _server_version("h11").startswith("h11 ")


def test_score_counts_only_success_and_includes_time_to_drain() -> None:
    data = {
        "statusCodeDistribution": {"200": 6, "503": 1},
        "errorDistribution": {"timeout": 1},
        "summary": {"total": 2, "totalData": 60},
        "latencyPercentiles": {"p50": 0.001, "p99": 0.025, "p99.9": 0.140},
    }
    assert score(data, 10, 8) == {
        "total_requests": 8,
        "errors": 2,
        "req_per_sec": 3,
        "p50_latency_ms": 1,
        "p99_latency_ms": 25,
        "p999_latency_ms": 140,
    }
    with pytest.raises(ValueError, match="request counts"):
        score(data, 10, 9)
    with pytest.raises(ValueError, match="response bytes"):
        score(data, 11)


def test_report_keeps_drops_and_rejects_incomplete_groups() -> None:
    data = load_artifact(SNAPSHOT / "314t-mixed.json.gz")
    rows = summarize(data)
    pounce = next(r for r in rows if r["server"] == "Pounce")
    assert pounce["drops"] == 213
    assert pounce["errors"] == 0
    data["raw_output"].pop()
    with pytest.raises(ValueError, match="raw outputs"):
        summarize(data)
    data["samples"].pop()
    with pytest.raises(ValueError, match="trial counts"):
        summarize(data)


def test_published_tables_reproduce_from_samples() -> None:
    ci = sorted(SNAPSHOT.glob("python-*.json.gz"))
    local = sorted(SNAPSHOT.glob("314*.json.gz"))
    assert {p.name for p in ci} == {
        f"python-{runtime}-{case}.json.gz"
        for runtime in ("3.14-process", "3.14t-thread")
        for case in ("hello", "chirp")
    }
    assert {p.name for p in local} == {
        f"{runtime}-{case}.json.gz" for runtime in ("314", "314t") for case in CASES
    }
    assert render(ci + local) == (ROOT / "RESULTS.md").read_text()
    for path in ci + local:
        data = load_artifact(path)
        assert data["git_sha"] == "36e0e9288465c2664aa1c124c47f7fb609a2b6d2"
        threaded = data["python_gil_mode"] == "free-threaded"
        assert threaded == path.name.startswith(("314t-", "python-3.14t-"))
        servers = {"pounce", "hypercorn"}
        if path in local:
            servers.update({"uvicorn-h11", "uvicorn-native", "granian"})
            if threaded and data["workers"] > 1:
                servers.add("pounce-async")
            assert data["workload"] in CASES
            assert path.name.endswith(f"-{data['workload']}.json.gz")
            _, workers, connections, rate = CASES[data["workload"]]
            assert data["workers"] == workers
            assert data["connections"] == connections
            assert (data["target_rps"] or 0) == rate
            assert data["duration_seconds"] == (2 if data["workload"] == "mixed" else 3)
        else:
            assert data["workload"] in ("chirp", "hello")
            assert path.name.endswith(f"-{data['workload']}.json.gz")
            servers.add("uvicorn")
            if not threaded:
                servers.add("granian")
            assert data["duration_seconds"] == 120
            assert data["target_rps"] == 1000
            assert data["workers"] == data["connections"] == 4
        assert {r["server"] for r in data["samples"]} == servers
        assert len(data["samples"]) == 3 * len(servers)
        if data["workload"] == "mixed":
            assert data["streams"] == 32


def test_sse_rejects_skipped_events(monkeypatch: pytest.MonkeyPatch) -> None:
    response = Mock(status=200)
    response.getheader.return_value = "text/event-stream"
    response.readline.side_effect = BytesIO(b"data: 0\n\ndata: 2\n\n").readline
    client = Mock()
    client.getresponse.return_value = response
    monkeypatch.setattr("benchmarks.mixed.http.client.HTTPConnection", lambda *a, **kw: client)
    with pytest.raises(ValueError, match="out-of-order"):
        read_stream(9000, threading.Barrier(1))
    client.close.assert_called_once()


def test_public_forum_numbers_match_the_linux_samples() -> None:
    readme = (ROOT.parent / "README.md").read_text()
    site = ROOT.parent / "site/content"
    performance = (site / "docs/about/performance.md").read_text()
    for path in SNAPSHOT.glob("*-chirp.json.gz"):
        data = load_artifact(path)
        runtime = "3.14t" if data["python_gil_mode"] == "free-threaded" else "3.14"
        for row in summarize(data):
            assert row["errors"] == 0
            prefix = f"| {runtime} | {row['server']} |"
            assert (
                prefix + " {p99:.3f} ms | {p999:.3f} ms | {rss:.1f} MiB | {drops:,} |".format(**row)
            ) in readme
            assert (
                prefix
                + " {p50:.3f} | {p99:.3f} | {p999:.3f} | {rss:.1f} | {drops:,} |".format(**row)
            ) in performance
            if runtime == "3.14t" and row["server"] == "Pounce":
                home = (site / "_index.md").read_text()
                assert "{p99:.3f} ms".format(**row) in home
                assert "{rss:.1f} MiB".format(**row) in home


def test_public_local_numbers_match_the_rerun() -> None:
    page = (ROOT.parent / "site/content/docs/about/performance.md").read_text()
    readme = (ROOT.parent / "README.md").read_text()
    for case in ("chirp-32", "mixed"):
        artifact = SNAPSHOT / f"314t-{case}.json.gz"
        assert artifact.relative_to(ROOT.parent).as_posix() in page
        for row in summarize(load_artifact(artifact)):
            name = "Pounce sync" if row["server"] == "Pounce" else row["server"]
            if case == "chirp-32":
                values = "{rate:,.0f} | {min_rate:,.0f} to {max_rate:,.0f} | {rss:.1f}".format(
                    **row
                )
                if name == "Pounce sync":
                    assert "{rate:,.0f}".format(**row) in readme
                    assert "{rss:.1f} MiB".format(**row) in readme
            else:
                values = "{p99:.3f} | {first_median:.3f} | {first:.3f} | {gap:.3f} | {drops:,} | {errors:,}".format(
                    **row
                )
            assert f"| {name} | {values} |" in page


@pytest.mark.parametrize(
    ("key", "message"), [("first_ns", "one first event"), ("gaps_ns", "30 gaps")]
)
def test_report_rejects_partial_stream_sample(key: str, message: str) -> None:
    data = load_artifact(SNAPSHOT / "314t-mixed.json.gz")
    entry = data["raw_output"][0]
    raw = json.loads(entry["stdout"])
    raw[key].pop()
    entry["stdout"] = json.dumps(raw)
    with pytest.raises(ValueError, match=message):
        summarize(data)
