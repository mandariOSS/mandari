# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Objekte, die die Quelle nicht mehr führt und nie als gelöscht gemeldet hat.

OParl sieht für Gelöschtes eine Löschmarke vor (``deleted: true`` in der Änderungsliste). Nicht jede Quelle schickt sie:
SessionNet (Münster) und more! rubin (Darmstadt) lassen ein zurückgenommenes Objekt einfach weg, und bei den übrigen
geht eine Löschmarke verloren, wenn der Abgleich zu der Zeit stand. Im Bestand blieb das Objekt dann für immer, etwa
eine abgesagte Sitzung im Kalender (Befund am 26.12.2026: Münster 3 Sitzungen, Bezirksregierung Köln 5, Darmstadt und
Herzogenrath je 1).

Hat der Vollabgleich eine Liste ganz und ohne Filter gelesen, kennt er alle Objekte der Quelle. Was im Bestand steht,
aber nicht in der Liste, fragt er einzeln ab und markiert es wie einen Tombstone (``mark_entity_deleted``), wenn die
Quelle es verneint (``verneint``): Löschmarke oder HTTP 400, 401, 403, 404, 410. Eine Störung (5xx, Zeitüberschreitung,
robots.txt, Fehlerobjekt mit HTTP 200) beweist nichts. Damit auch ein gesperrter Zugang nichts beweist, muss dieselbe
Quelle davor und danach ein gelistetes Objekt liefern (Gegenprobe).

Grenzen: Sitzungen, Vorlagen, TOPs, Beratungen und Dateien (``TYPEN``), nicht Personen und Mitgliedschaften, die mit
dem Ende eines Amts aus den Listen fallen. Manche Liste nennt nur einen Teil der Objekte, den Rest liefert die Quelle
eingebettet: Dateien der Bezirksregierung Köln (1.056 von 5.511), nichtöffentliche TOPs in Herzogenrath. Fehlt mehr
als ``MAX_ANTEIL`` des Bestands in der Liste (und mehr als ``MAX_JE_LISTE`` Objekte), prüft der Abgleich deshalb nichts.
Sonst höchstens ``MAX_JE_LISTE`` Objekte je Liste und Vollabgleich, zufällig gewählt: So kommt bei jedem Abstand der
Vollabgleiche jedes an die Reihe.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from src.client.oparl_client import FetchResult

TYPEN: Final = frozenset({"meeting", "paper", "agendaitem", "consultation", "file"})
MAX_JE_LISTE: Final = 100
#: Fehlt ein größerer Anteil des Bestands (und mehr als ``MAX_JE_LISTE``), ist die Liste kein vollständiges Verzeichnis
MAX_ANTEIL: Final = 0.05
#: Antworten, mit denen eine erreichbare Quelle ein Objekt verneint (SessionNet 401, more! rubin 400)
_VERNEINT: Final = frozenset({400, 401, 403, 404, 410})


def schluessel(kennung: str) -> str:
    """Kennung ohne ``http://``/``https://``: Quellen nennen dasselbe Objekt mal so, mal so."""
    return kennung.partition("://")[2] or kennung


def verneint(result: FetchResult) -> bool:
    """Sagt die Quelle, dass es das Objekt nicht (mehr) gibt? Störungen und Unklares zählen nicht."""
    if isinstance(result.data, dict):
        return result.data.get("deleted") is True
    return result.status_code in _VERNEINT


def _liefert(result: FetchResult, kennung: str) -> bool:
    """Hat die Quelle das Objekt ``kennung`` geliefert?"""
    data = result.data if isinstance(result.data, dict) else {}
    return data.get("deleted") is not True and schluessel(str(data.get("id") or "")) == schluessel(kennung)


@dataclass
class Ergebnis:
    """Zählung eines Durchgangs."""

    kandidaten: int = 0
    abrufe: int = 0
    markiert: int = 0
    hinweis: str = ""


async def pruefen(
    bestand: list[str],
    gelistet: Mapping[str, str],
    *,
    abrufen: Callable[[str], Awaitable[FetchResult]],
    markieren: Callable[[dict[str, Any]], Awaitable[bool]],
    frisch: Callable[[Any], bool],
    weiter: Callable[[], bool],
) -> Ergebnis:
    """
    Kennungen aus ``bestand``, die in der Liste fehlen, einzeln prüfen und verneinte markieren. ``gelistet``: Kennungen
    der ganz gelesenen Liste (``schluessel`` -> Kennung). ``frisch``: Löschmarke, die nach der Reifezeit der Quelle noch
    nicht gilt; ``weiter``: Zeitfenster noch offen.
    """
    kandidaten = [kennung for kennung in bestand if schluessel(kennung) not in gelistet]
    ergebnis = Ergebnis(kandidaten=len(kandidaten))
    if not kandidaten or not gelistet or not weiter():
        return ergebnis
    if len(kandidaten) > max(MAX_JE_LISTE, MAX_ANTEIL * len(bestand)):
        ergebnis.hinweis = "Liste nennt nur einen Teil des Bestands, nichts geprüft"
        return ergebnis
    probe = list(gelistet.values())[-1]
    ergebnis.abrufe = 1
    if not _liefert(await abrufen(probe), probe):
        ergebnis.hinweis = "Gegenprobe gescheitert, nichts geprüft"
        return ergebnis
    if len(kandidaten) > MAX_JE_LISTE:
        kandidaten = random.sample(kandidaten, MAX_JE_LISTE)
    weg: list[dict[str, Any]] = []
    for kennung in kandidaten:
        if not weiter():
            break
        ergebnis.abrufe += 1
        result = await abrufen(kennung)
        if verneint(result) and not frisch(result.data):
            modified = result.data.get("modified") if isinstance(result.data, dict) else None
            weg.append({"id": kennung, "modified": modified})
    if not weiter():  # auch keine Gegenprobe mehr
        ergebnis.hinweis = "Zeitfenster abgelaufen, nichts markiert"
        return ergebnis
    if not weg:
        return ergebnis
    ergebnis.abrufe += 1
    if not _liefert(await abrufen(probe), probe):
        ergebnis.hinweis = "zweite Gegenprobe gescheitert, nichts markiert"
        return ergebnis
    for item in weg:
        ergebnis.markiert += await markieren(item)
    return ergebnis
