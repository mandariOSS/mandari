# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Löschmarken von ALLRIS einzeln nachprüfen und falsche zurücknehmen (Issue #2000).

ALLRIS setzt für einzelne Vorlagen, Punkte und Dateien wiederholt Löschmarken und nimmt sie nach Stunden bis Tagen
zurück, ohne ``modified`` zu ändern (der Wert bleibt der 1. Januar 2000). Kein Abgleich nach Änderungen sieht die
Rücknahme, erst der nächste Vollabgleich. Befund am 27.12.2026: Sechs Vorlagen in Bonn und eine in Osnabrück standen bis
zu vier Wochen als gelöscht im Bestand, obwohl die Quelle sie anbot; bei einer hatte die Marke in vier Wochen sechsmal
gewechselt. Die Reifezeit (``loeschmarken_reife_stunden``) hält nur kurze Marken zurück.

Für Quellen mit Reifezeit fragt der Abgleich deshalb nach den Listen die Vorlagen und Sitzungen einzeln ab, die gelöscht
sind oder zu denen gelöschte Beratungen, Punkte oder Dateien gehören: Löschungen der letzten ``FRISCH`` alle
``RUNDE_FRISCH``, alle übrigen alle ``RUNDE_ALLE``, höchstens ``KONTINGENT`` Abrufe je Lauf. Liefert die Quelle das
Objekt regulär, speichert der Abgleich es wie sonst und hebt die Markierung damit auf. Bleibt es gelöscht oder gibt die
Quelle es nicht heraus, ändert sich nichts. Rücknahmen aus Datenschutzgründen sind ausgenommen.

Takt, Kennung, robots.txt und Abruffenster gelten wie beim übrigen Abruf. Eine Störung oder Sperre beendet die Prüfung
für diesen Lauf.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any, Final

from src.client.oparl_client import FetchResult
from src.sync.beratungen_nachladen import objekt, speichern_versuchen
from src.sync.luecken_nachladen import Ergebnis

#: Abrufe je Lauf einer Kommune
KONTINGENT: Final = 60
#: Löschungen dieses Zeitraums gelten als frisch: Dort wechselt ALLRIS die Marke
FRISCH: Final = timedelta(days=14)
RUNDE_FRISCH: Final = timedelta(hours=6)
RUNDE_ALLE: Final = timedelta(days=7)
#: Schlüssel der beiden Runden in ``sync_config["luecken_nachladen_stand"]``
STAND_FRISCH: Final = "loeschmarken_frisch"
STAND_ALLE: Final = "loeschmarken_alle"

_TYPEN: Final = {"meeting": "Meeting", "paper": "Paper"}


def ohne_geloeschte(wert: Any) -> Any:
    """
    Objekt ohne eingebettete Objekte mit Löschmarke. Der Speicher hebt die Markierung jedes eingebetteten Objekts auf,
    das er bekommt; eine weiter gültige Marke bliebe sonst nur bis zum nächsten Abgleich stehen.
    """
    if isinstance(wert, dict):
        return {k: ohne_geloeschte(v) for k, v in wert.items() if not _geloescht(v)}
    if isinstance(wert, list):
        return [ohne_geloeschte(v) for v in wert if not _geloescht(v)]
    return wert


def _geloescht(wert: Any) -> bool:
    return isinstance(wert, dict) and wert.get("deleted") is True


async def pruefen(
    objekte: Sequence[tuple[str, str]],
    *,
    abrufen: Callable[[str], Awaitable[FetchResult]],
    speichern: Callable[[str, dict[str, Any]], Awaitable[bool]],
    weiter: Callable[[], bool],
) -> tuple[Ergebnis, list[tuple[str, str]]]:
    """
    Vorlagen und Sitzungen ``(Art, Kennung)`` nacheinander abrufen; was die Quelle regulär liefert, speichern.
    ``weiter``: Zeitfenster noch offen. Rückgabe: Zählung und die gespeicherten Objekte.
    """
    ergebnis = Ergebnis()
    gespeichert: list[tuple[str, str]] = []
    for art, kennung in objekte:
        if not weiter():
            ergebnis.abbruch = "Abruffenster beendet"
            break
        abruf = await abrufen(kennung)
        ergebnis.abrufe += 1
        ergebnis.zuletzt = kennung
        if abruf.error_kind is not None:
            ergebnis.abbruch = abruf.error or abruf.error_kind
            break
        daten = objekt(abruf, _TYPEN[art], kennung)
        if daten is not None and await speichern_versuchen(speichern, art, ohne_geloeschte(daten)):
            ergebnis.gespeichert += 1
            gespeichert.append((art, kennung))
    return ergebnis, gespeichert
