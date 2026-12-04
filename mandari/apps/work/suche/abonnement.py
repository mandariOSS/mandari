# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``work.suche`` (Issue #1698): hält den verschlüsselten Suchindex der eigenen Inhalte aktuell.

Liest ``work.content.changed`` und schreibt die betroffenen Einträge neu (``ablage.aktualisieren``): aus dem
aktuellen Bestand, nie aus der Nutzlast; ein gelöschtes Objekt hinterlässt einen Grabstein. Mehrere Ereignisse zum
selben Objekt in einem Batch ergeben einen Eintrag. Wiederholte Zustellung schadet nicht (der Eintrag entsteht jedes
Mal gleich aus dem Bestand).

Dateien: Der Name steht sofort im Index; den Text erkennt der Auftrag ``suchindex_dateien`` in der Warteschlange
``ocr`` (``worker-heavy``). Abonnements laufen alle im Haupt-Worker, die Erkennung gehört nicht dorthin.

Läuft außerhalb einer Transaktion (``transactional=False``): Die Einbettung ruft einen Dienst. Ein Fehler parkt das
Ereignis und wiederholt es (``apps.events.dispatch``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any, Final

from . import ablage

logger = logging.getLogger(__name__)

NAME: Final = "work.suche"
TYPES: Final = ("work.content.changed",)
QUEUE: Final = "index"
BATCH: Final = 200


def _gruppieren(events: Iterable[Any]) -> dict[tuple[str, str], set[str]]:
    gruppen: dict[tuple[str, str], set[str]] = {}
    for event in events:
        nutzlast = event.payload if isinstance(event.payload, dict) else {}
        organization = str(nutzlast.get("organization", ""))
        art = str(nutzlast.get("kind", ""))
        objekt = str(nutzlast.get("object", ""))
        if organization and art and objekt:
            gruppen.setdefault((organization, art), set()).add(objekt)
    return gruppen


def suchindex(events: list[Any], delivery: Any) -> None:
    """Einträge zu den gemeldeten Objekten neu schreiben; Texterkennung für Dateien einreihen."""
    from apps.tenants.models import Organization

    from .auftraege import dateien_einreihen

    gruppen = _gruppieren(events)
    organisationen = {str(o.pk): o for o in Organization.objects.filter(pk__in={org for org, _art in gruppen})}
    anzahl = 0
    for (org, art), objekte in sorted(gruppen.items()):
        organization = organisationen.get(org)
        if organization is None:
            continue  # Organisation gelöscht: ihr Index ist mit ihr gegangen
        anzahl += ablage.aktualisieren(organization, art, objekte)
        if art in ablage.DATEIARTEN:
            dateien_einreihen(organization, sorted(objekte))
    logger.debug("Suchindex: %s Einträge aus %s Ereignissen", anzahl, len(events))
