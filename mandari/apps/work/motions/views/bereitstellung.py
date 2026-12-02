# SPDX-License-Identifier: AGPL-3.0-or-later
"""
KI-Credits über die Provisioning-API v2 (Issue #1641): Stand lesen und gekaufte Credits gutschreiben.

Die Adresse liegt unter ``/api/provisioning/v2/work/<ref>/ai-credits`` und nutzt Schlüssel und Netzgrenze der
Provisioning-API v2 (``ProvisioningV2View``). Die Ansicht gehört zu Work, weil die Credits Work gehören: Die Plattform
(``apps.provisioning``) importiert keine Fachmodule (Vertrag ``plattform-fachfrei``). Eingebunden wird sie nur mit
eingeschaltetem Work (``mandari/urls.py``, ``nur_mit``).
"""

from __future__ import annotations

import logging
from typing import Any

from django.http import HttpRequest, JsonResponse

from apps.provisioning.v2 import selectors
from apps.provisioning.v2.services import ProvisioningError, is_valid_ref, validation_error
from apps.provisioning.v2.views import ProvisioningV2View, json_body
from apps.work.motions import ki_credits

logger = logging.getLogger(__name__)

#: Höchste Menge je Gutschrift (Schutz vor Tippfehlern im Kundenportal)
HOECHSTENS_CREDITS = 10_000_000
FELDER = frozenset({"credits", "reference", "note"})
#: Feste Meldung, wenn ``ki_credits.aufladen`` trotz geprüfter Eingaben ablehnt; der Grund steht im Log
AUFLADUNG_ABGELEHNT = "Gutschrift mit dieser Menge nicht möglich"


def stand_als_dict(organization: Any) -> dict[str, int]:
    """Stand des laufenden Monats in ganzen Credits: frei im Monat, verbraucht, übrig, gekauftes Guthaben."""
    werte = ki_credits.stand(organization).als_dict()
    return {
        "month": werte["monat"],
        "month_used": werte["verbraucht"],
        "month_remaining": werte["rest"],
        "balance": werte["guthaben"],
    }


def _eingaben(data: object) -> tuple[int, str, str]:
    """``credits`` (ganze Zahl ≥ 1), ``reference`` (1–100 Zeichen), ``note`` (höchstens 200); sonst Fehler 400."""
    if not isinstance(data, dict):
        raise validation_error({"__all__": "JSON-Objekt erwartet"})
    fehler: dict[str, str] = {str(feld): "unbekanntes Feld" for feld in sorted(set(data) - FELDER, key=str)}
    roh = data.get("credits")
    credits = 0
    if not isinstance(roh, int) or isinstance(roh, bool):
        fehler["credits"] = "ganze Zahl erwartet"
    elif not 1 <= roh <= HOECHSTENS_CREDITS:
        fehler["credits"] = f"zwischen 1 und {HOECHSTENS_CREDITS} erwartet"
    else:
        credits = roh
    texte: dict[str, str] = {}
    for feld, laenge, pflicht in (("reference", 100, True), ("note", 200, False)):
        wert = data.get(feld, "")
        if not isinstance(wert, str):
            fehler[feld] = "Zeichenkette erwartet"
        elif pflicht and not wert.strip():
            fehler[feld] = "darf nicht leer sein"
        elif len(wert.strip()) > laenge:
            fehler[feld] = f"höchstens {laenge} Zeichen"
        else:
            texte[feld] = wert.strip()
    if fehler:
        raise validation_error(fehler)
    return credits, texte["reference"], texte.get("note", "")


class KiCreditsBereitstellungView(ProvisioningV2View):
    """
    ``GET`` und ``POST /api/provisioning/v2/work/<ref>/ai-credits``.

    ``GET``: freie Credits je Monat der Organisation (``ai_monthly_credits``, ``null`` = Standard) und Stand
    (``ai_credits``). ``POST`` mit ``{"credits": 10000, "reference": "RE-2026-00123", "note": "…"}`` schreibt gut;
    ``reference`` (etwa die Rechnungsnummer) bucht je Organisation genau einmal: Eine Wiederholung antwortet 200 mit
    derselben Buchung und ``"created": false``, eine neue Buchung 201, dieselbe Referenz mit anderer Menge 409.
    """

    def _organisation(self, ref: str) -> Any:
        return selectors.find_by_ref(ref) if is_valid_ref(ref) else None

    def get(self, request: HttpRequest, ref: str) -> JsonResponse:
        organization = self._organisation(ref)
        if organization is None:
            return JsonResponse({"error": "not_found"}, status=404)
        return JsonResponse(
            {
                "ref": organization.provisioning_ref,
                "ai_monthly_credits": organization.ki_credits_monat,
                "ai_credits": stand_als_dict(organization),
            }
        )

    def post(self, request: HttpRequest, ref: str) -> JsonResponse:
        organization = self._organisation(ref)
        if organization is None:
            return JsonResponse({"error": "not_found"}, status=404)
        try:
            credits, referenz, notiz = _eingaben(json_body(request))
            buchung, neu = ki_credits.aufladen(organization, credits=credits, referenz=referenz, notiz=notiz)
            if not neu and buchung.credits != credits:
                raise ProvisioningError(
                    409, "reference_conflict", message="Diese Referenz ist schon mit einer anderen Menge gebucht."
                )
        except ValueError as exc:
            if isinstance(exc, ki_credits.AufladungError):
                # Ausnahmetexte gehören ins Log, nicht in die Antwort (CodeQL py/stack-trace-exposure)
                logger.info("KI-Credits für %s nicht gutgeschrieben: %s", organization.provisioning_ref, exc)
                return JsonResponse(validation_error({"credits": AUFLADUNG_ABGELEHNT}).payload(), status=400)
            return JsonResponse({"error": "invalid_json"}, status=400)
        except ProvisioningError as exc:
            return JsonResponse(exc.payload(), status=exc.status)
        return JsonResponse(
            {
                "ref": organization.provisioning_ref,
                "reference": buchung.referenz,
                "credits": int(buchung.credits),
                "balance_after": int(buchung.stand_danach),
                "booked_at": buchung.created_at.isoformat(),
                "created": neu,
                "ai_credits": stand_als_dict(organization),
            },
            status=201 if neu else 200,
        )
