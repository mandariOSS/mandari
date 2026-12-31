# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Angaben zur Entschädigung (Issue #152): Mandatstragende reichen Kilometer, Stunden und Belege ein, die Verwaltung
übernimmt sie als Posten oder lehnt sie ab.

- Person: unter „Meine Entschädigung“ (``/session/mandat/<mandant>/entschaedigung/…``), Zugang wie dort über das
  verknüpfte Konto (``MandatView``).
- Verwaltung: ``/session/<mandant>/allowances/claims/``, Recht „Sitzungsgeld verwalten“.

Geschrieben wird nur über Befehle (``befehle/angaben.py``); Vorschläge und Regeln stehen in
``services/entschaedigungsangaben.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from hub.commands import ausfuehren as befehl_ausfuehren

from .. import audit
from ..befehle import BEREICH, angaben, ausfuehren
from ..befehle.entschaedigung import RECHT
from ..models import SessionEntschaedigungsangabe
from ..permissions import SessionViewMixin
from ..services import allowance_service, file_service
from ..services import entschaedigungsangaben as dienst
from .files import dateiangabe
from .meine_entschaedigung import MandatView

#: So viele entschiedene Angaben zeigt die Verwaltungsseite
ZULETZT = 20


def _beleg(angabe: SessionEntschaedigungsangabe) -> HttpResponseBase:
    """Beleg im Browser anzeigen (PDF, Bild), ohne dass er im Zwischenspeicher bleibt."""
    if not angabe.beleg:
        raise Http404("Kein Beleg")
    try:
        handle = angabe.beleg.open("rb")
    except (OSError, ValueError):  # fehlt im Speicher oder nicht lesbar (DateiNichtLesbarError)
        raise Http404("Datei nicht gefunden") from None
    antwort = file_service.file_response(handle, str(angabe.beleg_name) or "Beleg", inline=True)
    antwort["Cache-Control"] = "private, no-store"
    return antwort


# =============================================================================
# Mandatstragende
# =============================================================================


@dataclass
class Feld:
    """Wert und Fehler eines Formularfelds, für ``c-form.*`` wie ein gebundenes Django-Feld."""

    name: str
    value: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def id_for_label(self) -> str:
        return f"angabe-{self.name}"


FELDER = ("art", "anlass", "datum", "menge", "betrag", "beschreibung", "upload")
#: Felder des Befehls, die im Formular anders heißen
_FORMULARFELD = {"meeting": "anlass", "faction_meeting": "anlass"}


class MandateClaimView(MandatView):
    """„Angaben einreichen“: Art, Anlass, Kilometer, Stunden oder Betrag, Beleg."""

    http_method_names = ["get", "head", "options", "post"]

    def get(self, request: HttpRequest, mandant: str) -> HttpResponse:
        return self._formular({feld: Feld(feld) for feld in FELDER})

    def post(self, request: HttpRequest, mandant: str) -> HttpResponse:
        felder = {feld: Feld(feld, str(request.POST.get(feld, "")).strip()) for feld in FELDER}
        inhalt: dict[str, Any] = {name: felder[name].value for name in ("art", "beschreibung") if felder[name].value}
        art, _, kennung = felder["anlass"].value.partition(":")
        if art == "sitzung" and kennung:
            inhalt["meeting"] = kennung
        elif art == "fraktion" and kennung:
            inhalt["faction_meeting"] = kennung
        elif felder["datum"].value:
            inhalt["datum"] = felder["datum"].value
        # Nur das Feld der gewählten Art; das andere kann von einer früheren Auswahl stammen
        zahl = "betrag" if dienst.einheit(felder["art"].value) == dienst.BETRAG else "menge"
        if felder[zahl].value:
            inhalt[zahl] = felder[zahl].value
        anlagen = None
        if datei := request.FILES.get("upload"):
            angabe, anlagen = dateiangabe(datei)
            inhalt["upload"] = angabe
        ergebnis = befehl_ausfuehren(
            request, angaben.EINREICHEN, inhalt, mandant=f"{BEREICH}:{self.person.tenant_id}", anlagen=anlagen
        )
        if ergebnis.quittung is not None:
            messages.success(request, "Eingereicht. Ihr Sitzungsdienst prüft die Angabe.")
            return redirect("session:mandate_compensation", mandant=mandant)
        zugeordnet = False
        for name, texte in ergebnis.feldfehler.items():
            if (ziel := felder.get(_FORMULARFELD.get(name, name))) is not None:
                ziel.errors.extend(texte)
                zugeordnet = True
        return self._formular(felder, "" if zugeordnet else ergebnis.meldung)

    def _formular(self, felder: dict[str, Feld], fehler: str = "") -> HttpResponse:
        arten = dienst.arten(self.person.tenant)
        if not arten:
            raise Http404("Keine Angaben vorgesehen")
        felder["art"].value = felder["art"].value or arten[0].wert
        sitzungen = [
            (f"sitzung:{a.meeting_id}", timezone.localtime(a.meeting.start).date(), _sitzungsname(a.meeting))
            for a in dienst.anwesenheiten(self.person)
        ]
        fraktion = [
            (f"fraktion:{t.sitzung_id}", t.sitzung.datum, str(t.sitzung.fraktion.name))
            for t in dienst.teilnahmen(self.person)
        ]
        if not felder["anlass"].value:
            felder["anlass"].value = sitzungen[0][0] if sitzungen else (fraktion[0][0] if fraktion else "tag")
        return render(
            self.request,
            "session/mandat/angabe.html",
            {
                "person": self.person,
                "mandant": self.person.tenant,
                "session_rahmen": {"raum_name": self.person.tenant.name},
                "arten": arten,
                "sitzungen": sitzungen,
                "fraktionssitzungen": fraktion,
                "felder": felder,
                "fehler": fehler,
                "fruehester_tag": dienst.fruehester_tag(),
            },
        )


def _sitzungsname(meeting: Any) -> str:
    name, gremium = str(meeting.name), str(meeting.organization.name)
    return name if gremium in name else f"{gremium}: {name}"


class _EigeneAngabe(MandatView):
    """Rahmen für eine eigene Angabe; fremde und unbekannte sind 404."""

    def angabe(self, claim_id: Any) -> SessionEntschaedigungsangabe:
        return get_object_or_404(
            SessionEntschaedigungsangabe, pk=claim_id, tenant_id=self.person.tenant_id, person=self.person
        )


class MandateClaimWithdrawView(_EigeneAngabe):
    """Offene eigene Angabe zurückziehen; sie wird mit dem Beleg gelöscht."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, mandant: str, claim_id: Any) -> HttpResponse:
        ergebnis = befehl_ausfuehren(
            request,
            angaben.ZURUECKZIEHEN,
            {"claim": str(self.angabe(claim_id).pk)},
            mandant=f"{BEREICH}:{self.person.tenant_id}",
        )
        if ergebnis.quittung is not None:
            messages.success(request, "Angabe zurückgezogen und gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:mandate_compensation", mandant=mandant)


class MandateClaimReceiptView(_EigeneAngabe):
    """Eigenen Beleg ansehen."""

    def get(self, request: HttpRequest, mandant: str, claim_id: Any) -> HttpResponseBase:
        return _beleg(self.angabe(claim_id))


# =============================================================================
# Verwaltung
# =============================================================================


class ClaimListView(SessionViewMixin, TemplateView):
    """Offene Angaben mit Vorschlag nach den Regeln, darunter die zuletzt entschiedenen."""

    template_name = "session/neu/entschaedigungsangaben.html"
    permission_required = RECHT

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        sitzungsname = allowance_service.meeting_label_expression(self.session_permissions)
        pruefungen = dienst.pruefen(
            self.session_tenant, list(dienst.offene(self.session_tenant).annotate(meeting_label=sitzungsname))
        )
        for pruefung in pruefungen:
            pruefung.angabe.postenarten = dienst.postenarten(pruefung.angabe.art)
        context.update(
            pruefungen=pruefungen,
            entschieden=list(
                SessionEntschaedigungsangabe.objects.filter(tenant=self.session_tenant)
                .exclude(status=SessionEntschaedigungsangabe.EINGEREICHT)
                .annotate(meeting_label=sitzungsname)
                .select_related(
                    "person",
                    "posten",
                    "entschieden_von__user",
                    "attendance__meeting__organization",
                    "fraktionsteilnahme__sitzung__fraktion",
                )
                .order_by("-entschieden_am")[:ZULETZT]
            ),
        )
        return context


class _ClaimAktion(SessionViewMixin, View):
    """Gemeinsamer Rahmen für Übernehmen und Ablehnen."""

    permission_required = RECHT
    http_method_names = ["post"]
    befehl = ""
    felder: tuple[str, ...] = ()

    def erfolg(self, daten: Any) -> str:
        raise NotImplementedError

    def post(self, request: HttpRequest, tenant_slug: str, claim_id: Any) -> HttpResponse:
        inhalt = {"claim": str(claim_id)}
        for name in self.felder:
            if wert := str(request.POST.get(name, "")).strip():
                inhalt[name] = wert
        ergebnis = ausfuehren(request, self.befehl, inhalt)
        if ergebnis.quittung is not None:
            messages.success(request, self.erfolg(ergebnis.quittung.data))
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:allowance_claims", tenant_slug=tenant_slug)


class ClaimAcceptView(_ClaimAktion):
    """Angabe als ausstehenden Posten übernehmen."""

    befehl = angaben.UEBERNEHMEN
    felder = ("kind", "menge", "betrag", "anmerkung")

    def erfolg(self, daten: Any) -> str:
        was = "Vorhandener Posten geändert" if daten.get("geaendert") else "Posten angelegt"
        return f"{was}: {daten['betrag']} €, ausstehend. Genehmigen muss ihn eine andere Person."


class ClaimRejectView(_ClaimAktion):
    """Angabe mit Begründung ablehnen."""

    befehl = angaben.ABLEHNEN
    felder = ("anmerkung",)

    def erfolg(self, daten: Any) -> str:
        return "Angabe abgelehnt. Die Person liest die Begründung unter „Meine Entschädigung“."


class ClaimReceiptView(SessionViewMixin, View):
    """Beleg zu einer Angabe ansehen; der Zugriff steht im Prüfprotokoll."""

    permission_required = RECHT
    http_method_names = ["get"]

    def get(self, request: HttpRequest, tenant_slug: str, claim_id: Any) -> HttpResponseBase:
        angabe = get_object_or_404(SessionEntschaedigungsangabe, pk=claim_id, tenant=self.session_tenant)
        antwort = _beleg(angabe)
        audit.log_event("download", angabe)
        return antwort
