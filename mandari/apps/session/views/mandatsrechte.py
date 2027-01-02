# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rechte aus dem Mandat (Issue #761): Regeln je Körperschaft in den Einstellungen, zugewiesene Einsicht an der Person.

Geschrieben wird nur über die Befehle ``session.mandate_rules.save``, ``session.mandate_api.save`` und
``session.mandate_access.*``; die Regel selbst steht in ``rechte/mandat.py``.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final, cast

from django import forms
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren
from ..befehle import mandatsrechte as befehle
from ..models import SessionBody, SessionOrganization, SessionPerson, SessionTenant
from ..permissions import SessionViewMixin
from ..rechte import mandat
from ..services import body_service, mandatsrechte

#: Stufen in Worten
STUFEN: Final = {
    mandat.UNTERLAGEN: "Tagesordnung und Unterlagen",
    mandat.TAGESORDNUNG: "Nur Ladung und Tagesordnung",
    mandat.KEINE: "Nichts Nichtöffentliches",
}
_JA_NEIN: Final = {"ja": True, "nein": False, "": None}
_AUSNAHME: Final = "ausnahme-"


def _stufenwahl(leer: str) -> list[tuple[str, str]]:
    return [("", leer), *STUFEN.items()]


class MandateRulesForm(forms.Form):
    """Regeln einer Körperschaft; die leere Auswahl nennt, was dann gilt (Vorgabe des Landes)."""

    committees = forms.ChoiceField(label="Ausschüsse und Hauptausschuss", required=False)
    special_committees = forms.ChoiceField(label="Ausschüsse nach besonderen Rechtsvorschriften", required=False)
    local_councils = forms.ChoiceField(label="Ortsräte und Stadtbezirksräte", required=False)
    advisory_non_public = forms.ChoiceField(
        label="Beratende Mitglieder und Grundmandate sehen Unterlagen ihres Gremiums", required=False
    )
    faction_chair = forms.ChoiceField(
        label="Fraktionsvorsitz sieht Gremien, in denen die Fraktion vertreten ist", required=False
    )
    grace_days = forms.IntegerField(
        label="Unterlagen nach Mandatsende (Tage)", required=False, min_value=0, max_value=365
    )
    substitute_days = forms.IntegerField(
        label="Unterlagen nach einer Vertretung (Tage)", required=False, min_value=0, max_value=365
    )

    def __init__(self, *args: Any, vorgabe: mandat.Regeln, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        felder: Any = self.fields
        for name, wert in (
            ("committees", vorgabe.ausschuesse),
            ("special_committees", vorgabe.sonderausschuesse),
            ("local_councils", vorgabe.ortsraete),
        ):
            felder[name].choices = _stufenwahl(f"Vorgabe ({STUFEN[wert]})")
        for name, zutreffend in (
            ("advisory_non_public", vorgabe.beratende_noe),
            ("faction_chair", vorgabe.fraktionsvorsitz),
        ):
            felder[name].choices = [("", f"Vorgabe ({'Ja' if zutreffend else 'Nein'})"), ("ja", "Ja"), ("nein", "Nein")]

    def inhalt(self, body: SessionBody, ausnahmen: dict[str, str]) -> dict[str, Any]:
        """Eingaben in der Form des Vertrags ``session.mandate_rules.save``."""
        daten = self.cleaned_data
        return {
            "body": str(body.pk),
            "committees": daten["committees"],
            "special_committees": daten["special_committees"],
            "local_councils": daten["local_councils"],
            "advisory_non_public": _JA_NEIN[daten["advisory_non_public"]],
            "faction_chair": _JA_NEIN[daten["faction_chair"]],
            "grace_days": daten["grace_days"],
            "substitute_days": daten["substitute_days"],
            "exceptions": [{"organization": k, "access": stufe} for k, stufe in sorted(ausnahmen.items())],
        }


def _wahrheit(wert: bool | None) -> str:
    return "" if wert is None else "ja" if wert else "nein"


class MandateRulesView(SessionViewMixin, TemplateView):
    """
    Einstellungen › Benutzer und Rechte › Mandatsrechte: je Körperschaft, was Mandatstragende anderer Gremien sehen.
    Zwei Formulare: die Regeln (``body``) und der Abruf über Anwendungen (``anwendungen``).
    """

    template_name = "session/neu/einstellungen/mandatsrechte.html"
    permission_required = "manage_settings"

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    @cached_property
    def koerperschaften(self) -> list[SessionBody]:
        return list(body_service.rangfolge(body_service.bodies(self.tenant)))

    @cached_property
    def body(self) -> SessionBody:
        """Gewählte Körperschaft (``?koerperschaft=<kurzname>``), sonst die Standardkörperschaft."""
        kurzname = self.request.GET.get("koerperschaft", "")
        treffer = next((body for body in self.koerperschaften if body.slug == kurzname), None)
        return treffer or next((b for b in self.koerperschaften if b.is_default), self.koerperschaften[0])

    @cached_property
    def vorgabe(self) -> mandat.Regeln:
        return mandat.vorgabe(self.tenant)

    @cached_property
    def gremien(self) -> list[SessionOrganization]:
        """
        Gremien mit möglicher Ausnahme. Den Rat selbst nur, wenn er schon eine hat oder es mehrere gibt: Seine
        Mitglieder sehen ihn immer.
        """
        bestand = sortiert(befehle.gremien_der_koerperschaft(self.tenant, self.body), "name")
        raete = sum(gremium.organization_type == "council" for gremium in bestand)
        return [g for g in bestand if g.organization_type != "council" or raete > 1 or g.mandate_access]

    def _adresse(self) -> str:
        ziel = reverse("session:settings_mandate_rules", kwargs={"tenant_slug": self.tenant.slug})
        return ziel if self.body.is_default else f"{ziel}?koerperschaft={self.body.slug}"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        body = self.body
        context.setdefault(
            "form",
            MandateRulesForm(
                vorgabe=self.vorgabe,
                initial={
                    "committees": body.mandate_committees,
                    "special_committees": body.mandate_special_committees,
                    "local_councils": body.mandate_local_councils,
                    "advisory_non_public": _wahrheit(body.mandate_advisory_non_public),
                    "faction_chair": _wahrheit(body.mandate_faction_chair),
                    "grace_days": body.mandate_grace_days,
                    "substitute_days": body.mandate_substitute_days,
                },
            ),
        )
        context["koerperschaften"] = self.koerperschaften
        context["body"] = body
        context["vorgabe"] = self.vorgabe
        profil = self.tenant.state_profile
        context["land"] = profil.name if profil is not None and profil.code in mandat.VORGABEN else ""
        gewaehlt = context.get("ausnahmen")
        context["gremien"] = [
            (gremium, gewaehlt.get(str(gremium.pk), "") if gewaehlt is not None else gremium.mandate_access)
            for gremium in self.gremien
        ]
        context["mit_ausnahmen"] = any(stufe for _, stufe in context["gremien"])
        context["stufen"] = _stufenwahl("Wie oben festgelegt")
        context["darf_festlegen"] = befehle.sieht_alles_noe(self.session_permissions)
        context["ohne_noe"] = befehle.OHNE_NOE
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if "anwendungen" in request.POST:
            return self._anwendungen(request)
        form = MandateRulesForm(request.POST, vorgabe=self.vorgabe)
        ausnahmen = {
            str(gremium.pk): request.POST[feld]
            for gremium in self.gremien
            if request.POST.get(feld := f"{_AUSNAHME}{gremium.pk}") in STUFEN
        }
        if form.is_valid():
            ergebnis = ausfuehren(request, befehle.REGELN, form.inhalt(self.body, ausnahmen))
            if ergebnis.ok:
                messages.success(request, "Mandatsrechte gespeichert. Sie gelten ab sofort.")
                return redirect(self._adresse())
            ergebnis.in_formular(form, regeln_am_feld=True)
        return self.render_to_response(self.get_context_data(form=form, ausnahmen=ausnahmen))

    def _anwendungen(self, request: HttpRequest) -> HttpResponse:
        aktiv = request.POST["anwendungen"] == "1"
        ergebnis = ausfuehren(request, befehle.ANWENDUNGEN, {"active": aktiv})
        if ergebnis.ok:
            messages.success(
                request,
                "Mandatstragende dürfen jetzt freigegebene Anwendungen nutzen."
                if aktiv
                else "Der Abruf über Anwendungen ist für Mandatskonten gesperrt.",
            )
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(self._adresse())


def kontext_der_person(person: SessionPerson) -> dict[str, Any]:
    """Rechte aus dem Mandat und zugewiesene Einsicht für die Seite der Person (nur mit „Benutzer verwalten“)."""
    return {
        "mandatsrechte": mandatsrechte.in_worten(person, STUFEN),
        "einsichten": mandatsrechte.laufende_einsichten(person),
    }


class MandateAccessForm(forms.Form):
    """Befristete Einsicht für eine Person ohne Mandat; die Regeln zum Zeitraum prüft der Befehl."""

    organizations = forms.ModelMultipleChoiceField(
        label="Gremien",
        queryset=SessionOrganization.objects.none(),
        error_messages={"required": "Bitte mindestens ein Gremium auswählen."},
    )
    valid_from = forms.DateField(label="Von")
    valid_until = forms.DateField(label="Bis")
    obligation_date = forms.DateField(label="Zur Verschwiegenheit verpflichtet am")
    obligation_evidence = forms.CharField(label="Nachweis der Verpflichtung", max_length=255)

    def __init__(self, *args: Any, tenant: SessionTenant, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        feld: Any = self.fields["organizations"]
        feld.queryset = SessionOrganization.objects.filter(tenant=tenant, is_active=True).exclude(
            organization_type__in=befehle.OHNE_EINSICHT
        )

    def inhalt(self, person: SessionPerson) -> dict[str, Any]:
        """Eingaben in der Form des Vertrags ``session.mandate_access.create``."""
        daten = self.cleaned_data
        inhalt: dict[str, Any] = {
            "person": str(person.pk),
            "organizations": sorted(str(gremium.pk) for gremium in daten["organizations"]),
            "obligation_evidence": daten["obligation_evidence"],
        }
        for name in ("valid_from", "valid_until", "obligation_date"):
            inhalt[name] = cast(date, daten[name]).isoformat()
        return inhalt


class PersonAccessView(SessionViewMixin, TemplateView):
    """
    Einsicht für eine Person ohne Mandat zuweisen; mit ``access`` im Formular hebt derselbe Weg eine zugewiesene
    Einsicht dieser Person auf.
    """

    template_name = "session/neu/einsicht_zuweisen.html"
    permission_required = "konto.rollen_verwalten"

    @cached_property
    def person(self) -> SessionPerson:
        return get_object_or_404(SessionPerson, pk=self.kwargs["person_id"], tenant=self.session_tenant)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        tenant = cast(SessionTenant, self.session_tenant)
        form = context.setdefault(
            "form", MandateAccessForm(tenant=tenant, initial={"valid_from": timezone.localdate().isoformat()})
        )
        choice = body_service.choice(tenant)
        gremien = sortiert(form.fields["organizations"].queryset, "name")
        context["person"] = self.person
        context["gruppen"] = body_service.group_organizations(gremien, choice) or [("", gremien)]
        context["gewaehlt"] = {str(wert) for wert in form["organizations"].value() or ()}
        context["darf_festlegen"] = befehle.sieht_alles_noe(self.session_permissions)
        context["ohne_noe"] = befehle.OHNE_NOE
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        zur_person = redirect(
            "session:person_detail", tenant_slug=cast(Any, self.session_tenant).slug, person_id=self.person.pk
        )
        if "access" in request.POST:
            einsicht = get_object_or_404(self.person.mandate_accesses, pk=_kennung(request.POST["access"]))
            ergebnis = ausfuehren(request, befehle.AUFHEBEN, {"access": str(einsicht.pk)})
            if ergebnis.ok:
                messages.success(request, "Die Einsicht ist aufgehoben.")
            else:
                messages.error(request, ergebnis.meldung)
            return zur_person
        form = MandateAccessForm(request.POST, tenant=cast(SessionTenant, self.session_tenant))
        if form.is_valid():
            ergebnis = ausfuehren(request, befehle.ZUWEISEN, form.inhalt(self.person))
            if ergebnis.ok:
                messages.success(request, f"Einsicht für {self.person.display_name} zugewiesen.")
                return zur_person
            ergebnis.in_formular(form, regeln_am_feld=True)
        return self.render_to_response(self.get_context_data(form=form))


def _kennung(roh: str) -> Any:
    """Kennung aus dem Formular; ungültig wie unbekannt (404)."""
    from django.http import Http404

    from apps.common.params import uuid_param

    kennung = uuid_param(roh)
    if kennung is None:
        raise Http404
    return kennung
