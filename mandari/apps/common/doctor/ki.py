# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfung des KI-Anbieters für ``manage.py doctor`` (Issue #964).

Ohne Kosten: Statt eines Testaufrufs an die Chat-Schnittstelle (das tut ``manage.py ki_anbieter pruefen``) fragt
die Prüfung die Modellliste des eingerichteten Endpunkts ab (``GET …/models``) und schaut, ob die eingetragenen
Modelle dabei sind. Die Zusammenfassungen über die Claude API prüft sie über deren Models API
(``ki_anbieter.pruefe_claude``). Der Schlüssel erscheint nie, vom Endpunkt nur der Host.

Die Zeile der KI-Einstellungen wird nur gelesen, nicht angelegt.
"""

from __future__ import annotations

from typing import Any, Final

import httpx

from .kern import Befund, Kontext, Status, fehler, ok, pruefung, uebersprungen, warnung

_WO: Final = "KI-Einstellungen im Admin; erlaubte Hosts: KI_ERLAUBTE_HOSTS in der .env (docs/KI.md)."
_PRUEFEN: Final = (
    "Testaufruf je Modell: manage.py ki_anbieter pruefen (oder im Admin „Speichern und Verbindung prüfen“)."
)


def _modellliste(basis: str, schluessel: str, zeitgrenze: float) -> tuple[int, list[str]]:
    """HTTP-Status und Kennungen der Modelle; ohne Weiterleitungen, der Host steht fest."""
    zeit = httpx.Timeout(zeitgrenze, connect=min(5.0, zeitgrenze))
    with httpx.Client(timeout=zeit, follow_redirects=False) as client:
        antwort = client.get(basis.rstrip("/") + "/models", headers={"Authorization": f"Bearer {schluessel}"})
    if antwort.status_code != 200:
        return antwort.status_code, []
    try:
        daten = antwort.json()
    except ValueError:
        return antwort.status_code, []
    eintraege = daten.get("data") if isinstance(daten, dict) else None
    if not isinstance(eintraege, list):
        return antwort.status_code, []
    return 200, [str(e.get("id")) for e in eintraege if isinstance(e, dict) and e.get("id")]


def _hauptanbieter(ki: Any, kontext: Kontext) -> Befund | None:
    """Befund des OpenAI-kompatiblen Endpunkts (Work, Bürgerportal); ``None``, wenn keiner eingerichtet ist."""
    from apps.common import ki_anbieter

    if not (ki.provider or ki.api_key_encrypted):
        return None
    endpunkt = ki_anbieter.endpunkt_der_einstellungen(ki)
    if isinstance(endpunkt, str):
        # Feste Gründe aus ki_anbieter (fehlender Schlüssel, Host nicht freigegeben …), nie ein Wert
        return fehler(f"eingerichtet, aber nicht nutzbar: {endpunkt}", _WO)
    try:
        status, modelle = _modellliste(endpunkt.base_url, endpunkt.api_key, kontext.zeitgrenze)
    except httpx.TimeoutException:
        return fehler(f"{endpunkt.host}: keine Antwort innerhalb der Zeitgrenze", _WO)
    except httpx.HTTPError as exc:
        return fehler(f"{endpunkt.host}: keine Verbindung ({type(exc).__name__})", f"DNS, Netz, Firewall? {_WO}")
    if status in (401, 403):
        return fehler(f"{endpunkt.host}: Schlüssel abgelehnt (HTTP {status})", _WO)
    if status != 200:
        return warnung(
            f"{endpunkt.host}: Modellliste nicht abrufbar (HTTP {status}), Erreichbarkeit unklar",
            f"Nicht jeder Anbieter bietet /models an. {_PRUEFEN}",
        )
    fehlend = [
        f"Modell {modell} ({zweck}) steht nicht in der Liste des Anbieters"
        for modell, zweck in ki_anbieter.zu_pruefende_modelle(ki)
        if modell not in modelle
    ]
    if fehlend:
        return warnung(
            f"{endpunkt.host}: Schlüssel angenommen, {len(fehlend)} Modell(e) unbekannt",
            f"Modellnamen in den KI-Einstellungen prüfen. {_PRUEFEN}",
            fehlend,
        )
    return ok(f"{endpunkt.host}: Schlüssel angenommen, alle eingetragenen Modelle angeboten")


#: Reihenfolge der Schwere, um Teilbefunde zusammenzufassen
_SCHWERE: Final = {Status.OK: 0, Status.UEBERSPRUNGEN: 0, Status.WARNUNG: 1, Status.FEHLER: 2}


@pruefung("ki", "KI-Anbieter", rang=70)
def pruefe_ki(kontext: Kontext) -> Befund:
    from django.conf import settings

    from apps.common import ki_anbieter
    from apps.common.models import AISettings

    if getattr(settings, "DEMO_INSTANCE", False):
        return uebersprungen("öffentliche Demo: KI immer aus")
    try:
        ki = AISettings.objects.filter(pk=1).first() or AISettings()
    except Exception as exc:  # noqa: BLE001 - etwa fehlende Tabelle vor der ersten Migration
        return fehler(f"KI-Einstellungen nicht lesbar ({type(exc).__name__})", "Datenbank erreichbar und migriert?")
    haupt = _hauptanbieter(ki, kontext)
    claude = ki_anbieter.claude_der_einstellungen(ki)
    if haupt is None and claude is None:
        return uebersprungen("kein Anbieter eingerichtet: Die KI-Funktionen sind aus", _WO)

    status = haupt.status if haupt is not None else Status.OK
    meldung = haupt.meldung if haupt is not None else "kein Anbieter für Work, KI-Assistent und KI-Verortung"
    hinweise = [haupt.hinweis] if haupt is not None and haupt.hinweis else []
    zeilen = list(haupt.einzelheiten) if haupt is not None else []
    if isinstance(claude, str):
        zeilen.append(f"Zusammenfassungen (Claude): {claude}")
        status = max(status, Status.WARNUNG, key=_SCHWERE.__getitem__)
    elif claude is not None:
        ergebnis = ki_anbieter.pruefe_claude(claude, zeitgrenze=kontext.zeitgrenze)
        zeilen.append(f"Zusammenfassungen (Claude), Modell {ergebnis.modell}: {ergebnis.meldung}")
        if not ergebnis.ok:
            status = max(status, Status.WARNUNG, key=_SCHWERE.__getitem__)
    if status is not Status.OK and _WO not in " ".join(hinweise):
        hinweise.append(_WO)
    return Befund(status, meldung, " ".join(hinweise), tuple(zeilen))
