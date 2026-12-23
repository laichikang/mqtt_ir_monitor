# MQTT IR Device Monitor: User Manual

This manual tells you how to install, start, and use MQTT IR Device Monitor. The app monitors ESP8266 IR boards over MQTT. It records IR keys and replays them.

This manual is for the version on `main`. Placeholders: `<user>` is the Linux user name. `<pc-ip>` is the IP address of the PC that runs the app. `***` is a password.

## Contents

- [Part 1: Setup and service](#part-1-setup-and-service)
  - [1.1 Install uv and Mosquitto](#11-install-uv-and-mosquitto)
  - [1.2 Copy the app to the PC](#12-copy-the-app-to-the-pc)
  - [1.3 Install the app](#13-install-the-app)
  - [1.4 Configure the app (`.env`)](#14-configure-the-app-env)
  - [1.5 Start the app by hand](#15-start-the-app-by-hand)
  - [1.6 Start the app at boot (systemd)](#16-start-the-app-at-boot-systemd)
  - [1.7 Update the app](#17-update-the-app)
- [Part 2: Daily use](#part-2-daily-use)
  - [2.1 The page layout](#21-the-page-layout)
  - [2.2 Monitor the devices](#22-monitor-the-devices)
  - [2.3 Read the live notifications](#23-read-the-live-notifications)
  - [2.4 Replay IR keys](#24-replay-ir-keys)
  - [2.5 Record keys from a device](#25-record-keys-from-a-device)
  - [2.6 Make and edit Action Scripts](#26-make-and-edit-action-scripts)
  - [2.7 Run Action Scripts](#27-run-action-scripts)
  - [2.8 Protocol versions and the confirm step](#28-protocol-versions-and-the-confirm-step)
  - [2.9 Change the MQTT broker (Settings dialog)](#29-change-the-mqtt-broker-settings-dialog)
- [Part 3: Troubleshooting](#part-3-troubleshooting)

---

## Part 1: Setup and service

The target PC is a clean Ubuntu 22.04 or 24.04 PC. It does not need git or a GitHub login.

### 1.1 Install uv and Mosquitto

1. Install the base packages:
   ```bash
   sudo apt update
   sudo apt install -y curl ca-certificates
   ```
2. Install uv:
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```
3. Load the new path, or open a new shell:
   ```bash
   source ~/.local/bin/env
   ```
4. Make sure that uv works:
   ```bash
   uv --version
   ```
5. Install the Mosquitto broker:
   ```bash
   sudo apt install -y mosquitto mosquitto-clients
   ```
6. Let the boards on the LAN connect to the broker:
   ```bash
   sudo tee /etc/mosquitto/conf.d/anonymous.conf >/dev/null <<'EOT'
   listener 1883 0.0.0.0
   allow_anonymous true
   EOT
   ```
7. Start the broker at boot:
   ```bash
   sudo systemctl enable --now mosquitto
   ```
8. Restart the broker:
   ```bash
   sudo systemctl restart mosquitto
   ```
9. If `ufw` is active, open the broker port:
   ```bash
   sudo ufw allow 1883/tcp
   ```
10. Test the broker. In terminal 1, run:
   ```bash
   mosquitto_sub -h <pc-ip> -t '/irdevs/#' -v
   ```
11. In terminal 2, run:
    ```bash
    mosquitto_pub -h <pc-ip> -t /irdevs/test -m hello
    ```
12. Make sure that terminal 1 shows `/irdevs/test hello`.

Notes:
- uv installs to `~/.local/bin`. `uv sync` downloads its own Python 3.11 or newer.
- Use only one `listener 1883` line in all Mosquitto files. If not, the broker does not start.
- With anonymous access, all devices on the LAN can send IR commands. Use a trusted LAN only. Do not forward port 1883 on the router.

### 1.2 Copy the app to the PC

Do these steps on a PC that has git and the repository.

1. Get the latest `main`:
   ```bash
   git fetch origin
   ```
2. Make an archive from `origin/main`:
   ```bash
   git archive --format=tar.gz --prefix=mqtt_ir_monitor/ -o ~/mqtt_ir_monitor.tar.gz origin/main
   ```
3. Copy the archive to the target PC:
   ```bash
   scp ~/mqtt_ir_monitor.tar.gz <user>@<pc-ip>:~
   ```

Note: `git archive` takes only committed files. The archive includes `uv.lock`, so the package versions are the same on all PCs.

### 1.3 Install the app

Do these steps on the target PC.

1. Extract the archive:
   ```bash
   tar xzf ~/mqtt_ir_monitor.tar.gz -C ~
   ```
2. Go to the app folder:
   ```bash
   cd ~/mqtt_ir_monitor
   ```
3. Install the packages from the lock file:
   ```bash
   uv sync --frozen --no-dev
   ```

The packages go into `~/mqtt_ir_monitor/.venv`.

### 1.4 Configure the app (`.env`)

1. In the app folder, copy the example file:
   ```bash
   cp .env.example .env
   ```
2. Open `.env` in an editor, for example `nano .env`.
3. Set `MQTT_HOST` to the broker address. If the broker runs on the same PC, use `localhost`.
4. Change the other settings only if necessary.
5. Save the file.

The 7 settings:

| Setting | Default in the code | Meaning |
| :--- | :--- | :--- |
| `MQTT_HOST` | a LAN IP of the development network | Host name or IP of the MQTT broker. Always set it on a new PC. |
| `MQTT_PORT` | `1883` | Port of the MQTT broker. |
| `MQTT_USERNAME` | empty | MQTT user name. Keep it empty for anonymous access. |
| `MQTT_PASSWORD` | empty | MQTT password. Keep it empty for anonymous access. |
| `MQTT_TOPIC_PREFIX` | `/irdevs` | Root topic of the IR boards. |
| `DB_PATH` | `data/mqtt_ir_monitor.db` | SQLite database file, relative to the start folder. |
| `MAX_NOTIFICATIONS` | `10000` | Maximum number of notification rows that the app keeps. |

The app reads each setting in this order. The first value that it finds is used:

1. An environment variable (for example `MQTT_HOST=localhost` on the command line, or a systemd value).
2. The same key in `.env`.
3. The default in the code.

Rules for `.env`:
- The app reads `.env` from the folder where it starts. Always start the app in the app folder.
- Put a value that has `$`, `#`, quotes, or spaces in single quotes. Example: `MQTT_PASSWORD='***'`. Then the app and systemd read the same value.
- Do not commit `.env` to git. It can hold a password.
- `.env.example` and `.env` are hidden files. Use `ls -a` to see them.

### 1.5 Start the app by hand

1. Go to the app folder:
   ```bash
   cd ~/mqtt_ir_monitor
   ```
2. Start the app:
   ```bash
   uv run --no-dev uvicorn mqtt_ir_monitor.app:app --host 0.0.0.0 --port 8000
   ```
3. On a PC in the same LAN, open `http://<pc-ip>:8000` in a web browser.
4. To stop the app, push `Ctrl+C` in the terminal.

On each ESP8266 board, set the MQTT broker address to the broker IP (for example `<pc-ip>`).

Security: the page has no login. All devices on the LAN can open it, send IR keys, and delete the history. Use a trusted LAN only. Do not forward port 8000 on the router.

### 1.6 Start the app at boot (systemd)

1. Make the unit file:
   ```bash
   sudo nano /etc/systemd/system/mqtt_ir_monitor.service
   ```
2. Put this text in the file. Replace `<user>` with your Linux user name:
   ```ini
   [Unit]
   Description=MQTT IR Device Monitor
   After=network-online.target mosquitto.service
   Wants=network-online.target

   [Service]
   User=<user>
   WorkingDirectory=/home/<user>/mqtt_ir_monitor
   EnvironmentFile=/home/<user>/mqtt_ir_monitor/.env
   ExecStart=/home/<user>/mqtt_ir_monitor/.venv/bin/uvicorn mqtt_ir_monitor.app:app --host 0.0.0.0 --port 8000
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```
3. Save the file.
4. Load the new unit:
   ```bash
   sudo systemctl daemon-reload
   ```
5. Start the service now and at each boot:
   ```bash
   sudo systemctl enable --now mqtt_ir_monitor
   ```
6. Look at the service state:
   ```bash
   systemctl status mqtt_ir_monitor --no-pager
   ```
7. Read the service log:
   ```bash
   journalctl -u mqtt_ir_monitor -n 50 --no-pager
   ```

Rules for the unit file:
- Use absolute paths only. systemd does not expand `~`.
- `User=` must be a real user on this PC. Use the output of `whoami`.
- `WorkingDirectory=` must be the app folder. The app finds `.env` and `data/` there.
- A value in `Environment=` or `EnvironmentFile=` has priority over the same key that the app reads from `.env`.

### 1.7 Update the app

The `data/` folder holds the database: all notifications and Action Scripts. Keep it.

1. Make a new archive from `origin/main` (section 1.2).
2. Copy the archive to the PC (section 1.2).
3. Stop the service:
   ```bash
   sudo systemctl stop mqtt_ir_monitor
   ```
4. Remove the backup folder of the last update, if it exists:
   ```bash
   rm -rf ~/mqtt_ir_monitor.old
   ```
5. Rename the app folder. The old folder is your backup:
   ```bash
   mv ~/mqtt_ir_monitor ~/mqtt_ir_monitor.old
   ```
6. Extract the new archive:
   ```bash
   tar xzf ~/mqtt_ir_monitor.tar.gz -C ~
   ```
7. Copy the `data/` folder into the new app folder:
   ```bash
   cp -a ~/mqtt_ir_monitor.old/data ~/mqtt_ir_monitor/
   ```
8. Copy `.env` into the new app folder:
   ```bash
   cp ~/mqtt_ir_monitor.old/.env ~/mqtt_ir_monitor/
   ```
9. Go to the app folder:
   ```bash
   cd ~/mqtt_ir_monitor
   ```
10. Install the new packages:
    ```bash
    uv sync --frozen --no-dev
    ```
11. Compare `.env` with the new `.env.example`. Add the new settings, if there are new settings.
12. Start the service:
    ```bash
    sudo systemctl start mqtt_ir_monitor
    ```
13. Read the log and make sure that there is no error (section 1.6, step 7).

Notes:
- The new folder has only the files of the new version. Files that the new version removed do not stay.
- `~/mqtt_ir_monitor.old` keeps the old version, its `data/`, and its `.env` until the next update.
- If the database has data, the app writes a backup before a database update: `<DB_PATH>.bak-<YYYYmmddTHHMMSSZ>`. The backup is next to the database.
- If the database update fails, the app does not start. The database does not change.

**Restore the database backup:**
1. Stop the service:
   ```bash
   sudo systemctl stop mqtt_ir_monitor
   ```
2. Copy the `.bak-*` file over the database file.
3. Remove the `-wal` file next to the database file, if it exists.
4. Remove the `-shm` file next to the database file, if it exists.
5. Start the service:
   ```bash
   sudo systemctl start mqtt_ir_monitor
   ```

---

## Part 2: Daily use

Open `http://<pc-ip>:8000` in a web browser. You do not need a login.

### 2.1 The page layout

- **Top bar**: the broker state (`Connected` or `Disconnected`), the broker address, and the **⚙ Settings** button.
- **Registered Devices**: one card for each board. The counters show `Online: <n>` and `Total: <n>`.
- **Tabs**: **Live Monitor** and **Action Scripts**.
  - The **Live Monitor** tab badge shows the number of notifications. It shows `REC` during a recording.
  - The **Action Scripts** tab badge shows the number of saved scripts. It shows `Running` during a script run.
- You can open a tab directly: `http://<pc-ip>:8000/#monitor` or `http://<pc-ip>:8000/#scripts`.

All data updates live. You do not need to reload the page.

### 2.2 Monitor the devices

Each card in **Registered Devices** shows:
- The device ID and the state badge `ONLINE` or `OFFLINE`.
- `Seen:` the time of the last message (UTC).
- `Msgs:` the number of notifications from the board.
- `fw <version> · IRremote <version>`: the firmware and IRremote versions of the board.

To show the notifications of one board only:
1. Click the device card. The **Device:** filter changes to that board.
2. To show all boards again, click the same card again.

A board appears in the list when it sends its first status message. A board that disconnects becomes `OFFLINE`.

### 2.3 Read the live notifications

Use the **Live Monitor** tab. The notification table shows new events at once. The columns are **Time (UTC)**, **Device**, **Event**, **Protocol**, **Addr**, **Cmd**, **Flags**, and **Action**.

To filter the table:
1. In **Device:**, select a board, or **All Devices**.
2. In **Event:**, select **ir_rx**, **ir_tx**, **reply**, **other**, or **All Events**.
3. Select **Hide protocol-2 noise** to hide the protocol 2 rows. This box is selected by default.

To delete the history:
1. Click **Clear History**.
2. In the browser dialog, click **OK**.
   - If a device filter is set, the app deletes the rows of that board only.
   - If not, the app deletes all notification rows.

The app keeps the newest `MAX_NOTIFICATIONS` rows (default 10,000). It deletes older rows automatically.

### 2.4 Replay IR keys

Replay sends a recorded IR key again from a board that you select.

**Replay one key:**
1. In **Target Device:**, select the board that sends the key.
2. In the table, find the row of the key.
3. Click **Replay** in the **Action** column of that row.

**Replay a sequence of keys:**
1. In **Target Device:**, select the board that sends the keys.
2. Select the check box of each row to replay. To select all visible rows, use the check box in the table header.
3. In **Speed:**, set a value from `0.1` to `5.0` (`1.0` is the recorded speed).
4. Click **▶ Replay Selected (<n>)**.
5. Look at the progress bar and the status text below the toolbar.
6. To stop the replay, click **⏹ Cancel Replay**.

Notes:
- The replay keeps the time between the keys, divided by the speed. A pause longer than 5 seconds becomes 5 seconds.
- The app waits at least 120 ms between two sends to the same board.
- The **Replay** button appears only on rows with protocol, address, and command values.

### 2.5 Record keys from a device

Live recording catches the IR keys that a board receives, with the exact time between them. It saves them as an Action Script.

1. Open the **Live Monitor** tab.
2. In **Record Input Device:**, select the board that receives the keys.
3. Optional: select **Include ir_tx** to also record the keys that the board sends.
4. Click **⏺ Start Recording**. The bar shows `REC`, the device ID, the timer, and `<n> step(s)`.
5. Push the keys on the remote control.
6. Stop the recording with one of these buttons:
   - **💾 Stop & Save**: a browser dialog asks for a script name. Do steps 7 to 9.
   - **✏ Stop & Edit**: the **Action Script Editor** opens with the steps. Edit and save the script (section 2.6).
   - **✕ Cancel / Discard**: the app deletes the recorded steps.
7. Type a name in the browser dialog.
8. Click **OK**. The app saves the script.
9. If the name is already used, the dialog `Script "<name>" already exists. Overwrite it?` opens. Click one of these buttons:
   - **OK**: the app overwrites the old script.
   - **Cancel**: the app keeps the old script.

### 2.6 Make and edit Action Scripts

An Action Script is a named list of steps. Use the **Action Scripts** tab.

**Make a script from notifications:**
1. In the **Live Monitor** tab, select the rows of the keys.
2. Click **💾 Save as Script**.
3. Type a name in the browser dialog.
4. Click **OK**.

**Make a new script:**
1. In the **Action Scripts** tab, click **+ New Script**. The **New Action Script** editor opens.
2. In **Script Name:**, type a name.
3. Click **+ Add Step** for each step.
4. For each step, select the type and type the values (see the table below).
5. Use **↑** and **↓** to move a step. Use **✕** to delete a step.
6. Click **Save Script**.

To close the editor without a save, click **Cancel**.

**Edit a script:**
1. In the script list, click **Edit** on the script.
2. Change the steps in the **Edit Script: <name>** editor.
3. Click **Save Script**.

Step types:

| Type | Fields | What the step does |
| :--- | :--- | :--- |
| `sendircode` | `prot`, `addr`, `cmd`, `flags`, `delay_ms` | Sends one IR key. `prot` is the IRremote 4.7.1 protocol ID (for example `7` is NEC). |
| `digital` | `pin`, `val` (`0 (LOW)` or `1 (HIGH)`), `delay_ms` | Sets a digital pin of the board. |
| `clearkeydetail` | `delay_ms` | Clears the last key data on the board. |
| `replaylast` | `delay_ms` | Sends the last received key again. |
| `delay` | `delay_ms` | Waits for the given time. |
| `run_script` | `script`, `delay_ms` | Runs another saved script. The app stops a script that calls itself, a missing script, or more than 10 levels. |

`delay_ms` is the wait time in milliseconds before the step.

**Export, import, and delete:**
1. To save a script as a file, click **Export JSON**. The browser downloads `<name>.json`.
2. To load a script file, click **Import JSON** and select a `.json` file.
3. To delete a script, click **Delete**. Then click **OK** in the dialog `Delete action script "<name>"?`.

### 2.7 Run Action Scripts

Use the **Action Scripts** tab.

**Run one script:**
1. In **Run Targets (concurrent):**, select the check box of each board that runs the script.
2. In the script list, click **▶ Run** on the script.
3. Look at the progress bar and the status text.
4. To stop the run, click **⏹ Stop**.

**Run some scripts in a sequence:**
1. In **Run Targets (concurrent):**, select the target boards.
2. Select the check box of each script in the run order. Each script shows its number (`#1`, `#2`, ...).
3. In **Inter-script delay (ms):**, set the wait time between two scripts. The default is `500`.
4. Click **▶ Run Selected in Sequence (<n>)**.
5. To stop the run, click **⏹ Stop**.

All selected boards run the scripts at the same time. The app waits at least 120 ms between two sends to the same board.

### 2.8 Protocol versions and the confirm step

All boards must use IRremote **4.7.1** (firmware `1.1.0` or later). IRremote 4.4.1 used other numbers for some protocols. When the app does not know the version, some protocol numbers have two meanings.

**Board version marks** (in the device card):
- `fw <v> · IRremote 4.7.1`: correct. No mark.
- `version unknown (firmware older than 1.1.0?)`: the board does not send its version.
- `IRremote <v>, expected 4.7.1: protocol numbers can be wrong` (red): the board uses another IRremote version.

The device lists in the selectors show the same mark: ` · version unknown` or ` · IRremote <v> (expected 4.7.1)`.

**The `version unknown` mark in the table:**
- A row from a board that does not report `4.7.1` shows the `version unknown` badge in the **Protocol** column.
- If the number has two meanings, the label shows both names. Example: `17: RC5 (4.4.1) / RC6 (4.7.1) · version unknown`.

**The confirm step before a send:**
The app sends nothing and opens the **Protocol confirm required** dialog in these cases:
- A selected row has a number with two meanings and no `4.7.1` version.
- A script step has the mark `not checked`. This also applies to scripts that a `run_script` step runs.
- A target board does not report IRremote `4.7.1`, and the run has a `sendircode` step.

To answer the dialog:
1. Read the list. It shows each row, script step, or board with the problem.
2. Click **Send as stored** to send the stored values with no change.
3. Click **Cancel** to send nothing.

A run is all or nothing. If you click **Cancel**, the app sends no step.

**Check a marked script step:**
At the update to IRremote 4.7.1, the app marked each saved `sendircode` step with a number of two meanings. A marked step shows a yellow box in the editor.
1. Open the script with **Edit**.
2. Find the step with the yellow box.
3. Click one action:
   - **Keep as 4.7.1**: the number is correct for 4.7.1. The mark becomes `kept`.
   - **Convert from 4.4.1 (→ <n>)**: the number is a 4.4.1 number. The app changes it to the 4.7.1 number. The mark becomes `converted`.
4. If the actions are disabled and the box shows `Save the script first`, click **Save Script**. Then open the script again.

Notes:
- ID 7 (LG2 in 4.4.1) has no 4.7.1 value. For it, the convert action shows `(→ none)` and is disabled. Keep the step or edit it.
- If you change `prot` by hand on a marked step, the mark becomes `edited`.
- A recording from a board that does not report `4.7.1` also marks such steps.
- The **Protocol check report** below the script list shows each marked step and its **Current mark**.

### 2.9 Change the MQTT broker (Settings dialog)

You can change the broker while the app runs. You do not need to restart the app.

1. Click **⚙ Settings** in the top bar. The **MQTT Broker Configuration** dialog opens.
2. In **Broker Host:**, type the host name or IP.
3. In **Port:**, type the port (usually `1883`).
4. Optional: type **Username (Optional):** and **Password (Optional):**. Keep them empty for anonymous access.
5. Click **Save & Reconnect**.
6. Make sure that the top bar shows `Connected` and the new address.

To close the dialog with no change, click **Cancel**.

Note: this change does not write `.env`. After a restart, the app uses the `.env` value again. To keep the change, also edit `.env` (section 1.4).

---

## Part 3: Troubleshooting

To read the app log, run `journalctl -u mqtt_ir_monitor -n 50 --no-pager`.

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `systemctl status` shows `status=217/USER`. | The `User=` value in the unit is not a user on this PC. | Set `User=` to the output of `whoami`. Run `sudo systemctl daemon-reload`, then `sudo systemctl restart mqtt_ir_monitor`. |
| `systemctl status` shows `status=200/CHDIR`. | The `WorkingDirectory=` folder does not exist, or it uses `~`. | Set the absolute path of the app folder, for example `/home/<user>/mqtt_ir_monitor`. Reload and restart. |
| `systemctl status` shows `status=203/EXEC`. | The `ExecStart=` file does not exist or is not absolute. Often `uv sync` was not done, so `.venv` is missing. | Run `uv sync --frozen --no-dev` in the app folder. Make sure that `/home/<user>/mqtt_ir_monitor/.venv/bin/uvicorn` exists. Reload and restart. |
| The top bar shows `Disconnected`. No device appears. | The app cannot connect to the broker. The `MQTT_HOST` value is wrong, the broker is stopped, or a firewall blocks port 1883. | Check `MQTT_HOST` in `.env` and in the unit. Run `sudo systemctl status mosquitto`. Test with `mosquitto_sub` (section 1.1). Open the port with `sudo ufw allow 1883/tcp`. |
| The app connects to an old or unknown broker address. | `MQTT_HOST` is not set, so the app uses the code default. Or an environment variable has priority over `.env`. | Set `MQTT_HOST` in `.env`. Look for `Environment=` lines in the unit and for `export MQTT_HOST` in the shell. |
| `cp: cannot stat '.env.example'`. | `.env.example` is a hidden file, or the copy of the app is too old. | Run `ls -a` in the app folder. If the file is missing, make a new archive from `origin/main` (section 1.2). |
| The password does not work, but it is correct. | The value has `$`, `#`, quotes, or spaces and has no single quotes. | Write it in single quotes in `.env`: `MQTT_PASSWORD='***'`. Restart the app. |
| The page does not open from another PC. The app runs. | `ufw` blocks port 8000, or the app listens on `127.0.0.1` only. | Run `sudo ufw allow 8000/tcp`. Make sure that the start command has `--host 0.0.0.0`. |
| A board stays `OFFLINE` or does not appear. | The board uses another broker address or topic prefix. | Set the broker address on the board to the broker IP. Make sure that `MQTT_TOPIC_PREFIX` is the same as on the board. |
| The **Protocol confirm required** dialog opens. | A protocol number has two meanings, or a target board does not report IRremote 4.7.1. | Read section 2.8. Update the board firmware to `1.1.0` or later. Check the marked script steps. |
| An alert shows `Please choose a target device first.` or `Please select at least one target device in the Action Scripts panel.` | No target board is selected. | Select a board in **Target Device:** or in **Run Targets (concurrent):**. |
| The log shows `Failed to load environment files`. | `.env` is missing, or the `EnvironmentFile=` path is wrong. | Run `cp .env.example .env` in the app folder and set the values (section 1.4). Check the path in the unit. Reload and restart. |
| The app does not start after an update. The log shows `backup failed` or a database error. | The database update failed. The database did not change. | Read the log. Fix the cause, for example disk space. Restart the app. To go back, restore the backup (section 1.7). |
| The log shows `database schema version <n> is newer than this program`. | An older app version opens a database of a newer version. | Install the newer app version (section 1.7). |
