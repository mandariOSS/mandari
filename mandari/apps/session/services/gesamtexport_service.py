# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport eines Mandanten (Issue #1795): wer ihn anstoßen darf, Protokoll und Hinweise. Den Export selbst erzeugt
``hub/export``.

Er enthält alles, auch Nichtöffentliches, Bankverbindungen und Entschädigungen. Anstoßen darf ihn deshalb nur die
Administration mit mandantenweitem Zugang zu Nichtöffentlichem. Das Prüfprotokoll gehört nicht zu ihrer Vollmacht
(Funktionstrennung, Issue #221): Es ist nur dabei, wenn die Person es auch einzeln exportieren dürfte. Jeder Export und
jeder Download steht im Prüfprotokoll; die übrige Administration bekommt eine E-Mail.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any, Final

from django.conf import settings
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.session import audit
from apps.session.models import SessionGesamtexport, SessionTenant, SessionUser
from apps.session.rechte.pruefung import als_zugriff
from apps.session.rechte.rollen import administration_q, ist_administration
from hub.commands.channel import current_channel
from hub.export.modell import Exportauftrag

from .user_invitations import sender_for

logger = logging.getLogger(__name__)

RECHT: Final = "manage_settings"
RECHT_PRUEFPROTOKOLL: Final = "export_audit_log"
MAILVORLAGE: Final = "emails/session/full_export"
#: So viele Einträge zeigt die Seite
ANZEIGEN: Final = 20


def darf(session_user: SessionUser | None, rechte: Collection[str]) -> bool:
    """Administration mit mandantenweitem Zugang zu nichtöffentlichen Sitzungen und Vorlagen."""
    zugriff = als_zugriff(rechte)
    return bool(
        ist_administration(session_user)
        and RECHT in zugriff
        and zugriff.alle_noe_sitzungen
        and zugriff.alle_noe_vorlagen
    )


def mit_pruefprotokoll(rechte: Collection[str]) -> bool:
    return RECHT_PRUEFPROTOKOLL in als_zugriff(rechte)


def exporte(tenant: SessionTenant) -> QuerySet[SessionGesamtexport]:
    """Die letzten Gesamtexporte, auch gelöschte (Nachweis)."""
    return SessionGesamtexport.objects.filter(tenant=tenant).order_by("-created_at")[:ANZEIGEN]


def angestossen_von(export: Exportauftrag) -> str:
    """Wer den Export angestoßen hat, für Listen und Hinweise."""
    name = str(export.requested_by_name)
    if export.source == Exportauftrag.Anlass.KUNDENKONTO:
        return f"{name} (Kundenkonto)" if name else "Kundenkonto"
    return name or "Unbekannt"


def vermerken(export: SessionGesamtexport, aktion: str) -> None:
    angaben: dict[str, Any] = {
        "anlass": export.get_source_display(),
        "openpgp": bool(export.openpgp_fingerprint),
        "pruefprotokoll": export.includes_audit_log,
    }
    audit.log_event(
        aktion,
        export,
        tenant=export.tenant,
        changes={**angaben, **current_channel().audit_details()},
        object_repr=f"Gesamtexport vom {timezone.localtime(export.created_at):%d.%m.%Y %H:%M}",
    )


def benachrichtigen(export: SessionGesamtexport) -> None:
    """E-Mail an die übrige Administration; ein Fehler dabei hält den Export nicht auf."""
    tenant = export.tenant
    personen = (
        SessionUser.objects.filter(administration_q(), tenant=tenant, is_active=True, user__is_active=True)
        .select_related("user")
        .distinct()
    )
    basis = str(getattr(settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    for person in personen:
        if person.pk == export.requested_by_id or not person.user.email:
            continue
        try:
            mail.send_template(
                kind="session.gesamtexport",
                subject=f"Gesamtexport angestoßen: {tenant.name}",
                template_name=MAILVORLAGE,
                context={
                    "tenant": tenant,
                    "von": angestossen_von(export),
                    "zeitpunkt": export.created_at,
                    "url": f"{basis}{reverse('session:full_export', kwargs={'tenant_slug': tenant.slug})}",
                },
                to=[person.user.email],
                from_email=sender_for(tenant.name),
            )
        except Exception:
            logger.exception("Hinweis auf den Gesamtexport %s nicht versendet", export.pk)
