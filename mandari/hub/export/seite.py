# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seite „Gesamtexport“ der Einstellungen, gemeinsam für Work und Session (Issue #1795): Export anstoßen, Stand
verfolgen, herunterladen, löschen. Die Fachmodule geben Rechte, Befehle und Vorlage dazu.

Das Herunterladen verlangt wie das Anstoßen eine frische Bestätigung (Issue #1885): Das Paket enthält alles.
"""

from __future__ import annotations

from typing import Any, ClassVar, cast

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic import TemplateView

from apps.accounts import bestaetigung
from apps.common.params import uuid_param

from . import auftrag as auftraege
from . import openpgp
from .modell import Exportauftrag

ANGESTOSSEN = "Der Export wird erstellt. Bei vielen Dateien kann das dauern, die Seite zeigt den Stand."
GELOESCHT = "Das Paket ist gelöscht."


class _Gemeinsam:
    """Was Seite und Download von ihrem Fachmodul brauchen."""

    #: Modul mit ``exporte(mandant)`` und ``angestossen_von(export)``
    regeln: ClassVar[Any]
    request: HttpRequest

    @property
    def mandant(self) -> Any:
        raise NotImplementedError

    def darf(self) -> bool:
        raise NotImplementedError

    def alles_erlaubt(self, export: Any) -> bool:
        """Darf die Person alles sehen, was gerade dieses Paket enthält?"""
        return True


class GesamtexportSeite(_Gemeinsam, TemplateView):
    anstossen: ClassVar[str]
    loeschen: ClassVar[str]
    #: Warum die Person nicht exportieren darf (Text der Befehle)
    nicht_erlaubt: ClassVar[str]

    def senden(self, befehl: str, inhalt: dict[str, Any]) -> Any:
        """Befehl des Fachmoduls ausführen."""
        raise NotImplementedError

    def thema(self) -> str:
        """Echtzeit-Thema der Exporte."""
        raise NotImplementedError

    def download_url(self, export: Any) -> str:
        raise NotImplementedError

    def ohne_pruefprotokoll(self) -> bool:
        return False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        zeilen = [
            {
                "export": export,
                "von": self.regeln.angestossen_von(export),
                "url": self.download_url(export) if self.alles_erlaubt(export) else "",
            }
            for export in self.regeln.exporte(self.mandant)
        ]
        context |= {
            "exporte": zeilen,
            "export_laeuft": next((zeile["export"] for zeile in zeilen if zeile["export"].laeuft), None),
            "darf_exportieren": self.darf(),
            "nicht_erlaubt": self.nicht_erlaubt,
            "openpgp_moeglich": openpgp.verfuegbar(),
            "aufbewahrung_tage": auftraege.AUFBEWAHRUNG.days,
            "ohne_pruefprotokoll": self.ohne_pruefprotokoll(),
            "echtzeit_thema": self.thema(),
        }
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.GET.get("teil") == "stand":
            return render(request, "export/_gesamtexport.html", self.get_context_data(**kwargs))
        antwort: HttpResponse = cast(Any, super()).get(request, *args, **kwargs)
        return antwort

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.POST.get("aktion") == "loeschen":
            befehl, erfolg = self.loeschen, GELOESCHT
            inhalt = {"full_export": str(uuid_param(request.POST.get("export", "")) or "")}
        else:
            befehl, erfolg = self.anstossen, ANGESTOSSEN
            schluessel = str(request.POST.get("openpgp_key", "")).strip()
            inhalt = {"openpgp_key": schluessel} if schluessel else {}
        ergebnis = self.senden(befehl, inhalt)
        if ergebnis.ok:
            messages.success(request, erfolg)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(request.path)


class GesamtexportDownload(_Gemeinsam, View):
    """Fertiges Paket herunterladen; jeder Abruf steht im Prüfprotokoll. Fremde, laufende und abgelaufene: 404."""

    modell: ClassVar[type[Exportauftrag]]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> FileResponse:
        if not self.darf():
            raise Http404
        bestaetigung.verlangen(request)
        export = self.modell._base_manager.filter(
            **{self.modell.mandant_feld: self.mandant}, pk=kwargs["export_id"]
        ).first()
        if export is None or not export.abrufbar or not self.alles_erlaubt(export):
            raise Http404
        try:
            return auftraege.ausliefern(export)
        except FileNotFoundError:
            raise Http404 from None
