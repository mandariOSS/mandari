# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnement ``vektorindex``: hält Abschnitte und Einbettungen aus den Ereignissen der Drehscheibe aktuell (Issue #1694).

Dieselben Ereignisse und dieselbe Auswahl wie das Abonnement ``suchindex`` (``insight_search.abonnement.affected``):
Ein Ereignis ist nur Auslöser, jedes Objekt entsteht neu aus dem Bestand. Neu, geändert, gelöscht, zurückgenommen oder
nicht mehr öffentlich: Die Abschnitte folgen dem Suchdokument (``projektion.quelle``), unveränderte behalten ihren
Vektor. Personen und Gremien bekommen keine Abschnitte.

**Tagesordnungspunkte** haben kein Dokument im Suchindex, aber eigene Abschnitte (``tagesordnungspunkte``): Ihr
Abschnitt nennt die Sitzung und die Vorlagen, die unter dem Punkt beraten werden. Er folgt deshalb Ereignissen des
Punkts selbst (auch nichtöffentlichen: Ein Punkt, der nichtöffentlich wird, verliert seinen Abschnitt), seiner Sitzung,
seiner Vorlagen und der Beratungen, die ihn mit einer Vorlage verbinden.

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
from collections.abc import Iterable
from typing import Any, Final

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
#: Arten mit Abschnitten (Suchindizes und Tagesordnungspunkte), in dieser Reihenfolge
INDEXE: Final = ("papers", "meetings", "tops", "files")


def _uuid(wert: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(wert)) if wert else None
    except (TypeError, ValueError):
        return None


def _nur_eigener_punkt(nutzlast: dict[str, Any]) -> bool:
    """
    Betrifft das Ereignis einer Beratung nur den Punkt, den es nennt? Ja bei einer neuen Beratung und wenn sich weder
    Punkt noch Vorlage geändert haben: Dann kann kein anderer Punkt der Sitzung die Vorlage verloren haben.
    """
    if nutzlast.get("change") == "added":
        return True
    geaendert = {str(name).lower() for name in nutzlast.get("changed") or ()}
    return bool(geaendert) and not geaendert & {"agendaitem", "paper"}


def tagesordnungspunkte(
    events: list[Event], sitzungen: Iterable[uuid.UUID], vorgaenge: Iterable[uuid.UUID]
) -> list[uuid.UUID]:
    """
    Tagesordnungspunkte, deren Abschnitt sich ändern kann: die Punkte der Ereignisse, alle Punkte der betroffenen
    ``sitzungen`` (Name, Datum und Gremien stehen im Abschnitt) und die Punkte, unter denen die ``vorgaenge`` beraten
    werden (Aktenzeichen und Titel). Eine Beratung nennt ihren Punkt und ihre Sitzung: Wird eine Vorlage einem anderen
    Punkt derselben Sitzung zugeordnet, verliert auch der bisherige sie. Ist das ausgeschlossen
    (``_nur_eigener_punkt``), genügt der genannte Punkt; sonst rechnete ein Vollabgleich je Beratung die ganze Sitzung
    neu (Issue #2004). Dazu die Punkte, deren gespeicherter Abschnitt einen der ``vorgaenge`` nennt (die Verbindung
    kann im Bestand schon fehlen). Eine Obermenge; jeder Abschnitt entsteht aus dem Bestand, Unverändertes behält
    seinen Vektor.
    """
    from insight_core.services.search_projection import agenda_item_ids

    punkte: set[uuid.UUID] = set()
    sitzungen = set(sitzungen)
    vorgaenge = list(vorgaenge)
    for ereignis in events:
        if not suchindex.relevant(ereignis):
            continue
        nutzlast = ereignis.payload if isinstance(ereignis.payload, dict) else {}
        if ereignis.aggregate_type == "AgendaItem":
            punkte.add(ereignis.aggregate_id)
        elif ereignis.aggregate_type == "Consultation":
            punkt, sitzung = _uuid(nutzlast.get("agenda_item")), _uuid(nutzlast.get("meeting"))
            if punkt is not None:
                punkte.add(punkt)
            if sitzung is not None and (punkt is None or not _nur_eigener_punkt(nutzlast)):
                sitzungen.add(sitzung)
    punkte |= agenda_item_ids(meetings=sitzungen, papers=vorgaenge)
    if vorgaenge:
        punkte |= projektion.objekte_mit_vorgang("tops", vorgaenge)
    return sorted(punkte)


def vektorindex(events: list[Event], delivery: Delivery) -> None:
    """Handler des Abonnements ``vektorindex`` (idempotent: Prüfsummen und Kennungen je Objekt und Nummer)."""
    ziele, _ = suchindex.affected(events)
    delivery.alive()
    je_index = {index: [ziel.id for ziel in ziele if ziel.index == index] for index in INDEXE}
    je_index["tops"] = tagesordnungspunkte(events, je_index["meetings"], je_index["papers"])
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
