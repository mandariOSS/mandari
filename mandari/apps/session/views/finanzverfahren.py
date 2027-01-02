# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Finanzverfahren in der Oberfläche (Issue #593, ADR 20261209, Teil A5).

- ``UebergabeView``: Sitzungsgelder › „An das Finanzverfahren übergeben“ (Recht „Sitzungsgeld verwalten“).
- ``FinanzverfahrenEinstellungenView``: Einstellungen › Datenschutz und Zugänge › Finanzverfahren.

Anbindung an SAP S/4HANA einrichten (Adresse, Buchungskreis, Belegart, Kontierung allgemein und je Postenart,
Kommunikationsbenutzer), Verbindung prüfen und den Stand der letzten Übergabe sehen. Recht „Einstellungen verwalten“.
Die Seite liest nur das Formular; jede Änderung ist ein Befehl aus ``apps.session.befehle.finanzverfahren``. Das
Kennwort erscheint nie, nur ob es hinterlegt ist.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from ..befehle import ausfuehren
from ..befehle import finanzverfahren as befehle
from ..models import POSTENARTEN
from ..permissions import SessionViewMixin
from ..services import allowance_service, zahlungsauftrag_service
from .allowances import _list_url, _organization_param, _period_body, _report_corrections, person_names

#: Felder des Formulars, die als Text an den Befehl gehen
TEXTFELDER = ("base_url", "company_code", "document_type", "gl_account", "cost_center", "user")


class FinanzverfahrenEinstellungenView(SessionViewMixin, TemplateView):
    template_name = "session/neu/einstellungen/finanzverfahren.html"
    permission_required = "einstellung.schnittstellen_verwalten"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        from hub.adapters import anbindungen, verbindung

        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        tenant = self.session_tenant
        anbindung = anbindungen.holen(zahlungsauftrag_service.mandant_ref(tenant), zahlungsauftrag_service.ADAPTER)
        ansicht = anbindungen.ansicht(anbindung)
        einstellungen = ansicht["einstellungen"]
        context.update(
            {
                "anbindung": ansicht,
                "werte": {
                    "base_url": ansicht["adresse"],
                    "company_code": einstellungen.get("buchungskreis", ""),
                    "document_type": einstellungen.get("belegart", ""),
                    "gl_account": einstellungen.get("sachkonto", ""),
                    "cost_center": einstellungen.get("kostenstelle", ""),
                    "user": einstellungen.get("benutzer", ""),
                },
                "kennwort_hinterlegt": "passwort" in ansicht["zugang_belegt"],
                "geprueft_am": anbindung.geprueft_am if anbindung is not None else None,
                "kontierung": [
                    {
                        "art": art,
                        "label": label,
                        "sachkonto": einstellungen.get(f"sachkonto.{art}", ""),
                        "kostenstelle": einstellungen.get(f"kostenstelle.{art}", ""),
                    }
                    for art, label in POSTENARTEN
                ],
                "pruefergebnis": zahlungsauftrag_service.grund(ansicht["pruefergebnis"])
                if ansicht.get("pruefergebnis")
                else "",
                "letzte_uebergabe": zahlungsauftrag_service.letzte_uebergabe(tenant),
                "freigegebene_hosts": sorted(verbindung.erlaubte_hosts()),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if request.POST.get("aktion") == "pruefen":
            self._pruefen(request)
        else:
            self._speichern(request)
        return redirect("session:settings_finanzverfahren", tenant_slug=self.kwargs["tenant_slug"])

    def _speichern(self, request: HttpRequest) -> None:
        inhalt: dict[str, Any] = {"enabled": request.POST.get("enabled") == "on"}
        for feld in TEXTFELDER:
            inhalt[feld] = str(request.POST.get(feld, "")).strip()
        kennwort = str(request.POST.get("password", ""))  # zeichengenau; leer lässt das gespeicherte stehen
        if kennwort:
            inhalt["password"] = kennwort
        konten: dict[str, dict[str, str]] = {}
        for art, _ in POSTENARTEN:
            sachkonto = str(request.POST.get(f"sachkonto_{art}", "")).strip()
            kostenstelle = str(request.POST.get(f"kostenstelle_{art}", "")).strip()
            if sachkonto or kostenstelle:
                konten[art] = {"gl_account": sachkonto, "cost_center": kostenstelle}
        inhalt["accounts"] = konten
        ergebnis = ausfuehren(request, befehle.EINRICHTEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return
        messages.success(request, "Die Anbindung an das Finanzverfahren ist gespeichert.")

    def _pruefen(self, request: HttpRequest) -> None:
        ergebnis = ausfuehren(request, befehle.PRUEFEN, {})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return
        code = str(ergebnis.quittung.data["ergebnis"])
        if code == "ok":
            messages.success(request, zahlungsauftrag_service.grund(code))
        else:
            messages.error(request, zahlungsauftrag_service.grund(code))


class UebergabeView(SessionViewMixin, View):
    """Genehmigte Posten des Zeitraums an das Finanzverfahren übergeben (Befehl ``session.allowance.transfer``)."""

    permission_required = "sitzungsgeld.exportieren"
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponseBase:
        period_start, period_end = allowance_service.parse_period(
            request.POST.get("from", ""), request.POST.get("to", "")
        )
        valid, organization = _organization_param(self, request.POST.get("organization"))
        if period_start is None or period_end is None or not valid:
            messages.error(request, "Ungültiger Zeitraum oder unbekanntes Gremium für die Übergabe.")
            return redirect("session:allowances", tenant_slug=tenant_slug)
        zurueck = redirect(_list_url(self, period_start, period_end, organization))
        ergebnis = ausfuehren(request, befehle.UEBERGEBEN, _period_body(period_start, period_end, organization))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return zurueck
        daten = ergebnis.quittung.data
        _report_corrections(request, daten["storniert"])
        tenant = self.session_tenant
        if daten["auftraege"]:
            messages.success(
                request,
                f"{daten['posten']} Posten über {daten['summe'].replace('.', ',')} € gehen als {daten['auftraege']} "
                "Beleg(e) an das Finanzverfahren. Ausgezahlt gelten sie nach dem Ausgleich dort.",
            )
        else:
            messages.info(request, "Keine genehmigten Posten an Personen im Zeitraum – nichts zu übergeben.")
        if daten["ohne_kreditor"]:
            messages.warning(
                request,
                "Ohne Kreditornummer im Entschädigungsprofil nicht übergeben (Posten bleiben genehmigt): "
                + ", ".join(person_names(tenant, daten["ohne_kreditor"])),
            )
        if daten["profil_nicht_lesbar"]:
            messages.warning(
                request,
                f"Für {len(daten['profil_nicht_lesbar'])} Person(en) ist das Entschädigungsprofil gerade nicht lesbar; "
                "ihre Posten bleiben genehmigt. Bitte später erneut übergeben.",
            )
        if daten["an_arbeitgeber"]:
            messages.info(
                request, f"{daten['an_arbeitgeber']} Posten an Arbeitgeber bitte über die SEPA-Datei auszahlen."
            )
        if daten["andere_waehrung"]:
            messages.warning(
                request,
                f"{daten['andere_waehrung']} Posten in einer anderen Währung als Euro nicht übergeben (bleiben "
                "genehmigt); das Finanzverfahren bucht hier nur Euro.",
            )
        return zurueck
