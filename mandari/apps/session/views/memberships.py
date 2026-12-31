# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Besetzungs-Verwaltung (Gremienmitgliedschaften) für das Session RIS (Issue #27).

Mitgliedschaften mit Funktion (Vorsitz, stellv. Vorsitz, Mitglied,
sachkundige/r Bürger/in, …), Stimmrecht, Vertreterregelung und Zeitraum —
inklusive Nachrücker-Flow (Mitgliedschaft beenden + Nachfolger anlegen
in einem Schritt). Alle Änderungen werden über die Audit-Signale
protokolliert.

Die Views lesen nur das Formular; jede Änderung ist ein Befehl aus ``apps.session.befehle.gremien``
(Issue #1589), derselbe wie über die gemeinsame Schnittstelle.

Plausibilität (``membership_service``): Das Ende liegt nie vor dem Beginn, eine Person hat in einem
Gremium keine zwei Besetzungen mit überschneidendem Zeitraum, und die Wahlperiode folgt dem Beginn.
Ungültige Eingaben ergeben eine Meldung, nie einen Serverfehler oder einen halben Stand.
"""

from datetime import date, timedelta
from typing import Any

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View

from apps.common.formatting import parse_iso_date
from apps.common.params import uuid_param

from ..befehle import ausfuehren
from ..befehle import gremien as befehle
from ..models import (
    SessionOrganization,
    SessionOrganizationMembership,
)
from ..permissions import SessionViewMixin

# =============================================================================
# HELPERS
# =============================================================================


def _get_membership(view, membership_id):
    return get_object_or_404(
        SessionOrganizationMembership.objects.select_related("organization", "person"),
        pk=membership_id,
        organization__tenant=view.session_tenant,
    )


def _org_redirect(view, organization):
    return redirect(
        "session:organization_detail",
        tenant_slug=view.session_tenant.slug,
        organization_id=organization.id,
    )


def _kennung(raw_id) -> str | None:
    """Kennung aus dem Formular als Text; leer oder ungültig ergibt None."""
    kennung = uuid_param(raw_id)
    return str(kennung) if kennung is not None else None


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day is not None else None


def _valid_role(raw_role, default: str) -> str:
    valid_roles = {c[0] for c in SessionOrganizationMembership._meta.get_field("role").choices}
    return raw_role if raw_role in valid_roles else default


def _membership_after(membership_id):
    """Besetzung nach dem Befehl, für die Meldung (Name, Funktion, Ende)."""
    # mandant: Kennung aus der Quittung des Befehls oder von der Besetzung, die die Ansicht geladen hat
    return SessionOrganizationMembership.objects.select_related("organization", "person").get(pk=membership_id)


# =============================================================================
# VIEWS
# =============================================================================


class MembershipCreateView(SessionViewMixin, View):
    """Besetzung anlegen (aus der Gremien-Detailseite)."""

    permission_required = "manage_organizations"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, organization_id):
        organization = get_object_or_404(SessionOrganization, pk=organization_id, tenant=self.session_tenant)
        person = _kennung(request.POST.get("person"))
        if person is None:
            messages.error(request, "Bitte eine Person auswählen.")
            return _org_redirect(self, organization)
        inhalt: dict[str, Any] = {
            "organization": str(organization.pk),
            "person": person,
            "role": _valid_role(request.POST.get("role", "member"), "member"),
            "has_voting_rights": request.POST.get("has_voting_rights") == "on",
            "start_date": _iso(parse_iso_date(request.POST.get("start_date")) or timezone.localdate()),
        }
        if end_date := parse_iso_date(request.POST.get("end_date")):
            inhalt["end_date"] = end_date.isoformat()
        if request.POST.get("substitute_for"):
            substitute_for = _kennung(request.POST["substitute_for"])
            if substitute_for is None:
                messages.error(request, "Die vertretene Person wurde nicht gefunden.")
                return _org_redirect(self, organization)
            inhalt["substitute_for"] = substitute_for
        ergebnis = ausfuehren(request, befehle.BESETZEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _org_redirect(self, organization)
        membership = _membership_after(ergebnis.quittung.reference)
        messages.success(
            request,
            f"{membership.person.display_name} wurde als {membership.get_role_display()} aufgenommen.",
        )
        return _org_redirect(self, organization)


class MembershipUpdateView(SessionViewMixin, View):
    """Besetzung bearbeiten (Funktion, Stimmrecht, Vertretung, Zeitraum)."""

    permission_required = "manage_organizations"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, membership_id):
        membership = _get_membership(self, membership_id)
        organization = membership.organization
        inhalt: dict[str, Any] = {"membership": str(membership.pk)}
        if "start_date" in request.POST and (start_date := parse_iso_date(request.POST.get("start_date"))):
            inhalt["start_date"] = start_date.isoformat()
        if "end_date" in request.POST:
            inhalt["end_date"] = _iso(parse_iso_date(request.POST.get("end_date")))
        inhalt["role"] = _valid_role(request.POST.get("role", membership.role), membership.role)
        inhalt["has_voting_rights"] = request.POST.get("has_voting_rights") == "on"
        if "end_reason_shown" in request.POST:
            inhalt["recalled"] = request.POST.get("end_reason") == SessionOrganizationMembership.END_RECALLED
        if "substitute_for" in request.POST:
            if request.POST["substitute_for"]:
                substitute_for = _kennung(request.POST["substitute_for"])
                if substitute_for is None:
                    messages.error(request, "Die vertretene Person wurde nicht gefunden.")
                    return _org_redirect(self, organization)
                inhalt["substitute_for"] = substitute_for
            else:
                inhalt["substitute_for"] = None
        ergebnis = ausfuehren(request, befehle.BESETZUNG_AENDERN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return _org_redirect(self, organization)
        messages.success(request, f"Besetzung von {membership.person.display_name} wurde aktualisiert.")
        return _org_redirect(self, organization)


class MembershipEndView(SessionViewMixin, View):
    """Mitgliedschaft beenden (Ausscheiden); das Ende ist der letzte Tag der Mitgliedschaft."""

    permission_required = "manage_organizations"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, membership_id):
        membership = _get_membership(self, membership_id)
        end_date = parse_iso_date(request.POST.get("end_date")) or timezone.localdate()
        inhalt = {
            "membership": str(membership.pk),
            "end_date": end_date.isoformat(),
            "recalled": request.POST.get("end_reason") == SessionOrganizationMembership.END_RECALLED,
        }
        ergebnis = ausfuehren(request, befehle.BEENDEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _org_redirect(self, membership.organization)
        recalled = bool(ergebnis.quittung.data.get("abberufen"))
        membership = _membership_after(membership.pk)
        messages.success(
            request,
            f"Mitgliedschaft von {membership.person.display_name} wurde zum {membership.end_date:%d.%m.%Y} "
            f"{'durch Abberufung ' if recalled else ''}beendet.",
        )
        return _org_redirect(self, membership.organization)


class MembershipSuccessionView(SessionViewMixin, View):
    """
    Nachrücker-Flow: Mitgliedschaft beenden + Nachfolger anlegen in einem Schritt.

    Die ausscheidende Person ist bis zum Vortag Mitglied, die nachrückende ab dem gewählten Tag – so hat
    das Gremium an keinem Tag einen Sitz doppelt (Ladung, Anwesenheit, Beschlussfähigkeit). Beides gilt
    nur zusammen (eine Transaktion). Ist das Ausscheiden zum Vortag schon erfasst, bleibt es unverändert.
    """

    permission_required = "manage_organizations"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, membership_id):
        membership = _get_membership(self, membership_id)
        organization = membership.organization
        successor = _kennung(request.POST.get("successor"))
        if successor is None:
            messages.error(request, "Bitte die nachrückende Person auswählen.")
            return _org_redirect(self, organization)
        change_date = parse_iso_date(request.POST.get("change_date")) or timezone.localdate()
        inhalt = {"membership": str(membership.pk), "successor": successor, "change_date": change_date.isoformat()}
        ergebnis = ausfuehren(request, befehle.NACHRUECKEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _org_redirect(self, organization)
        successor_membership = _membership_after(ergebnis.quittung.reference)
        last_day = change_date - timedelta(days=1)
        messages.success(
            request,
            f"{successor_membership.person.display_name} rückt zum {change_date:%d.%m.%Y} für "
            f"{membership.person.display_name} nach "
            f"({membership.person.display_name} gehört dem Gremium bis {last_day:%d.%m.%Y} an).",
        )
        return _org_redirect(self, organization)
