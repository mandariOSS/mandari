# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen und Beratungen, die der eigene Bestand nennt und die ihm fehlen, einzeln nachladen.

Manche Quellen liefern ihre Listen nicht vollständig: SD.NET RIM bettet in jede Seite der Sitzungsliste alle
Tagesordnungen ein und bricht nach Minuten ab. Der Bestand kennt die Kennungen trotzdem, weil jede Vorlage die Sitzungen
ihrer Beratungen nennt und jeder Tagesordnungspunkt seine Beratung. Befund am 27.12.2026: In Bochum fehlten 4.221
genannte Sitzungen, in Erftstadt 1.330, in Moers 1.128, in Hamm 15.111 genannte Beratungen samt ihren Vorlagen. Einzeln
gibt die Quelle jedes Objekt in 0,2 bis 4 Sekunden heraus.

Nach den Listen einer Kommune fragt der Abgleich deshalb höchstens ``sync_config["luecken_nachladen"]`` fehlende
Objekte ab (Standard ``STANDARD_KONTINGENT``, ``0`` schaltet aus), zuerst Sitzungen, dann Beratungen mit unbekannter
Vorlage. Er geht die Kennungen der Reihe nach durch und merkt sich je Kommune nur die letzte
(``sync_config["luecken_nachladen_stand"]``); so hält kein Objekt, das die Quelle nicht freigibt, die übrigen auf. Ist
er durch, beginnt die nächste Runde nach ``RUNDE_NACH``. Neue Lücken der anstehenden Sitzungen schließt weiter
``beratungen_nachladen`` bei jedem Lauf.

Takt, Kennung, robots.txt und Abruffenster gelten wie beim übrigen Abruf. Eine Störung (Zeitüberschreitung, HTTP 429
oder 5xx) oder Sperre beendet das Nachladen für diesen Lauf. Fehler halten den Abgleich nicht auf.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from urllib.parse import urlparse

from src.client.oparl_client import FetchResult
from src.sync.beratungen_nachladen import objekt, speichern_versuchen

#: Schlüssel in ``sync_config``: Abrufe je Lauf einer Kommune (``0``: aus)
KONTINGENT_SCHLUESSEL: Final = "luecken_nachladen"
STANDARD_KONTINGENT: Final = 60
#: Eine Runde über alle fehlenden Kennungen beginnt frühestens so lange nach dem Ende der vorigen
RUNDE_NACH: Final = timedelta(days=7)
SITZUNGEN: Final = "sitzungen"
BERATUNGEN: Final = "beratungen"


def kontingent(sync_config: Mapping[str, Any] | None) -> int:
    """Abrufe je Lauf aus ``sync_config["luecken_nachladen"]`` (ganze Zahl ≥ 0), sonst der Standard."""
    wert = (sync_config or {}).get(KONTINGENT_SCHLUESSEL)
    if isinstance(wert, bool) or not isinstance(wert, int) or wert < 0:
        return STANDARD_KONTINGENT
    return wert


@dataclass(frozen=True)
class Runde:
    """Stand einer Runde: bis zu welcher Kennung sie kam und wann die letzte vollständige endete."""

    nach: str = ""
    fertig: datetime | None = None

    @classmethod
    def lesen(cls, wert: Any) -> Runde:
        if not isinstance(wert, Mapping):
            return cls()
        nach, fertig = wert.get("nach"), wert.get("fertig")
        zeit = None
        if isinstance(fertig, str):
            try:
                zeit = datetime.fromisoformat(fertig)
            except ValueError:
                zeit = None
        return cls(nach if isinstance(nach, str) else "", zeit if zeit is not None and zeit.tzinfo else None)

    def als_dict(self) -> dict[str, str]:
        werte = {"nach": self.nach} if self.nach else {}
        if self.fertig is not None:
            werte["fertig"] = self.fertig.isoformat(timespec="seconds")
        return werte

    def faellig(self, jetzt: datetime, nach: timedelta = RUNDE_NACH) -> bool:
        """Läuft die Runde noch, oder ist das Ende der letzten mindestens ``nach`` her?"""
        return bool(self.nach) or self.fertig is None or jetzt - self.fertig >= nach

    def weiter(self, zuletzt: str | None, *, durch: bool, jetzt: datetime) -> Runde:
        """Stand nach einem Lauf: durch alle Kennungen (``durch``) oder bis ``zuletzt``."""
        return Runde("", jetzt) if durch else Runde(zuletzt or self.nach, self.fertig)


def auf_dem_server(kennungen: Sequence[str], host: str) -> list[str]:
    """Nur Adressen auf dem Server der Kommune, keine synthetischen Kennungen (``#``)."""
    return [k for k in kennungen if "#" not in k and urlparse(k).netloc == host]


def mit_stoerung(abruf: FetchResult) -> FetchResult:
    """
    Zeitüberschreitung, Verbindungsfehler, HTTP 429 und 5xx als Störung kennzeichnen (``error_kind``): Danach fragt der
    Lauf nicht weiter an. HTTP 401, 403, 404 und 410 sind Antworten zu diesem einen Objekt.
    """
    if abruf.error and abruf.error_kind is None:
        status = abruf.status_code
        if status in (0, 429) or status >= 500:
            abruf.error_kind = "stoerung"
    return abruf


@dataclass
class Ergebnis:
    """Zählung eines Laufs über einzelne Objekte."""

    abrufe: int = 0
    gespeichert: int = 0
    #: Letzte abgefragte Kennung, auch wenn sie scheiterte
    zuletzt: str | None = None
    #: Grund, aus dem der Lauf vorzeitig endete (Sperre, Störung, Fensterende)
    abbruch: str | None = None


async def sitzungen(
    kennungen: Sequence[str],
    *,
    abrufen: Callable[[str], Awaitable[FetchResult]],
    speichern: Callable[[str, dict[str, Any]], Awaitable[bool]],
    weiter: Callable[[], bool],
) -> Ergebnis:
    """Die Sitzungen ``kennungen`` nacheinander abrufen und speichern; ``weiter``: Zeitfenster noch offen."""
    ergebnis = Ergebnis()
    for kennung in kennungen:
        if not weiter():
            ergebnis.abbruch = "Abruffenster beendet"
            break
        abruf = await abrufen(kennung)
        ergebnis.abrufe += 1
        ergebnis.zuletzt = kennung
        if abruf.error_kind is not None:
            ergebnis.abbruch = abruf.error or abruf.error_kind
            break
        daten = objekt(abruf, "Meeting", kennung)
        if daten is not None and await speichern_versuchen(speichern, "meeting", daten):
            ergebnis.gespeichert += 1
    return ergebnis
