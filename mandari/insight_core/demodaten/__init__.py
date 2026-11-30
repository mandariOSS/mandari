# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Demo- und Lasttestdaten des RIS-Bestands (Kennzahlen K1 und K5, Issue #1588).

Der RIS-Bestand gehört der Drehscheibe (``insight_core``). Die Befehle, die Demo- und Lasttestdaten anlegen, schreiben
ihn nur über diese Funktionen; sie rufen sie in der richtigen Reihenfolge auf und reichen die Objekte an die
Fachmodule weiter.

- ``basisdemo``: Kommune „Musterstadt (Demo)“ der Basisdemo (``setup_demo_environment``) mit Gremien, Personen,
  Sitzungen, Vorlagen, Orten und PDF-Dateien.
- ``drehbuch``: Spiegel des Demo-Mandanten ins Bürgerportal für die Präsentation (``setup_demo_praesentation``).
- ``lastdaten``: Kommune je Lasttest-Mandant (``generate_load_data``).

Die Funktionen laufen in der Transaktion des Aufrufers und prüfen keine Rechte.
"""

from __future__ import annotations

from django.db.models import QuerySet

from insight_core.models import InsightSubscriber, OParlSource, PublicQuestion, abgeleitete_geodaten_entfernen


def quellen_entfernen(quellen: QuerySet[OParlSource]) -> tuple[int, int]:
    """
    Quellen samt Kommunen und allem, was daran hängt, entfernen.

    Geodaten, Abos und Ratsfragen zeigen mit PROTECT auf die Kommune (Issue #524): In der Demo gehen sie mit.
    Liefert die Zahl dieser abgeleiteten Objekte und die Zahl der mit den Quellen gelöschten Objekte.
    """
    abgeleitet = abgeleitete_geodaten_entfernen(quellen)
    abgeleitet += InsightSubscriber.objects.filter(body__source__in=quellen).delete()[0]
    abgeleitet += PublicQuestion.objects.filter(body__source__in=quellen).delete()[0]
    anzahl, _ = quellen.delete()
    return abgeleitet, int(anzahl)
