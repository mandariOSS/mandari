# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ansichten des Anmeldedienstes (Issue #95).

- ``AnmeldenView`` (``/session/<mandant>/anmelden/``): Start der Anmeldung beim Anmeldedienst; ohne eingeschalteten
  Dienst weiter zur Anmeldung von mandari. Ziel nach der Anmeldung nur innerhalb des Mandanten (``weiter``).
- ``OidcRueckwegView``: Rückleitung des Code-Ablaufs (``…/anmeldedienst/rueckweg/``).
- ``SamlAcsView``: Assertion Consumer Service (``…/anmeldedienst/saml/acs/``, POST von der Seite des
  Identitätsdienstes, daher ohne CSRF-Token; gebunden über ``saml.COOKIE``).
- ``SamlMetadatenView``: Metadaten des Service Providers für die Einrichtung beim Identitätsdienst.
- ``AnmeldedienstEinstellungenView``: Einstellungen › Datenschutz und Zugänge › Anmeldedienst (Recht
  ``manage_settings``); speichert über den Befehl ``session.sso.configure``.

Gescheiterte Anmeldungen zeigen eine feste Meldung und stehen mit kurzem Grund im Prüfprotokoll des Mandanten.
"""

from __future__ import annotations

import time
from typing import Any, cast
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import TemplateView

from apps.accounts.two_factor_policy import POLICY_CACHE_SESSION_KEY
from apps.common.hilfe import docs_url

from ..befehle import anmeldedienst as befehle
from ..befehle import ausfuehren
from ..models import SessionAnmeldedienst, SessionRole, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from . import ANMELDUNG, AUSSTEHEND, VORGANG, VORGANG_DAUER, Angaben, AnmeldeError, einstellungen, konten, netz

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


def gruppen_lesen(text: str, rollen: list[SessionRole]) -> tuple[list[dict[str, str]], list[str]]:
    """Zeilen „Gruppe = Rolle“ in Einträge des Befehls; unbekannte Rollen als Fehler."""
    nach_name = {rolle.name.strip().lower(): rolle for rolle in rollen}
    eintraege: list[dict[str, str]] = []
    fehler: list[str] = []
    for zeile in text.splitlines():
        if not zeile.strip():
            continue
        gruppe, trenner, rolle = zeile.rpartition("=")
        treffer = nach_name.get(rolle.strip().lower()) if trenner else None
        if not trenner or not gruppe.strip() or treffer is None:
            fehler.append(zeile.strip()[:80])
            continue
        eintraege.append({"group": gruppe.strip(), "role": str(treffer.pk)})
    return eintraege, fehler


def gruppen_text(dienst: SessionAnmeldedienst | None, rollen: list[SessionRole]) -> str:
    if dienst is None:
        return ""
    namen = {str(rolle.pk): rolle.name for rolle in rollen}
    return "\n".join(
        f"{eintrag['gruppe']} = {namen[eintrag['rolle']]}"
        for eintrag in dienst.group_roles
        if isinstance(eintrag, dict) and eintrag.get("rolle") in namen
    )


class AnmeldedienstEinstellungenView(SessionViewMixin, TemplateView):
    template_name = "session/settings/anmeldedienst.html"
    permission_required = "manage_settings"

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def get_template_names(self) -> list[str]:
        if neues_design(self.session_tenant):
            return ["session/neu/einstellungen/anmeldedienst.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        dienst = einstellungen.fuer_mandant(self.tenant)
        rollen = list(SessionRole.objects.filter(tenant=self.tenant).order_by("name"))
        context.update(
            {
                "dienst": dienst,
                "rollen": rollen,
                "gruppen_text": gruppen_text(dienst, rollen),
                "orte": adressen(self.tenant),
                "freigegebene_hosts": sorted(netz.freigegebene_hosts()),
                "anleitung": docs_url("anmeldedienst"),
                "verknuepft": dienst.tenant.sso_konten.count() if dienst is not None else 0,
                "domains_text": "\n".join(dienst.allowed_domains) if dienst is not None else "",
                "mfa_text": "\n".join(dienst.mfa_values) if dienst is not None else "",
                "unbestaetigt": sorted(konten.domains_aus(dienst.allowed_domains) - konten.wirksame_domains(dienst))
                if dienst is not None
                else [],
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        rollen = list(SessionRole.objects.filter(tenant=self.tenant))
        gruppen, unbekannt = gruppen_lesen(str(request.POST.get("group_roles", "")), rollen)
        if unbekannt:
            messages.error(
                request,
                "Diese Zeilen nennen keine Rolle dieses Mandanten (Form „Gruppe = Rolle“): " + "; ".join(unbekannt),
            )
            return redirect("session:settings_sso", tenant_slug=self.tenant.slug)
        post = request.POST
        inhalt: dict[str, Any] = {
            "enabled": post.get("enabled") == "on",
            "protocol": "saml" if post.get("protocol") == "saml" else "oidc",
            "display_name": str(post.get("display_name", "")).strip()[:100],
            "oidc_issuer": str(post.get("oidc_issuer", "")).strip()[:300],
            "oidc_client_id": str(post.get("oidc_client_id", "")).strip()[:255],
            "oidc_scopes": str(post.get("oidc_scopes", "")).strip()[:300],
            "saml_metadata_url": str(post.get("saml_metadata_url", "")).strip()[:500],
            "email_attribute": str(post.get("email_attribute", "")).strip()[:200],
            "groups_attribute": str(post.get("groups_attribute", "")).strip()[:200],
            "allowed_domains": [d for d in str(post.get("allowed_domains", "")).replace(",", "\n").split() if d][:50],
            "create_accounts": post.get("create_accounts") == "on",
            "group_roles": gruppen[:200],
            "default_role": str(post.get("default_role", ""))[:36],
            "mfa_from_idp": post.get("mfa_from_idp") == "on",
            "mfa_values": [w.strip()[:300] for w in str(post.get("mfa_values", "")).splitlines() if w.strip()][:10],
            "max_session_hours": max(1, min(24, int(post.get("max_session_hours") or 10)))
            if str(post.get("max_session_hours", "10")).strip().isdigit()
            else 10,
        }
        if not inhalt["display_name"]:
            inhalt.pop("display_name")
        if geheim := str(post.get("oidc_client_secret", "")).strip():
            inhalt["oidc_client_secret"] = geheim[:1000]
        if xml := str(post.get("saml_metadata", "")).strip():
            inhalt["saml_metadata"] = xml
        ergebnis = ausfuehren(request, befehle.EINRICHTEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        else:
            messages.success(request, "Der Anmeldedienst ist gespeichert.")
        return redirect("session:settings_sso", tenant_slug=self.tenant.slug)
