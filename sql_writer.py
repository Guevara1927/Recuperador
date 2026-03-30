"""
sql_writer.py - SQL output generator.

Assembles recovered schema + data into a single, valid .sql dump file
that is importable by MySQL, MariaDB, and compatible tools.

Output structure per database:
  -- comment header
  CREATE DATABASE IF NOT EXISTS `db_name` ...;
  USE `db_name`;

  -- per table:
  DROP TABLE IF EXISTS `table_name`;
  CREATE TABLE `table_name` ( ... );

  -- if --recover-data was passed:
  INSERT INTO `table_name` VALUES (...);
  ...
"""

import os
from typing import Any, Dict, IO, List

from data_extractor import extract_data_from_ibd
from frm_parser import get_fallback_schema, parse_frm
from scanner import DatabaseInfo, TableInfo
from utils import logger

# -- File header / footer ---------------------------------------------------

_HEADER = """\
-- ===========================================================
-- MySQL Recovery Tool - generated dump
-- WARNING: Best-effort recovery. Data may be incomplete.
-- ===========================================================

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;
SET SQL_MODE = 'NO_AUTO_VALUE_ON_ZERO';

"""

_FOOTER = """\

SET FOREIGN_KEY_CHECKS = 1;
-- End of recovered dump
"""


# -- Public API -------------------------------------------------------------

def generate_sql_dump(
    databases: List[DatabaseInfo],
    output_path: str,
    recover_data: bool = False,
    force: bool = False,
) -> bool:
    """
    Write a complete .sql dump for all recovered databases.

    Args:
        databases:    Databases detected by scanner.scan_data_directory().
        output_path:  Destination .sql file path.
        recover_data: If True, attempt row extraction from .ibd files.
        force:        Ignored (errors are always non-fatal by design).

    Returns:
        True on success, False if the output file could not be written.
    """
    try:
        with open(output_path, "w", encoding="utf-8", errors="replace") as fh:
            fh.write(_HEADER)

            for db in databases:
                _write_database(fh, db, recover_data)

            fh.write(_FOOTER)

        size_kb = os.path.getsize(output_path) / 1024
        logger.info(f"Output written -> {output_path}  ({size_kb:.1f} KB)")
        return True

    except OSError as exc:
        logger.error(f"Cannot write output file '{output_path}': {exc}")
        return False


# -- Database writer --------------------------------------------------------

def _write_database(fh: IO, db: DatabaseInfo, recover_data: bool) -> None:
    """Emit CREATE DATABASE / USE and then every table for *db*."""
    db_esc = _esc_id(db.name)

    logger.info(f"  Writing database: {db.name}")

    fh.write(f"-- -----------------------------------------------------------\n")
    fh.write(f"-- Database: {db.name}\n")
    fh.write(f"-- -----------------------------------------------------------\n\n")
    fh.write(f"CREATE DATABASE IF NOT EXISTS {db_esc}\n")
    fh.write(f"  DEFAULT CHARACTER SET utf8mb4\n")
    fh.write(f"  DEFAULT COLLATE utf8mb4_unicode_ci;\n\n")
    fh.write(f"USE {db_esc};\n\n")

    tables_ok = 0
    rows_total = 0

    for table in db.tables:
        rows = _write_table(fh, table, recover_data)
        tables_ok += 1
        rows_total += rows

    logger.info(
        f"    {tables_ok} table(s) written, "
        f"{rows_total} INSERT row(s) generated"
    )


# -- Table writer -----------------------------------------------------------

def _write_table(fh: IO, table: TableInfo, recover_data: bool) -> int:
    """
    Emit DROP TABLE, CREATE TABLE and (optionally) INSERT rows.

    Returns the number of INSERT rows written.
    """
    logger.debug(f"      Table: {table.name}")
    fh.write(f"-- Table: {table.name}\n")

    # -- Schema ------------------------------------------------------------
    columns = _resolve_schema(table)
    _write_create_table(fh, table.name, columns)

    # -- Data --------------------------------------------------------------
    rows_written = 0

    if recover_data:
        if table.has_ibd:
            rows_written = _write_inserts(fh, table, columns)
        else:
            fh.write(
                f"-- No .ibd file for '{table.name}' - data recovery skipped.\n"
            )

    fh.write("\n")
    return rows_written


def _resolve_schema(table: TableInfo) -> List[Dict[str, Any]]:
    """
    Determine the column list for a table.

    Priority:
      1. Parse .frm if available.
      2. Use get_fallback_schema() if .frm is missing or unparseable.
    """
    if table.has_frm:
        columns = parse_frm(table.frm_path)
        if columns:
            return columns
        logger.warning(
            f"      .frm parse failed for '{table.name}' - using fallback schema"
        )

    return get_fallback_schema(table.name)


def _write_create_table(
    fh: IO, table_name: str, columns: List[Dict[str, Any]]
) -> None:
    """Write DROP TABLE IF EXISTS + CREATE TABLE statement."""
    esc = _esc_id(table_name)

    fh.write(f"DROP TABLE IF EXISTS {esc};\n")
    fh.write(f"CREATE TABLE {esc} (\n")

    col_lines = [
        f"  {_esc_id(col['name'])} {col.get('type', 'TEXT')}"
        for col in columns
    ]
    fh.write(",\n".join(col_lines))
    fh.write(f"\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n\n")


def _write_inserts(
    fh: IO, table: TableInfo, columns: List[Dict[str, Any]]
) -> int:
    """
    Extract data from *table*.ibd and write INSERT statements.

    Each recovered string becomes one INSERT row.  When the table has a
    single column the value is inserted directly; for multi-column fallback
    schemas the value goes into the 'data' column and id is NULL.

    Returns the number of rows written.
    """
    try:
        rows = extract_data_from_ibd(table.ibd_path)
    except Exception as exc:
        logger.warning(f"      Data extraction error for '{table.name}': {exc}")
        fh.write(f"-- Data extraction failed: {exc}\n")
        return 0

    if not rows:
        fh.write(f"-- No recoverable data found in {table.name}.ibd\n")
        return 0

    esc_table = _esc_id(table.name)
    fh.write(f"-- {len(rows)} row(s) recovered from {table.name}.ibd\n")

    n_cols = len(columns)
    written = 0

    for row in rows:
        values = row.get("values", [])
        if not values:
            continue

        raw_val = values[0]  # Currently always one value per row

        if n_cols == 1:
            # Single-column table (from .frm) - insert the value directly
            sql_vals = _esc_val(raw_val)
        elif n_cols == 2 and columns[0]["name"] == "id":
            # Fallback schema: (id INT, data TEXT) - put value in data
            sql_vals = f"NULL, {_esc_val(raw_val)}"
        else:
            # Generic multi-column: fill first column, NULL the rest
            parts = [_esc_val(raw_val)] + ["NULL"] * (n_cols - 1)
            sql_vals = ", ".join(parts)

        fh.write(f"INSERT INTO {esc_table} VALUES ({sql_vals});\n")
        written += 1

    return written


# -- SQL escaping helpers ---------------------------------------------------

def _esc_id(name: str) -> str:
    """Wrap *name* in backticks, escaping any embedded backticks."""
    return "`" + name.replace("`", "``") + "`"


def _esc_val(value: Any) -> str:
    """
    Return a properly quoted SQL string literal.

    Escapes:
      \\  ->  \\\\
      '   ->  \\'
      NUL ->  (removed)
      CR  ->  \\r
      LF  ->  \\n
    """
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)

    s = str(value)
    s = s.replace("\\", "\\\\")
    s = s.replace("'", "\\'")
    s = s.replace("\x00", "")
    s = s.replace("\r", "\\r")
    s = s.replace("\n", "\\n")
    return f"'{s}'"
