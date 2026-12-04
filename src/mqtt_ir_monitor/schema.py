"""Schema version table and the version 2 migration (IRremote 4.7.1 step marks)."""

import glob
import json
import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from mqtt_ir_monitor.protocols import PROTOCOLS_441, PROTOCOLS_471, has_two_meanings

logger = logging.getLogger(__name__)

CURRENT_VERSION = 2
VERSION_1_NOTE = "baseline: devices, notifications, scripts (main 907ef23)"
VERSION_2_NOTE = "irremote 4.7.1 table, board version, step marks"

# One migration at a time in this process (two threads on one database).
_MIGRATE_LOCK = threading.Lock()


class StartupError(Exception):
    """The program must not start (schema too new, backup or migration failed)."""


@dataclass
class MigrationResult:
    applied: bool
    backup_path: str | None
    report_rows: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;", (name,)
    ).fetchone()
    return row is not None


def _max_version(conn: sqlite3.Connection) -> int:
    if not _has_table(conn, "schema_version"):
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version;").fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _has_data(conn: sqlite3.Connection) -> bool:
    for table in ("scripts", "notifications"):
        if _has_table(conn, table) and conn.execute(f"SELECT 1 FROM {table} LIMIT 1;").fetchone():
            return True
    return False


def _find_reusable_backup(db_path: str) -> str | None:
    """Return a backup made by an earlier failed start (newer than the database)."""
    try:
        db_mtime = os.stat(db_path).st_mtime_ns
    except OSError:
        return None
    candidates = [
        p for p in glob.glob(glob.escape(db_path) + ".bak-*") if os.stat(p).st_mtime_ns > db_mtime
    ]
    return max(candidates, key=lambda p: os.stat(p).st_mtime_ns) if candidates else None


def _backup(conn: sqlite3.Connection, path: str) -> None:
    """Write a copy of the database (WAL pages included)."""
    if os.path.exists(path):
        raise FileExistsError("the file exists")
    conn.execute("VACUUM INTO ?;", (path,))


def _insert_report_row(
    conn: sqlite3.Connection,
    script_name: str,
    step_index: int,
    step: dict,
    created_at: str,
) -> None:
    prot = int(step["prot"])
    conn.execute(
        """
        INSERT INTO prot_check_report
            (script_name, step_index, prot, addr, cmd, name_441, name_471, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """,
        (
            script_name,
            step_index,
            prot,
            step.get("addr"),
            step.get("cmd"),
            PROTOCOLS_441.get(prot),
            PROTOCOLS_471.get(prot),
            created_at,
        ),
    )


def _apply_version_2(conn: sqlite3.Connection, now_iso: str, backup_path: str | None) -> int:
    """Run the version 2 changes in the open transaction. Return the report row count."""
    for sql in (
        "ALTER TABLE devices ADD COLUMN fw TEXT;",
        "ALTER TABLE devices ADD COLUMN irremote TEXT;",
        "ALTER TABLE notifications ADD COLUMN irremote TEXT;",
        "ALTER TABLE notifications ADD COLUMN prot_name TEXT;",
        """
        CREATE TABLE prot_check_report (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            script_name TEXT NOT NULL,
            step_index INTEGER NOT NULL,
            prot INTEGER NOT NULL,
            addr INTEGER,
            cmd INTEGER,
            name_441 TEXT,
            name_471 TEXT,
            created_at TEXT NOT NULL
        );
        """,
        """
        CREATE TABLE migration_info (
            version INTEGER PRIMARY KEY,
            backup_path TEXT,
            report_rows INTEGER NOT NULL
        );
        """,
    ):
        conn.execute(sql)

    report_rows = 0
    scripts = conn.execute("SELECT id, name, steps_json FROM scripts ORDER BY id;").fetchall()
    for row in scripts:
        steps = json.loads(row["steps_json"])
        changed = False
        for index, step in enumerate(steps):
            if (
                isinstance(step, dict)
                and step.get("type") == "sendircode"
                and isinstance(step.get("prot"), int)
                and has_two_meanings(step["prot"])
                and "prot_check" not in step
            ):
                step["prot_check"] = "unchecked"
                _insert_report_row(conn, row["name"], index, step, now_iso)
                report_rows += 1
                changed = True
        if changed:
            conn.execute(
                "UPDATE scripts SET steps_json = ? WHERE id = ?;",
                (json.dumps(steps), row["id"]),
            )

    conn.execute(
        "INSERT INTO schema_version (version, applied_at, note) VALUES (2, ?, ?);",
        (now_iso, VERSION_2_NOTE),
    )
    conn.execute(
        "INSERT INTO migration_info (version, backup_path, report_rows) VALUES (2, ?, ?);",
        (backup_path, report_rows),
    )
    return report_rows


def migrate(db_path: str, now: Callable[[], datetime] = _utc_now) -> MigrationResult:
    """Bring the database to CURRENT_VERSION. Raise StartupError when the start must stop."""
    with _MIGRATE_LOCK:
        conn = _connect(db_path)
        try:
            return _migrate(conn, db_path, now)
        finally:
            conn.close()


def _migrate(
    conn: sqlite3.Connection, db_path: str, now: Callable[[], datetime]
) -> MigrationResult:
    version = _max_version(conn)
    if version > CURRENT_VERSION:
        raise StartupError(
            f"database schema version {version} is newer than this program "
            f"({CURRENT_VERSION}). Use a newer mqtt_ir_monitor."
        )
    if version >= 2:
        return MigrationResult(applied=False, backup_path=None, report_rows=0)

    stamp = now()
    now_iso = stamp.isoformat()

    # 1. Backup (only when the database has data).
    backup_path: str | None = None
    if _has_data(conn):
        reused = _find_reusable_backup(db_path)
        if reused:
            backup_path = reused
            logger.warning("Schema update: use the backup of an earlier start: %s", reused)
        else:
            backup_path = f"{db_path}.bak-{stamp.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}"
            try:
                _backup(conn, backup_path)
            except Exception as e:  # noqa: BLE001
                raise StartupError(
                    f"backup failed: {backup_path}: {e}. The database is not changed."
                ) from e
            logger.warning("Schema update: backup written: %s", backup_path)

    # 2. Version 2 in one transaction.
    conn.execute("BEGIN IMMEDIATE;")
    try:
        if _max_version(conn) >= 2:
            conn.execute("ROLLBACK;")
            return MigrationResult(applied=False, backup_path=None, report_rows=0)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_version (version, applied_at, note) VALUES (1, ?, ?);",
            (now_iso, VERSION_1_NOTE),
        )
        report_rows = _apply_version_2(conn, now_iso, backup_path)
        conn.execute("COMMIT;")
    except Exception as e:  # noqa: BLE001
        conn.execute("ROLLBACK;")
        raise StartupError(
            f"schema update to version 2 failed: {e}. The database is not changed. "
            f"Backup: {backup_path}"
        ) from e
    logger.info("Schema update to version 2 done: %d step(s) marked.", report_rows)
    return MigrationResult(applied=True, backup_path=backup_path, report_rows=report_rows)
