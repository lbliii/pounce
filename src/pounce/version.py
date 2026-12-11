"""Baked package version used when distribution metadata is not installed.

``pounce.__version__`` prefers ``importlib.metadata``. Frozen bundles that omit
``bengal-pounce`` dist-info use this string instead of a dev placeholder.
It must match ``[project].version`` in ``pyproject.toml``.
"""

__version__ = "0.11.0"
