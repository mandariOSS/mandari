# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandatskonten (Issue #1899): Übersicht mit Sammeleinladung in den Einstellungen, Annahme der Einladung durch die
Person und die Einrichtungshilfe zum Ausdrucken.

Geschrieben wird nur über die Befehle ``session.mandate_account.*``; Regeln in ``services/mandatskonten.py``.
"""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from apps.accounts import known_device
from apps.accounts.anmeldeschritt import REAUTH_PARAM
from apps.accounts.two_factor_policy import POLICY_CACHE_SESSION_KEY
from apps.common.params import uuid_param
from hub.commands import ausfuehren as befehl_ausfuehren

from ..befehle import BEREICH, ausfuehren
from ..befehle import mandatskonten as befehle
from ..models import SessionPerson, SessionTenant
from ..permissions import SessionViewMixin
from ..services import mandatskonten
from .konto_einladung import KONTO_VORHANDEN, konto_anlegen, konto_vorhanden
from .nexturl import safe_next_url


class MandateAccountsView(SessionViewMixin, TemplateView):
    """Mandatstragende mit dem Stand ihres Kontos; POST lädt die angekreuzten ein (auch erneut)."""

    template_name = "session/neu/einstellungen/mandatskonten.html"
    permission_required = "manage_users"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        context["konten"] = mandatskonten.uebersicht(cast(SessionTenant, self.session_tenant))
        context["darf_einladen"] = befehle.darf_einladen(self.session_permissions)
        context["ohne_noe"] = befehle.OHNE_NOE
        context["gueltig_tage"] = mandatskonten.GUELTIG_TAGE
        return context

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        ziel = safe_next_url(request, tenant_slug) or reverse(
            "session:settings_mandate_accounts", kwargs={"tenant_slug": tenant_slug}
        )
        personen = {uuid_param(roh) for roh in request.POST.getlist("persons")}
        if not personen or None in personen:
            messages.error(request, "Bitte mindestens eine Person auswählen.")
            return redirect(ziel)
        ergebnis = ausfuehren(request, befehle.EINLADEN, {"persons": sorted(str(person) for person in personen)})
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect(ziel)
        self._melden(request, ergebnis.quittung.data)
        return redirect(ziel)

    def _melden(self, request: HttpRequest, daten: Any) -> None:
        """Was die Quittung an Kennungen nennt, mit den Namen aus dem eigenen Mandanten."""
        gescheitert = set(daten.get("not_sent", ()))
        uebergangen = {eintrag["person"]: eintrag["reason"] for eintrag in daten.get("skipped", ())}
        namen = {
            str(person.pk): person.display_name
            for person in SessionPerson.objects.filter(tenant=self.session_tenant, pk__in=[*gescheitert, *uebergangen])
        }
        versendet = len(daten.get("invited", ())) - len(gescheitert)
        if versendet:
            messages.success(
                request,
                "Die Einladung ist versendet." if versendet == 1 else f"{versendet} Einladungen sind versendet.",
            )
        if gescheitert:
            messages.error(
                request,
                "Nicht zugestellt, bitte erneut senden: " + ", ".join(sorted(namen[k] for k in gescheitert)) + ".",
            )
        for kennung, grund in uebergangen.items():
            messages.warning(request, f"{namen[kennung]} ist nicht eingeladen. {mandatskonten.HINDERNISSE[grund]}")


class MandateAccountActionView(SessionViewMixin, View):
    """Einladung einer Person zurückziehen oder ihr verknüpftes Konto lösen (``befehl`` und ``erfolg`` je Route)."""

    permission_required = "manage_users"
    http_method_names = ["post"]
    befehl = ""
    erfolg = ""

    def post(self, request: HttpRequest, tenant_slug: str, person_id: Any) -> HttpResponse:
        ergebnis = ausfuehren(request, self.befehl, {"person": str(person_id)})
        if ergebnis.ok:
            messages.success(request, self.erfolg)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(
            safe_next_url(request, tenant_slug)
            or reverse("session:settings_mandate_accounts", kwargs={"tenant_slug": tenant_slug})
        )


class MandateHelpView(TemplateView):
    """Anleitung für Eingeladene: Konto anlegen und zweiten Faktor einrichten, auch zum Ausdrucken (ohne Anmeldung)."""

    template_name = "session/public/mandatskonto_hilfe.html"


def _darstellung(level: int) -> str:
    """Variante des Hinweises zur Art der Meldung („Zweiter Faktor eingerichtet“ ist kein Fehler)."""
    if level >= messages.ERROR:
        return "error"
    if level >= messages.WARNING:
        return "warning"
    return "success" if level == messages.SUCCESS else "info"


@method_decorator(never_cache, name="dispatch")
class MandateAcceptView(View):
    """
    Einladung zum Mandatskonto annehmen (Adresse mit Token, ohne Mandant).

    Drei Schritte auf einer Seite: anmelden oder Konto anlegen, zweiten Faktor einrichten, verknüpfen. Die Seite zeigt
    immer den nächsten offenen; das Einrichten läuft auf der Seite der Anmeldung und kommt hierher zurück. Verknüpft
    wird erst mit dem Knopf im letzten Schritt: Link-Prüfer in Mailprogrammen lösen so nichts aus.
    """

    template_name = "session/public/mandatskonto.html"

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        einladung = mandatskonten.einladung_zum_token(token)
        if einladung is None:
            fertig = mandatskonten.angenommen_von(token, request.user)
            if fertig is not None:
                return self._seite(request, "fertig", fertig)
            return self._ungueltig(request)
        return self._seite(request, self._schritt(request, einladung), einladung)

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        einladung = mandatskonten.einladung_zum_token(token)
        if einladung is None:
            return self._ungueltig(request)
        hierher = redirect("session:mandate_accept", token=token)
        if not request.user.is_authenticated:
            if konto_vorhanden(einladung.email):
                messages.info(request, KONTO_VORHANDEN)
                return hierher
            meldungen = konto_anlegen(request, einladung.email)
            if meldungen:
                return self._seite(request, "konto", einladung, meldungen=meldungen, status=422)
            # Diesen Browser kennt das Konto damit (Mail bei neuem Gerät, Issue #1885)
            known_device.remember(request, hierher, einladung.email)
            return hierher
        ergebnis = befehl_ausfuehren(
            request, befehle.ANNEHMEN, {"token": token}, mandant=f"{BEREICH}:{einladung.tenant_id}"
        )
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                return self._ungueltig(request)
            return self._seite(
                request, self._schritt(request, einladung), einladung, meldungen=[ergebnis.meldung], status=409
            )
        # Die Pflicht zum zweiten Faktor gilt ab jetzt: nicht erst, wenn der Zwischenspeicher abläuft
        request.session.pop(POLICY_CACHE_SESSION_KEY, None)
        return hierher

    @staticmethod
    def _schritt(request: HttpRequest, einladung: Any) -> str:
        """Nächster offener Schritt: ``anmelden``, ``konto``, ``anderes_konto``, ``zweiter_faktor``, ``verknuepfen``."""
        user = request.user
        if not user.is_authenticated:
            return "anmelden" if konto_vorhanden(einladung.email) else "konto"
        if user.email.strip().casefold() != einladung.email:
            return "anderes_konto"
        return "zweiter_faktor" if mandatskonten.zweiter_faktor_fehlt(user, einladung.tenant) else "verknuepfen"

    def _seite(
        self,
        request: HttpRequest,
        schritt: str,
        einladung: Any,
        *,
        meldungen: list[str] | None = None,
        status: int = 200,
    ) -> HttpResponse:
        ziel = {"next": request.path}
        # Mit einem anderen Konto angemeldet: Die Anmeldeseite soll trotzdem erscheinen
        anmelden = {REAUTH_PARAM: "1", **ziel} if schritt == "anderes_konto" else ziel
        return render(
            request,
            self.template_name,
            {
                "schritt": schritt,
                "nummer": {"zweiter_faktor": 2, "verknuepfen": 3, "fertig": 4}.get(schritt, 1),
                "einladung": einladung,
                "person": einladung.person,
                "tenant": einladung.tenant,
                "meldungen": meldungen or [],
                "hinweise": [(_darstellung(m.level), str(m)) for m in messages.get_messages(request)],
                "vorname": request.POST.get("first_name", einladung.person.given_name),
                "nachname": request.POST.get("last_name", einladung.person.family_name),
                "anmelden_url": f"{reverse('accounts:login')}?{urlencode(anmelden)}",
                "faktor_url": f"{reverse('accounts:two_factor_enroll')}?{urlencode(ziel)}",
            },
            status=status,
        )

    def _ungueltig(self, request: HttpRequest) -> HttpResponse:
        return render(request, self.template_name, {"schritt": "ungueltig"}, status=404)
