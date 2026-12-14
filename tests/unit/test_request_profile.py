"""Sampling must stay worker-local and report fresh timing windows."""

import pytest

from pounce._profile import ProfileCollector, RequestProfile


def test_disabled_by_default(monkeypatch, capsys):
    monkeypatch.delenv("POUNCE_PROFILE", raising=False)
    collector = ProfileCollector()
    for _ in range(100):
        assert not collector.should_sample()
        collector.record(RequestProfile())
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(("setting", "interval"), [("invalid", 50), ("0", 1), ("-1", 1), ("3", 3)])
def test_sampling_interval_is_independent_per_worker(monkeypatch, setting, interval):
    monkeypatch.setenv("POUNCE_PROFILE", "Yes")
    monkeypatch.setenv("POUNCE_PROFILE_INTERVAL", setting)
    first = ProfileCollector(worker_id=1)
    second = ProfileCollector(worker_id=2)
    for collector in (first, second, first):
        assert [collector.should_sample() for _ in range(interval)] == [False] * (interval - 1) + [
            True
        ]


def test_worker_summaries_do_not_mix_windows(monkeypatch, capsys):
    monkeypatch.setenv("POUNCE_PROFILE", "1")
    worker = ProfileCollector(worker_id=7)
    other = ProfileCollector(worker_id=8)
    for value in range(4):
        worker.record(RequestProfile(value, 2, 3, 2 * value))
        other.record(RequestProfile(100, 100, 100, 100))
    assert capsys.readouterr().err == ""

    worker.record(RequestProfile(4, 2, 3, 8))
    line = capsys.readouterr().err
    assert "worker=7 n=5" in line
    assert "read_avg=2.00ms read_p99=3.96ms" in line
    assert "parse_avg=2.00ms app_avg=3.00ms" in line
    assert "drain_avg=4.00ms drain_p99=7.92ms" in line

    for _ in range(5):
        worker.record(RequestProfile())
    line = capsys.readouterr().err
    assert line.count("worker=7") == 1
    assert "read_avg=0.00ms read_p99=0.00ms" in line
    assert "worker=8" not in line
