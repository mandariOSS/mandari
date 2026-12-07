# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Papierkorb automatisch leeren (Issue #1820).

Ablauf
    Jede Organisation legt fest, nach wie vielen Tagen gelöschte Dokumente endgültig gelöscht werden
    (``Organization.papierkorb_tage``: 30, 90 oder leer für nie; Befehl ``work.organization.update_trash_retention``).
    Der Zeitplan ``papierkorb_leeren`` (``apps/work/schedules.py``) löscht stündlich, was fällig ist; der Papierkorb
    zeigt je Dokument, wann es so weit ist (``loeschung_am``).

Fällig
    Ein Dokument im Papierkorb (Status „deleted“) ist fällig, wenn seit dem Löschen (``deleted_at``) die Frist
    verstrichen ist und ebenso seit ``papierkorb_frist_seit``: Eine kürzere oder neu eingeschaltete Frist gilt ab der
    Änderung, nichts verschwindet sofort. Gesperrte oder beendete Organisationen (``is_active`` aus) bleiben
    unberührt: Ihre Mitglieder könnten nichts mehr wiederherstellen.

Löschen
    Wie „Endgültig löschen“ (``work.document.purge``): ``Motion.delete()`` mit denselben Folgen für Anhänge, Freigaben
    und Suchindex. Jede Löschung steht im Änderungsprotokoll der Organisation, ohne Titel und ohne handelnde Person
    (Pflichteintrag: scheitert er, bleibt das Dokument). Jedes Dokument in eigener Transaktion und unter Zeilensperre
    erneut geprüft: Wer es gerade wiederherstellt, gewinnt. Ein Fehler bei einem Dokument hält die übrigen nicht auf.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Final

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from .models import Motion

logger = logging.getLogger(__name__)

#: Sperre gegen parallele Läufe (mehrere Worker)
LOCK_KEY: Final = "work:papierkorb_leeren"
LOCK_TIMEOUT: Final = 30 * 60
#: Beschreibung im Änderungsprotokoll (ohne Titel: das Protokoll ist eine Hash-Kette)
BESCHREIBUNG: Final = "Dokument"


def loeschung_am(motion: Any, organization: Any) -> datetime | None:
    """Wann ``motion`` (im Papierkorb) endgültig gelöscht wird; ``None`` ohne Frist oder außerhalb des Papierkorbs."""
    tage = organization.papierkorb_tage
    if not tage or motion.deleted_at is None:
        return None
    beginn: datetime = motion.deleted_at
    seit = organization.papierkorb_frist_seit
    if seit is not None and seit > beginn:
        beginn = seit
    return beginn + timedelta(days=tage)


def faellige(organization: Any, jetzt: datetime) -> Any:
    """Dokumente im Papierkorb von ``organization``, deren Frist verstrichen ist (leer ohne Frist)."""
    tage = organization.papierkorb_tage
    if not tage:
        return Motion.objects.none()
    grenze = jetzt - timedelta(days=tage)
    seit = organization.papierkorb_frist_seit
    if seit is not None and seit > grenze:
        return Motion.objects.none()
    return Motion.objects.filter(organization=organization, status="deleted", deleted_at__lte=grenze)


def _loeschen(motion_id: Any, organization: Any, jetzt: datetime) -> bool:
    """
    Ein fälliges Dokument unter Sperre erneut prüfen, protokollieren und löschen; ``False``, wenn nicht mehr fällig.

    Gesperrt werden das Dokument und danach die Organisation (dieselbe Reihenfolge wie die Befehle), geprüft wird gegen
    ihren aktuellen Stand: Wer währenddessen „nie“ oder eine längere Frist einstellt oder die Organisation sperrt,
    hält den Lauf sofort an; ``organization`` ist nur der Stand vom Beginn des Laufs.
    """
    from apps.tenants.models import Organization
    from apps.work.faction import audit

    with transaction.atomic():
        motion = (
            Motion.objects.select_for_update()
            .filter(pk=motion_id, organization_id=organization.pk, status="deleted")
            .first()
        )
        if motion is None:
            return False
        aktuell = Organization.objects.select_for_update().filter(pk=organization.pk, is_active=True).first()
        if aktuell is None or not faellige(aktuell, jetzt).filter(pk=motion_id).exists():
            return False
        audit.log_event(
            "delete",
            motion,
            organization=aktuell,
            membership=None,
            changes={"automatisch": True, "papierkorb_tage": aktuell.papierkorb_tage},
            object_repr=BESCHREIBUNG,
            pflicht=True,
        )
        motion.delete()
    return True


def automatisch_leeren(jetzt: datetime | None = None) -> dict[str, Any]:
    """Fällige Dokumente aller aktiven Organisationen mit Frist endgültig löschen (Zeitplan, stündlich)."""
    from apps.tenants.models import Organization

    jetzt = jetzt or timezone.now()
    if not cache.add(LOCK_KEY, "1", timeout=LOCK_TIMEOUT):
        return {"skipped": "lock"}
    try:
        stats = {"geloescht": 0, "fehler": 0}
        for organisation in Organization.objects.filter(is_active=True, papierkorb_tage__isnull=False):
            for motion_id in list(faellige(organisation, jetzt).values_list("pk", flat=True)):
                try:
                    if _loeschen(motion_id, organisation, jetzt):
                        stats["geloescht"] += 1
                except Exception:  # noqa: BLE001 – ein fehlerhaftes Dokument hält die übrigen nicht auf
                    logger.exception("Dokument %s im Papierkorb konnte nicht gelöscht werden", motion_id)
                    stats["fehler"] += 1
        if stats["geloescht"] or stats["fehler"]:
            logger.info("Papierkorb automatisch geleert: %s", stats)
        return stats
    finally:
        cache.delete(LOCK_KEY)
