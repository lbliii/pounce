"""PyInstaller hook provider for frozen pounce bundles.

PyInstaller discovers this package through the ``pyinstaller40`` entry point.
``hook-pounce.py`` is loaded by path and is not an importable module.
"""

from pathlib import Path


def get_hook_dirs() -> list[str]:
    """Return directories PyInstaller should scan for hook scripts."""
    return [str(Path(__file__).resolve().parent)]
