# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Ähnliche Vorgänge“ an der Detailseite eines Vorgangs im Bürgerportal (Issue #1694).

Die Kennungen kommen aus der Suche nach Bedeutung (``insight_search.vektor.suche.aehnliche``: mittlere Richtung des
Vorgangs, nächste andere Vorgänge derselben Kommune); hier werden nur die Vorgänge geladen, die es im Bestand noch
gibt, in derselben Reihenfolge. Dazu kommen bis zu drei ähnliche Tagesordnungspunkte ohne Vorlage (Berichte,
Anfragen, Anregungen), die sonst kein Vorgang vertritt; ein Punkt mit Vorlage zählt für die Vorlage. Leer, solange
die hybride Suche aus ist oder Einbettungen fehlen.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import OParlAgendaItem, OParlPaper

#: So viele ähnliche Vorgänge zeigt die Seite
ANZAHL = 5


@dataclass
class Aehnliche:
    """Ähnliche Vorgänge und Tagesordnungspunkte ohne Vorlage (mit Sitzung), ähnlichster zuerst."""

    vorgaenge: list[OParlPaper] = field(default_factory=list)
    tagesordnungspunkte: list[OParlAgendaItem] = field(default_factory=list)


def fuer_vorgang(paper: OParlPaper, anzahl: int = ANZAHL, vorgabe: bool | None = None) -> Aehnliche:
    """
    Bis zu ``anzahl`` ähnliche, nicht gelöschte Vorgänge derselben Kommune und die ähnlichen öffentlichen
    Tagesordnungspunkte ohne Vorlage (nicht gelöscht, Sitzung nicht gelöscht). Ihren Namen zeigt das Bürgerportal über
    ``titel_oeffentlich`` (ohne Hausnummer, Issue #1269). ``vorgabe``: Schalter eines Portals in der Vorschau.
    """
    from insight_search.vektor import suche as vektorsuche

    if paper.body_id is None:
        return Aehnliche()
    kennungen = vektorsuche.aehnliche(paper.pk, [str(paper.body_id)], limit=anzahl, vorgabe=vorgabe)
    ergebnis = Aehnliche()
    if kennungen.vorgaenge:
        gefunden = {str(p.pk): p for p in OParlPaper.objects.filter(pk__in=kennungen.vorgaenge, deleted=False)}
        ergebnis.vorgaenge = [gefunden[k] for k in kennungen.vorgaenge if k in gefunden]
    if kennungen.tagesordnungspunkte:
        punkte = {
            str(p.pk): p
            for p in OParlAgendaItem.objects.filter(
                pk__in=kennungen.tagesordnungspunkte,
                public=True,
                deleted=False,
                meeting__deleted=False,
                meeting__body_id=paper.body_id,
            )
            .select_related("meeting")
            .prefetch_related("meeting__organizations")
        }
        ergebnis.tagesordnungspunkte = [punkte[k] for k in kennungen.tagesordnungspunkte if k in punkte]
    return ergebnis
