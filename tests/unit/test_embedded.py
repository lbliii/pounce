"""Unit proof for the in-process embedded helper (issue #332)."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import tomllib
from importlib.machinery import SourceFileLoader
from importlib.metadata import entry_points
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from pounce.config import ServerConfig
from pounce.embedded import _format_http_url, _host_allowed
from pounce.server import Server

ROOT = Path(__file__).resolve().parents[2]


async def _app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """Unused ASGI callable for construction tests."""
    del scope, receive, send


def _pyproject_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    assert isinstance(version, str)
    return version


class TestExports:
    def test_embedded_api_is_exported(self) -> None:
        import pounce
        from pounce.embedded import EmbeddedServer
        from pounce.embedded import embedded as embedded_fn

        assert pounce.embedded is embedded_fn
        assert pounce.EmbeddedServer is EmbeddedServer
        assert "embedded" in pounce.__all__
        assert "EmbeddedServer" in pounce.__all__

    def test_existing_public_imports_still_work(self) -> None:
        from pounce import ServerConfig as ExportedConfig
        from pounce import run
        from pounce.accept_distributor import AcceptDistributor
        from pounce.sync_protocol import SyncApp
        from pounce.testing import TestServer

        assert callable(run)
        assert ExportedConfig.__name__ == "ServerConfig"
        assert Server.__name__ == "Server"
        assert TestServer.__name__ == "TestServer"
        assert AcceptDistributor.__name__ == "AcceptDistributor"
        assert SyncApp.__name__ == "SyncApp"
        from pounce.supervisor import Supervisor

        assert callable(Supervisor.graceful_reload)


class TestVersionFallback:
    def test_baked_version_matches_pyproject(self) -> None:
        import pounce
        from pounce._version import __version__ as baked

        expected = _pyproject_version()
        assert baked == expected
        assert pounce.__version__ == expected
        assert baked != "0.0.0-dev"

    def test_missing_metadata_uses_baked_version(self) -> None:
        script = textwrap.dedent(
            """
            import importlib.metadata
            import tomllib
            from importlib.metadata import PackageNotFoundError
            from pathlib import Path

            real_version = importlib.metadata.version

            def _missing(name: str) -> str:
                if name == "bengal-pounce":
                    raise PackageNotFoundError(name)
                return real_version(name)

            importlib.metadata.version = _missing
            import pounce

            expected = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
            if pounce.__version__ != expected:
                raise SystemExit(f"fallback {pounce.__version__!r} != {expected!r}")
            if pounce.__version__ == "0.0.0-dev":
                raise SystemExit("fallback is still the dev placeholder")
            print(pounce.__version__)
            """
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            check=False,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.strip() == _pyproject_version()


class TestPyInstallerHook:
    def test_entry_point_and_package_data_are_declared(self) -> None:
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        hooks = data["project"]["entry-points"]["pyinstaller40"]
        assert hooks["hook-dirs"] == "pounce._pyinstaller:get_hook_dirs"
        packaged = data["tool"]["setuptools"]["package-data"]["pounce"]
        assert "_pyinstaller/hook-pounce.py" in packaged

        found = [
            item
            for item in entry_points(group="pyinstaller40")
            if item.value == "pounce._pyinstaller:get_hook_dirs"
        ]
        assert found

    def test_hook_collects_templates_and_metadata(self) -> None:
        import sys as runtime

        from pounce._pyinstaller import get_hook_dirs

        hook_dir = Path(get_hook_dirs()[0])
        hook_path = hook_dir / "hook-pounce.py"
        assert hook_path.is_file()
        assert any((hook_dir.parent / "templates").glob("*.kida"))

        calls: list[str] = []

        def collect_data_files(package: str, **_kwargs: object) -> list[tuple[str, str]]:
            calls.append(package)
            return [("src/pounce/templates/banner.kida", "pounce/templates")]

        def copy_metadata(distribution: str) -> list[tuple[str, str]]:
            calls.append(distribution)
            return [("METADATA", "bengal_pounce.dist-info")]

        names = ("PyInstaller", "PyInstaller.utils", "PyInstaller.utils.hooks")
        saved = {name: runtime.modules.get(name) for name in names}
        pyi = ModuleType("PyInstaller")
        utils = ModuleType("PyInstaller.utils")
        hooks = ModuleType("PyInstaller.utils.hooks")
        hooks.collect_data_files = collect_data_files
        hooks.copy_metadata = copy_metadata
        pyi.utils = utils
        utils.hooks = hooks
        module_name = "_pounce_hook_pounce_test"
        try:
            runtime.modules["PyInstaller"] = pyi
            runtime.modules["PyInstaller.utils"] = utils
            runtime.modules["PyInstaller.utils.hooks"] = hooks
            loader = SourceFileLoader(module_name, str(hook_path))
            spec = spec_from_loader(module_name, loader)
            assert spec is not None
            module = module_from_spec(spec)
            runtime.modules[module_name] = module
            loader.exec_module(module)
        finally:
            runtime.modules.pop(module_name, None)
            for name, previous in saved.items():
                if previous is None:
                    runtime.modules.pop(name, None)
                else:
                    runtime.modules[name] = previous

        assert calls == ["pounce", "bengal-pounce"]
        assert module.datas == [
            ("src/pounce/templates/banner.kida", "pounce/templates"),
            ("METADATA", "bengal_pounce.dist-info"),
        ]


class TestDesktopLimits:
    def test_defaults_are_one_quiet_async_worker(self) -> None:
        from pounce import embedded

        server = embedded(_app)
        config = server._config
        assert config.host == "127.0.0.1"
        assert config.port == 0
        assert config.workers == 1
        assert config.worker_mode == "async"
        assert config.reload is False
        assert config.access_log is False
        assert config.log_level == "warning"
        assert config.log_format == "text"
        assert config.worker_startup_failure == "shutdown"
        assert config.http2_enabled is False
        assert config.http3_enabled is False

    def test_http2_and_auto_mode_can_be_selected(self) -> None:
        from pounce import embedded

        server = embedded(_app, http2_enabled=True, worker_mode="auto", log_level="error")
        assert server._config.http2_enabled is True
        assert server._config.worker_mode == "auto"
        assert server._config.log_level == "error"
        assert server._config.workers == 1

    def test_explicit_config_is_not_rewritten(self) -> None:
        from pounce import EmbeddedServer

        config = ServerConfig(
            host="127.0.0.1",
            port=0,
            workers=1,
            worker_mode="async",
            log_format="json",
        )
        server = EmbeddedServer(_app, config=config)
        assert server._config.log_format == "json"
        assert server._config.access_log is True

    def test_config_and_kwargs_together_are_rejected(self) -> None:
        from pounce import embedded

        config = ServerConfig(workers=1, worker_mode="async")
        with pytest.raises(TypeError, match="not both"):
            embedded(_app, config=config, port=9)

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"workers": 2}, "one async worker"),
            ({"worker_mode": "sync"}, "worker_mode='sync'"),
            ({"worker_mode": "subinterpreter"}, "subinterpreter"),
            ({"reload": True}, "does not reload"),
            (
                {
                    "http3_enabled": True,
                    "ssl_certfile": "cert.pem",
                    "ssl_keyfile": "key.pem",
                },
                "HTTP/3",
            ),
        ],
    )
    def test_desktop_limits_reject_other_server_shapes(
        self,
        kwargs: dict[str, Any],
        match: str,
    ) -> None:
        from pounce import embedded

        with pytest.raises(ValueError, match=match):
            embedded(_app, **kwargs)

    def test_allowed_hosts_and_shutdown_reason_are_validated(self) -> None:
        from pounce import embedded

        with pytest.raises(ValueError, match="allowed_hosts"):
            embedded(_app, allowed_hosts=[])
        with pytest.raises(ValueError, match="allowed_hosts"):
            embedded(_app, allowed_hosts=["  "])
        with pytest.raises(TypeError, match="allowed_hosts"):
            embedded(_app, allowed_hosts="app.local")
        with pytest.raises(ValueError, match="shutdown_reason"):
            embedded(_app, shutdown_reason="  ")

    def test_properties_before_start_say_not_started(self) -> None:
        from pounce import EmbeddedServer

        server = EmbeddedServer(_app)
        with pytest.raises(RuntimeError, match="not started"):
            _ = server.url
        with pytest.raises(RuntimeError, match="not started"):
            _ = server.port
        with pytest.raises(RuntimeError, match="not started"):
            _ = server.socket_path

    def test_server_run_defaults_keep_banners_and_signals(self) -> None:
        server = Server(ServerConfig(), _app)
        assert server._quiet is False
        assert server._install_signal_handlers is True
        assert server._drain_reason == "shutdown"


class TestHostMatching:
    def test_http_url_brackets_ipv6(self) -> None:
        assert _format_http_url("127.0.0.1", 9) == "http://127.0.0.1:9"
        assert _format_http_url("::1", 9) == "http://[::1]:9"

    def test_allowlist_matches_hostname_or_full_header(self) -> None:
        allowed = frozenset({"app.local", "[::1]"})
        assert _host_allowed("App.Local", allowed)
        assert _host_allowed("app.local:8080", allowed)
        assert _host_allowed("[::1]:443", allowed)
        assert not _host_allowed("evil.example", allowed)
        assert not _host_allowed("app.local.evil.example", allowed)
        assert not _host_allowed("notapp.local", allowed)
