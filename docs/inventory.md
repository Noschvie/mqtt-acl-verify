# Topic inventory

Subscribing to `#` shows which topics exist, but not **who** published a message – MQTT does not carry that information. Only the broker knows. The `inventory` command reads broker logs and lists, per client, what it publishes and subscribes.

## Mosquitto

Enable debug logging (temporarily – it is verbose):

```
log_type all
log_timestamp true
connection_messages true
```

`connection_messages true` is Mosquitto's default, but some setups (for example IOTstack) ship with `false`. Without it the log has no `New client connected` lines, and every row of the inventory shows the username `?`.

Restart the broker after enabling debug logging (a `SIGHUP` reload is not enough): clients that are already connected neither connect nor subscribe again, so their username and subscriptions would be missing.

Then let the system run for a while, ideally covering daily routines (backups, discovery after restart, scheduled rules), and evaluate:

```sh
mqtt-acl-verify inventory /var/log/mosquitto/mosquitto.log                 # Markdown
mqtt-acl-verify inventory mosquitto.log -f csv > inventory.csv             # CSV
mqtt-acl-verify inventory mosquitto.log --placeholders --by-user           # profile view
mqtt-acl-verify inventory mosquitto.log -p -u -x                           # same, without test traffic
mqtt-acl-verify inventory mosquitto.log -p -x -r                           # per client, random IDs collapsed
```

| Option | Effect |
|---|---|
| `-p`, `--placeholders` | Replaces a topic level equal to the client's username by `%u` and equal to its client ID by `%c`. With the convention *username = Tasmota Topic*, `tele/kitchen/STATE` becomes `tele/%u/STATE`. Tasmota's per-device topics become `<MqttClient>_fb` and `<MAC>`, see below. |
| `-u`, `--by-user` | Merges all client IDs of a username into one row. The client ID column then shows `*`, so search for a client ID without `-u`. |
| `-x`, `--exclude-probes` | Drops traffic of mqtt-acl-verify's own test connections (client IDs `…-aclprobe-…`). Use it on production logs while tests ran. |
| `-r`, `--collapse-random-ids` | Collapses client IDs that a library generates anew for every connection: `Net::MQTT::Simple[…]` (Perl, e.g. LoxBerry plugins) → `Net::MQTT::Simple[*]`, `auto-<uuid>` (assigned by Mosquitto, e.g. `mosquitto_pub` without `-i`) → `auto-*`, `mqttjs_…` → `mqttjs_*`. |

**Tasmota topics that do not fit `%u`.** With `-p`, two topic families are grouped across devices:

| Topic | Shown as | Depends on |
|---|---|---|
| `cmnd/DVES_1A2B3C_fb/POWER`, `stat/DVES_1A2B3C_fb/RESULT` | `cmnd/<MqttClient>_fb/POWER`, `stat/<MqttClient>_fb/RESULT` | FallbackTopic, built from `MqttClient` (default `DVES_` plus the last 6 MAC digits) |
| `tasmota/discovery/A1B2C3D4E5F6/config` | `tasmota/discovery/<MAC>/config` | MAC |

`<MqttClient>` and `<MAC>` are display placeholders, not Mosquitto patterns. These topics need a rule per device (`tf_role_dev_<mac>` in the PMSS spec), so a profile row with them means "one rule per device", not one generic rule.

The unique probe levels of test messages (`_aclprobe_3f9a1c`) are always shown as `{probe}`, so repeated test runs collapse into one row.

Parsed log lines:

- `New client connected from <ip>:<port> as <clientid> (p<n>, c<n>, k<n>, u'<username>')` – maps client ID to username; address, protocol version, clean-session flag and keepalive are kept for the `clients` report
- `New bridge connected …` – same, marked as bridge
- `Received PUBLISH from <clientid> (…, '<topic>', …)` – publish
- `Denied PUBLISH from <clientid> (…)` – publish refused by the ACL
- `Received SUBSCRIBE from <clientid>` followed by `\t<filter> (QoS n)` – subscriptions

Lines may carry a syslog header in front of Mosquitto's own timestamp (for example when the container logs via Docker's `syslog` driver); the patterns are searched, not anchored.

Clients that connected before logging started appear with username `?`. Restart them, or the broker, after enabling debug logging.

## Clients report

The inventory lists topics. The `clients` command lists the connections behind them and flags what needs a closer look:

```sh
mqtt-acl-verify clients mosquitto.log --gateway 172.18.0.1     # Markdown
mqtt-acl-verify clients mosquitto.log -g 172.18.0.1 -f csv     # one row per connection
```

| Option | Effect |
|---|---|
| `-g`, `--gateway IP` | Gateway address of the broker's Docker network; connections from it are flagged. Repeat for several networks. |
| `-x`, `--exclude-probes` | Drops mqtt-acl-verify's own test connections |
| `-f csv` | CSV instead of Markdown |

The report contains:

- **Flags:**
  - traffic without connect line (username unknown – see `connection_messages` above),
  - connections from the gateway address (real peer hidden by docker-proxy),
  - subscribers to all topics (`#`, `+/#`, …) – on a broker without ACL they also receive sensitive topics such as Tasmota's `stat/+/FILEDOWNLOAD`,
  - subscribers to `$` topics (`$SYS`, `$CONTROL`, …),
  - subscriptions covering **device passwords**: filters that match `cmnd/<any device>/FILEUPLOAD` or `…/FILEDOWNLOAD`, e.g. `#`, `cmnd/#`, `cmnd/+/FILEUPLOAD`, `+/+/#`. The start message of a Tasmota MQTT file transfer (backup, restore) carries the device's MQTT password in clear text,
  - subscriptions covering **backups**: filters that match `stat/<any device>/FILEDOWNLOAD`,
  - **fallback topics**: all traffic on `cmnd|stat|tele/<MqttClient>_fb/…`, with username and client ID. A device subscribing to its own `cmnd/<MqttClient>_fb/#` shows its `MqttClient`,
  - clients that connected but neither published nor subscribed – they do not appear in the inventory at all,
  - persistent sessions (`c0`) with random client IDs – each connection leaves an orphaned session behind,
  - bridges.
- **Clients per username:** random client IDs collapsed, with number of connections, addresses, protocol versions, publishes and subscriptions.
- **Connections:** one row per `New client connected` line with Mosquitto's timestamp, address, username, client ID, `p`/`c`/`k` and the traffic that followed.

The password and backup flags only consider filters whose device level is a wildcard: a device's own `cmnd/kitchen/#` is not flagged, nor is a literal subscription to one foreign device (look for those in the inventory). They are based on **subscriptions, not on the ACL**: on a broker without ACL, every flagged client receives the messages; with deny rules (e.g. Home Assistant on `stat/#` with a deny for FILEDOWNLOAD) a flag may be harmless, so check it with ACL cases (`run`). The CSV output has the columns `covers_device_passwords` and `covers_backups`.

The report does not guess which application a client is. Topics are misleading: a client subscribing to `#` next to a gateway is not necessarily the gateway. Confirm on the client host which process holds the connection:

```sh
ss -tnp '( dport = :1883 )'
```

### Brokers in Docker: real peers

Docker forwards most connections to a published port by NAT, and Mosquitto logs the real peer address. Some connections are handled by Docker's userland proxy (`docker-proxy`) instead, and Mosquitto logs the gateway address of the Docker network:

- clients on the broker host connecting via `localhost`,
- containers connecting via the host IP instead of the Docker network,
- sometimes LAN clients reconnecting within seconds after a broker restart.

Find the gateway address with

```sh
docker inspect -f '{{range $n, $v := .NetworkSettings.Networks}}{{$n}} {{$v.Gateway}}{{"\n"}}{{end}}' mosquitto
```

and record the real peers with `scripts/broker-snapshot.sh` on the broker host, right after the restart and, to catch clients that connect only briefly, a few more times:

```sh
sudo scripts/broker-snapshot.sh -c mosquitto -p 1883 -n 10 -i 60
```

Each run writes a directory with the raw `ss` and `docker inspect` output and a `summary.md`:

| Address in Mosquitto log | Real peer | Name | Via |
|---|---|---|---|
| 172.18.0.1:38818 | 192.0.2.56:38790 | lb-2.example.org | docker-proxy (fd pairing, heuristic) |
| 192.0.2.51:39064 | 192.0.2.51:39064 | lb-1.example.org | direct |
| 172.18.0.1:41414 | 172.18.0.4:47734 | container nodered | docker-proxy (fd pairing, heuristic) |

The broker-side view comes from `ss` in the container's network namespace (`nsenter`), so it lists every connection with the address Mosquitto logs. Connections via docker-proxy are matched to the real peer by the file descriptors of the docker-proxy process (accepted socket *n*, outgoing socket *n+1*). This is a heuristic; confirm unclear rows on the client host. The script changes nothing on the system. `-s DIR` rebuilds `summary.md` from an existing snapshot directory.

## Recommended procedure

1. **Observe:** debug logging on (`log_type all`, `connection_messages true`), broker restarted, no new restrictions. In Docker: `scripts/broker-snapshot.sh` right after the restart.
2. **Identify clients:** `clients --gateway …`, confirm flagged clients on their hosts. Every client in *Subscriptions covering device passwords* or *… backups* needs a decision before the switch-over: does it really need `#` / `cmnd/#`, or can it get a narrower profile? Let the observation phase include at least one MQTT backup, otherwise the password and backup traffic is missing from the log.
3. **Derive profiles:** `--placeholders --by-user`, group similar clients. Rows with `<MqttClient>_fb` or `<MAC>` become rules per device; the *Fallback topics* section of `clients` lists which devices and applications use the FallbackTopic.
4. **Write cases:** one allow case per needed topic, deny cases for neighbours.
5. **Restrict:** apply ACLs, run `mqtt-acl-verify run`, watch `publish-denied` rows in the inventory.

## EMQX 5

Planned: evaluation of client traces (`emqx ctl trace start client <clientid> …`).
