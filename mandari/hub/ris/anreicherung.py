# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben melden, die mandari selbst zum RIS-Bestand ergänzt (Issue #1229).

Die Schnittstelle des Aggregators gibt neben den Angaben der Quelle aus, was mandari ergänzt: zu einer Datei den
erkannten Text, Seitenzahl, Größe und Prüfsumme (``text``, ``mandari:pageCount``, ``size``, ``mandari:sha256``;
ein gesperrtes Dokument ohne Text), zu einer Vorlage die KI-Zusammenfassung (``mandari:summary``) und die
antragstellenden Fraktionen (``originatorOrganization``, ``mandari:originator…``). Das Profil Änderungsfeed von
kommParl verlangt für jede Änderung eines öffentlichen Objekts einen Eintrag („Vollständigkeit und Reihenfolge“).
Diese Änderungen schreibt nicht der Abgleich, sondern die Anwendung (Texterkennung, Ablage, Löschabgleich,
Zusammenfassung, Erkennung der Antragsteller); sie melden sie hier:

- **Datei:** ``ris.file.changed`` mit ``change: enriched`` und nur der Kennung der Datei (``files``). Den Text selbst
  meldet weiter ``ris.file.text_extracted`` (``intern``). Die einbettenden Objekte findet der Änderungsfeed selbst.
  Dieselbe Nutzlast wie der Ingestor (``ris_events.enriched_events``, ein Vertragstest vergleicht beide).
- **Tagesordnungspunkt:** ``ris.agendaitem.changed`` mit ``result``, wenn ``manage.py ergebnisse_aus_beschlussdateien``
  das Ergebnis aus der Beschlussdatei nachträgt (``agenda_items``; im laufenden Abgleich meldet es der Ingestor).
- **Vorlage:** ``ris.paper.changed`` mit den Namen der geänderten Felder (``papers``; ``SUMMARY_FIELDS``,
  ``ORIGINATOR_FIELDS``, Namensraum mit Unterstrich wie beim Ingestor).

**Herkunft und Schalter wie beim Ingestor** (``hub.ris.retraction``): öffentlich, Mandant ist die Quelle der Kommune
(``source:<uuid>``), damit der Aggregator die Ereignisse liest (``aggregator.BESTAND_PRODUCERS``);
``INGESTOR_EVENTS_ENABLED`` gilt, eine Quelle mit ``sync_config["events_enabled"] = false`` bleibt ausgenommen.
Gelöschtes (gekürztes Objekt ohne diese Angaben) meldet nichts.

**In der laufenden Transaktion, mit eigenem Sicherungspunkt:** Wer auf das Ereignis hin den Bestand liest, sieht die
Änderung. Scheitert nur das Ereignis, gilt die Änderung trotzdem (wie bei der Texterkennung); das Protokoll nennt die
Fehlerklasse. Melden nur, was sich geändert hat: Mehrfache Einträge sind erlaubt, kosten aber Abnehmer und Abonnenten.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence
from typing import Any, Final

from django.db import transaction
from django.db.models import Model
from django.utils import timezone

from apps.events import CanonicalRef, publish, tenant_ref
from apps.events.models import Visibility
from hub.ris.retraction import event_source_id, events_enabled
from insight_core.models import OParlAgendaItem, OParlFile, OParlPaper

logger = logging.getLogger(__name__)

#: Schemaversion der Ereignisse
VERSION: Final = 1
FILE_CHANGED: Final = "ris.file.changed"
PAPER_CHANGED: Final = "ris.paper.changed"
AGENDA_ITEM_CHANGED: Final = "ris.agendaitem.changed"
#: ``change`` eines Datei-Ereignisses: von mandari ergänzte Angaben geändert (Vertrag ``ris.file.changed``)
ENRICHED: Final = "enriched"

#: Felder der Vorlage, die die KI-Zusammenfassung ändert
SUMMARY_FIELDS: Final = ("mandari_summary", "mandari_summaryAiGenerated")
#: Felder der Vorlage, die die Erkennung der Antragsteller ändert (``BestandMapping._urheber``)
ORIGINATOR_FIELDS: Final = (
    "originatorOrganization",
    "mandari_originator",
    "mandari_originatorName",
    "mandari_originatorSource",
)
#: Felder eines Tagesordnungspunkts, die das Ergebnis aus der Beschlussdatei ändert
RESULT_FIELDS: Final = ("mandari_resultFromFile", "result")
#: Alle Felder einer Vorlage, die nur mandari ergänzt; ein Ereignis, das nur sie nennt, ändert nichts an der Quelle
OWN_PAPER_FIELDS: Final = frozenset((*SUMMARY_FIELDS, *ORIGINATOR_FIELDS))


def file_payload(file_id: uuid.UUID) -> dict[str, Any]:
    """Nutzlast der Meldung einer Datei: nur ihre Kennung (gleich ``ris_events.enriched_events`` im Ingestor)."""
    return {"file": str(file_id), "change": ENRICHED}


def _ids(values: Iterable[Any]) -> list[uuid.UUID]:
    found: dict[uuid.UUID, None] = {}
    for value in values:
        if value is None:
            continue
        try:
            found.setdefault(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)), None)
        except ValueError:
            continue
    return list(found)


def _publish(
    model: type[Model],
    event_type: str,
    aggregate_type: str,
    rows: Sequence[tuple[uuid.UUID, Any, dict[str, Any]]],
    *,
    strict: bool = False,
) -> int:
    """
    Je Zeile (Kennung, Kommune, Nutzlast) ein öffentliches Ereignis mit der Quelle der Kommune als Mandant. Nennt die
    Quelle keinen Zeitstempel, rückt mit dem Ereignis auch ``modified`` der Ausgabe vor (``public_modified_at``): So
    finden Abnehmer mit ``modified_since`` die Änderung, und ``modified`` ändert sich nur mit einem Eintrag.

    ``strict``: Scheitert ein Ereignis, scheitert auch die Änderung (Nachläufe, die sich wiederholen lassen).
    """
    sources: dict[Any, uuid.UUID | None] = {}
    written = 0
    gemeldet: list[uuid.UUID] = []
    try:
        with transaction.atomic():
            for object_id, body_id, payload in rows:
                if body_id not in sources:
                    sources[body_id] = event_source_id(body_id)
                source_id = sources[body_id]
                if source_id is None:
                    continue
                publish(
                    event_type,
                    version=VERSION,
                    aggregate=CanonicalRef(aggregate_type, object_id),
                    tenant=tenant_ref("source", source_id),
                    body_id=body_id,
                    visibility=Visibility.OEFFENTLICH,
                    payload=payload,
                )
                written += 1
                gemeldet.append(object_id)
            if gemeldet:
                manager: Any = model._default_manager
                manager.filter(pk__in=gemeldet, oparl_modified__isnull=True).update(public_modified_at=timezone.now())
    except Exception as exc:  # noqa: BLE001 – die Änderung gilt, nur ihr Ereignis fehlt
        if strict:
            raise
        logger.error("Ergänzung des Bestands ohne Ereignis im Journal (%s, %s)", event_type, type(exc).__name__)
        return 0
    return written


def files(file_ids: Iterable[Any]) -> int:
    """
    Ergänzte Angaben der Dateien geändert (Text, Seitenzahl, Größe, Prüfsumme, Sperre des Inhalts): je nicht gelöschter
    Datei ``ris.file.changed`` mit ``enriched``. Rückgabe: Zahl der Ereignisse.
    """
    ids = _ids(file_ids)
    if not ids or not events_enabled():
        return 0
    rows = OParlFile.objects.filter(pk__in=ids, deleted=False).values_list("pk", "body_id")
    return _publish(OParlFile, FILE_CHANGED, "File", [(pk, body_id, file_payload(pk)) for pk, body_id in rows])


def papers(paper_ids: Iterable[Any], fields: Sequence[str]) -> int:
    """
    Ergänzte Angaben der Vorlagen geändert (``fields``, etwa ``SUMMARY_FIELDS``): je nicht gelöschter Vorlage
    ``ris.paper.changed`` mit diesen Feldern. Rückgabe: Zahl der Ereignisse.
    """
    ids = _ids(paper_ids)
    names = sorted(set(fields))
    if not ids or not names or not events_enabled():
        return 0
    rows = OParlPaper.objects.filter(pk__in=ids, deleted=False).values_list("pk", "body_id")
    return _publish(
        OParlPaper,
        PAPER_CHANGED,
        "Paper",
        [(pk, body_id, {"paper": str(pk), "changed": names}) for pk, body_id in rows],
    )


def agenda_items(item_ids: Iterable[Any]) -> int:
    """
    Ergebnis der Tagesordnungspunkte aus der Beschlussdatei nachgetragen oder geändert (``RESULT_FIELDS``): je
    öffentlichem, nicht gelöschtem Punkt ``ris.agendaitem.changed``. Rückgabe: Zahl der Ereignisse.

    Ein Fehler geht an den Aufrufer: Ohne Ereignis bliebe das Ergebnis im Suchindex aus, und ein zweiter Lauf fände
    nichts mehr zu ändern.
    """
    ids = _ids(item_ids)
    if not ids or not events_enabled():
        return 0
    rows = OParlAgendaItem.objects.filter(pk__in=ids, deleted=False, public=True).values_list(
        "pk", "meeting__body_id", "meeting_id"
    )
    return _publish(
        OParlAgendaItem,
        AGENDA_ITEM_CHANGED,
        "AgendaItem",
        [
            (
                pk,
                body_id,
                {
                    "agenda_item": str(pk),
                    "meeting": str(meeting_id),
                    "change": "changed",
                    "changed": list(RESULT_FIELDS),
                },
            )
            for pk, body_id, meeting_id in rows
        ],
        strict=True,
    )
