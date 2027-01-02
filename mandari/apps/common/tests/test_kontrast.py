# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesbarer Text in Work, Session und Insight (Issue #1967): mindestens 4,5 : 1 auf jeder Fläche (WCAG 1.4.3).

- Die Farbpaare rechnet der Test aus ``gestaltung.css`` und den Kennfarben in ``tailwind-grundregeln.css`` nach, je
  Produkt hell und dunkel.
- ``text-gray-400`` erreicht auf Weiß nur 2,7 : 1, ``dark:text-gray-500`` auf dunklen Flächen ebenso wenig. Beide sind
  nur an Symbolen ohne eigene Aussage erlaubt; gedämpfter Text heißt ``text-gray-500 dark:text-gray-400``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings

Farbe = tuple[float, float, float]

CSS = Path(settings.BASE_DIR) / "static" / "css"
VORLAGEN = Path(settings.BASE_DIR) / "templates"

#: Je Produkt der Block mit seinen Kennfarben
PRODUKTE = {"work": ":root", "session": '[data-portal="session"]', "insight": '[data-portal="insight"]'}
TEXTE = ("foreground", "muted-foreground", "primary-text")
FLAECHEN = ("grund", "background", "card", "kopf", "popover", "muted", "accent", "sidebar")

#: Immer dunkle Seite (Live-Kino); Plattform-Verwaltung mit eigenem Stylesheet
AUSGENOMMEN = ("pages/meetings/live_kino.html", "admin/")
_ZU_HELL = re.compile(r"(?<![\w:/-])text-gray-(?:300|400)(?![\w/-])|(?<![\w:-])dark:text-gray-(?:500|600)(?![\w/-])")


def _bloecke(css: str, kopf: str) -> str:
    """Inhalt aller Blöcke mit genau diesem Kopf."""
    ohne_kommentare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return "\n".join(
        inhalt for name, inhalt in re.findall(r"([^{};]+)\{([^{}]*)\}", ohne_kommentare) if name.strip() == kopf
    )


def _werte(block: str) -> dict[str, str]:
    return {name: " ".join(wert.split()) for name, wert in re.findall(r"--([\w-]+):\s*([^;]+);", block)}


def _farbe(wert: str, kennfarben: dict[str, str]) -> Farbe:
    """``#rrggbb``, ``rgb(var(--primary-600))`` oder ``color-mix(in srgb, A p%, B)`` als RGB."""
    if mischung := re.fullmatch(r"color-mix\(in srgb, (.+) (\d+)%, (.+)\)", wert):
        a, b = _farbe(mischung[1], kennfarben), _farbe(mischung[3], kennfarben)
        anteil = int(mischung[2]) / 100
        return (
            a[0] * anteil + b[0] * (1 - anteil),
            a[1] * anteil + b[1] * (1 - anteil),
            a[2] * anteil + b[2] * (1 - anteil),
        )
    if verweis := re.fullmatch(r"rgb\(var\(--(primary-\d+)\)\)", wert):
        r, g, b_ = (float(teil) for teil in kennfarben[verweis[1]].split())
        return (r, g, b_)
    ziffern = wert.removeprefix("#")
    if len(ziffern) == 3:
        ziffern = "".join(z * 2 for z in ziffern)
    return (int(ziffern[0:2], 16), int(ziffern[2:4], 16), int(ziffern[4:6], 16))


def _helligkeit(farbe: Farbe) -> float:
    r, g, b = (
        anteil / 12.92 if anteil <= 0.04045 else ((anteil + 0.055) / 1.055) ** 2.4
        for anteil in (kanal / 255 for kanal in farbe)
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _kontrast(a: Farbe, b: Farbe) -> float:
    dunkel, hell = sorted((_helligkeit(a), _helligkeit(b)))
    return (hell + 0.05) / (dunkel + 0.05)


def test_kontrast_rechnet_wie_die_wcag() -> None:
    assert _kontrast((0, 0, 0), (255, 255, 255)) == pytest.approx(21)
    assert _kontrast((118, 118, 118), (255, 255, 255)) == pytest.approx(4.54, abs=0.01)


@pytest.mark.parametrize("modus", ["hell", "dunkel"])
@pytest.mark.parametrize("produkt", PRODUKTE)
def test_text_auf_jeder_flaeche(produkt: str, modus: str) -> None:
    grundregeln = (CSS / "tailwind-grundregeln.css").read_text(encoding="utf-8")
    gestaltung = (CSS / "gestaltung.css").read_text(encoding="utf-8")
    kennfarben = _werte(_bloecke(grundregeln, PRODUKTE[produkt]))
    farben = _werte(_bloecke(gestaltung, ":root"))
    if modus == "dunkel":
        farben |= _werte(_bloecke(gestaltung, ".dark"))

    paare = {
        f"{text} auf {flaeche}": _kontrast(_farbe(farben[text], kennfarben), _farbe(farben[flaeche], kennfarben))
        for text in TEXTE
        for flaeche in FLAECHEN
    }
    paare["Hauptknopf"] = _kontrast(
        _farbe(farben["primary-foreground"], kennfarben), _farbe(farben["primary"], kennfarben)
    )

    assert {paar: round(wert, 2) for paar, wert in paare.items() if wert < 4.5} == {}


def _ist_symbol(html: str, stelle: int) -> bool:
    """Steht die Klasse in einem ``<i>``, ``<svg>`` oder ``<path>``?"""
    anfang = html.rfind("<", 0, stelle)
    return re.match(r"<(?:i|svg|path)\b", html[anfang : anfang + 6]) is not None


def test_kein_zu_heller_text_in_den_vorlagen() -> None:
    funde = []
    for datei in sorted(VORLAGEN.rglob("*.html")):
        name = datei.relative_to(VORLAGEN).as_posix()
        if name.startswith(AUSGENOMMEN):
            continue
        html = datei.read_text(encoding="utf-8")
        for treffer in _ZU_HELL.finditer(html):
            if not _ist_symbol(html, treffer.start()):
                funde.append(f"{name}:{html.count(chr(10), 0, treffer.start()) + 1} {treffer[0]}")

    assert funde == [], "Gedämpfter Text heißt „text-gray-500 dark:text-gray-400“"
