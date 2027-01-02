# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Härtung der Container in ``docker-compose.yml`` (Issue #2076, Grundschutz++ KONF.7.11 bis KONF.7.13).

Ob die Dienste damit laufen, prüfen ``deploy/scripts/images_pruefen.sh`` (gebaute Images) und
``deploy/scripts/installation_rauchtest.sh`` (ganzer Stack). Hier steht, was nicht stillschweigend wegfallen darf.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WURZEL = Path(__file__).resolve().parents[4]
PROFIL = WURZEL / "deploy" / "seccomp" / "anwendung.json"
EIGENE = ("mandari", "web-public", "worker", "worker-heavy", "worker-live", "ingestor")
#: Rechte des Kernels je Zusatzdienst; mehr als hier steht, braucht eine Begründung
RECHTE = {
    "caddy": {"DAC_OVERRIDE", "NET_BIND_SERVICE"},
    "postgres": {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"},
    "redis": {"CHOWN", "DAC_OVERRIDE", "SETGID", "SETUID"},
}
#: Lesen fremder Prozesse, Programme ohne Datei, Kernel-Module, neue Namensräume, eBPF, Schlüsselring des Kernels
NIE_ERLAUBT = {
    "add_key", "bpf", "execveat", "finit_module", "init_module", "io_uring_setup", "kexec_load", "keyctl",
    "memfd_create", "mount", "open_by_handle_at", "perf_event_open", "pivot_root", "process_vm_readv",
    "process_vm_writev", "ptrace", "setns", "unshare", "userfaultfd",
}  # fmt: skip


def _dienste() -> dict[str, dict[str, Any]]:
    return dict(yaml.safe_load((WURZEL / "docker-compose.yml").read_text(encoding="utf-8"))["services"])


@pytest.mark.parametrize("name", EIGENE)
def test_eigene_images_nur_lesbar(name: str) -> None:
    dienst = _dienste()[name]
    assert dienst["read_only"] == "${CONTAINER_NUR_LESBAR:-true}"
    assert dienst["cap_drop"] == ["ALL"]
    assert "cap_add" not in dienst
    assert "seccomp=${SECCOMP_PROFIL:-./deploy/seccomp/anwendung.json}" in dienst["security_opt"]
    ablage = next(eintrag for eintrag in dienst["tmpfs"] if eintrag.startswith("/tmp:"))
    assert {"noexec", "nosuid", "nodev"} <= set(ablage.split(":")[1].split(","))
    # Große Zwischendateien auf der Platte: im Arbeitsspeicher zählten sie zur Speichergrenze des Dienstes
    assert dienst["environment"]["TMPDIR"] == "/var/tmp"  # noqa: S108
    assert any(str(volume).endswith(":/var/tmp") for volume in dienst["volumes"])


def test_ingestor_teilt_keine_zwischendateien_mit_der_anwendung() -> None:
    dienste = _dienste()
    ablagen = {
        name: next(str(v).split(":")[0] for v in dienste[name]["volumes"] if str(v).endswith(":/var/tmp"))
        for name in ("mandari", "ingestor")
    }
    assert ablagen["mandari"] != ablagen["ingestor"]


def test_jeder_dienst_ohne_ueberfluessige_rechte() -> None:
    for name, dienst in _dienste().items():
        assert dienst.get("cap_drop") == ["ALL"], name
        assert set(dienst.get("cap_add", [])) == RECHTE.get(name, set()), name
        assert "no-new-privileges:true" in dienst["security_opt"], name
        assert not dienst.get("privileged"), name


def test_profil_der_systemaufrufe() -> None:
    profil = json.loads(PROFIL.read_text(encoding="utf-8"))
    assert profil["defaultAction"] == "SCMP_ACT_ERRNO"
    ohne_bedingung = {
        name
        for regel in profil["syscalls"]
        if regel["action"] == "SCMP_ACT_ALLOW" and not regel.get("args")
        for name in regel["names"]
    }
    assert not ohne_bedingung & NIE_ERLAUBT
    assert not ohne_bedingung & {"clone", "clone3", "socket", "socketpair"}, "nur mit Bedingung erlaubt"
    assert {"execve", "openat", "mmap", "futex", "connect"} <= ohne_bedingung
    arten = {regel["args"][0]["value"] for regel in profil["syscalls"] if regel["names"] == ["socket"]}
    assert arten == {1, 2, 10, 16}, "nur Unix, IPv4, IPv6 und Netlink"
    anzahl = str(len(profil["syscalls"][0]["names"]))
    for datei in ("DEPLOYMENT.md", "deploy/seccomp/README.md"):
        assert re.search(rf"\b{anzahl}\b", (WURZEL / datei).read_text(encoding="utf-8")), f"{datei}: {anzahl} Aufrufe"


def test_download_ohne_repository_nennt_das_profil() -> None:
    """Ohne die Datei startet kein Container: Der Weg „Download Only“ muss sie mitladen."""
    for datei in ("docker-compose.yml", "DEPLOYMENT.md"):
        text = (WURZEL / datei).read_text(encoding="utf-8")
        assert "curl -Lo deploy/seccomp/anwendung.json" in text, datei


def test_skripte_kopieren_nichts_in_container() -> None:
    """``docker cp`` scheitert an einem nur lesbaren Dateisystem."""
    for datei in (
        "install.sh",
        "update.sh",
        "backup.sh",
        "deploy/scripts/deploy.sh",
        "deploy/scripts/staging_update.sh",
    ):
        zeilen = (WURZEL / datei).read_text(encoding="utf-8").splitlines()
        treffer = [z for z in zeilen if re.search(r"\bdocker (compose )?cp\b", z) and not z.strip().startswith("#")]
        assert not treffer, f"{datei}: {treffer}"
