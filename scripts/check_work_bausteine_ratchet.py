# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ratchet für Work im neuen Erscheinungsbild (Issue #951): Flächen, Knöpfe, Hinweiskästen, Formularfelder und
Überlagerungen von Hand statt aus den Bausteinen dürfen nur weniger werden.

Gezählt wird in den Vorlagen des neuen Erscheinungsbilds von Work: Seiten mit ``{% block gestaltung %}neu`` und alle
Vorlagen in Ordnern ``neu/``, ``rahmen/``, ``sitzung/`` und ``vorbereitung/`` unter ``mandari/templates/work``. Die
Bausteine selbst (``templates/cotton``) zählen nicht. Erkannt wird Markup, das einen Baustein nachbaut:

- ``knopf``: ``<button>`` oder ``<a>`` mit Innenabstand, Rundung und Fläche oder Rahmen (statt ``c-ui.button``,
  ``c-ui.text-button``, ``c-ui.symbolknopf``)
- ``flaeche``: Element mit Rundung, Rahmen und weißer Fläche (statt ``c-ui.card``, ``c-rahmen.abschnitt``)
- ``hinweis``: farbige Hinweisfläche mit Rahmen (statt ``c-ui.alert``, ``c-rahmen.band``)
- ``feld``: Eingabefeld, Auswahl oder Textbereich mit eigenem Rahmen (statt ``c-form.*``)
- ``ueberlagerung``: ``fixed inset-0`` (statt ``c-ui.modal``, ``c-ui.alpine-modal``, ``c-ui.seitenblatt``)

Die Baseline liegt in ``scripts/work_bausteine_baseline.json``. Steigt ein Wert, schlägt der Lauf fehl; sinkt er, mit
``--update`` nachziehen (im selben PR committen). ``--verbose`` nennt die Fundstellen.

Aufruf:  python scripts/check_work_bausteine_ratchet.py [--update] [--verbose]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

VORLAGEN = Path("mandari/templates/work")
BASELINE = Path("scripts/work_bausteine_baseline.json")
NEUE_ORDNER = {"neu", "rahmen", "sitzung", "vorbereitung"}
GESTALTUNG_NEU = re.compile(r"\{%\s*block gestaltung\s*%\}\s*neu\s*\{%")
TAG = re.compile(
    r"<(button|a|div|section|article|aside|p|input|select|textarea)\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.S
)
KLASSE = re.compile(r"\sclass=\"([^\"]*)\"")
TYP = re.compile(r"\stype=\"([^\"]*)\"")

RUNDUNG = re.compile(r"(?:^|\s)rounded(?:-(?:sm|md|lg|xl|2xl|full))?(?:\s|$)")
RAHMEN = re.compile(r"(?:^|\s)border(?:-\d)?(?:\s|$)")
INNENABSTAND = re.compile(r"(?:^|\s)px-[\d.]+(?:\s|$)")
FLAECHE_KNOPF = re.compile(r"(?:^|\s)bg-(?:primary|red|gray|white|green|amber)-?\d*(?:\s|$)")
WEISS = re.compile(r"(?:^|\s)bg-white(?:\s|$)")
HINWEIS = re.compile(r"(?:^|\s)bg-(?:amber|yellow|red|green|blue|orange)-50(?:\s|$)")
FIXIERT = re.compile(r"(?:^|\s)fixed(?:\s|$)")
VOLLFLAECHIG = re.compile(r"(?:^|\s)inset-0(?:\s|$)")
FELD_OHNE_RAHMEN = {"hidden", "checkbox", "radio", "file", "submit", "button", "range", "color"}


def neue_vorlagen() -> list[Path]:
    dateien = []
    for pfad in sorted(VORLAGEN.rglob("*.html")):
        teile = set(pfad.relative_to(VORLAGEN).parts[:-1])
        if teile & NEUE_ORDNER or GESTALTUNG_NEU.search(pfad.read_text(encoding="utf-8")):
            dateien.append(pfad)
    return dateien


def art(tag: str, attribute: str) -> str | None:
    """Welchen Baustein das Element nachbaut, oder None."""
    treffer = KLASSE.search(attribute)
    klasse = " " + " ".join(treffer.group(1).split()) + " " if treffer and "{" not in treffer.group(1) else ""
    if not klasse:
        return None
    if FIXIERT.search(klasse) and VOLLFLAECHIG.search(klasse):
        return "ueberlagerung"
    if tag in ("input", "select", "textarea"):
        typ = TYP.search(attribute)
        if typ and typ.group(1) in FELD_OHNE_RAHMEN:
            return None
        return "feld" if RAHMEN.search(klasse) and RUNDUNG.search(klasse) else None
    rund, rahmen = bool(RUNDUNG.search(klasse)), bool(RAHMEN.search(klasse))
    if tag in ("button", "a") and rund and INNENABSTAND.search(klasse) and (rahmen or FLAECHE_KNOPF.search(klasse)):
        return "knopf"
    if HINWEIS.search(klasse) and (rahmen or rund):
        return "hinweis"
    if tag not in ("button", "a") and rund and rahmen and WEISS.search(klasse):
        return "flaeche"
    return None


def messen(verbose: bool = False) -> dict[str, int]:
    zaehler = {"knopf": 0, "flaeche": 0, "hinweis": 0, "feld": 0, "ueberlagerung": 0}
    for pfad in neue_vorlagen():
        text = pfad.read_text(encoding="utf-8")
        for treffer in TAG.finditer(text):
            gefunden = art(treffer.group(1), treffer.group(2))
            if not gefunden:
                continue
            zaehler[gefunden] += 1
            if verbose:
                zeile = text.count("\n", 0, treffer.start()) + 1
                print(f"  {gefunden:13s} {pfad.as_posix()}:{zeile}")
    return zaehler


def main(argv: list[str]) -> int:
    aktuell = messen(verbose="--verbose" in argv)
    if not BASELINE.exists() and "--update" not in argv:
        # Ohne Baseline gäbe es nichts zu vergleichen: nicht still bestehen
        print(f"{BASELINE} fehlt; mit --update anlegen und committen.")
        return 1
    if "--update" in argv:
        BASELINE.write_text(json.dumps(aktuell, indent=2) + "\n", encoding="utf-8")
        print("Baseline geschrieben:", json.dumps(aktuell))
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    fehler = False
    for name, wert in aktuell.items():
        grenze = baseline.get(name, wert)
        marke = "FEHLER" if wert > grenze else "OK"
        fehler |= wert > grenze
        print(f"{marke:7s} {name:14s} {wert:4d}  (Baseline {grenze})")
    if fehler:
        print(
            "\nIm neuen Erscheinungsbild von Work bitte die Bausteine nutzen (c-ui.*, c-form.*, c-rahmen.*); "
            "Fundstellen mit --verbose."
        )
        return 1
    gesunken = {k: v for k, v in aktuell.items() if v < baseline.get(k, v)}
    if gesunken:
        print("\nHinweis: Werte gesunken, Baseline mit --update nachziehen:", json.dumps(gesunken))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
