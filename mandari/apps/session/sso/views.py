# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ansichten des Anmeldedienstes (Issue #95).

- ``AnmeldenView`` (``/session/<mandant>/anmelden/``): Start der Anmeldung beim Anmeldedienst; ohne eingeschalteten
  Dienst weiter zur Anmeldung von mandari. Ziel nach der Anmeldung nur innerhalb des Mandanten (``weiter``).
- ``OidcRueckwegView``: Rückleitung des Code-Ablaufs (``…/anmeldedienst/rueckweg/``).
- ``SamlAcsView``: Assertion Consumer Service (``…/anmeldedienst/saml/acs/``, POST von der Seite des
  Identitätsdienstes, daher ohne CSRF-Token; gebunden über ``saml.COOKIE``).
- ``SamlMetadatenView``: Metadaten des Service Providers für die Einrichtung beim Identitätsdienst.

Die Einstellungsseite steht in ``apps/session/views/anmeldedienst.py``.

Gescheiterte Anmeldungen zeigen eine feste Meldung und stehen mit kurzem Grund im Prüfprotokoll des Mandanten.
"""

from __future__ import annotations

import time
from typing import Any, cast
from urllib.parse import urlencode

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.two_factor_policy import POLICY_CACHE_SESSION_KEY

from ..models import SessionAnmeldedienst, SessionTenant
from . import ANMELDUNG, AUSSTEHEND, VORGANG, VORGANG_DAUER, Angaben, AnmeldeError, einstellungen, konten

FEHLERSEITE = "session/sso/fehler.html"
#: Einträge für gescheiterte Anmeldungen im Prüfprotokoll je Mandant und Minute
FEHLVERSUCHE_JE_MINUTE = 30
NICHT_EINGESCHALTET = "Die Anmeldung über den Anmeldedienst ist für diesen Mandanten nicht eingeschaltet."
ABGELAUFEN = "Die Anmeldung hat zu lange gedauert oder wurde in einem anderen Browser begonnen. Bitte erneut."


def _basis() -> str:
    return str(getattr(settings, "SITE_URL", "") or "").rstrip("/")


def adressen(tenant: SessionTenant) -> dict[str, str]:
    """Adressen, die der Identitätsdienst kennen muss (absolut, aus ``SITE_URL``)."""
    basis = _basis()
    return {
        "redirect_uri": basis + reverse("session:sso_oidc_rueckweg", kwargs={"tenant_slug": tenant.slug}),
        "entity_id": basis + reverse("session:sso_saml_metadaten", kwargs={"tenant_slug": tenant.slug}),
        "acs_url": basis + reverse("session:sso_saml_acs", kwargs={"tenant_slug": tenant.slug}),
        "anmelden": basis + reverse("session:sso_anmelden", kwargs={"tenant_slug": tenant.slug}),
    }


def _mandant(tenant_slug: str) -> SessionTenant:
    return get_object_or_404(SessionTenant, slug=tenant_slug, is_active=True)


def _weiter(request: HttpRequest, tenant: SessionTenant, roh: str) -> str:
    """Ziel nach der Anmeldung: nur ein Pfad innerhalb des Mandanten, sonst seine Startseite."""
    start = reverse("session:dashboard", kwargs={"tenant_slug": tenant.slug})
    praefix = f"/session/{tenant.slug}/"
    ziel = str(roh or "")
    if ziel.startswith(praefix) and "//" not in ziel and "\\" not in ziel and len(ziel) <= 500:
        return ziel
    return start


def _fehler(
    request: HttpRequest,
    tenant: SessionTenant,
    dienst: SessionAnmeldedienst | None,
    fehler: Any,
    *,
    protokollieren: bool = True,
) -> HttpResponse:
    """
    Feste Meldung für die Person; ins Prüfprotokoll nur Fehlversuche zu einer begonnenen Anmeldung (sonst könnte jeder
    das Protokoll mit Aufrufen ohne Vorgang füllen).
    """
    from django.core.cache import cache

    from .. import audit

    # Höchstens ``FEHLVERSUCHE_JE_MINUTE`` Einträge je Mandant und Minute: Einen Vorgang beginnen kann jeder
    zaehler = f"sso:fehlversuche:{tenant.pk}:{int(time.time() // 60)}"
    if protokollieren and not cache.add(zaehler, 1, 120):
        try:
            protokollieren = int(cache.incr(zaehler)) <= FEHLVERSUCHE_JE_MINUTE
        except ValueError:
            protokollieren = True
    if dienst is not None and protokollieren:
        audit.log_event(
            "login_failed",
            dienst,
            tenant=tenant,
            user=None,
            request=request,
            changes={"grund": f"Anmeldedienst: {fehler.protokoll}"[:200]},
            actor_from_request=False,
        )
    kontext = {"tenant": tenant, "meldung": fehler.meldung, "dienst": dienst}
    return render(request, FEHLERSEITE, kontext, status=403)


@method_decorator(never_cache, name="dispatch")
class AnmeldenView(View):
    """Anmeldung beim Anmeldedienst beginnen (OIDC: Vorgang in der Sitzung, SAML: im Cache mit Cookie)."""

    def get(self, request: HttpRequest, tenant_slug: str) -> HttpResponseBase:
        tenant = _mandant(tenant_slug)
        weiter = _weiter(request, tenant, str(request.GET.get("next", "")))
        dienst = einstellungen.aktiv(tenant)
        if dienst is None:
            return redirect(f"{reverse('accounts:login')}?{urlencode({'next': weiter})}")
        orte = adressen(tenant)
        try:
            if dienst.protocol == SessionAnmeldedienst.SAML:
                from . import saml

                return saml.anmelden(
                    request,
                    dienst,
                    entity_id=orte["entity_id"],
                    acs_url=orte["acs_url"],
                    weiter=weiter,
                    pfad=f"/session/{tenant.slug}/anmeldedienst/",
                )
            from . import oidc

            vorgang: dict[str, Any] = {"mandant": str(tenant.pk), "weiter": weiter, "zeit": int(time.time())}
            ziel = oidc.anmeldeadresse(dienst, vorgang, orte["redirect_uri"])
            request.session[VORGANG] = vorgang
            return HttpResponseRedirect(ziel)
        except AnmeldeError as fehler:
            return _fehler(request, tenant, dienst, fehler)


@method_decorator(never_cache, name="dispatch")
class OidcRueckwegView(View):
    def get(self, request: HttpRequest, tenant_slug: str) -> HttpResponseBase:
        from . import oidc

        tenant = _mandant(tenant_slug)
        dienst = einstellungen.aktiv(tenant)
        if dienst is None or dienst.protocol != SessionAnmeldedienst.OIDC:
            return _fehler(request, tenant, dienst, AnmeldeError(NICHT_EINGESCHALTET))
        # Ein Vorgang gilt genau einmal
        vorgang = request.session.pop(VORGANG, None)
        if (
            not isinstance(vorgang, dict)
            or vorgang.get("mandant") != str(tenant.pk)
            or int(time.time()) - int(vorgang.get("zeit", 0)) > VORGANG_DAUER
        ):
            return _fehler(request, tenant, dienst, AnmeldeError(ABGELAUFEN), protokollieren=False)
        try:
            angaben = oidc.rueckweg(dienst, vorgang, request.GET, adressen(tenant)["redirect_uri"])
            return _abschliessen(request, tenant, dienst, angaben, str(vorgang.get("weiter", "")))
        except AnmeldeError as fehler:
            return _fehler(request, tenant, dienst, fehler)


@method_decorator([csrf_exempt, never_cache], name="dispatch")
class SamlAcsView(View):
    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponseBase:
        from . import saml

        tenant = _mandant(tenant_slug)
        dienst = einstellungen.aktiv(tenant)
        if dienst is None or dienst.protocol != SessionAnmeldedienst.SAML:
            return _fehler(request, tenant, dienst, AnmeldeError(NICHT_EINGESCHALTET))
        orte = adressen(tenant)
        try:
            vorgang = saml.vorgang_einloesen(request, dienst)
        except AnmeldeError as fehler:
            antwort = _fehler(request, tenant, dienst, fehler, protokollieren=False)
            antwort.delete_cookie(saml.COOKIE, path=f"/session/{tenant.slug}/anmeldedienst/")
            return antwort
        try:
            angaben = saml.antwort_pruefen(
                dienst,
                str(request.POST.get("SAMLResponse", "")),
                anfrage=str(vorgang["anfrage"]),
                entity_id=orte["entity_id"],
                acs_url=orte["acs_url"],
            )
            antwort = _abschliessen(request, tenant, dienst, angaben, str(vorgang.get("weiter", "")))
        except AnmeldeError as fehler:
            antwort = _fehler(request, tenant, dienst, fehler)
        antwort.delete_cookie(saml.COOKIE, path=f"/session/{tenant.slug}/anmeldedienst/")
        return antwort


class SamlMetadatenView(View):
    """Metadaten des Service Providers; nur, solange SAML gewählt ist (auch ausgeschaltet, für die Einrichtung)."""

    def get(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        from . import saml

        tenant = _mandant(tenant_slug)
        dienst = einstellungen.fuer_mandant(tenant)
        if dienst is None or dienst.protocol != SessionAnmeldedienst.SAML:
            raise Http404
        orte = adressen(tenant)
        try:
            xml = saml.sp_metadaten(dienst, entity_id=orte["entity_id"], acs_url=orte["acs_url"])
        except AnmeldeError:
            raise Http404 from None
        return HttpResponse(xml, content_type="application/samlmetadata+xml")


def _abschliessen(
    request: HttpRequest, tenant: SessionTenant, dienst: SessionAnmeldedienst, angaben: Angaben, weiter: str
) -> HttpResponse:
    """
    Konto und Zugang (``konten.anmelden``), dann die Anmeldung bei mandari.

    Hat das Konto einen zweiten Faktor bei mandari, fragt mandari ihn ab (``accounts:login_2fa``), außer die
    Mehr-Faktor-Anmeldung des Anmeldedienstes erfüllt alle Gründe (Sicherheitsprüfung #95). Ohne Faktor, aber mit
    Pflicht, verlangt die Middleware nach der Anmeldung die Einrichtung.
    """
    from django.contrib.auth import login, logout

    from apps.accounts import anmeldeschritt
    from apps.accounts.oidc.access import has_second_factor
    from apps.accounts.services import SessionService
    from apps.accounts.two_factor_policy import two_factor_reasons

    ergebnis = konten.anmelden(dienst, angaben)
    ziel = _weiter(request, tenant, weiter)
    jetzt = int(time.time())
    anmeldung = {
        "mandant": str(tenant.pk),
        "zeit": jetzt,
        # Fester Zeitpunkt, serverseitig durchgesetzt (SessionTenantMiddleware): Die Sitzung verlängert sich sonst mit
        # jeder Anfrage, und eine Sperre beim Anmeldedienst wirkte nie
        "bis": jetzt + int(dienst.max_session_hours) * 3600,
        "mfa": ergebnis.mfa,
    }
    user = ergebnis.user
    if request.user.is_authenticated and request.user.pk != user.pk:
        logout(request)
    cast(Any, request).anmeldegrund = f"Anmeldedienst {dienst.display_name}"[:120]
    if has_second_factor(user) and (not ergebnis.mfa or two_factor_reasons(user, {ANMELDUNG: anmeldung})):
        request.session[AUSSTEHEND] = {**anmeldung, "user": str(user.pk)}
        request.session[anmeldeschritt.ANMELDEGRUND] = cast(Any, request).anmeldegrund
        anmeldeschritt.beginnen(request, user, ziel)
        return HttpResponseRedirect(reverse("accounts:login_2fa"))
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session[ANMELDUNG] = anmeldung
    request.session[anmeldeschritt.ANMELDUNG_BIS] = anmeldung["bis"]
    # Endet mit dem Browser (gemeinsam genutzte Rechner); die Höchstdauer gilt zusätzlich
    request.session.set_expiry(0)
    # Zwei-Faktor-Pflicht für diese Anmeldung neu bewerten (apps.accounts.middleware)
    request.session.pop(POLICY_CACHE_SESSION_KEY, None)
    if request.session.session_key:
        SessionService.create_session(user, request, request.session.session_key)
    return HttpResponseRedirect(ziel)


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------
