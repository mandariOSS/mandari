# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Druckpaket der Satz-Kette (Issue #1584): alle Dateien, mit denen headless Chromium ein Dokument genau wie die
Seitenansicht des Editors setzt (``apps/common/pdf_chromium.py``).

Gemeinsam für Dokumente in Work (``apps/work/motions/druck.py``) und Vorlagen in Session (Issue #150,
``apps/session/services/vorlage_ausgabe.py``). Die Druckansicht ``templates/satz/druck.html`` lädt das gebündelte
Skript ``satz-druck.js`` (``frontend/satz/druck.ts``); das Paket enthält nur flache Dateinamen: ``index.html``, das
Skript, ``dokument-satz.css``, ``dokument-druck.css``, weitere Stile des Aufrufers und je verwendeter Schrift ihre
Schnitte samt einer passenden ``schriften.css``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from django.conf import settings
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string

from apps.common import schriften

#: Klassisches Skript der Druckansicht im Vite-Ausgabeordner: Chromium lädt die Seite aus Dateien, dort gehen keine
#: ES-Module (frontend/vite/satz-druck.ts)
SKRIPT = "satz-druck.js"
#: Vorlage der Druckansicht (Paket für Chromium und Ansicht im Browser)
VORLAGE = "satz/druck.html"
_SCHRIFT_IM_TEXT_RE = re.compile(r"font-family:\s*(&quot;[^&]{1,64}&quot;|&#x27;[^&]{1,64}&#x27;|[^;\"]{1,64})")


class DruckNichtMoeglichError(RuntimeError):
    """Das Druckpaket lässt sich nicht bauen (z. B. fehlt das gebaute Frontend)."""


def verwendete_schriften(inhalt: str, basis: str) -> list[schriften.Schrift]:
    """Grundschrift des Dokuments und alle Schriften, die der Text an Stellen setzt (Reihenfolge wie im Text)."""
    gefunden: dict[str, schriften.Schrift] = {}
    erste = schriften.schrift(basis) or schriften.aufloesen(None)
    gefunden[erste.schluessel] = erste
    # Code setzt der Satz in Cousine (dokument-satz.css)
    if "<code" in inhalt or "<pre" in inhalt:
        cousine = schriften.schrift("cousine")
        if cousine is not None:
            gefunden.setdefault(cousine.schluessel, cousine)
    for treffer in _SCHRIFT_IM_TEXT_RE.finditer(inhalt):
        name = treffer.group(1).replace("&quot;", '"').replace("&#x27;", "'")
        schrift = schriften.finden(name)
        if schrift is not None:
            gefunden.setdefault(schrift.schluessel, schrift)
    return list(gefunden.values())


def schriften_css(liste: list[schriften.Schrift]) -> str:
    """``@font-face`` für flache Dateinamen (Paket für Chromium)."""
    regeln = []
    for schrift in liste:
        for schnitt in schrift.schnitte:
            datei = Path(schrift.datei(schnitt)).name
            format_ = "truetype" if schrift.unveraendert else "woff2"
            regeln.append(
                f'@font-face {{ font-family: "{schrift.name}"; font-style: {"italic" if schnitt.kursiv else "normal"}; '
                f'font-weight: {schnitt.gewicht}; font-display: block; src: url("{datei}") format("{format_}"); }}'
            )
    return "\n".join(regeln) + "\n"


def statisch(pfad: str) -> bytes:
    """Inhalt einer statischen Datei; ``DruckNichtMoeglichError``, wenn sie fehlt."""
    gefunden = finders.find(pfad)
    if not gefunden:
        raise DruckNichtMoeglichError(f"Statische Datei fehlt: {pfad}")
    datei = gefunden if isinstance(gefunden, str) else cast("list[str]", gefunden)[0]
    try:
        return Path(datei).read_bytes()
    except OSError as fehler:
        raise DruckNichtMoeglichError(f"Statische Datei nicht lesbar: {pfad}") from fehler


def druck_skript() -> bytes:
    """Gebündelte Druckansicht (static/dist/satz-druck.js, frontend/vite/satz-druck.ts)."""
    pfad = Path(str(settings.DJANGO_VITE["default"]["manifest_path"])).parent / SKRIPT
    if not pfad.exists():
        raise DruckNichtMoeglichError("Frontend ist nicht gebaut (static/dist/satz-druck.js fehlt)")
    try:
        return pfad.read_bytes()
    except OSError as fehler:
        raise DruckNichtMoeglichError("static/dist/satz-druck.js nicht lesbar") from fehler


def paket(kontext: dict[str, Any], *, zusatz_schriften: Iterable[str] = ()) -> dict[str, bytes]:
    """
    Alle Dateien für die PDF-Erzeugung über Chromium aus dem Kontext der Druckansicht (``title``, ``konfig``,
    ``inhalt``, ``zusatz_css``; ``paket`` ist gesetzt). ``zusatz_schriften``: Schlüssel weiterer Schriften, die nicht
    im Text stehen (etwa die der Seitenzahl eines treu übernommenen PDFs).
    """
    liste = verwendete_schriften(kontext["inhalt"], kontext["konfig"]["schrift"]["schluessel"])
    for schluessel in zusatz_schriften:
        schrift = schriften.schrift(schluessel)
        if schrift is not None and all(s.schluessel != schrift.schluessel for s in liste):
            liste.append(schrift)
    # Chromium lädt die Schriften des Texts selbst nach: Die Konfiguration nennt alle, die das Paket mitbringt
    kontext["konfig"]["schriften"] = [{"schluessel": s.schluessel, "name": s.name} for s in liste]
    dateien: dict[str, bytes] = {
        "index.html": render_to_string(VORLAGE, kontext).encode("utf-8"),
        "dokument-satz.css": statisch("css/dokument-satz.css"),
        "dokument-druck.css": statisch("css/dokument-druck.css"),
        "schriften.css": schriften_css(liste).encode("utf-8"),
        SKRIPT: druck_skript(),
    }
    for datei in kontext.get("zusatz_css") or ():
        dateien[datei] = statisch(f"css/{datei}")
    for schrift in liste:
        for schnitt in schrift.schnitte:
            pfad = schrift.datei(schnitt)
            dateien[Path(pfad).name] = statisch(pfad)
    return dateien
