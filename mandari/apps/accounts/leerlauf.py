# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Leerlauf-Grenze: Verwaltungsrollen werden ohne Eingabe nach einiger Zeit abgemeldet (Issue #1885).

Eine Sitzung gilt 30 Tage. Für die Plattform-Administration und für Konten, die eine Organisation in Work oder einen
Mandanten im Sitzungsdienst verwalten (dieselben Rechte wie bei der Zwei-Faktor-Pflicht, ``two_factor_policy``), endet
sie früher, wenn niemand damit arbeitet:

- Plattform-Administration: ``PLATTFORM_LEERLAUF_MINUTEN`` (Standard 2 Stunden),
- Work: ``Organization.admin_idle_minutes`` (Standard 7 Tage),
- Session: ``SessionTenant.admin_idle_minutes`` (Standard 8 Stunden); Session meldet die Grenze über
  ``anbindungen.leerlauf_minuten``.

Verwaltet jemand mehreres, gilt die kürzeste Grenze. Alle anderen Konten bleiben 30 Tage angemeldet, ebenso gemeinsam
genutzte Demo-Zugänge.

**Was als Arbeit zählt:** eine Seite aufrufen oder ein Formular absenden (``Sec-Fetch-Mode: navigate``) und Tippen,
Klicken oder Blättern auf einer offenen Seite; das meldet ``frontend/js/aktiv.ts`` an ``accounts:aktiv``. Abfragen im
Hintergrund (Live-Stand, Benachrichtigungen) zählen nicht, sonst liefe die Zeit bei offenem Tab nie ab.

``LeerlaufMiddleware`` meldet bei der ersten Anfrage nach der Grenze ab, offene WebSockets schließen über
``websocket.session_valid``. Die Seite warnt vorher und lässt nach neuer Anmeldung weiterarbeiten.
"""

from __future__ import annotations

import time
from typing import Any, Final

from django.conf import settings

#: Letzte Eingabe in der Sitzung (Unix-Sekunden)
AKTIV_KEY: Final = "letzte_aktivitaet"
#: Grenze des Kontos, je Sitzung zwischengespeichert: ``{"user", "at", "minuten"}``
GRENZE_KEY: Final = "leerlauf_grenze"
GRENZE_SEKUNDEN: Final = 300

#: Auswahl je Organisation bzw. Mandant
AUSWAHL: Final = (
    (30, "30 Minuten"),
    (60, "1 Stunde"),
    (120, "2 Stunden"),
    (240, "4 Stunden"),
    (480, "8 Stunden"),
    (1440, "24 Stunden"),
    (10080, "7 Tage"),
)
STANDARD_WORK: Final = 10080
STANDARD_SESSION: Final = 480


def minuten(user: Any) -> int:
    """Leerlauf-Grenze des Kontos in Minuten; 0: keine."""
    from . import anbindungen
    from .two_factor_policy import aktive_mitgliedschaften, demo_zugang, verwaltet_organisation

    if not getattr(settings, "LEERLAUF_ABMELDEN", True) or not user.is_authenticated or demo_zugang(user):
        return 0
    grenzen = [
        mitgliedschaft.organization.admin_idle_minutes
        for mitgliedschaft in aktive_mitgliedschaften(user)
        if verwaltet_organisation(mitgliedschaft)
    ]
    if user.is_superuser or user.is_staff:
        grenzen.append(int(getattr(settings, "PLATTFORM_LEERLAUF_MINUTEN", 120)))
    grenzen.extend(anbindungen.leerlauf_minuten(user))
    return min((grenze for grenze in grenzen if grenze > 0), default=0)


def grenze(request: Any) -> int:
    """Wie :func:`minuten`, je Sitzung fünf Minuten zwischengespeichert."""
    kennung = str(request.user.pk)
    jetzt = int(time.time())
    gemerkt = request.session.get(GRENZE_KEY)
    if (
        isinstance(gemerkt, dict)
        and gemerkt.get("user") == kennung
        and jetzt - int(gemerkt.get("at", 0)) < GRENZE_SEKUNDEN
    ):
        return int(gemerkt.get("minuten", 0))
    wert = minuten(request.user)
    request.session[GRENZE_KEY] = {"user": kennung, "at": jetzt, "minuten": wert}
    return wert


def rest(sitzung: Any, grenze_minuten: int) -> int:
    """Sekunden bis zum Abmelden (nie negativ); ohne gemerkte Eingabe die volle Grenze."""
    zuletzt = sitzung.get(AKTIV_KEY)
    if not isinstance(zuletzt, int):
        return grenze_minuten * 60
    return max(0, grenze_minuten * 60 - max(0, int(time.time()) - zuletzt))


def ueberschritten(sitzung: Any) -> bool:
    """Ist die Zeit der Sitzung abgelaufen? Nur mit dem gemerkten Stand (WebSockets, ``websocket.session_valid``)."""
    gemerkt = sitzung.get(GRENZE_KEY)
    wert = int(gemerkt.get("minuten", 0)) if isinstance(gemerkt, dict) else 0
    return wert > 0 and rest(sitzung, wert) == 0


def merken(request: Any) -> None:
    """Jemand arbeitet gerade mit dieser Sitzung."""
    request.session[AKTIV_KEY] = int(time.time())


def arbeitet(request: Any) -> bool:
    """
    Ruft diese Anfrage eine Seite auf oder sendet ein Formular? Das sagt der Browser in ``Sec-Fetch-Mode``; fehlt der
    Kopf (alte Browser), zählt jede Anfrage, die erkennbar nicht aus einem Skript kommt.
    """
    art = request.headers.get("Sec-Fetch-Mode")
    if art:
        return bool(art == "navigate")
    skript = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.headers.get("HX-Request")
    return not skript and "text/html" in request.headers.get("Accept", "")
