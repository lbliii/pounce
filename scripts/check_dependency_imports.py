"""Reject private imports of sibling first-party packages.

Adapted from chirp's dependency-import gate. This repo may import its own
private modules; those are the internal-import ratchet's job. Private modules
or names of other first-party packages (bengal, chirp_ui, kida, milo, patitas,
pounce, rosettes) fail. The deprecated ``kida.environment.exceptions`` shim
fails too. Existing sites are listed in ``scripts/dependency_import_baseline.json``.
A new site fails. A site that disappears fails until the baseline drops it.
"""

# ruff: noqa: T201 - this CI command reports actionable results on stdout/stderr

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import Counter
from importlib.util import resolve_name
from pathlib import Path
from typing import NoReturn

FIRST_PARTY_PACKAGES = frozenset(
    {"bengal", "chirp_ui", "kida", "milo", "patitas", "pounce", "rosettes"}
)
DEFAULT_SOURCE = Path("src/pounce")
DEFAULT_BASELINE = Path("scripts/dependency_import_baseline.json")
SCHEMA = 1


def _literal_string_argument(call: ast.Call, position: int, name: str) -> str | None:
    value = (
        call.args[position]
        if len(call.args) > position
        else next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
    )
    return value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None


def _literal_module_name(call: ast.Call) -> str | None:
    """Recognize direct importlib.import_module calls with literal arguments."""
    match call.func:
        case ast.Attribute(value=ast.Name(id="importlib"), attr="import_module"):
            name = _literal_string_argument(call, 0, "name")
            if name is None or not name.startswith("."):
                return name
            if package := _literal_string_argument(call, 1, "package"):
                try:
                    return resolve_name(name, package)
                except ImportError:
                    return None
    return None


def _imports(tree: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=names):
                found.extend((name.lineno, name.name) for name in names)
            case ast.ImportFrom(module=str() as module, level=0, names=names):
                found.extend((name.lineno, f"{module}.{name.name}") for name in names)
            case ast.Call() if (module := _literal_module_name(node)) is not None:
                found.append((node.lineno, module))
    return found


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _dependency_import_error(name: str, local_package: str) -> str | None:
    package, *parts = name.split(".")
    if package == local_package:
        return None
    if package in FIRST_PARTY_PACKAGES and any(_is_private(part) for part in parts):
        return (
            f"private dependency import {name!r}. "
            "Use a documented public import or request a public API from the dependency."
        )
    if name == "kida.environment.exceptions" or name.startswith("kida.environment.exceptions."):
        return f"deprecated dependency import {name!r}. Use 'kida.exceptions' instead."
    return None


def _display(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _repo_root(source: Path) -> Path:
    if source.parent.name == "src":
        return source.parent.parent
    return source


def _raise_walk_error(error: OSError) -> NoReturn:
    raise error


def scan(
    source: Path, local_package: str
) -> tuple[Counter[tuple[str, str]], dict[tuple[str, str], int]]:
    root = _repo_root(source)
    counts: Counter[tuple[str, str]] = Counter()
    lines: dict[tuple[str, str], int] = {}
    paths = sorted(
        folder / name
        for folder, _, names in source.walk(on_error=_raise_walk_error)
        for name in names
        if name.endswith(".py")
    )
    for path in paths:
        tree = ast.parse(path.read_bytes(), filename=path.as_posix())
        display = _display(path, root)
        for line, name in _imports(tree):
            if _dependency_import_error(name, local_package) is None:
                continue
            key = (display, name)
            counts[key] += 1
            lines.setdefault(key, line)
    return counts, lines


def _load_baseline(path: Path) -> Counter[tuple[str, str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"{path.as_posix()}: could not read baseline: {error}") from error
    if payload.get("schema") != SCHEMA or not isinstance(payload.get("findings"), list):
        raise ValueError(f"{path.as_posix()}: expected schema {SCHEMA} and a findings list.")
    counts: Counter[tuple[str, str]] = Counter()
    for row in payload["findings"]:
        if not isinstance(row, dict):
            raise ValueError(f"{path.as_posix()}: each finding must be an object.")
        file = row.get("path")
        symbol = row.get("symbol")
        count = row.get("count")
        if (
            not isinstance(file, str)
            or not isinstance(symbol, str)
            or not isinstance(count, int)
            or isinstance(count, bool)
        ):
            raise ValueError(f"{path.as_posix()}: findings need path, symbol, and integer count.")
        if count < 1:
            raise ValueError(f"{path.as_posix()}: {file} {symbol}: count must be positive.")
        key = (file, symbol)
        if key in counts:
            raise ValueError(f"{path.as_posix()}: duplicate finding {file} {symbol}.")
        counts[key] = count
    return counts


def _write_baseline(path: Path, counts: Counter[tuple[str, str]]) -> None:
    payload = {
        "schema": SCHEMA,
        "findings": [
            {"path": file, "symbol": symbol, "count": counts[(file, symbol)]}
            for file, symbol in sorted(counts)
        ],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def compare(
    found: Counter[tuple[str, str]],
    allowed: Counter[tuple[str, str]],
    lines: dict[tuple[str, str], int],
    local_package: str,
) -> list[str]:
    errors: list[str] = []
    for key in sorted(set(found) | set(allowed)):
        file, symbol = key
        actual = found[key]
        expected = allowed[key]
        if actual > expected:
            where = f"{file}:{lines.get(key, 1)}"
            detail = _dependency_import_error(symbol, local_package) or ""
            kind = "deprecated" if detail.startswith("deprecated") else "private"
            errors.append(
                f"{where}: new {kind} dependency import {symbol!r} "
                f"({actual}, baseline allows {expected}). "
                "Update scripts/dependency_import_baseline.json only for a site "
                "that already shipped."
            )
        elif actual < expected:
            errors.append(
                f"{file}: baselined dependency import {symbol!r} is gone "
                f"(baseline {expected}, found {actual}). "
                "Remove it from scripts/dependency_import_baseline.json."
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    source: Path = args.source
    baseline: Path = args.baseline
    local_package = args.package or source.name
    if not source.is_dir():
        print(f"{source.as_posix()}: source directory missing or not a directory.", file=sys.stderr)
        return 2
    try:
        if not any(source.rglob("*.py")):
            print(f"{source.as_posix()}: no Python source files found.", file=sys.stderr)
            return 2
        found, lines = scan(source, local_package)
    except OSError as error:
        print(f"{source.as_posix()}: could not list Python sources: {error}", file=sys.stderr)
        return 2
    except SyntaxError as error:
        print(
            f"{error.filename}:{error.lineno}: could not parse Python source: {error.msg}",
            file=sys.stderr,
        )
        return 2
    if args.write:
        _write_baseline(baseline, found)
        print(f"Wrote {len(found)} private dependency imports to {baseline.as_posix()}.")
        return 0
    try:
        allowed = _load_baseline(baseline)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    errors = compare(found, allowed, lines, local_package)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Checked {sum(found.values())} baselined private dependency imports.")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument(
        "--package",
        help="Local package to ignore. Defaults to the source directory name.",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Replace the baseline with the imports found in --source.",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
