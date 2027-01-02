# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesbare Beigaben im Gesamtexport (Issue #1795): CSV-Tabellen und PDF/A.

Die vollständigen Daten stehen in den JSON-Dateien; diese hier sind eine Auswahl zum direkten Öffnen. Ein einzelner nicht
lesbarer Wert oder ein nicht setzbares Dokument hält den Export deshalb nicht auf.

CSV: UTF-8 mit BOM (so erkennt Excel die Umlaute), Semikolon, Zeilenende CRLF, Zeiten nach ISO 8601 in der Zeitzone der
Installation. Zellen, die ein Tabellenprogramm als Formel ausführen würde, sind entschärft (``apps.common.csv_safety``).
"""

from __future__ import annotations

import io
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import date, datetime
from typing import Any, Final

from django.db.models import QuerySet
from django.utils import timezone

from apps.common import csv_safety
from apps.common.encryption import DecryptionError
from apps.common.feldverschluesselung import Unlesbar

from .lauf import Lauf

logger = logging.getLogger(__name__)

SEITE: Final = 500
NICHT_LESBAR: Final = "nicht lesbar"

#: Überschrift und Wert einer Spalte
type Spalte = tuple[str, Callable[[Any], Any]]


def zelle(wert: Any) -> Any:
    if isinstance(wert, Unlesbar):
        return NICHT_LESBAR
    if isinstance(wert, bool):
        return "ja" if wert else "nein"
    if isinstance(wert, datetime):
        return (timezone.localtime(wert) if timezone.is_aware(wert) else wert).isoformat(timespec="minutes")
    if isinstance(wert, date):
        return wert.isoformat()
    if isinstance(wert, list | tuple | set):
        return ", ".join(str(teil) for teil in wert)
    return wert


def _wert(objekt: Any, lesen: Callable[[Any], Any]) -> Any:
    try:
        return zelle(lesen(objekt))
    except DecryptionError:
        return NICHT_LESBAR


def _seiten(abfrage: QuerySet[Any]) -> Iterator[tuple[list[Any], list[Any]]]:
    """Seiten in der Reihenfolge der Abfrage, dazu die Kennungen, die sich nicht laden ließen."""
    kennungen = list(abfrage.values_list("pk", flat=True))
    for start in range(0, len(kennungen), SEITE):
        seite = kennungen[start : start + SEITE]
        unlesbar: list[Any] = []
        try:
            gefunden = {objekt.pk: objekt for objekt in abfrage.filter(pk__in=seite)}
        except DecryptionError:
            gefunden = {}
            for kennung in seite:
                try:
                    gefunden.update({objekt.pk: objekt for objekt in abfrage.filter(pk=kennung)})
                except DecryptionError:
                    unlesbar.append(kennung)
        yield [gefunden[kennung] for kennung in seite if kennung in gefunden], unlesbar


def tabelle(lauf: Lauf, pfad: str, abfrage: QuerySet[Any], spalten: Sequence[Spalte]) -> Iterator[bytes]:
    """Eine CSV-Tabelle ins Paket schreiben, eine Zeile je Datensatz der Abfrage; ohne Datensätze entfällt sie."""
    if not abfrage.exists():
        return

    def stuecke() -> Iterator[bytes]:
        puffer = io.StringIO(newline="")
        schreiber = csv_safety.writer(puffer, delimiter=";", lineterminator="\r\n")
        puffer.write("\ufeff")
        schreiber.writerow([kopf for kopf, _ in spalten])
        for objekte, unlesbar in _seiten(abfrage):
            schreiber.writerows([_wert(objekt, lesen) for _, lesen in spalten] for objekt in objekte)
            for kennung in unlesbar:
                lauf.fehlt(abfrage.model._meta.label, kennung, f"data/{pfad}: Zeile fehlt, Datensatz nicht lesbar")
            yield puffer.getvalue().encode("utf-8")
            puffer.seek(0)
            puffer.truncate()

    yield from lauf.paket.nutzdatei(pfad, stuecke())


def dokument(lauf: Lauf, ordner: str, name: str, objekt: Any, erzeugen: Callable[[], bytes]) -> Iterator[bytes]:
    """
    Ein erzeugtes Dokument (PDF/A, HTML) ins Paket schreiben. Lässt es sich nicht erzeugen, steht das in der Beschreibung;
    seine Inhalte sind trotzdem im Export, in den Datensätzen.
    """
    try:
        inhalt = erzeugen()
    except Exception as fehler:  # noqa: BLE001 – Umwandler werfen beliebige Fehler; einer soll nicht alles aufhalten
        logger.warning("Gesamtexport: %s %s nicht erzeugt (%s)", objekt._meta.label, objekt.pk, type(fehler).__name__)
        lauf.fehlt(objekt._meta.label, objekt.pk, f"data/{ordner}: Dokument ließ sich nicht erzeugen")
        return
    yield from lauf.paket.nutzdatei(lauf.paket.freier_pfad(ordner, name), (inhalt,), len(inhalt))


def einzeln(abfrage: QuerySet[Any]) -> Iterable[Any]:
    """Alle Objekte einer Abfrage, seitenweise geladen; nicht lesbare fehlen (sie stehen schon bei den Datensätzen)."""
    for objekte, _ in _seiten(abfrage):
        yield from objekte
