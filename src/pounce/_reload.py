"""
File watcher for development mode (``--reload``).

Polls the application's source directory for changes and signals the
supervisor to restart workers when modifications are detected.

Uses stdlib ``os.scandir`` + polling. Ignores ``__pycache__``, ``.git``,
``node_modules``, and common virtual environment directories.

"""

import contextlib
import logging
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Final

logger = logging.getLogger("pounce.reload")

# Directories to always exclude from watching
_EXCLUDE_DIRS: Final[frozenset[str]] = frozenset(
    {
        "__pycache__",
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        ".env",
        "env",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "dist",
        "build",
        ".eggs",
    }
)

# File extensions to watch by default.
#
# Covers Python sources/config plus the common content/asset authoring files
# (Markdown, HTML, CSS, JS, SVG) so that the flagship static-site dev-server
# use case (e.g. Bengal) reloads when editing content, templates, or styles
# under a watched directory — without needing ``--reload-include``. The watcher
# only runs when ``--reload`` is active, so pure-API users are unaffected.
_WATCH_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        # Python sources / config
        ".py",
        ".pyi",
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".cfg",
        ".ini",
        # Content / asset authoring (static-site dev server)
        ".md",
        ".html",
        ".css",
        ".js",
        ".svg",
    }
)


def _should_watch(path: Path, extensions: frozenset[str] = _WATCH_EXTENSIONS) -> bool:
    """Check if a path should be watched for changes."""
    # Skip excluded directories
    for part in path.parts:
        if part in _EXCLUDE_DIRS:
            return False
    # Only watch specific extensions
    return path.suffix in extensions


def _snapshot(
    directories: list[Path],
    extensions: frozenset[str] = _WATCH_EXTENSIONS,
) -> dict[str, float]:
    """Take a snapshot of file modification times.

    Returns:
        Dict mapping file path strings to their mtime.

    """
    snapshot: dict[str, float] = {}
    # Prune before descending. Keep the stack local to this scan and close
    # each iterator before opening a child, even in a deeply nested tree.
    pending = [str(root) for root in directories if _EXCLUDE_DIRS.isdisjoint(root.parts)]
    while pending:
        # A directory can vanish during a save.
        with contextlib.suppress(OSError), os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.name in _EXCLUDE_DIRS:
                    continue
                with contextlib.suppress(OSError):  # Broken link or concurrent rename.
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif Path(entry.name).suffix in extensions:
                        info = entry.stat()
                        if stat.S_ISREG(info.st_mode):
                            key = entry.path.removeprefix(os.curdir + os.sep)
                            snapshot[key] = info.st_mtime
    return snapshot


def detect_changes(
    directories: list[Path],
    previous: dict[str, float],
    extensions: frozenset[str] = _WATCH_EXTENSIONS,
) -> tuple[set[str], dict[str, float]]:
    """Compare current state against a previous snapshot.

    Args:
        directories: Directories to scan.
        previous: Previous snapshot from ``_snapshot()``.
        extensions: File extensions to watch.

    Returns:
        Tuple of (changed_files, new_snapshot).

    """
    current = _snapshot(directories, extensions)
    changed: set[str] = set()

    # Check for new or modified files
    for path, mtime in current.items():
        if path not in previous or previous[path] != mtime:
            changed.add(path)

    # Check for deleted files
    for path in previous:
        if path not in current:
            changed.add(path)

    return changed, current


def watch_for_changes(
    directories: list[Path],
    callback: Callable[[], None],
    *,
    interval: float = 1.0,
    stop_event: threading.Event | None = None,
    extra_extensions: tuple[str, ...] = (),
) -> None:
    """Poll directories for changes and call callback on detection.

    This is a blocking function designed to run in a thread. It polls
    at the given interval and calls ``callback()`` whenever changes
    are detected.

    Args:
        directories: Directories to watch.
        callback: Called (with no args) when changes are detected.
        interval: Polling interval in seconds (default: 1.0).
        stop_event: Optional threading.Event to stop the watcher.
        extra_extensions: Additional file extensions to watch beyond
            the built-in set. The built-in set already covers Python,
            config, and the common static-site authoring files
            (``.md``, ``.html``, ``.css``, ``.js``, ``.svg``); use this
            for anything further (e.g. ``(".rst", ".scss")``).

    """
    if stop_event is None:
        stop_event = threading.Event()

    extensions = (
        _WATCH_EXTENSIONS | frozenset(extra_extensions) if extra_extensions else _WATCH_EXTENSIONS
    )

    logger.info(
        "Watching %d directories for changes (interval: %.1fs, extensions: %d)",
        len(directories),
        interval,
        len(extensions),
    )

    snapshot = _snapshot(directories, extensions)

    while not stop_event.is_set():
        # Use stop_event.wait() instead of time.sleep() for instant
        # response to stop signals — no 1s worst-case shutdown delay.
        if stop_event.wait(timeout=interval):
            break

        changed, snapshot = detect_changes(directories, snapshot, extensions)
        if changed:
            from pounce._state import RELOAD_DETECTED, dispatch

            dispatch(RELOAD_DETECTED, files=sorted(changed))
            callback()

    logger.info("File watcher stopped")
