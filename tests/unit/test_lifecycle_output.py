"""Operators need the active worker model and the outcome of failed replacements."""

import pytest
from milo import Action

from pounce import DisplayConfig, ServerConfig, _output, _state


@pytest.mark.parametrize("signage", ["full", "minimal"])
def test_startup_identifies_serving_mode_without_disclosing_key_paths(monkeypatch, capsys, signage):
    monkeypatch.setattr(_output, "_is_pretty", lambda: True)
    config = ServerConfig(
        workers=2,
        ssl_certfile="public.pem",
        ssl_keyfile="private.key",
        http3_enabled=True,
        reload=True,
        compression=False,
        server_timing=True,
        health_check_path="/ready",
        display=DisplayConfig(name="Example", version="4", signage=signage),
    )
    _state._render_action(
        Action(
            _state.BANNER,
            payload={
                "config": config,
                "mode_label": "thread",
                "worker_model": "thread (async)",
                "effective_workers": 2,
                "gil_status": "nogil",
            },
        )
    )
    banner = capsys.readouterr().err
    for detail in ("Example", "v4", "https://127.0.0.1:8000", "thread (async)", "nogil"):
        assert detail in banner
    assert "private.key" not in banner
    for detail in ("QUIC/UDP", "Server-Timing", "/ready", "Compression is disabled"):
        assert (detail in banner) == (signage == "full")


@pytest.mark.parametrize(
    ("event", "payload", "expected"),
    [
        (_state.RELOAD_FAILED, {"error": "startup failed"}, "serving previous version"),
        (_state.RELOAD_COMPLETE, {"workers": 2, "generation": 7}, "2 worker(s) · gen 7"),
        (_state.WORKER_CRASHED, {"worker_id": 3, "restart_count": 2}, "restart #2"),
        (_state.WORKER_MAX_RESTARTS, {"worker_id": 3, "max_restarts": 4}, "not restarting"),
        (_state.SHUTDOWN_START, {"connections": 9}, "draining 9 connection(s)"),
        (_state.SHUTDOWN_TIMEOUT, {"timeout": 4}, "(4s) — forcing close"),
    ],
)
def test_terminal_reports_recovery_outcome(monkeypatch, capsys, event, payload, expected):
    monkeypatch.setattr(_output, "_is_pretty", lambda: True)
    _state._render_action(Action(event, payload=payload))
    assert expected in capsys.readouterr().err
