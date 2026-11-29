# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenverwaltung der Organisation.

Jede Änderung ist ein Befehl (``apps/work/befehle/rollen.py``, Issue #1590): Die Views lesen nur das Formular, rufen
den Befehl und zeigen die Meldung wie bisher.
"""

import contextlib
from typing import Any

from django.contrib import messages
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.permissions import get_permissions_by_category
from apps.work.befehle import ausfuehren, rollen
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


def _rollen_inhalt(request) -> dict[str, Any]:
    """Formularfelder einer Rolle in der Form des Vertrags; fehlende Farbe und Priorität bleiben unverändert."""
    inhalt: dict[str, Any] = {
        "name": request.POST.get("name", "").strip(),
        "description": request.POST.get("description", "").strip(),
        "is_admin": request.POST.get("is_admin") == "on",
        "require_2fa": request.POST.get("require_2fa") == "on",
        "permissions": request.POST.getlist("permissions"),
    }
    farbe = request.POST.get("color")
    if farbe is not None:
        inhalt["color"] = farbe.strip()
    # Eine fehlende oder ungültige Priorität lässt die bisherige bzw. die Vorgabe stehen
    with contextlib.suppress(KeyError, ValueError):
        inhalt["priority"] = int(request.POST["priority"])
    return inhalt


class RoleListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List and manage roles."""

    template_name = "work/organization/roles.html"
    neue_vorlage = "work/organization/neu/rollen.html"
    permission_required = "organization.manage_roles"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "roles"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")
        context["roles"] = selectors.roles_with_member_count(self.organization)
        return context


class RoleCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new role."""

    template_name = "work/organization/role_form.html"
    neue_vorlage = "work/organization/neu/rolle.html"
    permission_required = "organization.manage_roles"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["is_edit"] = False
        context["role"] = None
        context["role_permissions"] = set()
        context["permission_categories"] = get_permissions_by_category()
        return context

    def post(self, request, *args, **kwargs):
        inhalt = _rollen_inhalt(request)
        ergebnis = ausfuehren(request, rollen.ANLEGEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:role_create", org_slug=self.organization.slug)
        messages.success(request, f"Rolle '{inhalt['name']}' wurde erstellt.")
        return redirect("work:roles", org_slug=self.organization.slug)


class RoleEditView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Edit an existing role."""

    template_name = "work/organization/role_form.html"
    neue_vorlage = "work/organization/neu/rolle.html"
    permission_required = "organization.manage_roles"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["is_edit"] = True
        role = selectors.get_role_or_404(self.organization, kwargs["role_id"])
        context["role"] = role
        context["role_permissions"] = selectors.role_permission_codes(role)
        context["permission_categories"] = get_permissions_by_category()
        return context

    def post(self, request, *args, **kwargs):
        role = selectors.get_role_or_404(self.organization, kwargs["role_id"])
        inhalt = _rollen_inhalt(request)
        ergebnis = ausfuehren(request, rollen.AENDERN, {"role": str(role.pk), **inhalt})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:role_edit", org_slug=self.organization.slug, role_id=role.id)
        messages.success(request, f"Rolle '{inhalt['name']}' wurde aktualisiert.")
        return redirect("work:roles", org_slug=self.organization.slug)


class RoleDeleteView(WorkViewMixin, View):
    """Delete a role (POST only)."""

    permission_required = "organization.manage_roles"

    def post(self, request, *args, **kwargs):
        role = selectors.get_role_or_404(self.organization, kwargs["role_id"])
        ergebnis = ausfuehren(request, rollen.LOESCHEN, {"role": str(role.pk)})
        if ergebnis.ok:
            messages.success(request, f"Rolle '{role.name}' wurde gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:roles", org_slug=self.organization.slug)


class RoleResetView(WorkViewMixin, View):
    """
    Setzt eine Standard-Rolle auf ihre Definition aus setup_roles zurück.

    Nur für Rollen, deren Name einer Standard-Rolle entspricht (POST only).
    """

    permission_required = "organization.manage_roles"

    def post(self, request, *args, **kwargs):
        role = selectors.get_role_or_404(self.organization, kwargs["role_id"])
        ergebnis = ausfuehren(request, rollen.ZURUECKSETZEN, {"role": str(role.pk)})
        if ergebnis.ok:
            messages.success(request, f"Rolle '{role.name}' wurde auf den Standard zurückgesetzt.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:roles", org_slug=self.organization.slug)


class RoleRestoreDefaultsView(WorkViewMixin, View):
    """
    Legt fehlende Standard-Rollen an (POST only).

    Bestehende Rollen — auch angepasste — bleiben unverändert.
    """

    permission_required = "organization.manage_roles"

    def post(self, request, *args, **kwargs):
        ergebnis = ausfuehren(request, rollen.STANDARD_ERGAENZEN, {"only_missing": True})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:roles", org_slug=self.organization.slug)
        kennungen = ergebnis.quittung.data.get("roles", []) if ergebnis.quittung is not None else []
        created = selectors.roles_by_id_order(self.organization, kennungen)
        if created:
            names = ", ".join(r.name for r in created)
            messages.success(request, f"{len(created)} Standard-Rolle(n) angelegt: {names}.")
        else:
            messages.info(request, "Alle Standard-Rollen sind bereits vorhanden.")
        return redirect("work:roles", org_slug=self.organization.slug)
