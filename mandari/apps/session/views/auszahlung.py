# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Überweisungen der SEPA-Dateien in der Oberfläche (Issue #593): Sitzungsgelder › Überweisungen.

Die Seite zeigt die erstellten Dateien mit dem Stand ihrer Überweisungen und oben die Rückläufer, um die sich jemand
kümmern muss. Der Kontoauszug (camt.053) wird im Speicher gelesen und nicht abgelegt; an den Befehl gehen nur die
Buchungen zu unseren Dateien (``services.kontoauszug``). Alles Schreibende läuft über ``befehle.auszahlung``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, cast

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.uploads import BANK_STATEMENTS, validate_upload

from ..befehle import ausfuehren, auszahlung
from ..models import RUECKLAEUFERCODES, SessionUeberweisung
from ..permissions import SessionViewMixin
from ..services import allowance_service, kontoauszug, ueberweisung_service
from .entschaedigung import AbrechnungsseiteMixin

KEIN_AUFTRAGGEBERKONTO = "Bitte zuerst das Auftraggeberkonto der Kommune bei den Sitzungsgeldern hinterlegen."
NICHTS_GEFUNDEN = "Im Kontoauszug steht keine Buchung zu den SEPA-Dateien aus mandari."


class UeberweisungenView(AbrechnungsseiteMixin, TemplateView):
    """SEPA-Dateien, Stand der Überweisungen und offene Rückläufer."""

    template_name = "session/neu/ueberweisungen.html"
    paginate_by = 20

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        tenant = self.session_tenant
        alle = ueberweisung_service.dateien(tenant)
        seite = Paginator(alle, self.paginate_by).get_page(self.request.GET.get("page"))
        dateien = list(seite.object_list)
        zeilen: dict[tuple[int, int], list[Any]] = defaultdict(list)
        if dateien:
            for u in SessionUeberweisung.objects.filter(
                tenant=tenant,
                jahr__in={d["jahr"] for d in dateien},
                nummer__in={d["nummer"] for d in dateien},
            ).select_related("person"):
                zeilen[(u.jahr, u.nummer)].append(u)
        arten = dict(SessionUeberweisung.ART_CHOICES)
        for datei in dateien:
            ueberweisungen = zeilen[(datei["jahr"], datei["nummer"])]
            ueberweisungen.sort(key=lambda u: (u.person.family_name.casefold(), u.person.given_name.casefold()))
            datei.update(
                referenz=ueberweisungen[0].referenz, art_text=arten[datei["art"]], ueberweisungen=ueberweisungen
            )
        context.update(
            {
                "page_obj": seite,
                "dateien": dateien,
                "offen_anzahl": alle.filter(uebergeben__gt=0).count(),
                "ruecklaeufer": ueberweisung_service.offene_ruecklaeufer(tenant),
                "gruende": RUECKLAEUFERCODES,
                "heute": timezone.localdate(),
                "can_view_persons": self.has_permission("person.sehen"),
                "auftraggeberkonto": allowance_service.debtor_settings(tenant).get("debtor_iban", ""),
            }
        )
        return context


class _Schreiben(SessionViewMixin, View):
    """Gemeinsames der Formulare: nur POST, danach zurück auf die Seite „Überweisungen“."""

    permission_required = "manage_allowances"
    http_method_names = ["post"]

    def _senden(self, request: HttpRequest, befehl: str, inhalt: dict[str, Any]) -> dict[str, Any] | None:
        """Befehl ausführen; Fehler als Hinweis, sonst die Angaben der Quittung."""
        ergebnis = ausfuehren(request, befehl, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return None
        return dict(ergebnis.quittung.data)

    def _zurueck(self) -> HttpResponse:
        return redirect("session:allowance_transfers", tenant_slug=self.kwargs["tenant_slug"])


class KontoauszugView(_Schreiben):
    """Kontoauszug einlesen: Datei lesen, Buchungen zu unseren Dateien an den Befehl geben, Ergebnis melden."""

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        datei = request.FILES.get("kontoauszug")
        konto = allowance_service.debtor_settings(self.session_tenant).get("debtor_iban", "")
        try:
            validate_upload(
                datei, allowed=BANK_STATEMENTS, max_bytes=kontoauszug.MAX_BYTES, bezeichnung="Kontoauszugsdatei"
            )
        except ValidationError as ausnahme:
            messages.error(request, " ".join(ausnahme.messages))
            return self._zurueck()
        if not konto:
            messages.error(request, KEIN_AUFTRAGGEBERKONTO)
            return self._zurueck()
        try:
            auszug = kontoauszug.lesen(datei.read() if datei else b"", konto=str(konto))
        except kontoauszug.KontoauszugError as ausnahme:
            messages.error(request, str(ausnahme))
            return self._zurueck()
        if not auszug.buchungen:
            messages.info(request, NICHTS_GEFUNDEN)
            return self._zurueck()
        daten = self._senden(request, auszahlung.KONTOAUSZUG, {"bookings": [_inhalt(b) for b in auszug.buchungen]})
        if daten is not None:
            _ergebnis_melden(request, daten)
        return self._zurueck()


def _inhalt(buchung: ueberweisung_service.Buchung) -> dict[str, str]:
    """Buchung im Format des Befehls; leere Angaben fehlen."""
    inhalt = {
        "booked_on": buchung.tag.isoformat(),
        "amount": f"{buchung.betrag:.2f}",
        "direction": "credit" if buchung.eingang else "debit",
        "end_to_end_id": buchung.kennung,
        "reference": buchung.referenz,
        "code": buchung.code,
    }
    return {feld: wert for feld, wert in inhalt.items() if wert}


def _ueberweisungen(anzahl: int) -> str:
    return "1 Überweisung" if anzahl == 1 else f"{anzahl} Überweisungen"


def _ergebnis_melden(request: HttpRequest, daten: dict[str, Any]) -> None:
    """Ausgang des Einlesens in Sätzen: Bestätigtes, Rückläufer, Abweichungen, Unbekanntes."""
    if daten["ausgezahlt"]:
        messages.success(request, f"{_ueberweisungen(daten['ausgezahlt'])} als ausgezahlt bestätigt.")
    if daten["zurueck"]:
        messages.warning(
            request, f"{_ueberweisungen(daten['zurueck'])} zurückgekommen. Bitte unter „Rückläufer“ das Konto prüfen."
        )
    if daten["abweichend"]:
        messages.warning(
            request,
            "Der gebuchte Betrag passt nicht, nichts geändert: " + _aufzaehlung(daten["abweichend"]) + ".",
        )
    if daten["unbekannt"]:
        messages.info(
            request,
            "Ohne passende Überweisung in mandari, etwa aus früheren Dateien: "
            + _aufzaehlung(daten["unbekannt"])
            + ".",
        )
    if not (daten["ausgezahlt"] or daten["zurueck"] or daten["abweichend"] or daten["unbekannt"]):
        messages.info(request, "Dieser Kontoauszug ist schon übernommen, es hat sich nichts geändert.")


def _aufzaehlung(kennungen: list[str], hoechstens: int = 5) -> str:
    rest = len(kennungen) - hoechstens
    return ", ".join(kennungen[:hoechstens]) + (f" und {rest} weitere" if rest > 0 else "")


class DateiBestaetigenView(_Schreiben):
    """Alle offenen Überweisungen einer Datei von Hand bestätigen."""

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        inhalt = {feld: str(request.POST.get(feld) or "") for feld in ("reference", "paid_on")}
        daten = self._senden(request, auszahlung.BESTAETIGEN, inhalt)
        if daten is not None:
            messages.success(
                request, f"{daten['referenz']}: {_ueberweisungen(daten['ausgezahlt'])} als ausgezahlt bestätigt."
            )
        return self._zurueck()


class RuecklaeuferView(_Schreiben):
    """Rückläufer von Hand erfassen."""

    def post(self, request: HttpRequest, tenant_slug: str, transfer_id: Any) -> HttpResponse:
        inhalt = {feld: str(request.POST.get(feld) or "") for feld in ("returned_on", "code")}
        if self._senden(request, auszahlung.RUECKLAEUFER, {"transfer": str(transfer_id), **inhalt}) is not None:
            messages.success(request, "Rückläufer erfasst.")
        return self._zurueck()


class ErneutAuszahlenView(_Schreiben):
    """Rückläufer ohne neues Konto noch einmal in die Genehmigung geben."""

    def post(self, request: HttpRequest, tenant_slug: str, transfer_id: Any) -> HttpResponse:
        if self._senden(request, auszahlung.ERNEUT, {"transfer": str(transfer_id)}) is not None:
            messages.success(request, "Die Posten warten wieder auf ihre Genehmigung.")
        return self._zurueck()
