# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin-Seite „Integrationen“ (Issue #964): dieselben Prüfungen wie ``manage.py doctor``, auf Knopfdruck.

Nur für Superuser. Die Seite selbst prüft nichts; erst das abgeschickte Formular (POST) startet den Lauf, denn
einige Prüfungen fragen Dienste außerhalb an (Mailserver, Objektspeicher, KI-Anbieter, Geodienste). Der Lauf
dauert höchstens die Zeitgrenze (``ZEITGRENZE_ADMIN``); die Ausgabe ist dieselbe wie im Befehl, also ohne
Geheimnisse (zweites Netz eingeschlossen). Der Abgleich mit der ``.env`` fehlt hier: Die Datei liegt nicht im
Container. Testknöpfe, die etwas auslösen (Testmail, KI-Testaufruf), bleiben an ihren Stellen und sind verlinkt.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Final

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse

from apps.common.doctor import Kontext, Status, ausfuehren, gesamtstatus, registrierte
from apps.common.doctor.umgebung import geheime_werte

logger = logging.getLogger(__name__)

TEMPLATE: Final = "admin/common/integrationen.html"
#: Kürzer als im Befehl: Die Seite wartet im Webprozess auf das Ergebnis
ZEITGRENZE_ADMIN: Final = 8.0
#: Nur im Befehl sinnvoll (braucht die .env der Installation)
NUR_IM_BEFEHL: Final = frozenset({"umgebung-datei"})

DOKU: Final = "https://docs.mandari.de/betrieb/"
#: Weiterführende Seite je Prüfung (docs.mandari.de)
VERWEISE: Final = {
    "umgebung": "konfiguration/",
    "aktualisierung": "konfiguration/",
    "datenbank": "konfiguration/",
    "cache": "konfiguration/",
    "smtp": "konfiguration/",
    "objektspeicher": "dokument-cache/",
    "suchindex": "konfiguration/",
    "ingestor": "quellen-anbinden/",
    "aufgaben": "monitoring/",
    "worker": "monitoring/",
    "schalter": "konfiguration/",
    "ki": "konfiguration/",
    "texterkennung": "dokument-cache/",
    "texterkennung-extern": "dokument-cache/",
    "geodienste": "konfiguration/",
}
#: Testknöpfe an ihren Stellen im Admin: Prüfung → (Beschriftung, Name der Admin-Adresse, Argumente)
TESTKNOEPFE: Final = {
    "smtp": ("Test-E-Mail senden (Systemeinstellungen)", "admin:common_sitesettings_changelist", ()),
    "ki": ("Verbindung je Modell prüfen (KI-Einstellungen)", "admin:common_aisettings_changelist", ()),
}

_KLASSE: Final = {
    Status.OK: "ok",
    Status.WARNUNG: "warnung",
    Status.FEHLER: "fehler",
    Status.UEBERSPRUNGEN: "uebersprungen",
}
_ETIKETT: Final = {
    Status.OK: "OK",
    Status.WARNUNG: "Warnung",
    Status.FEHLER: "Fehler",
    Status.UEBERSPRUNGEN: "Übersprungen",
}


def _adresse(name: str) -> str:
    try:
        return reverse(name)
    except NoReverseMatch:
        return ""


def integrationen_view(model_admin: Any, request: HttpRequest) -> HttpResponse:
    """GET zeigt die Seite, POST prüft. ``admin_site.admin_view`` hat Anmeldung und Staff geprüft."""
    user: Any = request.user
    if not (user.is_active and user.is_superuser):
        raise PermissionDenied
    pruefungen = [eintrag for eintrag in registrierte() if eintrag.name not in NUR_IM_BEFEHL]
    zeilen: list[dict[str, Any]] = []
    gesamt = ""
    if request.method == "POST":
        ergebnisse = ausfuehren(pruefungen, Kontext(zeitgrenze=ZEITGRENZE_ADMIN), geheime_werte(dict(os.environ)))
        logger.info(
            "Integrationen im Admin geprüft: %s",
            ", ".join(f"{ergebnis.name}={ergebnis.status.value}" for ergebnis in ergebnisse),
        )
        gesamt = _KLASSE[gesamtstatus(ergebnisse)]
        for ergebnis in ergebnisse:
            knopf = TESTKNOEPFE.get(ergebnis.name)
            zeilen.append(
                {
                    "ergebnis": ergebnis,
                    "klasse": _KLASSE[ergebnis.status],
                    "etikett": _ETIKETT[ergebnis.status],
                    "doku": DOKU + VERWEISE.get(ergebnis.name, ""),
                    "test_titel": knopf[0] if knopf else "",
                    "test_url": _adresse(knopf[1]) if knopf else "",
                }
            )
    context = {
        **model_admin.admin_site.each_context(request),
        "title": "Integrationen",
        "opts": model_admin.model._meta,
        "pruefungen": pruefungen,
        "zeilen": zeilen,
        "gesamt": gesamt,
        "zeitgrenze": ZEITGRENZE_ADMIN,
        "doku": DOKU,
    }
    return TemplateResponse(request, TEMPLATE, context)
