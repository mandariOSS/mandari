# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgehende Verbindungen: Compose und Kubernetes lassen dasselbe zu (Issue #1950).

``deploy/scripts/firewall.sh`` und die NetworkPolicy des Helm-Charts nennen dieselben Ports und gesperrten Netze. Was
die Regeln bewirken, prüfen die Rauchtests der CI an einer echten Installation.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from apps.common.tests.shell import BASH, starte

REPO = Path(__file__).resolve().parents[4]
SKRIPT = REPO / "deploy" / "scripts" / "firewall.sh"
WERTE = REPO / "deploy" / "kubernetes" / "helm" / "mandari" / "values.yaml"
BEISPIEL = REPO / ".env.example"

pytestmark = pytest.mark.skipif(not SKRIPT.exists(), reason="Skript nur im Repository, nicht im Image")


def _egress() -> dict[str, Any]:
    werte = yaml.safe_load(WERTE.read_text(encoding="utf-8"))
    return dict(werte["networkPolicy"]["egress"])


def _variable(name: str) -> str:
    treffer = re.search(rf'^{name}="([^"]*)"', SKRIPT.read_text(encoding="utf-8"), re.MULTILINE)
    assert treffer, name
    return treffer.group(1)


def test_ports_wie_im_chart() -> None:
    ports = _variable("PORTS_VORGABE")
    assert [int(port) for port in ports.split(",")] == _egress()["ports"]
    assert f"# AUSGEHEND_PORTS={ports}\n" in BEISPIEL.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_gesperrte_netze_wie_im_chart() -> None:
    egress = _egress()
    assert _variable("GESPERRT_V4").split() == egress["blockedCidrs"]
    assert _variable("GESPERRT_V6").split() == egress["blockedCidrsV6"]


def test_einschraenkung_ist_im_chart_vorgabe() -> None:
    assert _egress()["enabled"] is True


@pytest.mark.skipif(BASH is None, reason="bash nicht vorhanden")
def test_ziele_und_ports_landen_nicht_ungeprueft_in_den_regeln(tmp_path: Path) -> None:
    """Werte aus der .env stehen als Text in iptables-restore: Nur Adressen, Netze und Zahlen kommen durch."""
    text = SKRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    koerper = text.split('case "${1:-}" in')[0]

    def regeln(ports: str, ziele: str) -> subprocess.CompletedProcess[str]:
        skript = tmp_path / "deploy" / "scripts" / "firewall.sh"
        skript.parent.mkdir(parents=True, exist_ok=True)
        skript.write_bytes((koerper + "\nalte_spruenge() { :; }\nregeln iptables 172.20.0.0/16\n").encode())
        (tmp_path / ".env").write_bytes(f"AUSGEHEND_PORTS={ports}\nAUSGEHEND_ZIELE={ziele}\n".encode())
        return starte("deploy/scripts/firewall.sh", cwd=tmp_path)

    gut = regeln("80,443", "10.20.0.15=443,10.30.0.0/24,fd00::1=443")
    assert gut.returncode == 0, gut.stderr
    kette = next(z for z in gut.stdout.splitlines() if z.startswith(":MANDARI-") and "-X" not in z)[1:].split()[0]
    zeilen = gut.stdout.splitlines()
    assert f"-A {kette} -d 10.20.0.15 -p tcp --dport 443 -j RETURN" in zeilen
    assert f"-A {kette} -d 10.30.0.0/24 -j RETURN" in zeilen
    assert not any("fd00" in zeile for zeile in zeilen), "IPv6-Ziel gehört in ip6tables"
    # Reihenfolge: eigenes Netz und eigene Ziele vor den gesperrten Netzen, diese vor den Ports
    stellen = [
        next(i for i, zeile in enumerate(zeilen) if teil in zeile)
        for teil in ("-d 172.20.0.0/16", "-d 10.30.0.0/24", "-d 10.0.0.0/8", "--dports 80,443", f"-A {kette} -j")
    ]
    assert stellen == sorted(stellen), zeilen

    for ports, ziele in (("80;id", ""), ("80,443", "10.0.0.1 -j ACCEPT"), ("80,443", "$(id)"), ("80,443", "a.example")):
        schlecht = regeln(ports, ziele)
        assert schlecht.returncode != 0, (ports, ziele, schlecht.stdout)
        assert "uid=" not in schlecht.stdout + schlecht.stderr
