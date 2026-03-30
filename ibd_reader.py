"""
ibd_reader.py - InnoDB .ibd file reader.

InnoDB stores table data in fixed-size pages inside .ibd files.

=== InnoDB page format (overview) ==========================================

  Each page is DEFAULT_PAGE_SIZE (16 384 bytes) unless innodb_page_size
  was changed in my.cnf (uncommon in XAMPP).

  +-----------------------------------------------------+
  | FIL Header          (38 bytes)                      |
  |   [0-3]   checksum                                  |
  |   [4-7]   page number                               |
  |   [8-15]  prev / next page                          |
  |   [16-23] LSN                                       |
  |   [24-25] page type  <- KEY FIELD                    |
  |   [26-33] flush LSN                                 |
  |   [34-37] space ID                                  |
  +-----------------------------------------------------+
  | Page body (depends on page type)                    |
  |   INDEX pages -> B-tree node with user records       |
  |   BLOB pages  -> large object data                   |
  |   SYS / UNDO / etc. -> internal bookkeeping          |
  +-----------------------------------------------------+
  | FIL Trailer         (8 bytes)                       |
  +-----------------------------------------------------+

  Page types we care about for data recovery:
    0x45BF (17855) = FIL_PAGE_INDEX  - B-tree leaf/non-leaf nodes
    0x000A (10)    = FIL_PAGE_TYPE_ALLOCATED - sometimes contains data

=== Recovery approach =======================================================

  Full record parsing requires the table dictionary (stored in ibdata1 or
  the MySQL 8 data dictionary).  Without it we resort to a 'strings'-like
  extraction:

    1. Iterate every page in the file.
    2. For INDEX and BLOB pages, scan bytes after the page headers.
    3. Collect runs of printable ASCII (0x20-0x7E) that are long enough.
    4. Deduplicate and return.

  This reliably recovers VARCHAR / TEXT / CHAR fields and portions of
  BLOB content.  Numeric fields stored as raw integers are NOT directly
  readable this way, but numeric strings are.
"""

import os
import struct
from typing import Iterator, List, Tuple

from utils import logger, format_size

# -- Constants --------------------------------------------------------------

DEFAULT_PAGE_SIZE   = 16_384    # 16 KiB - default InnoDB page size
FIL_HEADER_SIZE     = 38        # Bytes in FIL (file) header
PAGE_TYPE_OFFSET    = 24        # Byte offset of page type within FIL header

# InnoDB page type constants (big-endian uint16)
PAGE_TYPE_INDEX     = 17_855    # 0x45BF - B-tree index page (user data)
PAGE_TYPE_ALLOCATED = 10        # 0x000A - freshly allocated page
PAGE_TYPE_BLOB      = 10        # Same value for BLOB; handled by context

# Page types that never contain user row data - skip them entirely
SKIP_PAGE_TYPES = frozenset({
    2,      # FIL_PAGE_UNDO_LOG
    3,      # FIL_PAGE_INODE
    5,      # FIL_PAGE_IBUF_BITMAP
    11,     # FIL_PAGE_TYPE_SYS (legacy)
    13,     # FIL_PAGE_TYPE_TRX_SYS
    14,     # FIL_PAGE_TYPE_FSP_HDR
    15,     # FIL_PAGE_TYPE_XDES
})

# String extraction settings
MIN_STRING_LEN  = 3     # Ignore strings shorter than this
MAX_STRING_LEN  = 512   # Cap extracted string length

# Offset within an INDEX page at which record data begins.
# Skips: FIL header (38) + INDEX header (36) + infimum record (13) + supremum (13)
INDEX_DATA_OFFSET = 100


# -- Public API -------------------------------------------------------------

def read_ibd_strings(ibd_path: str) -> List[str]:
    """
    Extract all meaningful printable strings from an InnoDB .ibd file.

    Iterates every page, extracts printable-character runs from the
    record data area, deduplicates, and returns the result.

    Args:
        ibd_path: Absolute path to the .ibd file.

    Returns:
        Ordered, deduplicated list of extracted strings.
    """
    if not os.path.isfile(ibd_path):
        logger.warning(f"  .ibd not found: {ibd_path}")
        return []

    file_size = os.path.getsize(ibd_path)
    logger.debug(f"  Reading .ibd: {ibd_path} ({format_size(file_size)})")

    all_strings: List[str] = []
    pages_scanned = 0

    for page_num, page_type, page_data in _iter_pages(ibd_path):
        if page_type in SKIP_PAGE_TYPES:
            continue

        strings = _extract_strings_from_page(page_data, page_type)
        all_strings.extend(strings)
        pages_scanned += 1

    logger.debug(
        f"  Scanned {pages_scanned} page(s), "
        f"{len(all_strings)} raw string(s) before dedup"
    )

    return _deduplicate(all_strings)


# -- Page iterator ----------------------------------------------------------

def _iter_pages(ibd_path: str) -> Iterator[Tuple[int, int, bytes]]:
    """
    Yield (page_number, page_type, page_bytes) for every page in the file.

    Automatically tries 16 KiB page size (standard XAMPP default).
    If the file is smaller than one page, it still yields the content as
    a single pseudo-page so string extraction can still run.
    """
    file_size = os.path.getsize(ibd_path)

    # If the file is smaller than one standard page, read it whole
    page_size = DEFAULT_PAGE_SIZE if file_size >= DEFAULT_PAGE_SIZE else file_size

    try:
        with open(ibd_path, "rb") as fh:
            page_num = 0
            while True:
                page_data = fh.read(page_size)
                if not page_data:
                    break

                # Read page type from FIL header (big-endian uint16 at offset 24)
                if len(page_data) > PAGE_TYPE_OFFSET + 2:
                    page_type = struct.unpack_from(">H", page_data, PAGE_TYPE_OFFSET)[0]
                else:
                    page_type = PAGE_TYPE_INDEX  # Treat undersized pages as data pages

                yield page_num, page_type, page_data
                page_num += 1

    except OSError as exc:
        logger.warning(f"  Error reading .ibd file '{ibd_path}': {exc}")


# -- String extractor -------------------------------------------------------

def _extract_strings_from_page(page_data: bytes, page_type: int) -> List[str]:
    """
    Extract printable ASCII strings from the data area of a page.

    For INDEX pages we start scanning after the page headers (offset 100).
    For other page types we scan from after the FIL header (offset 38).
    This avoids extracting metadata strings from the page structure itself.
    """
    if page_type == PAGE_TYPE_INDEX:
        scan_start = INDEX_DATA_OFFSET
    else:
        scan_start = FIL_HEADER_SIZE

    strings: List[str] = []
    run: List[str] = []

    for i in range(scan_start, len(page_data)):
        byte_val = page_data[i]

        if 0x20 <= byte_val <= 0x7E:
            # Printable ASCII character - extend current run
            run.append(chr(byte_val))
            if len(run) >= MAX_STRING_LEN:
                # Flush oversized run to avoid memory bloat
                candidate = "".join(run).strip()
                if len(candidate) >= MIN_STRING_LEN:
                    strings.append(candidate)
                run = []
        elif byte_val in (0x09, 0x0A, 0x0D) and run:
            # Tab / LF / CR within a run - keep it (multiline values)
            run.append(chr(byte_val))
        else:
            # Non-printable byte -> end of current run
            if len(run) >= MIN_STRING_LEN:
                candidate = "".join(run).strip()
                if len(candidate) >= MIN_STRING_LEN:
                    strings.append(candidate)
            run = []

    # Flush any remaining run at end of page
    if len(run) >= MIN_STRING_LEN:
        candidate = "".join(run).strip()
        if candidate:
            strings.append(candidate)

    return strings


def _deduplicate(strings: List[str]) -> List[str]:
    """Return a deduplicated list preserving first-occurrence order."""
    seen: set = set()
    result: List[str] = []
    for s in strings:
        if s and s not in seen:
            seen.add(s)
            result.append(s)
    return result
