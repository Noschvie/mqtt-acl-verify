#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Read-only snapshot of the MQTT connections of a broker running in Docker.
#
# Mosquitto logs connections handled by Docker's userland proxy (docker-proxy) with the
# gateway address of the Docker network instead of the real peer. This script records,
# at one moment:
#
#   networks.txt         networks, gateway and IP of the broker container
#   containers.txt       name and IP addresses of all running containers
#   ss-broker.txt        connections as the broker sees them (= addresses in the Mosquitto log)
#   ss-host-inbound.txt  connections to the published port on the host (held by docker-proxy)
#   ss-host-outbound.txt connections from docker-proxy to the broker container
#   summary.md           broker-side address -> real peer, with host name where known
#
# Run it right after the broker restart, and repeat it (-n/-i) to catch clients that
# connect only briefly. It changes nothing on the system.

set -euo pipefail

usage() {
    cat <<'EOF'
Usage: sudo broker-snapshot.sh [-c CONTAINER] [-p PORT] [-o DIR] [-n COUNT] [-i SECONDS]
       broker-snapshot.sh -s SNAPSHOT_DIR

  -c CONTAINER  broker container name (default: mosquitto)
  -p PORT       MQTT port, published on the host and used in the container (default: 1883)
  -o DIR        output directory; one subdirectory per snapshot (default: ./broker-snapshot)
  -n COUNT      number of snapshots (default: 1)
  -i SECONDS    interval between snapshots (default: 60)
  -s DIR        only (re)build summary.md from the files in an existing snapshot directory
  -h            this help
EOF
}

# Strip brackets and the IPv4-mapped prefix: "[::ffff:192.0.2.5]" -> "192.0.2.5".
norm_ip() {
    local ip=${1#[}
    ip=${ip%]}
    echo "${ip#::ffff:}"
}

# "192.0.2.5:1883" / "[::1]:1883" -> "192.0.2.5 1883" / "::1 1883"
split_addr() {
    local a=$1
    echo "$(norm_ip "${a%:*}") ${a##*:}"
}

# users:(("docker-proxy",pid=123,fd=7)) -> "docker-proxy 123 7"
proc_info() {
    local p=$1 name pid fd
    name=$(sed -n 's/.*(("\([^"]*\)".*/\1/p' <<<"$p")
    pid=$(sed -n 's/.*pid=\([0-9]*\).*/\1/p' <<<"$p")
    fd=$(sed -n 's/.*fd=\([0-9]*\).*/\1/p' <<<"$p")
    echo "${name:--} ${pid:--} ${fd:--}"
}

# Host name for an IP: container name if it is a container, else reverse DNS.
host_name() {
    local ip=$1 dir=$2 name
    name=$(awk -v ip="$ip" '{for (i = 2; i <= NF; i++) { split($i, kv, "="); if (kv[2] == ip) { print $1; exit } }}' \
        "$dir/containers.txt" 2>/dev/null || true)
    if [[ -n $name ]]; then
        echo "container $name"
        return
    fi
    name=$(getent hosts "$ip" 2>/dev/null | awk '{print $2; exit}' || true)
    echo "${name:--}"
}

summarize() {
    local dir=$1
    local -A gateways=() inbound=() outbound_peer=()
    local line net gw ip state local_addr peer_addr proc name pid fd lip lport pip pport

    while read -r net gw ip; do
        [[ -n ${gw:-} ]] && gateways[$gw]=$net
    done <"$dir/networks.txt"

    # docker-proxy, host side: client -> host:PORT (fd n)
    while read -r state _ _ local_addr peer_addr proc; do
        [[ $state == ESTAB ]] || continue
        read -r name pid fd <<<"$(proc_info "${proc:-}")"
        [[ $name == docker-proxy ]] || continue
        inbound[$pid:$fd]=$peer_addr
    done <"$dir/ss-host-inbound.txt"

    # docker-proxy, container side: gateway:port -> container:PORT (usually fd n+1)
    while read -r state _ _ local_addr peer_addr proc; do
        [[ $state == ESTAB ]] || continue
        read -r name pid fd <<<"$(proc_info "${proc:-}")"
        [[ $name == docker-proxy && $fd =~ ^[0-9]+$ ]] || continue
        read -r lip lport <<<"$(split_addr "$local_addr")"
        outbound_peer[$lip:$lport]=${inbound[$pid:$((fd - 1))]:-?}
    done <"$dir/ss-host-outbound.txt"

    {
        echo "# Broker snapshot $(basename "$dir")"
        echo
        if ((${#gateways[@]})); then
            echo "Gateway address(es): ${!gateways[*]}"
        else
            echo "Gateway address(es): none found"
        fi
        echo
        if [[ ! -s $dir/ss-broker.txt ]]; then
            echo "No broker-side view (ss-broker.txt missing or empty). Listing docker-proxy connections only."
            echo
            echo "| Real peer | Name |"
            echo "|---|---|"
            for key in "${!inbound[@]}"; do
                read -r pip pport <<<"$(split_addr "${inbound[$key]}")"
                echo "| $pip:$pport | $(host_name "$pip" "$dir") |"
            done | sort
            return
        fi
        echo "| Address in Mosquitto log | Real peer | Name | Via |"
        echo "|---|---|---|---|"
        while read -r state _ _ local_addr peer_addr _; do
            [[ $state == ESTAB ]] || continue
            read -r pip pport <<<"$(split_addr "$peer_addr")"
            if [[ -n ${gateways[$pip]:-} ]]; then
                local real=${outbound_peer[$pip:$pport]:-?} rip rport
                if [[ $real == "?" ]]; then
                    echo "| $pip:$pport | ? | - | docker-proxy, peer not found |"
                else
                    read -r rip rport <<<"$(split_addr "$real")"
                    echo "| $pip:$pport | $rip:$rport | $(host_name "$rip" "$dir") | docker-proxy (fd pairing, heuristic) |"
                fi
            else
                echo "| $pip:$pport | $pip:$pport | $(host_name "$pip" "$dir") | direct |"
            fi
        done <"$dir/ss-broker.txt"
        echo
        echo "Real peers behind docker-proxy are paired by file descriptor (accepted socket fd n,"
        echo "outgoing socket fd n+1 in the same docker-proxy process). Check unclear rows with"
        echo "\`ss -tnp '( dport = :<port> )'\` on the client host."
    } >"$dir/summary.md"
}

snapshot() {
    local outdir=$1 container=$2 port=$3 dir pid
    dir="$outdir/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$dir"

    docker inspect -f '{{range $n, $v := .NetworkSettings.Networks}}{{$n}} {{$v.Gateway}} {{$v.IPAddress}}{{"\n"}}{{end}}' \
        "$container" | sed '/^$/d' >"$dir/networks.txt"
    docker ps -q | xargs -r docker inspect \
        -f '{{.Name}}{{range $n, $v := .NetworkSettings.Networks}} {{$n}}={{$v.IPAddress}}{{end}}' \
        | sed 's#^/##' >"$dir/containers.txt"

    ss -Htnp "( sport = :$port )" >"$dir/ss-host-inbound.txt"
    ss -Htnp "( dport = :$port )" >"$dir/ss-host-outbound.txt"

    pid=$(docker inspect -f '{{.State.Pid}}' "$container")
    if [[ $pid =~ ^[0-9]+$ && $pid -gt 0 ]]; then
        nsenter -t "$pid" -n ss -Htn "( sport = :$port )" >"$dir/ss-broker.txt" || : >"$dir/ss-broker.txt"
    else
        : >"$dir/ss-broker.txt"
    fi

    summarize "$dir"
    echo "$dir"
}

main() {
    local container=mosquitto port=1883 outdir=./broker-snapshot count=1 interval=60 only_summary=""
    local opt
    while getopts "c:p:o:n:i:s:h" opt; do
        case $opt in
            c) container=$OPTARG ;;
            p) port=$OPTARG ;;
            o) outdir=$OPTARG ;;
            n) count=$OPTARG ;;
            i) interval=$OPTARG ;;
            s) only_summary=$OPTARG ;;
            h) usage; return 0 ;;
            *) usage >&2; return 2 ;;
        esac
    done

    if [[ -n $only_summary ]]; then
        summarize "$only_summary"
        echo "$only_summary/summary.md"
        return 0
    fi

    if ((EUID != 0)); then
        echo "Run as root (ss -p and nsenter need it): sudo $0 $*" >&2
        return 1
    fi
    local cmd
    for cmd in docker ss nsenter getent; do
        command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; return 1; }
    done
    docker inspect "$container" >/dev/null 2>&1 || { echo "Container not found: $container" >&2; return 1; }

    local i
    for ((i = 1; i <= count; i++)); do
        snapshot "$outdir" "$container" "$port"
        ((i < count)) && sleep "$interval"
    done
    return 0
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
