# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erscheinungsbild eines gebuchten Bürgerportals (Epic #2040): aus den Angaben der Kommune wird CSS.

Die Kommune gibt wenige Werte vor (Farben, Schrift, Ecken, Aufbau). Daraus entstehen hier die CSS-Variablen, aus denen
die Oberfläche ihre Farben, Rundungen und Schriften liest (``static/css/gestaltung.css``, ``portal-kommune.css``).
Kontraste rechnet mandari selbst: Auf jeder Fläche der Kommune steht schwarze oder weiße Schrift, je nachdem, was nach
WCAG 2.2 lesbar ist; die Stufen der Hauptfarbe kommen aus ``farbskala``. Eine Kommune kann so keine unlesbare Fläche
einstellen, nur mit eigenen CSS-Regeln, die der Betrieb einträgt und prüft.

Alle Werte sind beim Speichern geprüft (``models_portal``); was hier trotzdem nicht passt, fällt weg.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from django.core.exceptions import ValidationError
from django.templatetags.static import static

from apps.common import schriften

from .farbskala import MINDESTKONTRAST, WEISS, hex_zu_rgb, kontrast
from .models_portal import EIGENE_SCHRIFT, Kommunenportal, css_pruefen

if TYPE_CHECKING:
    from django.db.models.fields.files import FieldFile

#: Dunkle Schrift der Oberfläche (``--foreground``)
TINTE: Final = "#111827"
_FARBE: Final = re.compile(r"#[0-9a-fA-F]{6}")
#: Grundwert der Rundungen (``--radius``). „Eckig“ ist negativ, weil die Karten 4 px dazurechnen; der Browser setzt
#: negative Ergebnisse auf 0
_RADIUS: Final[dict[str, str]] = {
    Kommunenportal.Ecken.ECKIG: "calc(0px - 4px)",
    Kommunenportal.Ecken.LEICHT: "0.25rem",
    Kommunenportal.Ecken.RUND: "0.625rem",
}
#: Familie der eigenen Schrift im ``@font-face``; der Dateiname steht nie im CSS-Namen
_EIGENE_FAMILIE: Final = "Schrift der Kommune"
_RUECKFALL: Final = "system-ui, -apple-system, 'Segoe UI', Roboto, Arial, sans-serif"


def farbe(wert: str | None) -> str | None:
    """Farbe ``#rrggbb`` oder ``None``, wenn sie fehlt oder ein anderes Format hat."""
    return wert if wert and _FARBE.fullmatch(wert) else None


def schrift_auf(flaeche: str) -> str:
    """Lesbare Schriftfarbe auf einer Fläche: Weiß, sonst die Tinte der Oberfläche, sonst Schwarz."""
    grund = hex_zu_rgb(flaeche)
    if kontrast(WEISS, grund) >= MINDESTKONTRAST:
        return "#ffffff"
    return TINTE if kontrast(hex_zu_rgb(TINTE), grund) >= MINDESTKONTRAST else "#000000"


def ist_dunkel(flaeche: str | None) -> bool:
    """Steht auf der Fläche weiße Schrift? Dann passt das Logo für dunkle Flächen."""
    return bool(farbe(flaeche)) and schrift_auf(str(flaeche)) == "#ffffff"


def _schriftdatei(familie: str, gewicht: str, url: str, form: str = "woff2") -> str:
    return (
        f'@font-face {{ font-family: "{familie}"; font-style: normal; font-weight: {gewicht}; font-display: swap; '
        f'src: url("{url}") format("{form}"); }}'
    )


def _dateiadresse(datei: FieldFile) -> str:
    """Adresse einer hochgeladenen Datei für ``url("…")``; Anführungszeichen und Rückstriche kommen darin nicht vor."""
    return re.sub(r'["\\\s]', "", datei.url)


def _familie(schluessel: str, portal: Kommunenportal) -> tuple[str, list[str]]:
    """``font-family`` und ``@font-face`` zu einer Schrift der Auswahl; leer für Inter (lädt das Layout ohnehin)."""
    if schluessel == EIGENE_SCHRIFT and portal.schrift_datei:
        fett = bool(portal.schrift_datei_fett)
        # Ohne eigene fette Datei gilt die eine für alle Stärken (variable Schrift); der Browser setzt sonst selbst fett
        dateien = [_schriftdatei(_EIGENE_FAMILIE, "400" if fett else "100 900", _dateiadresse(portal.schrift_datei))]
        if fett:
            dateien.append(_schriftdatei(_EIGENE_FAMILIE, "700", _dateiadresse(portal.schrift_datei_fett)))
        return f'"{_EIGENE_FAMILIE}", {_RUECKFALL}', dateien
    schrift = next((s for s in schriften.SCHRIFTEN if s.schluessel == schluessel), None)
    if schrift is None or schluessel == "inter":
        return "", []
    form = "truetype" if schrift.unveraendert else "woff2"
    dateien = [
        _schriftdatei(schrift.name, str(schnitt.gewicht), static(schrift.datei(schnitt)), form)
        for schnitt in schrift.schnitte
        if not schnitt.kursiv
    ]
    return schrift.css_stapel, dateien


def css(portal: Kommunenportal) -> str:
    """
    Regeln des Portals für das ``<style nonce>`` im Kopf der Seite: Schriftdateien, Variablen, eigene Regeln.

    Die Stufen der Hauptfarbe schreibt das Layout wie bei jeder Kommune mit Akzentfarbe selbst.
    """
    variablen: list[str] = [f"--radius: {_RADIUS.get(portal.ecken, _RADIUS[Kommunenportal.Ecken.RUND])}"]
    for name, wert in (("kopf", portal.kopf_farbe), ("fuss", portal.fuss_farbe)):
        flaeche = farbe(wert)
        if flaeche:
            variablen += [f"--portal-{name}: {flaeche}", f"--portal-{name}-schrift: {schrift_auf(flaeche)}"]
    streifen = farbe(portal.streifen_farbe)
    if streifen:
        variablen.append(f"--portal-streifen: {streifen}")

    text, dateien = _familie(portal.schrift, portal)
    if text:
        variablen.append(f"--font-sans: {text}")
    ueberschrift = portal.schrift_ueberschriften
    if ueberschrift and ueberschrift != portal.schrift:
        familie, weitere = _familie(ueberschrift, portal)
        # Inter als Überschrift neben einer anderen Textschrift: Die Familie lädt das Layout, hier nur ihr Name
        variablen.append(f"--portal-ueberschrift: {familie or f'Inter, {_RUECKFALL}'}")
        dateien += weitere

    # Zwei Klassen im Selektor: gewinnt gegen :root und .dark in gestaltung.css, unabhängig von der Reihenfolge
    regeln = [*dateien, 'html[data-portal="insight"][data-kommunenportal] { ' + "; ".join(variablen) + "; }"]
    if portal.eigene_regeln:
        try:
            css_pruefen(portal.eigene_regeln)
        except ValidationError:
            pass  # am Admin vorbei gespeichert: lieber ohne eigene Regeln als unsicher
        else:
            regeln.append(portal.eigene_regeln)
    return "\n".join(regeln)
