"""
utils.py - Shared utilities for the MySQL Recovery Tool.

Provides:
  - Centralized logger setup (verbose vs normal mode)
  - SQL identifier sanitization
  - Common helper functions used across modules
"""

import logging
import re
import sys
from typing import Any


# -- Logger -----------------------------------------------------------------

# Module-level logger - all other modules import this instance
logger = logging.getLogger("mysql_recovery")


def setup_logger(verbose: bool = False) -> logging.Logger:
    """
    Configure the application logger.

    Args:
        verbose: If True, set DEBUG level; otherwise INFO.

    Returns:
        Configured Logger instance.
    """
    level = logging.DEBUG if verbose else logging.INFO
    logger.setLevel(level)

    # Avoid adding duplicate handlers if called more than once
    if logger.handlers:
        return logger

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    logger.addHandler(handler)

    return logger


# -- Helpers ----------------------------------------------------------------

def sanitize_identifier(name: str) -> str:
    """
    Convert an arbitrary string into a safe SQL identifier.

    Rules:
      - Replace non-alphanumeric/underscore characters with '_'
      - Prepend '_' if the first character is a digit
      - Return 'unknown' for empty results
    """
    sanitized = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    if sanitized and sanitized[0].isdigit():
        sanitized = "_" + sanitized
    return sanitized or "unknown"


def format_size(size_bytes: int) -> str:
    """Return a human-readable file size string (e.g. '1.4 MB')."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes //= 1024
    return f"{size_bytes:.1f} PB"


def is_valid_identifier(name: str) -> bool:
    """Return True if *name* looks like a valid SQL column/table name."""
    return bool(re.match(r"^[a-zA-Z_][a-zA-Z0-9_$]{0,63}$", name))
