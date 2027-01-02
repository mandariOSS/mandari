# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Thema im Bürgerportal (Issue #2032): „Was tut sich bei Kitas und Schulen?“

- ``zuordnung``: Vorgänge der letzten 24 Monate je Thema nach den Regeln in ``services/themen.py``. Vorberechnet
  (``schedules.themen_zuordnen``), sonst rechnet der erste Abruf einer Themenseite.
- ``verweise`` und ``einstiege``: Themen mit eigener Seite in einer Kommune.
- ``des_vorgangs``: Themen eines Vorgangs mit der Begründung aus seinem Titel.

Was auf der Seite steht: ``services/vorgangsauswahl.py`` (wie bei den Stadtteilen).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from django.utils import timezone

from hub.ris import selectors as ris_selectors

from ..models import OParlBody, OParlPaper
from . import themen, vorgangsauswahl
from .vorgangsauswahl import Verweis, Zuordnung

#: Ein Thema hat in einer Kommune ab so vielen Vorgängen eine Seite
MIN_JE_THEMA: Final = 5
#: Unter so vielen Themen mit Seite lohnt sich die Übersicht nicht, dann gibt es auch keine Seiten
MIN_THEMEN: Final = 3
#: Name der Zuordnung im Zwischenspeicher
_ART: Final = "themen"


def berechnen(body: OParlBody) -> Zuordnung:
    """Zuordnung aus dem Bestand rechnen und zwischenspeichern."""
    seit = timezone.now() - vorgangsauswahl.ZEITRAUM
    stand = vorgangsauswahl.sammeln(
        (kennung, [fund.thema.slug for fund in themen.finde(titel)])
        for kennung, titel in vorgangsauswahl.vorgaenge_im_zeitraum(body, seit).iterator()
    )
    vorgangsauswahl.merken(_ART, body.pk, stand, sichtbar=bool(_verweise(body, stand)))
    return stand


def zuordnung(body: OParlBody, *, rechnen: bool = True) -> Zuordnung:
    """
    Zuordnung der Kommune aus dem Zwischenspeicher, sonst neu gerechnet. Mit ``rechnen=False`` (Einstiege auf anderen
    Seiten) bleibt sie ohne Zwischenspeicher leer, statt deren Aufruf aufzuhalten.
    """
    stand = vorgangsauswahl.gemerkt(_ART, body.pk)
    if stand is None:
        stand = berechnen(body) if rechnen else vorgangsauswahl.LEER
    return stand


def vorberechnen() -> int:
    """Zuordnung aller gelisteten Kommunen erneuern (Zeitplan); Rückgabe: Zahl der Kommunen."""
    anzahl = 0
    for body in ris_selectors.listed_bodies():
        berechnen(body)
        anzahl += 1
    return anzahl


def _verweise(body: OParlBody, stand: Zuordnung) -> list[Verweis]:
    if not body.slug:
        return []
    gefunden = [
        Verweis(thema.name, thema.slug, stand.anzahl[thema.slug])
        for thema in themen.THEMEN
        if stand.anzahl.get(thema.slug, 0) >= MIN_JE_THEMA
    ]
    return gefunden if len(gefunden) >= MIN_THEMEN else []


def verweise(body: OParlBody, *, rechnen: bool = True) -> list[Verweis]:
    """Themen mit eigener Seite in der Reihenfolge der Themenliste; leer, wenn die Kommune zu wenige hat."""
    return _verweise(body, zuordnung(body, rechnen=rechnen))


def einstiege(body: OParlBody | None) -> list[Verweis]:
    """Wie ``verweise``, für andere Seiten: rechnet nicht selbst."""
    return [] if body is None else verweise(body, rechnen=False)


@dataclass(frozen=True)
class ThemaAmVorgang:
    """Ein Thema in den Angaben eines Vorgangs mit seiner Begründung („im Titel: Radweg“)."""

    name: str
    slug: str
    begruendung: str


def des_vorgangs(paper: OParlPaper) -> list[ThemaAmVorgang]:
    """Themen des Vorgangs, soweit sie in seiner Kommune eine Seite haben."""
    funde = themen.finde(paper.titel_oeffentlich)
    if not funde:
        return []
    mit_seite = {verweis.slug for verweis in einstiege(paper.body)}
    return [
        ThemaAmVorgang(fund.thema.name, fund.thema.slug, fund.begruendung)
        for fund in funde
        if fund.thema.slug in mit_seite
    ]
