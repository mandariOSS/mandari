# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitgliederliste und Mitglieder-Detail (Rollen, Gremien, Berechtigungen, RIS-Verknüpfung).

Jede Änderung am Mitglied ist ein Befehl (``apps/work/befehle/mitglieder.py``, Issue #1590): Die View liest nur das
Formular, ruft den Befehl und zeigt die Meldung wie bisher.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, mitglieder
from apps.work.befehle._dienste import angabe
from apps.work.rahmen import NeueVorlageMixin
from hub.commands import Ergebnis

from .. import auslauf, selectors
from ..services import display_name


class MemberListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List of organization members."""

    template_name = "work/organization/members.html"
    neue_vorlage = "work/organization/neu/mitglieder.html"
    permission_required = "members.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "members"

        checker = selectors.permission_checker(self.membership)
        context["can_manage_faction"] = checker.has_permission("faction.manage")
        context["can_invite_guests"] = checker.has_permission("guests.invite")

        guests = selectors.guests_with_share_counts(self.organization)
        context["guests"] = guests
        context["guest_count"] = len(guests)
        context["guest_limit"] = self.organization.guest_limit

        context["members"] = sortiert(
            selectors.active_members(self.organization), "user__first_name", "user__last_name"
        )
        # Spalte „Zweiter Faktor“ nur für Administration und Organisationseinstellungen
        context["show_two_factor"] = selectors.may_see_two_factor_status(self.membership)
        if context["show_two_factor"]:
            context["two_factor_user_ids"] = selectors.two_factor_user_ids(self.organization)
        context["inactive_members"] = selectors.inactive_members(self.organization)
        # Offene Einladungen und Registrierungen nennen Adressen von Personen, die noch nicht Mitglied sind: nur für
        # die, die sie bearbeiten dürfen (erneut senden, zurückziehen, freischalten, ablehnen: ``members.invite``)
        einladungen = selectors.pending_invitations(self.organization)
        registrierungen = selectors.pending_registrations(self.organization)
        darf_einladen = checker.has_permission("members.invite") or checker.is_admin()
        context["pending_invitations"] = einladungen if darf_einladen else einladungen.none()
        context["pending_registrations"] = registrierungen if darf_einladen else registrierungen.none()
        context["is_owner"] = self.organization.owner == self.request.user
        return context


class MemberDetailView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """View and edit a member's details."""

    template_name = "work/organization/member_detail.html"
    neue_vorlage = "work/organization/neu/mitglied.html"
    permission_required = "members.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"

        from apps.common.permissions import get_permissions_by_category

        member = selectors.get_member_or_404(self.organization, kwargs.get("member_id"))
        checker = selectors.permission_checker(self.membership)

        context["member"] = member
        context["available_roles"] = selectors.roles_for_organization(self.organization)
        context["is_owner"] = self.organization.owner == member.user
        context["is_self"] = member.user == self.request.user
        context["can_edit"] = checker.has_permission("members.edit") or checker.is_admin()
        # Je Aktion das passende Recht: Rollen vergeben bzw. deaktivieren/entfernen
        context["can_manage_roles"] = context["can_edit"] and checker.has_permission("members.manage_roles")
        context["can_remove"] = context["can_edit"] and checker.has_permission("members.remove")
        context["can_invite_guests"] = checker.has_permission("guests.invite") or checker.is_admin()
        if member.is_guest:
            # „Was sieht dieser Gast?“ (Issue #77): alle wirksamen Freigaben mit Entzugs-Möglichkeit
            context["guest_has_password"] = member.user.has_usable_password()
            # Nur Freigaben, deren Dokument die betrachtende Person sehen oder verwalten darf; den Rest als Anzahl
            alle = selectors.guest_document_shares(self.organization, member.user)
            sichtbar = selectors.guest_document_shares(self.organization, member.user, viewer=self.membership)
            context["guest_document_shares"] = sichtbar
            context["guest_document_shares_hidden"] = len(alle) - len(sichtbar)
            context["guest_folder_shares"] = selectors.guest_folder_shares(self.organization, member.user)
            context["can_manage_guest_shares"] = (
                checker.has_permission("guests.manage") or checker.has_permission("motions.share") or checker.is_admin()
            )

        # Effektive Berechtigungen (Matrix mit Herkunft)
        context["permission_categories"] = get_permissions_by_category()
        context.update(selectors.permission_matrix(member))

        # Gremienzuordnung (OParl-Gremien aller verknüpften Kommunen) + RIS-Personen-Vorschläge
        context.update(selectors.committee_context(self.organization, member))

        # Fachgebiete (Themenkatalog)
        context["org_topics"] = selectors.org_topics(self.organization)
        context["member_expertise_ids"] = selectors.expertise_ids(member)
        return context

    def post(self, request, *args, **kwargs):
        """Änderungen am Mitglied über die Befehle von ``apps/work/befehle/mitglieder.py``."""
        member = selectors.get_member_or_404(self.organization, kwargs.get("member_id"))
        checker = selectors.permission_checker(self.membership)
        if not checker.has_permission("members.edit") and not checker.is_admin():
            messages.error(request, mitglieder.KEIN_BEARBEITEN)
            return redirect("work:members", org_slug=self.organization.slug)

        handler = {
            "update_committees": self._update_committees,
            "update_expertise": self._update_expertise,
            "update_roles": self._update_roles,
            "update_permissions": self._update_permissions,
            "deactivate": self._deactivate,
            "reactivate": self._reactivate,
            "remove": self._remove,
            "schedule_deletion": self._schedule_deletion,
            "cancel_deletion": self._cancel_deletion,
            "transfer_ownership": self._transfer_ownership,
            "link_oparl_person": self._link_oparl_person,
            "unlink_oparl_person": self._unlink_oparl_person,
            "apply_suggestions": self._apply_suggestions,
            "update_sworn_in": self._update_sworn_in,
        }.get(request.POST.get("action"))

        response = handler(request, member) if handler is not None else None
        return response or redirect("work:member_detail", org_slug=self.organization.slug, member_id=member.id)

    def _befehl(self, request, name: str, member, **inhalt) -> Ergebnis:
        """Befehl für dieses Mitglied; eine Ablehnung zeigt ihren Satz als Fehler."""
        ergebnis = ausfuehren(request, name, {"membership": str(member.pk), **inhalt})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
        return ergebnis

    @staticmethod
    def _mail(ergebnis: Ergebnis) -> bool:
        return bool(angabe(ergebnis, "mail", False))

    def _update_committees(self, request, member):
        if self._befehl(request, mitglieder.GREMIEN, member, committees=request.POST.getlist("committees")).ok:
            messages.success(request, f"Gremien für {display_name(member.user)} aktualisiert.")

    def _update_expertise(self, request, member):
        themen = request.POST.getlist("expertise_topics")
        if self._befehl(request, mitglieder.FACHGEBIETE, member, topics=themen).ok:
            messages.success(request, f"Fachgebiete für {display_name(member.user)} aktualisiert.")

    def _update_roles(self, request, member):
        if self._befehl(request, mitglieder.ROLLEN, member, roles=request.POST.getlist("roles")).ok:
            messages.success(request, f"Rollen für {display_name(member.user)} aktualisiert.")

    def _update_permissions(self, request, member):
        ergebnis = self._befehl(
            request,
            mitglieder.EINZELRECHTE,
            member,
            individual_permissions=request.POST.getlist("individual_permissions"),
            denied_permissions=request.POST.getlist("denied_permissions"),
        )
        if ergebnis.ok:
            messages.success(request, f"Individuelle Berechtigungen für {display_name(member.user)} aktualisiert.")

    def _deactivate(self, request, member):
        if not self._befehl(request, mitglieder.DEAKTIVIEREN, member).ok:
            return None
        messages.success(request, f"{display_name(member.user)} wurde deaktiviert.")
        return redirect("work:members", org_slug=self.organization.slug)

    def _reactivate(self, request, member):
        name = display_name(member.user)
        ergebnis = self._befehl(request, mitglieder.REAKTIVIEREN, member)
        if not ergebnis.ok:
            return
        if self._mail(ergebnis):
            messages.success(request, f"{name} wurde reaktiviert und per E-Mail informiert.")
        else:
            messages.warning(
                request,
                f"{name} wurde reaktiviert, die E-Mail konnte aber nicht versendet werden. "
                "Bitte informiere die Person direkt.",
            )

    def _remove(self, request, member):
        name = display_name(member.user)
        if not self._befehl(request, mitglieder.ENTFERNEN, member).ok:
            return None
        messages.success(request, f"{name} wurde aus der Organisation entfernt.")
        return redirect("work:members", org_slug=self.organization.slug)

    def _schedule_deletion(self, request, member):
        """Auf „Nur Lesen, Löschung nach 30 Tagen“ setzen (Issue #1237), Rechte wie Deaktivieren."""
        name = display_name(member.user)
        ergebnis = self._befehl(request, mitglieder.LOESCHUNG_PLANEN, member)
        if not ergebnis.ok:
            return
        member.refresh_from_db()
        datum = auslauf.deletion_date_text(member)
        if self._mail(ergebnis):
            messages.success(request, f"{name} kann nur noch die eigenen Daten herunterladen. Löschung am {datum}.")
        else:
            messages.warning(
                request,
                f"{name} kann nur noch die eigenen Daten herunterladen, Löschung am {datum}. Die E-Mail an die Person "
                "konnte nicht versendet werden. Bitte informieren Sie die Person direkt.",
            )

    def _cancel_deletion(self, request, member):
        if self._befehl(request, mitglieder.LOESCHUNG_ZURUECK, member).ok:
            messages.success(
                request, f"Löschung für {display_name(member.user)} zurückgenommen. Das Mitglied ist deaktiviert."
            )

    def _transfer_ownership(self, request, member):
        if self._befehl(request, mitglieder.EIGENTUEMER, member).ok:
            messages.success(request, f"Eigentümerschaft wurde auf {display_name(member.user)} übertragen.")

    def _link_oparl_person(self, request, member):
        person = request.POST.get("oparl_person_id", "").strip()
        inhalt = {"person": person} if person else {}
        if self._befehl(request, mitglieder.RIS_VERKNUEPFEN, member, **inhalt).ok:
            member.refresh_from_db()
            messages.success(request, f"RIS-Person '{member.oparl_person.display_name}' verknüpft.")

    def _unlink_oparl_person(self, request, member):
        if self._befehl(request, mitglieder.RIS_LOESEN, member).ok:
            messages.success(request, "RIS-Verknüpfung entfernt.")

    def _apply_suggestions(self, request, member):
        ergebnis = self._befehl(request, mitglieder.VORSCHLAEGE, member)
        if ergebnis.ok:
            messages.success(request, f"{angabe(ergebnis, 'committees', 0)} Gremien übernommen.")

    def _update_sworn_in(self, request, member):
        is_sworn_in = request.POST.get("is_sworn_in") == "1"
        if not self._befehl(request, mitglieder.VEREIDIGUNG, member, is_sworn_in=is_sworn_in).ok:
            return
        if is_sworn_in:
            messages.success(request, f"{display_name(member.user)} wurde als vereidigt markiert.")
        else:
            messages.success(request, f"Vereidigungsstatus für {display_name(member.user)} wurde entfernt.")
