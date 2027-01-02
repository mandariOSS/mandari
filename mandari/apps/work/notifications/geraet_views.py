# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push-Mitteilungen auf diesem Gerät (Issue #1987): Auskunft und Änderungen für ``frontend/js/push.ts``.

Der Browser legt das Abonnement an, diese Ansicht nennt ihm den öffentlichen Schlüssel der Installation und nimmt das
Ergebnis entgegen. Ändern geht über die Befehle ``work.push_device.*`` (``apps/work/befehle/push.py``).
"""

from __future__ import annotations

import json
from typing import Any, Final, cast

from django.http import HttpRequest, JsonResponse
from django.views import View

from apps.accounts.device_names import browser_name, device_name
from apps.accounts.models import User, UserSession
from apps.accounts.services import SessionService
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle import push as befehle

from . import push, webpush
from .models import PushGeraet

#: So viel schickt der Browser höchstens (Adresse und Schlüssel)
HOECHSTENS_BYTES: Final = 4096


def geraet_name(request: HttpRequest) -> str:
    """„Firefox auf Windows PC“ oder nur „iPhone“; danach findet die Person das Gerät in der Liste wieder."""
    browser, geraet = browser_name(request), device_name(request)
    return f"{browser} auf {geraet}" if browser else geraet


def _anmeldung(request: HttpRequest) -> Any:
    """Eintrag der laufenden Anmeldung in der Geräteliste; fehlt er (alte Sitzung), wird er nachgetragen."""
    schluessel = str(request.session.session_key or "")
    person = cast(User, request.user)
    eintrag = UserSession.objects.filter(user=person, session_key=schluessel).first()
    return eintrag or SessionService.create_session(person, request, schluessel)


class PushGeraetView(WorkViewMixin, View):
    """GET: Schlüssel und Stand dieses Geräts. POST: einrichten, ändern, entfernen, Probe."""

    # Nur Eigenes der Person, auch für Gastzugänge
    guest_allowed = True
    permission_required = None

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> JsonResponse:
        if not push.aktiv():
            return JsonResponse({"angeboten": False})
        geraet = PushGeraet.objects.filter(sitzung__session_key=request.session.session_key, user=request.user).first()  # type: ignore[misc]
        antwort = JsonResponse(
            {
                "angeboten": True,
                "schluessel": webpush.oeffentlicher_schluessel(),
                "anmeldung": str(_anmeldung(request).pk),
                "geraet": str(geraet.pk) if geraet else None,
                "inhalt_zeigen": geraet.inhalt_zeigen if geraet else False,
            }
        )
        antwort["Cache-Control"] = "no-store"
        return antwort

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> JsonResponse:
        try:
            daten = json.loads(request.body) if len(request.body) <= HOECHSTENS_BYTES else None
        except ValueError:
            daten = None
        if not isinstance(daten, dict):
            return JsonResponse({"meldung": "Die Anfrage ist unvollständig."}, status=400)
        aktion = daten.get("aktion")
        inhalt: dict[str, Any]
        if aktion == "einrichten":
            name = befehle.EINRICHTEN
            inhalt = {feld: str(daten.get(feld) or "") for feld in ("endpoint", "p256dh", "auth")}
            inhalt |= {"session": str(_anmeldung(request).pk), "name": geraet_name(request)}
            if isinstance(daten.get("inhalt_zeigen"), bool):
                inhalt["show_content"] = daten["inhalt_zeigen"]
        elif aktion == "aendern":
            name = befehle.AENDERN
            inhalt = {"device": str(daten.get("geraet") or ""), "show_content": bool(daten.get("inhalt_zeigen"))}
        elif aktion in ("entfernen", "probe"):
            name = befehle.ENTFERNEN if aktion == "entfernen" else befehle.PROBE
            inhalt = {"device": str(daten.get("geraet") or "")}
        else:
            return JsonResponse({"meldung": "Unbekannte Aktion."}, status=400)
        ergebnis = ausfuehren(request, name, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            status = ergebnis.problem.status if ergebnis.problem is not None else 400
            return JsonResponse({"meldung": ergebnis.meldung}, status=status)
        geraet = PushGeraet.objects.filter(user=request.user, sitzung__session_key=request.session.session_key).first()  # type: ignore[misc]
        return JsonResponse(
            {
                "geraet": str(geraet.pk) if geraet else None,
                "inhalt_zeigen": geraet.inhalt_zeigen if geraet else False,
            }
        )
