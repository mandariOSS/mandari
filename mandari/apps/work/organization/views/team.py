# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Teamverzeichnis, Teamprofil und die allgemeinen Organisationseinstellungen
(Stammdaten, Fraktionssitzungen, Dokumente).
"""

from datetime import date
from typing import Any

from django.conf import settings as django_settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.params import uuid_param
from apps.work.befehle import ausfuehren, formulare, stammdaten
from apps.work.befehle import fraktion_einstellungen as befehle
from apps.work.befehle._dienste import angabe
from apps.work.faction import deletion, reihe
from apps.work.faction.models import FactionMeetingSchedule
from apps.work.faction.visibility import can_view_internal
from apps.work.motions import organisationsfreigaben
from apps.work.rahmen import NeueVorlageMixin
from hub.commands import Ergebnis

from .. import einstellungen, fraktion_einstellungen, selectors, services
from ..services import ServiceError


class TeamDirectoryView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Internal team directory — visible to all active members."""

    template_name = "work/team/directory.html"
    neue_vorlage = "work/team/neu/verzeichnis.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "team"

        search_query = self.request.GET.get("q", "").strip()
        members = selectors.team_members(self.organization, search_query)
        absence_map = selectors.current_absences_by_member(self.organization, timezone.now().date())

        member_list = list(members)
        for member in member_list:
            selectors.attach(member, current_absence=absence_map.get(member.id))

        context["members"] = member_list
        context["member_count"] = len(member_list) if search_query else members.count()
        context["search_query"] = search_query
        context["is_owner_user"] = self.organization.owner
        return context


class TeamMemberProfileView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Read-only member profile in team directory."""

    template_name = "work/team/profile.html"
    neue_vorlage = "work/team/neu/profil.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "team"

        member = selectors.get_team_member_or_404(self.organization, kwargs.get("member_id"))
        context["member"] = member
        context["is_self"] = member.user == self.request.user
        context["is_owner"] = self.organization.owner == member.user
        context["roles"] = member.roles.all()
        context["committees"] = member.oparl_committees.all()
        context["joined_at"] = member.joined_at
        context["current_absence"] = selectors.current_absence_for(self.organization, member, timezone.now().date())
        # Sichtbarkeit / Kontakt aus User.settings
        context.update(selectors.profile_settings(member.user))
        return context


#: Textfelder des Formulars update_general (Profil)
_ALLGEMEIN_FELDER = ("name", "description", "primary_color", "secondary_color")


class OrganizationSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Organization settings page."""

    template_name = "work/organization/settings.html"
    neue_vorlage = "work/organization/neu/allgemein.html"
    permission_required = "organization.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "general"

        checker = selectors.permission_checker(self.membership)
        context["can_manage_faction"] = checker.has_permission("faction.manage")
        context["can_edit"] = checker.has_permission("organization.edit")

        # Heimat-Kommune + Partei (Pflicht-Zuordnungen, prominent angezeigt)
        context["home_body"] = self.organization.body
        context["primary_party"] = self.organization.party_group
        # Weitere Kommunen (read-only: Änderungen nur über Support/Admin)
        context["linked_bodies"] = selectors.linked_bodies(self.organization)
        # Weitere Parteien (read-only wie die Kommunen: Die Zuordnung pflegt die Plattform über mandari-Admin und ERP;
        # andere Parteien der Plattform sieht die Organisation nicht)
        context["linked_parties"] = selectors.linked_parties(self.organization)
        # Teilen mit anderen Organisationen (Issue #582): in der Suche der eigenen Partei auffindbar (Standard: ja)
        context["in_parteisuche"] = organisationsfreigaben.in_parteisuche(self.organization)
        # Anmeldesicherheit (Issue #1230): alle Rollen mit ihrer Zwei-Faktor-Pflicht
        if einstellungen.ist_sicherheit(self.request):
            context["rollen_zweiter_faktor"] = selectors.roles_two_factor(self.organization)
            context["can_manage_roles"] = checker.has_permission("organization.manage_roles")
        return context

    def post(self, request, *args, **kwargs):
        """Formular lesen und den Befehl der Aktion senden (``apps/work/befehle/stammdaten.py``)."""
        aktion = {
            "update_general": self._update_general,
            "update_contact": self._update_contact,
            "update_security": self._update_security,
            "update_discoverability": self._update_discoverability,
        }.get(request.POST.get("action"))
        if aktion is not None:
            name, inhalt, erfolg, anlagen = aktion(request)
            ergebnis = ausfuehren(request, name, inhalt, anlagen=anlagen)
            if ergebnis.ok:
                messages.success(request, erfolg)
            elif ergebnis.problem is not None and ergebnis.problem.status == 403:
                # Fehlendes Recht: wie bisher zurück auf die Seite der Einstellungen
                messages.error(request, ergebnis.meldung)
                return redirect("work:organization", org_slug=self.organization.slug)
            else:
                messages.error(request, ergebnis.meldung)
        # Die Anmeldesicherheit im neuen Erscheinungsbild bleibt nach dem Speichern offen (Issue #951)
        return redirect(einstellungen.ziel_nach_speichern(request, self.organization))

    @staticmethod
    def _update_general(request) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
        # Zweitfarbe seit Issue #1230; die bisherige Vorlage schickt sie nicht mit, dann bleibt sie unverändert
        inhalt: dict[str, Any] = {feld: request.POST.get(feld, "").strip() for feld in _ALLGEMEIN_FELDER}
        inhalt["remove_logo"] = request.POST.get("remove_logo") == "1"
        anlagen: dict[str, Any] = {}
        if request.FILES.get("logo") is not None:
            angaben, anlagen = formulare.anlagen([request.FILES["logo"]])
            inhalt["logo"] = angaben[0]
        return stammdaten.ALLGEMEIN, inhalt, "Organisationseinstellungen gespeichert.", anlagen

    @staticmethod
    def _update_contact(request) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
        inhalt = {
            feld: request.POST.get(feld, "").strip()
            for feld in ("contact_email", "contact_phone", "website", "address")
        }
        return stammdaten.KONTAKT, inhalt, "Kontaktdaten gespeichert.", {}

    @staticmethod
    def _update_security(request) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
        # Ungesetzte Checkboxen fehlen im POST ganz; die Anwesenheit des Feldes genügt
        inhalt = {"require_2fa": "require_2fa" in request.POST}
        return stammdaten.SICHERHEIT, inhalt, "Anmeldesicherheit gespeichert.", {}

    @staticmethod
    def _update_discoverability(request) -> tuple[str, dict[str, Any], str, dict[str, Any]]:
        inhalt = {"discoverable": "discoverable" in request.POST}
        erfolg = (
            "Ihre Organisation ist in der Suche der Partei auffindbar."
            if inhalt["discoverable"]
            else ("Ihre Organisation ist aus der Suche der Partei ausgetragen.")
        )
        return stammdaten.AUFFINDBAR, inhalt, erfolg, {}


def _kennung(request, feld: str) -> str | None:
    """Gültige Kennung aus dem Formular (zum Lesen des Namens für die Meldung), sonst ``None``."""
    return uuid_param(fraktion_einstellungen.felder_inhalt(request.POST, kennung=feld)["kennung"])


#: Hinweis nach Änderungen an der Standard-Tagesordnung (Issue #872): sie gilt nur für neu angelegte Sitzungen
_STANDARD_AGENDA_SCOPE = (
    "Bereits angelegte Sitzungen, auch vorausgeplante Termine der Sitzungsreihen, bleiben unverändert; "
    "dort ergänzen Sie Punkte in der Sitzung selbst."
)


class OrganizationFactionSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Einstellungen › Fraktionssitzungen. Ändern nur mit ``faction.manage``; im neuen Erscheinungsbild sehen Mitglieder
    mit ``faction.view_public`` die Seite zur Information (Nur-Lesen, Issue #1071, Muster einstellungen_mitglied).
    Die bisherige Vorlage (``?ansicht=bisher``) bleibt wie bisher der Verwaltung vorbehalten.

    Die neue Seite speichert jede Änderung sofort (htmx, ``data-autosave``): ``section=save_settings`` mit
    ``felder=…`` und die Automatik je Reihe (``section=update_schedule_automation``) antworten auf htmx-Anfragen mit
    204 bzw. 400 und dem Grund als Text. Ohne JavaScript speichert das Formular wie bisher als Ganzes.
    """

    template_name = "work/organization/faction_settings.html"
    neue_vorlage = "work/organization/neu/fraktion.html"
    permission_required = ["faction.manage", "faction.view_public"]
    permission_require_all = False

    #: Abschnitte, die die neue Seite per htmx sofort speichert
    SOFORT = ("save_settings", "update_schedule_automation")

    def darf_verwalten(self) -> bool:
        return bool(self.membership.has_permission("faction.manage"))

    def get_context_data(self, **kwargs):
        darf_verwalten = self.darf_verwalten()
        # Nur-Lesen gibt es nur in der neuen Vorlage; die bisherige zeigt Formulare
        if not darf_verwalten and not self.neue_ansicht():
            raise PermissionDenied("Fehlende Berechtigung")
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "faction"
        context["can_manage_faction"] = darf_verwalten
        context["nur_lesen"] = not darf_verwalten
        # Veröffentlichungs-Opt-in darf nur mit protocols.publish geändert werden
        context["can_publish_protocols"] = darf_verwalten and self.membership.has_permission("protocols.publish")
        context["can_manage_roles"] = self.membership.has_permission("organization.manage_roles")
        context["faction_settings"] = services.faction_settings_with_defaults(self.organization)
        context["felder"] = {key: fraktion_einstellungen.felder(key) for key in fraktion_einstellungen.ABSCHNITT_FELDER}
        context["top_rechte"] = fraktion_einstellungen.top_rechte(self.organization)
        # Ordner „Nichtöffentliche Vorgänge“ (Issue #873, Muster): nur Information, Dateizahl nur für Vereidigte
        context["noe_ordner"] = fraktion_einstellungen.nichtoeffentlich_ordner(self.organization, self.membership)

        # Available placeholders for reference
        context["placeholders"] = [
            ("{datum_letzte_sitzung}", "Datum der letzten Sitzung (z.B. 15.01.2026)"),
            ("{titel_letzte_sitzung}", "Titel der letzten Sitzung"),
            ("{nr_letzte_sitzung}", "Nummer der letzten Sitzung"),
            ("{datum}", "Datum der aktuellen Sitzung"),
            ("{titel}", "Titel der aktuellen Sitzung"),
            ("{nr}", "Nummer der aktuellen Sitzung"),
        ]

        # Sitzungsreihen + Ausfallregeln (Issue #61); Löschen nur mit faction.delete und Folgen im Dialog (Issue #897)
        schedules = list(selectors.faction_schedules(self.organization))
        context["can_delete_schedules"] = darf_verwalten and deletion.can_delete(self.membership)
        if context["can_delete_schedules"]:
            schedules = deletion.with_deletion_details(schedules)
        for schedule in schedules:
            schedule.angaben = fraktion_einstellungen.reihe_angaben(schedule)
        context["schedules"] = schedules
        context["weekday_choices"] = FactionMeetingSchedule.WEEKDAY_CHOICES
        context["recurrence_choices"] = FactionMeetingSchedule.RECURRENCE_CHOICES
        # Gremien-Auswahl aus den OParl-Organizations der verknüpften Kommune(n)
        context["ris_organizations"] = selectors.all_ris_organizations(self.organization) if darf_verwalten else []
        context["schedule_horizon_days"] = getattr(django_settings, "FACTION_SCHEDULE_HORIZON_DAYS", 90)

        # Standard-Tagesordnung (Issue #872): NÖ-Punkte nur für Vereidigte (NÖ strikt, Issue #64)
        context.update(
            selectors.standard_agenda_context(
                self.organization,
                may_view_internal=can_view_internal(self.membership),
                approval_item=bool(context["faction_settings"]["auto_create_approval_item"]),
            )
        )
        context["standard_agenda_suggestion"] = services.STANDARD_AGENDA_SUGGESTION
        return context

    def post(self, request, *args, **kwargs):
        """Jede Änderung als Befehl (``apps/work/befehle/fraktion_einstellungen.py``, Issue #1590)."""
        # Mitglieder sehen die Seite nur zur Information
        if not self.darf_verwalten():
            raise PermissionDenied("Fehlende Berechtigung")
        section = request.POST.get("section", "")
        if section in self.SOFORT and self.is_htmx:
            return self._sofort_speichern(request, section)
        # Vorschau „Sitzungsreihe bearbeiten“ (Issue #1071): wie viele Termine sich ändern, ohne zu speichern
        if section == "update_schedule" and "vorschau" in request.POST and self.is_htmx:
            return self._reihe_vorschau(request)
        # Sitzungsreihen + Ausfallregeln (Issue #61) — eigene Formularaktionen
        if section:
            handler = {
                "save_settings": self._save_settings,
                "add_schedule": self._add_schedule,
                "update_schedule_automation": self._update_schedule_automation,
                "update_schedule": self._update_schedule,
                "restore_deleted_date": self._restore_deleted_date,
                "toggle_schedule": self._toggle_schedule,
                "delete_schedule": self._delete_schedule,
                "add_exception": self._add_exception,
                "delete_exception": self._delete_exception,
                "add_rule": self._add_rule,
                "delete_rule": self._delete_rule,
                "add_standard_item": self._add_standard_item,
                "add_standard_suggestion": self._add_standard_suggestion,
                "move_standard_item": self._move_standard_item,
                "delete_standard_item": self._delete_standard_item,
            }.get(section)
            if handler is None:
                messages.error(request, "Ungültige Aktion.")
            else:
                handler(request)
            # Wiederherstellen aus der Liste der Fraktionssitzungen führt dorthin zurück
            if section == "restore_deleted_date" and fraktion_einstellungen.zurueck_zur_liste(request.POST):
                return redirect("work:faction", org_slug=self.organization.slug)
            return redirect("work:organization_faction_settings", org_slug=self.organization.slug)

        # Ohne JavaScript (bisherige Vorlage): das ganze Formular wie bisher
        if self._befehl(request, befehle.EINSTELLEN, fraktion_einstellungen.einstellungen_inhalt(request.POST)):
            messages.success(request, "Einstellungen gespeichert.")
        return redirect("work:organization_faction_settings", org_slug=self.organization.slug)

    def _befehl(self, request, name: str, inhalt: dict[str, Any]) -> Ergebnis | None:
        """
        Befehl für diese Organisation; abgelehnt: der Satz als Fehler, fehlendes Recht wie bisher als 403.
        Liefert das Ergebnis nur bei Erfolg.
        """
        ergebnis = ausfuehren(request, name, inhalt)
        if ergebnis.ok:
            return ergebnis
        if ergebnis.problem is not None and ergebnis.problem.status == 403:
            raise PermissionDenied(ergebnis.meldung)
        messages.error(request, ergebnis.meldung)
        return None

    # -- Sofort speichern (Issue #1071) ------------------------------------

    def _sofort_speichern(self, request, section: str) -> HttpResponse:
        """Ein Abschnitt der neuen Seite speichert per htmx: 204 ohne Meldung, sonst 400 mit dem Grund als Text."""
        if section == "save_settings":
            felder = fraktion_einstellungen.felder_aus(request.POST)
            ergebnis = ausfuehren(
                request, befehle.EINSTELLEN, fraktion_einstellungen.einstellungen_inhalt(request.POST, felder=felder)
            )
        else:
            ergebnis = ausfuehren(request, befehle.AUTOMATIK, fraktion_einstellungen.automatik_inhalt(request.POST))
        if not ergebnis.ok:
            return HttpResponse(ergebnis.meldung, status=400, content_type="text/plain; charset=utf-8")
        return HttpResponse(status=204)

    def _save_settings(self, request):
        felder = fraktion_einstellungen.felder_aus(request.POST)
        inhalt = fraktion_einstellungen.einstellungen_inhalt(request.POST, felder=felder)
        if self._befehl(request, befehle.EINSTELLEN, inhalt):
            messages.success(request, "Einstellungen gespeichert.")

    # -- Sitzungsreihen + Ausfallregeln (Issue #61) -----------------------

    def _add_schedule(self, request):
        inhalt = {
            **fraktion_einstellungen.reihe_inhalt(request.POST),
            **fraktion_einstellungen.automatik_inhalt(request.POST, reihe=False),
        }
        if self._befehl(request, befehle.REIHE_ANLEGEN, inhalt):
            name = fraktion_einstellungen.felder_inhalt(request.POST, name="name")["name"].strip()
            messages.success(request, f"Sitzungsreihe '{name}' angelegt. Termine werden automatisch erzeugt.")

    def _update_schedule_automation(self, request):
        ergebnis = self._befehl(request, befehle.AUTOMATIK, fraktion_einstellungen.automatik_inhalt(request.POST))
        if ergebnis is None:
            return
        schedule = selectors.find_schedule(self.organization, _kennung(request, "schedule_id"))
        message = f"Automatik der Sitzungsreihe '{schedule.name if schedule else ''}' gespeichert."
        if updated := angabe(ergebnis, "updated", 0):
            message += f" Zu- und Absagen bei {updated} kommenden Terminen angepasst."
        messages.success(request, message)

    def _reihe_vorschau(self, request) -> HttpResponse:
        """Satz für den Abschnitt „Sitzungsreihe bearbeiten“: was mit den kommenden Terminen geschieht."""
        try:
            plan = services.plan_schedule_change(self.organization, request.POST)
        except ServiceError as exc:
            html = render_to_string(
                "work/organization/neu/_fraktion_reihe_vorschau.html", {"fehler": str(exc)}, request=request
            )
            return HttpResponse(html)
        html = render_to_string("work/organization/neu/_fraktion_reihe_vorschau.html", {"plan": plan}, request=request)
        return HttpResponse(html)

    def _update_schedule(self, request):
        inhalt = {
            **fraktion_einstellungen.felder_inhalt(request.POST, schedule="schedule_id"),
            **fraktion_einstellungen.reihe_inhalt(request.POST),
            "include_invited": reihe.mit_eingeladenen(request.POST),
        }
        ergebnis = self._befehl(request, befehle.REIHE_AENDERN, inhalt)
        if ergebnis is None:
            return
        schedule = selectors.find_schedule(self.organization, inhalt["schedule"])
        name = schedule.name if schedule else ""
        zahlen = ergebnis.quittung.data if ergebnis.quittung else {}
        if not angabe(ergebnis, "fields"):
            messages.info(request, f"Sitzungsreihe „{name}“: nichts geändert.")
            return
        messages.success(request, f"Sitzungsreihe „{name}“ gespeichert. {reihe.satz_aus(zahlen)}")

    def _restore_deleted_date(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, exception="exception_id")
        ergebnis = self._befehl(request, befehle.TERMIN_WIEDERHERSTELLEN, inhalt)
        if ergebnis is None:
            return
        tag = date.fromisoformat(str(angabe(ergebnis, "date"))).strftime("%d.%m.%Y")
        if angabe(ergebnis, "created", False):
            messages.success(request, f"Termin am {tag} wiederhergestellt. Work hat ihn wieder angelegt.")
        else:
            messages.success(
                request,
                f"Termin am {tag} wiederhergestellt. Work legt ihn jetzt nicht an, weil die Reihe pausiert ist oder "
                "der Termin außerhalb des Vorlaufs liegt.",
            )

    def _toggle_schedule(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, schedule="schedule_id")
        ergebnis = self._befehl(request, befehle.REIHE_UMSCHALTEN, inhalt)
        if ergebnis is None:
            return
        schedule = selectors.find_schedule(self.organization, inhalt["schedule"])
        state = "aktiviert" if angabe(ergebnis, "active", False) else "pausiert"
        messages.success(request, f"Sitzungsreihe '{schedule.name if schedule else ''}' {state}.")

    def _delete_schedule(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, schedule="schedule_id", confirmation="confirmation")
        schedule = selectors.find_schedule(self.organization, _kennung(request, "schedule_id"))
        if self._befehl(request, befehle.REIHE_LOESCHEN, inhalt):
            name = schedule.name if schedule else ""
            messages.success(request, f"Sitzungsreihe „{name}“ gelöscht. Bereits erzeugte Sitzungen bleiben bestehen.")

    def _add_exception(self, request):
        inhalt = {
            **fraktion_einstellungen.felder_inhalt(request.POST, schedule="schedule_id"),
            **fraktion_einstellungen.felder_inhalt(
                request.POST, ohne_leere=True, original_date="original_date", end_date="end_date", reason="reason"
            ),
        }
        ergebnis = self._befehl(request, befehle.AUSNAHME_ANLEGEN, inhalt)
        if ergebnis is None:
            return
        message = "Ausnahmezeitraum gespeichert — Termine im Zeitraum entfallen ersatzlos."
        if cancelled := angabe(ergebnis, "cancelled", 0):
            message += f" {cancelled} schon angelegte Termine entfallen."
        messages.success(request, message)

    def _delete_exception(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, exception="exception_id")
        if self._befehl(request, befehle.AUSNAHME_LOESCHEN, inhalt):
            messages.success(request, "Ausnahme entfernt.")

    def _add_rule(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(
            request.POST, schedule="schedule_id", ris_organization="ris_organization_id"
        )
        ergebnis = self._befehl(request, befehle.REGEL_ANLEGEN, inhalt)
        if ergebnis is None:
            return
        gremium = selectors.find_ris_organization(self.organization, inhalt["ris_organization"])
        message = (
            f"Ausfallregel gespeichert: Nach einer Sitzung von '{gremium.name if gremium else ''}' entfällt die nächste "
            "Fraktionssitzung."
        )
        if cancelled := angabe(ergebnis, "cancelled", 0):
            message += f" {cancelled} schon angelegte Termine entfallen."
        messages.success(request, message)

    def _delete_rule(self, request):
        if self._befehl(
            request, befehle.REGEL_LOESCHEN, fraktion_einstellungen.felder_inhalt(request.POST, rule="rule_id")
        ):
            messages.success(request, "Ausfallregel entfernt.")

    # -- Standard-Tagesordnung (Issue #872) --------------------------------

    def _add_standard_item(self, request):
        inhalt = fraktion_einstellungen.standard_top_inhalt(request.POST)
        if self._befehl(request, befehle.STANDARD_ANLEGEN, inhalt):
            title = inhalt["title"].strip()
            messages.success(
                request,
                f"„{title}“ steht ab sofort auf der Tagesordnung jeder neu angelegten Sitzung. {_STANDARD_AGENDA_SCOPE}",
            )

    def _add_standard_suggestion(self, request):
        ergebnis = self._befehl(request, befehle.STANDARD_VORSCHLAG, {})
        if ergebnis is not None:
            count = angabe(ergebnis, "count", 0)
            messages.success(request, f"{count} Standardpunkte übernommen. {_STANDARD_AGENDA_SCOPE}")

    def _move_standard_item(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, item="item_id", direction="direction")
        self._befehl(request, befehle.STANDARD_VERSCHIEBEN, inhalt)

    def _delete_standard_item(self, request):
        inhalt = fraktion_einstellungen.felder_inhalt(request.POST, item="item_id")
        item = selectors.standard_agenda_item(self.organization, _kennung(request, "item_id"))
        if self._befehl(request, befehle.STANDARD_LOESCHEN, inhalt):
            title = item.title if item else ""
            messages.success(request, f"„{title}“ entfernt. Bereits angelegte Sitzungen behalten ihre TOPs.")


#: Auswahl „Gelöschte Dokumente endgültig löschen nach“ (Issue #1820); leer = nie
PAPIERKORB_WAHL = (("30", "30 Tagen"), ("90", "3 Monaten"), ("", "Nie (nur von Hand)"))


class OrganizationDocumentsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Einstellungen › Dokumente › Übersicht. Im neuen Erscheinungsbild die einzige Übersicht der Dokumente; die
    Dokumenteinstellungen (``document_settings``) leiten seit Issue #1230 hierher weiter. Dazu die Frist des
    Papierkorbs (Issue #1820, Befehl ``work.organization.update_trash_retention``).
    """

    template_name = "work/organization/documents.html"
    neue_vorlage = "work/organization/neu/dokumente.html"
    permission_required = "organization.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "documents"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")
        context.update(selectors.document_settings_context(self.organization))
        # Seit Issue #1230 die einzige Übersicht: dazu der Briefkopf aus den bisherigen Dokumenteinstellungen
        context.update(selectors.letterhead_overview(self.organization))
        tage = self.organization.papierkorb_tage
        context.update(
            {
                "papierkorb_wahl": PAPIERKORB_WAHL,
                "papierkorb_wert": str(tage) if tage else "",
                "papierkorb_text": dict(PAPIERKORB_WAHL).get(str(tage) if tage else "", ""),
                "darf_papierkorb": selectors.permission_checker(self.membership).has_permission(stammdaten.BEARBEITEN),
            }
        )
        return context

    def post(self, request, *args, **kwargs):
        """Frist des Papierkorbs speichern (einziges Formular dieser Seite mit Schreibweg)."""
        if request.POST.get("action") == "update_trash_retention":
            wert = request.POST.get("days", "").strip()
            # Nur die angebotenen Werte werden übersetzt; alles andere lehnt der Befehl ab (422), nie als „nie“
            tage: int | str | None = {"30": 30, "90": 90, "": None}.get(wert, wert)
            ergebnis = ausfuehren(request, stammdaten.PAPIERKORB, {"days": tage})
            if ergebnis.ok:
                messages.success(
                    request,
                    "Gespeichert. Gelöschte Dokumente bleiben im Papierkorb, bis Sie sie von Hand löschen."
                    if tage is None
                    else f"Gespeichert. Gelöschte Dokumente werden nach {dict(PAPIERKORB_WAHL).get(wert, wert)} "
                    "endgültig gelöscht.",
                )
            else:
                messages.error(request, ergebnis.meldung)
        return redirect("work:organization_documents", org_slug=self.organization.slug)
