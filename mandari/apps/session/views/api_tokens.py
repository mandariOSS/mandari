# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einreichungs-Zugänge (API-Tokens) verwalten — Verwaltung stellt Fraktionen
Tokens aus, mit denen Anträge aus dem Work-Portal eingereicht werden (Issue #40).

Anlegen, Erneuern und Zurückziehen sind Befehle (``session.api_token.create``, ``.renew``, ``.revoke``, Issues #1589,
#542). Das Token erzeugt die Seite und gibt es dem Befehl mit; gespeichert wird nur sein Hash, angezeigt wird es genau
einmal. Erneuern behält den Zugang: Einreichungen bleiben ihm zugeordnet, die Fraktion trägt nur das neue Token ein.
"""

from datetime import datetime

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.session.befehle import ausfuehren, einstellungen
from apps.session.models import SessionAPIToken, SessionApplication
from apps.session.permissions import SessionViewMixin
from apps.session.rahmen import neues_design

SESSION_KEY_NEW_TOKEN = "session_api_token_once"


class APITokenListView(SessionViewMixin, TemplateView):
    """Liste aller Tokens; ein frisch erzeugter Token wird genau einmal angezeigt."""

    template_name = "session/settings/api_tokens.html"
    permission_required = "manage_settings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/zugaenge.html"] if neues_design(self.session_tenant) else [self.template_name]
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tokens = list(
            SessionAPIToken.objects.filter(tenant=self.session_tenant)
            .select_related("created_by__user")
            .prefetch_related("tenant__work_connections__organization")
        )
        connections = {
            c.token_hash: c for c in self.session_tenant.work_connections.select_related("organization").all()
        }
        for token in tokens:
            token.connection = connections.get(token.token)
            # Eingänge mit diesem Zugang (bleiben nach dem Erneuern) und die der verbundenen Fraktion
            herkunft = Q(submitted_via_token=token)
            if token.connection:
                herkunft |= Q(submitting_organization=token.connection.organization)
            token.application_count = SessionApplication.objects.filter(herkunft, tenant=self.session_tenant).count()
        context["tokens"] = tokens
        context["new_token"] = self.request.session.pop(SESSION_KEY_NEW_TOKEN, None)
        context["now"] = timezone.now()
        return context


class APITokenCreateView(SessionViewMixin, View):
    permission_required = "manage_settings"

    def post(self, request, *args, **kwargs):
        name = (request.POST.get("name") or "").strip()
        inhalt: dict = {
            "name": name,
            "description": (request.POST.get("description") or "").strip(),
            "can_read_meetings": request.POST.get("can_read_meetings") == "on",
            "can_read_papers": request.POST.get("can_read_papers") == "on",
        }
        raw_expiry = (request.POST.get("expires_at") or "").strip()
        if raw_expiry:
            try:
                inhalt["expires_on"] = datetime.strptime(raw_expiry, "%Y-%m-%d").date().isoformat()
            except ValueError:
                messages.error(request, "Das Ablaufdatum ist ungültig.")
                return redirect("session:settings_api_tokens", tenant_slug=self.session_tenant.slug)
        # Das Token entsteht hier und geht nur im Inhalt mit: Quittungen bleiben gespeichert, Geheimnisse nicht
        raw = SessionAPIToken.generate_token()
        ergebnis = ausfuehren(request, einstellungen.ZUGANG_ANLEGEN, {**inhalt, "token": raw})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("session:settings_api_tokens", tenant_slug=self.session_tenant.slug)
        request.session[SESSION_KEY_NEW_TOKEN] = {"name": name, "token": raw}
        messages.success(request, f"Einreichungs-Zugang „{name}“ erstellt. Der Token wird nur jetzt angezeigt.")
        return redirect("session:settings_api_tokens", tenant_slug=self.session_tenant.slug)


class APITokenRenewView(SessionViewMixin, View):
    """Neues Token für denselben Zugang; das bisherige gilt sofort nicht mehr (Issue #542)."""

    permission_required = "manage_settings"

    def post(self, request, *args, **kwargs):
        token = get_object_or_404(SessionAPIToken, id=kwargs["token_id"], tenant=self.session_tenant)
        raw = SessionAPIToken.generate_token()
        ergebnis = ausfuehren(request, einstellungen.ZUGANG_ERNEUERN, {"api_token": str(token.pk), "token": raw})
        if ergebnis.ok:
            request.session[SESSION_KEY_NEW_TOKEN] = {"name": token.name, "token": raw}
            messages.success(
                request,
                f"Zugang „{token.name}“ erneuert. Der bisherige Token gilt nicht mehr; der neue wird nur jetzt angezeigt.",
            )
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(reverse("session:settings_api_tokens", kwargs={"tenant_slug": self.session_tenant.slug}))


class APITokenRevokeView(SessionViewMixin, View):
    permission_required = "manage_settings"

    def post(self, request, *args, **kwargs):
        token = get_object_or_404(SessionAPIToken, id=kwargs["token_id"], tenant=self.session_tenant)
        ergebnis = ausfuehren(request, einstellungen.ZUGANG_ZURUECKZIEHEN, {"api_token": str(token.pk)})
        if ergebnis.ok:
            messages.success(
                request, f"Zugang „{token.name}“ wurde zurückgezogen. Einreichungen damit sind nicht mehr möglich."
            )
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(reverse("session:settings_api_tokens", kwargs={"tenant_slug": self.session_tenant.slug}))
