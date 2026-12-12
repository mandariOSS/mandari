# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Körperschaften im Mandanten (Issue #756): Verwaltung und Filter.

- **Einstellungen → Körperschaften:** anlegen, bearbeiten, Standard festlegen (Recht „Einstellungen verwalten“).
  Die Kachel erscheint erst, wenn der Mandant mehr als eine Körperschaft führt (auch inaktive); die zweite legt der
  Betrieb an (Admin), wenn die Verwaltung mehrere Körperschaften führt. Jede Änderung ist ein Befehl
  (``apps/session/befehle/koerperschaften.py``, ``session.body.*``) und steht über die Signale im Prüfprotokoll.
- **Filter „Körperschaft“** für Listen, Kalender und Arbeitsvorrat (``BodyFilterMixin``): Standard ist die
  Gesamtansicht über alle Körperschaften; Mandanten mit einer Körperschaft sehen keinen Filter.
"""

from __future__ import annotations

from functools import cached_property
from typing import Any, cast

from django.contrib import messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import CreateView, TemplateView, UpdateView

from ..befehle import ausfuehren
from ..befehle import koerperschaften as befehle
from ..befehle.koerperschaften import SessionBodyForm
from ..models import SessionBody, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import body_service

# =============================================================================
# Filter in Listen
# =============================================================================


class BodyFilterMixin:
    """Filter „Körperschaft“ (``?body=<kurzkennung>``); ohne Angabe alle Körperschaften."""

    request: HttpRequest
    session_tenant: Any

    @cached_property
    def body_choice(self) -> body_service.BodyChoice:
        return body_service.choice(self.session_tenant, self.request.GET.get("body", ""))

    def filter_body(self, queryset: QuerySet[Any], prefix: str = "") -> QuerySet[Any]:
        """Nur Objekte der gewählten Körperschaft; ohne Auswahl unverändert."""
        return queryset.filter(self.body_choice.q(prefix)) if self.body_choice.selected else queryset

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)  # type: ignore[misc]
        context["body_choice"] = self.body_choice
        return context


# =============================================================================
# Einstellungen → Körperschaften
# =============================================================================


class BodyListView(SessionViewMixin, TemplateView):
    template_name = "session/settings/bodies.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/koerperschaften.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        tenant = cast(SessionTenant, self.session_tenant)
        context["bodies"] = body_service.rangfolge(
            body_service.bodies(tenant, include_inactive=True).select_related("parent")
        )
        return context


def _form_kwargs(view: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    kwargs["tenant"] = view.session_tenant
    return kwargs


def _bodies_url(view: Any) -> str:
    return reverse("session:settings_bodies", kwargs={"tenant_slug": view.session_tenant.slug})


class BodyCreateView(SessionViewMixin, CreateView):  # type: ignore[type-arg]
    model = SessionBody
    form_class = SessionBodyForm
    template_name = "session/settings/body_form.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/koerperschaft.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_form_kwargs(self) -> dict[str, Any]:
        return _form_kwargs(self, super().get_form_kwargs())

    def get_success_url(self) -> str:
        return _bodies_url(self)

    def form_valid(self, form: Any) -> HttpResponse:
        # Körperschaft und Vorlage gemeinsam im Befehl: Bricht die Vorlage ab, bleibt keine Körperschaft mit einem
        # Teil der Gremien zurück
        ergebnis = ausfuehren(self.request, befehle.ANLEGEN, befehle.inhalt_aus_formular(form))
        if ergebnis.quittung is None:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionBody.objects.get(pk=ergebnis.quittung.reference)
        messages.success(self.request, f"Körperschaft „{self.object.name}“ wurde angelegt.")
        for schritt in ergebnis.quittung.data.get("hinweise", []):
            messages.info(self.request, schritt)
        return redirect(self.get_success_url())


class BodyUpdateView(SessionViewMixin, UpdateView):  # type: ignore[type-arg]
    model = SessionBody
    form_class = SessionBodyForm
    template_name = "session/settings/body_form.html"
    permission_required = "manage_settings"
    pk_url_kwarg = "body_id"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/koerperschaft.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    def get_queryset(self) -> QuerySet[SessionBody]:
        return SessionBody.objects.filter(tenant=self.session_tenant)

    def get_form_kwargs(self) -> dict[str, Any]:
        return _form_kwargs(self, super().get_form_kwargs())

    def get_success_url(self) -> str:
        return _bodies_url(self)

    def form_valid(self, form: Any) -> HttpResponse:
        inhalt = {"body": str(self.object.pk), **befehle.inhalt_aus_formular(form)}
        ergebnis = ausfuehren(self.request, befehle.AENDERN, inhalt)
        if not ergebnis.ok:
            self.object.refresh_from_db()
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object.refresh_from_db()
        messages.success(self.request, f"Körperschaft „{self.object.name}“ wurde gespeichert.")
        return redirect(self.get_success_url())


class BodyDefaultView(SessionViewMixin, View):
    """Standardkörperschaft festlegen (POST)."""

    http_method_names = ["post"]
    permission_required = "manage_settings"

    def post(self, request: HttpRequest, tenant_slug: str, body_id: Any) -> HttpResponse:
        body = get_object_or_404(SessionBody, pk=body_id, tenant=self.session_tenant)
        ergebnis = ausfuehren(request, befehle.STANDARD, {"body": str(body.pk)})
        if ergebnis.ok:
            messages.success(request, f"„{body.name}“ ist jetzt die Standardkörperschaft.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_bodies", tenant_slug=tenant_slug)
