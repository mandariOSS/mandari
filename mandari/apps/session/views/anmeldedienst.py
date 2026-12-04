# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Datenschutz und Zugänge › Anmeldedienst (Single Sign-on, Issue #95).

Ansehen mit dem Recht ``manage_settings``; gespeichert wird über den Befehl ``session.sso.configure``, den nur
Administratorinnen und Administratoren des Mandanten senden dürfen. Der Ablauf der Anmeldung selbst steht in
``apps/session/sso/``.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert
from apps.common.hilfe import docs_url

from ..befehle import anmeldedienst as befehle
from ..befehle import ausfuehren
from ..models import SessionAnmeldedienst, SessionRole, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..sso import einstellungen, konten, netz
from ..sso.views import adressen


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
        # Rollennamen sind verschlüsselt (#1695): nach dem Entschlüsseln sortiert
        rollen = sortiert(SessionRole.objects.filter(tenant=self.tenant), "name")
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
