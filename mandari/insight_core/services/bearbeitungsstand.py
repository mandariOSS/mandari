# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Was wurde daraus?“ (Issue #2024): Stand eines Antrags nach dem Bericht der Verwaltung.

Verweist der Rat einen Antrag, endet sein Beratungsverlauf oft dort. Wie es weitergeht, steht in einem eigenen Bericht
(Münster: halbjährlich „Bearbeitungsstand der Ratsanträge“). Dieses Modul liest ihn (``bearbeitungsstand_lesen``) und
hängt jeden Eintrag mit Datum, Datei und Seite an seinen Antrag:

- **Abonnement** ``insight.bearbeitungsstand``: Sobald der Text eines Berichts erkannt ist
  (``ris.file.text_extracted``), entstehen seine Einträge neu. Andere Dateien kosten eine Abfrage je Stapel.
- **Bestand:** ``manage.py bearbeitungsstand_einlesen`` liest vorhandene Berichte, auch nach einer besseren Leseregel.
- **Zuordnung** über die Antragsnummer in derselben Kommune, und nur, wenn auch der Titel passt. Was nicht sicher
  zuzuordnen ist, bleibt weg.

Wie ein Stand auf der Vorgangsseite (``vorgang_weg``) und im Feed (``feed_eintraege``) heißt, steht ebenfalls hier.
Welche Vorlage ein Bericht ist, entscheidet ihr Titel; ob sie lesbar ist, ihr Aufbau. Eine Vorlage mit anderem Aufbau
ergibt keine Einträge. Je weitere Kommune braucht eine eigene Leseregel.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from django.db import transaction
from django.urls import reverse
from mandari_dokumente import MAX_TEXT_CHARS

from hub.ris import selectors as ris_selectors

from ..models import Bearbeitungsstand
from . import bearbeitungsstand_lesen as leseregel

if TYPE_CHECKING:
    from apps.events.models import Event
    from apps.events.registry import Delivery

logger = logging.getLogger(__name__)

NAME: Final = "insight.bearbeitungsstand"
TYPES: Final = ("ris.file.text_extracted",)
BATCH: Final = 200
QUEUE: Final = "default"

#: Grobe Vorauswahl in der Datenbank; genau entscheidet ``bearbeitungsstand_lesen.ist_bericht``
_IM_TITEL: Final = "bearbeitungsstand"

TITEL: Final = {
    Bearbeitungsstand.Stand.OFFEN: "Verwaltung: noch nicht erledigt",
    Bearbeitungsstand.Stand.ERLEDIGT: "Verwaltung: erledigt",
    Bearbeitungsstand.Stand.ERLEDIGT_VERWALTUNG: "Aus Sicht der Verwaltung erledigt",
}
#: Zeitangabe mit Jahr („4. Quartal 2026“); längere Angaben sind Sätze, „mit A-R/0074/2021“ nennt kein Jahr
_JAHR: Final = re.compile(r"(?<!\d)20\d\d(?!\d)")
_NUMMER: Final = re.compile(r"[A-ZÄÖÜ-]+/\d{4}/\d{4}")
_ZEITPUNKT_ZEICHEN: Final = 45
_ZEITPUNKT_OFFEN: Final = re.compile(r"(?:zurzeit |derzeit |aktuell )?(?:noch )?(?:offen|unklar|nicht absehbar)")
_QUARTAL: Final = re.compile(r"([1-4])\. ?Quartal")
_HALBJAHR: Final = re.compile(r"([12])\. ?(?:Halbjahr|Jahreshälfte)")


def berichte(datei_ids: Iterable[object] | None = None) -> list[Any]:
    """Dateien (mit Vorlage), die nach dem Titel der Vorlage ein Bericht sind; ohne Datum lässt er sich nicht einordnen."""
    dateien = ris_selectors.visible_files_of_papers_named(_IM_TITEL, file_ids=datei_ids)
    return [d for d in dateien if d.paper is not None and d.paper.date and leseregel.ist_bericht(d.paper.name)]


def _zeilen(datei: Any) -> list[Bearbeitungsstand]:
    text = ris_selectors.text_starts_of_files([datei.pk], max_chars=MAX_TEXT_CHARS).get(datei.pk, "")
    eintraege = leseregel.lesen(text)
    bericht = datei.paper
    antraege = ris_selectors.public_papers_by_references([bericht.body_id], [e.nummer for e in eintraege])
    zeilen = []
    for eintrag in eintraege:
        antrag = antraege.get(eintrag.nummer)
        if antrag is None or not leseregel.titel_passt(eintrag, antrag.name):
            continue
        begruendung = eintrag.begruendung
        if eintrag.stand == leseregel.ERLEDIGT_VERWALTUNG:
            begruendung = leseregel.begruendung_nach_titel(eintrag.betreff, antrag.name)
        zeilen.append(
            Bearbeitungsstand(
                paper_id=antrag.pk,
                body_id=bericht.body_id,
                bericht_id=bericht.pk,
                datei_id=datei.pk,
                berichtet_am=bericht.date,
                seite=eintrag.seite,
                stand=eintrag.stand,
                begruendung=begruendung,
                zeitpunkt=eintrag.zeitpunkt,
                vorlage=eintrag.vorlage,
                gremium=eintrag.gremium,
                sitzung=eintrag.sitzung,
                ergebnis=eintrag.ergebnis,
            )
        )
    if eintraege:
        logger.info(
            "Bearbeitungsstand %s: %d Einträge gelesen, %d Anträgen zugeordnet",
            bericht.reference,
            len(eintraege),
            len(zeilen),
        )
    return zeilen


def einlesen(datei: Any, *, speichern: bool = True) -> int:
    """
    Einträge eines Berichts neu anlegen; Rückgabe: Zahl der zugeordneten Anträge. Ohne Einträge (Anlage, anderer
    Aufbau) bleibt, was eine andere Datei desselben Berichts ergeben hat.
    """
    zeilen = _zeilen(datei)
    if zeilen and speichern:
        with transaction.atomic():
            Bearbeitungsstand.objects.filter(bericht_id=datei.paper_id).delete()
            Bearbeitungsstand.objects.bulk_create(zeilen)
    return len(zeilen)


def bearbeitungsstand_abonnement(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements: Berichte mit neuem Text einlesen (idempotent, je Bericht ersetzend)."""
    dateien: set[uuid.UUID] = set()
    for event in events:
        try:
            dateien.add(uuid.UUID(str(event.aggregate_id)))
        except (TypeError, ValueError):
            continue
    if not dateien:
        return
    for datei in berichte(dateien):
        einlesen(datei, speichern=not delivery.shadow)


def staende(paper: Any) -> list[Bearbeitungsstand]:
    """
    Stände eines Antrags, ältester Bericht zuerst. Ist der Bericht oder seine Datei gelöscht oder zurückgenommen,
    zählt er nicht mehr, auch nicht sein Wortlaut. ``bericht`` und ``erledigt_mit`` tragen die Vorlagen für die
    Verweise (``erledigt_mit`` nur, wenn im Bestand).
    """
    zeilen = list(Bearbeitungsstand.objects.filter(paper_id=paper.pk))
    if not zeilen:
        return []
    vorlagen = ris_selectors.public_papers_by_ids([paper.body_id], [z.bericht_id for z in zeilen])
    dateien = {datei.pk for datei in ris_selectors.visible_files_of_papers(vorlagen)}
    folgen = ris_selectors.public_papers_by_references([paper.body_id], [z.vorlage for z in zeilen])
    sichtbar = []
    for zeile in zeilen:
        bericht = vorlagen.get(zeile.bericht_id)
        if bericht is None or zeile.datei_id not in dateien:
            continue
        zeile.bericht = bericht
        zeile.erledigt_mit = folgen.get(zeile.vorlage)
        sichtbar.append(zeile)
    return sichtbar


def fundstelle(stand: Any) -> tuple[str, str]:
    """Verweis auf die Seite des Berichts: „V/0337/2026, Seite 16“ und die Adresse der Datei an dieser Seite."""
    adresse = reverse("insight_core:insight:file_proxy", args=[stand.datei_id])
    return f"{stand.bericht.reference or 'der Verwaltung'}, Seite {stand.seite}", f"{adresse}#page={stand.seite}"


def erledigt_womit(stand: Any) -> str:
    """„mit V/0083/2025, Rat am 02.07.2025: einstimmig beschlossen“; nur, was der Bericht nennt."""
    beratung = f"{stand.gremium} am {stand.sitzung:%d.%m.%Y}" if stand.sitzung else ""
    if beratung and stand.ergebnis:
        beratung += f": {stand.ergebnis}"
    return ", ".join(teil for teil in (f"mit {stand.vorlage}" if stand.vorlage else "", beratung) if teil)


def satz(stand: Any) -> str:
    """Der Stand als Satz („Laut Bericht der Verwaltung vom 18.09.2026 noch nicht erledigt.“)."""
    vom = f"Bericht der Verwaltung vom {stand.berichtet_am:%d.%m.%Y}"
    if stand.stand == Bearbeitungsstand.Stand.ERLEDIGT:
        womit = erledigt_womit(stand)
        return f"Laut {vom} erledigt{f' ({womit})' if womit else ''}."
    if stand.stand == Bearbeitungsstand.Stand.ERLEDIGT_VERWALTUNG:
        return f"Laut {vom} aus Sicht der Verwaltung erledigt."
    return f"Laut {vom} noch nicht erledigt."


def _jahre(angabe: str) -> list[int]:
    return [int(jahr) for jahr in _JAHR.findall(_NUMMER.sub("", angabe))]


def zeitpunkt(stand: Any) -> str:
    """Der genannte Zeitpunkt, wenn er einer ist („4. Quartal 2026“); leer bei „offen“ und bei ganzen Sätzen."""
    angabe = stand.zeitpunkt.strip(" .")
    return angabe if len(angabe) <= _ZEITPUNKT_ZEICHEN and _jahre(angabe) else ""


def zeitpunkt_offen(stand: Any) -> bool:
    """Sagt der Bericht nur, dass der Zeitpunkt offen ist? Dann gibt es nichts zu zitieren."""
    return bool(_ZEITPUNKT_OFFEN.fullmatch(stand.zeitpunkt.strip(" .").lower()))


def verstrichen(angabe: str, heute: date) -> bool:
    """
    Liegt der genannte Zeitpunkt sicher in der Vergangenheit? Quartal und Halbjahr zählen bis zu ihrem Ende, alles
    andere („Frühjahr 2026“) bis zum Jahresende.
    """
    jahre = _jahre(angabe)
    if not jahre:
        return False
    monat = 12
    if quartale := _QUARTAL.findall(angabe):
        monat = int(quartale[-1]) * 3
    elif halbjahre := _HALBJAHR.findall(angabe):
        monat = int(halbjahre[-1]) * 6
    return (heute.year, heute.month) > (max(jahre), monat)
