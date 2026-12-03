# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung von Session an die Konten der Plattform (``apps.accounts.anbindungen``).

Die Plattform kennt keine Fachmodule (Schichtenmodell). Was sie für ihre Kontoregeln über Session-Mandanten wissen
muss, liefert Session hier; ``SessionConfig.ready`` meldet es an, auch wenn das Modul abgeschaltet ist
(``MODUL_SESSION=aus``): Zugänge, Einladungen und Protokolle bestehender Mandanten bleiben bindend.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.db.models import Q

from apps.accounts.anbindungen import Anbindung
from apps.accounts.anbindungen import anmelden as _anmelden


def zugang(user: Any) -> bool:
    """Hat das Konto einen Zugang zu einem Session-Mandanten, auch einen deaktivierten (Übernahme per Adresse)?"""
    from .models import SessionUser

    return SessionUser.objects.filter(user=user).exists()


def offene_einladung(email: str, jetzt: datetime) -> bool:
    """Wartet eine gültige Einladung in einen Session-Mandanten auf die Adresse (verwaiste Konten)?"""
    from apps.common.feldverschluesselung import mit_adresse

    from .models import SessionInvitation

    # Adressen verschlüsselt (#1695): Vergleich nach dem Laden
    offen = SessionInvitation.objects.filter(accepted_at__isnull=True, expires_at__gt=jetzt)
    return mit_adresse(offen, email).exists()


def zweitfaktor_gruende(user: Any) -> list[str]:
    """Verwaltung eines aktiven Mandanten und Leitstellen von Mandantengruppen verlangen einen zweiten Faktor."""
    from .models import SessionTenantGroupMembership, SessionUser

    session_users = (
        SessionUser.objects.filter(user=user, is_active=True, tenant__is_active=True)
        .filter(
            Q(roles__is_admin=True)
            | Q(roles__can_manage_users=True)
            | Q(roles__can_manage_settings=True)
            # Protokollzugriff (Issue #221): Lese- und Anmeldeprotokolle sind besonders schutzbedürftig
            | Q(roles__can_view_audit_log=True)
            | Q(roles__can_export_audit_log=True)
            | Q(tenant__require_2fa=True)
        )
        .select_related("tenant")
        .distinct()
    )
    gruende = [f"Verwaltung {session_user.tenant.name}" for session_user in session_users]

    # Leitstelle einer Mandantengruppe (Issue #317): mandantenübergreifende Sicht
    leitstellen = SessionTenantGroupMembership.objects.filter(
        user=user, is_active=True, group__is_active=True
    ).select_related("group")
    gruende.extend(f"Leitstelle {membership.group.name}" for membership in leitstellen)
    return gruende


def anmeldeereignis(event: str, request: Any, user: Any, reason: str) -> bool:
    """
    Anmeldeereignis im Protokoll jedes aktiven Mandanten des Kontos (``SessionAuditLog``, Objekt ist der
    Session-Nutzer, Issue #221). ``False`` ohne aktiven Zugang: Dann schreibt die Plattform ins Sicherheitsprotokoll.
    """
    from . import audit
    from .models import SessionUser

    session_users = list(
        SessionUser.objects.filter(user=user, is_active=True, tenant__is_active=True).select_related("tenant", "user")
    )
    for session_user in session_users:
        audit.log_event(
            event,
            session_user,
            tenant=session_user.tenant,
            # Beim Fehlversuch ist nicht belegt, wer es war – nur das betroffene Konto
            user=None if event == "login_failed" else session_user,
            request=request,
            changes={"grund": reason} if reason else None,
        )
    return bool(session_users)


def anmelden() -> None:
    """Session bei den Konten der Plattform anmelden (``SessionConfig.ready``)."""
    _anmelden(
        Anbindung(
            name="session",
            zugang=zugang,
            offene_einladung=offene_einladung,
            zweitfaktor_gruende=zweitfaktor_gruende,
            anmeldeereignis=anmeldeereignis,
        )
    )
