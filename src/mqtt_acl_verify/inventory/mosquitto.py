# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parse a Mosquitto 2.x log written with 'log_type all' (or at least debug).

Relevant lines (after an optional timestamp prefix ending in ': ', possibly preceded
by a syslog header):

    New client connected from 10.0.0.5:51234 as DVES_1A2B3C (p2, c1, k30, u'kitchen').
    New bridge connected from 10.0.0.7:40000 as other-broker (p4, c0, k60).
    Received PUBLISH from DVES_1A2B3C (d0, q0, r1, m0, 'tele/kitchen/LWT', ... (6 bytes))
    Denied PUBLISH from DVES_1A2B3C (d0, q1, r0, m1, 'stat/other/POWER', ... (2 bytes))
    Received SUBSCRIBE from DVES_1A2B3C
        cmnd/kitchen/# (QoS 0)

The connect line is only written with 'connection_messages true' (the default).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Iterable

from .model import Connection, Direction, Inventory

# Patterns are searched, not anchored, so any timestamp format before them works.
_CONNECT = re.compile(
    r"(?:(?P<ts>\S+): )?New (?P<kind>client|bridge) connected from (?P<addr>\S+):(?P<port>\d+)"
    r" as (?P<cid>\S+) \((?P<flags>[^)]*)\)"
)
_FLAG = re.compile(r"\b(?P<key>[pck])(?P<val>\d+)\b")
_USER = re.compile(r"u'(?P<user>[^']*)'")
_PUBLISH = re.compile(r"(?P<kind>Received|Denied) PUBLISH from (?P<cid>\S+) \(d\d, q\d, r\d, m\d+, '(?P<topic>[^']*)'")
_SUBSCRIBE = re.compile(r"Received SUBSCRIBE from (?P<cid>\S+)\s*$")
_SUB_TOPIC = re.compile(r"\t(?P<topic>\S+) \(QoS \d\)\s*$")


def _timestamp(raw: str | None) -> str:
    """Mosquitto's own timestamp: epoch seconds become ISO 8601 (UTC), others stay as written."""
    if not raw:
        return ""
    if raw.isdigit():
        return datetime.fromtimestamp(int(raw), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return raw


def _connection(m: re.Match[str]) -> Connection:
    flags = {f["key"]: int(f["val"]) for f in _FLAG.finditer(m["flags"])}
    user = _USER.search(m["flags"])
    address = m["addr"]
    if address.startswith("[") and address.endswith("]"):
        address = address[1:-1]
    return Connection(
        time=_timestamp(m["ts"]),
        address=address,
        port=int(m["port"]),
        client_id=m["cid"],
        username=user["user"] if user else None,
        protocol=flags.get("p"),
        clean=flags.get("c"),
        keepalive=flags.get("k"),
        bridge=m["kind"] == "bridge",
    )


def parse(lines: Iterable[str], inventory: Inventory | None = None) -> Inventory:
    inv = inventory or Inventory()
    pending_sub: str | None = None

    for raw in lines:
        line = raw.rstrip("\r\n")

        if pending_sub is not None:
            m = _SUB_TOPIC.search(line)
            if m:
                inv.add(pending_sub, Direction.SUBSCRIBE, m["topic"])
                continue
            pending_sub = None

        if m := _PUBLISH.search(line):
            direction = Direction.PUBLISH if m["kind"] == "Received" else Direction.PUBLISH_DENIED
            inv.add(m["cid"], direction, m["topic"])
        elif m := _SUBSCRIBE.search(line):
            pending_sub = m["cid"]
        elif m := _CONNECT.search(line):
            inv.connect(_connection(m))
    return inv
