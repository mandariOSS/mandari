# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Selbstregistrierung: Einstellungen sowie Freischalten/Ablehnen offener Anfragen.

Jede Änderung ist ein Befehl (``apps/work/befehle/einladungen.py``, Issue #1590).
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, einladungen
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


class RegistrationSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Selbstregistrierungs-Einstellungen für die Organisation."""

    template_name = "work/organization/registration_settings.html"
    neue_vorlage = "work/organization/neu/registrierung.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "registration"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")
        # Domains als Text (eine pro Zeile)
        context["email_domains_text"] = "\n".join(self.organization.registration_email_domains or [])
        context["roles"] = selectors.registration_roles(self.organization)
        return context

    def post(self, request, *args, **kwargs):
        """Einstellungen über den Befehl ``work.organization.configure_registration``."""
        # Ungesetzte Checkboxen fehlen im POST ganz; die Anwesenheit des Feldes genügt
        inhalt = {
            "registration_enabled": "registration_enabled" in request.POST,
            "auto_approve": "registration_auto_approve" in request.POST,
            # Eine Domain je Zeile; bereinigt (Kleinschreibung, ohne „@“) wird beim Speichern
            "email_domains": [
                zeile.strip()
                for zeile in request.POST.get("registration_email_domains", "").splitlines()
                if zeile.strip()
            ],
        }
        standardrolle = request.POST.get("registration_default_role", "").strip()
        if standardrolle:
            inhalt["default_role"] = standardrolle
        ergebnis = ausfuehren(request, einladungen.REGISTRIERUNG, inhalt)
        if ergebnis.ok:
            messages.success(request, "Registrierungseinstellungen gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:organization_registration", org_slug=self.organization.slug)


class MemberApproveView(WorkViewMixin, View):
    """Offene Registrierungsanfrage freischalten und die Person per E-Mail informieren."""

    permission_required = "members.invite"

    def post(self, request, *args, **kwargs):
        membership = selectors.get_pending_registration_or_404(self.organization, kwargs["membership_id"])
        name = membership.user.get_display_name()
        ergebnis = ausfuehren(request, einladungen.FREISCHALTEN, {"membership": str(membership.pk)})
        if not ergebnis.ok:
            # Mitglieder-Limit erreicht: Die Anfrage bleibt offen
            messages.error(request, ergebnis.meldung)
            return redirect("work:members", org_slug=self.organization.slug)
        if ergebnis.quittung is not None and ergebnis.quittung.data.get("mail"):
            messages.success(request, f"{name} wurde freigeschaltet und per E-Mail informiert.")
        else:
            messages.warning(
                request,
                f"{name} wurde freigeschaltet, die E-Mail konnte aber nicht versendet werden. "
                "Bitte informiere die Person direkt.",
            )
        return redirect("work:members", org_slug=self.organization.slug)


class MemberRejectView(WorkViewMixin, View):
    """Offene Registrierungsanfrage ablehnen (optional mit Begründung) und die Person informieren."""

    permission_required = "members.invite"

    def post(self, request, *args, **kwargs):
        membership = selectors.get_pending_registration_or_404(self.organization, kwargs["membership_id"])
        name = membership.user.get_display_name()
        inhalt = {
            "membership": str(membership.pk),
            "reason": request.POST.get("reason", "").strip()[: einladungen.MAX_BEGRUENDUNG],
        }
        ergebnis = ausfuehren(request, einladungen.ABLEHNEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:members", org_slug=self.organization.slug)
        if ergebnis.quittung is not None and ergebnis.quittung.data.get("mail"):
            messages.success(
                request, f"Die Anfrage von {name} wurde abgelehnt; die Person wurde per E-Mail informiert."
            )
        else:
            messages.warning(
                request,
                f"Die Anfrage von {name} wurde abgelehnt, die E-Mail konnte aber nicht versendet werden.",
            )
        return redirect("work:members", org_slug=self.organization.slug)
