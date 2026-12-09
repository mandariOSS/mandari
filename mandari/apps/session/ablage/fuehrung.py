# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Führungsstatus eines Dokuments im Phasenmodell (Issue #154).

- **mandari führt** (``FUEHRT_MANDARI``): bis zum Abschluss; Ändern, Ersetzen und Löschen wie bisher.
- **Übergabe an das DMS** (``IN_UEBERGABE``): Der Abschluss hat die Übergabe ausgelöst. Ab hier ist die Kopie
  schreibgeschützt, damit zwischen Abschluss und Übergabe nichts anderes ins DMS geht als das Original.
- **Original im DMS** (``FUEHRT_DMS``): Das DMS hat das Dokument unter seiner Kennung übernommen. mandari behält eine
  schreibgeschützte, verknüpfte Kopie („Im DMS öffnen“).

Schreibgeschützt heißt: Name und Metadaten bleiben, Löschen geht nicht. Eine Änderung entsteht nur als **neue Fassung**
(Anlage ersetzen); damit führt wieder mandari, bis die neue Fassung übergeben ist (``dms_kennung`` bleibt für die
Fassung im DMS). Öffentlich oder nichtöffentlich bleibt umstellbar, das betrifft nur die Veröffentlichung in mandari.
"""

from __future__ import annotations

from typing import Final

from django.utils import timezone

from apps.session.models import FUEHRT_DMS, FUEHRT_MANDARI, IN_UEBERGABE, SessionFile

SCHREIBGESCHUETZT: Final = (
    "Das Original dieses Dokuments liegt im DMS; die Kopie in mandari ist schreibgeschützt. Änderungen gehen nur als "
    "neue Fassung, die erneut übergeben wird."
)
UEBERGABE_LAEUFT: Final = (
    "Dieses Dokument wird gerade an das DMS übergeben. Eine neue Fassung geht, sobald die Übergabe abgeschlossen ist."
)
NICHT_IN_UEBERGABE: Final = "Für dieses Dokument läuft keine Übergabe an das DMS."
KENNUNG_FEHLT: Final = "Das DMS hat keine Kennung für das Dokument genannt."


class FuehrungError(Exception):
    """Übergang im Führungsstatus nicht möglich; die Meldung ist ein fester Satz für die Oberfläche."""


def schreibgeschuetzt(datei: SessionFile) -> bool:
    """Ist die Kopie in mandari schreibgeschützt (Übergabe läuft oder Original im DMS)?"""
    return datei.fuehrung in (IN_UEBERGABE, FUEHRT_DMS)


def uebergabe_laeuft(datei: SessionFile) -> bool:
    """Läuft die Übergabe an das DMS (dann auch keine neue Fassung)?"""
    return datei.fuehrung == IN_UEBERGABE


def wartet_auf_uebergabe(datei: SessionFile) -> bool:
    """Neue Fassung eines schon übergebenen Dokuments, die noch nicht im DMS liegt."""
    return datei.fuehrung == FUEHRT_MANDARI and bool(datei.dms_kennung)


def uebergabe_beginnen(datei: SessionFile) -> None:
    """Abschluss erreicht: Die Übergabe beginnt, ab jetzt ist die Kopie schreibgeschützt. Speichert nur diese Spalte."""
    datei.fuehrung = IN_UEBERGABE
    datei.save(update_fields=["fuehrung"])


def uebergeben(datei: SessionFile, *, kennung: str, adresse: str = "") -> None:
    """
    Das DMS hat die aktuelle Fassung unter ``kennung`` übernommen: Original im DMS, Kopie schreibgeschützt.

    Nur während einer Übergabe (sonst ``FuehrungError``). ``adresse`` ist der Weg „Im DMS öffnen“, falls das DMS einen
    nennt.
    """
    if datei.fuehrung != IN_UEBERGABE:
        raise FuehrungError(NICHT_IN_UEBERGABE)
    kennung = (kennung or "").strip()
    if not kennung:
        raise FuehrungError(KENNUNG_FEHLT)
    datei.fuehrung = FUEHRT_DMS
    datei.dms_kennung = kennung[:300]
    datei.dms_adresse = (adresse or "").strip()[:1000]
    datei.uebergeben_am = timezone.now()
    datei.uebergeben_fassung = datei.version
    datei.save(update_fields=["fuehrung", "dms_kennung", "dms_adresse", "uebergeben_am", "uebergeben_fassung"])


def neue_fassung(datei: SessionFile) -> None:
    """Nach dem Ersetzen eines übergebenen Dokuments führt wieder mandari, bis die neue Fassung übergeben ist."""
    if datei.fuehrung != FUEHRT_MANDARI:
        datei.fuehrung = FUEHRT_MANDARI
        datei.save(update_fields=["fuehrung"])
