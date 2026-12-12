# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Textbausteine und Standard-Tagesordnungspunkte (Issue #85).

- apply_standard_items(): beim Anlegen einer Sitzung die für das Gremium
  hinterlegten Standard-TOPs automatisch in die Tagesordnung übernehmen.
- Textbausteine werden clientseitig in die Editor-Felder eingefügt;
  Platzhalter ({gremium}, {datum}, {sitzung}, {vorlage}) ersetzt das
  Formular-JavaScript mit den Werten des jeweiligen Kontexts.
"""

from collections.abc import Iterable

from django.db.models import Q

from ..models import SessionAgendaItem, SessionMeeting, SessionStandardAgendaItem

# Ende-TOPs stehen anfangs mit sehr hohen Order-Werten hinter den Anfangs-TOPs. Dass später
# ergänzte TOPs davor landen, sichert die Kennzeichnung is_end_item (agenda_service.insertion_order),
# denn renumber_agenda setzt die Reihenfolge auf 1..n.
END_ORDER_BASE = 900000


def standard_items_for(meeting: SessionMeeting):
    """Aktive Standard-TOPs für das Gremium der Sitzung (inkl. „alle Gremien")."""
    return (
        SessionStandardAgendaItem.objects.filter(tenant=meeting.tenant, is_active=True)
        .filter(Q(organization__isnull=True) | Q(organization=meeting.organization))
        .order_by("placement", "order", "created_at")  # Betreff verschlüsselt (#1695)
    )


def in_reihenfolge(vorlagen: Iterable[SessionStandardAgendaItem]) -> list[SessionStandardAgendaItem]:
    """
    Standard-TOPs nach Position, Ordnung und Betreff, wie früher in der Datenbank. Der Betreff ist verschlüsselt
    (#1695), deshalb im Speicher; bei gleichem Betreff bleibt die Reihenfolge der Anlage.
    """
    return sorted(vorlagen, key=lambda vorlage: (vorlage.placement, vorlage.order, vorlage.name.casefold()))


def apply_standard_items(meeting: SessionMeeting) -> int:
    """
    Standard-TOPs in eine (frisch angelegte) Sitzung übernehmen.

    Bereits vorhandene TOPs bleiben unberührt; die Nummern werden
    fortlaufend hinter den vorhandenen TOPs vergeben.
    """
    existing = meeting.agenda_items.count()
    number = existing
    created = 0

    start_items = []
    end_items = []
    for template in in_reihenfolge(standard_items_for(meeting)):
        (start_items if template.placement == "start" else end_items).append(template)

    for index, template in enumerate(start_items):
        number += 1
        SessionAgendaItem.objects.create(
            meeting=meeting,
            number=str(number),
            order=(existing + index + 1) * 100,
            name=template.name,
            kind=template.kind,
            is_public=template.is_public and meeting.is_public,
        )
        created += 1

    for index, template in enumerate(end_items):
        number += 1
        SessionAgendaItem.objects.create(
            meeting=meeting,
            number=str(number),
            order=END_ORDER_BASE + index * 100,
            name=template.name,
            kind=template.kind,
            is_public=template.is_public and meeting.is_public,
            is_end_item=True,
        )
        created += 1

    return created
