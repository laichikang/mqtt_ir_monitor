# MQTT IR Device Monitor & Replay Web App

A web dashboard and backend service to monitor MQTT brokers for registered `esp8266_ir_remote_simulator` devices, record timestamped notifications in SQLite, and replay single or multi-event timed IR sequences to any online device.

**User manual:** [`docs/USER_MANUAL.md`](docs/USER_MANUAL.md) gives the setup, service, daily-use, and troubleshooting steps.

## Features

- **MQTT Protocol Integration**:
  - Subscribes to `<prefix>/+/status` for retained device status (LWT: `{"online": false}`).
  - Subscribes to `<prefix>/+/notification` for JSON IR events (`ir_rx`, `ir_tx`) and command replies.
  - Publishes `sendircode?prot=<p>&addr=<a>&cmd=<c>&flags=<f>` to `<prefix>/<target_device_id>/events`.
  - Enforces minimum 120 ms pacing interval between consecutive publications to prevent microcontroller queue overflows (ADR-007).
- **SQLite Persistence & Auto-Pruning**:
  - Automatically records all events and maintains device registry and notification counts.
  - Automatically prunes database to keep the most recent `MAX_NOTIFICATIONS` rows (default 10,000).
- **REST & Real-Time WebSocket API**:
  - Live WebSocket (`/ws`) broadcasting broker connection updates, device status changes, new notifications, and replay progress.
  - REST endpoints for querying filtered notifications, clearing history, single replay, sequence replay, and runtime MQTT settings re-configuration.
- **Vanilla HTML/CSS/JS Web Dashboard**:
  - Top Bar with live broker connection indicator, address, and runtime settings modal.
  - Registered Devices panel with online/offline badges, last seen timestamps, and message counts (clicking filters the notification feed).
  - Notifications panel with multi-field filtering (Device, Event type, Hide protocol-2 noise), selectable rows, and individual Replay buttons.
  - Replay Toolbar supporting target device selection, speed control (`0.1x` to `5.0x`), batch replay of selected events with preserved timing intervals, and live progress display with cancellation support.

## Installation

Ensure Python 3.11+ and `uv` are installed.

```bash
cd ~/projects/mqtt_ir_monitor
uv sync
```

## Running the Application

Start the web server using `uv run uvicorn`:

```bash
uv run uvicorn mqtt_ir_monitor.app:app --host 0.0.0.0 --port 8000 --reload
```

Open your browser at `http://localhost:8000`.

## Configuration

Copy the example file and edit it:

```bash
cp .env.example .env
```

At start, the app reads `.env` from the current working folder. A missing `.env` is not an error. `.env` is in `.gitignore`; do not commit it.

The app takes each setting in this order:

1. An environment variable (for example `export MQTT_HOST=...`).
2. The same key in `.env`.
3. The code default (table below).

Put a value that has `$`, `#`, quotes, or spaces in single quotes (for example `MQTT_PASSWORD='***'`). Then python-dotenv and systemd read the same value.

To run the app as a systemd service, use the same file:

```ini
[Service]
WorkingDirectory=/opt/mqtt_ir_monitor
EnvironmentFile=/opt/mqtt_ir_monitor/.env
ExecStart=/opt/mqtt_ir_monitor/.venv/bin/uvicorn mqtt_ir_monitor.app:app --host 0.0.0.0 --port 8000
```

Settings:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MQTT_HOST` | `192.168.20.38` | MQTT broker hostname or IP |
| `MQTT_PORT` | `1883` | MQTT broker port |
| `MQTT_USERNAME` | (None) | MQTT username |
| `MQTT_PASSWORD` | (None) | MQTT password |
| `MQTT_TOPIC_PREFIX` | `/irdevs` | Root topic prefix |
| `DB_PATH` | `data/mqtt_ir_monitor.db` | SQLite database file location |
| `MAX_NOTIFICATIONS`| `10000` | Maximum rows retained in notifications table |

You can also update the MQTT broker host, port, and credentials dynamically at runtime via the web UI Settings dialog (`⚙ Settings`) or the `/api/settings/mqtt` API without restarting the application.

## Running Tests and Local Checks

Run the automated test suite:

```bash
uv run pytest
```

Run code formatting and linting:

```bash
uv run ruff check
```

Run type checking:

```bash
uv run mypy src
```

## REST API Summary

- `GET /` — Serve web dashboard.
- `GET /api/devices` — List registered devices and broker status.
- `GET /api/notifications` — List notifications with filters (`device_id`, `event_type`, `hide_noise`, `limit`, `offset`).
- `DELETE /api/notifications` — Clear history (optional `device_id`).
- `POST /api/replay/single` — Replay single IR notification (`{"notification_id": int, "target_device_id": str}`).
- `POST /api/replay/sequence` — Replay sequence preserving timestamp deltas (`{"notification_ids": [int], "target_device_id": str, "speed": float, "max_delay_ms": int}`).
- `POST /api/replay/cancel` — Cancel active sequence replay.
- `GET /api/settings/mqtt` — Get current broker settings.
- `POST /api/settings/mqtt` — Update broker settings and reconnect live.
- `GET /api/scripts` — List all saved Action Scripts.
- `GET /api/scripts/{name}` — Fetch a saved Action Script by name.
- `POST /api/scripts` — Create or overwrite a named Action Script (returns HTTP 409 on name conflict unless `overwrite: true`).
- `POST /api/scripts/from-notifications` — Compile selected IR notifications into a named Action Script with timestamp deltas.
- `DELETE /api/scripts/{name}` — Delete a saved Action Script.
- `POST /api/scripts/{name}/run` — Execute a saved Action Script (recursively resolving any nested `run_script` steps) concurrently across multiple target devices with per-device 120 ms minimum pacing.
- `POST /api/scripts/run-sequence` — Execute multiple saved Action Scripts in sequence (`{"script_names": [str], "target_device_ids": [str], "speed": float, "inter_script_delay_ms": int}`) concurrently across target devices.
- `GET /api/recording/status` — Get current live device recording state (`active`, `device_id`, `include_tx`, `hide_noise`, `started_at`, `elapsed_ms`, `step_count`, `steps`).
- `POST /api/recording/start` — Start live recording for an assigned input device (`{"device_id": str, "include_tx": bool, "hide_noise": bool}`).
- `POST /api/recording/stop` — Stop recording and either save as a named Action Script (`save: true`, returns HTTP 409 on name conflict unless `overwrite: true`) or return captured steps without saving (`save: false`).
- `POST /api/recording/cancel` — Stop recording and discard all captured steps.
- `POST /api/scripts/{name}/steps/{index}/prot-check` — Keep or convert one marked step (see "Protocol IDs").
- `GET /api/prot-check-report` — The report of the one-time step marking.
- `WS /ws` — Real-time event push stream (`broker_status`, `device_update`, `notification`, `replay_status`, `script_status`, `recording_status`).

## Live Device Recording

Live Device Recording lets you assign an input device (`<device id>`), capture incoming IR events in real time with exact millisecond delays between steps, and save them as an Action Script:

1. Select an input device in the **Record Input Device** dropdown (optionally check **Include ir_tx**).
2. Click **Start Recording** and trigger IR commands on the device.
3. Click **Stop & Save** to save directly as a named Action Script, **Stop & Edit** to inspect/edit the captured steps in the visual Script Editor first, or **Cancel / Discard** to abort.

## Action Scripts

Action Scripts let you save, edit, export/import, and replay ordered device action sequences across one or more devices concurrently.

Supported step types:
- `sendircode`: `{"type": "sendircode", "prot": 7, "addr": 0, "cmd": 12, "flags": 0, "delay_ms": 0}` (`prot` is the IRremote 4.7.1 ID; 7 is NEC)
- `digital`: `{"type": "digital", "pin": 5, "value": 1, "delay_ms": 0}`
- `clearkeydetail`: `{"type": "clearkeydetail", "delay_ms": 0}`
- `replaylast`: `{"type": "replaylast", "delay_ms": 0}`
- `delay`: `{"type": "delay", "delay_ms": 500}`
- `run_script`: `{"type": "run_script", "script_name": "wifi_setting", "delay_ms": 0}` (recursively resolved before execution; detects missing scripts, circular references, and nesting depth > 10)

In the web dashboard:
- Select notifications and click **Save as Script** to convert them into a named `sendircode` script.
- Use the **Action Scripts** panel to create, visually edit (including `run_script` steps), export/import JSON, delete, run individual scripts, or check multiple scripts and click **Run Selected in Sequence** with a configurable inter-script delay.

## Protocol IDs (IRremote 4.7.1)

The `prot` value is the IRremote `decode_type_t` number. All boards must use IRremote **4.7.1** (firmware `1.1.0` or later). Examples: `7` NEC, `16` RC5, `17` RC6, `19` SAMSUNG, `23` SONY.

IRremote 4.4.1 used other numbers for IDs 7 to 29 (for example `8` was NEC in 4.4.1 and is NEC2 in 4.7.1). IDs 31 and 32 do not exist in 4.4.1. These IDs have **two meanings** when the version is not known.

### Board version
- Firmware `1.1.0` and later sends `{"online":true,"fw":"1.1.0","irremote":"4.7.1"}` as its retained status. The device list shows `fw <v> · IRremote <v>`.
- A board that reports another IRremote version shows a red warning. A board with no version shows `version unknown (firmware older than 1.1.0?)`.
- Each new notification row stores the `irremote` value of its board at receive time.

### The `version unknown` mark
- A row from a board that does not report `4.7.1` shows a `version unknown` badge. For an ID with two meanings, the label shows both names, for example `17: RC5 (4.4.1) / RC6 (4.7.1) · version unknown`.
- `/api/notifications` items and `/ws` `notification` messages have `irremote`, `prot_name`, `version_known`, `prot_two_meanings`, `prot_meanings`, `needs_confirm`, and `prot_label`. The firmware `prot_name` is stored but not used for the label.

### Confirm before a send (`confirm_protocol`)
`POST /api/replay/single`, `POST /api/replay/sequence`, `POST /api/scripts/{name}/run`, and `POST /api/scripts/run-sequence` send nothing and return HTTP 409 when an item needs a confirm:
- a selected row with an ID of two meanings and no `4.7.1` version,
- a script step with the mark `unchecked`, also in each script that a `run_script` step runs (nested scripts) and in each script of a sequence (the item names the script that holds the step and its index in that script),
- a target board that does not report IRremote `4.7.1` (only when the run sends a `sendircode` step).

A run or a sequence is all or nothing: on a 409, no step is sent.

```json
{"detail": "Protocol confirm required", "protocol_confirm_required": true,
 "items": [{"kind": "notification", "notification_id": 12, "prot": 17, "irremote": null,
            "meanings": {"4.4.1": "RC5", "4.7.1": "RC6"}}]}
```

Send again with `"confirm_protocol": true` to send the stored values unchanged. The script name conflict 409 has `"conflict": true` instead. The web UI shows a dialog with "Send as stored" and "Cancel".

### Step marks
- At the first start of this version, each saved `sendircode` step with an ID of two meanings gets `"prot_check": "unchecked"`. No `prot` value changes.
- In the script editor, a marked step shows a yellow box with two actions:
  - **Keep as 4.7.1**: the mark becomes `kept`.
  - **Convert from 4.4.1 (→ p−1)**: `prot` becomes the 4.7.1 ID of the same protocol, and the mark becomes `converted`. ID 7 (LG2 in 4.4.1) has no 4.7.1 value: keep it or edit the step.
- Save the script before you use an action. An action needs the stored step values (`expected`); a different stored step gives 409 with `step_mismatch`.
- Live Device Recording marks a step `unchecked` when its row comes from a board that does not report `4.7.1` and the ID has two meanings. **Stop & Save** keeps the marks. **Stop & Edit** keeps them on the first save.
- A change of `prot` by hand on a marked step sets the mark `edited`. The server sets the marks on each save by step values; it ignores `prot_check` in the request.
- The Scripts panel shows the report (`GET /api/prot-check-report`) with the current mark of each marked step.

### Database update and backup
- The `schema_version` table records all schema changes. Version 1 is the first schema; version 2 adds the board versions and the step marks.
- Before the update to version 2, the program writes a backup next to the database: `<DB_PATH>.bak-<YYYYmmddTHHMMSSZ>` (only when the database has scripts or notifications). If the update fails, the database does not change and the program does not start.
- To restore: stop the service, then copy the `.bak-*` file over the database file (and remove the `-wal` and `-shm` files next to it).
- A database with a newer schema version stops the start with an error.
- The screen-conditions branch must add its changes as version 3 in this table after a rebase. Do not run the old screen-conditions branch on a database that this version changed: it does not know version 2.
