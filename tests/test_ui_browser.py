"""Real-browser test of the dashboard (Playwright).

It loads the page from a live uvicorn server, switches the tabs, and clicks the
three recording buttons. It fails on a page error or a console error. It skips
when no browser can start (install one with `uv run playwright install chromium`).
"""

import socket
import tempfile
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from mqtt_ir_monitor import app as app_module
from mqtt_ir_monitor.config import settings

sync_api = pytest.importorskip("playwright.sync_api")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(settings, "db_path", str(Path(tmp) / "ui.db"))
    monkeypatch.setattr(settings, "mqtt_host", "127.0.0.1")
    port = _free_port()
    config = uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/api/recording/status")
            break
        except OSError:
            time.sleep(0.05)
    yield url
    srv.should_exit = True
    thread.join(timeout=5)


def _launch(p):  # type: ignore[no-untyped-def]
    attempts = [(p.chromium, {"channel": "chrome"}), (p.chromium, {}), (p.firefox, {})]
    for browser_type, opts in attempts:
        try:
            return browser_type.launch(headless=True, **opts)
        except Exception:  # noqa: BLE001
            continue
    pytest.skip("No browser for Playwright on this host.")


def _post(url: str, path: str, body: bytes = b"{}") -> None:
    req = urllib.request.Request(
        url + path, data=body, headers={"Content-Type": "application/json"}
    )
    urllib.request.urlopen(req)


def _start_recording(url: str) -> None:
    _post(url, "/api/recording/start", b'{"device_id": "tv-test-01"}')
    app_module.recording_engine.handle_notification(
        {"device_id": "tv-test-01", "event_type": "ir_rx", "prot": 7, "addr": 0, "cmd": 5,
         "flags": 0, "timestamp_ms": 1000, "irremote": "4.7.1"}  # fmt: skip
    )


def _recording_active(url: str) -> bool:
    import json

    return bool(json.loads(urllib.request.urlopen(url + "/api/recording/status").read())["active"])


def test_tabs_and_recording_buttons(server: str) -> None:
    url = server
    errors: list[str] = []
    with sync_api.sync_playwright() as p:
        browser = _launch(p)
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on(
            "console",
            lambda m: errors.append(f"console: {m.text}")
            if m.type == "error" and "favicon" not in m.text and "404" not in m.text
            else None,
        )
        page.on("dialog", lambda d: d.accept("ui-test-script"))
        page.goto(url)
        page.wait_for_timeout(800)

        # Tabs switch both ways.
        page.click("[data-tab=scripts]")
        assert page.locator("#panel-scripts").is_visible()
        assert not page.locator("#panel-monitor").is_visible()
        page.click("[data-tab=monitor]")
        assert page.locator("#panel-monitor").is_visible()
        assert not page.locator("#tab-badge-recording").is_visible()

        # Cancel / Discard
        _start_recording(url)
        page.wait_for_selector("#btn-cancel-recording", state="visible")
        assert page.locator("#tab-badge-recording").is_visible()
        page.click("#btn-cancel-recording")
        page.wait_for_selector("#btn-cancel-recording", state="hidden")
        assert not _recording_active(url)

        # Stop & Edit opens the editor with the captured step.
        _start_recording(url)
        page.wait_for_selector("#btn-stop-edit-recording", state="visible")
        page.click("#btn-stop-edit-recording")
        page.wait_for_selector("#script-editor-modal:not(.hidden)")
        assert not _recording_active(url)
        page.click("#btn-cancel-script-editor")

        # Stop & Save saves a script (the prompt gets a name) and opens the Scripts tab.
        page.click("[data-tab=monitor]")
        _start_recording(url)
        page.wait_for_selector("#btn-stop-save-recording", state="visible")
        page.click("#btn-stop-save-recording")
        page.wait_for_selector("#panel-scripts", state="visible")
        assert not _recording_active(url)
        assert "ui-test-script" in urllib.request.urlopen(url + "/api/scripts").read().decode()
        browser.close()
    assert errors == []


def test_ui_files_are_not_reused_stale(server: str) -> None:
    # A browser must check app.js/app.css on each load; a new file gets a new URL.
    index = urllib.request.urlopen(server + "/")
    html = index.read().decode()
    assert index.headers["Cache-Control"] == "no-cache"
    assert "/static/app.js?v=" in html and "/static/app.css?v=" in html
    asset = urllib.request.urlopen(server + "/static/app.js")
    assert asset.headers["Cache-Control"] == "no-cache"
    assert asset.headers["ETag"]
