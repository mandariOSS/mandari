# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-/Absender-Einstellungen der Organisation (Issue #65).

Die Organisation entscheidet, ob Fraktions-Mails (Einladungen,
Erinnerungen, Freigabe-Hinweise) über das eigene SMTP oder den
mandari-Standard versendet werden — inkl. konfigurierbarem
Fallback-Verhalten und Testmail-Versand.

Speichern und Testmail sind Befehle (``apps/work/befehle/email_versand.py``, Issue #1590).
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.params import int_param
from apps.work.befehle import _dienste, ausfuehren, email_versand
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors, services


class OrganizationEmailSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Absender-/SMTP-Einstellungen der Organisation (Issue #65)."""

    template_name = "work/organization/email_settings.html"
    neue_vorlage = "work/organization/neu/email.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "email"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")

        org = self.organization
        context["mail_sender_mode"] = org.mail_sender_mode
        context["smtp_fallback_to_mandari"] = org.smtp_fallback_to_mandari
        context["smtp_host"] = org.smtp_host
        context["smtp_port"] = org.smtp_port
        context["smtp_username"] = org.smtp_username
        context["smtp_use_tls"] = org.smtp_use_tls
        context["smtp_from_email"] = org.smtp_from_email
        context["smtp_from_name"] = org.smtp_from_name
        # Passwort wird niemals ausgegeben — nur die Information, ob eines hinterlegt ist
        context["smtp_password_set"] = bool(org.smtp_password_encrypted)
        return context

    def post(self, request, *args, **kwargs):
        if request.POST.get("action", "save") == "send_test":
            ergebnis = ausfuehren(request, email_versand.TESTMAIL, {})
            if ergebnis.ok:
                route = _dienste.angabe(ergebnis, "route", "mandari")
                messages.success(request, services.test_mail_message(request.user.email, route))
            else:
                messages.error(request, ergebnis.meldung)
        else:
            self._save(request)
        return redirect("work:organization_email_settings", org_slug=self.organization.slug)

    def _save(self, request):
        inhalt = {
            "mail_sender_mode": request.POST.get("mail_sender_mode", "mandari"),
            "smtp_fallback_to_mandari": request.POST.get("smtp_fallback_to_mandari") == "on",
            "smtp_host": request.POST.get("smtp_host", "").strip(),
            # Ein leerer oder ungültiger Port gilt wie bisher als 587
            "smtp_port": int_param(request.POST.get("smtp_port"), 587),
            "smtp_username": request.POST.get("smtp_username", "").strip(),
            "smtp_use_tls": request.POST.get("smtp_use_tls") == "on",
            "smtp_from_email": request.POST.get("smtp_from_email", "").strip(),
            "smtp_from_name": request.POST.get("smtp_from_name", "").strip(),
            "smtp_password": request.POST.get("smtp_password", ""),
            "smtp_password_clear": request.POST.get("smtp_password_clear") == "on",
        }
        ergebnis = ausfuehren(request, email_versand.EINSTELLUNGEN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return
        if _dienste.angabe(ergebnis, "server_missing", False):
            messages.warning(
                request,
                "Eigenes SMTP ist aktiviert, aber kein Server hinterlegt — bis dahin läuft der Versand über mandari.",
            )
        if _dienste.angabe(ergebnis, "password_discarded", False):
            messages.warning(
                request,
                "Server, Port oder Benutzer haben sich geändert – das gespeicherte Passwort wurde verworfen. "
                "Bitte geben Sie es erneut ein.",
            )
        messages.success(request, "E-Mail-Einstellungen gespeichert.")
