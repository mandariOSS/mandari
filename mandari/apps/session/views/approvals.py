# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen → Vier-Augen-Prinzip und Vertretungen (Issue #222).

- Vier-Augen-Prinzip je Vorgangsart schalten (``manage_settings``)
- Vertretungen eintragen und aufheben, Übersicht aktiver, geplanter und beendeter
  Vertretungen (``manage_users``)

Die Regeln selbst liegen in ``services/four_eyes_service.py`` und
``services/delegation_service.py``; jede Änderung ist ein Befehl (``apps/session/befehle/freigaben.py``,
Issue #1589) und steht im Audit-Log.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren
from ..befehle import freigaben as befehle
from ..models import SessionDelegation, SessionTenant, SessionUser
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import delegation_service, four_eyes_service


class FourEyesSettingsView(SessionViewMixin, TemplateView):
    """Vier-Augen-Prinzip je Vorgangsart anzeigen und speichern."""

    template_name = "session/settings/four_eyes.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/vier_augen.html"] if neues_design(self.session_tenant) else [self.template_name]
        )

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        context["processes"] = [
            {
                "key": key,
                "label": label,
                "field": four_eyes_service.TENANT_FIELDS[key],
                "value": getattr(self.tenant, four_eyes_service.TENANT_FIELDS[key]),
                "self_definition": four_eyes_service.SELF_DEFINITION[key],
            }
            for key, label in four_eyes_service.PROCESSES.items()
        ]
        context["paper_choices"] = SessionTenant.FOUR_EYES_PAPER_CHOICES
        context["can_manage_users"] = "manage_users" in context["permission_checker"].permissions
        # Genehmigungsweg der Niederschrift (Issue #318)
        context["protocol_approval_choices"] = SessionTenant.PROTOCOL_APPROVAL_CHOICES
        context["protocol_approval_mode"] = (
            self.tenant.protocol_approval_mode or SessionTenant.PROTOCOL_APPROVAL_FOLLOW_UP
        )
        return context

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        mode = request.POST.get("four_eyes_papers", "")
        inhalt: dict[str, Any] = {
            # Unbekannter Wert: Vorlagen bleiben, wie sie sind
            "four_eyes_papers": mode
            if mode in dict(SessionTenant.FOUR_EYES_PAPER_CHOICES)
            else self.tenant.four_eyes_papers,
            "four_eyes_protocols": request.POST.get("four_eyes_protocols") == "on",
            "four_eyes_allowances": request.POST.get("four_eyes_allowances") == "on",
            "four_eyes_forwardings": request.POST.get("four_eyes_forwardings") == "on",
        }
        ergebnis = ausfuehren(request, befehle.VIER_AUGEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:settings_four_eyes", tenant_slug=tenant_slug)
        messages.success(request, "Einstellungen zum Vier-Augen-Prinzip gespeichert.")
        if "four_eyes_allowances" in ergebnis.quittung.data["geaendert"] and not inhalt["four_eyes_allowances"]:
            messages.warning(
                request,
                "Sitzungsgeld und Pauschalen darf jetzt auch genehmigen, wer den Lauf erzeugt hat. "
                "Für Auszahlungen empfehlen wir das Vier-Augen-Prinzip.",
            )
        return redirect("session:settings_four_eyes", tenant_slug=tenant_slug)


class ProtocolApprovalSettingsView(SessionViewMixin, View):
    """
    Genehmigungsweg der Niederschrift je Mandant (Issue #318): Genehmigung in der Folgesitzung
    (Standard) oder direkte Veröffentlichung ohne Genehmigungsschritt.
    """

    permission_required = "manage_settings"
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        inhalt = {"protocol_approval_mode": request.POST.get("protocol_approval_mode", "")}
        ergebnis = ausfuehren(request, befehle.GENEHMIGUNGSWEG, inhalt)
        if ergebnis.ok:
            messages.success(request, "Genehmigungsweg der Niederschrift gespeichert.")
        else:
            unbekannt = "protocol_approval_mode" in ergebnis.feldfehler
            messages.error(request, befehle.GENEHMIGUNGSWEG_UNBEKANNT if unbekannt else ergebnis.meldung)
        return redirect("session:settings_four_eyes", tenant_slug=tenant_slug)


class DelegationListView(SessionViewMixin, TemplateView):
    """Übersicht aktiver, geplanter und zuletzt beendeter Vertretungen mit Formular."""

    template_name = "session/settings/delegations.html"
    permission_required = "manage_users"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/vertretungen.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        context["overview"] = delegation_service.overview(cast(SessionTenant, self.session_tenant))
        context["tenant_users"] = sortiert(
            SessionUser.objects.filter(tenant=self.session_tenant, is_active=True).select_related("user"), "user__email"
        )
        context["scopes"] = list(delegation_service.SCOPES.items())
        return context


class DelegationCreateView(SessionViewMixin, View):
    """Vertretung eintragen."""

    http_method_names = ["post"]
    permission_required = "manage_users"

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        target = redirect("session:settings_delegations", tenant_slug=tenant_slug)
        inhalt = {
            "principal": request.POST.get("principal", ""),
            "deputy": request.POST.get("deputy", ""),
            "start_date": (request.POST.get("start_date") or "").strip(),
            "end_date": (request.POST.get("end_date") or "").strip(),
            "scopes": [scope for scope in request.POST.getlist("scopes") if scope in delegation_service.SCOPES],
        }
        ergebnis = ausfuehren(request, befehle.VERTRETUNG_EINTRAGEN, inhalt)
        if ergebnis.quittung is None:
            felder = set(ergebnis.feldfehler)
            if felder & {"principal", "deputy"}:
                messages.error(request, befehle.PERSONEN_FEHLEN)
            elif felder & {"start_date", "end_date"}:
                messages.error(request, befehle.ZEITRAUM_FEHLT)
            else:
                messages.error(request, ergebnis.meldung)
            return target
        delegation = SessionDelegation.objects.select_related("principal__user", "deputy__user").get(
            pk=ergebnis.quittung.reference
        )
        messages.success(request, f"Vertretung eingetragen: {befehle.beschreibung(delegation)}.")
        # Keine Kettenvertretung: Ist die Vertretung selbst abwesend, bleibt die Person dann unvertreten
        deputy, principal = delegation.deputy, delegation.principal
        absences = delegation_service.overlapping_absences(deputy, delegation.start_date, delegation.end_date)
        if absences:
            first = absences[0]
            messages.warning(
                request,
                f"Hinweis: {deputy.user.email} ist vom {first.start_date:%d.%m.%Y} bis {first.end_date:%d.%m.%Y} "
                "selbst vertreten. Vertretungen werden nicht weitergereicht – in dieser Zeit bleibt "
                f"{principal.user.email} unvertreten.",
            )
        return target


class DelegationRevokeView(SessionViewMixin, View):
    """Vertretung aufheben (bleibt als Nachweis in der Übersicht)."""

    http_method_names = ["post"]
    permission_required = "manage_users"

    def post(self, request: HttpRequest, tenant_slug: str, delegation_id: Any) -> HttpResponse:
        delegation = get_object_or_404(
            SessionDelegation.objects.select_related("principal__user", "deputy__user"),
            pk=delegation_id,
            tenant=self.session_tenant,
        )
        ergebnis = ausfuehren(request, befehle.VERTRETUNG_AUFHEBEN, {"delegation": str(delegation.pk)})
        if ergebnis.ok:
            messages.success(request, f"Vertretung aufgehoben: {befehle.beschreibung(delegation)}.")
        elif ergebnis.problem is not None and ergebnis.problem.kind == "schon-aufgehoben":
            messages.info(request, ergebnis.meldung)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_delegations", tenant_slug=tenant_slug)
