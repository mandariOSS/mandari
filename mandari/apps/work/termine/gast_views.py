# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Terminumfrage für Gäste ohne Konto (Issue #1489): öffentliche Seite hinter dem Link der Umfrage.

- ``/work/umfrage/antworten/<token>/``: Umfrage ansehen und mit Namen antworten. Nach der Antwort zeigt die Seite den
  eigenen Link des Gastes und merkt ihn sich im Browser (Cookie nur für diese Umfrage), damit der Gast beim nächsten
  Aufruf seine Antwort ändert statt eine zweite anzulegen.
- ``/work/umfrage/meine-antwort/<token>/``: eigene Antwort ändern, auch auf einem anderen Gerät.

Die Seiten zeigen nur die Umfrage (Titel, Ort, Beschreibung, Vorschläge) und, nach der Einstellung der Umfrage, die Zahl
der Zusagen je Vorschlag; nie Namen oder Antworten von Mitgliedern, nie andere Inhalte der Organisation. Aufrufe je
IP-Adresse sind begrenzt, ungültige Links zählen strenger. Geschrieben wird nur über ``gaeste.antworten``.
"""

from __future__ import annotations

from typing import Any, Final

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views import View

from . import gaeste, umfrage
from .models import Terminumfrage, UmfrageGast

VORLAGE: Final = "work/termine/umfrage_gast.html"
#: Cookie mit dem eigenen (signierten) Token des Gastes, je Umfrage; über HTTPS nur sicher, nur für die Gastseiten
COOKIE_DAUER: Final = 60 * 60 * 24 * 120


def _cookie_name(umfrage_obj: Terminumfrage) -> str:
    return f"wu_{umfrage_obj.pk.hex[:16]}"


def _ohne_speichern(antwort: HttpResponse) -> HttpResponse:
    antwort["Cache-Control"] = "no-store"
    # Nicht ``no-referrer``: Dann schicken Browser beim Absenden ``Origin: null``, und die CSRF-Prüfung lehnt ab.
    # ``same-origin`` gibt den Link ebenfalls nicht an fremde Seiten weiter.
    antwort["Referrer-Policy"] = "same-origin"
    antwort["X-Robots-Tag"] = "noindex, nofollow"
    return antwort


def _kontext(umfrage_obj: Terminumfrage, gast: UmfrageGast | None, **mehr: Any) -> dict[str, Any]:
    vorschlaege = list(umfrage_obj.vorschlaege.order_by("start"))
    meine: dict[str, str] = {}
    if gast is not None:
        meine = {str(vorschlag_id): wahl for vorschlag_id, wahl in gast.antworten.values_list("vorschlag_id", "wahl")}
    sichtbar = gaeste.ergebnis_sichtbar(umfrage_obj, hat_geantwortet=bool(meine))
    zahlen = gaeste.zaehlen(umfrage_obj) if sichtbar else {}
    zeilen = []
    for vorschlag in vorschlaege:
        start = timezone.localtime(vorschlag.start)
        zeilen.append(
            {
                "id": str(vorschlag.pk),
                "zeit": umfrage.zeit(vorschlag),
                "wochentag": umfrage.TAGE[start.weekday()],
                "meine": meine.get(str(vorschlag.pk), ""),
                "zahlen": zahlen.get(vorschlag.pk),
                "festgelegt": vorschlag.festgelegt,
            }
        )
    name = ""
    if gast is not None:
        ablage: Any = gast
        name = ablage.get_name_decrypted() or ""
    hinweis = ""
    if not sichtbar:
        hinweis = (
            "Die Zahl der Zusagen sehen Sie nach Ihrer Antwort."
            if umfrage_obj.ergebnis_sichtbar == Terminumfrage.ERGEBNIS_NACH_ANTWORT
            else "Die Zahl der Zusagen sehen Sie nach der Antwortfrist."
        )
    ablage_umfrage: Any = umfrage_obj
    return {
        "state": "ok",
        "umfrage": umfrage_obj,
        "organisation": umfrage_obj.organization.name,
        "beschreibung": ablage_umfrage.get_description_decrypted() or "",
        "zeilen": zeilen,
        "offen": gaeste.nimmt_antworten(umfrage_obj),
        "ergebnis_sichtbar": sichtbar,
        "ergebnis_hinweis": hinweis,
        "name": name,
        "gast": gast,
        "name_max": gaeste.NAME_MAX,
        **mehr,
    }


class _GastSeite(View):
    http_method_names = ["get", "post"]

    def _render(self, request: HttpRequest, kontext: dict[str, Any], status: int = 200) -> HttpResponse:
        return _ohne_speichern(render(request, VORLAGE, kontext, status=status))

    #: Salz der Tokens dieser Seite (für die Drosselung: nur gefälschte Signaturen zählen)
    salz = gaeste.SALZ_LINK

    def _ungueltig(self, request: HttpRequest, token: str) -> HttpResponse:
        if not gaeste.signatur_gueltig(token, self.salz):
            gaeste.fehler_merken(request)
        return self._render(request, {"state": "ungueltig"}, status=404)

    def _gedrosselt(self, request: HttpRequest) -> HttpResponse:
        return self._render(request, {"state": "gedrosselt"}, status=429)

    def _finden(self, request: HttpRequest, token: str) -> tuple[Terminumfrage | None, UmfrageGast | None]:
        raise NotImplementedError

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        if gaeste.gedrosselt(request):
            return self._gedrosselt(request)
        umfrage_obj, gast = self._finden(request, token)
        if umfrage_obj is None:
            return self._ungueltig(request, token)
        return self._render(request, _kontext(umfrage_obj, gast))

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        if gaeste.gedrosselt(request):
            return self._gedrosselt(request)
        umfrage_obj, gast = self._finden(request, token)
        if umfrage_obj is None:
            return self._ungueltig(request, token)
        wahlen = {
            name.removeprefix("wahl-"): str(wert) for name, wert in request.POST.items() if name.startswith("wahl-")
        }
        try:
            gespeichert = gaeste.antworten(umfrage_obj, request.POST.get("name", ""), wahlen, gast)
        except gaeste.AntwortAbgelehntError as fehler:
            kontext = _kontext(umfrage_obj, gast, fehler=str(fehler), eingabe_name=request.POST.get("name", ""))
            return self._render(request, kontext, status=422)
        antwort = self._render(
            request,
            _kontext(umfrage_obj, gespeichert, gespeichert_jetzt=True, eigener_link=gaeste.eigener_link(gespeichert)),
        )
        if gast is None:
            antwort.set_cookie(
                _cookie_name(umfrage_obj),
                gaeste.gast_token(gespeichert),
                max_age=COOKIE_DAUER,
                httponly=True,
                secure=request.is_secure(),
                samesite="Lax",
                path="/work/umfrage/",
            )
        return antwort


class UmfrageGastView(_GastSeite):
    """Umfrage über den Link für Gäste; ein gemerkter eigener Link (Cookie) macht daraus das Ändern der Antwort."""

    def _finden(self, request: HttpRequest, token: str) -> tuple[Terminumfrage | None, UmfrageGast | None]:
        umfrage_obj = gaeste.umfrage_zum_link(token)
        if umfrage_obj is None:
            return None, None
        eigenes = request.COOKIES.get(_cookie_name(umfrage_obj))
        gast = gaeste.gast_zum_link(eigenes) if eigenes else None
        if gast is not None and gast.umfrage_id != umfrage_obj.pk:
            gast = None
        return umfrage_obj, gast


class UmfrageGastAntwortView(_GastSeite):
    """Eigene Antwort eines Gastes über seinen eigenen Link ändern."""

    salz = gaeste.SALZ_GAST

    def _finden(self, request: HttpRequest, token: str) -> tuple[Terminumfrage | None, UmfrageGast | None]:
        gast = gaeste.gast_zum_link(token)
        if gast is None:
            return None, None
        return gast.umfrage, gast
