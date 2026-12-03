# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Ähnliche Vorgänge“ an der Detailseite eines Vorgangs im Bürgerportal (Issue #1694).

Die Kennungen kommen aus der Suche nach Bedeutung (``insight_search.vektor.suche.aehnliche_vorgaenge``: mittlere
Richtung des Vorgangs, nächste andere Vorgänge derselben Kommune); hier werden nur die Vorgänge geladen, die es im
Bestand noch gibt, in derselben Reihenfolge. Leer, solange die hybride Suche aus ist oder Einbettungen fehlen.
"""

from __future__ import annotations

from ..models import OParlPaper

#: So viele ähnliche Vorgänge zeigt die Seite
ANZAHL = 5


def fuer_vorgang(paper: OParlPaper, anzahl: int = ANZAHL) -> list[OParlPaper]:
    """Bis zu ``anzahl`` ähnliche, nicht gelöschte Vorgänge derselben Kommune, ähnlichster zuerst."""
    from insight_search.vektor import suche as vektorsuche

    if paper.body_id is None:
        return []
    kennungen = vektorsuche.aehnliche_vorgaenge(paper.pk, [str(paper.body_id)], limit=anzahl)
    if not kennungen:
        return []
    gefunden = {str(p.pk): p for p in OParlPaper.objects.filter(pk__in=kennungen, deleted=False)}
    return [gefunden[k] for k in kennungen if k in gefunden]
