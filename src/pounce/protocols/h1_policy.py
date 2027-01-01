"""Compatibility re-exports for HTTP/1.1 header-limit defaults.

Request-head parsing and framing policy live in ``h1_parse``. This module
keeps the historical default names for callers that still import them.
"""

from pounce.protocols.h1_parse import DEFAULT_MAX_HEADER_SIZE, DEFAULT_MAX_HEADERS

__all__ = ["DEFAULT_MAX_HEADERS", "DEFAULT_MAX_HEADER_SIZE"]
