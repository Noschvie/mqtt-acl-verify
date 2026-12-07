# SPDX-License-Identifier: AGPL-3.0-or-later
from mqtt_acl_verify.inventory import Direction
from mqtt_acl_verify.inventory.mosquitto import parse

LOG = """\
1700000000: New client connected from 10.0.0.5:51234 as DVES_1A2B3C (p2, c1, k30, u'kitchen').
1700000001: Received SUBSCRIBE from DVES_1A2B3C
1700000001: \tcmnd/kitchen/# (QoS 0)
1700000001: \tcmnd/tasmotas/# (QoS 0)
1700000001: DVES_1A2B3C 0 cmnd/kitchen/#
1700000001: Sending SUBACK to DVES_1A2B3C
1700000002: Received PUBLISH from DVES_1A2B3C (d0, q0, r1, m0, 'tele/kitchen/LWT', ... (6 bytes))
1700000003: Received PUBLISH from DVES_1A2B3C (d0, q0, r0, m0, 'tele/kitchen/STATE', ... (120 bytes))
1700000004: Received PUBLISH from DVES_1A2B3C (d0, q0, r0, m0, 'tele/kitchen/STATE', ... (120 bytes))
2026-11-18T21:00:00: Denied PUBLISH from DVES_1A2B3C (d0, q1, r0, m1, 'stat/other/POWER', ... (2 bytes))
"""


def test_parse_mosquitto_log():
    inv = parse(LOG.splitlines(keepends=True))
    rows = {(e.username, e.client_id, e.direction, e.topic): n for e, n in inv.entries()}
    assert rows[("kitchen", "DVES_1A2B3C", Direction.SUBSCRIBE, "cmnd/kitchen/#")] == 1
    assert rows[("kitchen", "DVES_1A2B3C", Direction.SUBSCRIBE, "cmnd/tasmotas/#")] == 1
    assert rows[("kitchen", "DVES_1A2B3C", Direction.PUBLISH, "tele/kitchen/STATE")] == 2
    assert rows[("kitchen", "DVES_1A2B3C", Direction.PUBLISH_DENIED, "stat/other/POWER")] == 1
    assert len(rows) == 5


def test_placeholders_and_grouping():
    inv = parse(LOG.splitlines()).with_placeholders().by_username()
    topics = {(e.direction, e.topic) for e, _ in inv.entries()}
    assert (Direction.SUBSCRIBE, "cmnd/%u/#") in topics
    assert (Direction.PUBLISH, "tele/%u/LWT") in topics
    assert (Direction.SUBSCRIBE, "cmnd/tasmotas/#") in topics


def test_csv_output():
    csv = parse(LOG.splitlines()).to_csv()
    assert csv.splitlines()[0] == "username,client_id,direction,topic,count"


PROBE_LOG = """\
1700000000: New client connected from 10.0.0.9:4000 as kitchen-aclprobe-a1b2c3 (p5, c1, k30, u'kitchen').
1700000001: Received PUBLISH from kitchen-aclprobe-a1b2c3 (d0, q1, r0, m1, 'tele/kitchen/_aclprobe_123abc', ... (25 bytes))
1700000002: Received PUBLISH from kitchen-aclprobe-a1b2c3 (d0, q1, r0, m2, 'tele/kitchen/_aclprobe_456def', ... (25 bytes))
"""


def test_probe_levels_are_merged():
    rows = {e.topic: n for e, n in parse(PROBE_LOG.splitlines()).entries()}
    assert rows == {"tele/kitchen/{probe}": 2}


def test_exclude_probes():
    inv = parse((LOG + PROBE_LOG).splitlines()).without_probes()
    assert all("aclprobe" not in e.client_id for e, _ in inv.entries())
    assert inv.entries()


TASMOTA_LOG = """\
1700000000: New client connected from 10.0.0.5:51234 as DVES_1A2B3C (p2, c1, k30, u'kitchen').
1700000001: Received SUBSCRIBE from DVES_1A2B3C
1700000001: \tcmnd/DVES_1A2B3C_fb/# (QoS 0)
1700000002: Received PUBLISH from DVES_1A2B3C (d0, q0, r1, m0, 'tasmota/discovery/A1B2C3D4E5F6/config', ... (900 bytes))
1700000003: New client connected from 10.0.0.6:51235 as DVES_445566 (p2, c1, k30, u'livingroom').
1700000004: Received SUBSCRIBE from DVES_445566
1700000004: \tcmnd/DVES_445566_fb/# (QoS 0)
1700000005: Received PUBLISH from DVES_445566 (d0, q0, r1, m0, 'tasmota/discovery/A1B2C3445566/config', ... (900 bytes))
1700000006: Received PUBLISH from DVES_445566 (d0, q0, r0, m0, 'stat/DVES_445566_fb/RESULT', ... (20 bytes))
"""


def test_tasmota_placeholders():
    inv = parse(TASMOTA_LOG.splitlines()).with_placeholders()
    rows = {(e.username, e.direction, e.topic) for e, _ in inv.entries()}
    assert ("kitchen", Direction.SUBSCRIBE, "cmnd/<MqttClient>_fb/#") in rows
    assert ("livingroom", Direction.PUBLISH, "stat/<MqttClient>_fb/RESULT") in rows
    assert ("kitchen", Direction.PUBLISH, "tasmota/discovery/<MAC>/config") in rows


def test_tasmota_placeholders_group_devices():
    """Two devices sharing one username collapse into one row per profile topic."""
    shared = TASMOTA_LOG.replace("u'kitchen'", "u'shared'").replace("u'livingroom'", "u'shared'")
    inv = parse(shared.splitlines()).with_placeholders().by_username()
    rows = {(e.direction, e.topic): n for e, n in inv.entries()}
    assert rows[(Direction.SUBSCRIBE, "cmnd/<MqttClient>_fb/#")] == 2
    assert rows[(Direction.PUBLISH, "tasmota/discovery/<MAC>/config")] == 2


def test_fallback_needs_a_name():
    from mqtt_acl_verify.inventory.model import is_fallback_topic
    assert is_fallback_topic("cmnd/DVES_1A2B3C_fb/POWER")
    assert not is_fallback_topic("cmnd/_fb/POWER")
    assert not is_fallback_topic("tasmota/DVES_fb/x")
