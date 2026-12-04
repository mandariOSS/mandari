# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen „Sitzungsformate“ (Issue #138): Landesprofil und Nachweis der örtlichen Rechtsgrundlage.

Der Mandant wählt sein Land (Kommunalverfassungsrecht für hybride und digitale Sitzungen) und weist die
Regelung in Hauptsatzung bzw. Geschäftsordnung mit Datum und Fundstelle nach. Ohne Landesprofil sind nur
Präsenzsitzungen möglich. Jede Änderung wird im Audit-Log festgehalten.

Gespeichert wird über die Befehle ``session.tenant.save_meeting_formats`` und ``session.body.save_local_rules``
(Issue #1589); die Formulare lesen nur die Eingaben, die Regeln (Nachweise nur vollständig, Notlagenbeschluss nach dem
Landesrecht) prüft der Befehl.

Seit Issue #757 zeigt die Seite das Sitzungsrecht des Landes in der Fassung zu einem Stichtag (``?stichtag=``,
Standard heute) und führt zum **Ortsrecht** je Körperschaft (Hauptsatzung und Geschäftsordnung,
``BodyLocalRulesView``).
"""

from __future__ import annotations

from datetime import date
from functools import cached_property
from typing import Any, cast

from django import forms
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from ..befehle import ausfuehren
from ..befehle import sitzungen as befehle
from ..models import SessionBody, SessionStateProfile, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import body_service, meeting_format_service, state_law_service
from ..services.state_law_service import LocalRules

MAX_REGISTRATION_DAYS = 30


class MeetingFormatSettingsForm(forms.ModelForm):  # type: ignore[type-arg]
    """Landesprofil und Nachweis; Art, Datum und Fundstelle nur gemeinsam (prüft der Befehl)."""

    class Meta:
        model = SessionTenant
        fields = list(befehle.SITZUNGSFORMAT_FELDER)
        widgets = {"hybrid_basis_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        profile_field = cast(Any, self.fields["state_profile"])
        profile_field.queryset = SessionStateProfile.objects.order_by("name")
        profile_field.empty_label = "Kein Landesprofil (nur Präsenzsitzungen)"
        kind_field = cast(Any, self.fields["hybrid_basis_kind"])
        kind_field.choices = [("", "Kein Nachweis"), *[choice for choice in kind_field.choices if choice[0]]]

    def clean_hybrid_basis_reference(self) -> str:
        return str(self.cleaned_data.get("hybrid_basis_reference") or "").strip()

    def clean_digital_public_registration_days(self) -> int | None:
        days: int | None = self.cleaned_data.get("digital_public_registration_days")
        if days is not None and days > MAX_REGISTRATION_DAYS:
            raise forms.ValidationError(f"Höchstens {MAX_REGISTRATION_DAYS} Tage.")
        return days

    def inhalt(self) -> dict[str, Any]:
        """Eingaben in der Form des Vertrags ``session.tenant.save_meeting_formats``."""
        daten = self.cleaned_data
        profil = daten.get("state_profile")
        tag = daten.get("hybrid_basis_date")
        return {
            "state_profile": profil.pk if profil is not None else None,
            "hybrid_basis_kind": daten.get("hybrid_basis_kind") or "",
            "hybrid_basis_date": tag.isoformat() if tag else None,
            "hybrid_basis_reference": daten.get("hybrid_basis_reference") or "",
            "digital_public_registration_days": daten.get("digital_public_registration_days"),
        }


class MeetingFormatSettingsView(SessionViewMixin, TemplateView):
    """Landesprofil wählen, Rechtsgrundlage nachweisen, Rechtslage des Landes mit Quellen anzeigen."""

    template_name = "session/settings/meeting_formats.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/sitzungsformate.html"]
            if neues_design(self.session_tenant)
            else [self.template_name]
        )

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def _stichtag(self) -> date | None:
        """Stichtag der Rechtsübersicht aus ``?stichtag=JJJJ-MM-TT``; ungültig oder leer: heute."""
        raw = self.request.GET.get("stichtag", "")
        try:
            return date.fromisoformat(raw) if raw else None
        except ValueError:
            return None

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        context.setdefault("form", MeetingFormatSettingsForm(instance=self.tenant))
        context["profile"] = self.tenant.state_profile
        if self.tenant.state_profile is not None:
            # Sitzungsrecht in der Fassung zum Stichtag (Issue #757)
            context["law"] = state_law_service.effective(self.tenant.state_profile, self._stichtag())
            context["law_versions"] = state_law_service.versions(self.tenant.state_profile)
            # Hinweis am Nachweis der Hauptsatzungsregel (z. B. Zweidrittelmehrheit, § 64 Abs. 3 Satz 4 NKomVG)
            # nach dem heute geltenden Recht, unabhängig vom Stichtag der Rechtsübersicht
            context["basis_hint"] = state_law_service.effective(self.tenant.state_profile).entries.get(
                "remote_basis_hint"
            )
        # Je Körperschaft: Ortsrecht und Warnung vor dem Ablauf eines Notlagenbeschlusses
        context["local_rules"] = []
        for body in body_service.rangfolge(body_service.bodies(self.tenant, include_inactive=False)):
            rules = LocalRules.of(body)
            context["local_rules"].append((body, rules, state_law_service.emergency_warning(rules)))
        # Ausgenommene Ausschussarten (z. B. NRW): Welche Gremien sind eingeordnet, welche nicht?
        context["committee_kinds"] = meeting_format_service.committee_kind_overview(self.tenant)
        context["can_manage_organizations"] = cast(Any, self).has_permission("manage_organizations")
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        tenant = self.tenant
        form = MeetingFormatSettingsForm(request.POST, instance=tenant)
        if form.is_valid():
            # Speichern und Prüfprotokoll (alter und neuer Wert je Feld) übernimmt der Befehl
            ergebnis = ausfuehren(request, befehle.SITZUNGSFORMATE, form.inhalt())
            if ergebnis.ok:
                messages.success(request, "Einstellungen zu Sitzungsformaten gespeichert.")
                return redirect("session:settings_meeting_formats", tenant_slug=tenant.slug)
            ergebnis.in_formular(form, regeln_am_feld=True)
        return self.render_to_response(self.get_context_data(form=form))


# =============================================================================
# Ortsrecht je Körperschaft (Issue #757)
# =============================================================================

_DAYS: dict[str, Any] = {"min_value": 0, "max_value": state_law_service.MAX_DAYS, "required": False}


class LocalRulesForm(forms.Form):
    """
    Hauptsatzung und Geschäftsordnung einer Körperschaft. Nachweise nur vollständig (Datum und Fundstelle);
    der Notlagenbeschluss mit Datum und Ablauf, höchstens so lange, wie das Landesrecht erlaubt.
    """

    remote_per_invitation = forms.BooleanField(label="Zuschaltung je Ladung zulassen", required=False)
    remote_public_only = forms.BooleanField(label="Zuschaltung nur in öffentlichen Sitzungen", required=False)
    recording_date = forms.DateField(label="Bild- und Tonaufnahmen: Hauptsatzung vom", required=False)
    recording_reference = forms.CharField(label="Fundstelle", required=False, max_length=255)
    video_public_date = forms.DateField(label="Öffentlichkeit per Video: Hauptsatzung vom", required=False)
    video_public_reference = forms.CharField(label="Fundstelle", required=False, max_length=255)
    emergency_date = forms.DateField(label="Notlagenbeschluss vom", required=False)
    emergency_until = forms.DateField(label="gilt bis", required=False)
    emergency_reference = forms.CharField(label="Fundstelle", required=False, max_length=255)
    rules_date = forms.DateField(label="Geschäftsordnung vom", required=False)
    rules_reference = forms.CharField(label="Fundstelle", required=False, max_length=255)
    invitation_days = forms.IntegerField(label="Ladungsfrist (Tage)", **_DAYS)
    invitation_day_kind = forms.ChoiceField(
        label="Zählweise", choices=state_law_service.DAY_KIND_CHOICES, required=False
    )
    deadline_start = forms.ChoiceField(
        label="Fristbeginn", choices=state_law_service.DEADLINE_START_CHOICES, required=False
    )
    urgent_days = forms.IntegerField(label="Ladungsfrist im Eilfall (Tage)", **_DAYS)
    urgent_notice = forms.CharField(label="Pflichthinweis in der Ladung im Eilfall", required=False, max_length=500)
    motion_days = forms.IntegerField(label="Antragsfrist (Tage vor der Sitzung)", **_DAYS)
    question_days = forms.IntegerField(label="Frist für Anfragen (Tage vor der Sitzung)", **_DAYS)
    minutes_signers = forms.CharField(label="Unterzeichnende der Niederschrift", required=False, max_length=500)
    voting_methods = forms.CharField(label="Abstimmungsarten", required=False, max_length=500)
    committees_public = forms.ChoiceField(
        label="Ausschüsse tagen", choices=state_law_service.COMMITTEE_PUBLICITY_CHOICES, required=False
    )
    residents_questions_minutes = forms.IntegerField(label="Einwohnerfragestunde (Minuten)", **_DAYS)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        for name in LocalRules.TEXT_FIELDS:
            cleaned[name] = str(cleaned.get(name) or "").strip()
        return cleaned

    def inhalt(self, body: SessionBody) -> dict[str, Any]:
        """
        Eingaben in der Form des Vertrags ``session.body.save_local_rules``; die Regeln (Nachweise nur vollständig,
        Notlagenbeschluss nach dem Landesrecht) prüft der Befehl.
        """
        inhalt: dict[str, Any] = {"body": str(body.pk)}
        for name, value in self.cleaned_data.items():
            inhalt[name] = value.isoformat() if isinstance(value, date) else value
        return inhalt


def _initial(rules: LocalRules) -> dict[str, Any]:
    """Vorbelegung; Datumsangaben als ISO-Text, damit das Datumsfeld des Browsers sie anzeigt."""
    initial = {name: getattr(rules, name) for name in LocalRulesForm.base_fields}
    return {name: value.isoformat() if isinstance(value, date) else value for name, value in initial.items()}


class BodyLocalRulesView(SessionViewMixin, TemplateView):
    """Ortsrecht einer Körperschaft pflegen (Recht „Einstellungen verwalten“); Änderungen im Prüfprotokoll."""

    template_name = "session/settings/local_rules.html"
    permission_required = "manage_settings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 2b); die bisherige Seite bleibt unverändert
        return (
            ["session/neu/einstellungen/ortsrecht.html"] if neues_design(self.session_tenant) else [self.template_name]
        )

    @cached_property
    def body(self) -> SessionBody:
        return get_object_or_404(SessionBody, pk=self.kwargs["body_id"], tenant=self.session_tenant)

    @cached_property
    def law(self) -> Any:
        profile = cast(SessionTenant, self.session_tenant).state_profile
        return state_law_service.effective(profile) if profile is not None else None

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        rules = LocalRules.of(self.body)
        context.setdefault("form", LocalRulesForm(initial=_initial(rules)))
        context["body"] = self.body
        context["law"] = self.law
        context["emergency_warning"] = state_law_service.emergency_warning(rules)
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = LocalRulesForm(request.POST)
        body = self.body
        if form.is_valid():
            # Speichern und Prüfprotokoll (je geänderte Regel) übernimmt der Befehl
            ergebnis = ausfuehren(request, befehle.ORTSRECHT, form.inhalt(body))
            if ergebnis.ok:
                messages.success(request, f"Ortsrecht für „{body.name}“ gespeichert.")
                return redirect("session:settings_local_rules", tenant_slug=body.tenant.slug, body_id=body.pk)
            ergebnis.in_formular(form, regeln_am_feld=True)
        return self.render_to_response(self.get_context_data(form=form))
