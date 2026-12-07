# SPDX-License-Identifier: AGPL-3.0-or-later
"""Client report: who connected, from where, with which flags - and what needs a closer look.

The report does not guess which application a client is. It lists the facts from the
broker log and flags the connections that have to be identified by hand (for example
on the client host with `ss -tnp '( dport = :1883 )'`).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass, field

from .model import (
    Connection,
    Direction,
    Inventory,
    collapse_client_id,
    is_fallback_topic,
    is_random_client_id,
)

ANY_DEVICE = None  # template level: any device, i.e. only matched by a wildcard

# The start message of an MQTT file transfer carries the device's MQTT password in
# clear text (Tasmota xdrv_02_1_mqtt_file.ino), stat/<topic>/FILEDOWNLOAD the backup.
PASSWORD_TOPICS = (("cmnd", ANY_DEVICE, "FILEUPLOAD"), ("cmnd", ANY_DEVICE, "FILEDOWNLOAD"))
BACKUP_TOPICS = (("stat", ANY_DEVICE, "FILEDOWNLOAD"),)


def subscribes_all(topic_filter: str) -> bool:
    """True for filters that match every non-$ topic, e.g. '#', '+/#'."""
    levels = topic_filter.split("/")
    return levels[-1] == "#" and all(level == "+" for level in levels[:-1])


def covers_any_device(topic_filter: str, template: tuple[str | None, ...]) -> bool:
    """True if the filter matches the template topic for every device.

    The device level (ANY_DEVICE) must be matched by a wildcard: 'cmnd/#' and
    'cmnd/+/FILEUPLOAD' cover all devices, a device's own 'cmnd/kitchen/#' does not.
    """
    levels = topic_filter.split("/")
    for i, level in enumerate(levels):
        if level == "#":
            return not topic_filter.startswith("$")
        if i >= len(template):
            return False
        if level == "+":
            continue
        if template[i] is ANY_DEVICE or level != template[i]:
            return False
    return len(levels) == len(template)


def is_dollar_topic(topic_filter: str) -> bool:
    """True for $SYS, $CONTROL and other '$' topics (not matched by '#')."""
    return topic_filter.startswith("$")


def _user(username: str | None) -> str:
    return "(none)" if username in (None, "") else username


def _address(conn: Connection, gateways: set[str]) -> str:
    addr = f"[{conn.address}]:{conn.port}" if ":" in conn.address else f"{conn.address}:{conn.port}"
    return f"{addr} ⚠️" if conn.address in gateways else addr


def _table(header: list[str], rows: Iterable[list[object]]) -> list[str]:
    rows = list(rows)
    if not rows:
        return ["None.", ""]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for row in rows:
        lines.append("| " + " | ".join(str(c) for c in row) + " |")
    lines.append("")
    return lines


@dataclass
class ClientGroup:
    username: str | None
    client_id: str  # pattern for random client IDs
    connections: list[Connection] = field(default_factory=list)

    @property
    def addresses(self) -> list[str]:
        return sorted({c.address for c in self.connections})

    @property
    def protocols(self) -> list[int]:
        return sorted({c.protocol for c in self.connections if c.protocol is not None})


@dataclass
class ClientReport:
    connections: list[Connection]
    unknown: list[tuple[str, Direction, str, int]]  # traffic of client IDs without connect line
    gateways: set[str]
    fallback: list[tuple[str, str, Direction, str, int]] = field(default_factory=list)

    @classmethod
    def build(cls, inv: Inventory, gateways: Iterable[str] = ()) -> "ClientReport":
        unknown = sorted(
            (e.client_id, e.direction, e.topic, n) for e, n in inv.counts.items() if e.username == "?"
        )
        fallback = sorted(
            (e.username, e.client_id, e.direction, e.topic, n)
            for e, n in inv.counts.items() if is_fallback_topic(e.topic)
        )
        return cls(connections=list(inv.connections), unknown=unknown, gateways=set(gateways),
                   fallback=fallback)

    # --- flags -----------------------------------------------------------------

    def via_gateway(self) -> list[Connection]:
        return [c for c in self.connections if c.address in self.gateways]

    def all_subscribers(self) -> list[tuple[Connection, str]]:
        return [(c, f) for c in self.connections for f in dict.fromkeys(c.subscriptions) if subscribes_all(f)]

    def dollar_subscribers(self) -> list[tuple[Connection, str]]:
        return [(c, f) for c in self.connections for f in dict.fromkeys(c.subscriptions) if is_dollar_topic(f)]

    def _covering(self, templates) -> list[tuple[Connection, str]]:
        return [
            (c, f) for c in self.connections for f in dict.fromkeys(c.subscriptions)
            if any(covers_any_device(f, t) for t in templates)
        ]

    def password_readers(self) -> list[tuple[Connection, str]]:
        """Subscriptions that receive the start message of MQTT file transfers of any device."""
        return self._covering(PASSWORD_TOPICS)

    def backup_readers(self) -> list[tuple[Connection, str]]:
        """Subscriptions that receive stat/<device>/FILEDOWNLOAD of any device."""
        return self._covering(BACKUP_TOPICS)

    def without_traffic(self) -> list[Connection]:
        return [c for c in self.connections if not c.has_traffic]

    def persistent_random(self) -> list[Connection]:
        return [c for c in self.connections if c.clean == 0 and is_random_client_id(c.client_id)]

    def bridges(self) -> list[Connection]:
        return [c for c in self.connections if c.bridge]

    def groups(self) -> list[ClientGroup]:
        groups: dict[tuple[str, str], ClientGroup] = {}
        for c in self.connections:
            key = (c.display_username, collapse_client_id(c.client_id))
            groups.setdefault(key, ClientGroup(c.username, key[1])).connections.append(c)
        return [groups[k] for k in sorted(groups)]

    # --- output ----------------------------------------------------------------

    def to_markdown(self) -> str:
        gw = self.gateways
        out = ["# MQTT clients", ""]
        unknown_ids = sorted({cid for cid, *_ in self.unknown})
        out += [
            f"Connections: {len(self.connections)} · "
            f"Client IDs/patterns: {len(self.groups())} · "
            f"Client IDs with traffic but no connect line: {len(unknown_ids)}",
            "",
        ]
        if gw:
            out += [f"Gateway address(es) (behind docker-proxy, marked ⚠️): {', '.join(sorted(gw))}", ""]

        out += ["## Flags", ""]

        out += ["### Traffic without connect line (username unknown)", ""]
        if self.unknown:
            out += [
                "These clients connected before logging started, or the broker runs with "
                "`connection_messages false`. Set `connection_messages true` and restart the broker.",
                "",
            ]
        out += _table(
            ["Client ID", "Direction", "Topic", "Count"],
            ([cid, d.value, f"`{t}`", n] for cid, d, t, n in self.unknown),
        )

        out += ["### Connections from the gateway address", ""]
        if gw:
            if self.via_gateway():
                out += [
                    "The real peer is hidden by docker-proxy (localhost, container via host IP, "
                    "or a reconnect right after a broker restart). Map it with a broker snapshot "
                    "(`scripts/broker-snapshot.sh`).",
                    "",
                ]
            out += _table(
                ["Time", "Address", "Username", "Client ID"],
                ([c.time, _address(c, gw), _user(c.username), c.client_id] for c in self.via_gateway()),
            )
        else:
            out += ["Not checked (no `--gateway` given).", ""]

        out += ["### Subscribers to all topics (`#`, `+/#`, …)", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID", "Filter"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id, f"`{f}`"] for c, f in self.all_subscribers()),
        )

        out += ["### Subscribers to `$` topics (`$SYS`, `$CONTROL`, …)", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID", "Filter"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id, f"`{f}`"] for c, f in self.dollar_subscribers()),
        )

        out += ["### Subscriptions covering device passwords (`cmnd/<device>/FILEUPLOAD`, `…/FILEDOWNLOAD`)", ""]
        if self.password_readers():
            out += [
                "The start message of a Tasmota MQTT file transfer (backup, restore) carries the "
                "device's MQTT password in clear text. Only the device itself should receive it. "
                "The log shows subscriptions, not the ACL: without ACL these clients receive it, "
                "with deny rules check them with ACL cases (`run`).",
                "",
            ]
        out += _table(
            ["Time", "Address", "Username", "Client ID", "Filter"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id, f"`{f}`"] for c, f in self.password_readers()),
        )

        out += ["### Subscriptions covering backups (`stat/<device>/FILEDOWNLOAD`)", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID", "Filter"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id, f"`{f}`"] for c, f in self.backup_readers()),
        )

        out += ["### Fallback topics (`<MqttClient>_fb`)", ""]
        if self.fallback:
            out += [
                "Tasmota's FallbackTopic is built from `MqttClient`, not from the Topic, so `%u` "
                "does not cover it; it needs a rule per device. A device subscribing its own "
                "`cmnd/<MqttClient>_fb/#` shows its `MqttClient`.",
                "",
            ]
        out += _table(
            ["Username", "Client ID", "Direction", "Topic", "Count"],
            ([_user(u), cid, d.value, f"`{t}`", n] for u, cid, d, t, n in self.fallback),
        )

        out += ["### Connected without traffic", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id] for c in self.without_traffic()),
        )

        out += ["### Persistent sessions (`c0`) with random client IDs", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id] for c in self.persistent_random()),
        )

        out += ["### Bridges", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID"],
            ([c.time, _address(c, gw), _user(c.username), c.client_id] for c in self.bridges()),
        )

        out += ["## Clients per username", ""]
        out += _table(
            ["Username", "Client ID", "Connections", "Addresses", "Protocol", "Publishes", "Subscriptions"],
            (
                [
                    _user(g.username),
                    g.client_id,
                    len(g.connections),
                    ", ".join(f"{a} ⚠️" if a in gw else a for a in g.addresses),
                    ", ".join(f"p{p}" for p in g.protocols),
                    sum(c.publishes for c in g.connections),
                    ", ".join(f"`{f}`" for f in dict.fromkeys(f for c in g.connections for f in c.subscriptions)),
                ]
                for g in self.groups()
            ),
        )

        out += ["## Connections", ""]
        out += _table(
            ["Time", "Address", "Username", "Client ID", "Kind", "p", "c", "k", "Publishes", "Denied", "Subscriptions"],
            (
                [
                    c.time,
                    _address(c, gw),
                    _user(c.username),
                    c.client_id,
                    "bridge" if c.bridge else "client",
                    c.protocol if c.protocol is not None else "",
                    c.clean if c.clean is not None else "",
                    c.keepalive if c.keepalive is not None else "",
                    c.publishes,
                    c.denied,
                    len(c.subscriptions),
                ]
                for c in self.connections
            ),
        )
        return "\n".join(out).rstrip("\n") + "\n"

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "time", "address", "port", "username", "client_id", "client_id_pattern", "kind",
            "protocol", "clean", "keepalive", "publishes", "denied", "subscriptions",
            "via_gateway", "subscribes_all", "subscribes_dollar",
            "covers_device_passwords", "covers_backups",
        ])
        for c in self.connections:
            subs = list(dict.fromkeys(c.subscriptions))
            writer.writerow([
                c.time, c.address, c.port, c.display_username, c.client_id, collapse_client_id(c.client_id),
                "bridge" if c.bridge else "client",
                "" if c.protocol is None else c.protocol,
                "" if c.clean is None else c.clean,
                "" if c.keepalive is None else c.keepalive,
                c.publishes, c.denied, " ".join(subs),
                int(c.address in self.gateways),
                int(any(subscribes_all(f) for f in subs)),
                int(any(is_dollar_topic(f) for f in subs)),
                int(any(covers_any_device(f, t) for f in subs for t in PASSWORD_TOPICS)),
                int(any(covers_any_device(f, t) for f in subs for t in BACKUP_TOPICS)),
            ])
        return buf.getvalue()
