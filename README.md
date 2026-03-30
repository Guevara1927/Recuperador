# MySQL Recovery Tool — XAMPP Edition

A Python CLI tool that scans a MySQL data directory and reconstructs
user databases into a portable `.sql` dump file.

It works with **raw files only** — no running MySQL server required.

---

## How It Works

```
C:\xampp\mysql\data\
├── myapp\
│   ├── users.frm     ← parsed for column schema
│   ├── users.ibd     ← scanned for raw string data
│   ├── orders.frm
│   └── orders.ibd
└── blog\
    ├── posts.frm
    └── posts.ibd
```

The tool processes each database folder in three passes:

| Pass | Source | Result |
|------|--------|--------|
| 1 | Directory scan | List of databases & tables |
| 2 | `.frm` binary parse | `CREATE TABLE` statements |
| 3 | `.ibd` string scan | `INSERT INTO` statements (opt-in) |

### Schema Recovery (`.frm` parsing)

MySQL 5.x stores column metadata in binary `.frm` files.
The parser reads:
- Column count from the *form info* section (offset `IO_SIZE + 258`)
- 17-byte column definition records (type byte + length)
- Null-terminated column names block that follows the records

If structured parsing fails it falls back to a heuristic regex scan
of the file's second half, which finds identifier-like strings.
If all else fails, a two-column fallback schema `(id INT, data TEXT)` is used.

### Data Recovery (`.ibd` reading)

InnoDB `.ibd` files are divided into 16 KB pages.
The tool:
1. Iterates every page, skipping internal bookkeeping pages.
2. Extracts printable ASCII runs (≥ 3 chars) from the record data area.
3. Classifies each string: `datetime`, `date`, `email`, `url`, `phone`,
   `number`, `name`, or generic `text`.
4. Emits one `INSERT` row per recovered value.

---

## Limitations

| Limitation | Reason |
|-----------|--------|
| Numeric columns may be missing | Raw integers aren't ASCII-printable |
| Row boundaries not preserved | Requires InnoDB data dictionary |
| Schema may be approximate | `.frm` format varies across MySQL sub-versions |
| Multi-column rows not reconstructed | Column layout stored in ibdata1 only |
| MySQL 8+ not supported | MySQL 8 uses a new binary dictionary format |

**This tool is a best-effort recovery aid — not a full backup replacement.**

---

## Requirements

- Python 3.7+
- No third-party libraries needed (uses `os`, `re`, `struct`, `argparse`)

---

## Installation

```bash
# Clone or copy the project folder, then:
cd mysql_recovery
python main.py --help
```

---

## Usage

### Schema-only recovery (safe, fast)

```bash
python main.py --input "C:\xampp\mysql\data" --output backup.sql
```

### With data recovery

```bash
python main.py --input "C:\xampp\mysql\data" --output backup.sql --recover-data
```

### Single database

```bash
python main.py --input "C:\xampp\mysql\data" --output myapp.sql --db myapp --recover-data
```

### Verbose output

```bash
python main.py --input "C:\xampp\mysql\data" --output backup.sql --recover-data --verbose
```

### All options

```
--input  / -i   DIR     MySQL data directory (required)
--output / -o   FILE    Destination .sql file (required)
--db            NAME    Recover only this database
--recover-data          Enable .ibd string extraction
--verbose / -v          Show debug messages
--force                 (no-op; errors are always non-fatal)
```

---

## Example Output

```sql
-- ===========================================================
-- MySQL Recovery Tool — generated dump
-- WARNING: Best-effort recovery. Data may be incomplete.
-- ===========================================================

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

-- -----------------------------------------------------------
-- Database: myapp
-- -----------------------------------------------------------

CREATE DATABASE IF NOT EXISTS `myapp`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE `myapp`;

-- Table: users
DROP TABLE IF EXISTS `users`;
CREATE TABLE `users` (
  `id` INT(11),
  `username` VARCHAR(100),
  `email` VARCHAR(255),
  `created_at` DATETIME
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 3 row(s) recovered from users.ibd
INSERT INTO `users` VALUES (NULL, 'juan@example.com');
INSERT INTO `users` VALUES (NULL, 'admin@localhost');
INSERT INTO `users` VALUES (NULL, '2024-01-15 08:30:00');
```

---

## Project Structure

```
.
├── main.py           CLI entry point (argparse)
├── scanner.py        Directory scanner — detects DBs and tables
├── frm_parser.py     Binary .frm parser — extracts column schema
├── ibd_reader.py     InnoDB page reader — extracts raw strings
├── data_extractor.py Pattern classifier — turns strings into rows
├── sql_writer.py     SQL generator — assembles the final dump
├── utils.py          Shared logger + helpers
└── README.md         This file
```

---

## After Recovery

1. Review the generated `.sql` file in a text editor.
2. Fix or remove any obviously wrong `CREATE TABLE` statements.
3. Import into a fresh MySQL instance:

```bash
mysql -u root -p < backup.sql
```

4. Verify table contents with `SELECT * FROM table LIMIT 10`.
