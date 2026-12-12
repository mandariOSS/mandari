# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitzeichnung von Vorlagen (Issue #81).

- Mitzeichnen/Zurückweisen einer Station (nur zugeordnete Ämter oder Admin,
  Stationen der Reihe nach)
- Arbeitsvorrat „Meine Mitzeichnungen"
- Verwaltung der Mitzeichnungsregeln und Amts-Zuordnungen (Einstellungen)

Jede Änderung ist ein Befehl (``apps/session/befehle/mitzeichnung.py``, Issue #1589): Die Views lesen das Formular
und rufen den Befehl auf, den auch die Schnittstelle anbietet.
"""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren
from ..befehle import mitzeichnung as befehle
from ..models import (
    SessionCosignatureRule,
    SessionOrganization,
    SessionPaper,
    SessionUser,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import cosign_service, delegation_service
from .bodies import BodyFilterMixin
from .nexturl import safe_next_url


class CosignatureActionView(SessionViewMixin, View):
    """Eine Mitzeichnungsstation mitzeichnen oder zurückweisen."""

    permission_required = "view_papers"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, cosign_id, action):
        if action not in ("sign", "reject"):
            messages.error(request, "Unbekannte Aktion.")
            return redirect("session:my_cosignatures", tenant_slug=tenant_slug)

        # Nichtöffentliche Vorlagen nur mit dem NÖ-Sichtrecht – sonst existiert die Station hier nicht
        cosignature = get_object_or_404(
            cosign_service.visible_cosignatures(self.session_user, self.session_permissions).select_related(
                "paper", "department"
            ),
            pk=cosign_id,
        )
        paper = cosignature.paper
        name = befehle.MITZEICHNEN if action == "sign" else befehle.ZURUECKWEISEN
        inhalt = {"cosignature": str(cosignature.pk), "comment": request.POST.get("comment", "").strip()}
        ergebnis = ausfuehren(request, name, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return self._redirect(request, paper)
        paper.refresh_from_db()
        vertreten = ergebnis.quittung.data.get("on_behalf_of")
        person = SessionUser.objects.select_related("user").filter(pk=vertreten).first() if vertreten else None
        vermerk = f" (in Vertretung für {person.user.email})" if person is not None else ""
        if action == "sign":
            messages.success(
                request,
                f"Mitzeichnung {cosignature.department.name} für {paper.display_reference} erteilt{vermerk}.",
            )
        else:
            messages.success(
                request,
                f"Mitzeichnung {cosignature.department.name} zurückgewiesen{vermerk} — "
                f"{paper.display_reference} ist wieder im Entwurf.",
            )
        return self._redirect(request, paper)

    def _redirect(self, request, paper):
        next_url = safe_next_url(request, self.session_tenant.slug)
        if next_url:
            return redirect(next_url)
        return redirect("session:paper_detail", tenant_slug=self.session_tenant.slug, paper_id=paper.id)


class MyCosignaturesView(BodyFilterMixin, SessionViewMixin, TemplateView):
    """Arbeitsvorrat: offene Mitzeichnungen der eigenen Ämter; ab der zweiten Körperschaft mit Filter (#756)."""

    template_name = "session/papers/cosign_list.html"
    permission_required = "view_papers"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 3); die bisherige Seite bleibt unverändert
        return ["session/neu/mitzeichnungen.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        pending = cosign_service.my_pending_cosignatures(self.session_user, self.session_permissions)
        if self.body_choice.active:
            pending = self.filter_body(pending, "paper__").select_related("paper__body")
        cosignatures = list(pending)
        for cosignature in cosignatures:
            cosignature.actionable = cosign_service.is_actionable(cosignature)
            # Vertretung (Issue #222): Stationen aus dem Arbeitsvorrat einer vertretenen Person
            cosignature.on_behalf_of = cosign_service.acting_for(self.session_user, cosignature)
        context.update(
            {
                "cosignatures": cosignatures,
                "my_departments": list(self.session_user.departments.all()),
                "my_delegations": delegation_service.incoming(self.session_user),
            }
        )
        return context


class CosignSettingsView(SessionViewMixin, TemplateView):
    """Einstellungen: Mitzeichnungsregeln und Amts-Zuordnungen."""

    template_name = "session/settings/cosign.html"
    permission_required = "manage_settings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/mitzeichnung.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        departments = sortiert(
            SessionOrganization.objects.filter(
                tenant=self.session_tenant, organization_type="department", is_active=True
            ),
            "name",
        )
        context.update(
            {
                "rules": SessionCosignatureRule.objects.filter(tenant=self.session_tenant).select_related("department"),
                "departments": departments,
                "paper_type_choices": SessionPaper._meta.get_field("paper_type").choices,
                "session_users": sortiert(
                    SessionUser.objects.filter(tenant=self.session_tenant, is_active=True)
                    .select_related("user")
                    .prefetch_related("departments"),
                    "user__email",
                ),
                # Amts-Zuordnungen ändert die Benutzerverwaltung (DepartmentAssignmentView) – ohne das Recht
                # nur lesend, statt Knöpfe anzubieten, die mit 403 enden
                "can_assign_departments": self.has_permission("manage_users"),
            }
        )
        return context


class CosignRuleManageView(SessionViewMixin, View):
    """Mitzeichnungsregel anlegen oder löschen."""

    permission_required = "manage_settings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        if request.POST.get("action") == "delete":
            ergebnis = ausfuehren(request, befehle.REGEL_LOESCHEN, {"rule": request.POST.get("rule_id", "")})
            if ergebnis.ok:
                messages.success(request, "Mitzeichnungsregel gelöscht.")
            else:
                # Ungültige Kennung wie eine unbekannte Regel
                fremd = "rule" in ergebnis.feldfehler
                messages.error(request, befehle.REGEL_UNBEKANNT if fremd else ergebnis.meldung)
            return self._redirect()

        paper_type = request.POST.get("paper_type", "")
        valid_types = {value for value, _ in SessionPaper._meta.get_field("paper_type").choices}
        try:
            order = max(0, min(999, int(request.POST.get("order", "0"))))
        except (TypeError, ValueError):
            order = 0
        inhalt = {
            "department": request.POST.get("department", "").strip(),
            "paper_type": paper_type if paper_type in valid_types else "",
            "order": order,
            "only_financial": request.POST.get("only_financial") == "1",
        }
        ergebnis = ausfuehren(request, befehle.REGEL_ANLEGEN, inhalt)
        if ergebnis.quittung is None:
            fremd = "department" in ergebnis.feldfehler
            messages.error(request, befehle.AMT_FEHLT if fremd else ergebnis.meldung)
            return self._redirect()
        rule = SessionCosignatureRule.objects.select_related("department").get(pk=ergebnis.quittung.reference)
        messages.success(request, f"Mitzeichnungsregel für {rule.department.name} angelegt.")
        return self._redirect()

    def _redirect(self):
        return redirect("session:settings_cosign", tenant_slug=self.session_tenant.slug)


class DepartmentAssignmentView(SessionViewMixin, View):
    """Benutzer einem Amt zuordnen bzw. Zuordnung entfernen."""

    permission_required = "manage_users"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        entfernen = request.POST.get("action") == "remove"
        inhalt = {
            "session_user": request.POST.get("session_user", ""),
            "department": request.POST.get("department", ""),
        }
        ergebnis = ausfuehren(request, befehle.AMT_ENTFERNEN if entfernen else befehle.AMT_ZUORDNEN, inhalt)
        if ergebnis.quittung is None:
            # Ungültige Kennungen wie fehlende Auswahl
            fremd = bool({"session_user", "department"} & set(ergebnis.feldfehler))
            messages.error(request, befehle.AUSWAHL_FEHLT if fremd else ergebnis.meldung)
            return redirect("session:settings_cosign", tenant_slug=tenant_slug)
        session_user = SessionUser.objects.select_related("user").get(pk=ergebnis.quittung.reference)
        department = SessionOrganization.objects.get(pk=ergebnis.quittung.data["department"])
        messages.success(
            request,
            f"{session_user.user.email} wurde dem Amt „{department.name}“ {'entfernt' if entfernen else 'zugeordnet'}.",
        )
        return redirect("session:settings_cosign", tenant_slug=tenant_slug)
