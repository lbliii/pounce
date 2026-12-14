"""The configuration validated at preflight must be the one used at startup."""

import json
import sys
from unittest.mock import Mock

import pytest

from pounce import _cli, _output, _runtime
from pounce.config import ServerConfig


@pytest.fixture(autouse=True)
def local_server(monkeypatch):
    # Both entry points may insert the current directory into sys.path.
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry not in {"", "."}])
    monkeypatch.setattr(_cli, "import_app", Mock(return_value=Mock()))
    server = Mock()
    monkeypatch.setattr(_cli, "Server", server)
    return server


@pytest.mark.parametrize("transport", ["unix", "quic"])
def test_serve_and_check_merge_operator_overrides_identically(
    transport, tmp_path, monkeypatch, local_server
):
    source = tmp_path / "pounce.toml"
    source.write_text('workers = 7\nport = 8080\nmax_connections = 143\nlog_format = "text"\n')
    flags = {
        "app": "example:app",
        "config": str(source),
        "host": "127.0.0.1",
        "port": 0,
        "workers": 0,
        "worker_mode": "ASYNC",
        "cpu_affinity": True,
        "log_level": "warning",
        "log_format": "json",
        "root_path": "/catalog",
        "no_compression": True,
        "server_timing": True,
        "no_access_log": True,
        "ssl_certfile": "site.pem",
        "ssl_keyfile": "site.key",
        "no_http2": True,
        "http3": transport == "quic",
        "reload": True,
        "reload_include": "md, .html, ",
        "reload_dir": [" docs ", "", "pages"],
        "keep_alive_timeout": 2.0,
        "header_timeout": 3.0,
        "request_timeout": 4.0,
        "write_timeout": 5.0,
        "startup_timeout": 6.0,
        "shutdown_timeout": 7.0,
        "max_requests_per_connection": 100,
        "uds": str(tmp_path / "service.sock") if transport == "unix" else None,
        "health_check_path": "/ready",
        "debug": True,
        "trusted_hosts": " one.example, ,two.example ",
        "metrics": True,
        "signage": "minimal",
    }
    validate = Mock(wraps=_cli._check_merged_config_valid)
    port = Mock(return_value={"status": "success"})
    tls = Mock(return_value={"status": "success"})
    dependencies = Mock(return_value=[])
    report = Mock()
    monkeypatch.setattr(_cli, "_check_merged_config_valid", validate)
    monkeypatch.setattr(_cli, "_check_port_available", port)
    monkeypatch.setattr(_cli, "_check_tls_cert", tls)
    monkeypatch.setattr(_cli, "_check_deps_for_config", dependencies)
    monkeypatch.setattr(_output, "check_results", report)
    _cli.check(**flags)
    assert report.call_args.kwargs["all_passed"] is True
    assert report.call_args.kwargs["checks"][-1]["detail"] == "minimal"
    if transport == "unix":
        port.assert_not_called()
    else:
        port.assert_called_once_with("127.0.0.1", 0)
    tls.assert_called_once_with("site.pem", "site.key")
    dependencies.assert_called_once_with(http3=transport == "quic", ssl_certfile="site.pem")
    _cli.serve(**flags)
    local_server.return_value.run.assert_called_once_with()
    config = local_server.call_args.args[0]
    assert ServerConfig.from_mapping(validate.call_args.args[0]) == config
    assert (config.workers, config.port, config.max_connections) == (0, 0, 143)
    assert (config.worker_mode, config.log_format) == ("async", "json")
    assert (config.compression, config.access_log, config.http2_enabled) == (False, False, False)
    assert config.trusted_hosts == frozenset({"one.example", "two.example"})
    assert config.reload_include == (".md", ".html")
    assert config.reload_dirs == ("docs", "pages")
    assert (config.header_timeout, config.startup_timeout, config.shutdown_timeout) == (3, 6, 7)
    assert config.metrics_enabled
    assert config.cpu_affinity
    assert config.health_check_path == "/ready"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"http3": True, "uds": "service.sock"}, "--http3 cannot be used with --uds"),
        ({"ssl_certfile": "site.pem"}, "--ssl-certfile requires --ssl-keyfile"),
        ({"ssl_keyfile": "site.key"}, "--ssl-keyfile requires --ssl-certfile"),
    ],
)
def test_incompatible_flags_fail_before_startup(monkeypatch, overrides, message, local_server):
    error = Mock()
    monkeypatch.setattr(_output, "error", error)
    with pytest.raises(SystemExit) as exit_info:
        _cli.serve("example:app", **overrides)
    assert exit_info.value.code == 1
    assert message in error.call_args.args[0]
    local_server.assert_not_called()


def test_invalid_deadline_skips_dependent_preflight_checks(monkeypatch, tmp_path):
    source = tmp_path / "pounce.toml"
    source.write_text("startup_timeout = 0\n")
    report = Mock()
    port = Mock()
    monkeypatch.setattr(_output, "check_results", report)
    monkeypatch.setattr(_cli, "_check_port_available", port)
    with pytest.raises(SystemExit) as exit_info:
        _cli.check("example:app", config=str(source))
    assert exit_info.value.code == 1
    assert report.call_args.kwargs["all_passed"] is False
    errors = [c for c in report.call_args.kwargs["checks"] if c["status"] == "error"]
    assert len(errors) == 1
    assert "startup_timeout" in errors[0]["detail"]
    port.assert_not_called()


@pytest.mark.parametrize("command", ["check", "show"])
def test_bad_toml_key_names_the_offending_field(monkeypatch, tmp_path, command):
    source = tmp_path / "pounce.toml"
    source.write_text("invalid_field = 123\n")
    error = Mock()
    monkeypatch.setattr(_output, "error", error)
    invoke = _cli.check if command == "check" else _cli.config_show
    args = ("example:app",) if command == "check" else ()
    with pytest.raises(SystemExit) as exit_info:
        invoke(*args, config=str(source))
    assert exit_info.value.code == 1
    assert "invalid_field" in error.call_args.args[0]


def test_config_show_preserves_explicit_zero_and_redacts_paths(tmp_path, capsys):
    source = tmp_path / "pounce.toml"
    source.write_text('port = 8080\nworkers = 5\nuds = "private-service.sock"\n')
    _cli.config_show(
        config=str(source), host="internal.example", port=0, workers=0, output_format="JSON"
    )
    text = capsys.readouterr().out
    data = json.loads(text)
    assert (data["port"], data["workers"]) == (0, 0)
    assert data["host_set"] is True
    assert data["uds_set"] is True
    assert "internal.example" not in text
    assert "private-service.sock" not in text


@pytest.mark.parametrize(
    ("command", "allowed"),
    [(_cli.config_show, "toml, json"), (_cli.config_schema, "json, toml-template")],
)
def test_invalid_config_format_suggests_only_supported_values(
    command, allowed, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    error = Mock()
    monkeypatch.setattr(_output, "error", error)
    with pytest.raises(SystemExit) as exit_info:
        command(output_format="xml")
    assert exit_info.value.code == 1
    assert "xml" in error.call_args.args[0]
    assert allowed in error.call_args.kwargs["hint"]


def test_subinterpreter_runtime_requirement_and_sparse_transfer(monkeypatch):
    monkeypatch.setattr(_runtime, "has_subinterpreters", lambda: False)
    with pytest.raises(ValueError, match=r"concurrent\.interpreters"):
        ServerConfig(worker_mode="subinterpreter")
    config = ServerConfig.from_iic_dict({"workers": 2, "unknown_future_field": True})
    assert config.workers == 2
    assert config.trusted_hosts == ServerConfig().trusted_hosts
