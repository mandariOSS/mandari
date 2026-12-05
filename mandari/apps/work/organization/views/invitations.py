# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einladungen (Mitglieder und Gäste) sowie die öffentliche Annahme per Token.

Jede Änderung ist ein Befehl (``apps/work/befehle/einladungen.py``, Issue #1590): Die Views lesen nur das Formular,
rufen den Befehl und zeigen die Meldung wie bisher.
"""

import logging

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, einladungen
from apps.work.befehle._dienste import angabe, ist_hinweis
from apps.work.pdf_bilder import file_data_uri
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors, services

logger = logging.getLogger(__name__)

#: Höchstlänge der persönlichen Nachricht einer Einladung in Zeichen. Sie wird gespeichert und in die Einladungsmail
#: gerendert; gekürzt wird wie beim erneuten Senden eines Gastzugangs (GuestAccessResendView).
MAX_INVITATION_MESSAGE_LENGTH = 2000


def _ablehnung_melden(request, ergebnis) -> None:
    """Ablehnung eines Befehls mit ihrem Satz; „schon vorhanden“ als Warnung wie bisher."""
    if ist_hinweis(ergebnis):
        messages.warning(request, ergebnis.meldung)
    else:
        messages.error(request, ergebnis.meldung)


class MemberInviteView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Invite a new member."""

    template_name = "work/organization/invite.html"
    neue_vorlage = "work/organization/neu/einladen.html"
    permission_required = "members.invite"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        # Nur Rollen im Rahmen der eigenen Rechte (Administrator-Rolle nur für Administratoren)
        context["available_roles"] = services.grantable_roles(
            self.membership, selectors.roles_for_organization(self.organization)
        )
        return context

    def post(self, request, *args, **kwargs):
        """Einladung über den Befehl ``work.invitation.create``."""
        email = request.POST.get("email", "").strip().lower()
        inhalt = {
            "email": email,
            "roles": request.POST.getlist("roles"),
            "message": request.POST.get("message", "").strip()[:MAX_INVITATION_MESSAGE_LENGTH],
        }
        ergebnis = ausfuehren(request, einladungen.EINLADEN, inhalt)
        if not ergebnis.ok:
            _ablehnung_melden(request, ergebnis)
            if "email" in ergebnis.feldfehler:
                return redirect("work:member_invite", org_slug=self.organization.slug)
        elif ergebnis.quittung is not None:
            daten = ergebnis.quittung.data
            messages.success(request, services.invite_message(email, str(daten["result"]), bool(daten["mail"])))
        return redirect("work:members", org_slug=self.organization.slug)


class GuestInviteView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Gast einladen.

    Erzeugt sofort einen User-Account (falls nötig) und eine
    Membership(is_guest=True, keine Rollen). Der Gast erhält eine
    Passwort-Setz-Mail über den bestehenden Reset-Mechanismus.
    Optional können direkt Dokumente (MotionShare, scope=user) und/oder
    ganze Ordner (FolderGuestShare, rekursiv inkl. Unterordner und
    enthaltener Dokumente) freigegeben werden — oder später.
    """

    template_name = "work/organization/guest_invite.html"
    neue_vorlage = "work/organization/neu/gast_einladen.html"
    permission_required = "guests.invite"

    GUEST_SHARE_LEVELS = services.GUEST_SHARE_LEVELS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["guest_count"] = self.organization.get_active_guest_count()
        context["guest_limit"] = self.organization.guest_limit
        context["guest_limit_reached"] = not self.organization.has_free_guest_slot()
        context["share_levels"] = self.GUEST_SHARE_LEVELS
        context["shareable_documents"] = selectors.shareable_documents(self.organization, self.membership)[:200]
        context["shareable_folders"] = selectors.shareable_folders(self.organization, self.membership)
        return context

    def post(self, request, *args, **kwargs):
        """Gastzugang über den Befehl ``work.guest.invite``."""
        email = request.POST.get("email", "").strip().lower()
        stufe = request.POST.get("share_level", "view")
        inhalt = {
            "email": email,
            "message": request.POST.get("message", "").strip()[:MAX_INVITATION_MESSAGE_LENGTH],
            # Unbekannte Stufen gelten wie bisher als „Lesen“
            "share_level": stufe if stufe in dict(self.GUEST_SHARE_LEVELS) else "view",
            "documents": request.POST.getlist("documents"),
            "folders": request.POST.getlist("folders"),
            "allow_download": request.POST.get("allow_download", "1") != "0",
        }
        ergebnis = ausfuehren(request, einladungen.GAST_EINLADEN, inhalt)
        if not ergebnis.ok:
            _ablehnung_melden(request, ergebnis)
            if "email" in ergebnis.feldfehler:
                return redirect("work:guest_invite", org_slug=self.organization.slug)
        elif ergebnis.quittung is not None:
            daten = ergebnis.quittung.data
            gast = services.GuestInviteResult(email, int(daten["documents"]), int(daten["folders"]))
            messages.success(request, gast.message)
        return redirect("work:members", org_slug=self.organization.slug)


class GuestAccessResendView(WorkViewMixin, View):
    """
    Zugang eines Gastes erneut senden (Issue #75): Der Passwort-Setz-Link läuft
    nach PASSWORD_RESET_TIMEOUT ab; hier wird ein frischer Link bzw. der
    Direktlink zu den freigegebenen Dokumenten verschickt.
    """

    permission_required = "guests.invite"

    def post(self, request, *args, **kwargs):
        member = selectors.get_member_or_404(self.organization, kwargs.get("member_id"), is_guest=True, is_active=True)
        inhalt = {
            "membership": str(member.pk),
            "message": request.POST.get("message", "").strip()[: einladungen.MAX_GAST_NACHRICHT],
        }
        ergebnis = ausfuehren(request, einladungen.GAST_ZUGANG_SENDEN, inhalt)
        if ergebnis.ok:
            messages.success(request, f"Zugangs-E-Mail an {member.user.email} wurde erneut versendet.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:member_detail", org_slug=self.organization.slug, member_id=member.id)


class InvitationResendView(WorkViewMixin, View):
    """Resend an invitation."""

    permission_required = "members.invite"

    def post(self, request, *args, **kwargs):
        invitation = selectors.get_open_invitation_or_404(self.organization, kwargs.get("invitation_id"))
        ergebnis = ausfuehren(request, einladungen.ERNEUT_SENDEN, {"invitation": str(invitation.pk)})
        if ergebnis.ok:
            messages.success(request, f"Einladung an {invitation.email} wurde erneut versendet.")
        else:
            # Abgelaufene Einladung bei erreichtem Mitglieder-Limit
            messages.error(request, ergebnis.meldung)
        return redirect("work:members", org_slug=self.organization.slug)


class InvitationCancelView(WorkViewMixin, View):
    """Cancel a pending invitation."""

    permission_required = "members.invite"

    def post(self, request, *args, **kwargs):
        invitation = selectors.get_open_invitation_or_404(self.organization, kwargs.get("invitation_id"))
        email = invitation.email
        ergebnis = ausfuehren(request, einladungen.ZURUECKZIEHEN, {"invitation": str(invitation.pk)})
        if ergebnis.ok:
            messages.success(request, f"Einladung für {email} wurde zurückgezogen.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:members", org_slug=self.organization.slug)


class AcceptInvitationView(NeueVorlageMixin, TemplateView):
    """Accept an invitation (public view - no login required initially)."""

    template_name = "work/organization/accept_invitation.html"
    neue_vorlage = "work/organization/neu/einladung_annehmen.html"

    @cached_property
    def organization(self):
        """Organisation der Einladung: Ihr Schalter wählt die Vorlage im neuen Erscheinungsbild (Issue #951)."""
        invitation = selectors.find_invitation_by_token(self.kwargs["token"])
        return invitation.organization if invitation else None

    def get(self, request, *args, **kwargs):
        token = kwargs.get("token")
        invitation = selectors.find_invitation_by_token(token)
        if invitation is None:
            messages.error(request, "Einladung nicht gefunden oder bereits verwendet.")
            return redirect("accounts:login")

        if not invitation.is_valid:
            if invitation.accepted_at:
                messages.info(request, "Diese Einladung wurde bereits angenommen.")
            else:
                messages.error(request, "Diese Einladung ist abgelaufen.")
            return redirect("accounts:login")

        # Eingeloggt: Annahmeseite anzeigen; sonst je nach Konto zu Login oder Registrierung
        if request.user.is_authenticated:
            return super().get(request, *args, **kwargs)
        request.session["pending_invitation_token"] = token

        if selectors.find_user_by_email(invitation.email) is not None:
            messages.info(request, "Bitte melden Sie sich an, um die Einladung anzunehmen.")
            return redirect("accounts:login")
        messages.info(
            request,
            f"Willkommen! Erstellen Sie Ihr Konto, um {invitation.organization.name} beizutreten.",
        )
        return redirect("accounts:register")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        invitation = selectors.find_invitation_by_token(self.kwargs.get("token"))
        context["invitation"] = invitation
        context["organization"] = invitation.organization if invitation else None
        # Das Logo liegt verschlüsselt und geht sonst nur an Mitglieder: Wer die Einladung hat, sieht es eingebettet
        context["logo_daten"] = file_data_uri(invitation.organization.logo) if invitation else ""
        return context

    def post(self, request, *args, **kwargs):
        """Einladung über den Befehl ``work.invitation.accept`` annehmen."""
        if not request.user.is_authenticated:
            return redirect("accounts:login")

        token = kwargs.get("token")
        invitation = selectors.find_invitation_by_token(token)
        if invitation is None:
            messages.error(request, einladungen.ANNAHME_UNBEKANNT)
            return redirect("accounts:login")
        if not invitation.is_valid:
            messages.error(request, einladungen.NICHT_MEHR_GUELTIG)
            return redirect("accounts:login")

        organisation = invitation.organization
        ergebnis = ausfuehren(request, einladungen.ANNEHMEN, {"token": token}, organisation=organisation)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("accounts:login")
        if angabe(ergebnis, "result") == einladungen.SCHON_MITGLIED:
            messages.info(request, services.ALREADY_MEMBER_MESSAGE)
        else:
            messages.success(request, f"Willkommen bei {organisation.name}!")

        request.session.pop("pending_invitation_token", None)
        return redirect("work:dashboard", org_slug=organisation.slug)
