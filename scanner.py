"""
scanner.py - MySQL data directory scanner.

Walks a MySQL data directory (e.g., C:\\xampp\\mysql\\data) and builds an
in-memory model of every user database and its tables.

Layout assumed:
  <data_dir>/
    <db_name>/          <- one sub-directory per database
      <table>.frm       <- table structure (MySQL 5.x legacy format)
      <table>.ibd       <- InnoDB per-table tablespace
      ...

System databases (mysql, performance_schema, phpmyadmin,
information_schema, sys, test) are automatically skipped.
"""

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from utils import logger

# -- Constants --------------------------------------------------------------

# Databases that belong to MySQL itself - never recover these
SYSTEM_DATABASES: frozenset = frozenset(
    {"mysql", "performance_schema", "phpmyadmin", "information_schema", "sys", "test"}
)


# -- Data classes -----------------------------------------------------------

@dataclass
class TableInfo:
    """Represents a single table and the files associated with it."""

    name: str                       # Table name (without extension)
    database: str                   # Parent database name
    frm_path: Optional[str] = None  # Absolute path to .frm file (or None)
    ibd_path: Optional[str] = None  # Absolute path to .ibd file (or None)

    @property
    def has_frm(self) -> bool:
        return self.frm_path is not None and os.path.isfile(self.frm_path)

    @property
    def has_ibd(self) -> bool:
        return self.ibd_path is not None and os.path.isfile(self.ibd_path)

    @property
    def ibd_size(self) -> int:
        """Return .ibd file size in bytes, or 0 if unavailable."""
        return os.path.getsize(self.ibd_path) if self.has_ibd else 0


@dataclass
class DatabaseInfo:
    """Represents a single MySQL database and all its detected tables."""

    name: str
    path: str
    tables: List[TableInfo] = field(default_factory=list)

    @property
    def table_count(self) -> int:
        return len(self.tables)


# -- Public API -------------------------------------------------------------

def scan_data_directory(
    data_path: str,
    db_filter: Optional[str] = None,
) -> List[DatabaseInfo]:
    """
    Scan a MySQL data directory and return info for all user databases.

    Args:
        data_path:  Absolute path to the MySQL data directory.
        db_filter:  If set, only this database name is processed.

    Returns:
        Sorted list of DatabaseInfo objects (non-empty databases only).
    """
    if not os.path.isdir(data_path):
        logger.error(f"Data directory not found: {data_path}")
        return []

    logger.info(f"Scanning: {data_path}")
    databases: List[DatabaseInfo] = []

    try:
        entries = sorted(os.listdir(data_path))
    except PermissionError as exc:
        logger.error(f"Cannot list directory (permission denied): {exc}")
        return []

    for entry in entries:
        entry_path = os.path.join(data_path, entry)

        # We only care about sub-directories - each one is a database
        if not os.path.isdir(entry_path):
            continue

        # Skip MySQL system databases
        if entry.lower() in SYSTEM_DATABASES:
            logger.debug(f"  Skipping system database: {entry}")
            continue

        # Apply optional database filter
        if db_filter and entry.lower() != db_filter.lower():
            continue

        db_info = _scan_single_database(entry, entry_path)

        if db_info.table_count == 0:
            logger.debug(f"  Database '{entry}': no tables found - skipping")
            continue

        databases.append(db_info)
        logger.info(f"  Database '{entry}': {db_info.table_count} table(s)")

    if not databases:
        logger.warning("No recoverable user databases found.")
    else:
        total = sum(d.table_count for d in databases)
        logger.info(f"Scan complete - {len(databases)} database(s), {total} table(s)")

    return databases


# -- Internal helpers -------------------------------------------------------

def _scan_single_database(db_name: str, db_path: str) -> DatabaseInfo:
    """
    Scan one database directory and detect tables from .frm / .ibd files.

    A table is registered whenever at least one of .frm or .ibd exists.
    """
    db_info = DatabaseInfo(name=db_name, path=db_path)
    frm_files: Dict[str, str] = {}  # table_name -> absolute path
    ibd_files: Dict[str, str] = {}

    try:
        filenames = os.listdir(db_path)
    except PermissionError as exc:
        logger.warning(f"  Cannot read '{db_name}': {exc}")
        return db_info

    for filename in filenames:
        filepath = os.path.join(db_path, filename)
        if not os.path.isfile(filepath):
            continue

        base, ext = os.path.splitext(filename)
        ext = ext.lower()

        if ext == ".frm":
            frm_files[base] = filepath
        elif ext == ".ibd":
            ibd_files[base] = filepath

    # Union of names from both sources
    all_table_names = sorted(set(frm_files) | set(ibd_files))

    for table_name in all_table_names:
        table = TableInfo(
            name=table_name,
            database=db_name,
            frm_path=frm_files.get(table_name),
            ibd_path=ibd_files.get(table_name),
        )
        db_info.tables.append(table)
        logger.debug(
            f"    Table '{table_name}': "
            f"frm={'ok' if table.has_frm else 'x'}  "
            f"ibd={'ok' if table.has_ibd else 'x'}"
        )

    return db_info
