"""Exercise both marketplace layouts, opt-in, retry, and the native probe."""

import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins/pounce-verify"
HOOK = PLUGIN / "hooks/verify.py"
PROBE = PLUGIN / "hooks/probe.py"
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def invoke_hook(project, *, retry=False, search=None):
    event = {"hook_event_name": "Stop", "cwd": str(project), "stop_hook_active": retry}
    return subprocess.run(
        [sys.executable, "-I", "-B", str(HOOK), "--hook"],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        timeout=20,
        env={
            **os.environ,
            "PATH": search if search is not None else str(Path(sys.executable).parent),
        },
        check=False,
    )


def test_marketplace_layouts():
    plugin = json.loads((PLUGIN / "plugin.json").read_text())
    claude = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    codex_market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    claude_market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    assert plugin["name"] == claude["name"] == "pounce-verify"
    assert plugin["version"] == claude["version"]
    assert (ROOT / claude_market["plugins"][0]["source"]).resolve() == PLUGIN
    assert (ROOT / codex_market["plugins"][0]["source"]["path"]).resolve() == PLUGIN
    hook_config = PLUGIN / plugin["extensions"]["com.openai"]["hooks"]
    command = json.loads(hook_config.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert command == 'python3 -I -B "${CLAUDE_PLUGIN_ROOT}/hooks/verify.py" --hook'


def test_no_opt_in_or_parent_worktree_is_quiet(tmp_path):
    (tmp_path / ".pounce-verify.json").write_text("bad config")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / ".git").write_text("gitdir: /unused\n")
    result = invoke_hook(nested, search="")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_rejects_config_paths_and_bounds_automatic_retry(tmp_path):
    (tmp_path / ".pounce-verify.json").write_text('{"profile":"free-threaded","app":"project:app"}')
    result = invoke_hook(tmp_path)
    assert result.returncode == 2
    assert "profile" in result.stderr
    retry = invoke_hook(tmp_path, retry=True)
    assert retry.returncode == 0
    assert "still did not pass" in json.loads(retry.stdout)["systemMessage"]


def test_missing_python_is_reported_on_manual_run(tmp_path):
    (tmp_path / ".pounce-verify.json").write_text('{"profile":"free-threaded"}')
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(HOOK), "--root", str(tmp_path)],
        text=True,
        capture_output=True,
        timeout=20,
        env={**os.environ, "PATH": "."},
        check=False,
    )
    assert result.returncode == 1
    assert "No Python found" in result.stderr


def test_root_config_uses_installed_python_not_workspace(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".pounce-verify.json").write_text('{"profile":"free-threaded"}')
    (tmp_path / "pounce.py").write_text('raise AssertionError("workspace source imported")\n')
    folder = tmp_path / "nested"
    folder.mkdir()
    result = invoke_hook(folder)
    if FREE_THREADED:
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    else:
        assert result.returncode == 2
        assert "needs a free-threaded Python" in result.stderr
    assert "workspace source imported" not in result.stderr


@pytest.mark.skipif(not FREE_THREADED, reason="Requires Python 3.14t")
def test_explicitly_enabled_gil_is_rejected():
    result = subprocess.run(
        [sys.executable, "-I", "-X", "gil=1", str(PROBE)],
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 1
    assert "GIL is enabled before importing Pounce" in result.stderr


@pytest.mark.skipif(not FREE_THREADED, reason="Requires Python 3.14t")
def test_bundled_loopback_http_smoke(tmp_path):
    (tmp_path / ".pounce-verify.json").write_text('{"profile":"free-threaded","http_smoke":true}')
    result = invoke_hook(tmp_path)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
