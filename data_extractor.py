"""
data_extractor.py - Intelligent data classifier and INSERT-row builder.

Takes the raw strings produced by ibd_reader and applies regex-based
pattern matching to:

  1. Classify each string (email, date, phone, URL, number, name, text)
  2. Filter out binary artifacts that are clearly not user data
  3. Group strings into minimal row structures for sql_writer

=== Heuristics used ========================================================

  Pattern priority (first match wins):
    DATETIME  ->  YYYY-MM-DD HH:MM:SS  or ISO-8601
    DATE      ->  YYYY-MM-DD  /  DD-MM-YYYY
    EMAIL     ->  standard RFC-ish email pattern
    URL       ->  http:// or https:// prefix
    PHONE     ->  North-American 10-digit patterns
    NUMBER    ->  pure digit sequence (likely IDs / counts)
    NAME      ->  Title Case word(s), 2-50 characters
    TEXT      ->  anything with ≥ 2 consecutive letters  (generic)
    discard   ->  otherwise (special chars only, too short, etc.)

  Each accepted string becomes its own INSERT row with a single value
  column.  This conservative grouping avoids accidentally merging values
  from different records.

=== Limitations ============================================================

  - No attempt is made to reconstruct multi-column rows because doing so
    requires the original record layout, which is only available in the
    InnoDB data dictionary (ibdata1).
  - Numeric columns stored as raw integers (not ASCII) are not recovered.
  - BLOB / binary columns are excluded entirely.
"""

import re
from typing import Any, Dict, List, Optional

from ibd_reader import read_ibd_strings
from utils import logger

# -- Compiled patterns ------------------------------------------------------

_DATETIME = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\b"
)
_DATE = re.compile(
    r"\b(?:\d{4}[-/]\d{2}[-/]\d{2}|\d{2}[-/]\d{2}[-/]\d{4})\b"
)
_EMAIL = re.compile(
    r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b"
)
_URL = re.compile(r"\bhttps?://[^\s<>\"']{3,}\b")
_PHONE = re.compile(
    r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"
)
_NUMBER = re.compile(r"^\d{1,20}$")
_NAME = re.compile(r"^[A-Z][a-z]{1,30}(?:\s[A-Z][a-z]{1,30}){0,3}$")
_HAS_ALPHA = re.compile(r"[a-zA-Z]{2,}")

# Strings matching these patterns are discarded as binary metadata noise
_NOISE_PATTERNS = [
    re.compile(r"^[^a-zA-Z0-9]+$"),        # all punctuation / symbols
    re.compile(r"^.{1}$"),                  # single character
    re.compile(r"^[A-Z]{10,}$"),            # long ALL-CAPS (likely binary header)
    re.compile(r"\\x[0-9a-fA-F]{2}"),       # escaped hex literals
]


# -- Public API -------------------------------------------------------------

def extract_data_from_ibd(
    ibd_path: str,
    max_rows: int = 2000,
) -> List[Dict[str, Any]]:
    """
    Extract row-like data records from an InnoDB .ibd file.

    Pipeline:
      raw binary -> printable strings (ibd_reader)
               -> classified strings (this module)
               -> row dicts for sql_writer

    Args:
        ibd_path: Path to .ibd file.
        max_rows: Cap on returned rows (prevents enormous dumps).

    Returns:
        List of row dicts: [{'values': [<str>], 'type': <str>}, ...]
    """
    logger.debug(f"  Extracting data: {ibd_path}")

    raw_strings = read_ibd_strings(ibd_path)
    if not raw_strings:
        return []

    rows = []
    for s in raw_strings:
        if len(rows) >= max_rows:
            break

        classified = _classify(s)
        if classified:
            rows.append(classified)

    logger.debug(f"  -> {len(rows)} row(s) after classification")
    return rows


# -- Classifier -------------------------------------------------------------

def _classify(s: str) -> Optional[Dict[str, Any]]:
    """
    Classify a string value and return a row dict, or None to discard.

    Row dict format:
      {
        'values': [<the string value>],
        'type':   <'datetime'|'date'|'email'|'url'|'phone'|'number'|'name'|'text'>
      }
    """
    s = s.strip()
    if len(s) < 2:
        return None

    # Discard binary noise patterns
    for noise in _NOISE_PATTERNS:
        if noise.search(s):
            return None

    # -- Determine type (first match wins) ------------------------------
    if _DATETIME.search(s):
        return {"values": [s], "type": "datetime"}

    if _DATE.search(s):
        return {"values": [s], "type": "date"}

    if _EMAIL.search(s):
        return {"values": [s], "type": "email"}

    if _URL.search(s):
        return {"values": [s], "type": "url"}

    if _PHONE.search(s):
        return {"values": [s], "type": "phone"}

    if _NUMBER.match(s):
        # Only include numbers that are plausible DB values (≥ 1 digit, ≤ 20)
        return {"values": [s], "type": "number"}

    if _NAME.match(s) and len(s) <= 50:
        return {"values": [s], "type": "name"}

    # Generic text: include if it contains at least two consecutive letters
    if _HAS_ALPHA.search(s) and len(s) <= 512:
        return {"values": [s], "type": "text"}

    return None  # Discard everything else
