# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Meine Entschädigung“ für Mandatstragende (Issue #152): eigene Posten, Abrechnungsmitteilung und Jahresbescheinigung.

Zugang hat das mit der Person verknüpfte Konto (``SessionPerson.account``), ohne Zugang zum Sitzungsdienst und ohne
Rolle. Alles andere ist 404, auch für die Verwaltung: Sie hat ihre eigenen Seiten. Regeln und Zahlen:
``services/meine_entschaedigung.py``.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime
from typing import Any

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from ..models import SessionPerson
from ..services import allowance_service, entschaedigungsangaben
from ..services import meine_entschaedigung as dienst


def pdf_antwort(inhalt: bytes, name: str) -> HttpResponse:
    """PDF zum Speichern."""
    antwort = HttpResponse(inhalt, content_type="application/pdf")
    antwort["Content-Disposition"] = f'attachment; filename="{name}"'
    return antwort


@method_decorator(never_cache, name="dispatch")
class MandateStartView(LoginRequiredMixin, View):
    """Einstieg ohne Mandant in der Adresse: zum einzigen Mandat oder zur Auswahl."""

    http_method_names = ["get", "head", "options"]

    def get(self, request: HttpRequest) -> HttpResponse:
        mandate = dienst.mandate(request.user.pk)
        if len(mandate) == 1:
            return redirect("session:mandate_compensation", mandant=mandate[0].tenant.slug)
        return render(
            request, "session/mandat/start.html", {"mandate": mandate, "session_rahmen": {"raum_name": "mandari"}}
        )


def _monat(roh: str) -> date | None:
    """Erster Tag des Monats aus „2026-11“; ``None``, wenn die Angabe nicht stimmt."""
    try:
        return datetime.strptime(roh, "%Y-%m").date()  # noqa: DTZ007 – nur das Datum
    except ValueError:
        return None


class MandatView(LoginRequiredMixin, View):
    """Lädt die eigene Person beim Mandanten der Adresse; ohne Verknüpfung 404."""

    http_method_names = ["get", "head", "options"]
    person: SessionPerson

    @method_decorator(never_cache)
    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        person = next((p for p in dienst.mandate(request.user.pk) if p.tenant.slug == kwargs.get("mandant")), None)
        if person is None:
            # Keine Auskunft, ob es den Mandanten gibt
            raise Http404("Kein Mandat")
        self.person = person
        return super().dispatch(request, *args, **kwargs)

    def jahr(self) -> int:
        """Gewähltes Jahr; ohne oder mit unbrauchbarer Angabe das neueste mit Posten."""
        roh = self.request.GET.get("jahr", "")
        return (allowance_service.parse_year(roh) if roh else None) or dienst.jahre(self.person)[0]

    def zurueck(self, jahr: int) -> HttpResponse:
        ziel = reverse("session:mandate_compensation", kwargs={"mandant": self.person.tenant.slug})
        return redirect(f"{ziel}?jahr={jahr}")


class MandateCompensationView(MandatView):
    """Eigene Posten eines Jahres mit Summen je Stand."""

    def get(self, request: HttpRequest, mandant: str) -> HttpResponse:
        jahr = self.jahr()
        jahre = dienst.jahre(self.person)
        return render(
            request,
            "session/mandat/entschaedigung.html",
            {
                "person": self.person,
                "mandant": self.person.tenant,
                "session_rahmen": {"raum_name": self.person.tenant.name},
                "mandate_anzahl": len(dienst.mandate(request.user.pk)),
                "jahr": jahr,
                "jahre": jahre if jahr in jahre else sorted({*jahre, jahr}, reverse=True),
                "uebersicht": dienst.uebersicht(self.person, jahr),
                "bescheinigung": dienst.bescheinigung(self.person, jahr),
                "konto_ende": dienst.konto_ende(self.person),
                "angaben": entschaedigungsangaben.eigene(self.person),
                "angaben_moeglich": bool(entschaedigungsangaben.arten(self.person.tenant)),
            },
        )


class MandateStatementView(MandatView):
    """Abrechnungsmitteilung als PDF: ein Monat (``monat=2026-11``) oder das ganze Jahr."""

    def get(self, request: HttpRequest, mandant: str) -> HttpResponse:
        roh = request.GET.get("monat", "")
        von = _monat(roh) if roh else None
        if roh and von is None:
            return self.zurueck(self.jahr())
        if von is not None:
            jahr, name = von.year, f"{von:%Y-%m}"
            bis = von.replace(day=monthrange(von.year, von.month)[1])
        else:
            jahr = self.jahr()
            name = str(jahr)
            von, bis = date(jahr, 1, 1), date(jahr, 12, 31)
        inhalt = dienst.mitteilung_pdf(self.person, von, bis)
        if inhalt is None:
            messages.info(request, "In diesem Zeitraum gibt es keine Posten.")
            return self.zurueck(jahr)
        return pdf_antwort(inhalt, f"abrechnungsmitteilung-{name}.pdf")


class MandateCertificateView(MandatView):
    """Jahresbescheinigung als PDF."""

    def get(self, request: HttpRequest, mandant: str) -> HttpResponse:
        jahr = self.jahr()
        inhalt = dienst.bescheinigung_pdf(self.person, jahr)
        if inhalt is None:
            messages.info(request, f"{jahr} wurde nichts ausgezahlt.")
            return self.zurueck(jahr)
        return pdf_antwort(inhalt, f"bescheinigung-entschaedigung-{jahr}.pdf")
