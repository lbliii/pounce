"""Sibling-package private imports are frozen, and new ones fail."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_dependency_imports.py"


def _run(checkout: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=checkout,
        capture_output=True,
        check=False,
        text=True,
    )


def _source(tmp_path: Path, text: str) -> None:
    source = tmp_path / "src" / "pounce"
    source.mkdir(parents=True)
    (source / "mod.py").write_text(text, encoding="utf-8")


def _baseline(tmp_path: Path, findings: list[dict[str, object]]) -> Path:
    path = tmp_path / "baseline.json"
    path.write_text(
        json.dumps({"schema": 1, "findings": findings}, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def test_production_tree_matches_the_baseline() -> None:
    result = _run(ROOT)
    assert result.returncode == 0, result.stderr
    assert "baselined private dependency imports" in result.stdout


def test_own_private_import_is_not_a_boundary(tmp_path: Path) -> None:
    _source(tmp_path, "from pounce._errors import ParseError\n")
    baseline = _baseline(tmp_path, [])

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 0, result.stderr
    assert "Checked 0 baselined" in result.stdout


def test_public_sibling_import_is_allowed(tmp_path: Path) -> None:
    _source(tmp_path, "from milo.state import Store\nfrom kida import FileSystemLoader\n")
    baseline = _baseline(tmp_path, [])

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 0, result.stderr


def test_new_private_sibling_import_fails(tmp_path: Path) -> None:
    _source(tmp_path, "from kida._internal import secret\n")
    baseline = _baseline(tmp_path, [])

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 1
    assert (
        "src/pounce/mod.py:1: new private dependency import 'kida._internal.secret' "
        "(1, baseline allows 0)."
    ) in result.stderr


def test_import_module_literal_is_checked(tmp_path: Path) -> None:
    _source(tmp_path, 'import importlib\nimportlib.import_module("kida._private")\n')
    baseline = _baseline(tmp_path, [])

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 1
    assert "kida._private" in result.stderr


def test_deprecated_kida_exceptions_shim_fails(tmp_path: Path) -> None:
    _source(tmp_path, "from kida.environment.exceptions import TemplateError\n")
    baseline = _baseline(tmp_path, [])

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 1
    assert "new deprecated dependency import 'kida.environment.exceptions.TemplateError'" in (
        result.stderr
    )


def test_removed_dependency_import_must_leave_the_baseline(tmp_path: Path) -> None:
    _source(tmp_path, "from milo.state import Store\n")
    baseline = _baseline(
        tmp_path,
        [{"path": "src/pounce/mod.py", "symbol": "kida._internal.secret", "count": 1}],
    )

    result = _run(tmp_path, "--baseline", str(baseline))
    assert result.returncode == 1
    assert "baselined dependency import 'kida._internal.secret' is gone" in result.stderr


def test_missing_source_is_a_check_error(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.returncode == 2
    assert "src/pounce: source directory missing" in result.stderr
