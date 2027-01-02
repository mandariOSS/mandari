# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen und Seite des Schlüsseldienstes (Issue #1697). Die Abfragen sind nur lesend (JSON für das Browser-Modul
``frontend/e2e``); geschrieben wird über die Befehle ``work.e2e_*`` (``apps.work.befehle.e2e``).

Jede Abfrage gilt der eigenen Mitgliedschaft in dieser Organisation; Schlüssel anderer gibt es nur für Mitglieder der
Gruppe (``dienste.teilnehmer``). Antworten werden nie zwischengespeichert.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin

from . import dienste
from .models import E2EGeraet, matrix_kennung, raum_kennung


def _json(daten: Any, status: int = 200) -> JsonResponse:
    antwort = JsonResponse(daten, status=status, safe=False, json_dumps_params={"ensure_ascii": False})
    antwort["Cache-Control"] = "no-store"
    return antwort


def _kontext(ansicht: Any) -> tuple[Any, Any]:
    """Organisation und Mitgliedschaft der Anfrage (``WorkViewMixin`` hat sie vor der View gesetzt)."""
    if ansicht.organization is None or ansicht.membership is None:
        raise Http404("Keine Organisation")
    return ansicht.organization, ansicht.membership


class _E2EAbfrage(WorkViewMixin, View):
    """Grundlage: angemeldet, Mitglied (kein Gast), eines der Rechte der Gruppe."""

    permission_required = list(dienste.RECHTE_GRUPPE)
    permission_require_all = False
    http_method_names = ["get"]


class E2EStatusView(_E2EAbfrage):
    """
    Schalter der Organisation, eigene Kennung, eigene Geräte, Identität, Tresor und Sicherung vorhanden? Eine Identität
    ohne Tresor heißt: Die Einrichtung wurde nicht abgeschlossen, die Seite setzt sie mit dem Passwort neu auf.
    ``tresor_veraltet`` nennt denselben Abbruch bei einem Neueinrichten (der Tresor ist dann noch der bisherige).
    """

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        organization, membership = _kontext(self)
        geraete = [
            {
                "device_id": g.device_id,
                "bezeichnung": g.bezeichnung,
                "angelegt_am": g.angelegt_am.isoformat(),
                "zuletzt_am": g.zuletzt_am.isoformat(),
            }
            for g in E2EGeraet.objects.filter(membership=membership).order_by("angelegt_am")
        ]
        sicherung = dienste.sicherung_lesen(membership)
        huelle, ungehuellt = dienste.sicherung_huelle(membership)
        return _json(
            {
                "aktiv": dienste.ist_aktiv(organization),
                "organisation": str(organization.pk),
                "kennung": matrix_kennung(membership.pk),
                "raum": raum_kennung(organization.pk),
                "geraete": geraete,
                "identitaet": dienste.hat_identitaet(membership),
                "tresor": dienste.tresor_lesen(membership) is not None,
                "tresor_veraltet": dienste.tresor_veraltet(membership),
                "vorherige": (dienste.vorherige_sicherung(membership) or {}).get("bis"),
                "sicherung": sicherung["version"] if sicherung else None,
                "sicherung_huelle": huelle,
                "sicherung_ungehuellt": ungehuellt,
            }
        )


class E2ESyncView(_E2EAbfrage):
    """
    Wartende Nachrichten an ein eigenes Gerät, geänderte Identitäten seit ``seit`` und die Zahl freier Einmalschlüssel
    (``sync`` der Matrix-Schnittstelle, nur der Teil für die Verschlüsselung).
    """

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            geraet = dienste.eigenes_geraet(self.membership, str(request.GET.get("device", "")))
        except dienste.E2EError:
            raise Http404("Gerät unbekannt") from None
        try:
            seit = int(request.GET.get("seit") or 0)
        except ValueError:
            seit = 0
        ereignisse, bis = dienste.nachrichten_abholen(geraet)
        geaendert, stand, ausgeschieden = dienste.aenderungen_seit(self.organization, seit)
        return _json(
            {
                "to_device": ereignisse,
                "bis": bis,
                "device_lists": {"changed": geaendert, "left": ausgeschieden},
                "stand": stand,
                "one_time_key_counts": dienste.einmalschluessel_zaehlen(geraet),
                "unused_fallback_key_types": dienste.freie_ersatzschluessel(geraet),
            }
        )


class E2ESchluesselView(_E2EAbfrage):
    """``keys/query``: Schlüssel der genannten Mitglieder der Gruppe (``?user=…`` mehrfach)."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        kennungen = request.GET.getlist("user")[: dienste.MAX_EMPFAENGER]
        return _json(dienste.schluessel_abfragen(self.organization, self.membership, kennungen))


class E2EMitgliederView(_E2EAbfrage):
    """Wer mitlesen kann: Mitglieder der Gruppe."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        return _json(dienste.mitglieder(self.organization, self.membership))


class E2ESicherungView(_E2EAbfrage):
    """Aktuelle Version der eigenen Schlüsselsicherung (404 ohne Sicherung)."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        sicherung = dienste.sicherung_lesen(self.membership)
        if sicherung is None:
            return _json({"errcode": "M_NOT_FOUND"}, status=404)
        return _json(sicherung)


class E2ESicherungSitzungenView(_E2EAbfrage):
    """Alle eingepackten Sitzungen einer Version der eigenen Sicherung."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            version = int(request.GET.get("version") or 0)
        except ValueError:
            version = 0
        sitzungen = dienste.gesicherte_sitzungen(self.membership, version)
        if sitzungen is None:
            return _json({"errcode": "M_NOT_FOUND"}, status=404)
        return _json(sitzungen)


class E2ETresorView(_E2EAbfrage):
    """Der verschlüsselte Tresor der eigenen Identität (404 ohne Tresor)."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        tresor = dienste.tresor_lesen(self.membership)
        if tresor is None:
            return _json({"errcode": "M_NOT_FOUND"}, status=404)
        # Nach einem Neueinrichten: der frühere Tresor samt Version der früheren Sicherung (30 Tage)
        return _json({"vault": tresor, "vorher": dienste.vorherige_sicherung(self.membership)})


class E2ESeiteView(WorkViewMixin, TemplateView):
    """
    Seite „Ende-zu-Ende-Verschlüsselung“: einrichten, wiederherstellen, Geräte, wer mitlesen kann, Bestätigung. Die
    Inhalte entstehen im Browser (Alpine-Komponente ``e2eEinrichtung``); ohne Recht zur Gruppe 403.
    """

    template_name = "work/e2e/seite.html"
    permission_required = list(dienste.RECHTE_GRUPPE)
    permission_require_all = False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        oben: Any = super()
        context: dict[str, Any] = oben.get_context_data(**kwargs)
        organization, membership = _kontext(self)
        context.update(
            {
                "page_title": "Ende-zu-Ende-Verschlüsselung",
                "e2e_aktiv": dienste.ist_aktiv(organization),
                "darf_einstellen": membership.has_permission("organization.edit"),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Schalter der Organisation: liest nur das Formular, prüfen tut der Befehl."""
        from apps.work.befehle import ausfuehren
        from apps.work.befehle.stammdaten import VERSCHLUESSELUNG

        ergebnis = ausfuehren(request, VERSCHLUESSELUNG, {"e2e_comments": request.POST.get("e2e_comments") == "1"})
        if ergebnis.ok:
            messages.success(request, "Gespeichert.")
        else:
            messages.error(request, ergebnis.meldung)
        organization, _membership = _kontext(self)
        return redirect("work:e2e", org_slug=organization.slug)
