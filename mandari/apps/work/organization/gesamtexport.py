# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport einer Organisation (Issue #1795): wer ihn anstoßen darf, Protokoll und Hinweise. Den Export selbst erzeugt
``hub/export``.

Er enthält alles, auch Nichtöffentliches und personenbezogene Daten aller Mitglieder. Anstoßen darf ihn deshalb nur,
wer ohnehin alles davon sehen darf: Administrator:innen, die zur Verschwiegenheit verpflichtet sind. Jeder Export und
jeder Download steht im Prüfprotokoll, und die übrigen Administrator:innen bekommen einen Hinweis.
"""

from __future__ import annotations

from typing import Final

from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone

from apps.tenants.models import Membership, Organization
from hub.export.modell import Exportauftrag

from . import selectors
from .models import Gesamtexport

#: So viele Einträge zeigt die Seite
ANZEIGEN: Final = 20


def darf(membership: Membership | None) -> bool:
    """Administrator:in mit Zugang zu Nichtöffentlichem (Recht und Verpflichtung zur Verschwiegenheit)."""
    if membership is None:
        return False
    checker = selectors.permission_checker(membership)
    return bool(checker.is_admin() and checker.can_access_non_public())


def exporte(organization: Organization) -> QuerySet[Gesamtexport]:
    """Die letzten Gesamtexporte, auch gelöschte (Nachweis)."""
    return Gesamtexport.objects.filter(organization=organization).order_by("-created_at")[:ANZEIGEN]


def angestossen_von(export: Exportauftrag) -> str:
    """Wer den Export angestoßen hat, für Listen und Hinweise."""
    name = str(export.requested_by_name)
    if export.source == Exportauftrag.Anlass.KUNDENKONTO:
        return f"{name} (Kundenkonto)" if name else "Kundenkonto"
    return name or "Unbekannt"


def vermerken(export: Gesamtexport, aktion: str) -> None:
    from apps.work.faction import audit
    from hub.commands.channel import current_channel

    audit.log_event(
        aktion,
        export,
        organization=export.organization,
        changes={
            "anlass": export.get_source_display(),
            "openpgp": bool(export.openpgp_fingerprint),
            **current_channel().audit_details(),
        },
        is_internal=False,
        object_repr=f"Gesamtexport vom {timezone.localtime(export.created_at):%d.%m.%Y %H:%M}",
    )


def benachrichtigen(export: Gesamtexport) -> None:
    """Hinweis in mandari (und nach den Einstellungen der Person per E-Mail) an die übrigen Administrator:innen."""
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    empfaenger = [
        mitglied
        for mitglied in Membership.objects.filter(
            organization=export.organization, is_active=True, is_guest=False, roles__is_admin=True
        )
        .select_related("user")
        .distinct()
        if mitglied.pk != export.requested_by_id
    ]
    NotificationHub.send_bulk(
        empfaenger,
        NotificationType.SYSTEM_MESSAGE,
        "Gesamtexport der Organisation angestoßen",
        f"{angestossen_von(export)} erstellt einen Export aller Daten der Organisation. Er enthält auch "
        "Nichtöffentliches und die Daten aller Mitglieder.",
        link=reverse("work:organization_full_export", kwargs={"org_slug": export.organization.slug}),
        actor=export.requested_by,
    )
