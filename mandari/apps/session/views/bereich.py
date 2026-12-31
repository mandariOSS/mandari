# SPDX-License-Identifier: AGPL-3.0-or-later
"""Formulare für Rechte mit Geltungsbereich (Issue #773): nur anbieten, was der Befehl danach auch annimmt."""

from __future__ import annotations

from typing import Any

from django.db.models import QuerySet
from django.forms import ModelMultipleChoiceField

from apps.common.feldverschluesselung import auswahl_sortieren

from ..rechte.bereiche import AMT, KOERPERSCHAFT
from ..rechte.pruefung import Zugriff


def im_bereich(auswahl: QuerySet[Any], zugriff: Zugriff, recht: str, art: str) -> QuerySet[Any]:
    """Gremien oder Ämter, für die ``recht`` gilt: alle mit dem Recht im ganzen Mandanten."""
    if zugriff.mandantenweit(recht):
        return auswahl
    return auswahl.filter(pk__in=sorted(zugriff.kontext.kennungen(recht, art)))


def nur_im_bereich(form: Any, feld: str, zugriff: Zugriff, recht: str, art: str) -> None:
    """
    Auswahl eines Felds (Gremien, Ämter) auf den Geltungsbereich begrenzen, in dem ``recht`` gilt; mit dem Recht im
    ganzen Mandanten bleibt sie, wie sie ist. Gibt es nur eine Wahl, ist sie eingetragen.

    Eine Vorlage liegt über ihr Amt **oder** ihre Körperschaft im Geltungsbereich: Mit einer Körperschaft bleiben alle
    Ämter wählbar.
    """
    if feld not in form.fields or zugriff.mandantenweit(recht):
        return
    if art == AMT and zugriff.kontext.kennungen(recht, KOERPERSCHAFT):
        return
    auswahl = form.fields[feld]
    auswahl.queryset = im_bereich(auswahl.queryset, zugriff, recht, art)
    auswahl_sortieren(auswahl, "name")
    if isinstance(auswahl, ModelMultipleChoiceField):
        return
    wahl = list(auswahl.queryset[:2])
    auswahl.required = True
    if len(wahl) == 1 and feld not in form.initial:
        auswahl.initial = wahl[0].pk
