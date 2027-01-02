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
from django.core.cache import cache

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
    gemerkt = _gemerkt(request.session, request.user)
    if gemerkt is not None:
        return gemerkt
    wert = minuten(request.user)
    request.session[GRENZE_KEY] = {"user": str(request.user.pk), "at": int(time.time()), "minuten": wert}
    return wert


def _gemerkt(sitzung: Any, user: Any) -> int | None:
    """Zwischengespeicherte Grenze der Sitzung; ``None``, wenn sie fehlt, zu alt ist oder zu einem anderen Konto gehört."""
    gemerkt = sitzung.get(GRENZE_KEY)
    if (
        isinstance(gemerkt, dict)
        and gemerkt.get("user") == str(user.pk)
        and int(time.time()) - int(gemerkt.get("at", 0)) < GRENZE_SEKUNDEN
    ):
        return int(gemerkt.get("minuten", 0))
    return None


def rest(sitzung: Any, grenze_minuten: int) -> int:
    """Sekunden bis zum Abmelden (nie negativ); ohne gemerkte Eingabe die volle Grenze."""
    zuletzt = sitzung.get(AKTIV_KEY)
    if not isinstance(zuletzt, int):
        return grenze_minuten * 60
    return max(0, grenze_minuten * 60 - max(0, int(time.time()) - zuletzt))


def ueberschritten(sitzung: Any, user: Any) -> bool:
    """
    Ist die Zeit der Sitzung abgelaufen (WebSockets, ``websocket.session_valid``)? Eine offene Verbindung allein schreibt
    den Stand der Sitzung nicht fort; ist er zu alt, gilt die Grenze des Kontos, fünf Minuten zwischengespeichert.
    """
    wert = _gemerkt(sitzung, user)
    if wert is None:
        wert = int(cache.get_or_set(f"leerlauf-grenze:{user.pk}", lambda: minuten(user), GRENZE_SEKUNDEN) or 0)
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
