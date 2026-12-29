# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorgänge einer festen Auswahl im Bürgerportal: Seiten je Stadtteil (Issue #2030) und je Thema (Issue #2032).

- ``Zuordnung``: welche Vorgänge der letzten ``ZEITRAUM_MONATE`` zu welchem Stadtteil oder Thema gehören. Der Zeitplan
  rechnet sie stündlich, ``merken`` und ``gemerkt`` legen sie in den Zwischenspeicher. Dort stehen nur Kennungen.
- ``inhalt``: was auf der Seite steht („Das steht an“, „Zuletzt“). Seiten und Feeds lesen die Vorgänge bei jedem Aufruf
  über die öffentlichen Selektoren: Was die Kommune zurücknimmt, verschwindet sofort.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from django.core.cache import cache
from django.core.paginator import Page, Paginator
from django.db.models import Q, QuerySet
from django.utils import timezone

from hub.ris import selectors as ris_selectors

from ..models import OParlBody, OParlPaper
from . import fraktionskuerzel, kurzfassung
from .ergebnis import Ergebnis, ergebnis

#: So weit zurück reichen Zuordnung, Seiten und Übersichten
ZEITRAUM_MONATE: Final = 24
ZEITRAUM: Final = timedelta(days=731)
#: So viele Vorgänge je Stadtteil oder Thema merkt sich die Zuordnung (neueste zuerst)
JE_ZIEL: Final = 1000
#: So viele angesetzte Beratungen stehen offen da, weitere zum Aufklappen; „Zuletzt“ blättert weiter
ANGESETZT_OFFEN: Final = 10
ZULETZT_JE_SEITE: Final = 20
#: Der Zeitplan rechnet stündlich; fällt er aus, gilt die Zuordnung noch so lange (Sekunden)
CACHE_SEKUNDEN: Final = 6 * 3600
_CACHE_FASSUNG: Final = 1


# =============================================================================
# Zuordnung
# =============================================================================


@dataclass(frozen=True)
class Zuordnung:
    """Kennungen der Vorgänge je Ziel (Slug), neueste zuerst; ``anzahl`` ohne die Grenze ``JE_ZIEL``."""

    vorgaenge: Mapping[str, Sequence[str]]
    anzahl: Mapping[str, int]
    #: Zahl der Vorgänge mit mindestens einem Ziel
    gesamt: int


LEER: Final = Zuordnung({}, {}, 0)


def sammeln(paare: Iterable[tuple[Any, Iterable[str]]]) -> Zuordnung:
    """Zuordnung aus (Kennung, Ziele) in der Reihenfolge der Vorgänge."""
    kennungen: dict[str, list[str]] = defaultdict(list)
    anzahl: dict[str, int] = defaultdict(int)
    gesamt = 0
    for kennung, ziele in paare:
        gefunden = False
        for slug in ziele:
            gefunden = True
            anzahl[slug] += 1
            if len(kennungen[slug]) < JE_ZIEL:
                kennungen[slug].append(str(kennung))
        gesamt += gefunden
    return Zuordnung(dict(kennungen), dict(anzahl), gesamt)


def _schluessel(art: str, body_id: Any) -> str:
    return f"insight:vorgangsauswahl:{_CACHE_FASSUNG}:{art}:{body_id}"


def merken(art: str, body_id: Any, stand: Zuordnung, *, sichtbar: bool) -> None:
    werte = {"vorgaenge": stand.vorgaenge, "anzahl": stand.anzahl, "gesamt": stand.gesamt}
    key = _schluessel(art, body_id)
    # Die Navigation braucht auf jeder Seite nur die Sichtbarkeit, keine Tausende Vorgangskennungen.
    cache.set_many({key: werte, f"{key}:sichtbar": sichtbar}, CACHE_SEKUNDEN)


def bereiche(body: OParlBody) -> set[str]:
    """Vorberechnete Bereiche der Kommune. Ohne Cache bleibt die Navigation klein."""
    keys = {f"{_schluessel(art, body.pk)}:sichtbar": art for art in ("themen", "stadtteile")}
    return {keys[key] for key, sichtbar in cache.get_many(list(keys)).items() if sichtbar}


def gemerkt(art: str, body_id: Any) -> Zuordnung | None:
    werte = cache.get(_schluessel(art, body_id))
    return Zuordnung(werte["vorgaenge"], werte["anzahl"], werte["gesamt"]) if isinstance(werte, dict) else None


def vorgaenge_im_zeitraum(body: OParlBody, seit: datetime) -> QuerySet[OParlPaper, tuple[Any, str | None]]:
    """(Kennung, Titel) der öffentlichen Vorgänge seit ``seit``, neueste zuerst."""
    return (
        ris_selectors.public_papers([body])
        .filter(Q(date__gte=seit.date()) | Q(date__isnull=True, oparl_created__gte=seit))
        .order_by("-date", "-oparl_created", "pk")
        .values_list("pk", "name")
    )


@dataclass(frozen=True)
class Verweis:
    """Ein Stadtteil oder Thema in einer Auswahl: Name, Slug und Zahl seiner Vorgänge."""

    name: str
    slug: str
    anzahl: int


# =============================================================================
# Inhalt einer Seite
# =============================================================================


@dataclass
class Eintrag:
    """Ein Vorgang auf der Seite mit seiner nächsten oder letzten Beratung (ohne Beratung ohne ``zeitpunkt``)."""

    vorgang: OParlPaper
    zeitpunkt: datetime | None
    gremium: str
    ergebnis: Ergebnis | None
    #: Zahl der Vorgänge mit gleichem Titel vom selben Tag, die dieser Eintrag vertritt (mit ihm)
    gleiche: int = 1


@dataclass
class Inhalt:
    #: Nur auf der ersten Seite; ``weitere``: angesetzte Beratungen über ``ANGESETZT_OFFEN`` hinaus
    angesetzt: list[Eintrag]
    weitere: list[Eintrag]
    zuletzt: list[Eintrag]
    #: Seite der Liste „Zuletzt“ (für die Seitenwahl)
    seite: Page[Any]
    #: Zahl der Vorgänge im Zeitraum
    anzahl: int
    #: Alle Vorgänge der Seite, auch die gleichlautenden hinter einem Eintrag
    vorgaenge: Mapping[uuid.UUID, OParlPaper]

    @property
    def mit_kurzfassung(self) -> bool:
        return any(getattr(e.vorgang, "vorschau", "") for e in (*self.angesetzt, *self.weitere, *self.zuletzt))


#: Vorgang und Beginn der Beratung, mit der er in der Liste steht (ohne Beratung: ``None``)
_Zeile = tuple[uuid.UUID, datetime | None]


def kennungen(stand: Zuordnung, slug: str) -> list[uuid.UUID]:
    """Kennungen der Vorgänge eines Ziels, neueste zuerst."""
    return [uuid.UUID(kennung) for kennung in stand.vorgaenge.get(slug, ())]


def inhalt(
    body: OParlBody, stand: Zuordnung, slug: str, jetzt: datetime | None = None, *, seite: str | int = 1
) -> Inhalt:
    """
    Angesetzte Beratungen (nächste zuerst) und zuletzt Beratenes (neuestes zuerst), jeder Vorgang einmal. Vorgänge mit
    gleichem Titel zum selben Termin (ein Antrag und die Vorlage dazu) stehen als ein Eintrag da.
    """
    jetzt = jetzt or timezone.now()
    daten = (
        ris_selectors.public_papers([body])
        .filter(pk__in=kennungen(stand, slug))
        .order_by("-date", "pk")
        .values_list("pk", "name", "date")
    )
    # Zum Sortieren reichen die Termine; den Beratungsverlauf mit Ergebnis lesen erst die gezeigten Vorgänge
    termine = ris_selectors.public_consultation_dates(kennung for kennung, _, _ in daten)
    # Je Gruppe (Zeitpunkt, Titel): beide Listen sortieren nach dem Zeitpunkt
    angesetzt: dict[tuple[str, str], list[_Zeile]] = defaultdict(list)
    zuletzt: dict[tuple[str, str], list[_Zeile]] = defaultdict(list)
    for kennung, name, datum in daten:
        titel = " ".join((name or str(kennung)).casefold().split())
        beginne = termine.get(kennung, [])
        kommend = next((beginn for beginn in beginne if beginn > jetzt), None)
        if kommend is not None:
            angesetzt[(kommend.isoformat(), titel)].append((kennung, kommend))
        elif beginne:
            zuletzt[(timezone.localtime(beginne[-1]).date().isoformat(), titel)].append((kennung, beginne[-1]))
        else:
            zuletzt[(datum.isoformat() if datum else "", titel)].append((kennung, None))
    blatt = Paginator(sorted(zuletzt, reverse=True), ZULETZT_JE_SEITE).get_page(seite)
    oben = [angesetzt[gruppe] for gruppe in sorted(angesetzt)] if blatt.number == 1 else []
    unten = [zuletzt[gruppe] for gruppe in blatt.object_list]

    gezeigt = [kennung for zeilen in (*oben, *unten) for kennung, _ in zeilen]
    vorgaenge = ris_selectors.public_papers_by_ids([body], gezeigt)
    verlaeufe = ris_selectors.public_consultation_history(gezeigt)
    fraktionskuerzel.anhaengen(vorgaenge.values())
    kurzfassung.anhaengen(list(vorgaenge.values()))
    kommende = [_eintrag(zeilen, vorgaenge, verlaeufe) for zeilen in oben]
    return Inhalt(
        angesetzt=kommende[:ANGESETZT_OFFEN],
        weitere=kommende[ANGESETZT_OFFEN:],
        zuletzt=[_eintrag(zeilen, vorgaenge, verlaeufe) for zeilen in unten],
        seite=blatt,
        anzahl=max(len(daten), stand.anzahl.get(slug, 0)),
        vorgaenge=vorgaenge,
    )


def _eintrag(
    zeilen: Sequence[_Zeile],
    vorgaenge: Mapping[uuid.UUID, OParlPaper],
    verlaeufe: Mapping[uuid.UUID, Sequence[ris_selectors.ConsultationStep]],
) -> Eintrag:
    """Eintrag aus Vorgängen gleichen Titels: die Beratung mit Ergebnis vertritt die übrigen zum selben Beginn."""
    schritte = [
        (kennung, schritt)
        for kennung, beginn in zeilen
        for schritt in verlaeufe.get(kennung, ())
        if beginn is not None and schritt.date == beginn and not schritt.cancelled
    ]
    kennung, schritt = next(
        ((k, s) for k, s in schritte if s.result), schritte[0] if schritte else (zeilen[0][0], None)
    )
    return Eintrag(
        vorgang=vorgaenge[kennung],
        zeitpunkt=schritt.date if schritt is not None else None,
        gremium=(schritt.organization_name or "") if schritt is not None else "",
        ergebnis=ergebnis(schritt.result) if schritt is not None else None,
        gleiche=len(zeilen),
    )
