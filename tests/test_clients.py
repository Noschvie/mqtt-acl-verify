# SPDX-License-Identifier: AGPL-3.0-or-later
from pathlib import Path

from mqtt_acl_verify.cli import main
from mqtt_acl_verify.inventory import Direction
from mqtt_acl_verify.inventory.clients import (
    BACKUP_TOPICS,
    PASSWORD_TOPICS,
    ClientReport,
    covers_any_device,
    is_dollar_topic,
    subscribes_all,
)
from mqtt_acl_verify.inventory.model import collapse_client_id
from mqtt_acl_verify.inventory.mosquitto import parse

# Anonymized excerpt of a real log: Mosquitto 2.1 in Docker, shipped with the Docker
# syslog driver to a syslog service. 172.18.0.1 is the gateway of the Docker network.
SAMPLE = Path(__file__).parent / "data" / "mosquitto-syslog-sample.txt"
GATEWAY = "172.18.0.1"


def sample_report() -> ClientReport:
    with SAMPLE.open(encoding="utf-8") as fh:
        return ClientReport.build(parse(fh), [GATEWAY])


def by_id(report: ClientReport, client_id: str):
    return [c for c in report.connections if c.client_id == client_id]


# --- parser ------------------------------------------------------------------


def test_connect_line_with_syslog_header():
    rep = sample_report()
    assert len(rep.connections) == 15
    first = rep.connections[0]
    assert first.time == "2026-12-03T20:34:19"
    assert (first.address, first.port) == (GATEWAY, 38818)
    assert first.client_id == "Net::MQTT::Simple[QWERTZUIOP]"
    assert first.username == "legacy-shared-user"
    assert (first.protocol, first.clean, first.keepalive) == (4, 1, 60)
    assert not first.bridge


def test_traffic_is_attributed_to_the_connection():
    rep = sample_report()
    (gateway,) = by_id(rep, "Net::MQTT::Simple[ASDFGHJKLY]")
    assert gateway.publishes == 2
    assert gateway.subscriptions == ["Sonos4lox/#"]
    # the same client ID connecting twice: traffic goes to the respective connection
    assert [c.publishes for c in by_id(rep, "inv-pub")] == [1, 1]


def test_inventory_has_usernames_from_syslog_connect_lines():
    with SAMPLE.open(encoding="utf-8") as fh:
        inv = parse(fh)
    assert all(e.username != "?" for e, _ in inv.entries())
    rows = {(e.username, e.direction, e.topic) for e, _ in inv.by_username().entries()}
    assert ("healthcheck", Direction.PUBLISH, "iotstack/mosquitto/healthcheck") in rows
    assert ("legacy-shared-user", Direction.SUBSCRIBE, "#") in rows


# --- flags -------------------------------------------------------------------


def test_flags_gateway_connections():
    ids = [c.client_id for c in sample_report().via_gateway()]
    assert ids == ["Net::MQTT::Simple[QWERTZUIOP]", "nodered0123456789abcdef", "inv-sub", "inv-pub", "inv-pub"]


def test_flags_subscribers_to_all_topics():
    ids = [c.client_id for c, _ in sample_report().all_subscribers()]
    assert ids == ["Net::MQTT::Simple[QWERTZUIOP]", "Net::MQTT::Simple[YXCVBNMASD]", "mqtt-viewer-0a1b2c3d4e"]


def test_flags_clients_without_traffic():
    assert [c.client_id for c in sample_report().without_traffic()] == ["nodered0123456789abcdef"]


def test_groups_collapse_random_client_ids():
    groups = {(g.username, g.client_id): g for g in sample_report().groups()}
    assert len(groups[("legacy-shared-user", "Net::MQTT::Simple[*]")].connections) == 6
    assert len(groups[("healthcheck", "auto-*")].connections) == 4
    assert groups[("legacy-shared-user", "mqtt-viewer-0a1b2c3d4e")].protocols == [5]
    assert groups[("legacy-shared-user", "Net::MQTT::Simple[*]")].addresses == [GATEWAY, "192.0.2.51", "192.0.2.56"]


def test_markdown_report():
    md = sample_report().to_markdown()
    assert md.startswith("# MQTT clients\n")
    assert "Connections: 15" in md
    assert f"| 2026-12-03T20:34:32 | {GATEWAY}:41414 ⚠️ | legacy-shared-user | nodered0123456789abcdef |" in md
    assert "| legacy-shared-user | Net::MQTT::Simple[*] | 6 |" in md


SYNTHETIC = """\
1700000000: New client connected from 10.0.0.5:51234 as dashboard (p4, c1, k60, u'dash').
1700000000: Received SUBSCRIBE from dashboard
1700000000: \t$SYS/broker/clients/connected (QoS 0)
1700000000: \t+/# (QoS 0)
1700000001: New client connected from 10.0.0.6:4000 as anonymous-client (p4, c1, k60).
1700000001: Received PUBLISH from anonymous-client (d0, q0, r0, m0, 'sensors/a', ... (2 bytes))
1700000002: New bridge connected from 10.0.0.7:40000 as other-broker (p4, c0, k60, u'bridge-user').
1700000003: New client connected from ::1:5555 as Net::MQTT::Simple[ABCDEFGHIJ] (p4, c0, k60, u'lb').
1700000004: Received PUBLISH from early-client (d0, q0, r0, m0, 'tele/early/STATE', ... (2 bytes))
1700000004: Denied PUBLISH from dashboard (d0, q0, r0, m0, 'cmnd/x/POWER', ... (2 bytes))
"""


def synthetic_report() -> ClientReport:
    return ClientReport.build(parse(SYNTHETIC.splitlines()))


def test_epoch_timestamp_and_ipv6_address():
    rep = synthetic_report()
    assert rep.connections[0].time == "2023-11-14T22:13:20Z"
    ipv6 = rep.connections[3]
    assert (ipv6.address, ipv6.port) == ("::1", 5555)
    assert "[::1]:5555" in rep.to_markdown()


def test_connect_without_username():
    conn = synthetic_report().connections[1]
    assert conn.username is None
    assert conn.publishes == 1


def test_bridge_connect_maps_username():
    rep = synthetic_report()
    assert [c.client_id for c in rep.bridges()] == ["other-broker"]
    inv = parse(SYNTHETIC.splitlines())
    assert inv.usernames["other-broker"] == "bridge-user"


def test_dollar_and_wildcard_subscribers():
    rep = synthetic_report()
    assert [f for _, f in rep.dollar_subscribers()] == ["$SYS/broker/clients/connected"]
    assert [f for _, f in rep.all_subscribers()] == ["+/#"]


def test_persistent_session_with_random_client_id():
    assert [c.client_id for c in synthetic_report().persistent_random()] == ["Net::MQTT::Simple[ABCDEFGHIJ]"]


def test_traffic_without_connect_line():
    rep = synthetic_report()
    assert rep.unknown == [("early-client", Direction.PUBLISH, "tele/early/STATE", 1)]
    assert "connection_messages true" in rep.to_markdown()


def test_denied_publish_is_counted():
    assert synthetic_report().connections[0].denied == 1


def test_gateway_section_without_gateway_option():
    assert "Not checked (no `--gateway` given)." in synthetic_report().to_markdown()


def test_helpers():
    assert subscribes_all("#") and subscribes_all("+/+/#")
    assert not subscribes_all("tele/#") and not subscribes_all("+/state")
    assert is_dollar_topic("$CONTROL/dynamic-security/#") and not is_dollar_topic("#")
    assert collapse_client_id("Net::MQTT::Simple[XOPHUHASSI]") == "Net::MQTT::Simple[*]"
    assert collapse_client_id("auto-2E4E5548-6E03-64F7-3CDB-071D75C8DF20") == "auto-*"
    assert collapse_client_id("mqttjs_3f9a1c2b") == "mqttjs_*"
    assert collapse_client_id("DVES_1A2B3C") == "DVES_1A2B3C"


# --- inventory option and CLI --------------------------------------------------


def test_inventory_collapse_random_ids():
    with SAMPLE.open(encoding="utf-8") as fh:
        inv = parse(fh).with_collapsed_ids()
    ids = {e.client_id for e, _ in inv.entries()}
    assert "Net::MQTT::Simple[*]" in ids and "auto-*" in ids
    assert not any(i.startswith("Net::MQTT::Simple[") and i != "Net::MQTT::Simple[*]" for i in ids)
    rows = {(e.client_id, e.direction, e.topic): n for e, n in inv.entries()}
    assert rows[("auto-*", Direction.PUBLISH, "iotstack/mosquitto/healthcheck")] == 2


def test_cli_clients_markdown(capsys):
    assert main(["clients", str(SAMPLE), "-g", GATEWAY]) == 0
    out = capsys.readouterr().out
    assert "### Connections from the gateway address" in out
    assert "mqtt-viewer-0a1b2c3d4e" in out


def test_cli_clients_csv(capsys):
    assert main(["clients", str(SAMPLE), "--gateway", GATEWAY, "-f", "csv"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("time,address,port,username,client_id,client_id_pattern,kind")
    assert len(lines) == 16
    nodered = next(line for line in lines if "nodered" in line)
    assert nodered.endswith(",0,0,,1,0,0,0,0")
    viewer = next(line for line in lines if "mqtt-viewer" in line)
    assert viewer.endswith(",1,1")  # subscribes to '#'


def test_cli_inventory_collapse(capsys):
    assert main(["inventory", str(SAMPLE), "-r"]) == 0
    assert "| healthcheck | auto-* | publish | `iotstack/mosquitto/healthcheck` | 2 |" in capsys.readouterr().out


# --- sensitive Tasmota topics -------------------------------------------------

TASMOTA_LOG = """\
1700000000: New client connected from 10.0.0.5:51234 as DVES_1A2B3C (p2, c1, k30, u'kitchen').
1700000001: Received SUBSCRIBE from DVES_1A2B3C
1700000001: \tcmnd/kitchen/# (QoS 0)
1700000001: \tcmnd/DVES_1A2B3C_fb/# (QoS 0)
1700000002: Received PUBLISH from DVES_1A2B3C (d0, q0, r1, m0, 'tasmota/discovery/A1B2C3D4E5F6/config', ... (900 bytes))
1700000003: Received PUBLISH from DVES_1A2B3C (d0, q0, r0, m0, 'stat/DVES_1A2B3C_fb/RESULT', ... (20 bytes))
1700000010: New client connected from 10.0.0.7:40000 as tasmofleet (p5, c1, k30, u'tasmofleet').
1700000011: Received SUBSCRIBE from tasmofleet
1700000011: \tstat/# (QoS 0)
1700000011: \ttasmota/discovery/+/config (QoS 0)
1700000012: Received PUBLISH from tasmofleet (d0, q0, r0, m0, 'cmnd/DVES_1A2B3C_fb/STATUS', ... (1 bytes))
1700000020: New client connected from 10.0.0.8:40001 as monitor (p4, c1, k60, u'monitor').
1700000021: Received SUBSCRIBE from monitor
1700000021: \tcmnd/+/FILEUPLOAD (QoS 0)
"""


def tasmota_report() -> ClientReport:
    return ClientReport.build(parse(TASMOTA_LOG.splitlines()))


def test_covers_any_device():
    password = PASSWORD_TOPICS[0]  # cmnd/<device>/FILEUPLOAD
    for flt in ["#", "cmnd/#", "cmnd/+/#", "cmnd/+/FILEUPLOAD", "+/+/#", "+/+/+", "cmnd/+/FILEUPLOAD/#"]:
        assert covers_any_device(flt, password), flt
    for flt in ["cmnd/kitchen/#", "cmnd/kitchen/FILEUPLOAD", "stat/#", "cmnd/+/POWER", "cmnd/+", "$SYS/#"]:
        assert not covers_any_device(flt, password), flt
    assert covers_any_device("stat/+/FILEDOWNLOAD", BACKUP_TOPICS[0])
    assert not covers_any_device("stat/+/FILEUPLOAD", BACKUP_TOPICS[0])


def test_password_and_backup_readers():
    rep = tasmota_report()
    # the device's own cmnd/kitchen/# is not flagged
    assert [(c.client_id, f) for c, f in rep.password_readers()] == [("monitor", "cmnd/+/FILEUPLOAD")]
    assert [(c.client_id, f) for c, f in rep.backup_readers()] == [("tasmofleet", "stat/#")]


def test_fallback_topics():
    rep = tasmota_report()
    rows = {(u, cid, d, t) for u, cid, d, t, _ in rep.fallback}
    assert rows == {
        ("kitchen", "DVES_1A2B3C", Direction.SUBSCRIBE, "cmnd/DVES_1A2B3C_fb/#"),
        ("kitchen", "DVES_1A2B3C", Direction.PUBLISH, "stat/DVES_1A2B3C_fb/RESULT"),
        ("tasmofleet", "tasmofleet", Direction.PUBLISH, "cmnd/DVES_1A2B3C_fb/STATUS"),
    }
    md = rep.to_markdown()
    assert "### Subscriptions covering device passwords" in md
    assert "| tasmofleet | tasmofleet | publish | `cmnd/DVES_1A2B3C_fb/STATUS` | 1 |" in md
