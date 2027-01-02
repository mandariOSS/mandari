# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Berichte › Anträge und Anfragen (Issue #1769): Eingänge, offene Vorgänge, Bearbeitungsdauer und Fristen, gefiltert nach
Jahr, Amt bzw. Dezernat, Gremium und Art, dazu der Export als CSV. Nennt Ämter und Gremien, nie Personen.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.utils.formats import date_format
from django.utils.http import urlencode
from django.views import View
from django.views.generic import TemplateView

from apps.common import csv_safety
from apps.common.feldverschluesselung import sortiert
from apps.common.saeulen import saeulen

from .. import audit
from ..models import ANTRAGSARTEN, SessionOrganization, SessionTenant
from ..permissions import SessionViewMixin
from ..services import antragskennzahlen as kennzahlen
from .reports import _parse_year

AMT = "department"


class AntragsauswahlMixin(SessionViewMixin):
    """Filter der Adresse; Unbekanntes und Fremdes gilt als nicht gewählt."""

    permission_required = "view_applications"
    request: HttpRequest
    session_tenant: SessionTenant

    def auswahl(self) -> kennzahlen.Auswahl:
        art = self.request.GET.get("type", "")
        return kennzahlen.Auswahl(
            jahr=_parse_year(self.request),
            amt=self._einheit("department", amt=True),
            gremium=self._einheit("organization", amt=False),
            art=art if art in dict(ANTRAGSARTEN) else "",
        )

    def _einheit(self, parameter: str, *, amt: bool) -> SessionOrganization | None:
        kennung = self.request.GET.get(parameter)
        if not kennung:
            return None
        einheiten = SessionOrganization.objects.filter(tenant=self.session_tenant)
        einheiten = einheiten.filter(organization_type=AMT) if amt else einheiten.exclude(organization_type=AMT)
        try:
            return einheiten.filter(pk=kennung).first()
        except (ValueError, ValidationError):
            return None

    def gliederung(self) -> str:
        nach = self.request.GET.get("by", "")
        return nach if nach in dict(kennzahlen.GLIEDERUNGEN) else kennzahlen.GLIEDERUNGEN[0][0]


class ApplicationReportView(AntragsauswahlMixin, TemplateView):
    """Berichtsseite zu Anträgen und Anfragen."""

    template_name = "session/neu/berichte_antraege.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        tenant, auswahl, nach = self.session_tenant, self.auswahl(), self.gliederung()
        bestand = kennzahlen.vorgaenge(tenant.pk, auswahl)
        zahlen = kennzahlen.auswerten(tenant.pk, auswahl, bestand)
        einheiten = sortiert(SessionOrganization.objects.filter(tenant=tenant, is_active=True), "name")
        parameter = {
            "year": str(auswahl.jahr),
            "department": str(auswahl.amt.pk) if auswahl.amt is not None else "",
            "organization": str(auswahl.gremium.pk) if auswahl.gremium is not None else "",
            "type": auswahl.art,
        }
        gewaehlt = urlencode({name: wert for name, wert in parameter.items() if wert})
        context.update(
            {
                "auswahl": auswahl,
                "year": auswahl.jahr,
                "years": kennzahlen.jahre(tenant.pk),
                "departments": [einheit for einheit in einheiten if einheit.organization_type == AMT],
                "organizations": [einheit for einheit in einheiten if einheit.organization_type != AMT],
                "types": ANTRAGSARTEN,
                "zahlen": zahlen,
                "eingaenge_bild": saeulen((m.erster, (m.anfragen, m.antraege)) for m in zahlen.monate),
                "bestand_bild": saeulen((m.erster, (m.offen,)) for m in zahlen.monate),
                "zeilen": kennzahlen.aufschluesseln(tenant.pk, auswahl, nach, bestand),
                "nach": nach,
                "nach_text": dict(kennzahlen.GLIEDERUNGEN)[nach],
                "gliederungen": [
                    {"wert": wert, "text": text, "aktiv": wert == nach} for wert, text in kennzahlen.GLIEDERUNGEN
                ],
                "gewaehlt": gewaehlt,
                "gefiltert": any((auswahl.amt, auswahl.gremium, auswahl.art)),
                "mindestfallzahl": kennzahlen.MINDESTFALLZAHL,
            }
        )
        return context


class ApplicationReportCsvView(AntragsauswahlMixin, View):
    """CSV der Berichtsseite: ``?report=months`` je Monat, sonst die Aufschlüsselung (``by``)."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        tenant, auswahl = self.session_tenant, self.auswahl()
        monatlich = request.GET.get("report") == "months"
        nach = self.gliederung()
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")  # BOM für Excel
        name = "monate" if monatlich else nach
        response["Content-Disposition"] = f'attachment; filename="antraege-{name}-{auswahl.jahr}.csv"'
        writer = csv_safety.writer(response, delimiter=";")
        dauer = ["Abgeschlossen", "Median Tage", "90. Perzentil Tage", "Fristgerecht %"]
        if monatlich:
            writer.writerow(["Monat", "Anfragen", "Anträge", "Eingänge", "Offen am Monatsende", *dauer])
            for monat in kennzahlen.auswerten(tenant.pk, auswahl).monate:
                writer.writerow(
                    [
                        date_format(monat.erster, "m.Y"),
                        monat.anfragen,
                        monat.antraege,
                        monat.eingaenge,
                        monat.offen,
                        *_dauer_spalten(monat.dauer),
                    ]
                )
        else:
            spalte = dict(kennzahlen.GLIEDERUNGEN)[nach]
            writer.writerow([spalte, "Eingänge", "Offen", "Frist verstrichen", *dauer])
            for zeile in kennzahlen.aufschluesseln(tenant.pk, auswahl, nach):
                writer.writerow(
                    [zeile.name, zeile.eingaenge, zeile.offen, zeile.ueberfaellig, *_dauer_spalten(zeile.dauer)]
                )
        audit.log_event(
            "download",
            tenant,
            tenant=tenant,
            user=self.session_user,
            request=request,
            changes={"export": f"bericht_antraege_{name}_csv", "jahr": auswahl.jahr},
        )
        return response


def _dauer_spalten(dauer: kennzahlen.Dauer) -> list[Any]:
    """Leere Zelle, wo zu wenige Vorgänge für eine Aussage abgeschlossen sind."""
    werte = (dauer.median, dauer.p90, dauer.fristgerecht)
    return [dauer.anzahl, *("" if wert is None else wert for wert in werte)]
