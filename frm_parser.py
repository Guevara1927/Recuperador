"""
frm_parser.py - MySQL .frm file parser.

MySQL .frm (FoRM) files are a proprietary binary format used by MySQL 5.x
to store table structure (schema) metadata.

=== Binary layout summary (MySQL 5.5 - 5.7) ===============================

  Offset  Size  Content
  ------  ----  ---------------------------------------------------------
  0       1     Magic byte: 0xFE  (254) for table files
  1       1     Legacy storage engine type
  2       2     frm_file_ver  (MySQL version encoding)
  4-63    60    Various header fields (avg row length, charset, etc.)
  64+         Key information section (variable length)
              +- Key count at header offset 0x1C (28)
              +- Key info length at header offset 0x26 (38), uint16 LE
  IO_SIZE     Form info section - aligned to 4096-byte boundary
              +- +258  uint16 LE  -> number of columns (n_fields)
              +- +264  uint32 LE  -> total byte length of names block
              +- +288  n_fields x 17 bytes  -> packed column definitions
              |    Each 17-byte record:
              |      [0-1]  typelib/interval offset  (uint16 LE)
              |      [2]    unireg_check flag
              |      [3]    field_type  (MYSQL_TYPE_xxx enum byte)
              |      [4-7]  field_length               (uint32 LE)
              |      [8]    charset number (low byte)
              |      [9-10] null bit position
              |      [11-12] flags
              |      [13-14] pack_flag                 (uint16 LE)
              |      [15-16] comment length             (uint16 LE)
              +- after column defs: null-terminated column names

  Reference: mysql-5.7/sql/table.cc  open_binary_frm()
             mysql-5.7/sql/unireg.cc  pack_fields()

=== Recovery strategy ======================================================

  1. Validate magic byte (0xFE).
  2. Read n_fields from form_pos + 258.
  3. Parse 17-byte column records -> extract field_type + field_length.
  4. Read null-terminated names that follow the column records.
  5. If structured parsing yields 0 names -> fall back to heuristic
     string scanning of the file's second half.
  6. Caller receives a list of {'name': str, 'type': str} dicts,
     or None to signal "use generic fallback schema".
"""

import os
import re
import struct
from typing import Any, Dict, List, Optional

from utils import logger, is_valid_identifier

# -- Constants --------------------------------------------------------------

IO_SIZE = 4096          # Form info section is aligned to this boundary
FIELD_DEF_SIZE = 17     # Bytes per packed column definition record
MAX_COLUMNS = 500       # Sanity cap on column count
MAX_NAME_LEN = 64       # MySQL identifier max length

# MySQL internal type byte -> SQL type name
# Source: enum_field_types in mysql/mysql_com.h
MYSQL_TYPE_MAP: Dict[int, str] = {
    0:   "DECIMAL",
    1:   "TINYINT",
    2:   "SMALLINT",
    3:   "INT",
    4:   "FLOAT",
    5:   "DOUBLE",
    6:   "NULL",
    7:   "TIMESTAMP",
    8:   "BIGINT",
    9:   "MEDIUMINT",
    10:  "DATE",
    11:  "TIME",
    12:  "DATETIME",
    13:  "YEAR",
    14:  "DATE",       # NEWDATE (internal alias)
    15:  "VARCHAR",
    16:  "BIT",
    245: "JSON",
    246: "DECIMAL",    # NEWDECIMAL
    247: "ENUM",
    248: "SET",
    249: "TINYBLOB",
    250: "MEDIUMBLOB",
    251: "LONGBLOB",
    252: "BLOB",
    253: "VARCHAR",    # VAR_STRING
    254: "CHAR",       # STRING
    255: "GEOMETRY",
}


# -- Public API -------------------------------------------------------------

def parse_frm(frm_path: str) -> Optional[List[Dict[str, Any]]]:
    """
    Parse a .frm file and return a list of column definitions.

    Each element: {'name': <str>, 'type': <SQL type string>}

    Returns None if no usable schema can be extracted
    (caller should use get_fallback_schema() in that case).
    """
    try:
        with open(frm_path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        logger.warning(f"Cannot read .frm file '{frm_path}': {exc}")
        return None

    if len(data) < IO_SIZE:
        logger.debug(f"  .frm too small ({len(data)} B): {frm_path}")
        return None

    # -- Validate magic byte -----------------------------------------------
    if data[0] != 0xFE:
        logger.debug(f"  Not a table .frm (magic=0x{data[0]:02X}): {frm_path}")
        return None

    # -- Attempt 1: structured binary parsing -----------------------------
    columns = _parse_structured(data)
    if columns:
        logger.debug(f"  Structured parse: {len(columns)} column(s) - {frm_path}")
        return columns

    # -- Attempt 2: heuristic string scan ---------------------------------
    columns = _heuristic_scan(data)
    if columns:
        logger.debug(f"  Heuristic scan: {len(columns)} column name(s) - {frm_path}")
        return columns

    logger.warning(f"  Could not extract schema from: {frm_path}")
    return None


def get_fallback_schema(table_name: str) -> List[Dict[str, Any]]:
    """
    Return a minimal two-column schema when .frm parsing fails entirely.
    This guarantees we can still emit a CREATE TABLE + INSERT statements.
    """
    return [
        {"name": "id",   "type": "INT"},
        {"name": "data", "type": "TEXT"},
    ]


# -- Structured parser ------------------------------------------------------

def _parse_structured(data: bytes) -> Optional[List[Dict[str, Any]]]:
    """
    Parse column definitions using known binary offsets.

    Form info section starts at IO_SIZE (4096).
    Column count : uint16 LE at form_pos + 258
    Column defs  : 17 bytes x n_fields, starting at form_pos + 288
    Column names : null-terminated strings after the definitions block
    """
    form_pos = IO_SIZE

    if form_pos + 300 > len(data):
        return None

    # -- Read column count -------------------------------------------------
    n_fields = struct.unpack_from("<H", data, form_pos + 258)[0]
    if not (1 <= n_fields <= MAX_COLUMNS):
        return None

    # -- Parse column type records -----------------------------------------
    defs_start = form_pos + 288
    defs_end   = defs_start + n_fields * FIELD_DEF_SIZE

    if defs_end > len(data):
        return None

    field_types: List[tuple] = []
    for i in range(n_fields):
        offset = defs_start + i * FIELD_DEF_SIZE
        # Byte [3] = field_type enum value
        type_byte   = data[offset + 3]
        # Bytes [4-7] = field_length (uint32 LE)
        field_length = struct.unpack_from("<I", data, offset + 4)[0]
        field_types.append((type_byte, field_length))

    # -- Read null-terminated column names ---------------------------------
    names = _read_names_at(data, defs_end, n_fields)

    # If names are missing, try a few byte offsets (different MySQL sub-versions
    # may include small padding between defs and names blocks)
    if not names:
        for pad in (2, 4, 8, 16, 32):
            names = _read_names_at(data, defs_end + pad, n_fields)
            if names:
                break

    if not names:
        return None

    # -- Combine names + types ---------------------------------------------
    columns = []
    for i, name in enumerate(names):
        type_byte, field_length = field_types[i] if i < len(field_types) else (253, 255)
        sql_type = _build_sql_type(type_byte, field_length)
        columns.append({"name": name, "type": sql_type})

    return columns


def _read_names_at(data: bytes, start: int, expected: int) -> Optional[List[str]]:
    """
    Read up to `expected` null-terminated strings starting at `start`.

    Validates that each string looks like a SQL identifier.
    Returns None if fewer than half the expected names are valid.
    """
    if start >= len(data):
        return None

    names: List[str] = []
    pos = start

    while len(names) < expected and pos < len(data):
        null_pos = data.find(b"\x00", pos)

        # No null byte found, or the name would be longer than MySQL allows
        if null_pos == -1 or (null_pos - pos) > MAX_NAME_LEN:
            break

        raw = data[pos:null_pos]
        pos = null_pos + 1

        if len(raw) == 0:
            continue  # Empty slot - skip

        try:
            name = raw.decode("utf-8")
        except UnicodeDecodeError:
            name = raw.decode("latin-1", errors="replace")

        # Accept clean identifiers; strip surrounding whitespace
        cleaned = name.strip()
        if is_valid_identifier(cleaned):
            names.append(cleaned)
        else:
            # Non-identifier -> we're probably reading garbage; stop here
            break

    # Require at least 50 % success rate to trust the result
    if len(names) >= max(1, expected // 2):
        return names
    return None


# -- Heuristic scanner ------------------------------------------------------

def _heuristic_scan(data: bytes) -> Optional[List[Dict[str, Any]]]:
    """
    Last-resort: scan the file for sequences of identifier-like bytes.

    Strategy:
      - Search the second half of the file (where form info lives)
      - Find runs of ASCII identifier chars terminated by a null byte
      - Deduplicate and filter common false positives
    """
    search_start = IO_SIZE  # Form info lives here
    section = data[search_start:]

    # Regex: identifier chars followed by a null byte
    pattern = re.compile(rb"([a-zA-Z_][a-zA-Z0-9_$]{1,63})\x00")

    # Common false-positives that appear in file metadata, not column names
    BLACKLIST = {
        "InnoDB", "MySQL", "latin", "utf", "ascii", "binary",
        "charset", "collation", "index", "key",
    }

    found = []
    seen: set = set()

    for m in pattern.finditer(section):
        try:
            name = m.group(1).decode("ascii")
        except UnicodeDecodeError:
            continue

        if name in BLACKLIST or name in seen:
            continue
        if len(name) < 2:
            continue

        seen.add(name)
        found.append(name)

    if not found:
        return None

    # Return with generic TEXT type - we can't determine types via scan
    return [{"name": n, "type": "TEXT"} for n in found[:MAX_COLUMNS]]


# -- SQL type builder -------------------------------------------------------

def _build_sql_type(type_byte: int, field_length: int) -> str:
    """
    Convert MySQL's internal type byte + length into a SQL type string.

    Examples:
      (253, 100)  -> VARCHAR(100)
      (3,   11)   -> INT(11)
      (252, 0)    -> BLOB
    """
    base = MYSQL_TYPE_MAP.get(type_byte, "TEXT")

    if base in ("VARCHAR", "CHAR"):
        length = min(field_length, 65535) or 255
        # Very long VARCHAR becomes TEXT (avoids row-size limit warnings)
        if base == "VARCHAR" and length > 16_383:
            return "TEXT"
        return f"{base}({length})"

    if base in ("TINYINT", "SMALLINT", "MEDIUMINT", "INT", "BIGINT"):
        if 1 <= field_length <= 20:
            return f"{base}({field_length})"
        return base

    if base in ("FLOAT", "DOUBLE", "DECIMAL", "NUMERIC"):
        return base

    # BLOB / TEXT family and all others: return base type as-is
    return base
