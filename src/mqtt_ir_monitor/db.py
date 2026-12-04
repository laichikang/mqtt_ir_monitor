"""SQLite database operations and persistence for MQTT IR Monitor."""

import json
import os
import sqlite3
from datetime import UTC, datetime
from typing import Any

from mqtt_ir_monitor.protocols import (
    PROTOCOLS_441,
    convert_from_441,
    has_two_meanings,
    meanings,
)
from mqtt_ir_monitor.schema import migrate


class ScriptConflictError(Exception):
    """Raised when saving a script with a name that already exists without overwrite."""


def get_db_connection(db_path: str) -> sqlite3.Connection:
    """Create database directory and connect to SQLite with WAL mode."""
    dir_name = os.path.dirname(db_path)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str) -> None:
    """Initialize database tables per SPEC.md schema."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                online INTEGER NOT NULL DEFAULT 0,
                last_seen TEXT NOT NULL,
                notification_count INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                prot INTEGER,
                addr INTEGER,
                cmd INTEGER,
                flags INTEGER,
                raw_payload TEXT NOT NULL
            );
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_device ON notifications(device_id);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_event ON notifications(event_type);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_prot ON notifications(prot);"
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS scripts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                steps_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    # The base DDL above is frozen at schema version 1. Later versions run in migrate().
    migrate(db_path)


DEVICE_COLUMNS = "device_id, online, last_seen, notification_count, fw, irremote"
NOTIFICATION_COLUMNS = (
    "id, device_id, timestamp, timestamp_ms, event_type, "
    "prot, addr, cmd, flags, raw_payload, irremote, prot_name"
)


def upsert_device_status(
    db_path: str,
    device_id: str,
    online: bool,
    timestamp: str | None = None,
    versions: tuple[str | None, str | None] | None = None,
) -> dict[str, Any]:
    """Insert or update device status. ``versions`` = (fw, irremote); None keeps them."""
    now_iso = timestamp or datetime.now(UTC).isoformat()
    online_int = 1 if online else 0
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO devices (device_id, online, last_seen, notification_count)
            VALUES (?, ?, ?, 0)
            ON CONFLICT(device_id) DO UPDATE SET
                online = excluded.online,
                last_seen = excluded.last_seen;
            """,
            (device_id, online_int, now_iso),
        )
        if versions is not None:
            cursor.execute(
                "UPDATE devices SET fw = ?, irremote = ? WHERE device_id = ?;",
                (versions[0], versions[1], device_id),
            )
        conn.commit()
        cursor.execute(
            f"SELECT {DEVICE_COLUMNS} FROM devices WHERE device_id = ?",
            (device_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row else {}


def record_notification(
    db_path: str,
    device_id: str,
    timestamp: str,
    timestamp_ms: int,
    event_type: str,
    prot: int | None,
    addr: int | None,
    cmd: int | None,
    flags: int | None,
    raw_payload: str,
    max_rows: int = 10000,
    prot_name: str | None = None,
) -> int:
    """Insert notification, update device notification count, and auto-prune table.

    The row stores the device ``irremote`` value at receive time.
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT irremote FROM devices WHERE device_id = ?;", (device_id,))
        dev = cursor.fetchone()
        irremote = dev["irremote"] if dev else None
        # 1. Insert notification
        cursor.execute(
            """
            INSERT INTO notifications (
                device_id, timestamp, timestamp_ms, event_type,
                prot, addr, cmd, flags, raw_payload, irremote, prot_name
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                device_id,
                timestamp,
                timestamp_ms,
                event_type,
                prot,
                addr,
                cmd,
                flags,
                raw_payload,
                irremote,
                prot_name,
            ),
        )
        notification_id = cursor.lastrowid or 0

        # 2. Upsert device count and last_seen
        cursor.execute(
            """
            INSERT INTO devices (device_id, online, last_seen, notification_count)
            VALUES (?, 1, ?, 1)
            ON CONFLICT(device_id) DO UPDATE SET
                notification_count = notification_count + 1,
                last_seen = excluded.last_seen;
            """,
            (device_id, timestamp),
        )

        # 3. Auto-prune old notifications if exceeding max_rows
        if max_rows > 0:
            cursor.execute("SELECT count(*) FROM notifications;")
            total_count = cursor.fetchone()[0]
            if total_count > max_rows:
                cursor.execute(
                    """
                    DELETE FROM notifications
                    WHERE id NOT IN (
                        SELECT id FROM notifications
                        ORDER BY id DESC
                        LIMIT ?
                    );
                    """,
                    (max_rows,),
                )

        conn.commit()
        return notification_id


def get_devices(db_path: str) -> list[dict[str, Any]]:
    """Return all devices ordered by device_id."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT {DEVICE_COLUMNS}
            FROM devices
            ORDER BY device_id ASC;
            """
        )
        return [dict(row) for row in cursor.fetchall()]


def get_notifications(
    db_path: str,
    device_id: str | None = None,
    event_type: str | None = None,
    hide_noise: bool = True,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Query stored notifications with filters, pagination, and total match count."""
    conditions: list[str] = []
    params: list[Any] = []

    if device_id:
        conditions.append("device_id = ?")
        params.append(device_id)

    if event_type:
        conditions.append("event_type = ?")
        params.append(event_type)

    if hide_noise:
        conditions.append("(prot IS NULL OR prot != 2)")

    where_clause = ""
    if conditions:
        where_clause = "WHERE " + " AND ".join(conditions)

    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()

        # Count total matching rows
        count_sql = f"SELECT count(*) FROM notifications {where_clause};"
        cursor.execute(count_sql, params)
        total = cursor.fetchone()[0]

        # Fetch records
        query_sql = f"""
            SELECT {NOTIFICATION_COLUMNS}
            FROM notifications
            {where_clause}
            ORDER BY id DESC
            LIMIT ? OFFSET ?;
        """
        cursor.execute(query_sql, params + [limit, offset])
        rows = [dict(row) for row in cursor.fetchall()]

        return rows, total


def get_notification_by_id(db_path: str, notification_id: int) -> dict[str, Any] | None:
    """Fetch single notification by its ID."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT {NOTIFICATION_COLUMNS}
            FROM notifications
            WHERE id = ?;
            """,
            (notification_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def get_notifications_by_ids(db_path: str, ids: list[int]) -> list[dict[str, Any]]:
    """Fetch multiple notifications by IDs in chronological order."""
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT {NOTIFICATION_COLUMNS}
            FROM notifications
            WHERE id IN ({placeholders})
            ORDER BY timestamp_ms ASC, id ASC;
            """,
            ids,
        )
        return [dict(row) for row in cursor.fetchall()]


def clear_notifications(db_path: str, device_id: str | None = None) -> int:
    """Clear notifications and reset notification count for device or all devices."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        if device_id:
            cursor.execute("DELETE FROM notifications WHERE device_id = ?;", (device_id,))
            deleted = cursor.rowcount
            cursor.execute(
                "UPDATE devices SET notification_count = 0 WHERE device_id = ?;",
                (device_id,),
            )
        else:
            cursor.execute("DELETE FROM notifications;")
            deleted = cursor.rowcount
            cursor.execute("UPDATE devices SET notification_count = 0;")
        conn.commit()
        return deleted


def _row_to_script(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a SQLite scripts row to a dictionary with parsed steps."""
    steps = json.loads(row["steps_json"])
    return {
        "id": row["id"],
        "name": row["name"],
        "step_count": len(steps),
        "steps": steps,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_scripts(db_path: str) -> list[dict[str, Any]]:
    """Return all saved action scripts ordered by updated_at descending."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, name, steps_json, created_at, updated_at
            FROM scripts
            ORDER BY updated_at DESC, name ASC;
            """
        )
        return [_row_to_script(row) for row in cursor.fetchall()]


def get_script_by_name(db_path: str, name: str) -> dict[str, Any] | None:
    """Fetch a single saved script by unique name."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, name, steps_json, created_at, updated_at
            FROM scripts
            WHERE name = ?;
            """,
            (name,),
        )
        row = cursor.fetchone()
        return _row_to_script(row) if row else None


def save_script(
    db_path: str,
    name: str,
    steps: list[dict[str, Any]],
    overwrite: bool = False,
    decide_marks: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Create or overwrite a named action script. Returns (script_dict, created).

    With ``decide_marks``, the server sets each ``prot_check`` by the save rule
    (``apply_save_marks``) and ignores the request values.
    """
    now_iso = datetime.now(UTC).isoformat()
    with get_db_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        cursor = conn.cursor()
        cursor.execute("SELECT id, steps_json FROM scripts WHERE name = ?;", (name,))
        existing = cursor.fetchone()
        if existing and not overwrite:
            conn.rollback()
            raise ScriptConflictError(f"Script '{name}' already exists.")
        if decide_marks:
            stored = json.loads(existing["steps_json"]) if existing else []
            steps = apply_save_marks(stored, steps)
        steps_json = json.dumps(steps)
        if existing:
            cursor.execute(
                """
                UPDATE scripts
                SET steps_json = ?, updated_at = ?
                WHERE name = ?;
                """,
                (steps_json, now_iso, name),
            )
            created = False
        else:
            cursor.execute(
                """
                INSERT INTO scripts (name, steps_json, created_at, updated_at)
                VALUES (?, ?, ?, ?);
                """,
                (name, steps_json, now_iso, now_iso),
            )
            created = True
        conn.commit()
        cursor.execute(
            """
            SELECT id, name, steps_json, created_at, updated_at
            FROM scripts
            WHERE name = ?;
            """,
            (name,),
        )
        row = cursor.fetchone()
        return _row_to_script(row), created


def delete_script(db_path: str, name: str) -> bool:
    """Delete a saved script by name. Returns True if a row was deleted."""
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM scripts WHERE name = ?;", (name,))
        deleted = cursor.rowcount > 0
        conn.commit()
        return deleted


# --- Step marks (prot_check) -------------------------------------------------

CHECKED_MARKS = ("kept", "converted", "edited")


def _key(step: dict[str, Any]) -> tuple[Any, Any, Any]:
    return (step.get("prot"), step.get("addr"), step.get("cmd"))


def apply_save_marks(
    stored_steps: list[dict[str, Any]], new_steps: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return copies of ``new_steps`` with ``prot_check`` set by step values (not index).

    Pass 1: exact key in the stored unchecked pool gives "unchecked".
    Pass 2: exact key in the stored checked pool copies its value.
    Pass 3: against left-over unchecked entries: same addr/cmd, other prot gives
    "edited"; same two-meaning prot, other addr/cmd gives "unchecked".
    Each pool entry is used one time. A save never creates "kept" or "converted".
    """
    pool_u: list[list[Any]] = []  # [key, used]
    pool_k: list[list[Any]] = []  # [key, value, used]
    for st in stored_steps:
        if not isinstance(st, dict) or st.get("type") != "sendircode":
            continue
        mark = st.get("prot_check")
        if mark == "unchecked":
            pool_u.append([_key(st), False])
        elif mark in CHECKED_MARKS:
            pool_k.append([_key(st), mark, False])

    result = [{k: v for k, v in st.items() if k != "prot_check"} for st in new_steps]
    ir = [i for i, st in enumerate(result) if st.get("type") == "sendircode"]
    marks: dict[int, str] = {}

    for i in ir:
        for entry in pool_u:
            if not entry[1] and entry[0] == _key(result[i]):
                entry[1] = True
                marks[i] = "unchecked"
                break
    for i in ir:
        if i in marks:
            continue
        for kentry in pool_k:
            if not kentry[2] and kentry[0] == _key(result[i]):
                kentry[2] = True
                marks[i] = kentry[1]
                break
    for i in ir:
        if i in marks:
            continue
        prot, addr, cmd = _key(result[i])
        for entry in pool_u:
            if entry[1]:
                continue
            u_prot, u_addr, u_cmd = entry[0]
            if (addr, cmd) == (u_addr, u_cmd) and prot != u_prot:
                entry[1] = True
                marks[i] = "edited"
                break
            if (
                prot == u_prot
                and isinstance(prot, int)
                and has_two_meanings(prot)
                and (addr, cmd) != (u_addr, u_cmd)
            ):
                entry[1] = True
                marks[i] = "unchecked"
                break

    # Safe side: a request "unchecked" with no stored match stays (for example a
    # recording sent to the editor before its first save). Never "kept"/"converted".
    for i in ir:
        if i not in marks and new_steps[i].get("prot_check") == "unchecked":
            marks[i] = "unchecked"

    for i, mark in marks.items():
        result[i]["prot_check"] = mark
    return result


class StepActionError(Exception):
    """A step action failed. ``status`` is the HTTP status; ``body`` the JSON body."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        super().__init__(body.get("detail", ""))
        self.status = status
        self.body = body


def set_step_prot_check(
    db_path: str,
    name: str,
    index: int,
    action: str,
    expected: dict[str, Any],
) -> dict[str, Any]:
    """Apply "keep" or "convert" to one unchecked step in one transaction."""
    with get_db_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            row = conn.execute(
                "SELECT steps_json FROM scripts WHERE name = ?;", (name,)
            ).fetchone()
            if row is None:
                raise StepActionError(404, {"detail": f"Script '{name}' not found."})
            steps = json.loads(row["steps_json"])
            if index < 0 or index >= len(steps):
                raise StepActionError(404, {"detail": f"Step {index} not found."})
            step = steps[index]
            if step.get("type") != "sendircode" or _key(step) != (
                expected.get("prot"),
                expected.get("addr"),
                expected.get("cmd"),
            ):
                raise StepActionError(
                    409,
                    {
                        "detail": "The stored step differs. Reload the script.",
                        "step_mismatch": True,
                    },
                )
            if step.get("prot_check") != "unchecked":
                raise StepActionError(400, {"detail": "The step has no unchecked mark."})
            if action == "keep":
                step["prot_check"] = "kept"
            elif action == "convert":
                new_prot = convert_from_441(int(step["prot"]))
                if new_prot is None:
                    raise StepActionError(
                        400,
                        {
                            "detail": (
                                f"ID {step['prot']} "
                                f"({PROTOCOLS_441.get(step['prot'], '—')} in 4.4.1) "
                                "has no 4.7.1 value. Keep it or edit the step."
                            )
                        },
                    )
                step["prot"] = new_prot
                step["prot_check"] = "converted"
            else:
                raise StepActionError(400, {"detail": f"Unknown action '{action}'."})
            conn.execute(
                "UPDATE scripts SET steps_json = ?, updated_at = ? WHERE name = ?;",
                (json.dumps(steps), datetime.now(UTC).isoformat(), name),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    script = get_script_by_name(db_path, name)
    assert script is not None
    return script


def get_prot_check_report(db_path: str) -> dict[str, Any]:
    """Return the one-time marking report with the current mark of each step."""
    empty: dict[str, Any] = {"backup_path": None, "marked_at": None, "items": []}
    with get_db_connection(db_path) as conn:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")
        }
        if "migration_info" not in tables or "prot_check_report" not in tables:
            return empty
        info = conn.execute(
            "SELECT backup_path FROM migration_info WHERE version = 2;"
        ).fetchone()
        ver = conn.execute(
            "SELECT applied_at FROM schema_version WHERE version = 2;"
        ).fetchone()
        rows = conn.execute(
            """
            SELECT script_name, step_index, prot, addr, cmd
            FROM prot_check_report ORDER BY id;
            """
        ).fetchall()
        scripts = {
            r["name"]: json.loads(r["steps_json"])
            for r in conn.execute("SELECT name, steps_json FROM scripts;")
        }
    items = []
    for r in rows:
        steps = scripts.get(r["script_name"])
        if steps is None:
            current: str | None = "script deleted"
        else:
            idx = r["step_index"]
            st = steps[idx] if 0 <= idx < len(steps) else None
            if (
                isinstance(st, dict)
                and st.get("type") == "sendircode"
                and st.get("addr") == r["addr"]
                and st.get("cmd") == r["cmd"]
                and st.get("prot_check")
            ):
                current = st["prot_check"]
            else:
                current = "step changed"
        items.append(
            {
                "script_name": r["script_name"],
                "step_index": r["step_index"],
                "prot": r["prot"],
                "addr": r["addr"],
                "cmd": r["cmd"],
                "meanings": meanings(r["prot"]),
                "current": current,
            }
        )
    return {
        "backup_path": info["backup_path"] if info else None,
        "marked_at": ver["applied_at"] if ver else None,
        "items": items,
    }
