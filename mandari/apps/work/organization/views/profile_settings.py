# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil: Benachrichtigungseinstellungen und Abwesenheiten.

Speichern, Eintragen und Stornieren sind Befehle (``apps/work/befehle/profil.py``, Issue #1590).
"""

from typing import Any

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, profil
from apps.work.befehle import push as push_befehle
from apps.work.notifications import push
from apps.work.notifications.models import (
    BEREICHE,
    EIGENER_MAILWEG,
    PREFERENCE_CATEGORIES,
    NotificationType,
    preference_hint,
)
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors, services


class ProfileNotificationsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Notification preferences within profile tabs."""

    template_name = "work/profile/notifications.html"
    neue_vorlage = "work/profile/neu/benachrichtigungen.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = None
        context["active_tab"] = "notifications"

        prefs = services.ensure_notification_preferences(self.membership)
        context["preferences"] = prefs

        # Eine Auswahl statt Schalter und Häufigkeit (Issue #1987); „nie“ heißt aus
        context["email_wahl"] = (
            "never" if not prefs.email_enabled or prefs.email_digest == "never" else prefs.email_digest
        )
        type_lookup = dict(NotificationType.choices)
        context["notification_types"] = [
            {
                "value": val,
                "label": type_lookup[val],
                # Die gespeicherte Wahl: Bei ausgeschalteten E-Mails zeigte die Seite sonst alle Arten als abgewählt, und
                # Speichern schaltete sie wirklich ab
                "in_app_enabled": prefs.gewaehlt(val, "in_app"),
                "email_enabled": prefs.gewaehlt(val, "email"),
                "push_enabled": prefs.gewaehlt(val, "push"),
                "eigener_mailweg": val in EIGENER_MAILWEG,
                "category": category_name,
                "hint": preference_hint(val),
            }
            # Einzige Quelle für angezeigte und gespeicherte Arten (Issue #423)
            for category_name, type_values in PREFERENCE_CATEGORIES.items()
            for val in type_values
            if val in type_lookup
        ]
        # Registrierungsanfragen lassen sich nicht abschalten; das betrifft nur, wer sie entscheiden darf
        context["darf_freischalten"] = self.has_permission("members.invite")
        context["bereiche"] = [
            {
                "schluessel": schluessel,
                "titel": titel,
                "inhalt": inhalt,
                "arten": [art for art in context["notification_types"] if art["category"] == schluessel],
            }
            for schluessel, (titel, inhalt) in BEREICHE.items()
        ]
        # Push-Mitteilungen (Issue #1987): dieses Gerät fragt die Seite selbst ab, die übrigen stehen in der Liste
        context["push_aktiv"] = push.aktiv()
        if context["push_aktiv"]:
            sitzung = self.request.session.session_key
            context["push_andere"] = [g for g in push.geraete(self.request.user) if g.sitzung.session_key != sitzung]
        return context

    def post(self, request, *args, **kwargs):
        """Benachrichtigungen speichern: alle angezeigten Arten (nicht angekreuzt heißt aus). Oder ein Gerät entfernen."""
        if request.POST.get("geraet_entfernen"):
            ergebnis = ausfuehren(request, push_befehle.ENTFERNEN, {"device": request.POST["geraet_entfernen"]})
            # 404: schon entfernt, etwa in einem anderen Tab
            if ergebnis.ok or (ergebnis.problem is not None and ergebnis.problem.status == 404):
                messages.success(request, "Das Gerät bekommt keine Mitteilungen mehr.")
            else:
                messages.error(request, ergebnis.meldung)
            return redirect("work:profile_notifications", org_slug=self.organization.slug)
        inhalt = services.notification_preferences_from_form(request.POST)
        ergebnis = ausfuehren(request, profil.BENACHRICHTIGUNGEN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Benachrichtigungseinstellungen gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:profile_notifications", org_slug=self.organization.slug)


class ProfileAbsenceView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Absence management within profile tabs."""

    template_name = "work/profile/absence.html"
    neue_vorlage = "work/profile/neu/abwesenheit.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = None
        context["active_tab"] = "absence"
        context.update(selectors.absence_context(self.organization, self.membership, timezone.now().date()))
        context["available_deputies"] = sortiert(
            selectors.available_deputies(self.organization, self.membership), "user__first_name", "user__last_name"
        )
        return context

    def post(self, request, *args, **kwargs):
        """Abwesenheit eintragen oder stornieren."""
        action = request.POST.get("action")
        if action == "create_absence":
            ergebnis = ausfuehren(request, profil.ABWESENHEIT, self._absence_input(request))
            erfolg = "Abwesenheit eingetragen."
        elif action == "cancel_absence":
            inhalt = {"absence": request.POST.get("absence_id", "")}
            ergebnis = ausfuehren(request, profil.ABWESENHEIT_STORNIEREN, inhalt)
            erfolg = "Abwesenheit storniert."
        else:
            return redirect("work:profile_absence", org_slug=self.organization.slug)
        if ergebnis.problem is not None and ergebnis.problem.status == 404:
            # Fremde oder unbekannte Abwesenheit: wie bisher die Seite „nicht gefunden“
            raise Http404(ergebnis.meldung)
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:profile_absence", org_slug=self.organization.slug)

    @staticmethod
    def _absence_input(request) -> dict[str, Any]:
        """Formular in der Form des Vertrags; leere Felder fehlen (der Dienst nennt, was nötig ist)."""
        inhalt: dict[str, Any] = {
            "reason": request.POST.get("reason", "").strip(),
            "auto_decline_meetings": request.POST.get("auto_decline_meetings") == "on",
            "notify_deputy": request.POST.get("notify_deputy") == "on",
        }
        for feld, name in (("start_date", "start_date"), ("end_date", "end_date"), ("deputy", "deputy_id")):
            wert = request.POST.get(name, "").strip()
            if wert:
                inhalt[feld] = wert
        return inhalt
