# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisse der Support-Tickets für die Datendrehscheibe (Issue #529, ``docs/adr/20260929-ereignistechnik-postgres.md``).

Die Befehle in ``apps.work.befehle.support`` und die Ticketverwaltung im Admin melden hier, dass sich der Status eines
Tickets geändert hat oder der Support geantwortet hat. Das Ereignis entsteht in derselben Transaktion wie die Änderung;
das Abonnement ``benachrichtigung`` benachrichtigt daraus die Person, die das Ticket angelegt hat. Schalter und
Schreiben: ``apps.work.notifications.ereignisse``.

Aggregat ist das Ticket (``SupportTicket``). Antworten aus dem Admin haben keine auslösende Mitgliedschaft.
"""

from __future__ import annotations

from typing import Any, Final

from django.db import transaction

from apps.events import CanonicalRef
from apps.work.notifications import ereignisse as benachrichtigung

STATUS_GEAENDERT: Final = "work.support_ticket.status_changed"
BEANTWORTET: Final = "work.support_ticket.replied"


def melden(typ: str, ticket: Any, actor: Any, **felder: Any) -> bool:
    """Ereignis ``typ`` zum Ticket schreiben; ``True``, wenn der direkte Aufruf entfällt (``aktiv``)."""
    # Eigene Transaktion bzw. Sicherungspunkt: Die Antwort im Admin läuft ohne äußere Transaktion
    with transaction.atomic():
        return benachrichtigung.melden(
            typ,
            aggregate=CanonicalRef("SupportTicket", ticket.id),
            organization_id=ticket.organization_id,
            actor=actor,
            payload={"ticket": ticket.id, "organization": ticket.organization_id, **felder},
        )


def status_geaendert(ticket: Any, alt: str, neu: str, actor: Any = None) -> bool:
    """``work.support_ticket.status_changed``; ``True``, wenn der direkte Aufruf entfällt (``aktiv``)."""
    return melden(STATUS_GEAENDERT, ticket, actor, old_status=alt, new_status=neu)


def beantwortet(ticket: Any, nachricht: Any) -> bool:
    """``work.support_ticket.replied`` (Antwort des Supports); ``True``, wenn der direkte Aufruf entfällt."""
    return melden(BEANTWORTET, ticket, None, message=nachricht.id)
