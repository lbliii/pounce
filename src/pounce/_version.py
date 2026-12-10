"""Version used when distribution metadata is not installed.

Release installs prefer ``importlib.metadata``. Frozen bundles that omit
``bengal-pounce`` dist-info use this string instead of a dev placeholder.
It must match ``[project].version`` in ``pyproject.toml``.
"""

__version__ = "0.9.3"
