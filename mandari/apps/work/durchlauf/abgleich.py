# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Takt der Abläufe (Issue #1839): Abonnement ``work.durchlauf``, stündlicher Lauf und das Speichern einer Position.

Der Abgleich einer Organisation (:func:`abgleichen`) setzt erst die Ergebnisse, dann die mitwandernden Positionen, denn
ein abweichendes Ergebnis hält die Position zurück. Zuletzt folgen die Aufgaben zu den Reden den Sitzungen.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from django.utils import timezone

from . import ergebnis, position, rede, zustaendigkeit

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.meetings.models import AgendaItemPosition

logger = logging.getLogger(__name__)

ABONNEMENT: Final = "work.durchlauf"
ABONNEMENT_BATCH: Final = 500
RIS_TYPEN: Final = (
    "ris.meeting.scheduled",
    "ris.meeting.changed",
    "ris.agendaitem.changed",
    "ris.consultation.changed",
    "ris.paper.changed",
    "ris.resolution.adopted",
    "ris.voting.recorded",
    "ris.protocol.published",
    "ris.object.depublished",
)


def abgleichen(organization: Organization, *, jetzt: datetime | None = None) -> None:
    """Alle Abläufe der Organisation auf den Stand des RIS bringen; mehrfach aufgerufen ändert sich nichts."""
    jetzt = jetzt or timezone.now()
    ergebnis.abgleichen(organization, jetzt=jetzt)
    position.abgleichen(organization, jetzt=jetzt)
    rede.alle_abgleichen(organization)


def _sicher_abgleichen(organizations: Iterable[Organization]) -> None:
    for organization in organizations:
        try:
            abgleichen(organization)
        except Exception:
            logger.exception("Durchlauf der Vorlagen nicht abgeglichen (organization=%s)", organization.pk)


def _mit_positionen(**auswahl: Any) -> list[Organization]:
    """Aktive Organisationen, die in der Vorbereitung schon Positionen führen; nur sie haben etwas abzugleichen."""
    from django.db.models import Exists, OuterRef

    from apps.tenants.models import Organization
    from apps.work.meetings.models import AgendaItemPosition

    positionen = AgendaItemPosition.objects.filter(organization=OuterRef("pk"))
    return list(Organization.objects.filter(Exists(positionen), is_active=True, **auswahl).distinct().order_by("pk"))


def aus_dem_ris(ereignisse: list[Any], delivery: Any = None) -> None:
    """Zustellung ``work.durchlauf``: die Organisationen der betroffenen Kommunen abgleichen, je Lauf einmal."""
    kommunen = {ereignis.body_id for ereignis in ereignisse if ereignis.body_id}
    if kommunen:
        je_id = {o.pk: o for o in _mit_positionen(body_id__in=kommunen)}
        je_id.update({o.pk: o for o in _mit_positionen(bodies__in=kommunen)})
        _sicher_abgleichen(je_id.values())


def alle_abgleichen() -> None:
    """Stündlich alle Organisationen: Dass eine Sitzung vorbei ist, meldet kein Ereignis."""
    _sicher_abgleichen(_mit_positionen())


def position_gespeichert(
    gespeichert: AgendaItemPosition, membership: Membership | None, *, redner_neu: bool = False
) -> None:
    """Nach jedem Speichern der Position: Aufgaben „Position vorschlagen“ und „Rede vorbereiten“ nachziehen."""
    zustaendigkeit.position_eingetragen(gespeichert, membership)
    if redner_neu:
        rede.abgleichen(gespeichert, neu=True)
