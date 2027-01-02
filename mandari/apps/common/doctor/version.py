# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfung ``aktualisierung`` für ``manage.py doctor`` (Issue #1949): Spielt die Installation Patch-Versionen selbst ein,
und ist sie auf dem Stand? Ohne ``AUTO_UPDATE`` fragt die Prüfung nirgends nach.
"""

from __future__ import annotations

from django.conf import settings

from apps.common import aktualisierung

from .kern import Befund, Kontext, ok, pruefung, uebersprungen, warnung


@pruefung("aktualisierung", "Automatische Updates", rang=13)
def pruefe_aktualisierung(kontext: Kontext) -> Befund:
    modus = settings.AUTO_UPDATE
    if modus not in (aktualisierung.PATCH, aktualisierung.ALLE):
        return uebersprungen(
            "abgeschaltet: Sicherheitskorrekturen kommen nur mit einem Update von Hand",
            "Einrichten mit ./update.sh --auto-einrichten (DEPLOYMENT.md, „Automatische Updates“).",
        )
    try:
        stand = aktualisierung.stand(zeitgrenze=kontext.zeitgrenze * 0.8)
    except aktualisierung.NichtAbrufbar as exc:
        return warnung(
            f"Liste der Releases nicht abrufbar ({exc}): Neue Versionen bleiben unbemerkt",
            "Ausgehende Verbindungen (HTTPS) zu api.github.com erlaubt?",
        )
    ziel = stand.ziel(modus)
    if ziel:
        return warnung(
            f"{stand.laufend} läuft, {ziel} ist erschienen und kommt in der nächsten Nacht",
            f"Sofort: ./update.sh --tag {ziel}. Bleibt die Meldung länger stehen: logs/auto-update.log.",
        )
    if stand.neue_linie:
        zusatz = " mit Sicherheitskorrekturen" if stand.sicherheit else ""
        return warnung(
            f"{stand.laufend} läuft, die neue Version {stand.neue_linie}{zusatz} wartet auf Ihre Freigabe",
            f"Einspielen mit ./update.sh --tag {stand.neue_linie}; unterstützt wird nur die jüngste Version.",
        )
    return ok(f"{stand.laufend} ist die jüngste Version")
