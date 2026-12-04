"""Tests for Change Request 2026-12-03 (IRremote 4.7.1 table and board version).

Test IDs T1-T31 refer to Projects/mqtt_ir_monitor/DESIGN.md section 6.
"""

import json
import os
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from mqtt_ir_monitor import schema
from mqtt_ir_monitor.app import app
from mqtt_ir_monitor.config import settings
from mqtt_ir_monitor.db import (
    get_devices,
    get_notifications,
    get_prot_check_report,
    get_script_by_name,
    init_db,
    record_notification,
    upsert_device_status,
)
from mqtt_ir_monitor.mqtt_service import MqttService
from mqtt_ir_monitor.protocols import (
    PROTOCOLS_441,
    PROTOCOLS_471,
    convert_from_441,
    describe,
    has_two_meanings,
)
from mqtt_ir_monitor.replay import compile_notifications_to_steps
from mqtt_ir_monitor.schema import StartupError, migrate

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "mqtt_ir_monitor"

# --- T1: fixed tables copied from Arduino-IRremote src/IRProtocol.h (decode_type_t) ---
# tag v4.7.1
SOURCE_471 = [
    "UNKNOWN", "PULSE_WIDTH", "PULSE_DISTANCE", "APPLE", "DENON", "JVC", "LG", "NEC",
    "NEC2", "ONKYO", "PANASONIC", "KASEIKYO", "KASEIKYO_DENON", "KASEIKYO_SHARP",
    "KASEIKYO_JVC", "KASEIKYO_MITSUBISHI", "RC5", "RC6", "RC6A", "SAMSUNG", "SAMSUNGLG",
    "SAMSUNG48", "SHARP", "SONY", "BANG_OLUFSEN", "BOSEWAVE", "LEGO_PF", "MAGIQUEST",
    "WHYNTER", "MARANTZ", "FAST", "OPENLASIR", "OTHER",
]  # fmt: skip
# tag v4.4.1
SOURCE_441 = [
    "UNKNOWN", "PULSE_WIDTH", "PULSE_DISTANCE", "APPLE", "DENON", "JVC", "LG", "LG2", "NEC",
    "NEC2", "ONKYO", "PANASONIC", "KASEIKYO", "KASEIKYO_DENON", "KASEIKYO_SHARP",
    "KASEIKYO_JVC", "KASEIKYO_MITSUBISHI", "RC5", "RC6", "RC6A", "SAMSUNG", "SAMSUNGLG",
    "SAMSUNG48", "SHARP", "SONY", "BANG_OLUFSEN", "BOSEWAVE", "LEGO_PF", "MAGIQUEST",
    "WHYNTER", "FAST",
]  # fmt: skip

V471 = ("1.1.0", "4.7.1")

# Base schema of main 907ef23 (schema version 1, no schema_version table).
V1_DDL = [
    """CREATE TABLE devices (device_id TEXT PRIMARY KEY, online INTEGER NOT NULL DEFAULT 0,
       last_seen TEXT NOT NULL, notification_count INTEGER NOT NULL DEFAULT 0);""",
    """CREATE TABLE notifications (id INTEGER PRIMARY KEY AUTOINCREMENT,
       device_id TEXT NOT NULL, timestamp TEXT NOT NULL, timestamp_ms INTEGER NOT NULL,
       event_type TEXT NOT NULL, prot INTEGER, addr INTEGER, cmd INTEGER, flags INTEGER,
       raw_payload TEXT NOT NULL);""",
    "CREATE INDEX idx_notifications_device ON notifications(device_id);",
    "CREATE INDEX idx_notifications_event ON notifications(event_type);",
    "CREATE INDEX idx_notifications_prot ON notifications(prot);",
    """CREATE TABLE scripts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
       steps_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);""",
]


def ir(prot, addr=0, cmd=1, **extra):
    return {"type": "sendircode", "prot": prot, "addr": addr, "cmd": cmd, "flags": 0,
            "delay_ms": 0, **extra}  # fmt: skip


def make_v1_db(path, scripts=None, rows=None, keep_open=False):
    """Create a database with the 907ef23 schema. Return the open connection if asked."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL;")
    for sql in V1_DDL:
        conn.execute(sql)
    for name, steps in (scripts or {}).items():
        conn.execute(
            "INSERT INTO scripts (name, steps_json, created_at, updated_at) VALUES (?,?,?,?);",
            (name, json.dumps(steps), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
    for prot in rows or []:
        conn.execute(
            "INSERT INTO notifications (device_id, timestamp, timestamp_ms, event_type, prot,"
            " addr, cmd, flags, raw_payload) VALUES ('b1', 't', 1, 'ir_rx', ?, 0, 5, 0, 'raw');",
            (prot,),
        )
    conn.commit()
    if keep_open:
        return conn
    conn.close()
    return None


def backups(path):
    return sorted(p for p in os.listdir(os.path.dirname(path)) if ".bak-" in p and
                  p.startswith(os.path.basename(path)))  # fmt: skip


def versions(path):
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY 1")]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def columns(path, table):
    conn = sqlite3.connect(path)
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


def raw_steps(path, name):
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT steps_json FROM scripts WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else None
    finally:
        conn.close()


@pytest.fixture
def db_file(tmp_path):
    return str(tmp_path / "monitor.db")


# --- Protocol tables and labels ---


def test_t1_tables_match_sources():
    assert dict(enumerate(SOURCE_471)) == PROTOCOLS_471
    assert dict(enumerate(SOURCE_441)) == PROTOCOLS_441
    assert max(PROTOCOLS_471) == 32
    assert max(PROTOCOLS_441) == 30


def test_t2_two_meanings_and_convert():
    two = [p for p in range(0, 40) if has_two_meanings(p)]
    assert two == list(range(7, 30)) + [31, 32]
    for p in [0, 1, 2, 3, 4, 5, 6, 30, 33]:
        assert not has_two_meanings(p)
    assert convert_from_441(7) is None
    assert convert_from_441(8) == 7
    assert convert_from_441(17) == 16
    assert convert_from_441(18) == 17
    assert convert_from_441(20) == 19
    assert convert_from_441(24) == 23
    assert convert_from_441(31) is None
    assert all(convert_from_441(p) == p - 1 for p in range(8, 30))


def test_t3_no_protocol_tables_outside_protocols_module():
    names = re.compile(r"\b(NEC2?|RC5|RC6A?|SAMSUNG\w*|SONY|KASEIKYO\w*|LG2|ONKYO|PANASONIC)\b")
    for path in SRC.rglob("*"):
        if path.suffix not in (".py", ".js", ".html") or path.name == "protocols.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert not names.search(text), f"protocol name in {path.name}"


def test_t4_labels():
    for ver in (None, "4.4.1"):
        d = describe(17, ver)
        assert d["prot_label"] == "17: RC5 (4.4.1) / RC6 (4.7.1) · version unknown"
        assert d["needs_confirm"] is True and d["prot_two_meanings"] is True
        assert d["prot_meanings"] == {"4.4.1": "RC5", "4.7.1": "RC6"}
        assert d["version_known"] is False
        d6 = describe(6, ver)
        assert d6["prot_label"] == "LG (6) · version unknown"
        assert d6["needs_confirm"] is False and d6["prot_meanings"] is None
        for p in range(0, 7):
            assert describe(p, ver)["needs_confirm"] is False
        for p in (7, 8, 19, 20, 23, 24):
            assert describe(p, ver)["needs_confirm"] is True
    assert describe(31, None)["prot_label"] == "31: — (4.4.1) / OPENLASIR (4.7.1) · version unknown"
    assert describe(33, None)["prot_label"] == "PROTOCOL_33 (33) · version unknown"
    assert describe(33, None)["needs_confirm"] is False
    known = {17: "RC6 (17)", 7: "NEC (7)", 19: "SAMSUNG (19)", 23: "SONY (23)",
             24: "BANG_OLUFSEN (24)", 8: "NEC2 (8)", 20: "SAMSUNGLG (20)", 6: "LG (6)",
             33: "PROTOCOL_33 (33)"}  # fmt: skip
    for p, label in known.items():
        d = describe(p, "4.7.1")
        assert d["prot_label"] == label
        assert d["needs_confirm"] is False and d["version_known"] is True
    assert describe(None, None)["prot_label"] == "-"


def test_t5_prot_name_stored_not_used(temp_db_path):
    upsert_device_status(temp_db_path, "b1", True, versions=V471)
    record_notification(temp_db_path, "b1", "t", 1, "ir_rx", 6, 0, 1, 0, "raw", prot_name="LG2")
    rows, _ = get_notifications(temp_db_path)
    assert rows[0]["prot_name"] == "LG2"
    assert describe(rows[0]["prot"], rows[0]["irremote"])["prot_label"] == "LG (6)"


def test_t6_hide_noise(temp_db_path):
    upsert_device_status(temp_db_path, "new", True, versions=V471)
    record_notification(temp_db_path, "old", "t", 1, "ir_rx", 2, 0, 1, 0, "raw")
    record_notification(temp_db_path, "new", "t", 2, "ir_rx", 2, 0, 1, 0, "raw")
    _, total = get_notifications(temp_db_path, hide_noise=True)
    assert total == 0
    _, total = get_notifications(temp_db_path, hide_noise=False)
    assert total == 2


# --- Status handler and rows ---


def _msg(topic, payload):
    m = MagicMock()
    m.topic = topic
    m.payload = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(
        payload
    ).encode("utf-8")
    return m


def test_t7_status_versions(test_settings):
    sent = []
    svc = MqttService(test_settings, on_broadcast=sent.append)
    db = test_settings.db_path
    topic = "/irdevs/b1/status"

    svc._on_message(None, None, _msg(topic, {"online": True, "fw": "1.1.0", "irremote": "4.7.1"}))
    assert (get_devices(db)[0]["fw"], get_devices(db)[0]["irremote"]) == ("1.1.0", "4.7.1")
    assert sent[-1]["type"] == "device_update"
    assert sent[-1]["data"]["fw"] == "1.1.0" and sent[-1]["data"]["irremote"] == "4.7.1"

    svc._on_message(None, None, _msg(topic, {"online": True}))
    assert (get_devices(db)[0]["fw"], get_devices(db)[0]["irremote"]) == (None, None)

    svc._on_message(None, None, _msg(topic, {"online": True, "fw": 5, "irremote": "4.7.1"}))
    assert get_devices(db)[0]["fw"] is None
    svc._on_message(None, None, _msg(topic, {"online": False}))
    dev = get_devices(db)[0]
    assert dev["online"] == 0 and dev["irremote"] == "4.7.1"

    svc._on_message(None, None, _msg(topic, "1"))
    dev = get_devices(db)[0]
    assert dev["online"] == 1 and dev["fw"] is None and dev["irremote"] is None
    assert "fw" in sent[-1]["data"] and "irremote" in sent[-1]["data"]

    with TestClient(app) as client:
        settings_db = settings.db_path
        settings.db_path = db
        try:
            dev = client.get("/api/devices").json()["devices"][0]
        finally:
            settings.db_path = settings_db
    assert "fw" in dev and "irremote" in dev


def test_t8_rows_store_irremote(test_settings):
    svc = MqttService(test_settings)
    db = test_settings.db_path
    rx = {"event": "ir_rx", "prot": 7, "addr": 0, "cmd": 5, "flags": 0, "prot_name": "NEC"}
    good = {"online": True, "irremote": "4.7.1"}
    svc._on_message(None, None, _msg("/irdevs/b1/status", good))
    svc._on_message(None, None, _msg("/irdevs/b1/notification", rx))
    svc._on_message(None, None, _msg("/irdevs/b1/status", {"online": True}))
    svc._on_message(None, None, _msg("/irdevs/b1/notification", rx))
    svc._on_message(None, None, _msg("/irdevs/b2/notification", rx))
    rows, _ = get_notifications(db, limit=10)
    rows = sorted(rows, key=lambda r: r["id"])
    assert [r["irremote"] for r in rows] == ["4.7.1", None, None]
    assert all(r["prot_name"] == "NEC" for r in rows)


# --- Migration ---


def test_t9_old_database_migrates(db_file):
    make_v1_db(db_file, scripts={"s": [ir(6)]}, rows=[17, 2])
    init_db(db_file)
    assert versions(db_file) == [1, 2]
    assert {"fw", "irremote"} <= set(columns(db_file, "devices"))
    assert {"irremote", "prot_name"} <= set(columns(db_file, "notifications"))
    rows, total = get_notifications(db_file, hide_noise=False)
    assert total == 2
    assert sorted(r["prot"] for r in rows) == [2, 17]
    assert all(r["raw_payload"] == "raw" and r["irremote"] is None for r in rows)


def test_t10_newer_schema_stops(db_file):
    init_db(db_file)
    conn = sqlite3.connect(db_file)
    conn.execute("INSERT INTO schema_version VALUES (3, 'x', 'future');")
    conn.commit()
    conn.close()
    with pytest.raises(StartupError, match=r"database schema version 3 is newer than this "
                       r"program \(2\)\. Use a newer mqtt_ir_monitor\."):  # fmt: skip
        init_db(db_file)


def test_t11_one_time_marking(db_file):
    steps = [ir(7), ir(8), ir(17), ir(6), ir(30),
             {"type": "digital", "pin": 5, "value": 1, "delay_ms": 0},
             ir(9, prot_check="kept")]  # fmt: skip
    make_v1_db(db_file, scripts={"s": steps})
    init_db(db_file)
    after = raw_steps(db_file, "s")
    assert [s.get("prot_check") for s in after] == [
        "unchecked", "unchecked", "unchecked", None, None, None, "kept"]  # fmt: skip
    strip = [{k: v for k, v in s.items() if k != "prot_check"} for s in after]
    assert strip == [{k: v for k, v in s.items() if k != "prot_check"} for s in steps]
    report = get_prot_check_report(db_file)
    assert [(i["step_index"], i["prot"]) for i in report["items"]] == [(0, 7), (1, 8), (2, 17)]
    assert report["items"][1]["meanings"] == {"4.4.1": "NEC", "4.7.1": "NEC2"}
    assert len(backups(db_file)) == 1


def test_t12_second_start_no_change(db_file):
    make_v1_db(db_file, scripts={"s": [ir(8)]})
    init_db(db_file)
    before = raw_steps(db_file, "s")
    init_db(db_file)
    assert raw_steps(db_file, "s") == before
    assert len(get_prot_check_report(db_file)["items"]) == 1
    assert len(backups(db_file)) == 1


def _failing_insert(monkeypatch):
    calls = {"n": 0}
    real = schema._insert_report_row

    def boom(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk trouble")
        return real(*args, **kwargs)

    monkeypatch.setattr(schema, "_insert_report_row", boom)
    return calls


def test_t13_failure_in_the_middle(db_file, monkeypatch):
    make_v1_db(db_file, scripts={"a": [ir(8)], "b": [ir(17)]})
    _failing_insert(monkeypatch)
    with pytest.raises(StartupError, match="schema update to version 2 failed: disk trouble. "
                       "The database is not changed. Backup: "):  # fmt: skip
        migrate(db_file)
    assert 2 not in versions(db_file)
    assert raw_steps(db_file, "a") == [ir(8)]
    assert raw_steps(db_file, "b") == [ir(17)]
    assert "fw" not in columns(db_file, "devices")
    assert columns(db_file, "prot_check_report") == []
    assert len(backups(db_file)) == 1


def test_t14_backup_failure(db_file, monkeypatch):
    make_v1_db(db_file, scripts={"a": [ir(8)]})

    def fail(conn, path):
        raise sqlite3.OperationalError("no space")

    monkeypatch.setattr(schema, "_backup", fail)
    with pytest.raises(StartupError, match=r"backup failed: .*\.bak-\d{8}T\d{6}Z: no space\. "
                       r"The database is not changed\."):  # fmt: skip
        migrate(db_file)
    assert versions(db_file) == []
    assert "fw" not in columns(db_file, "devices")


def test_t14_backup_target_exists(db_file):
    make_v1_db(db_file, scripts={"a": [ir(8)]})
    fixed = datetime(2026, 12, 3, 14, 0, 0, tzinfo=UTC)
    target = f"{db_file}.bak-20261203T140000Z"
    Path(target).write_text("x")
    os.utime(target, (1, 1))  # older than the database: not reused
    with pytest.raises(StartupError, match="backup failed"):
        migrate(db_file, now=lambda: fixed)
    assert versions(db_file) == []


def test_t15_backup_holds_wal_changes(db_file):
    conn = make_v1_db(db_file, keep_open=True)
    assert conn is not None
    conn.execute("PRAGMA wal_autocheckpoint = 0;")
    conn.execute(
        "INSERT INTO scripts (name, steps_json, created_at, updated_at) VALUES ('w', ?, 'x', 'x')",
        (json.dumps([ir(8)]),),
    )
    conn.commit()
    try:
        result = migrate(db_file)
    finally:
        conn.close()
    assert result.backup_path
    bak = sqlite3.connect(result.backup_path)
    names = [r[0] for r in bak.execute("SELECT name FROM scripts")]
    bak.close()
    assert names == ["w"]


def test_t16_new_and_empty_database(tmp_path):
    new_file = str(tmp_path / "new.db")
    init_db(new_file)
    assert versions(new_file) == [1, 2]
    assert backups(new_file) == []
    assert get_prot_check_report(new_file) == {
        "backup_path": None,
        "marked_at": get_prot_check_report(new_file)["marked_at"],
        "items": [],
    }
    empty = str(tmp_path / "empty.db")
    make_v1_db(empty)
    init_db(empty)
    assert versions(empty) == [1, 2] and backups(empty) == []
    assert get_prot_check_report(empty)["items"] == []


def test_t30_migration_edges(tmp_path, monkeypatch, caplog):
    # (a) new file: base DDL then version 2, no duplicate column
    a = str(tmp_path / "a.db")
    init_db(a)
    init_db(a)
    assert columns(a, "devices").count("irremote") == 1

    # (b) two threads on one old database
    b = str(tmp_path / "b.db")
    make_v1_db(b, scripts={"s": [ir(8)]})
    errors = []

    def run():
        try:
            migrate(b)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert versions(b) == [1, 2]
    assert len(get_prot_check_report(b)["items"]) == 1
    assert len(backups(b)) == 1

    # (c) failed start, then a second start with the failure still there
    c = str(tmp_path / "c.db")
    make_v1_db(c, scripts={"s": [ir(8), ir(17)]})
    stamps = iter([datetime(2026, 12, 3, 14, 0, s, tzinfo=UTC) for s in range(5)])
    _failing_insert(monkeypatch)
    with pytest.raises(StartupError):
        migrate(c, now=lambda: next(stamps))
    first = backups(c)
    _failing_insert(monkeypatch)
    caplog.set_level("WARNING")
    with pytest.raises(StartupError):
        migrate(c, now=lambda: next(stamps))
    assert backups(c) == first
    assert first[0] in caplog.text


# --- API helpers ---


@pytest.fixture
def api(temp_db_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", temp_db_path)
    published = []

    def fake_event(self, target_device_id, prot, addr, cmd, flags):
        published.append((target_device_id, f"sendircode?prot={prot}&addr={addr}&cmd={cmd}"
                          f"&flags={flags}"))  # fmt: skip
        return True

    def fake_command(self, target_device_id, payload):
        published.append((target_device_id, payload))
        return True

    monkeypatch.setattr(MqttService, "publish_event", fake_event)
    monkeypatch.setattr(MqttService, "publish_command", fake_command)
    upsert_device_status(temp_db_path, "good", True, versions=V471)
    upsert_device_status(temp_db_path, "old441", True, versions=("1.0.0", "4.4.1"))
    upsert_device_status(temp_db_path, "noversion", True, versions=(None, None))
    with TestClient(app) as client:
        client.published = published  # type: ignore[attr-defined]
        client.db = temp_db_path  # type: ignore[attr-defined]
        yield client


def row(db, device, prot, ts=1000, cmd=5):
    return record_notification(db, device, "t", ts, "ir_rx", prot, 0, cmd, 0, "raw")


def put_script(db, name, steps):
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO scripts (name, steps_json, created_at, updated_at) VALUES (?, ?, 'x', 'x')",
        (name, json.dumps(steps)),
    )
    conn.commit()
    conn.close()


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def action(client, name, index, act, prot, addr=0, cmd=1):
    return client.post(
        f"/api/scripts/{name}/steps/{index}/prot-check",
        json={"action": act, "expected": {"prot": prot, "addr": addr, "cmd": cmd}},
    )


# --- Step actions and save rule ---


def test_t17_step_actions(api):
    put_script(api.db, "s", [ir(8, prot_check="unchecked"), ir(17, cmd=2, prot_check="unchecked"),
                             ir(7, cmd=3, prot_check="unchecked"), ir(6, cmd=4)])  # fmt: skip
    res = action(api, "s", 0, "keep", 8)
    assert res.status_code == 200
    steps = res.json()["steps"]
    assert steps[0]["prot_check"] == "kept" and steps[0]["prot"] == 8
    assert steps[1]["prot_check"] == "unchecked" and steps[1]["prot"] == 17

    res = action(api, "s", 1, "convert", 17, cmd=2)
    steps = raw_steps(api.db, "s")
    assert res.status_code == 200
    assert steps[1]["prot"] == 16 and steps[1]["prot_check"] == "converted"
    assert steps[0]["prot_check"] == "kept" and steps[2]["prot_check"] == "unchecked"

    res = action(api, "s", 2, "convert", 7, cmd=3)
    assert res.status_code == 400
    assert res.json()["detail"] == (
        "ID 7 (LG2 in 4.4.1) has no 4.7.1 value. Keep it or edit the step."
    )
    res = action(api, "s", 3, "keep", 6, cmd=4)
    assert res.status_code == 400
    assert action(api, "nope", 0, "keep", 8).status_code == 404
    assert action(api, "s", 9, "keep", 8).status_code == 404
    assert raw_steps(api.db, "s")[2]["prot_check"] == "unchecked"


def test_t28_step_mismatch(api):
    put_script(api.db, "s", [ir(8, cmd=1, prot_check="unchecked")])
    before = raw_steps(api.db, "s")
    for exp in ({"prot": 7}, {"cmd": 9}):
        body = {"prot": 8, "addr": 0, "cmd": 1, **exp}
        res = api.post("/api/scripts/s/steps/0/prot-check",
                       json={"action": "keep", "expected": body})  # fmt: skip
        assert res.status_code == 409
        assert res.json() == {"detail": "The stored step differs. Reload the script.",
                              "step_mismatch": True}  # fmt: skip
        assert raw_steps(api.db, "s") == before
    assert action(api, "s", 0, "keep", 8).status_code == 200
    assert raw_steps(api.db, "s")[0]["prot_check"] == "kept"


A = ir(8, addr=1, cmd=10, prot_check="unchecked")
B = ir(17, addr=2, cmd=20, prot_check="kept")
C = ir(8, addr=1, cmd=10, prot_check="unchecked")
D = {"type": "digital", "pin": 5, "value": 1, "delay_ms": 0}


def plain(step):
    return {k: v for k, v in step.items() if k != "prot_check"}


def save(client, steps):
    res = client.post("/api/scripts", json={"name": "s", "steps": steps, "overwrite": True})
    assert res.status_code == 200, res.text
    return [s.get("prot_check") for s in raw_steps(client.db, "s")]


@pytest.mark.parametrize(
    "case,request_steps,expected",
    [
        ("a", [plain(A), plain(B), plain(C), D], ["unchecked", "kept", "unchecked", None]),
        ("b", [{**A, "prot_check": "kept"}, B, C, D], ["unchecked", "kept", "unchecked", None]),
        ("c", [ir(5, cmd=99), plain(A), plain(B), plain(C), D],
         [None, "unchecked", "kept", "unchecked", None]),
        ("d", [plain(C)], ["unchecked"]),
        ("e", [plain(C), D, plain(B), plain(A)], ["unchecked", None, "kept", "unchecked"]),
        ("f", [{**plain(A), "prot": 7}, plain(B), plain(C), D],
         ["edited", "kept", "unchecked", None]),
        ("g", [{**plain(A), "cmd": 11}, plain(B), plain(C), D],
         ["unchecked", "kept", "unchecked", None]),
        ("h", [plain(A), plain(B), plain(C), D, ir(17, addr=2, cmd=20)],
         ["unchecked", "kept", "unchecked", None, None]),
        ("i", [plain(A), plain(B), D], ["unchecked", "kept", None]),
        ("j", [ir(5, cmd=98), plain(A), plain(B), plain(C), D],
         [None, "unchecked", "kept", "unchecked", None]),
    ],
)  # fmt: skip
def test_t18_save_rule(api, case, request_steps, expected):
    put_script(api.db, "s", [A, B, C, D])
    assert save(api, request_steps) == expected
    after = raw_steps(api.db, "s")
    assert [plain(s) for s in after] == [plain(s) for s in request_steps]


def test_t18_save_never_creates_kept(api):
    res = api.post("/api/scripts", json={"name": "n", "steps": [ir(8, prot_check="kept")]})
    assert res.status_code == 201
    assert "prot_check" not in raw_steps(api.db, "n")[0]


def test_t19_from_notifications_marks(api):
    db = api.db
    n1 = row(db, "good", 17, ts=1000)
    n2 = row(db, "noversion", 17, ts=2000)
    n3 = row(db, "noversion", 6, ts=3000)
    steps = compile_notifications_to_steps(db, [n1, n2, n3])
    assert [s.get("prot_check") for s in steps] == [None, "unchecked", None]
    res = api.post("/api/scripts/from-notifications",
                   json={"name": "fn", "notification_ids": [n1, n2, n3]})  # fmt: skip
    assert res.status_code == 201
    assert [s.get("prot_check") for s in raw_steps(db, "fn")] == [None, "unchecked", None]


# --- Confirm rules ---


def test_t20_replay_single_confirm(api):
    old = row(api.db, "noversion", 17)
    res = api.post("/api/replay/single", json={"notification_id": old, "target_device_id": "good"})
    assert res.status_code == 409
    assert res.json() == {
        "detail": "Protocol confirm required",
        "protocol_confirm_required": True,
        "items": [{"kind": "notification", "notification_id": old, "prot": 17,
                   "irremote": None, "meanings": {"4.4.1": "RC5", "4.7.1": "RC6"}}],
    }  # fmt: skip
    assert api.published == []
    res = api.post("/api/replay/single",
                   json={"notification_id": old, "target_device_id": "good",
                         "confirm_protocol": True})  # fmt: skip
    assert res.status_code == 200
    assert api.published == [("good", "sendircode?prot=17&addr=0&cmd=5&flags=0")]
    new = row(api.db, "good", 17)
    res = api.post("/api/replay/single", json={"notification_id": new, "target_device_id": "good"})
    assert res.status_code == 200
    assert len(api.published) == 2


def test_t21_replay_sequence_all_or_nothing(api):
    ids = [row(api.db, "good", 7, ts=1000), row(api.db, "noversion", 17, ts=1100),
           row(api.db, "good", 16, ts=1200)]  # fmt: skip
    body = {"notification_ids": ids, "target_device_id": "good", "max_delay_ms": 120}
    res = api.post("/api/replay/sequence", json=body)
    assert res.status_code == 409
    items = res.json()["items"]
    assert len(items) == 1 and items[0]["notification_id"] == ids[1]
    time.sleep(0.2)
    assert api.published == []
    res = api.post("/api/replay/sequence", json={**body, "confirm_protocol": True})
    assert res.status_code == 200
    assert wait_for(lambda: len(api.published) == 3)
    assert [p for _, p in api.published] == [
        "sendircode?prot=7&addr=0&cmd=5&flags=0",
        "sendircode?prot=17&addr=0&cmd=5&flags=0",
        "sendircode?prot=16&addr=0&cmd=5&flags=0",
    ]


def test_t22_script_run_confirm(api):
    put_script(api.db, "u", [ir(8, prot_check="unchecked")])
    res = api.post("/api/scripts/u/run", json={"target_device_ids": ["good"]})
    assert res.status_code == 409
    nec = {"4.4.1": "NEC", "4.7.1": "NEC2"}
    assert res.json()["items"] == [
        {"kind": "step", "script_name": "u", "step_index": 0, "prot": 8, "meanings": nec}
    ]
    time.sleep(0.1)
    assert api.published == []
    res = api.post("/api/scripts/u/run",
                   json={"target_device_ids": ["good"], "confirm_protocol": True})  # fmt: skip
    assert res.status_code == 200
    assert wait_for(lambda: len(api.published) == 1)
    assert api.published[0] == ("good", "sendircode?prot=8&addr=0&cmd=1&flags=0")
    put_script(api.db, "k", [ir(8, prot_check="kept")])
    res = api.post("/api/scripts/k/run", json={"target_device_ids": ["good"]})
    assert res.status_code == 200


def test_t23_name_conflict_409(api):
    n = row(api.db, "good", 7)
    body = {"name": "x", "notification_ids": [n]}
    assert api.post("/api/scripts/from-notifications", json=body).status_code == 201
    res = api.post("/api/scripts/from-notifications", json=body)
    assert res.status_code == 409
    assert res.json() == {"detail": "Script name already exists", "conflict": True}
    assert "protocol_confirm_required" not in res.json()


def test_t24_fields(api, test_settings):
    row(api.db, "noversion", 17)
    item = api.get("/api/notifications").json()["notifications"][0]
    fields = ["irremote", "prot_name", "version_known", "prot_two_meanings",
              "prot_meanings", "needs_confirm", "prot_label"]  # fmt: skip
    for f in fields:
        assert f in item
    sent = []
    svc = MqttService(test_settings, on_broadcast=sent.append)
    rx = {"event": "ir_rx", "prot": 17, "addr": 0, "cmd": 1}
    svc._on_message(None, None, _msg("/irdevs/b9/notification", rx))
    data = sent[-1]["data"]
    for f in fields:
        assert f in data
    assert data["prot_label"] == "17: RC5 (4.4.1) / RC6 (4.7.1) · version unknown"


def test_t31_target_check(api):
    n = row(api.db, "good", 7)
    for target, irremote in (("old441", "4.4.1"), ("noversion", None)):
        body = {"notification_id": n, "target_device_id": target}
        res = api.post("/api/replay/single", json=body)
        assert res.status_code == 409
        assert res.json()["items"] == [{
            "kind": "target", "device_id": target, "irremote": irremote,
            "detail": "The board does not report IRremote 4.7.1. Protocol numbers can be wrong.",
        }]  # fmt: skip
    assert api.published == []
    res = api.post("/api/replay/single",
                   json={"notification_id": n, "target_device_id": "old441",
                         "confirm_protocol": True})  # fmt: skip
    assert res.status_code == 200 and len(api.published) == 1

    put_script(api.db, "k", [ir(7, prot_check="kept")])
    targets = ["good", "old441", "noversion"]
    res = api.post("/api/scripts/k/run", json={"target_device_ids": targets})
    assert res.status_code == 409
    assert [i["device_id"] for i in res.json()["items"]] == ["old441", "noversion"]
    res = api.post("/api/scripts/k/run",
                   json={"target_device_ids": ["old441"], "confirm_protocol": True})  # fmt: skip
    assert res.status_code == 200
    put_script(api.db, "dig", [D])
    res = api.post("/api/scripts/dig/run", json={"target_device_ids": ["noversion"]})
    assert res.status_code == 200


# --- Report API ---


def test_t29_report_api(tmp_path, monkeypatch):
    db = str(tmp_path / "r.db")
    make_v1_db(db, scripts={"s1": [ir(8, cmd=1), ir(17, cmd=2), ir(9, cmd=3)],
                            "s2": [ir(20, cmd=4)]})  # fmt: skip
    result = migrate(db)
    monkeypatch.setattr(settings, "db_path", db)
    with TestClient(app) as client:
        body = client.get("/api/prot-check-report").json()
        assert body["backup_path"] == result.backup_path and os.path.exists(body["backup_path"])
        assert body["marked_at"]
        assert body["items"][0] == {"script_name": "s1", "step_index": 0, "prot": 8, "addr": 0,
                                    "cmd": 1, "meanings": {"4.4.1": "NEC", "4.7.1": "NEC2"},
                                    "current": "unchecked"}  # fmt: skip
        assert action(client, "s1", 0, "convert", 8, cmd=1).status_code == 200
        steps = get_script_by_name(db, "s1")["steps"]  # type: ignore[index]
        client.post("/api/scripts", json={"name": "s1", "overwrite": True,
                                          "steps": [plain(steps[0]), plain(steps[2])]})  # fmt: skip
        client.delete("/api/scripts/s2")
        current = [i["current"] for i in client.get("/api/prot-check-report").json()["items"]]
    assert current == ["converted", "step changed", "step changed", "script deleted"]

    empty = str(tmp_path / "e.db")
    init_db(empty)
    assert get_prot_check_report(empty)["backup_path"] is None
    assert get_prot_check_report(empty)["items"] == []


# --- UI and README text checks ---


def test_t25_ui_default_prot_7():
    js = (SRC / "static" / "app.js").read_text(encoding="utf-8")
    assert 'type: "sendircode", prot: 7,' in js
    assert "value=\"${step.prot ?? 7}\"" in js
    assert "prot: 8" not in js and "?? 8}" not in js


def test_t26_readme():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert '"prot": 8' not in text and "prot: 8" not in text
    for needle in ("1.1.0", "version unknown", "confirm_protocol", "protocol_confirm_required",
                   ".bak-", "schema_version", "version 3"):  # fmt: skip
        assert needle in text, needle


def test_t27_ui_strings():
    js = (SRC / "static" / "app.js").read_text(encoding="utf-8")
    html = (SRC / "static" / "index.html").read_text(encoding="utf-8")
    for needle in (
        "expected 4.7.1: protocol numbers can be wrong",
        "version unknown (firmware older than 1.1.0?)",
        "badge-version-unknown",
        "Keep as 4.7.1",
        "Convert from 4.4.1 (→",
        "Save the script first",
        "Send as stored",
        "protocol_confirm_required",
        "/api/prot-check-report",
        "step_mismatch",
    ):
        assert needle in js, needle
    # Convert is disabled when the server gives no 4.7.1 value (ID 7).
    assert "convertTo !== null" in js
    assert 'id="prot-check-report"' in html


# --- New features of origin/main (design R7): chaining, sequence, recording ---


def run_step(name, delay_ms=0):
    return {"type": "run_script", "script_name": name, "delay_ms": delay_ms}


def test_r1_run_script_checks_nested_steps(api):
    child = [ir(7, cmd=2, prot_check="kept"), ir(8, cmd=3, prot_check="unchecked")]
    put_script(api.db, "child", child)
    put_script(api.db, "parent", [ir(7, prot_check="kept"), run_step("child")])
    res = api.post("/api/scripts/parent/run", json={"target_device_ids": ["good"]})
    assert res.status_code == 409
    body = res.json()
    assert body["protocol_confirm_required"] is True
    assert body["items"] == [{"kind": "step", "script_name": "child", "step_index": 1, "prot": 8,
                              "meanings": {"4.4.1": "NEC", "4.7.1": "NEC2"}}]  # fmt: skip
    time.sleep(0.1)
    assert api.published == []
    res = api.post("/api/scripts/parent/run",
                   json={"target_device_ids": ["good"], "confirm_protocol": True})  # fmt: skip
    assert res.status_code == 200
    assert wait_for(lambda: len(api.published) == 3)
    assert api.published[2] == ("good", "sendircode?prot=8&addr=0&cmd=3&flags=0")


def test_r2_loops_are_safe(api):
    from mqtt_ir_monitor.replay import script_confirm_items

    put_script(api.db, "a", [ir(8, prot_check="unchecked"), run_step("b")])
    put_script(api.db, "b", [run_step("a"), run_step("b")])
    items = script_confirm_items(api.db, ["a", "a"])
    assert [(i["script_name"], i["step_index"]) for i in items] == [("a", 0)]
    res = api.post("/api/scripts/a/run", json={"target_device_ids": ["good"]})
    assert res.status_code == 400
    assert "Circular" in res.json()["detail"]
    assert api.published == []


def test_r3_sequence_all_or_nothing(api):
    put_script(api.db, "s1", [ir(7, cmd=1, prot_check="kept")])
    put_script(api.db, "s2", [run_step("s3")])
    put_script(api.db, "s3", [ir(17, cmd=4, prot_check="unchecked")])
    body = {"script_names": ["s1", "s2"], "target_device_ids": ["good"],
            "inter_script_delay_ms": 0}  # fmt: skip
    res = api.post("/api/scripts/run-sequence", json=body)
    assert res.status_code == 409
    items = res.json()["items"]
    assert [(i["kind"], i.get("script_name"), i.get("step_index")) for i in items] == [
        ("step", "s3", 0)
    ]
    time.sleep(0.1)
    assert api.published == []
    res = api.post("/api/scripts/run-sequence", json={**body, "confirm_protocol": True})
    assert res.status_code == 200
    assert wait_for(lambda: len(api.published) == 2)


def test_r4_sequence_target_check(api):
    put_script(api.db, "k", [ir(7, prot_check="kept")])
    put_script(api.db, "dig", [D])
    body = {"script_names": ["k"], "target_device_ids": ["good", "old441"]}
    res = api.post("/api/scripts/run-sequence", json=body)
    assert res.status_code == 409
    assert [(i["kind"], i["device_id"]) for i in res.json()["items"]] == [("target", "old441")]
    res = api.post("/api/scripts/run-sequence",
                   json={"script_names": ["dig"], "target_device_ids": ["noversion"]})  # fmt: skip
    assert res.status_code == 200
    put_script(api.db, "nest", [run_step("k")])
    res = api.post("/api/scripts/nest/run", json={"target_device_ids": ["noversion"]})
    assert res.status_code == 409
    assert res.json()["items"][0]["kind"] == "target"


def test_r5_recording_marks_old_rows(test_settings):
    from mqtt_ir_monitor.recording import RecordingEngine

    engine = RecordingEngine()
    svc = MqttService(test_settings, on_notification=engine.handle_notification)
    engine.start("b1")
    svc._on_message(None, None, _msg("/irdevs/b1/status", {"online": True}))
    for prot in (17, 6):
        rx = {"event": "ir_rx", "prot": prot, "addr": 0, "cmd": 1}
        svc._on_message(None, None, _msg("/irdevs/b1/notification", rx))
    good = {"online": True, "irremote": "4.7.1"}
    svc._on_message(None, None, _msg("/irdevs/b1/status", good))
    rx2 = {"event": "ir_rx", "prot": 17, "addr": 0, "cmd": 2}
    svc._on_message(None, None, _msg("/irdevs/b1/notification", rx2))
    marks = [s.get("prot_check") for s in engine.get_status()["steps"]]
    assert marks == ["unchecked", None, None]
    rows, _ = get_notifications(test_settings.db_path)
    assert sorted(r["irremote"] or "" for r in rows) == ["", "", "4.7.1"]
    result = engine.stop(test_settings.db_path, name="rec", save=True)
    assert [s.get("prot_check") for s in result["script"]["steps"]] == marks


def test_r6_editor_save_keeps_request_unchecked(api):
    # "Stop & Edit" sends a recording to the editor; its first save keeps the mark.
    steps = [ir(17, prot_check="unchecked"), ir(8, cmd=2, prot_check="kept"),
             ir(9, cmd=3, prot_check="converted")]  # fmt: skip
    res = api.post("/api/scripts", json={"name": "fresh", "steps": steps})
    assert res.status_code == 201
    assert [s.get("prot_check") for s in raw_steps(api.db, "fresh")] == ["unchecked", None, None]


def test_r7_marking_with_run_script_steps(db_file):
    steps = [run_step("other", delay_ms=100), ir(8), {"type": "delay", "delay_ms": 5}]
    make_v1_db(db_file, scripts={"s": steps, "other": [ir(6)]})
    init_db(db_file)
    after = raw_steps(db_file, "s")
    assert after[0] == steps[0] and after[2] == steps[2]
    assert after[1]["prot_check"] == "unchecked"
    assert raw_steps(db_file, "other") == [ir(6)]


def test_r8_new_ui_strings():
    js = (SRC / "static" / "app.js").read_text(encoding="utf-8")
    assert 'postWithProtocolConfirm("/api/scripts/run-sequence"' in js
    assert "deviceVersionSuffix(dev)" in js
    assert " · version unknown" in js
