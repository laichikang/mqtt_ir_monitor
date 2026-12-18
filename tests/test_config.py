"""Tests for loading settings from a .env file."""

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mqtt_ir_monitor.config import Settings, load_env_file

KEYS = [
    "MQTT_HOST",
    "MQTT_PORT",
    "MQTT_USERNAME",
    "MQTT_PASSWORD",
    "MQTT_TOPIC_PREFIX",
    "DB_PATH",
    "MAX_NOTIFICATIONS",
]
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("MQTT_IR_MONITOR_NO_DOTENV", raising=False)
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    # load_dotenv writes os.environ directly; monkeypatch.delenv only restores
    # keys that existed, so remove keys this test added.
    for key in KEYS:
        os.environ.pop(key, None)


def test_env_file_value_used(clean_env):
    (clean_env / ".env").write_text("MQTT_HOST=broker.local\nMQTT_PORT=1884\n")
    assert load_env_file() is True
    s = Settings()
    assert s.mqtt_host == "broker.local"
    assert s.mqtt_port == 1884


def test_environment_variable_wins_over_env_file(clean_env, monkeypatch):
    (clean_env / ".env").write_text("MQTT_HOST=from-file\n")
    monkeypatch.setenv("MQTT_HOST", "from-env")
    load_env_file()
    assert Settings().mqtt_host == "from-env"


def test_no_env_file_gives_code_defaults(clean_env):
    assert load_env_file() is False
    s = Settings()
    assert s.mqtt_host == "192.168.20.38"
    assert s.mqtt_port == 1883
    assert s.mqtt_username is None
    assert s.mqtt_password is None
    assert s.mqtt_topic_prefix == "/irdevs"
    assert s.db_path == "data/mqtt_ir_monitor.db"
    assert s.max_notifications == 10000


def test_env_example_lists_all_settings_keys():
    lines = (ROOT / ".env.example").read_text().splitlines()
    keys = {ln.split("=", 1)[0] for ln in lines if "=" in ln and not ln.startswith("#")}
    env_fields = {
        f.name.upper() for f in dataclasses.fields(Settings) if f.name != "min_publish_interval_ms"
    }
    assert env_fields == set(KEYS)
    assert keys == set(KEYS)


def test_env_example_matches_code_defaults(clean_env):
    (clean_env / ".env").write_text((ROOT / ".env.example").read_text())
    load_env_file()
    s = Settings()
    assert s.mqtt_host == "localhost"
    assert s.mqtt_username is None and s.mqtt_password is None
    assert s.mqtt_port == 1883 and s.max_notifications == 10000
    assert s.mqtt_topic_prefix == "/irdevs" and s.db_path == "data/mqtt_ir_monitor.db"


def test_import_of_config_loads_env_file(clean_env):
    (clean_env / ".env").write_text("MQTT_HOST=from-import\n")
    code = "from mqtt_ir_monitor.config import settings; print(settings.mqtt_host)"
    env = {k: v for k, v in os.environ.items() if k not in KEYS}
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=clean_env, env=env, capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "from-import"


def test_no_dotenv_switch_skips_env_file(clean_env, monkeypatch):
    (clean_env / ".env").write_text("MQTT_HOST=from-file\n")
    monkeypatch.setenv("MQTT_IR_MONITOR_NO_DOTENV", "1")
    assert load_env_file() is False
    assert Settings().mqtt_host == "192.168.20.38"
