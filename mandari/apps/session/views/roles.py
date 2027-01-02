# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen- und Rechteverwaltung für die Verwaltung selbst.

Jeder Mandant pflegt seine Rollen mit einer Rechte-Matrix nach Objektart (Issue #775) — von den Standardrollen
(Administrator, Sachbearbeitung, …) bis zu eigenen Rollen wie „Geräteverwaltung“ oder „Kämmerei“. Die Matrix zeigt jedes
Recht des Katalogs (``rechte/katalog.py``), das eine Funktion hat; die Verwaltung kombiniert sie frei.

Schutzmechanismen:
- Die letzte Admin-Rolle mit aktiven Nutzern kann weder gelöscht noch
  entmachtet werden (sonst sperrt sich der Mandant aus).
- Rollen mit zugewiesenen Nutzern und Standardrollen (``is_system_role``) können nicht gelöscht werden. Eine früher
  zugewiesene Rolle wird deaktiviert statt gelöscht und lässt sich reaktivieren.
- Keine Rechteausweitung: Wer nicht Administrator ist, vergibt und entzieht nur
  Rechte aus den eigenen Rollen (``permissions.grantable_permissions``). Die
  Administrator-Rolle und die Kontrollrechte ändern nur Administratoren. In der
  Matrix sind die übrigen Rechte gesperrt; der Befehl prüft es noch einmal.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from ..befehle import ausfuehren, rollen
from ..models import SessionRole, SessionUser
from ..permissions import SessionViewMixin, grantable_permissions
from ..rechte import katalog
from ..rechte.rollen import ist_administration
from ..services import role_service


def _get_role(view, raw_id):
    if not raw_id:
        return None
    try:
        return SessionRole.objects.filter(tenant=view.session_tenant, pk=raw_id).first()
    except (ValueError, DjangoValidationError):
        return None


class RoleListView(SessionViewMixin, TemplateView):
    """Rollenübersicht mit Rechte-Matrix zum Bearbeiten."""

    template_name = "session/neu/einstellungen/rollen.html"
    permission_required = "konto.rollen_verwalten"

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
        admin = ist_administration(self.session_user)
        context.update(
            {
                "roles": [role for role in roles if role.is_active],
                "inactive_roles": [role for role in roles if not role.is_active],
                "edit_role": edit_role,
                # Serverseitig angekreuzt (vorher Inline-Skript mit JSON-Liste, #172)
                "matrix": role_service.matrix(
                    katalog.vergebene_rechte(edit_role) if edit_role else (),
                    None if admin else grantable_permissions(self.session_user),
                ),
                "grants_everything": admin,
            }
        )
        return context


class RoleSaveView(SessionViewMixin, View):
    """Rolle anlegen oder bearbeiten (inkl. Rechte-Matrix); Befehle ``session.role.create`` und ``.update``."""

    permission_required = "konto.rollen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        if request.POST.get("active") == "1":
            return self._reaktivieren(request, tenant_slug)
        if "matrix" not in request.POST:
            # Seite von vor der Rollenmatrix: Ohne ihre Felder verlöre die Rolle beim Speichern alle Rechte
            messages.error(request, "Die Seite war veraltet. Bitte die Rolle noch einmal öffnen und speichern.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        name = request.POST.get("name", "").strip()[:100]
        if not name:
            messages.error(request, "Bitte einen Rollennamen angeben.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        role = _get_role(self, request.POST.get("role_id"))
        rechte = set(request.POST.getlist("rechte"))
        if role is not None and not ist_administration(self.session_user):
            # Gesperrte Felder schickt der Browser nicht mit: Rechte außerhalb des eigenen Umfangs bleiben, wie sie sind
            rechte |= katalog.vergebene_rechte(role) - katalog.OHNE_WIRKUNG - grantable_permissions(self.session_user)
        inhalt = {
            "name": name,
            "description": request.POST.get("description", "").strip(),
            "is_admin": request.POST.get("is_admin") == "1",
            "rights": sorted(rechte),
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

    def _reaktivieren(self, request, tenant_slug):
        """Deaktivierte Rolle wieder zur Auswahl stellen, mit ihren bisherigen Rechten."""
        role = _get_role(self, request.POST.get("role_id"))
        if role is None:
            messages.error(request, "Rolle nicht gefunden.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, rollen.AENDERN, {"role": str(role.pk), "active": True})
        if ergebnis.ok:
            messages.success(request, f"Rolle „{role.name}“ ist wieder aktiv. Zugewiesen ist sie noch niemandem.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_roles", tenant_slug=tenant_slug)


class RoleDeleteView(SessionViewMixin, View):
    """
    Rolle löschen (nur ohne zugewiesene Nutzer, nie die letzte Admin-Rolle); Befehl ``session.role.delete``. Eine früher
    zugewiesene Rolle deaktiviert der Befehl stattdessen.
    """

    permission_required = "konto.rollen_verwalten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        role = _get_role(self, request.POST.get("role_id"))
        if role is None:
            messages.error(request, "Rolle nicht gefunden.")
            return redirect("session:settings_roles", tenant_slug=tenant_slug)
        ergebnis = ausfuehren(request, rollen.LOESCHEN, {"role": str(role.pk)})
        if ergebnis.ok:
            deaktiviert = ergebnis.quittung.data.get("status") != "geloescht"
            messages.success(
                request,
                f"Rolle „{role.name}“ ist deaktiviert. Ihre früheren Zuweisungen bleiben als Nachweis."
                if deaktiviert
                else f"Rolle „{role.name}“ gelöscht.",
            )
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_roles", tenant_slug=tenant_slug)
