# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum


PROBE_LEVEL = re.compile(r"^_aclprobe_[0-9a-f]+$")
PROBE_CLIENT = re.compile(r"-aclprobe-[0-9a-f]+$")

# Client IDs that a library generates anew for every connection. They are collapsed
# to one pattern so that a client shows up as one row instead of one row per run.
RANDOM_CLIENT_IDS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^Net::MQTT::Simple\[[A-Za-z0-9]+\]$"), "Net::MQTT::Simple[*]"),  # Perl, e.g. LoxBerry
    (re.compile(r"^auto-[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$"), "auto-*"),  # assigned by Mosquitto
    (re.compile(r"^mqttjs_[0-9a-f]+$"), "mqttjs_*"),  # MQTT.js
]


# Tasmota topics that depend on other device values than the Topic, so %u does not
# cover them: the FallbackTopic is built from MqttClient (cmnd/<MqttClient>_fb,
# replies on stat/<MqttClient>_fb), discovery from the MAC (tasmota/discovery/<MAC>/...).
TASMOTA_PREFIXES = ("cmnd", "stat", "tele")
FALLBACK_SUFFIX = "_fb"
MAC_LEVEL = re.compile(r"^[0-9A-Fa-f]{12}$")


def is_fallback_topic(topic: str) -> bool:
    """True for cmnd/stat/tele topics on a Tasmota FallbackTopic (<MqttClient>_fb)."""
    levels = topic.split("/")
    return (
        len(levels) >= 2
        and levels[0] in TASMOTA_PREFIXES
        and levels[1].endswith(FALLBACK_SUFFIX)
        and len(levels[1]) > len(FALLBACK_SUFFIX)
    )


def tasmota_placeholder(levels: list[str], index: int) -> str | None:
    """Display placeholder for a per-device Tasmota level, or None.

    '<MqttClient>_fb' and '<MAC>' are not Mosquitto patterns: these topics need a rule
    per device (tf_role_dev_<mac> in the PMSS spec).
    """
    level = levels[index]
    if index == 1 and is_fallback_topic("/".join(levels)):
        return "<MqttClient>" + FALLBACK_SUFFIX
    if index == 2 and levels[:2] == ["tasmota", "discovery"] and MAC_LEVEL.match(level):
        return "<MAC>"
    return None


def collapse_client_id(client_id: str) -> str:
    """Return the pattern for a random client ID, or the client ID unchanged."""
    for pattern, replacement in RANDOM_CLIENT_IDS:
        if pattern.match(client_id):
            return replacement
    return client_id


def is_random_client_id(client_id: str) -> bool:
    return collapse_client_id(client_id) != client_id


class Direction(str, Enum):
    PUBLISH = "publish"
    PUBLISH_DENIED = "publish-denied"
    SUBSCRIBE = "subscribe"


@dataclass(frozen=True, order=True)
class InventoryEntry:
    username: str
    client_id: str
    direction: Direction
    topic: str


@dataclass
class Connection:
    """One 'New client connected' (or 'New bridge connected') line and the traffic that followed."""

    time: str
    address: str
    port: int
    client_id: str
    username: str | None  # None: connected without username
    protocol: int | None
    clean: int | None
    keepalive: int | None
    bridge: bool = False
    publishes: int = 0
    denied: int = 0
    subscriptions: list[str] = field(default_factory=list)

    @property
    def has_traffic(self) -> bool:
        return bool(self.publishes or self.denied or self.subscriptions)

    @property
    def display_username(self) -> str:
        return self.username if self.username is not None else ""


@dataclass
class Inventory:
    counts: Counter = field(default_factory=Counter)
    usernames: dict[str, str] = field(default_factory=dict)  # client_id -> username
    connections: list[Connection] = field(default_factory=list)
    _current: dict[str, Connection] = field(default_factory=dict, repr=False)

    def connect(self, conn: Connection) -> None:
        """Record a connection; later traffic of this client ID is attributed to it."""
        self.connections.append(conn)
        self._current[conn.client_id] = conn
        self.usernames[conn.client_id] = conn.display_username

    def add(self, client_id: str, direction: Direction, topic: str) -> None:
        username = self.usernames.get(client_id, "?")
        conn = self._current.get(client_id)
        if conn is not None:
            if direction is Direction.PUBLISH:
                conn.publishes += 1
            elif direction is Direction.PUBLISH_DENIED:
                conn.denied += 1
            else:
                conn.subscriptions.append(topic)
        # Unique probe levels of mqtt-acl-verify are merged into one {probe} row.
        topic = "/".join("{probe}" if PROBE_LEVEL.match(lvl) else lvl for lvl in topic.split("/"))
        self.counts[InventoryEntry(username, client_id, direction, topic)] += 1

    def _derived(self) -> "Inventory":
        return Inventory(usernames=dict(self.usernames), connections=list(self.connections))

    def without_probes(self) -> "Inventory":
        """Drop traffic of mqtt-acl-verify's own test connections."""
        result = self._derived()
        result.connections = [c for c in self.connections if not PROBE_CLIENT.search(c.client_id)]
        for entry, n in self.counts.items():
            if not PROBE_CLIENT.search(entry.client_id):
                result.counts[entry] += n
        return result

    def with_placeholders(self) -> "Inventory":
        """Replace the client's own username/client ID in topic levels by %u / %c.

        Tasmota's FallbackTopic and discovery MAC become '<MqttClient>_fb' and '<MAC>'.
        This makes per-device rules visible as one generic profile rule.
        """
        result = self._derived()
        for entry, n in self.counts.items():
            original = entry.topic.split("/")
            levels = []
            for i, level in enumerate(original):
                if entry.username not in ("?", "") and level == entry.username:
                    levels.append("%u")
                elif level == entry.client_id:
                    levels.append("%c")
                else:
                    levels.append(tasmota_placeholder(original, i) or level)
            generic = InventoryEntry(entry.username, entry.client_id, entry.direction, "/".join(levels))
            result.counts[generic] += n
        return result

    def by_username(self) -> "Inventory":
        """Merge all client IDs of a username into one row (client ID shown as '*')."""
        result = self._derived()
        for entry, n in self.counts.items():
            merged = InventoryEntry(entry.username, "*", entry.direction, entry.topic)
            result.counts[merged] += n
        return result

    def with_collapsed_ids(self) -> "Inventory":
        """Collapse random client IDs (e.g. 'Net::MQTT::Simple[ABC]', 'auto-<uuid>') to one pattern."""
        result = self._derived()
        for entry, n in self.counts.items():
            merged = InventoryEntry(entry.username, collapse_client_id(entry.client_id), entry.direction, entry.topic)
            result.counts[merged] += n
        return result

    def entries(self) -> list[tuple[InventoryEntry, int]]:
        return sorted(self.counts.items())

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["username", "client_id", "direction", "topic", "count"])
        for e, n in self.entries():
            writer.writerow([e.username, e.client_id, e.direction.value, e.topic, n])
        return buf.getvalue()

    def to_markdown(self) -> str:
        lines = [
            "| Username | Client ID | Direction | Topic | Count |",
            "|---|---|---|---|---|",
        ]
        for e, n in self.entries():
            lines.append(f"| {e.username} | {e.client_id} | {e.direction.value} | `{e.topic}` | {n} |")
        return "\n".join(lines) + "\n"
