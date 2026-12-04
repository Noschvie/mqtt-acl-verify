# SPDX-License-Identifier: AGPL-3.0-or-later
"""summary.md of scripts/broker-snapshot.sh, built from recorded snapshot files (no Docker needed)."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "broker-snapshot.sh"
SNAPSHOT = Path(__file__).parent / "data" / "broker-snapshot"


@pytest.fixture
def summary(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    snap = tmp_path / "20261203-213500"
    shutil.copytree(SNAPSHOT, snap)
    subprocess.run(["bash", str(SCRIPT), "-s", str(snap)], check=True, capture_output=True)
    return (snap / "summary.md").read_text(encoding="utf-8")


def test_direct_connections_keep_their_address(summary):
    assert "| 192.0.2.51:39064 | 192.0.2.51:39064 | - | direct |" in summary
    assert "| 192.0.2.43:44688 | 192.0.2.43:44688 | - | direct |" in summary


def test_docker_proxy_connection_from_lan_is_paired(summary):
    assert "| 172.18.0.1:38818 | 192.0.2.56:38790 | - | docker-proxy (fd pairing, heuristic) |" in summary


def test_docker_proxy_connection_from_container_shows_container_name(summary):
    assert "| 172.18.0.1:41414 | 172.18.0.4:47734 | container nodered | docker-proxy (fd pairing, heuristic) |" in summary


def test_unpaired_docker_proxy_connection_is_marked(summary):
    assert "| 172.18.0.1:50000 | ? | - | docker-proxy, peer not found |" in summary


def test_gateway_and_listen_lines(summary):
    assert "Gateway address(es): 172.18.0.1" in summary
    assert "0.0.0.0" not in summary


def test_help():
    out = subprocess.run(["bash", str(SCRIPT), "-h"], check=True, capture_output=True, text=True).stdout
    assert out.startswith("Usage: sudo broker-snapshot.sh")
