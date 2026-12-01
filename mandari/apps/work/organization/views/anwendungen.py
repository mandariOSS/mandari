# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Mitglieder und Rechte › Anwendungen: eigene Anwendungen der Organisation (Issue #1591).

Die Organisation registriert Anwendungen, die sich über mandari anmelden und im Namen ihrer Mitglieder zugreifen,
etwa eine eigene App der Fraktion. Regeln, Protokoll und Formular kommen aus der Plattform
(``apps.accounts.oidc.registration``); Work nennt nur den Bereich (``work-organisation:<Kennung>``) und prüft das Recht
„Organisation bearbeiten“. Ohne eingeschalteten Anbieter gibt es die Seite nicht (404, nach der
Prüfung des Rechts).

Jede Änderung ist ein Befehl (``apps/work/befehle/schnittstelle.py``, Issue #1590). Das Client-Secret erzeugt die View
und nennt es im Befehl; es steht danach nur in dieser einen Antwort, wie bisher.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.forms.utils import ErrorDict
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from apps.accounts.oidc import provider_enabled, registration
from apps.accounts.oidc import registration_views as oidc
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, formulare, schnittstelle
from hub.commands.problems import RULE_KIND

from .. import anwendungen

#: Aktion des Formulars -> Befehl und Meldung bei Erfolg (``{name}``: Name der Anwendung)
_SCHALTER = {
    oidc.ACTION_LOCK: (schnittstelle.ANWENDUNG_SPERREN, "„{name}“ ist gesperrt; alle ihre Zugänge sind widerrufen."),
    oidc.ACTION_UNLOCK: (
        schnittstelle.ANWENDUNG_ENTSPERREN,
        "„{name}“ ist wieder eingeschaltet. Personen stimmen erneut zu.",
    ),
    oidc.ACTION_DELETE: (schnittstelle.ANWENDUNG_LOESCHEN, "„{name}“ ist gelöscht; alle ihre Zugänge sind widerrufen."),
}


class OrganizationApplicationsView(WorkViewMixin, oidc.OwnedApplicationsMixin, TemplateView):
    """Anwendungen der Organisation anzeigen, registrieren, sperren und löschen."""

    template_name = "work/organization/anwendungen.html"
    permission_required = "organization.edit"

    def oidc_owner(self) -> str:
        organization: Any = self.organization
        return anwendungen.owner(organization.pk)

    def oidc_page_url(self) -> str:
        organization: Any = self.organization
        return reverse("work:organization_applications", kwargs={"org_slug": organization.slug})

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        overrides = {key: kwargs.pop(key) for key in ("form", "neu") if key in kwargs}
        parent: Any = super()
        context: dict[str, Any] = parent.get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "anwendungen"
        context |= self.oidc_context(**overrides)
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        # Ohne eingeschalteten Anbieter 404 wie die Seite (nach der Prüfung des Rechts)
        if not provider_enabled():
            raise Http404
        aktion = request.POST.get("aktion", "")
        if aktion == oidc.ACTION_CREATE:
            return self._anlegen(request)
        if aktion == oidc.ACTION_SECRET:
            return self._neues_secret(request)
        if aktion in _SCHALTER:
            name, erfolg = _SCHALTER[aktion]
            anwendung = registration.get_owned(self.oidc_owner(), request.POST.get("anwendung", ""))
            if anwendung is None:
                messages.error(request, schnittstelle.ANWENDUNG_UNBEKANNT)
                return redirect(self.oidc_page_url())
            ergebnis = ausfuehren(request, name, {"application": anwendung.pk})
            if ergebnis.ok:
                messages.success(request, erfolg.format(name=anwendung.name))
            else:
                messages.error(request, ergebnis.meldung)
            return redirect(self.oidc_page_url())
        messages.error(request, "Unbekannte Aktion.")
        return redirect(self.oidc_page_url())

    def _anlegen(self, request: HttpRequest) -> HttpResponse:
        """Anwendung registrieren; bei Fehlern das Formular mit den Fehlern, sonst das neue Secret genau einmal."""
        form = oidc.RegistrationForm(request.POST, owner=self.oidc_owner())
        vertraulich = request.POST.get("art", oidc.CONFIDENTIAL) != oidc.PUBLIC
        secret = registration.new_client_secret() if vertraulich else ""
        inhalt: dict[str, Any] = {
            "name": request.POST.get("name", ""),
            "confidential": vertraulich,
            "redirect_uris": [
                zeile.strip() for zeile in request.POST.get("redirect_uris", "").split() if zeile.strip()
            ],
            "scopes": request.POST.getlist("scopes"),
        }
        if vertraulich:
            inhalt["client_secret"] = secret
        ergebnis = ausfuehren(request, schnittstelle.ANWENDUNG_ANLEGEN, inhalt)
        if not ergebnis.ok:
            formulare.ins_formular(form, ergebnis, {"confidential": "art"})
            problem = ergebnis.problem
            if problem is not None and problem.kind == RULE_KIND and problem.errors:
                # Regeln der Plattform wie bisher je Satz über dem Formular
                cast(Any, form)._errors = ErrorDict()
                for fehler in problem.errors:
                    form.add_error(None, str(fehler.get("detail", "")))
            return self.render_to_response(self.get_context_data(form=form))
        return self._mit_secret(ergebnis, secret)

    def _neues_secret(self, request: HttpRequest) -> HttpResponse:
        anwendung = registration.get_owned(self.oidc_owner(), request.POST.get("anwendung", ""))
        if anwendung is None:
            messages.error(request, schnittstelle.KEIN_SECRET)
            return redirect(self.oidc_page_url())
        secret = registration.new_client_secret()
        ergebnis = ausfuehren(
            request, schnittstelle.ANWENDUNG_SECRET, {"application": anwendung.pk, "client_secret": secret}
        )
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect(self.oidc_page_url())
        return self._mit_secret(ergebnis, secret)

    def _mit_secret(self, ergebnis: Any, secret: str) -> HttpResponse:
        """Seite mit der eben angelegten bzw. erneuerten Anwendung und ihrem Secret (nur in dieser Antwort)."""
        anwendung = registration.get_owned(self.oidc_owner(), ergebnis.quittung.reference)
        if anwendung is None:  # pragma: no cover – gleichzeitig gelöscht
            return redirect(self.oidc_page_url())
        neu = registration.Registration(application=anwendung, secret=secret)
        return self.render_to_response(self.get_context_data(neu=neu))
