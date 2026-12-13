# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignis ``ris.paper.located``: Die Orte einer Vorlage haben sich geändert (Issue #940, Ortsband über Flächen).

Die Verortung ist eine Anreicherung durch mandari (``insight_core.services.paper_locations``); die Schnittstelle gibt
sie nicht aus, deshalb gibt es kein öffentliches Ereignis dafür. Der Suchindex leitet aber in der Abbildung 3 aus den
Orten die Stadtteile einer Vorlage ab (Feld ``orte``, ``insight_core.services.stadtteile``) und braucht deshalb einen
Auslöser, sobald ``sync_paper_locations`` die sichtbaren Orte ändert:

- **Sichtbarkeit ``intern``**, Nutzlast nur die Kennung der Vorlage. Der Änderungsfeed und Abnehmer öffentlicher
  Ereignisse sehen es nicht.
- **Nur für Kommunen mit Stadtteilflächen** (``stadtteile.hat_flaechen``): Ohne Flächen hängt kein Feld des Index
  an den Orten, und es entsteht kein Ereignis (wie bisher).
- **Herkunft und Schalter wie beim Ingestor** (``hub.ris.retraction``): Mandant ist die Quelle der Kommune,
  ``INGESTOR_EVENTS_ENABLED`` gilt, eine Quelle mit ``sync_config["events_enabled"] = false`` bleibt ausgenommen.
- **In der laufenden Transaktion, mit eigenem Sicherungspunkt:** Scheitert nur das Ereignis, gilt die Verortung
  trotzdem; das Protokoll nennt die Fehlerklasse.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final

from django.db import transaction

from apps.events import CanonicalRef, publish, tenant_ref
from apps.events.models import Visibility
from hub.ris.retraction import event_source_id, events_enabled

logger = logging.getLogger(__name__)

VERSION: Final = 1
PAPER_LOCATED: Final = "ris.paper.located"


def report_located(paper_id: uuid.UUID, body_id: Any) -> bool:
    """Meldet geänderte Orte einer Vorlage (nur in Kommunen mit Stadtteilflächen); ``True``, wenn geschrieben."""
    from insight_core.services.stadtteile import hat_flaechen

    if body_id is None or not events_enabled() or not hat_flaechen(body_id):
        return False
    source_id = event_source_id(body_id)
    if source_id is None:
        return False
    try:
        with transaction.atomic():
            publish(
                PAPER_LOCATED,
                version=VERSION,
                aggregate=CanonicalRef("Paper", paper_id),
                tenant=tenant_ref("source", source_id),
                body_id=body_id,
                visibility=Visibility.INTERN,
                payload={"paper": str(paper_id)},
            )
    except Exception as exc:  # noqa: BLE001 – die Verortung gilt, nur ihr Ereignis fehlt
        logger.error("Verortung der Vorlage %s ohne Ereignis im Journal (%s)", paper_id, type(exc).__name__)
        return False
    return True
