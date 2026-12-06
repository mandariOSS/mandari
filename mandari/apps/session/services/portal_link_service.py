# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuordnung Work-Nutzer ↔ Session-Person für die Rückmeldung im Portal (Issue #225).

Session (Verwaltung) und Work (Fraktionen) sind getrennte Welten. Eine Person im Sitzungsdienst
gilt nur dann als Nutzerin bzw. Nutzer von mandari Work, wenn ALLE Bedingungen erfüllt sind:

1. Eine Organisation des Kontos hat eine aktive Verbindung zur Verwaltung (AdministrationConnection)
   und das zugehörige Token der Verwaltung ist noch gültig – beide Seiten haben der Verbindung also
   zugestimmt, und die Verwaltung kann sie jederzeit beenden. Das Konto ist dort Mitglied (kein Gast)
   mit dem Recht „Sitzungen ansehen“.
2. Das Work-Konto ist aktiv und seine E-Mail-Adresse ist bestätigt (``email_verified``).
3. Genau eine aktive Person des Mandanten trägt dieselbe E-Mail-Adresse (ohne Beachtung der
   Groß-/Kleinschreibung). Mehrdeutige Adressen ordnen nichts zu.

Die Zuordnung verleiht nicht mehr, als das Postfach ohnehin kann: Wer die bestätigte Adresse
kontrolliert, erhält auch den Rückmeldelink per Mail. Work fragt sie nicht selbst ab, sondern über die
Abfragen und Befehle von Session (``apps/session/abfragen.py``, ``apps/session/commands.py``, Issue #1590).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from apps.common.feldverschluesselung import filtern
from apps.session.models import SessionPerson, SessionTenant


def _token_valid(connection: Any) -> bool:
    token = connection.get_token()
    return token is not None and bool(token.is_valid())


#: Recht in Work, Sitzungen zu sehen; ohne es zeigt das Portal keine Ladungen (``apps.common.permissions``)
MEETINGS_VIEW = "meetings.view"


def person_for_user_in_tenant(user: Any, tenant: SessionTenant) -> SessionPerson | None:
    """
    Session-Person eines Kontos bei einer Verwaltung, ohne Auswahl einer Fraktion (Portal in Work, Profil Einreichung,
    Issues #225, #1228).

    Die Bedingungen der Moduldokumentation: Konto aktiv, E-Mail-Adresse bestätigt, genau eine
    aktive Person des Mandanten mit dieser Adresse, und das Konto gehört als Mitglied (kein Gast, mit dem Recht
    „Sitzungen ansehen“) zu einer Organisation, die aktiv und mit gültigem Token mit der Verwaltung verbunden ist.
    """
    from apps.tenants.models import Membership
    from apps.work.motions.models import AdministrationConnection

    if user is None or not getattr(user, "is_active", False) or not getattr(user, "email_verified", False):
        return None
    email = str(getattr(user, "email", "") or "").strip()
    if not email or not tenant.is_active:
        return None
    connections = AdministrationConnection.objects.filter(tenant=tenant, is_active=True)
    organization_ids = [connection.organization_id for connection in connections if _token_valid(connection)]
    memberships = Membership.objects.filter(
        user=user, organization_id__in=organization_ids, is_active=True, is_guest=False
    )
    if not any(membership.has_permission(MEETINGS_VIEW) for membership in memberships):
        return None
    persons = list(filtern(SessionPerson.objects.filter(tenant=tenant, is_active=True), email__iexact=email)[:2])
    return persons[0] if len(persons) == 1 else None


def portal_person_ids(tenant: SessionTenant) -> set[Any]:
    """
    IDs aller Personen des Mandanten, die ihre Ladungen in mandari Work abrufen können.

    Grundlage für den Zustellweg „Portal“: Ohne Portalzugang fällt die Ladung auf E-Mail zurück.
    """
    from apps.tenants.models import Membership
    from apps.work.motions.models import AdministrationConnection

    connections = list(AdministrationConnection.objects.filter(tenant=tenant, is_active=True))
    organization_ids = [c.organization_id for c in connections if _token_valid(c)]
    if not organization_ids:
        return set()
    verified = {
        str(email).lower()
        for email in Membership.objects.filter(
            organization_id__in=organization_ids,
            is_active=True,
            is_guest=False,
            user__is_active=True,
            user__email_verified=True,
        ).values_list("user__email", flat=True)
    }
    if not verified:
        return set()
    persons = list(
        SessionPerson.objects.filter(tenant=tenant, is_active=True).exclude(email="").values_list("id", "email")
    )
    counts = Counter(str(email).lower() for _pk, email in persons)
    return {pk for pk, email in persons if counts[str(email).lower()] == 1 and str(email).lower() in verified}
