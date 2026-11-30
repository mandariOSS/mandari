# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Spiegel des Demo-Mandanten ins Bürgerportal für die Präsentation „Demo-Drehbuch“ (``setup_demo_praesentation``).

Den Spiegel legt derselbe Weg an wie im Betrieb: Der Sitzungsdienst registriert die OParl-Quelle seines Mandanten,
der Spiegel (``insight_sync.session_mirror``) liest dessen OParl-Schnittstelle wie ein externer Client. Hier steht nur,
was die Präsentation am RIS-Bestand zusätzlich tut: die gespiegelte Kommune aus der öffentlichen Auswahl nehmen und
beim Aufräumen den Spiegel samt abgeleiteter Daten entfernen (Issue #1588).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from insight_core.demodaten import quellen_entfernen
from insight_core.models import OParlBody, OParlMeeting, OParlSource

#: Abruf einer OParl-Adresse, liefert das JSON-Objekt (im Prozess, ohne HTTP)
Abruf = Callable[[str], dict[str, Any]]


def spiegeln(quelle: OParlSource, abruf: Abruf, slug: str) -> tuple[OParlBody | None, dict[str, int]]:
    """
    Quelle des Mandanten vollständig spiegeln; liefert die gespiegelte Kommune (``None``, wenn keine kam) und die
    Statistik des Laufs.

    Die Kommune ist per direktem Link erreichbar, aber nicht in der öffentlichen Kommunenauswahl. Hat sie noch keinen
    Slug, bekommt sie den des Mandanten, sofern keine andere Kommune ihn trägt.
    """
    from insight_sync.session_mirror import SessionMirror

    spiegel = cast(Any, SessionMirror)(quelle, fetch=abruf)
    statistik = cast(dict[str, int], spiegel.sync(full=True))
    kommune: OParlBody | None = OParlBody.objects.filter(source=quelle).first()
    if kommune is None:
        return None, statistik
    kommune.is_listed = False
    if not kommune.slug and not OParlBody.objects.filter(slug=slug).exclude(pk=kommune.pk).exists():
        kommune.slug = slug
    kommune.save(update_fields=["is_listed", "slug", "updated_at"])
    return kommune, statistik


def gespiegelte_sitzung(mandant_slug: str, sitzung_id: object) -> OParlMeeting | None:
    """Gespiegelte Sitzung zu einer Sitzung des Mandanten (Kennung ``…/session/<slug>/api/oparl/meeting/<id>/``)."""
    kennung = f"/session/{mandant_slug}/api/oparl/meeting/{sitzung_id}/"
    return OParlMeeting.objects.filter(external_id__endswith=kennung).first()


def spiegel_entfernen(mandant_slug: str) -> tuple[int, int]:
    """
    Spiegel des Mandanten samt Kommune entfernen (``quellen_entfernen``); liefert die Zahl der abgeleiteten Objekte
    (Geodaten, Abos, Ratsfragen) und die Zahl der mit dem Spiegel gelöschten Objekte.
    """
    return quellen_entfernen(OParlSource.objects.filter(url__contains=f"/session/{mandant_slug}/api/oparl/"))
