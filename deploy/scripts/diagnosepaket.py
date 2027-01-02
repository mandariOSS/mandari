#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Diagnosepaket ohne Angaben zu Personen und Installation (Issue #2076, Grundschutz++ ASST.3.8).

    python3 deploy/scripts/diagnosepaket.py                      # Zustand und Protokolle der letzten 24 Stunden
    python3 deploy/scripts/diagnosepaket.py --seit 2h --dienst mandari --dienst worker
    kubectl logs deploy/mandari | python3 deploy/scripts/diagnosepaket.py --aus -   # nur anonymisieren

Schreibt eine Textdatei zum Weitergeben, etwa für eine Fehlermeldung, und verschickt nichts. Ersetzt werden
E-Mail-Adressen, IP-Adressen, Kennungen (UUID), IBAN und Rufnummern, der Kurzname der Organisation in Adressen, Domain
und Rechnername der Installation; ganz weg fallen Geheimnisse und die Suchangaben hinter dem „?“ einer Adresse.

Gleiche Angaben bekommen im selben Paket dieselbe zufällige Zeichenkette, damit ein Ablauf lesbar bleibt. Die Zuordnung
wird nicht gespeichert und nicht ausgegeben, und jedes Paket würfelt neu: Niemand kann sie zurückrechnen, auch nicht
aus zwei Paketen. Adressen fremder Server (etwa eines Ratsinformationssystems) bleiben stehen, ohne sie wäre ein
Abruffehler nicht zu finden. Namen in Freitext erkennt das Programm nicht; die Datei deshalb vor dem Weitergeben lesen.

Nur Standardbibliothek; läuft auf dem Server neben der ``docker-compose.yml``.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import secrets
import socket
import subprocess
import sys
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path

GEHEIM = "<geheim>"

_GEHEIMER_NAME = re.compile(r"KEY|SECRET|PASS|TOKEN|DSN|CREDENTIAL|SALT|PRIVATE", re.IGNORECASE)
_DOMAIN_NAME = re.compile(r"DOMAIN|HOST|SITE_URL|ORIGIN", re.IGNORECASE)
#: Werte, die nichts über die Installation verraten: Schalter, Zahlen mit Einheit, Versionen
_HARMLOS = re.compile(r"(?:true|false|an|aus|yes|no|on|off|v?\d[\w.-]{0,15})", re.IGNORECASE)
#: Rechnernamen, die in jeder Installation gleich sind
_UEBLICHE_HOSTS = frozenset(
    {"localhost", "postgres", "redis", "elasticsearch", "mandari", "worker", "website", "caddy"}
)

_ANMELDUNG_IN_URL = re.compile(r"(?<=://)[^\s/@\"'<>]+@")
_KOPF = re.compile(r"\b(Bearer|Basic|Token)\s+[\w.~+/=-]{6,}", re.IGNORECASE)
_ANGABE = re.compile(
    r"(?<![\w-])([\w-]{0,60}(?:passwor[dt]|passwd|secret|token|api[_-]?key|sessionid|csrftoken|authorization)[\w-]{0,60}[\"']?\s*[=:]\s*[\"']?)"
    r"(?!<geheim>|Bearer\b|Basic\b)[^\s\"'&,;}]+",
    re.IGNORECASE,
)
_ABFRAGE = re.compile(r"(?<=[\w/%.-])\?[^\s\"'<>?]+")
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_UUID = re.compile(r"\b[0-9a-f]{8}-?(?:[0-9a-f]{4}-?){3}[0-9a-f]{12}\b", re.IGNORECASE)
#: Kurzname der Organisation in Adressen, nicht die gleichnamigen Ordner des Programms
_BEREICH = re.compile(r"(?<!apps/)(?<!templates/)(?<!static/)(?<=/)(work|session)/([\w-]+)(?=/)")
_IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\d)")
_IPV6 = re.compile(r"(?<![\w:.])[0-9a-f:][0-9a-f:.]{0,43}[0-9a-f:](?![\w:])", re.IGNORECASE)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")
_RUFNUMMER = re.compile(r"(?<![\w.,/-])(?:\+\d{2}|0)[\d ()/-]{7,20}\d(?![\d/-])")


class Anonymisierung:
    """Ersetzt Angaben durch zufällige Zeichenketten; die Zuordnung lebt nur in diesem Objekt."""

    def __init__(self, umgebung: Mapping[str, str] | None = None, rechner: str = "") -> None:
        self._ersatz: dict[tuple[str, str], str] = {}
        werte = dict(umgebung or {})
        geheim = {w for n, w in werte.items() if _GEHEIMER_NAME.search(n) and len(w) >= 6 and not _HARMLOS.fullmatch(w)}
        geheim |= {t.group(0)[:-1].partition(":")[2] for w in werte.values() for t in _ANMELDUNG_IN_URL.finditer(w)}
        self._geheim = _alternativen(w for w in geheim if len(w) >= 6)
        hosts = {rechner.lower()} | {
            re.sub(r"^\w+://|[:/].*$|^\*?\.", "", teil.strip()).lower()
            for name, wert in werte.items()
            if _DOMAIN_NAME.search(name)
            for teil in re.split(r"[\s,]+", wert)
        }
        self._hosts = _alternativen(
            h for h in hosts - _UEBLICHE_HOSTS if len(h) >= 4 and re.search(r"[a-z]", h) and not _HARMLOS.fullmatch(h)
        )

    def _zufall(self, art: str, wert: str) -> str:
        return self._ersatz.setdefault((art, wert.lower()), f"<{art}-{secrets.token_hex(3)}>")

    def _ip(self, treffer: re.Match[str]) -> str:
        text = treffer.group(0)
        try:
            adresse = ipaddress.ip_address(text)
        except ValueError:
            return text  # Uhrzeit, Version oder ein Wort aus Hexziffern
        return text if adresse.is_loopback or adresse.is_unspecified else self._zufall("ip", str(adresse))

    def text(self, text: str) -> str:
        """Der Text ohne Angaben zu Personen und Installation."""
        text = _ANMELDUNG_IN_URL.sub(f"{GEHEIM}@", text)
        if self._geheim:
            text = self._geheim.sub(GEHEIM, text)
        text = _KOPF.sub(rf"\1 {GEHEIM}", text)
        text = _ANGABE.sub(rf"\1{GEHEIM}", text)
        text = _ABFRAGE.sub("?<entfernt>", text)
        text = _MAIL.sub(lambda t: self._zufall("mail", t.group(0)), text)
        if self._hosts:
            text = self._hosts.sub(lambda t: self._zufall("rechner", t.group(0)), text)
        text = _UUID.sub(lambda t: self._zufall("kennung", t.group(0).replace("-", "")), text)
        text = _BEREICH.sub(lambda t: f"{t.group(1)}/{self._zufall('organisation', t.group(2))}", text)
        text = _IPV6.sub(self._ip, _IPV4.sub(self._ip, text))
        text = _IBAN.sub(lambda t: self._zufall("iban", t.group(0)), text)
        return _RUFNUMMER.sub(lambda t: self._zufall("rufnummer", t.group(0)), text)


def _alternativen(werte: Iterable[str]) -> re.Pattern[str] | None:
    sortiert = sorted(set(werte), key=len, reverse=True)
    return re.compile("|".join(map(re.escape, sortiert)), re.IGNORECASE) if sortiert else None


def umgebung_lesen(datei: Path) -> dict[str, str]:
    """Name und Wert je Zeile einer ``.env``, ohne sie auszuführen."""
    werte: dict[str, str] = {}
    if datei.is_file():
        for zeile in datei.read_text(encoding="utf-8", errors="replace").splitlines():
            name, gleich, wert = zeile.strip().partition("=")
            if gleich and re.fullmatch(r"\w+", name):
                werte[name] = wert.strip().strip("\"'")
    return werte


def schalter(umgebung: Mapping[str, str]) -> str:
    """Welche Variablen gesetzt sind; der Wert nur bei Schaltern, Zahlen und Versionen."""
    zeilen = []
    for name, wert in sorted(umgebung.items()):
        offen = _HARMLOS.fullmatch(wert) and not _GEHEIMER_NAME.search(name)
        zeilen.append(f"{name}={wert if offen else '<gesetzt>' if wert else ''}")
    return "\n".join(zeilen)


def _ausgabe(*befehl: str) -> str:
    try:
        lauf = subprocess.run(  # noqa: S603 - feste Befehle, keine Shell
            befehl, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as fehler:
        return f"nicht verfügbar ({type(fehler).__name__})"
    return (lauf.stdout + lauf.stderr).strip() or "(leer)"


def sammeln(umgebung: Mapping[str, str], seit: str, dienste: list[str]) -> str:
    abschnitte = {
        "Versionen": _ausgabe(
            "docker", "version", "--format", "Docker {{.Server.Version}} auf {{.Server.Os}}/{{.Server.Arch}}"
        )
        + "\n"
        + _ausgabe("docker", "compose", "version"),
        "Container": _ausgabe(
            "docker", "compose", "ps", "--all", "--format", "table {{.Service}}\t{{.Image}}\t{{.Status}}"
        ),
        "Auslastung": _ausgabe(
            "docker", "stats", "--no-stream", "--format", "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.PIDs}}"
        ),
        "Speicherplatz": _ausgabe("df", "-h", "/"),
        "Einstellungen (.env)": schalter(umgebung),
        f"Protokolle seit {seit}": _ausgabe(
            "docker", "compose", "logs", "--no-color", "--timestamps", "--since", seit, *dienste
        ),
    }
    return "\n\n".join(f"== {titel} ==\n{inhalt}" for titel, inhalt in abschnitte.items())


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(description="Diagnosepaket ohne Angaben zu Personen und Installation")
    zerleger.add_argument("--seit", default="24h", help="Zeitraum der Protokolle (Standard 24h)")
    zerleger.add_argument("--dienst", action="append", default=[], help="nur dieser Dienst, mehrfach möglich")
    zerleger.add_argument("--aus", help="statt zu sammeln diese Datei anonymisieren (- für die Standardeingabe)")
    zerleger.add_argument("--nach", type=Path, help="Zieldatei (Standard diagnose-<Zeitpunkt>.txt)")
    zerleger.add_argument("--env", type=Path, default=Path(".env"), help="Pfad der .env (Standard ./.env)")
    wahl = zerleger.parse_args(argumente)

    umgebung = umgebung_lesen(wahl.env)
    if wahl.aus == "-":
        roh = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    elif wahl.aus:
        roh = Path(wahl.aus).read_text(encoding="utf-8", errors="replace")
    else:
        roh = sammeln(umgebung, wahl.seit, wahl.dienst)

    ziel = wahl.nach or Path(f"diagnose-{datetime.now():%Y%m%d-%H%M%S}.txt")
    inhalt = Anonymisierung(umgebung, socket.gethostname()).text(roh)
    # Nur für die eigene Person lesbar, und nie über eine vorhandene Datei
    with os.fdopen(os.open(ziel, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as datei:
        datei.write("mandari Diagnosepaket, anonymisiert\n\n" + inhalt + "\n")
    print(f"Geschrieben: {ziel} ({ziel.stat().st_size // 1024} KB). Es wurde nichts verschickt.")
    print("Bitte vor dem Weitergeben durchlesen: Namen in Freitext erkennt das Programm nicht.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
