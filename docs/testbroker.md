# Test broker

`testbroker/` contains a local Mosquitto 2.1.4 (`eclipse-mosquitto:2.1.4-alpine`, same version as production) with Classic ACL for development and demonstration.

| File | Content |
|---|---|
| `mosquitto.conf` | One plain listener, password file, ACL file, debug logging |
| `acl` | Rules for admin, tasmofleet, homeassistant, viewer and Tasmota devices (`%u`, plus FallbackTopic and discovery per device) |
| `config.yaml`, `cases.yaml` | Matching configuration and cases |
| `compose.yaml`, `setup.sh` | Docker setup; `setup.sh` creates the password file and (re)starts the broker |

Prerequisites: Docker with the compose plugin, and the package installed in a virtual environment in the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

The `mqtt-acl-verify` command is only available while the venv is active. In a new shell, run `. .venv/bin/activate` again (from `testbroker/`: `. ../.venv/bin/activate`), or call it directly as `../.venv/bin/mqtt-acl-verify`.

Start the broker and run the cases:

```sh
cd testbroker
./setup.sh                    # first run creates passwd; all users get password "test"

export MQTT_ADMIN_PASSWORD=test MQTT_PW_KITCHEN=test MQTT_PW_LIVINGROOM=test \
       MQTT_PW_TASMOFLEET=test MQTT_PW_HOMEASSISTANT=test MQTT_PW_VIEWER=test \
       MQTT_PW_UNKNOWN=wrong
../.venv/bin/mqtt-acl-verify run -c config.yaml -t cases.yaml

docker compose logs mosquitto > broker.log
../.venv/bin/mqtt-acl-verify inventory broker.log -p -u
```

The examples call the command from the venv directly, so they also work in a new shell. With an activated venv, plain `mqtt-acl-verify` works as well.

Expected: `25 cases: 25 passed, 0 failed, 0 errors` (exit code 0).

`ha-receive-filedownload` checks a deny rule: Home Assistant may read `stat/#`, but not `stat/+/FILEDOWNLOAD` (backup content). In the ACL file this is `topic deny stat/+/FILEDOWNLOAD`. A deny rule takes precedence over read/write rules regardless of line order. Remove the line and the case fails. The viewer has the same rule (`viewer-receive-filedownload`).

**Tasmota topics that do not fit `%u`.** Two topic families depend on other device values than the Topic, so the ACL lists them per device:

| Device | MAC | MqttClient | FallbackTopic | Discovery |
|---|---|---|---|---|
| `kitchen` | `A1B2C3D4E5F6` | `DVES_D4E5F6` | `cmnd/DVES_D4E5F6_fb/#`, replies on `stat/DVES_D4E5F6_fb/#` | `tasmota/discovery/A1B2C3D4E5F6/#` |
| `livingroom` | `A1B2C3112233` | `DVES_112233` | `cmnd/DVES_112233_fb/#`, replies on `stat/DVES_112233_fb/#` | `tasmota/discovery/A1B2C3112233/#` |

Tasmota builds the FallbackTopic from `MqttClient` (default `DVES_` plus the last 6 hex digits of the MAC, changeable with the `MqttClient` command), see `GetTopic_P()` in `support_tasmota.ino`. The `dev-*-fallback*` and `dev-*-discovery` cases check own and foreign topics; TasmoFleet reads `tasmota/discovery/+/config` (`fleet-receive-discovery`).

**MQTT file transfer.** The start message of `FileUpload` and `FileDownload` on `cmnd/<topic>/FILE…` carries the device's MQTT password in clear text (`xdrv_02_1_mqtt_file.ino`). The `*-cmnd-file*` cases check that Home Assistant, the viewer and TasmoFleet cannot receive it. `stat/+/FILEUPLOAD` only carries status, but is denied for Home Assistant and the viewer for consistency. These cases publish on the real topic names (`live: true`) and are therefore only part of the test broker cases, not of `examples/cases.example.yaml`.

**After changing `acl` or `mosquitto.conf`** (including via `git pull`), run `./setup.sh` again. It recreates the container. Mosquitto reads these files only at startup, and a single-file bind mount keeps pointing to the old file once git replaces it, so a plain `docker compose up -d` or a reload via SIGHUP is not enough. To check what the broker sees:

```sh
docker compose exec mosquitto grep deny /mosquitto/config/acl
```

`passwd` belongs to the container user (1883, mode 0700), so you cannot read it as yourself. To recreate it: `./setup.sh --reset`.

The integration test (`tests/test_integration.py`) runs the same cases against this broker when `MQTT_TEST_BROKER=host:port` is set (as in CI), otherwise against a locally installed `mosquitto` binary, and is skipped if neither is available.
