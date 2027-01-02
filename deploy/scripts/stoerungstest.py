#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Störungstest an einer laufenden Installation (Issue #2076, Grundschutz++ TEST.3.1.7 „Chaos Engineering“).

Schaltet nacheinander Cache, Suchindex, Datenbank, Worker und Anwendung ab, hält sie an oder beendet sie hart und prüft,
was Menschen davon merken: Seiten antworten weiter oder nennen die Störung (503), nichts hängt, nichts geht verloren, und
danach läuft alles ohne Eingriff wieder. Läuft jede Nacht in der CI (``.github/workflows/stoerungstest.yml``).

NICHT gegen eine Installation im Betrieb starten: Der Test legt Konten an und stört die Dienste absichtlich. Er verlangt
deshalb ``STOERUNGSTEST=ja`` in der Umgebung.

    STOERUNGSTEST=ja python3 deploy/scripts/stoerungstest.py

Nur Standardbibliothek; braucht docker, bash und (für harte Abstürze) sudo.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

APP = "mandari"
CACHE = "mandari-redis"
SUCHE = "mandari-elasticsearch"
DATENBANK = "mandari-postgres"
WORKER = "mandari-worker"
INGESTOR = "mandari-ingestor"

STARTSEITE = "/insight/"
SUCHSEITE = "/insight/suche/?q=Haushalt"
ANMELDUNG = "/accounts/login/"
#: So lange darf eine Seite während einer Störung brauchen (Sekunden)
GEDULD = 12.0
#: Ein hängender Suchindex kostet die erste Suche dessen Zeitlimit (10 s) und eine Probe (1 s)
GEDULD_ERSTE_SUCHE = 15.0
#: Danach fragt höchstens eine Suche je Pause noch einmal kurz nach
GEDULD_WEITERE_SUCHE = 4.0


class Mangel(AssertionError):
    """Die Installation verhält sich bei einer Störung anders als zugesagt."""


@dataclass(frozen=True)
class Antwort:
    code: int
    sekunden: float
    ziel: str
    inhalt: str


def aufruf(*befehl: str, eingabe: str | None = None, zeit: float = 180) -> str:
    ergebnis = subprocess.run(  # noqa: S603 - feste Befehle dieses Skripts
        befehl, input=eingabe, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=zeit
    )
    if ergebnis.returncode != 0:
        raise RuntimeError(
            f"{' '.join(befehl[:4])} … endete mit {ergebnis.returncode}: {ergebnis.stderr.strip()[-800:]}"
        )
    return ergebnis.stdout


def seite(pfad: str, *, sitzung: str = "", absenden: bool = False, zeit: float = 60) -> Antwort:
    """Seite wie über den Webserver abrufen (HTTPS am Proxy), direkt im Container der Anwendung."""
    befehl = ["docker", "exec", APP, "curl", "-sS", "-i", "-m", str(zeit)]
    befehl += ["-H", "Host: localhost", "-H", "X-Forwarded-Proto: https", "-w", "\n%{http_code} %{time_total}"]
    kekse = []
    if sitzung:
        kekse += [f"__Host-sessionid={sitzung}", f"sessionid={sitzung}"]
    if absenden:
        marke = "a" * 32
        kekse += [f"__Host-csrftoken={marke}", f"csrftoken={marke}"]
        befehl += ["-X", "POST", "-H", f"X-CSRFToken: {marke}", "-H", "Origin: https://localhost"]
    if kekse:
        befehl += ["-H", "Cookie: " + "; ".join(kekse)]
    ergebnis = subprocess.run(  # noqa: S603
        [*befehl, f"http://localhost:8000{pfad}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=zeit + 30,
    )
    inhalt, _, ende = ergebnis.stdout.rpartition("\n")
    code, sekunden = ende.split() if ende.count(" ") == 1 else ("0", str(zeit))
    ziel = re.search(r"(?im)^location: *(\S+)", inhalt.split("\r\n\r\n", 1)[0])
    return Antwort(int(code), float(sekunden.replace(",", ".")), ziel.group(1) if ziel else "", inhalt)


def erwarte(pfad: str, codes: int | set[int], *, geduld: float = GEDULD, sitzung: str = "") -> Antwort:
    erlaubt = {codes} if isinstance(codes, int) else codes
    antwort = seite(pfad, sitzung=sitzung)
    print(f"    {pfad}: HTTP {antwort.code} nach {antwort.sekunden:.1f} s", flush=True)
    if antwort.code not in erlaubt:
        raise Mangel(f"{pfad}: HTTP {antwort.code}, erwartet {sorted(erlaubt)}")
    if antwort.sekunden > geduld:
        raise Mangel(f"{pfad}: {antwort.sekunden:.1f} s, höchstens {geduld:.0f} s")
    return antwort


def warte_bis(was: str, bedingung: Callable[[], bool], frist: float) -> None:
    beginn = time.monotonic()
    while time.monotonic() - beginn < frist:
        try:
            if bedingung():
                print(f"    {was} nach {time.monotonic() - beginn:.0f} s", flush=True)
                return
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    raise Mangel(f"{was}: nach {frist:.0f} s noch nicht")


def bereit() -> bool:
    return seite("/health/ready/", zeit=10).code == 200


def zustand(container: str) -> tuple[str, int]:
    """Startzeit und Zahl der Neustarts: unverändert heißt, der Dienst hat die Störung ohne Neustart überstanden."""
    daten = json.loads(aufruf("docker", "inspect", container))[0]
    return str(daten["State"]["StartedAt"]), int(daten["RestartCount"])


def abstuerzen(container: str) -> None:
    """Prozess 1 hart beenden, wie bei Speichermangel. ``docker kill`` zählte als Absicht, Docker startete nicht neu."""
    pid = aufruf("docker", "inspect", "-f", "{{.State.Pid}}", container).strip()
    aufruf("sudo", "kill", "-9", pid)


@contextmanager
def gestoppt(container: str) -> Iterator[None]:
    aufruf("docker", "stop", "-t", "5", container)
    try:
        yield
    finally:
        aufruf("docker", "start", container)


@contextmanager
def angehalten(container: str) -> Iterator[None]:
    """Der Dienst nimmt Verbindungen an, antwortet aber nicht mehr: schwerer zu erkennen als ein Ausfall."""
    aufruf("docker", "pause", container)
    try:
        yield
    finally:
        aufruf("docker", "unpause", container)


def shell(programm: str) -> str:
    return aufruf("docker", "exec", "-i", APP, "python", "manage.py", "shell", "-v", "0", "-c", programm)


def sql(anweisung: str) -> str:
    return aufruf(
        "docker", "exec", "-i", DATENBANK, "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1", "-U", "mandari", "-d", "mandari",
        eingabe=anweisung,
    ).strip()  # fmt: skip


def neue_sitzung() -> str:
    """Angemeldete Sitzung eines Kontos nur für diesen Test."""
    ausgabe = shell(
        """
from importlib import import_module
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
User = get_user_model()
konto = User.objects.mit_email("stoerungstest@example.org").first()
if konto is None:
    konto = User.objects.create_superuser(email="stoerungstest@example.org", password=None)
sitzung = import_module(settings.SESSION_ENGINE).SessionStore()
sitzung[SESSION_KEY] = str(konto.pk)
sitzung[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
sitzung[HASH_SESSION_KEY] = konto.get_session_auth_hash()
sitzung.save()
print("SITZUNG=" + sitzung.session_key)
"""
    )
    gefunden = re.search(r"SITZUNG=(\w+)", ausgabe)
    if gefunden is None:
        raise RuntimeError(f"Keine Sitzung angelegt: {ausgabe[-400:]}")
    return gefunden.group(1)


def angemeldet(sitzung: str) -> bool:
    """Die Anmeldeseite leitet Angemeldete weiter und zeigt allen anderen das Formular."""
    antwort = seite(ANMELDUNG, sitzung=sitzung)
    if antwort.code not in (200, 302):
        raise Mangel(f"Anmeldeseite mit Sitzung: HTTP {antwort.code}")
    return antwort.code == 302


def ereignisse_schreiben(anzahl: int) -> None:
    sql(
        "INSERT INTO events_event (event_id, type, version, aggregate_type, aggregate_id, tenant_ref, visibility,"
        " occurred_at, correlation_id, payload) SELECT gen_random_uuid(), 'ci.probe.geaendert', 1, 'Objekt',"
        " gen_random_uuid(), 'org:ci', 'intern', now(), gen_random_uuid(), '{}'::jsonb"
        f" FROM generate_series(1, {anzahl:d});"
    )


def offene_ereignisse() -> int:
    return int(sql("SELECT count(*) FROM events_event WHERE seq IS NULL;"))


# ---------------------------------------------------------------------------------------------------------- Störungen


def cache_ausgefallen() -> None:
    """Der Cache ist weg: Seiten und Sitzungen bleiben, eine Abmeldung gilt auch danach."""
    vorher = zustand(APP)
    bleibt, geht = neue_sitzung(), neue_sitzung()
    if not (angemeldet(bleibt) and angemeldet(geht)):
        raise RuntimeError("Die Testsitzungen gelten schon vor der Störung nicht")
    with gestoppt(CACHE):
        for pfad in (STARTSEITE, SUCHSEITE, ANMELDUNG, "/health/live/", "/health/ready/?ohne=cache"):
            erwarte(pfad, 200)
        erwarte("/health/ready/", 503)
        if not angemeldet(bleibt):
            raise Mangel("Ohne Cache ist die Sitzung verloren")
        antwort = seite("/accounts/logout/", sitzung=geht, absenden=True)
        if antwort.code >= 400:
            raise Mangel(f"Abmelden ohne Cache: HTTP {antwort.code}")
    warte_bis("bereit", bereit, 60)
    time.sleep(6)  # Der Prozess holt Verpasstes innerhalb von fünf Sekunden nach
    for _ in range(8):  # trifft bei mehreren Anwendungsprozessen verschiedene
        if angemeldet(geht):
            raise Mangel("Eine während des Ausfalls beendete Sitzung gilt wieder")
    if not angemeldet(bleibt):
        raise Mangel("Nach dem Ausfall ist die Sitzung verloren")
    if zustand(APP) != vorher:
        raise Mangel("Die Anwendung hat neu gestartet")


def cache_haengt() -> None:
    """Der Cache nimmt Verbindungen an und schweigt: Die Seiten warten nicht bei jedem Zugriff auf das Zeitlimit."""
    with angehalten(CACHE):
        for pfad in (STARTSEITE, SUCHSEITE, STARTSEITE):
            erwarte(pfad, 200)
    warte_bis("bereit", bereit, 60)


def suche_ausgefallen() -> None:
    """Der Suchindex ist weg: Gesucht wird in der Datenbank."""
    with gestoppt(SUCHE):
        for pfad in (SUCHSEITE, STARTSEITE, "/health/live/", "/health/ready/?ohne=elasticsearch"):
            erwarte(pfad, 200)
    warte_bis("bereit", bereit, 180)
    erwarte(SUCHSEITE, 200)


def suche_haengt() -> None:
    """Der Suchindex schweigt: Nur die erste Suche wartet auf ihn."""
    with angehalten(SUCHE):
        erwarte(SUCHSEITE, 200, geduld=GEDULD_ERSTE_SUCHE)
        for _ in range(3):
            erwarte(SUCHSEITE, 200, geduld=GEDULD_WEITERE_SUCHE)
        time.sleep(11)
        erwarte(SUCHSEITE, 200, geduld=GEDULD_WEITERE_SUCHE)
        erwarte(STARTSEITE, 200)
    warte_bis("bereit", bereit, 60)


def datenbank_ausgefallen() -> None:
    """Die Datenbank ist weg: Die Seiten sagen es (503), der Prozess lebt, danach geht es ohne Neustart weiter."""
    vorher = {name: zustand(name) for name in (APP, INGESTOR)}
    with gestoppt(DATENBANK):
        erwarte(STARTSEITE, 503, geduld=40)
        erwarte("/health/live/", 200)
        erwarte("/health/ready/?ohne=database", 503)
    warte_bis("bereit", bereit, 90)
    erwarte(STARTSEITE, 200)
    if zustand(APP) != vorher[APP]:
        raise Mangel("Die Anwendung hat neu gestartet")
    warte_bis(
        "Ingestor gesund",
        lambda: "200" in aufruf(
            "docker", "exec", INGESTOR, "python", "-c",
            "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9090/health', timeout=5).status)",
        ),
        120,
    )  # fmt: skip


def datenbank_haengt() -> None:
    """Die Datenbank schweigt 15 Sekunden: Die wartende Anfrage endet, die folgenden laufen normal."""
    antworten: list[Antwort] = []
    with angehalten(DATENBANK):
        wartend = threading.Thread(target=lambda: antworten.append(seite(STARTSEITE)))
        wartend.start()
        time.sleep(15)
        erwarte("/health/live/", 200)
    wartend.join(90)
    if not antworten or antworten[0].code not in (200, 503):
        raise Mangel(f"Die wartende Anfrage endete nicht: {antworten[0].code if antworten else 'keine Antwort'}")
    print(f"    wartende Anfrage: HTTP {antworten[0].code} nach {antworten[0].sekunden:.1f} s", flush=True)
    warte_bis("bereit", bereit, 60)
    erwarte(STARTSEITE, 200)


def datenbank_abgestuerzt() -> None:
    """Die Datenbank stürzt gleich nach dem Schreiben ab: Bestätigtes bleibt."""
    ereignisse_schreiben(25)
    vorher = int(sql("SELECT count(*) FROM events_event;"))
    abstuerzen(DATENBANK)
    warte_bis("bereit", bereit, 120)
    nachher = int(sql("SELECT count(*) FROM events_event;"))
    if nachher < vorher:
        raise Mangel(f"Nach dem Absturz fehlen {vorher - nachher} Ereignisse")
    print(f"    {nachher} Ereignisse, keines verloren", flush=True)


def worker_abgestuerzt() -> None:
    """Der Worker stürzt mitten in der Arbeit ab: Er startet von selbst neu und holt alles nach."""
    ereignisse_schreiben(500)
    abstuerzen(WORKER)
    ereignisse_schreiben(500)
    erwarte(STARTSEITE, 200)
    warte_bis("alle Ereignisse verarbeitet", lambda: offene_ereignisse() == 0, 150)
    doppelt = sql("SELECT count(*) - count(DISTINCT seq) FROM events_event;")
    if doppelt != "0":
        raise Mangel(f"{doppelt} Ereignisse mit doppelter Folgenummer")
    if zustand(WORKER)[1] < 1:
        raise RuntimeError("Der Worker ist gar nicht abgestürzt")


def anwendung_abgestuerzt() -> None:
    """Die Anwendung stürzt ab: Sie startet von selbst neu, Sitzungen gelten weiter."""
    sitzung = neue_sitzung()
    abstuerzen(APP)
    warte_bis("bereit", bereit, 150)
    erwarte(STARTSEITE, 200)
    if not angemeldet(sitzung):
        raise Mangel("Nach dem Neustart ist die Sitzung verloren")


STOERUNGEN = (
    cache_ausgefallen,
    cache_haengt,
    suche_ausgefallen,
    suche_haengt,
    datenbank_ausgefallen,
    datenbank_haengt,
    datenbank_abgestuerzt,
    worker_abgestuerzt,
    anwendung_abgestuerzt,
)


def main() -> int:
    if os.environ.get("STOERUNGSTEST") != "ja":
        print("Der Test stört die Installation absichtlich. Nur mit STOERUNGSTEST=ja, nie im Betrieb.", file=sys.stderr)
        return 2
    warte_bis("bereit", bereit, 180)
    zeilen = ["| Störung | Ergebnis | Dauer |", "|---|---|---:|"]
    maengel = 0
    for stoerung in STOERUNGEN:
        titel = (stoerung.__doc__ or stoerung.__name__).strip()
        print(f"\n=== {titel}", flush=True)
        beginn = time.monotonic()
        try:
            stoerung()
            ergebnis = "bestanden"
        except (Mangel, RuntimeError, subprocess.TimeoutExpired) as fehler:
            maengel += 1
            ergebnis = f"**{fehler}**"
            print(f"::error::{stoerung.__name__}: {fehler}", flush=True)
            try:  # Die nächste Störung soll trotzdem auf einer heilen Installation beginnen
                warte_bis("wieder bereit", bereit, 180)
            except Mangel:
                print("Die Installation erholt sich nicht, Abbruch.", flush=True)
                zeilen.append(f"| {titel} | {ergebnis} | {time.monotonic() - beginn:.0f} s |")
                break
        zeilen.append(f"| {titel} | {ergebnis} | {time.monotonic() - beginn:.0f} s |")
    bericht = "\n".join(zeilen)
    print(f"\n{bericht}")
    if ziel := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(ziel, "a", encoding="utf-8") as datei:
            datei.write(f"## Störungstest\n\n{bericht}\n")
    return 1 if maengel else 0


if __name__ == "__main__":
    sys.exit(main())
