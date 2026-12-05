# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisse der Mitgliedschaften für die Datendrehscheibe (Issue #529, ``docs/adr/20260929-ereignistechnik-postgres.md``).

``apps.work.organization.services`` meldet hier, dass jemand der Organisation beigetreten ist (freigeschaltete
Registrierungsanfrage, Selbstregistrierung mit sofortigem Zugang). Das Ereignis entsteht in derselben Transaktion wie
die Änderung; das Abonnement ``benachrichtigung`` benachrichtigt daraus die Freigebenden. Schalter und Schreiben:
``apps.work.notifications.ereignisse``.

Aggregat ist die Mitgliedschaft (``Membership``).
"""

from __future__ import annotations

from typing import Any, Final

from django.db import transaction

from apps.events import CanonicalRef
from apps.work.notifications import ereignisse as benachrichtigung

BEIGETRETEN: Final = "work.membership.joined"


def beigetreten(member: Any, inviter: Any = None) -> bool:
    """``work.membership.joined`` schreiben; ``True``, wenn der direkte Aufruf entfällt (``aktiv``).

    ``inviter`` ist die Mitgliedschaft, die freigeschaltet hat (Auslöser); bei der Selbstregistrierung ``None``.
    """
    # Sicherungspunkt in der Transaktion, die die Mitgliedschaft aktiviert (``services``): beides oder nichts.
    # Ohne äußere Transaktion eine eigene, wie ``publish`` sie verlangt.
    with transaction.atomic():
        return benachrichtigung.melden(
            BEIGETRETEN,
            aggregate=CanonicalRef("Membership", member.id),
            organization_id=member.organization_id,
            actor=inviter,
            payload={
                "membership": member.id,
                "organization": member.organization_id,
                "inviter": inviter.id if inviter is not None else None,
            },
        )
