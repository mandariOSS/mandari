# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Personen in Session: Liste, Detailseite und Formulare.

Anlegen, Ändern, Deaktivieren und Reaktivieren sind Befehle (``apps/session/befehle/personen.py``, Issue #1589): Die
Views prüfen mit demselben Formular, senden den Befehl und melden das Ergebnis. Rechte, Speichern, Ereignisse und das
Zurücksetzen von Genehmigungen nach einem neuen Empfängerkonto liegen beim Befehl.
"""

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import (
    CreateView,
    DetailView,
    ListView,
    UpdateView,
)

from apps.common.feldverschluesselung import sortiert, treffer_im_speicher

from ..befehle import ausfuehren
from ..befehle import mandatskonten as befehle_mandatskonten
from ..befehle import personen as befehle
from ..befehle.personen import SessionPersonForm
from ..models import PERSONENGRUPPEN, SessionEntschaedigungsprofil, SessionPerson
from ..permissions import SessionViewMixin
from ..services import entschaedigung_service, mandatskonten
from ..visibility import meeting_q
from .mandatsrechte import kontext_der_person

# =============================================================================
# PERSONS
# =============================================================================


class PersonListView(SessionViewMixin, ListView):
    """List of persons."""

    model = SessionPerson
    template_name = "session/neu/personen.html"
    context_object_name = "persons"
    paginate_by = 50
    permission_required = "person.sehen"  # Basic access

    def get_queryset(self):
        qs = super().get_queryset()

        # Filter by active status
        if self.request.GET.get("active") != "0":
            qs = qs.filter(is_active=True)

        # Suche wortweise: „Anna Amberg“ und „Amberg, Anna“ finden dieselbe Person – jedes Wort muss in
        # Vorname, Nachname oder (mit dem Recht auf Kontaktdaten) E-Mail vorkommen. Namen und Adresse sind
        # verschlüsselt (#1695): im Speicher
        felder = ["given_name", "family_name"]
        if self.has_permission("person.kontaktdaten_sehen"):
            felder.append("email")
        for word in (self.request.GET.get("q") or "").replace(",", " ").split():
            qs = qs.filter(pk__in=treffer_im_speicher(qs, word, *felder))

        return sortiert(qs, "family_name", "given_name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["can_view_contact"] = self.has_permission("person.kontaktdaten_sehen")
        return context


class PersonDetailView(SessionViewMixin, DetailView):
    """Person detail view."""

    model = SessionPerson
    template_name = "session/neu/person.html"
    context_object_name = "person"
    pk_url_kwarg = "person_id"
    permission_required = "person.sehen"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        person = self.object

        # Memberships
        context["memberships"] = person.memberships.select_related("organization").order_by("-start_date")

        # Recent attendances – Sitzungen nach derselben Ö/NÖ-Regel wie die Sitzungsliste
        context["recent_attendances"] = (
            person.attendances.filter(meeting_q(self.session_permissions, "meeting__"))
            .select_related("meeting__organization")
            .order_by("-meeting__start")[:10]
        )

        # Stand des Mandatskontos mit Einladen, Zurückziehen und Lösen (Issue #1899)
        if self.has_permission("manage_users"):
            context["mandatskonto"] = mandatskonten.zeile(person)
            context["darf_einladen"] = befehle_mandatskonten.darf_einladen(self.session_permissions)
            # Was die Person kraft Mandats sieht, und zugewiesene Einsicht (Issue #761)
            context.update(kontext_der_person(person))

        # Bankdaten nur für Berechtigte entschlüsseln (Sitzungsgeld-Verwaltung)
        context["can_manage_persons"] = self.has_permission("person.bearbeiten")
        context["can_view_contact"] = self.has_permission("person.kontaktdaten_sehen")
        context["can_view_bank_data"] = self.has_permission("person.bankdaten_sehen")
        if context["can_view_bank_data"]:
            context["bank_account_holder"] = person.get_bank_account_holder_decrypted()
            context["bank_iban"] = person.get_bank_iban_decrypted()
            context["bank_bic"] = person.get_bank_bic_decrypted()
        if self.has_permission("sitzungsgeld.erfassen"):
            context.update(self._entschaedigung(person))

        return context

    def _entschaedigung(self, person) -> dict:
        """Entschädigungsprofil mit abgeleiteter Personengruppe (Issue #152), nur mit dem Recht zu Sitzungsgeldern."""
        gruppe, festgelegt = entschaedigung_service.personengruppe(person)
        try:
            profil = person.entschaedigungsprofil
        except ObjectDoesNotExist:
            profil = None
        return {
            "entschaedigung_profil": profil,
            "personengruppe_text": dict(PERSONENGRUPPEN).get(gruppe, gruppe),
            "personengruppe_festgelegt": festgelegt,
            "personengruppen": PERSONENGRUPPEN,
            "verdienstausfall_arten": SessionEntschaedigungsprofil.VERDIENSTAUSFALL_CHOICES,
            "verkehrsmittel_arten": SessionEntschaedigungsprofil.VERKEHRSMITTEL_CHOICES,
        }


class PersonFormMixin:
    """Gemeinsame Logik für Personen-Formulare."""

    model = SessionPerson
    form_class = SessionPersonForm
    template_name = "session/neu/person_formular.html"
    permission_required = "person.bearbeiten"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["show_bank_fields"] = self.has_permission("person.bankdaten_sehen")
        return kwargs

    def get_success_url(self):
        return reverse(
            "session:person_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "person_id": self.object.id,
            },
        )


class PersonCreateView(PersonFormMixin, SessionViewMixin, CreateView):
    """Person anlegen (Issue #27): Formular prüfen, Befehl senden."""

    def form_valid(self, form):
        ergebnis = ausfuehren(self.request, befehle.ANLEGEN, befehle.inhalt_aus_formular(form))
        if not ergebnis.ok:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionPerson.objects.get(pk=ergebnis.quittung.aggregate_id)
        messages.success(self.request, "Person wurde angelegt.")
        return redirect(self.get_success_url())


class PersonUpdateView(PersonFormMixin, SessionViewMixin, UpdateView):
    """Person bearbeiten (Kontaktdaten verschlüsselt, Bankdaten nur für Berechtigte)."""

    pk_url_kwarg = "person_id"

    def form_valid(self, form):
        inhalt = {"person": str(self.object.pk), **befehle.inhalt_aus_formular(form)}
        ergebnis = ausfuehren(self.request, befehle.AENDERN, inhalt)
        if not ergebnis.ok:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object.refresh_from_db()
        messages.success(self.request, "Person wurde aktualisiert.")
        verfallen = ergebnis.quittung.data.get("reset_approvals", 0)
        if verfallen:
            messages.warning(
                self.request,
                f"Das Empfängerkonto wurde geändert: {verfallen} bereits genehmigte Auszahlung(en) an "
                f"{self.object.display_name} stehen wieder auf „Ausstehend“ und müssen von einer anderen Person "
                "erneut genehmigt werden.",
            )
        return redirect(self.get_success_url())


class PersonDeactivateView(SessionViewMixin, View):
    """Person deaktivieren/reaktivieren (statt Löschen — Historie bleibt)."""

    permission_required = "person.bearbeiten"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, person_id):
        person = SessionPerson.objects.filter(pk=person_id, tenant=self.session_tenant).first()
        if person is None:
            messages.error(request, befehle.UNBEKANNT)
            return redirect("session:persons", tenant_slug=tenant_slug)
        befehl = befehle.REAKTIVIEREN if not person.is_active else befehle.DEAKTIVIEREN
        ergebnis = ausfuehren(request, befehl, {"person": str(person.pk)})
        if ergebnis.ok:
            state = "reaktiviert" if befehl == befehle.REAKTIVIEREN else "deaktiviert"
            messages.success(request, f"{person.display_name} wurde {state}.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:person_detail", tenant_slug=tenant_slug, person_id=person.id)
