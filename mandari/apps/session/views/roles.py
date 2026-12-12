# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen- und Rechteverwaltung für die Verwaltung selbst.

Jeder Mandant pflegt seine Rollen mit einer Rechte-Matrix — von den
Standardrollen (Administrator, Sachbearbeitung, …) bis zu eigenen Rollen
wie „Geräteverwaltung" oder „Kämmerei". Damit bleibt das System modular:
Neue Funktionsbereiche (z. B. Endgeräte) sind einzelne Rechte, die die
Verwaltung frei kombinieren kann.

Schutzmechanismen:
- Die letzte Admin-Rolle mit aktiven Nutzern kann weder gelöscht noch
  entmachtet werden (sonst sperrt sich der Mandant aus).
- Rollen mit zugewiesenen Nutzern und Standardrollen (``is_system_role``) können nicht gelöscht werden.
- Keine Rechteausweitung: Wer nicht Administrator ist, vergibt und entzieht nur
  Rechte aus den eigenen Rollen (``permissions.grantable_permissions``). Die
  Administrator-Rolle und die Kontrollrechte ändern nur Administratoren.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from ..befehle import ausfuehren, rollen
from ..models import SessionRole, SessionUser
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..rechte.rollen import ist_administration
from ..services.role_service import permission_fields


def _get_role(view, raw_id):
    if not raw_id:
        return None
    try:
        return SessionRole.objects.filter(tenant=view.session_tenant, pk=raw_id).first()
    except (ValueError, DjangoValidationError):
        return None


class RoleListView(SessionViewMixin, TemplateView):
    """Rollenübersicht mit Rechte-Matrix zum Bearbeiten."""

    template_name = "session/settings/roles.html"
    permission_required = "manage_users"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return ["session/neu/einstellungen/rollen.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Der Name ist verschlüsselt (#1695): sortiert wird nach dem Laden
        roles = sorted(
            SessionRole.objects.filter(tenant=self.session_tenant),
            key=lambda rolle: (not rolle.is_admin, (rolle.name or "").casefold()),
        )
        member_counts = {
            role.pk: SessionUser.objects.filter(tenant=self.session_tenant, roles=role).count() for role in roles
        }
        for role in roles:
            role.member_count = member_counts[role.pk]
        edit_role = _get_role(self, self.request.GET.get("edit"))
        edit_role_permissions = []
        if edit_role:
            edit_role_permissions = [
                field_name
                for _group, entries in permission_fields()
                for field_name, _label in entries
                if getattr(edit_role, field_name)
            ]
        context.update(
            {
                "roles": roles,
                "edit_role": edit_role,
                # Serverseitig angekreuzt (vorher Inline-Skript mit JSON-Liste, #172)
                "edit_role_permissions": set(edit_role_permissions),
                "permission_groups": permission_fields(),
                "grants_everything": ist_administration(self.session_user),
            }
        )
        return context


class RoleSaveView(SessionViewMixin, View):
    """Rolle anlegen oder bearbeiten (inkl. Rechte-Matrix); Befehle ``session.role.create`` und ``.update``."""

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        name = request.POST.get("name", "").strip()[:100]
        if not name:
            messages.error(request, "Bitte einen Rollennamen angeben.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        role = _get_role(self, request.POST.get("role_id"))
        felder = [field_name for _group, entries in permission_fields() for field_name, _label in entries]
        inhalt = {
            "name": name,
            "description": request.POST.get("description", "").strip(),
            "is_admin": request.POST.get("is_admin") == "1",
            "permissions": [f[4:] for f in felder if request.POST.get(f) == "1"],
        }
        if role is None:
            ergebnis = ausfuehren(request, rollen.ANLEGEN, inhalt)
        else:
            ergebnis = ausfuehren(request, rollen.AENDERN, {"role": str(role.pk), **inhalt})
        if ergebnis.ok:
            messages.success(request, f"Rolle „{name}“ gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_roles", tenant_slug=tenant_slug)


class RoleDeleteView(SessionViewMixin, View):
    """Rolle löschen (nur ohne zugewiesene Nutzer, nie die letzte Admin-Rolle); Befehl ``session.role.delete``."""

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        role = _get_role(self, request.POST.get("role_id"))
        if role is None:
            messages.error(request, "Rolle nicht gefunden.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, rollen.LOESCHEN, {"role": str(role.pk)})
        if ergebnis.ok:
            messages.success(request, f"Rolle „{role.name}“ gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_roles", tenant_slug=tenant_slug)
