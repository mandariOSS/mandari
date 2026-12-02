# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``vektorindex``: hält Abschnitte und Einbettungen aus den Ereignissen der Drehscheibe aktuell (Issue #1694).

Dieselben Ereignisse und dieselbe Auswahl wie das Abonnement ``suchindex`` (``insight_search.abonnement.affected``):
Ein Ereignis ist nur Auslöser, jedes Objekt entsteht neu aus dem Bestand. Neu, geändert, gelöscht, zurückgenommen oder
nicht mehr öffentlich: Die Abschnitte folgen dem Suchdokument (``projektion.quelle``), unveränderte behalten ihren
Vektor. Personen und Gremien bekommen keine Abschnitte.

**Ablauf je Batch:** erst alle betroffenen Objekte abgleichen (Abschnitte schreiben und löschen), dann einbetten. So
verschwinden Abschnitte gelöschter, zurückgenommener oder nicht mehr öffentlicher Objekte auch dann sofort, wenn der
Einbettungsdienst gerade fehlt.

**Fehler:** Ist der Einbettungsdienst vorübergehend nicht erreichbar oder überlastet, meldet der Handler
``TargetUnavailableError``: Die Zustellung wartet und stellt denselben Batch erneut zu (der Abgleich ist dann schon
erledigt, eingebettet wird nach). Fehlt der Dienst ganz (nicht eingerichtet) oder lehnt er die Eingabe ab (Modell,
Schlüssel: ein Fehler der Einrichtung), bleiben die Abschnitte ausstehend, und die Zustellung läuft weiter; sonst
hielte ein Fehler der Einrichtung den Cursor und damit die Aufbewahrung des ganzen Journals fest. Ausstehendes holt
der Zeitplan ``vektorindex_nachholen`` nach (``insight_search.schedules``), ``manage.py vektorindex status`` zeigt es.
Ohne pgvector tut der Handler nichts: Ohne Vektoren gibt es nichts zu schützen und nichts zu suchen.

**Schalter:** ``VEKTORSUCHE=aktiv`` registriert das Abonnement (``insight_search.subscribers``). Ein neues Abonnement
beginnt am Ende des Journals; den Bestand davor liefert ``manage.py vektorindex aufbauen``.
"""

from __future__ import annotations

import logging
import uuid
from typing import Final

from apps.events import Delivery, TargetUnavailableError
from apps.events.models import Event
from insight_search import abonnement as suchindex

from . import einbettung, projektion, speicher

logger = logging.getLogger(__name__)

NAME: Final = "vektorindex"
TYPES: Final = suchindex.TYPES
#: Ereignisse je Batch: Ein Batch kann ebenso viele Dateitexte zerlegen und einbetten
BATCH: Final = 50
QUEUE: Final = "index"
#: Suchindizes mit Abschnitten, in dieser Reihenfolge
INDEXE: Final = ("papers", "meetings", "files")


def sitzungen_der_tagesordnung(events: list[Event]) -> set[uuid.UUID]:
    """Sitzungen, deren Tagesordnung sich ändert (auch die frühere Sitzung eines verschobenen Punkts)."""
    sitzungen: set[uuid.UUID] = set()
    for ereignis in events:
        if ereignis.aggregate_type != "AgendaItem" or not suchindex.relevant(ereignis):
            continue
        nutzlast = ereignis.payload if isinstance(ereignis.payload, dict) else {}
        for feld in ("meeting", "previous_meeting"):
            try:
                sitzungen.add(uuid.UUID(str(nutzlast[feld])))
            except (KeyError, TypeError, ValueError):
                continue
    return sitzungen


def vektorindex(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements ``vektorindex`` (idempotent: Prüfsummen und Kennungen je Objekt und Nummer)."""
    ziele, _ = suchindex.affected(events)
    delivery.alive()
    je_index = {index: [ziel.id for ziel in ziele if ziel.index == index] for index in INDEXE}
    # Tagesordnungspunkte stehen in den Abschnitten ihrer Sitzung
    je_index["meetings"] = list(dict.fromkeys([*je_index["meetings"], *sitzungen_der_tagesordnung(events)]))
    if not any(je_index.values()):
        return
    if not speicher.verfuegbar():
        logger.warning("Vektorsuche: pgvector ist nicht eingerichtet (manage.py vektorindex einrichten)")
        return
    bilanz = projektion.Bilanz()
    offen: list[tuple[int, str]] = []
    for index, kennungen in je_index.items():
        if kennungen:
            offen += projektion.abgleichen(
                index, projektion.quellen(index, kennungen), bilanz, lebenszeichen=delivery.alive
            )
    delivery.alive()
    if not offen:
        return
    dienst = einbettung.dienst_fuer_dokumente()
    if dienst is None:
        logger.warning(
            "Vektorsuche: kein Einbettungsdienst (VEKTOR_DOKUMENTE, DEPLOYMENT.md); %s Abschnitte bleiben ausstehend",
            len(offen),
        )
        return
    try:
        projektion.einbetten(offen, dienst, bilanz, delivery.alive)
    except einbettung.EinbettungNichtVerfuegbarError as fehler:
        raise TargetUnavailableError(f"Vektorsuche: {fehler}") from fehler
    except einbettung.EinbettungAbgelehntError as fehler:
        logger.error("Vektorsuche: Einbettungsdienst lehnt ab (%s); Abschnitte bleiben ausstehend", fehler)
    logger.debug("Vektorindex: %s", bilanz.als_dict())
