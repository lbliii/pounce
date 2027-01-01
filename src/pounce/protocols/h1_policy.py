"""Compatibility re-exports for HTTP/1.1 header-limit defaults.

Request-head parsing and framing policy live in ``h1_parse``. This module
keeps the historical names for callers that still import them.
"""

from pounce.protocols.h1_parse import (
    DEFAULT_MAX_HEADER_SIZE,
    DEFAULT_MAX_HEADERS,
    _enforce_header_block_size,
    _validate_parsed_headers,
)

__all__ = [
    "DEFAULT_MAX_HEADERS",
    "DEFAULT_MAX_HEADER_SIZE",
    "_enforce_header_block_size",
    "_validate_parsed_headers",
]
