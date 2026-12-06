# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standardtexte je Kommune in der Anwendung (Issue #1824): Laden, Lernen und Vergessen der Formularzeilen, die vor dem
Suchindex (``insight_core.services.search_documents``), den Abschnitten der Vektorsuche und den Fundstellen der
KI-Recherche aus dem Text fallen. Die Regeln (Vergleichsform, Schwellen, geschützte Zeilen) stehen in
``mandari_dokumente.standardtexte`` und gelten im Ingestor genauso.

Die Zeilen einer Kommune werden je Prozess fünf Minuten zwischengespeichert: Der Aufbau des Index fragt sie für jedes
Dokument ab. Nach ``lernen`` oder ``vergessen`` wirken sie in laufenden Prozessen spätestens nach dieser Zeit; den
Index bringt erst ein Neuaufbau der Kommune auf den neuen Stand (``reindex_elasticsearch``).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterable
from typing import Any, Final

from django.db import transaction
from mandari_dokumente import standardtexte as regeln

from .models import Standardtext

logger = logging.getLogger(__name__)

#: So lange gelten die geladenen Zeilen einer Kommune in einem Prozess (Sekunden)
GUELTIG_SEKUNDEN: Final = 300

_zwischenspeicher: dict[str, tuple[float, frozenset[str]]] = {}


def zwischenspeicher_leeren() -> None:
    """Geladene Zeilen vergessen (Tests, nach ``lernen`` im selben Prozess)."""
    _zwischenspeicher.clear()


def fuer(body_id: Any) -> frozenset[str]:
    """Die Standardzeilen einer Kommune (Vergleichsform); leer ohne Kommune, ohne gelernte Zeilen oder ohne Tabelle."""
    if not body_id:
        return frozenset()
    schluessel = str(body_id)
    jetzt = time.monotonic()
    gemerkt = _zwischenspeicher.get(schluessel)
    if gemerkt is not None and jetzt - gemerkt[0] < GUELTIG_SEKUNDEN:
        return gemerkt[1]
    try:
        # Sicherungspunkt: Ein Fehler hier darf eine laufende Transaktion des Aufrufers nicht abbrechen
        with transaction.atomic():
            zeilen = frozenset(Standardtext.objects.filter(body_id=schluessel).values_list("zeile", flat=True))
    except Exception:  # noqa: BLE001 - ein Fehler darf das Schreiben eines Suchdokuments nicht verhindern
        # Tabelle fehlt (Migration steht aus), Datenbank nicht erreichbar oder (Tests) nicht freigegeben: Text bleibt
        logger.debug("Standardtexte der Kommune %s nicht lesbar", schluessel, exc_info=True)
        zeilen = frozenset()
    _zwischenspeicher[schluessel] = (jetzt, zeilen)
    return zeilen


def entfernen(body_id: Any, text: str) -> str:
    """Text ohne die Standardzeilen der Kommune."""
    return regeln.entfernen(text, fuer(body_id)) if text else text


def maskieren(body_id: Any, text: str) -> str:
    """Text mit Leerzeichen statt der Standardzeilen der Kommune (gleich lang, Positionen bleiben gültig)."""
    return regeln.maskieren(text, fuer(body_id)) if text else text


def speichern(body_id: uuid.UUID, gelernt: Iterable[regeln.Gelernt]) -> int:
    """Die Zeilen einer Kommune ersetzen; Rückgabe: Zahl der gespeicherten Zeilen."""
    zeilen = [
        Standardtext(body_id=body_id, zeile=eintrag.zeile, dokumente=eintrag.dokumente, anteil=eintrag.anteil)
        for eintrag in gelernt
    ]
    with transaction.atomic():
        Standardtext.objects.filter(body_id=body_id).delete()
        Standardtext.objects.bulk_create(zeilen)
    _zwischenspeicher.pop(str(body_id), None)
    return len(zeilen)


def vergessen(body_id: uuid.UUID) -> int:
    """Alle Zeilen einer Kommune löschen; Rückgabe: Zahl der gelöschten Zeilen."""
    geloescht, _ = Standardtext.objects.filter(body_id=body_id).delete()
    _zwischenspeicher.pop(str(body_id), None)
    return geloescht
