"""
main.py - CLI entry point for the MySQL Recovery Tool.

Designed for XAMPP environments (MySQL 5.x data directories).
Reads raw .frm / .ibd files and reconstructs a portable .sql dump.

Usage examples
--------------
  # Basic schema-only recovery (no data extraction)
  python main.py --input "C:\\xampp\\mysql\\data" --output backup.sql

  # With best-effort data recovery from .ibd files
  python main.py --input "C:\\xampp\\mysql\\data" --output backup.sql --recover-data

  # Recover only one database, with verbose logging
  python main.py --input "C:\\xampp\\mysql\\data" --output myapp.sql \\
                 --db myapp --recover-data --verbose

  # On Linux / macOS XAMPP
  python main.py --input /opt/lampp/var/mysql --output backup.sql --recover-data
"""

import argparse
import os
import sys

from scanner import scan_data_directory
from sql_writer import generate_sql_dump
from utils import logger, setup_logger


# -- CLI definition ---------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mysql_recovery",
        description=(
            "MySQL Recovery Tool\n"
            "Reconstruct databases from raw .frm / .ibd files.\n"
            "Best-effort recovery - output may be incomplete."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "--input", "-i",
        required=True,
        metavar="DIR",
        help="MySQL data directory (e.g. C:\\\\xampp\\\\mysql\\\\data)",
    )
    parser.add_argument(
        "--output", "-o",
        required=True,
        metavar="FILE",
        help="Destination .sql file (e.g. backup.sql)",
    )
    parser.add_argument(
        "--db",
        metavar="NAME",
        default=None,
        help="Recover only this database (optional; default: all user databases)",
    )
    parser.add_argument(
        "--recover-data",
        action="store_true",
        default=False,
        help="Enable best-effort data extraction from .ibd files",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        default=False,
        help="Show detailed debug output",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Continue on errors (default behaviour; flag kept for compatibility)",
    )

    return parser


# -- Main -------------------------------------------------------------------

def main() -> int:
    """Entry point.  Returns an OS exit code (0 = success, 1 = failure)."""
    args = _build_parser().parse_args()

    # -- Logger ------------------------------------------------------------
    setup_logger(verbose=args.verbose)

    _banner()
    logger.info(f"Input directory : {os.path.abspath(args.input)}")
    logger.info(f"Output file     : {os.path.abspath(args.output)}")
    if args.db:
        logger.info(f"Database filter : {args.db}")
    logger.info(f"Recover data    : {'yes' if args.recover_data else 'no (schema only)'}")
    logger.info("-" * 58)

    # -- Validate input ----------------------------------------------------
    if not os.path.isdir(args.input):
        logger.error(f"Input directory not found: {args.input}")
        return 1

    # Warn if output already exists (we will overwrite it)
    if os.path.exists(args.output):
        logger.warning(f"Output file already exists and will be overwritten: {args.output}")

    # -- Step 1: Scan data directory ---------------------------------------
    databases = scan_data_directory(args.input, db_filter=args.db)

    if not databases:
        logger.error("No recoverable user databases found.  Nothing to do.")
        return 1

    # -- Step 2: Generate SQL dump -----------------------------------------
    success = generate_sql_dump(
        databases=databases,
        output_path=args.output,
        recover_data=args.recover_data,
        force=args.force,
    )

    if not success:
        logger.error("Failed to write SQL dump.")
        return 1

    # -- Summary -----------------------------------------------------------
    total_tables = sum(db.table_count for db in databases)
    output_kb = os.path.getsize(args.output) / 1024

    logger.info("-" * 58)
    logger.info("Recovery complete!")
    logger.info(f"  Databases recovered : {len(databases)}")
    logger.info(f"  Tables recovered    : {total_tables}")
    logger.info(f"  Output file         : {args.output}  ({output_kb:.1f} KB)")
    logger.info("-" * 58)
    logger.info("REMINDER: This is a best-effort recovery.")
    logger.info("Always verify the output before importing into production.")

    return 0


def _banner() -> None:
    logger.info("=" * 58)
    logger.info("  MySQL Recovery Tool - XAMPP Edition")
    logger.info("  Reconstructs .sql from .frm / .ibd files")
    logger.info("=" * 58)


# -- Entry point ------------------------------------------------------------

if __name__ == "__main__":
    sys.exit(main())
