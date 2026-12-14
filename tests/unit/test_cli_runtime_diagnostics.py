"""Operator-visible failures must remain actionable when optional tools are absent."""

import errno
import ssl
import subprocess
import sys
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import milo.version_check
import pytest

from pounce import _cli, _output
from pounce._errors import LifespanError, PounceError, TLSError


@pytest.mark.parametrize(
    ("failure", "hint"),
    [
        (AttributeError("module has no attribute app"), "attribute name"),
        (TypeError("app is not callable"), "module:factory()"),
        (PermissionError(errno.EACCES, "denied"), "port > 1024"),
        (OSError("could not resolve address"), "--host"),
        (OSError("network unavailable"), None),
        (TLSError("certificate not found"), "--ssl-certfile"),
        (TLSError("permission denied"), "file permissions"),
        (TLSError("invalid certificate"), "PEM"),
        (LifespanError("startup failed"), "initialization"),
        (PounceError("custom problem"), None),
        (LifespanError("custom problem", hint="retry later"), "retry later"),
    ],
)
def test_serve_reports_typed_errors_and_recovery_hint(monkeypatch, failure, hint):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(_cli, "_serve_impl", Mock(side_effect=failure))
    error = Mock()
    monkeypatch.setattr(_output, "error", error)
    with pytest.raises(SystemExit) as exit_info:
        _cli.serve("example:app")
    assert exit_info.value.code == 1
    assert error.call_args.args == (str(failure),)
    kwargs = error.call_args.kwargs
    if hint is None:
        assert kwargs["hint"] is None
    else:
        assert hint in kwargs["hint"]
    if isinstance(failure, PounceError):
        assert kwargs["code"] == failure.code
        assert kwargs["docs_url"] == failure.doc


def test_serve_distinguishes_interrupt_from_unexpected_failure(monkeypatch):
    failure = RuntimeError("unhandled worker failure")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(_cli, "_serve_impl", Mock(side_effect=[KeyboardInterrupt(), failure]))
    traceback = Mock()
    monkeypatch.setattr(_output, "branded_traceback", traceback)
    _cli.serve("example:app")
    traceback.assert_not_called()
    with pytest.raises(SystemExit) as exit_info:
        _cli.serve("example:app")
    assert exit_info.value.code == 1
    traceback.assert_called_once_with(failure)


@pytest.mark.parametrize(
    ("responses", "expected"),
    [
        (["17\n18\n", "python\n"], "17 (python)"),
        (["17\n", ""], "17 (unknown)"),
        ([""], None),
        ([FileNotFoundError()], None),
        (["17", subprocess.TimeoutExpired("ps", 2)], None),
    ],
)
def test_bind_failure_survives_missing_or_slow_diagnostic_tools(monkeypatch, responses, expected):
    sock = Mock()
    sock.bind.side_effect = OSError(errno.EADDRINUSE, "bind 127.0.0.1:8181")
    monkeypatch.setattr("socket.socket", Mock(return_value=sock))
    run = Mock(
        side_effect=[
            SimpleNamespace(stdout=response) if isinstance(response, str) else response
            for response in responses
        ]
    )
    monkeypatch.setattr(subprocess, "run", run)
    result = _cli._check_port_available("127.0.0.1", 8181)
    assert result["status"] == "error"
    assert "--port" in result["hint"]
    assert "127.0.0.1:8181" in result["detail"]
    assert run.call_args_list[0].args[0] == ["lsof", "-i", ":8181", "-sTCP:LISTEN", "-t"]
    assert all(c.kwargs["timeout"] == 2 for c in run.call_args_list)
    if expected:
        assert expected in result["detail"]
    else:
        assert "PID using port" not in result["detail"]


@pytest.mark.parametrize("readable", [True, False])
def test_certificate_preflight_passes_both_paths_and_reports_permission_failure(
    monkeypatch, tmp_path, readable
):
    cert = tmp_path / "service.pem"
    cert.touch()
    context = Mock()
    if not readable:
        context.load_cert_chain.side_effect = PermissionError("permission denied")
    monkeypatch.setattr(ssl, "SSLContext", Mock(return_value=context))
    result = _cli._check_tls_cert(str(cert), "service.key")
    context.load_cert_chain.assert_called_once_with(certfile=str(cert), keyfile="service.key")
    if readable:
        assert result["status"] == "success"
        assert result["detail"] == str(cert)
    else:
        assert result["status"] == "error"
        assert "permissions" in result["hint"]


@pytest.mark.parametrize("name", ["serve", "check", "config", "bench"])
def test_template_failure_keeps_command_help_usable(monkeypatch, capsys, name):
    monkeypatch.setattr(_output, "_get_env", Mock(side_effect=RuntimeError("missing template")))
    if name == "config":
        render = partial(_cli.cli._format_group_help, _cli.config_group, "pounce config")
    else:
        render = partial(_cli.cli._format_command_help, _cli.cli.commands[name], f"pounce {name}")
    with pytest.warns(UserWarning, match="Falling back to plain text"):
        render()
    output = capsys.readouterr().out
    assert output.startswith(f"pounce {name}")
    if name == "config":
        assert "schema" in output
        assert "show" in output
    else:
        assert "--workers" in output
        assert "--format" in output
    assert ("toml-template" in output) == (name in {"serve", "check"})


@pytest.mark.parametrize("offline", [False, True])
def test_version_notice_never_blocks_tty_command(monkeypatch, offline):
    monkeypatch.setattr(sys, "stderr", Mock(isatty=Mock(return_value=True)))
    check = Mock(return_value=SimpleNamespace(update_available=True, current="1", latest="2"))
    if offline:
        check.side_effect = OSError("offline")
    monkeypatch.setattr(milo.version_check, "check_version", check)
    run = Mock()
    monkeypatch.setattr(_cli.cli, "run", run)
    render = Mock(return_value="update available")
    write = Mock()
    monkeypatch.setattr(_output, "_render", render)
    monkeypatch.setattr(_output, "_write", write)
    _cli.main(["info"])
    run.assert_called_once_with(["info"])
    if offline:
        write.assert_not_called()
    else:
        render.assert_called_once_with("version_notice.kida", current="1", latest="2")
        write.assert_called_once_with("update available")
