# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auftrag ``work.suchindex.aufbauen`` (Issue #1698): Index einer Organisation einmal vollständig aufbauen.

Eingereiht, wenn jemand in einer Organisation sucht, deren Index noch nie aufgebaut wurde (``einplanen``), oder per
``manage.py work_suchindex aufbauen``. Danach hält das Abonnement ``work.suche`` den Index aktuell. Wiederholbar: Ein
zweiter Lauf schreibt dieselben Einträge.

Auftrag ``suchindex_dateien`` (Warteschlange ``ocr``, also ``worker-heavy``): Text hochgeladener Dateien erkennen.
Abonnement und Aufbau reihen ihn ein; die Erkennung läuft so nie im Haupt-Worker oder in einer Anfrage.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Final, cast

from django.db import transaction
from django.tasks import task
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Ein begonnener Aufbau gilt so lange als laufend; danach darf ihn die nächste Suche erneut anstoßen
LAUFZEIT: Final = timedelta(hours=6)


@task(queue_name="index")
def suchindex_aufbauen(organization_id: str) -> None:
    from apps.tenants.models import Organization

    from . import ablage

    organization = Organization.objects.filter(pk=organization_id, is_active=True).first()
    if organization is None:
        return
    zahlen = ablage.aufbauen(organization)
    logger.info("Suchindex %s aufgebaut: %s Einträge", organization.slug, sum(zahlen.values()))


#: Dateien je Auftrag der Texterkennung
DATEIEN_JE_AUFTRAG: Final = 10


@task(queue_name="ocr")
def suchindex_dateien(organization_id: str, kennungen: list[str]) -> None:
    """Text der genannten Dateien erkennen und ihre Einträge schreiben (``worker-heavy``, Warteschlange ``ocr``)."""
    from apps.tenants.models import Organization

    from . import ablage

    organization = Organization.objects.filter(pk=organization_id).first()
    if organization is None:
        return
    ablage.aktualisieren(organization, "datei", kennungen, dateitext=True)


def dateien_einreihen(organization: Any, kennungen: list[str]) -> int:
    """Texterkennung für Dateien in Aufträgen zu ``DATEIEN_JE_AUFTRAG`` einreihen; Anzahl der Aufträge."""
    kennungen = sorted(set(kennungen))
    pakete = [kennungen[i : i + DATEIEN_JE_AUFTRAG] for i in range(0, len(kennungen), DATEIEN_JE_AUFTRAG)]
    for paket in pakete:
        cast(Any, suchindex_dateien).enqueue(str(organization.pk), paket)
    return len(pakete)


@task(queue_name="index")
def suchindex_schnappschuss(organization_id: str) -> None:
    """Schnappschuss des Index neu schreiben (schnelleres Laden in den Anwendungsprozessen)."""
    from apps.tenants.models import Organization

    from . import ablage

    organization = Organization.objects.filter(pk=organization_id).first()
    if organization is not None:
        ablage.schnappschuss_schreiben(organization)


def schnappschuss_einreihen(organization: Any) -> bool:
    """Neuen Schnappschuss einreihen, höchstens einmal je Stunde und Organisation; ``True``, wenn eingereiht."""
    from django.core.cache import cache

    if not cache.add(f"work-suche-schnappschuss-{organization.pk}", 1, 3600):
        return False
    cast(Any, suchindex_schnappschuss).enqueue(str(organization.pk))
    return True


def einplanen(organization: Any) -> bool:
    """Aufbau einreihen, wenn der Index nie aufgebaut wurde und kein Aufbau läuft; ``True``, wenn eingereiht."""
    from .models import SuchStand

    jetzt = timezone.now()
    with transaction.atomic():
        stand, _neu = SuchStand.objects.select_for_update().get_or_create(organization=organization)
        if stand.aufgebaut is not None:
            return False
        if stand.aufbau_begonnen is not None and jetzt - stand.aufbau_begonnen < LAUFZEIT:
            return False
        stand.aufbau_begonnen = jetzt
        stand.save(update_fields=["aufbau_begonnen"])
    cast(Any, suchindex_aufbauen).enqueue(str(organization.pk))
    return True
