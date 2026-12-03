# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ratsfraktionen, Koalition und Verwaltungskontakte verwalten.

Im neuen Erscheinungsbild haben die Verwaltungskontakte seit Issue #1230 eine eigene Unterseite
(Einstellungen › Rat und Verwaltung › Verwaltungskontakte). Die Seite der Ratsfraktionen nimmt ihre Aktionen weiter an,
weil das bisherige Erscheinungsbild (``work/organization/parties.html``) sie dort zeigt.

Jede Änderung ist ein Befehl (``apps/work/befehle/rat_verwaltung.py``, Issue #1590): Die Views lesen nur das Formular,
rufen den Befehl und zeigen die Meldung wie bisher.
"""

from collections.abc import Callable
from typing import Any

from django.contrib import messages
from django.http import HttpRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.params import int_param
from apps.work.befehle import ausfuehren, rat_verwaltung
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors

#: Aktion des Formulars -> (Befehl, Inhalt, Meldung bei Erfolg); ``None``: nichts zu tun
Aktion = Callable[[HttpRequest], "tuple[str, dict[str, Any], str] | None"]


class _KontakteMixin:
    """Verwaltungskontakte anlegen und entfernen; gemeinsame Ausführung der Formular-Aktionen (``action``)."""

    organization: Any

    def _aktion_ausfuehren(self, request, aktionen: dict[str, Aktion]) -> None:
        aktion = aktionen.get(request.POST.get("action", ""))
        auftrag = aktion(request) if aktion is not None else None
        if auftrag is None:
            return
        name, inhalt, erfolg = auftrag
        ergebnis = ausfuehren(request, name, inhalt)
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)

    @staticmethod
    def _add_admin_contact(request) -> tuple[str, dict[str, Any], str]:
        label = request.POST.get("contact_label", "").strip()
        inhalt = {"label": label, "email": request.POST.get("contact_email", "").strip()}
        return rat_verwaltung.KONTAKT_ANLEGEN, inhalt, f"Kontakt '{label}' hinzugefügt."

    @staticmethod
    def _delete_admin_contact(request) -> tuple[str, dict[str, Any], str]:
        inhalt = {"administration_contact": request.POST.get("contact_id", "")}
        return rat_verwaltung.KONTAKT_LOESCHEN, inhalt, "Kontakt entfernt."


class CouncilPartyListView(_KontakteMixin, NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Ratsfraktionen, Koalition und (im bisherigen Erscheinungsbild) Verwaltungskontakte verwalten."""

    template_name = "work/organization/parties.html"
    neue_vorlage = "work/organization/neu/ratsfraktionen.html"
    permission_required = "organization.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "parties"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")

        parties = selectors.council_parties(self.organization)
        context["parties"] = parties
        context["coalition_parties"] = [partei for partei in parties if partei.is_coalition_member]
        context["other_parties"] = [partei for partei in parties if not partei.is_coalition_member]
        context["admin_contacts"] = selectors.admin_contacts(self.organization)
        context["coalition_name"] = self.organization.coalition_name
        return context

    def post(self, request, *args, **kwargs):
        self._aktion_ausfuehren(
            request,
            {
                "update_coalition": self._update_coalition,
                "add_admin_contact": self._add_admin_contact,
                "delete_admin_contact": self._delete_admin_contact,
                "add_party": self._add_party,
                "update_party": self._update_party,
                "delete_party": self._delete_party,
            },
        )
        return redirect("work:council_parties", org_slug=self.organization.slug)

    @staticmethod
    def _party_input(request) -> dict[str, Any]:
        """Formularfelder einer Ratsfraktion in der Form des Vertrags."""
        return {
            "name": request.POST.get("name", "").strip(),
            "short_name": request.POST.get("short_name", "").strip(),
            "email": request.POST.get("email", "").strip(),
            "contact_name": request.POST.get("contact_name", "").strip(),
            "contact_phone": request.POST.get("contact_phone", "").strip(),
            "color": request.POST.get("color", "#6b7280").strip(),
            "is_coalition_member": request.POST.get("is_coalition_member") == "on",
            "coalition_order": int_param(request.POST.get("coalition_order"), 0, minimum=-(10**6), maximum=10**6),
        }

    @staticmethod
    def _update_coalition(request) -> tuple[str, dict[str, Any], str]:
        inhalt = {"coalition_name": request.POST.get("coalition_name", "").strip()}
        return rat_verwaltung.KOALITION, inhalt, "Koalitionsname gespeichert."

    def _add_party(self, request) -> tuple[str, dict[str, Any], str]:
        inhalt = self._party_input(request)
        return rat_verwaltung.FRAKTION_ANLEGEN, inhalt, f"Fraktion '{inhalt['name']}' hinzugefügt."

    def _update_party(self, request) -> tuple[str, dict[str, Any], str] | None:
        party = selectors.find_party(self.organization, request.POST.get("party_id"))
        if party is None:
            return None
        inhalt = {
            "council_party": str(party.pk),
            **self._party_input(request),
            "is_active": request.POST.get("is_active") == "on",
        }
        return rat_verwaltung.FRAKTION_AENDERN, inhalt, f"Fraktion '{inhalt['name']}' aktualisiert."

    def _delete_party(self, request) -> tuple[str, dict[str, Any], str] | None:
        party = selectors.find_party(self.organization, request.POST.get("party_id"))
        if party is None:
            return None
        return rat_verwaltung.FRAKTION_LOESCHEN, {"council_party": str(party.pk)}, f"Fraktion '{party.name}' gelöscht."


class AdministrationContactListView(_KontakteMixin, NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Einstellungen › Rat und Verwaltung › Verwaltungskontakte (Issue #1230): Empfänger von Anträgen, die ohne mandari
    Session per E-Mail an die Verwaltung gehen. Im bisherigen Erscheinungsbild stehen die Kontakte auf der Seite der
    Ratsfraktionen; die Adresse leitet dann dorthin weiter.
    """

    template_name = "work/organization/parties.html"
    neue_vorlage = "work/organization/neu/verwaltungskontakte.html"
    permission_required = "organization.edit"

    def get(self, request, *args, **kwargs):
        if not self.neue_ansicht():
            return redirect(self._seite_der_ratsfraktionen(request))
        return super().get(request, *args, **kwargs)

    def _seite_der_ratsfraktionen(self, request: HttpRequest) -> str:
        """
        Seite der Ratsfraktionen mit der Abfrage dieser Anfrage (etwa ``?ansicht=bisher``). Das Ziel ist immer eine
        benannte Route; die Abfrage kommt nur dazu, solange das Ergebnis ein relatives Ziel auf dem eigenen Host bleibt.
        """
        ziel = reverse("work:council_parties", kwargs={"org_slug": self.organization.slug})
        abfrage = request.GET.urlencode()
        if not abfrage:
            return ziel
        mit_abfrage = f"{ziel}?{abfrage}"
        if url_has_allowed_host_and_scheme(
            mit_abfrage, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return mit_abfrage
        return ziel

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["admin_contacts"] = selectors.admin_contacts(self.organization)
        return context

    def post(self, request, *args, **kwargs):
        self._aktion_ausfuehren(
            request,
            {"add_admin_contact": self._add_admin_contact, "delete_admin_contact": self._delete_admin_contact},
        )
        return redirect("work:organization_admin_contacts", org_slug=self.organization.slug)
