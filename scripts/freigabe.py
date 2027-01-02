#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Signierte Freigabeerklärung eines Release (Issue #2076, Grundschutz++ TEST.4.2 „Signatur“).

Der Release-Tag trägt die Erklärung als Nachricht und die Signatur der Projektleitung darüber: wer welchen Stand wann
freigegeben hat und worauf sich die Freigabe stützt. Beides steht damit in jedem Klon und in jedem Spiegel.

    python scripts/freigabe.py erklaeren v0.16.0 <commit> --produktion "seit 08.01.2027" > freigabe.txt
    git tag -s v0.16.0 <commit> -F freigabe.txt
    python scripts/freigabe.py pruefen v0.16.0

``erklaeren`` prüft vorher, was sich prüfen lässt: Version und CHANGELOG in diesem Commit, bestandene CI (braucht ``gh``).
``pruefen`` läuft im Release-Workflow vor dem Bau der Images und verlangt eine Signatur aus ``sicherheit/allowed_signers``
und eine Erklärung zu genau diesem Commit. Ablauf und Zuständigkeit: ``docs/WEITERENTWICKLUNG.md``, Abschnitt 2.

Nur Standardbibliothek.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent
REPOSITORY = "mandariOSS/mandari"
#: Fasst alle Pflichtprüfungen zusammen (.github/workflows/pr-check.yml)
PRUEFUNG = "CI-Ergebnis"
UEBERSCHRIFT = "Freigabeerklärung"
FELDER = ("Version", "Commit", "Umfang", "Prüfung", "Produktion", "Freigegeben am", "Freigegeben von")
ERKLAERUNG = (
    "Änderungen, Prüfergebnisse und bekannte Schwachstellen dieser Version sind bewertet.\n"
    "Ich gebe sie zur Veröffentlichung frei."
)
TAG = re.compile(r"v(\d+\.\d+\.\d+)")


class Abgelehnt(Exception):  # noqa: N818 - deutsche Bezeichnung wie im übrigen Skript
    """Die Freigabe lässt sich so nicht erklären oder nicht bestätigen."""


def _aufruf(*befehl: str) -> str:
    ergebnis = subprocess.run(befehl, capture_output=True, text=True, encoding="utf-8")  # noqa: S603
    if ergebnis.returncode != 0:
        raise Abgelehnt(f"{' '.join(befehl[:3])}: {(ergebnis.stderr or ergebnis.stdout).strip()}")
    return ergebnis.stdout


def _version(tag: str) -> str:
    treffer = TAG.fullmatch(tag)
    if treffer is None:
        raise Abgelehnt(f"{tag}: kein Release-Tag der Form v0.16.0")
    return treffer.group(1)


# --- Erklären ----------------------------------------------------------------------------------------------------


def _bestandene_pruefung(commit: str) -> tuple[str, str]:
    """Datum und Adresse des jüngsten CI-Ergebnisses zu diesem Commit."""
    antwort = json.loads(
        _aufruf("gh", "api", f"repos/{REPOSITORY}/commits/{commit}/check-runs?check_name={PRUEFUNG}&per_page=100")
    )
    laeufe = [lauf for lauf in antwort["check_runs"] if lauf["app"]["slug"] == "github-actions"]
    if not laeufe:
        raise Abgelehnt(f"Zu {commit[:12]} gibt es kein {PRUEFUNG}")
    letzter = max(laeufe, key=lambda lauf: lauf["started_at"])
    if letzter["conclusion"] != "success":
        raise Abgelehnt(
            f"{PRUEFUNG} zu {commit[:12]}: {letzter['conclusion'] or letzter['status']} ({letzter['html_url']})"
        )
    return letzter["completed_at"][:10], letzter["html_url"]


def erklaeren(tag: str, stand: str, produktion: str, name: str) -> str:
    version = _version(tag)
    commit = _aufruf("git", "rev-parse", "--verify", f"{stand}^{{commit}}").strip()
    if f'version = "{version}"' not in _aufruf("git", "show", f"{commit}:mandari/pyproject.toml").splitlines():
        raise Abgelehnt(f"mandari/pyproject.toml in {commit[:12]} nennt nicht die Version {version}")
    if f"## [{version}]" not in _aufruf("git", "show", f"{commit}:CHANGELOG.md"):
        raise Abgelehnt(f"CHANGELOG.md in {commit[:12]} hat keinen Abschnitt [{version}]")
    geprueft_am, adresse = _bestandene_pruefung(commit)
    werte = (
        version,
        commit,
        f"CHANGELOG.md, Abschnitt [{version}]",
        f"{PRUEFUNG} bestanden am {geprueft_am} ({adresse})",
        produktion,
        datetime.date.today().isoformat(),
        f"{name}, Projektleitung",
    )
    angaben = "\n".join(f"{feld}: {wert}" for feld, wert in zip(FELDER, werte, strict=True))
    return f"mandari {version}\n\n{UEBERSCHRIFT}\n\n{angaben}\n\n{ERKLAERUNG}\n"


# --- Prüfen ------------------------------------------------------------------------------------------------------


def pruefen(tag: str, signaturen: Path) -> dict[str, str]:
    """Angaben der Erklärung; :class:`Abgelehnt`, wenn Signatur oder Erklärung nicht zu diesem Tag passen."""
    version = _version(tag)
    ref = f"refs/tags/{tag}"
    if _aufruf("git", "cat-file", "-t", ref).strip() != "tag":
        raise Abgelehnt(f"{tag} hat weder Nachricht noch Signatur (git tag -s fehlt)")
    _aufruf(
        "git",
        "-c", f"gpg.ssh.allowedSignersFile={signaturen / 'allowed_signers'}",
        "-c", f"gpg.ssh.revocationFile={signaturen / 'revoked_signers'}",
        "verify-tag", ref,
    )  # fmt: skip
    nachricht = _aufruf("git", "cat-file", "tag", ref).partition("\n\n")[2].partition("-----BEGIN ")[0]
    zeilen = nachricht.splitlines()
    if UEBERSCHRIFT not in zeilen or ERKLAERUNG not in nachricht:
        raise Abgelehnt(f"{tag} trägt keine {UEBERSCHRIFT} (scripts/freigabe.py erklaeren)")
    angaben = {}
    for feld in FELDER:
        werte = [zeile.removeprefix(f"{feld}: ").strip() for zeile in zeilen if zeile.startswith(f"{feld}: ")]
        if len(werte) != 1 or not werte[0]:
            raise Abgelehnt(f"{tag}: Angabe „{feld}“ fehlt oder steht mehrfach da")
        angaben[feld] = werte[0]
    commit = _aufruf("git", "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    if angaben["Version"] != version or angaben["Commit"] != commit:
        raise Abgelehnt(
            f"Freigegeben ist {angaben['Version']} mit Commit {angaben['Commit']}, der Tag {tag} zeigt auf {commit}"
        )
    return angaben


def main(argumente: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Signierte Freigabeerklärung eines Release")
    befehle = parser.add_subparsers(dest="befehl", required=True)
    neu = befehle.add_parser("erklaeren", help="Text der Erklärung für git tag -s … -F ausgeben")
    neu.add_argument("tag")
    neu.add_argument("commit")
    neu.add_argument("--produktion", required=True, help='seit wann der Stand läuft, etwa "seit 08.01.2027"')
    neu.add_argument("--name", help="wer freigibt (Vorgabe: user.name aus Git)")
    pruefung = befehle.add_parser("pruefen", help="Signatur und Erklärung eines Release-Tags prüfen")
    pruefung.add_argument("tag")
    pruefung.add_argument("--signaturen", type=Path, default=WURZEL / "sicherheit", help=argparse.SUPPRESS)
    werte = parser.parse_args(argumente)
    for strom in (sys.stdout, sys.stderr):
        strom.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[union-attr]
    try:
        if werte.befehl == "erklaeren":
            name = werte.name or _aufruf("git", "config", "user.name").strip()
            sys.stdout.write(erklaeren(werte.tag, werte.commit, werte.produktion, name))
        else:
            for feld, wert in pruefen(werte.tag, werte.signaturen).items():
                print(f"{feld}: {wert}")
            print(f"{werte.tag}: Signatur und {UEBERSCHRIFT} in Ordnung")
    except Abgelehnt as grund:
        print(f"FEHLER: {grund}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
