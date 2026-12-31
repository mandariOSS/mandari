# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuständigkeit für ein Amt: wer mitzeichnet, Stellungnahmen abgibt und zum benannten Kreis eines Amts gehört (Issue #775).

Zwei Quellen, eine Antwort:

- die einfache Zuordnung ``SessionUser.departments`` (Einstellungen › Benutzer), unbefristet;
- eine Rollenzuweisung für genau dieses Amt mit „zuständig“ (``SessionRoleAssignment.responsible``), wahlweise befristet –
  nur bei eingeschaltetem Schalter „Rechte mit Geltungsbereich“ des Mandanten.

Zuständig ist man für das genannte Amt, nicht für die Sachgebiete darunter: Die Rechte der Rolle reichen in den Teilbaum,
die Station eines Sachgebiets zeichnet trotzdem dieses selbst. Eine Zuweisung ohne „zuständig“ gibt nur ihre Rechte; wer
für ein Amt liest, zeichnet damit nicht für das Amt mit.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import date
from typing import Any

from django.db.models import Q, QuerySet
from django.utils import timezone


def _wirksam(zuweisungen: QuerySet[Any], tag: date | None = None) -> QuerySet[Any]:
    """Am Stichtag wirksame Zuweisungen mit „zuständig“. Den Schalter des Mandanten prüft der Aufrufer."""
    tag = tag or timezone.localdate()
    return zuweisungen.filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=tag),
        Q(valid_until__isnull=True) | Q(valid_until__gte=tag),
        scope_type="amt",
        responsible=True,
        revoked_at__isnull=True,
        role__is_active=True,
    ).order_by()


def aemter_abfrage(session_user: Any, tag: date | None = None) -> QuerySet[Any]:
    """
    Kennungen der Ämter, für die ein Konto am Stichtag (``None``: heute) selbst zuständig ist – ohne Vertretungen, als
    Unterabfrage für ``__in``.
    """
    eigene = session_user.departments.order_by().values("pk")
    if not session_user.tenant.scoped_permissions_enabled:
        return eigene  # type: ignore[no-any-return]
    from apps.session.models import SessionOrganization, SessionRoleAssignment

    zustaendig = _wirksam(SessionRoleAssignment.objects.filter(user=session_user), tag)
    return SessionOrganization.objects.filter(
        Q(pk__in=eigene) | Q(pk__in=zustaendig.values("scope_id")),
        tenant_id=session_user.tenant_id,
    ).values("pk")


def konten_der_aemter(tenant_id: Any, aemter: Collection[Any]) -> Q:
    """Bedingung für ``SessionUser``: selbst zuständig für eines der Ämter eines Mandanten."""
    from apps.session.models import SessionRoleAssignment, SessionTenant, SessionUser

    zugeordnet = Q(
        pk__in=SessionUser.departments.through.objects.filter(sessionorganization__in=aemter).values("sessionuser")
    )
    if not SessionTenant.objects.filter(pk=tenant_id, scoped_permissions_enabled=True).exists():
        return zugeordnet
    wirksam = _wirksam(SessionRoleAssignment.objects.filter(tenant_id=tenant_id, scope_id__in=aemter))
    return zugeordnet | Q(pk__in=wirksam.values("user"))


def eigene_aemter(session_user: Any) -> list[Any]:
    """Kennungen der Ämter, für die ein Konto selbst zuständig ist, ohne Vertretungen."""
    return [zeile["pk"] for zeile in aemter_abfrage(session_user)]


def zustaendig_je_konto(tenant: Any, konten: Iterable[Any]) -> dict[Any, list[Any]]:
    """
    Heute wirksame Zuweisungen mit „zuständig“ je Konto (Kennung → Zuweisungen mit ``amt`` und Zeitraum), für die Listen
    der Einstellungen. Ohne Schalter des Mandanten leer und ohne Abfrage.
    """
    from apps.session.models import SessionOrganization, SessionRoleAssignment

    if not tenant.scoped_permissions_enabled:
        return {}
    zeilen = list(_wirksam(SessionRoleAssignment.objects.filter(tenant=tenant, user__in=list(konten))))
    aemter = SessionOrganization.objects.in_bulk({zeile.scope_id for zeile in zeilen})
    ergebnis: dict[Any, list[Any]] = {}
    for zeile in zeilen:
        zeile.amt = aemter.get(zeile.scope_id)
        if zeile.amt is not None:
            ergebnis.setdefault(zeile.user_id, []).append(zeile)
    return ergebnis


def aemter_mit_namen(session_user: Any) -> QuerySet[Any]:
    """Die eigenen Ämter als Organisationen, für „Meine Ämter“ und „Meine Mitzeichnungen“."""
    from apps.session.models import SessionOrganization

    return SessionOrganization.objects.filter(pk__in=aemter_abfrage(session_user))


def ist_zustaendig(session_user: Any, amt: Any) -> bool:
    """Ist das Konto selbst für dieses Amt zuständig (ohne Vertretungen und ohne Administrator-Vollmacht)?"""
    return aemter_abfrage(session_user).filter(pk=amt).exists()
