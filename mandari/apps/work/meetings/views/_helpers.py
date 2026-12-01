# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Request-Helfer der Vorbereitungs-Views (Issue #160).

Gelesen wird über ``apps.work.meetings.selectors``, geschrieben über die Befehle in ``apps/work/befehle/vorbereitung.py``
(Issue #1590); hier bleibt nur das Parsen der Anfrage und die einheitliche JSON-Fehlerantwort.
"""

from collections.abc import Mapping
from typing import Any

from django.http import Http404, HttpRequest, JsonResponse

from apps.common.params import json_body
from hub.commands import Ergebnis


def request_payload(request: HttpRequest) -> Mapping[str, Any]:
    """JSON-Body oder Formulardaten als Mapping (beide Varianten werden von der UI genutzt)."""
    if request.content_type == "application/json":
        # Kaputtes JSON oder kein Objekt: leere Angaben (die Fachprüfung meldet dann 400) statt Serverfehler
        return json_body(request) or {}
    return request.POST


def unauthorized() -> JsonResponse:
    """Einheitliche 403-Antwort ohne Mitgliedschaft bzw. Org-Grenze."""
    return JsonResponse({"error": "Unauthorized"}, status=403)


def error_response(message: str, status: int = 400) -> JsonResponse:
    """Fachlicher Fehler als JSON.

    Aufgerufen wird das ausschließlich mit der Meldung eines abgelehnten Befehls (``Ergebnis.meldung``); die ist ein
    fester, für Nutzer:innen formulierter Satz (Sätze der ``PreparationError`` und der Vertragsprüfung). Es fließen
    also keine internen Ausnahmedetails nach außen (CodeQL py/stack-trace-exposure kann das der Datenflussanalyse
    nicht ansehen).
    """
    return JsonResponse({"error": message}, status=status)


def befehl_fehler(ergebnis: Ergebnis) -> JsonResponse:
    """
    Abgelehnter Befehl als Antwort wie bisher: unbekannt oder fremd (404) als ``Http404``, Fehler im Inhalt (422) als
    400 mit der Meldung, sonst der Status des Problems (403 ohne Zugriff, 500 bei einem Fehler des Servers).
    """
    status = ergebnis.problem.status if ergebnis.problem is not None else 500
    if status == 404:
        raise Http404
    return error_response(ergebnis.meldung, 400 if status == 422 else status)
