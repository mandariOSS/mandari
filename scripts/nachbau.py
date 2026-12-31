#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Baut ein veröffentlichtes Image aus dem Quellcode nach und vergleicht Bit für Bit (Issue #2076, Grundschutz++ DEV.4.7).

    python3 scripts/nachbau.py release v0.16.0 --image ingestor

Stimmt der Nachbau, steckt im Image genau das, was im Repository steht, und nichts, was erst beim Bau dazukam. Alles
Nötige nennt das Image selbst: Commit, Zeitpunkt und Paketstand von Debian. Braucht git, docker mit buildx (Treiber
docker-container: ``docker buildx create --use``) und je Image einige GB Platz; läuft unter Linux. Exit 0 bitgleich,
1 Unterschiede (mit Liste der Dateien), 3 Image aus der Zeit vor den nachbaubaren Images.

Für die CI (``.github/workflows/nachbau.yml``), die jeden Stand zweimal baut:

    python3 scripts/nachbau.py bauen mandari --stand 20270101T000000Z --ziel eins.tar
    python3 scripts/nachbau.py verzeichnis eins.tar > eins.json
    python3 scripts/nachbau.py vergleichen eins.json zwei.json

Verglichen wird die Kennung der Image-Konfiguration. Sie enthält die Prüfsummen aller Schichten, aber nicht deren
Komprimierung, die von der Version von BuildKit abhängt. Nur Standardbibliothek.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

WURZEL = Path(__file__).resolve().parent.parent
REGISTRY = "ghcr.io"
IMAGES = ("mandari", "ingestor")
COMMIT = "org.opencontainers.image.revision"
#: Paketstand von Debian, mit dem das Image entstand (deploy/images/debian-pakete.sh)
STAND = "dev.mandari.debian-stand"
MANIFESTE = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
#: So viele abweichende Dateien nennt der Bericht je Schicht
HOECHSTENS = 40

Verzeichnis = dict[str, Any]
Lesen = Callable[[str], IO[bytes]]


class NichtNachbaubar(Exception):  # noqa: N818 - deutsche Bezeichnung wie im übrigen Skript
    """Dem Image fehlen die Angaben für den Nachbau."""


# --- Inhalt eines Images -----------------------------------------------------------------------------------------


def _schicht(datei: IO[bytes]) -> dict[str, str]:
    """Je Eintrag des Archivs alles, was in die Prüfsumme der Schicht eingeht, als eine Zeile."""
    eintraege = {}
    with tarfile.open(fileobj=datei, mode="r|*") as archiv:
        for eintrag in archiv:
            inhalt = ""
            if eintrag.isreg():
                strom = archiv.extractfile(eintrag)
                assert strom is not None
                inhalt = hashlib.file_digest(strom, "sha256").hexdigest()  # type: ignore[arg-type]
            eintraege[eintrag.name] = (
                f"Typ {eintrag.type.decode()} Rechte {eintrag.mode:o} Besitzer {eintrag.uid}:{eintrag.gid}"
                f" Zeit {eintrag.mtime:.0f} Größe {eintrag.size} Ziel {eintrag.linkname or '-'} Inhalt {inhalt[:16] or '-'}"
            )
    return eintraege


def verzeichnis(manifest: Mapping[str, Any], lesen: Lesen, *, schichten: bool = True) -> Verzeichnis:
    kennung = manifest["config"]["digest"]
    with lesen(kennung) as strom:
        config = json.load(strom)
    ergebnis: Verzeichnis = {"kennung": kennung, "config": config}
    if schichten:
        ergebnis["schichten"] = []
        for schicht in manifest["layers"]:
            with lesen(schicht["digest"]) as strom:
                ergebnis["schichten"].append(_schicht(strom))
    return ergebnis


def aus_datei(pfad: Path, *, schichten: bool = True) -> Verzeichnis:
    """OCI-Archiv, wie es ``docker buildx build --output type=oci`` schreibt."""
    with tarfile.open(pfad) as archiv:

        def lesen(kennung: str) -> IO[bytes]:
            strom = archiv.extractfile(f"blobs/{kennung.replace(':', '/')}")
            assert strom is not None
            return strom

        index = archiv.extractfile("index.json")
        assert index is not None
        with lesen(json.load(index)["manifests"][0]["digest"]) as strom:
            manifest = json.load(strom)
        return verzeichnis(manifest, lesen, schichten=schichten)


class Registry:
    """Öffentliches Image in der Registry, ohne Anmeldung."""

    def __init__(self, repository: str, tag: str) -> None:
        self.adresse = f"https://{REGISTRY}/v2/{repository}"
        anmeldung = f"https://{REGISTRY}/token?service={REGISTRY}&scope=repository:{repository}:pull"
        with urllib.request.urlopen(anmeldung, timeout=60) as antwort:  # noqa: S310 - feste Adresse
            self.marke = json.load(antwort)["token"]
        with self._abrufen(f"manifests/{tag}", MANIFESTE) as antwort:
            self.manifest = json.load(antwort)
        if "manifests" in self.manifest:  # Liste je Plattform; Images vor 0.16 trugen darin eine unsignierte Herkunft
            kennung = next(
                eintrag["digest"]
                for eintrag in self.manifest["manifests"]
                if eintrag.get("platform", {}).get("architecture") == "amd64"
            )
            with self._abrufen(f"manifests/{kennung}", MANIFESTE) as antwort:
                self.manifest = json.load(antwort)

    def _abrufen(self, pfad: str, art: str = "*/*") -> IO[bytes]:
        anfrage = urllib.request.Request(  # noqa: S310 - feste Adresse
            f"{self.adresse}/{pfad}", headers={"Accept": art, "Authorization": f"Bearer {self.marke}"}
        )
        # Die Registry leitet an einen Speicher weiter, der die Anmeldung nicht sehen darf und sonst ablehnt
        anfrage.unredirected_hdrs["Authorization"] = anfrage.headers.pop("Authorization")
        return urllib.request.urlopen(anfrage, timeout=120)  # type: ignore[no-any-return]  # noqa: S310

    def blob(self, kennung: str) -> IO[bytes]:
        return self._abrufen(f"blobs/{kennung}")

    def verzeichnis(self, *, schichten: bool) -> Verzeichnis:
        return verzeichnis(self.manifest, self.blob, schichten=schichten)


# --- Vergleichen -------------------------------------------------------------------------------------------------


def _abweichende_angaben(eins: Any, zwei: Any, pfad: str = "") -> list[str]:
    if isinstance(eins, dict) and isinstance(zwei, dict):
        return [
            zeile
            for name in sorted(eins.keys() | zwei.keys())
            for zeile in _abweichende_angaben(eins.get(name), zwei.get(name), f"{pfad}.{name}" if pfad else name)
        ]
    if isinstance(eins, list) and isinstance(zwei, list) and len(eins) == len(zwei):
        return [
            zeile
            for i, (links, rechts) in enumerate(zip(eins, zwei, strict=True))
            for zeile in _abweichende_angaben(links, rechts, f"{pfad}[{i}]")
        ]
    return [] if eins == zwei else [f"{pfad}: {eins!r} / {zwei!r}"]


def unterschiede(eins: Verzeichnis, zwei: Verzeichnis) -> list[str]:
    """Bericht; leer, wenn beide Images dieselbe Kennung haben."""
    if eins["kennung"] == zwei["kennung"]:
        return []
    zeilen = [f"Kennung {eins['kennung']} / {zwei['kennung']}"]
    ohne_schichten = [{k: v for k, v in e["config"].items() if k != "rootfs"} for e in (eins, zwei)]
    zeilen += [f"Konfiguration {zeile}" for zeile in _abweichende_angaben(*ohne_schichten)]
    befehle = [h.get("created_by", "") for h in eins["config"].get("history", []) if not h.get("empty_layer")]
    summen = [e["config"]["rootfs"]["diff_ids"] for e in (eins, zwei)]
    if len(summen[0]) != len(summen[1]):
        return [*zeilen, f"{len(summen[0])} / {len(summen[1])} Schichten"]
    for nummer, (links, rechts) in enumerate(zip(*summen, strict=True)):
        if links == rechts:
            continue
        dateien = [e["schichten"][nummer] for e in (eins, zwei)]
        namen = sorted(
            n for n in dateien[0].keys() | dateien[1].keys() if dateien[0].get(n, "fehlt") != dateien[1].get(n, "fehlt")
        )
        befehl = befehle[nummer][:150] if nummer < len(befehle) else ""
        zeilen.append(f"Schicht {nummer + 1} ({befehl}): {len(namen)} Dateien verschieden")
        if not namen:
            zeilen.append("  nur Reihenfolge oder Aufbau des Archivs")
        for name in namen[:HOECHSTENS]:
            zeilen += [f"  {name}", *(f"    {seite.get(name, 'fehlt')}" for seite in dateien)]
        if len(namen) > HOECHSTENS:
            zeilen.append(f"  … und {len(namen) - HOECHSTENS} weitere")
    return zeilen


def _ergebnis(zeilen: list[str], kennung: str) -> int:
    if zeilen:
        print("\n".join(["NICHT bitgleich", *zeilen]))
        return 1
    print(f"Bitgleich: {kennung}")
    return 0


# --- Bauen -------------------------------------------------------------------------------------------------------


def bauen(quelle: Path, image: str, ziel: Path, *, epoche: int, stand: str, labels: Mapping[str, str]) -> None:
    """Wie der Schritt „Build and push“ in release.yml beim Release: ohne Zwischenspeicher, Zeitstempel angeglichen."""
    befehl = ["docker", "buildx", "build", "--no-cache", "--provenance=false", "--sbom=false", "--progress=plain"]
    befehl += ["--file", str(quelle / image / "Dockerfile")]
    befehl += ["--build-arg", f"SOURCE_DATE_EPOCH={epoche}", "--build-arg", f"DEBIAN_STAND={stand}"]
    for name, wert in labels.items():
        befehl += ["--label", f"{name}={wert}"]
    befehl += ["--output", f"type=oci,dest={ziel},rewrite-timestamp=true", str(quelle)]
    subprocess.run(befehl, check=True, stdout=sys.stderr)  # noqa: S603


def _git(*argumente: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(WURZEL), *argumente],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def release_nachbauen(version: str, image: str) -> int:
    registry = Registry(f"mandarioss/{image}", version)
    vorlage = registry.verzeichnis(schichten=False)
    labels = vorlage["config"]["config"].get("Labels") or {}
    if not labels.get(STAND) or not labels.get(COMMIT):
        raise NichtNachbaubar(f"{image}:{version} nennt keinen Paketstand; nachbauen lassen sich Images ab 0.16")
    commit = _git("rev-parse", "--verify", f"{version}^{{commit}}")
    if labels[COMMIT] != commit:
        print(f"NICHT bitgleich\nDas Image nennt den Commit {labels[COMMIT]}, der Tag {version} zeigt auf {commit}")
        return 1
    epoche = int(datetime.datetime.fromisoformat(vorlage["config"]["created"]).timestamp())
    with tempfile.TemporaryDirectory(prefix="nachbau-") as ordner:
        # Frischer Stand mit festen Dateirechten: Eigene Dateien und die umask des Rechners kämen sonst mit ins Image
        quelle, ziel = Path(ordner) / "quelle", Path(ordner) / "image.tar"
        umask = os.umask(0o022)
        try:
            _git("worktree", "add", "--quiet", "--detach", str(quelle), commit)
            bauen(quelle, image, ziel, epoche=epoche, stand=labels[STAND], labels=labels)
            nachbau = aus_datei(ziel, schichten=False)
            if nachbau["kennung"] != vorlage["kennung"]:
                nachbau, vorlage = aus_datei(ziel), registry.verzeichnis(schichten=True)
        finally:
            os.umask(umask)
            subprocess.run(  # noqa: S603
                ["git", "-C", str(WURZEL), "worktree", "remove", "--force", str(quelle)],  # noqa: S607
                capture_output=True,
                check=False,
            )
    return _ergebnis(unterschiede(vorlage, nachbau), vorlage["kennung"])


def main(argumente: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Images nachbauen und vergleichen")
    befehle = parser.add_subparsers(dest="befehl", required=True)
    release = befehle.add_parser("release", help="veröffentlichtes Image nachbauen und vergleichen")
    release.add_argument("version")
    release.add_argument("--image", choices=IMAGES, default="mandari")
    bau = befehle.add_parser("bauen", help="diesen Stand wie ein Release bauen")
    bau.add_argument("image", choices=IMAGES)
    bau.add_argument("--stand", required=True, help="Paketstand von Debian, etwa 20270101T000000Z")
    bau.add_argument("--ziel", type=Path, required=True)
    befehle.add_parser("verzeichnis", help="Inhalt eines OCI-Archivs als JSON").add_argument("archiv", type=Path)
    vergleich = befehle.add_parser("vergleichen", help="zwei Verzeichnisse vergleichen")
    vergleich.add_argument("eins", type=Path)
    vergleich.add_argument("zwei", type=Path)
    werte = parser.parse_args(argumente)

    if werte.befehl == "release":
        try:
            return release_nachbauen(werte.version, werte.image)
        except NichtNachbaubar as grund:
            print(grund, file=sys.stderr)
            return 3
    if werte.befehl == "bauen":
        epoche = int(_git("log", "-1", "--format=%ct"))
        labels = {COMMIT: _git("rev-parse", "HEAD"), STAND: werte.stand}
        bauen(WURZEL, werte.image, werte.ziel, epoche=epoche, stand=werte.stand, labels=labels)
        return 0
    if werte.befehl == "verzeichnis":
        json.dump(aus_datei(werte.archiv), sys.stdout)
        return 0
    eins, zwei = (json.loads(pfad.read_text(encoding="utf-8")) for pfad in (werte.eins, werte.zwei))
    return _ergebnis(unterschiede(eins, zwei), eins["kennung"])


if __name__ == "__main__":
    sys.exit(main())
