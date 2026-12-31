# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung von Session an die Konten der Plattform (``apps.accounts.anbindungen``).

Die Plattform kennt keine Fachmodule (Schichtenmodell). Was sie für ihre Kontoregeln über Session-Mandanten wissen
muss, liefert Session hier; ``SessionConfig.ready`` meldet es an, auch wenn das Modul abgeschaltet ist
(``MODUL_SESSION=aus``): Zugänge, Einladungen und Protokolle bestehender Mandanten bleiben bindend.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final

from django.db.models import Q

from apps.accounts.anbindungen import Anbindung
from apps.accounts.anbindungen import anmelden as _anmelden

from .rechte.katalog import rechte_aus_haekchen

#: Bisherige Rechtenamen, deren Rechte einen zweiten Faktor verlangen
_ZWEITFAKTOR_NAMEN: Final = ("manage_users", "manage_settings", "view_audit_log", "export_audit_log")

#: Katalogrechte, mit denen ein Zugang einen zweiten Faktor verlangt: Verwaltung (auch über die Administrator-Vollmacht)
#: und die Kontrollrechte am Prüfprotokoll. Alle Einzelrechte daraus zählen: Auch wer nur Rollen zuweist oder nur
#: Schnittstellen verwaltet, verwaltet den Mandanten (Issue #775).
ZWEITFAKTOR_RECHTE: Final = tuple(sorted(rechte_aus_haekchen(_ZWEITFAKTOR_NAMEN)))


def zugang(user: Any) -> bool:
    """
    Hat das Konto einen Zugang zu einem Session-Mandanten, auch einen deaktivierten, oder ist es als Mandatskonto
    verknüpft (Übernahme per Adresse)?
    """
    from .models import SessionPerson, SessionUser

    return SessionUser.objects.filter(user=user).exists() or SessionPerson.objects.filter(account=user).exists()


def offene_einladung(email: str, jetzt: datetime) -> bool:
    """Wartet eine gültige Einladung in einen Session-Mandanten auf die Adresse (verwaiste Konten)?"""
    from apps.common.feldverschluesselung import mit_adresse

    from .models import SessionInvitation, SessionMandateInvitation

    # Adressen verschlüsselt (#1695): Vergleich nach dem Laden
    return any(
        mit_adresse(modell.objects.filter(accepted_at__isnull=True, expires_at__gt=jetzt), email).exists()
        for modell in (SessionInvitation, SessionMandateInvitation)
    )


def zweitfaktor_gruende(user: Any, sitzung: Any = None) -> list[str]:
    """
    Verwaltung eines aktiven Mandanten, Leitstellen von Mandantengruppen und Mandatskonten (Issue #1899) verlangen
    einen zweiten Faktor.

    Ausnahme (Issue #95): Hat sich die Person in dieser Sitzung über den Anmeldedienst eines Mandanten angemeldet, der
    die Mehr-Faktor-Anmeldung des Dienstes anerkennt, und hat der Dienst sie belegt, entfällt der Grund dieses einen
    Mandanten (``sso.zweiter_faktor_erfuellt``). Alle übrigen Gründe bleiben.
    """
    from .models import SessionTenantGroupMembership, SessionUser
    from .rechte.rollen import rolle_mit_recht_q
    from .services import mandatskonten
    from .sso import zweiter_faktor_erfuellt

    session_users = (
        SessionUser.objects.filter(user=user, is_active=True, tenant__is_active=True)
        .filter(
            # Protokollzugriff (Issue #221): Lese- und Anmeldeprotokolle sind besonders schutzbedürftig
            rolle_mit_recht_q(*ZWEITFAKTOR_RECHTE) | Q(tenant__require_2fa=True)
        )
        .select_related("tenant")
        .distinct()
    )
    erfuellt = zweiter_faktor_erfuellt(sitzung)
    gruende = [
        f"Verwaltung {session_user.tenant.name}"
        for session_user in session_users
        if str(session_user.tenant_id) != erfuellt
    ]

    # Leitstelle einer Mandantengruppe (Issue #317): mandantenübergreifende Sicht
    leitstellen = SessionTenantGroupMembership.objects.filter(
        user=user, is_active=True, group__is_active=True
    ).select_related("group")
    gruende.extend(f"Leitstelle {membership.group.name}" for membership in leitstellen)

    # Mandatskonto: liest die nichtöffentlichen Unterlagen seiner Gremien
    gruende.extend(
        f"Mandat {person.tenant.name}" for person in mandatskonten.mandate(user) if str(person.tenant_id) != erfuellt
    )
    return gruende


def leerlauf_minuten(user: Any) -> list[int]:
    """
    Leerlauf-Grenzen der Mandanten, die das Konto verwaltet (``apps.accounts.leerlauf``, Issue #1885): dieselben Rechte
    wie bei der Zwei-Faktor-Pflicht. Leitstellen sehen mehrere Mandanten und haben den Standard von Session.
    """
    from apps.accounts.leerlauf import STANDARD_SESSION

    from .models import SessionTenantGroupMembership, SessionUser
    from .rechte.rollen import rolle_mit_recht_q

    grenzen = list(
        SessionUser.objects.filter(user=user, is_active=True, tenant__is_active=True)
        .filter(rolle_mit_recht_q(*ZWEITFAKTOR_RECHTE))
        .values_list("tenant__admin_idle_minutes", flat=True)
        .distinct()
    )
    if SessionTenantGroupMembership.objects.filter(user=user, is_active=True, group__is_active=True).exists():
        grenzen.append(STANDARD_SESSION)
    return grenzen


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


def anmeldedienste(next_url: str) -> list[tuple[str, str]]:
    """Knopf zum Anmeldedienst des Mandanten, in den ``next_url`` führt (Issue #95)."""
    from django.urls import reverse
    from django.utils.http import urlencode

    from .sso import einstellungen

    teile = str(next_url or "").split("/")
    if len(teile) < 3 or teile[0] != "" or teile[1] != "session" or not teile[2]:
        return []
    from .models import SessionTenant

    tenant = SessionTenant.objects.filter(slug=teile[2], is_active=True).first()
    dienst = einstellungen.aktiv(tenant) if tenant is not None else None
    if tenant is None or dienst is None:
        return []
    adresse = reverse("session:sso_anmelden", kwargs={"tenant_slug": tenant.slug})
    # Der Name stammt vom Mandanten; der Name des Mandanten daneben zeigt, wem der Knopf gehört
    return [(f"{dienst.display_name} ({tenant.name})", f"{adresse}?{urlencode({'next': next_url})}")]


def anmeldedienst(user: Any) -> str:
    """Name des eingeschalteten Anmeldedienstes, über den sich das Konto anmelden muss (Issue #95), sonst leer."""
    from .models import SessionSsoKonto

    konto = (
        SessionSsoKonto.objects.filter(user=user, tenant__is_active=True, tenant__anmeldedienst__enabled=True)
        .select_related("tenant__anmeldedienst")
        .first()
    )
    return str(konto.tenant.anmeldedienst.display_name) if konto is not None else ""


def fremdverwaltet(user: Any) -> bool:
    """Hat der Anmeldedienst eines Mandanten das Konto angelegt (Issue #95)?"""
    from .models import SessionSsoKonto

    return SessionSsoKonto.objects.filter(user=user).exists()


def passwort_setzen_erlaubt(user: Any) -> bool:
    """
    Konto eines Anmeldedienstes (ohne Passwort), dessen Mandanten den Dienst alle abgeschaltet haben: Es darf über
    „Passwort vergessen“ ein Passwort setzen (Issue #95). Solange ein Anmeldedienst eingeschaltet ist, nicht.
    """
    from .models import SessionSsoKonto

    konten = SessionSsoKonto.objects.filter(user=user)
    return konten.exists() and not konten.filter(tenant__is_active=True, tenant__anmeldedienst__enabled=True).exists()


def anmelden() -> None:
    """Session bei den Konten der Plattform anmelden (``SessionConfig.ready``)."""
    _anmelden(
        Anbindung(
            name="session",
            zugang=zugang,
            offene_einladung=offene_einladung,
            zweitfaktor_gruende=zweitfaktor_gruende,
            leerlauf_minuten=leerlauf_minuten,
            anmeldeereignis=anmeldeereignis,
            anmeldedienste=anmeldedienste,
            passwort_setzen_erlaubt=passwort_setzen_erlaubt,
            anmeldedienst=anmeldedienst,
            fremdverwaltet=fremdverwaltet,
        )
    )
