# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Treue PDF-Übernahme (Issue #1600): ein PDF so in den Editor bringen, dass Editor und Export aussehen wie das Original.

Das PDF wird in zwei Ebenen geteilt:

- **Hintergrund**: alles, was an der Seite hängt (Logos, Briefkopf, Linien, Kopf- und Fußzeilen, Text neben dem
  Satzspiegel). Er bleibt als Vektor-PDF der Originalseiten erhalten und wird zum dokumenteigenen Briefpapier.
- **Fließtext**: der Text des Satzspiegels mit Rändern, Schrift, Größe, Fett/Kursiv/Unterstrichen, Farbe,
  Ausrichtung, Zeilenabstand, Abstand vor dem Absatz, Einzügen und Listenzeichen. Tabellen und Kästen mit Rahmen
  oder Schattierung werden bearbeitbare Tabellen mit denselben Linien; andere Grafiken mitten im Text (Abbildungen,
  Diagramme) stehen als Bild im Fluss.

Die Schriften des Satzes haben dieselben Zeichenbreiten wie die Office-Schriften (Arial → Arimo, Calibri → Carlito,
Times New Roman → Tinos …). Mit denselben Rändern und Abständen bricht die Satz-Kette deshalb an denselben Stellen um
wie das Original. Getrennte Wörter am Zeilenende bekommen ein weiches Trennzeichen an derselben Stelle.

Die Analyse nutzt PDFium (``pypdfium2``, Apache-2.0/BSD-3-Clause), wie die Seitenanalyse in ``insight_core``.
Alle Längen in Punkt (1/72 Zoll), senkrecht von der Oberkante der Seite gemessen.
"""

from __future__ import annotations

import base64
import bisect
import ctypes
import functools
import html
import io
import logging
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

from apps.common import schriften
from apps.work.sanitize import MAX_TABLE_ROW_SPAN, MAX_TABLE_SPAN

logger = logging.getLogger(__name__)

PT_JE_MM = 72 / 25.4
#: Zeichen, die einen Satz schließen können, ohne selbst Satzzeichen zu sein (Klammern, Anführungszeichen)
SCHLIESSEND = ")]}\"'“”‘’»«›‹"
#: Größte Seitenzahl für die treue Übernahme (darüber: bisheriger Textimport)
MAX_SEITEN = 150
#: Auflösung der Grafiken im Textfluss (Faktor zu 72 dpi): 2,5 ergibt 180 dpi
GRAFIK_SKALA = 2.5

#: Senkrechte Schriftmaße (hhea, Anteil der Schriftgröße) der Schriften des Satzes. Chromium setzt die Grundlinie in
#: einer Zeile mit fester Zeilenhöhe bei (Zeilenhöhe − (Aufstieg + Abstieg)) / 2 + Aufstieg.
SCHRIFT_MASSE: dict[str, tuple[float, float]] = {
    "arimo": (1854 / 2048, 434 / 2048),
    "carlito": (1950 / 2048, 550 / 2048),
    "tinos": (1825 / 2048, 443 / 2048),
    "caladea": (0.9, 0.25),
    "cousine": (1705 / 2048, 615 / 2048),
    "open-sans": (2189 / 2048, 600 / 2048),
    "roboto": (1900 / 2048, 500 / 2048),
    "inter": (1984 / 2048, 494 / 2048),
    "atkinson-hyperlegible": (0.95, 0.29),
    "noto-serif": (1.069, 0.293),
    "literata": (1.177, 0.308),
    "ubuntu": (0.932, 0.189),
}

#: Breite des Leerzeichens (Anteil der Schriftgröße) der Schriften des Satzes
LEERZEICHEN: dict[str, float] = {
    "arimo": 0.2778,
    "carlito": 0.2261,
    "tinos": 0.25,
    "caladea": 0.22,
    "cousine": 0.6001,
    "open-sans": 0.2598,
    "roboto": 0.248,
    "inter": 0.2812,
    "atkinson-hyperlegible": 0.28,
    "noto-serif": 0.26,
    "literata": 0.2,
    "ubuntu": 0.226,
}

#: Zeile eines Inhaltsverzeichnisses: Füllzeichen (Punkte, Auslassungspunkte, Unterstriche) bis zur Seitenzahl am Ende
_VERZEICHNIS_RE = re.compile(r"[.…·_]{3,}\s*\d{1,4}$")

#: Listenzeichen nach der Symbolersetzung (``_SYMBOL_ERSATZ``); „o“ (Courier New) setzt Word in der zweiten Ebene
_LISTENZEICHEN_RE = re.compile(
    r"^(?:\d{1,3}(?:\.\d{1,3})*\.?|\(?[a-zA-Z]\)|[ivxIVX]{1,5}\.|[•·▪■◦●○‣o❖➢✓\-–—*\uf0b7\uf0a7\uf02d\uf076\uf0d8])$"
)
_SYMBOL_ERSATZ = {"\uf0b7": "•", "\uf0a7": "▪", "\uf02d": "–", "\uf076": "❖", "\uf0d8": "➢", "\uf0fc": "✓"}
_SEITENZAHL_RE = re.compile(r"\d+")
#: Zeile, die nur eine Seitenzahl ist
_SEITENZAHL_ALLEIN_RE = re.compile(r"^(?:Seite\s+\d+(?:\s+(?:von|/)\s+\d+)?|-\s*\d+\s*-|\d+\s*/\s*\d+)$", re.IGNORECASE)
#: Bindestrich am Zeilenende vor diesen Wörtern ist ein Ergänzungsstrich („Fuß- und Radverkehr“), keine Trennung
_ERGAENZUNG = frozenset({"und", "oder", "bzw.", "sowie", "bis", "als", "u.", "&"})


# --- Datenmodell ---------------------------------------------------------------------------------------------------


@dataclass
class Lauf:
    text: str
    schrift: str
    groesse: float
    fett: bool
    kursiv: bool
    farbe: str
    x0: float
    x1: float
    unterstrichen: bool = False
    durchgestrichen: bool = False
    #: Zusätzlicher Abstand vor dem Lauf in pt (große Lücke in der Zeile, etwa Unterschriften nebeneinander)
    luecke: float = 0.0
    #: Wortabstand in pt einer Blocksatzzeile: negativ gestaucht wie im Original, positiv gesperrt (Umbruch wie Word)
    wortabstand: float = 0.0
    #: Zeichenabstand in pt: gleicht Zeilen aus, die das Original mit gerundeten Zeichenbreiten gesetzt hat
    zeichenabstand: float = 0.0
    #: Weiterer Zeichenabstand in pt, wenn der Satz die Schrift ersetzt: so breit wie im Original (``_ersatz_ausgleichen``)
    ersatz: float = 0.0
    #: Schriftname im PDF
    quelle: str = ""

    def gleich_formatiert(self, other: Lauf) -> bool:
        return (
            other.luecke == 0.0
            and self.schrift == other.schrift
            and abs(self.groesse - other.groesse) < 0.05
            and self.fett == other.fett
            and self.kursiv == other.kursiv
            and self.farbe == other.farbe
            and self.unterstrichen == other.unterstrichen
            and self.durchgestrichen == other.durchgestrichen
            and self.quelle == other.quelle
        )


@dataclass
class Zeile:
    seite: int
    grund: float
    x0: float
    x1: float
    oben: float
    unten: float
    laeufe: list[Lauf] = field(default_factory=list)
    rolle: str = "fluss"  # fluss | hintergrund | grafik | seitenzahl
    #: Endet mit einem manuellen Zeilenumbruch (im Blocksatz nicht bis zum Rand gedehnt)
    harter_umbruch: bool = False
    #: Endet mitten im Wort: Das Wort passte allein nicht in die Zelle, Word brach es zwischen zwei Buchstaben um
    wortumbruch: bool = False
    #: Zeichen mit linker und rechter Kante, parallel zu ``text`` (Listenzeichen, Lücken, natürliche Breite)
    zeichen: list[tuple[str, float, float]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(lauf.text for lauf in self.laeufe)

    @property
    def groesse(self) -> float:
        sichtbar = [lauf.groesse for lauf in self.laeufe if lauf.text.strip()]
        return max(sichtbar) if sichtbar else (self.laeufe[0].groesse if self.laeufe else 0.0)

    def haupt(self) -> Lauf:
        """Lauf mit den meisten Zeichen (bestimmt Schrift und Größe des Absatzes)."""
        zaehler: Counter[int] = Counter()
        for i, lauf in enumerate(self.laeufe):
            zaehler[i] += len(lauf.text.strip())
        return self.laeufe[zaehler.most_common(1)[0][0]]


@dataclass
class Bereich:
    """Grafik (Bild oder Gruppe von Pfaden) auf einer Seite."""

    seite: int
    x0: float
    oben: float
    x1: float
    unten: float
    art: str  # bild | pfad
    rolle: str = "hintergrund"  # hintergrund | fluss | unterstreichung

    def ueberlappt(self, other: Bereich, rand: float = 1.0) -> bool:
        return not (
            other.x0 > self.x1 + rand
            or other.x1 < self.x0 - rand
            or other.oben > self.unten + rand
            or other.unten < self.oben - rand
        )


@dataclass
class Tabelle:
    """Spalten ohne Rahmen (Tagesordnung: Vorlage ⇥ Nummer ⇥ Text): Reihen aus Zellen mit Teilzeilen."""

    seite: int
    #: Linke Kanten der Spalten (x in pt); die erste Spalte beginnt am Satzspiegel
    spalten: list[float]
    reihen: list[list[list[Zeile]]]
    #: Ober- und Unterkante im Original (beim Setzen bestimmt)
    oben: float = 0.0
    unten: float = 0.0


@dataclass
class Linie:
    """Rahmenlinie: waagerecht (``lage`` = y) oder senkrecht (``lage`` = x, Mitte der Linie), von ``von`` bis ``bis``."""

    waagerecht: bool
    lage: float
    von: float
    bis: float
    staerke: float
    farbe: str


@dataclass
class Flaeche:
    """Gefüllte Fläche in einer Tabelle (Schattierung einer Zelle)."""

    x0: float
    oben: float
    x1: float
    unten: float
    farbe: str


@dataclass
class Rahmenzelle:
    spalte: int
    reihe: int
    spalten: int = 1
    reihen: int = 1
    zeilen: list[Zeile] = field(default_factory=list)
    #: Rahmenlinie je Seite (oder keine)
    oben: Linie | None = None
    links: Linie | None = None
    rechts: Linie | None = None
    unten: Linie | None = None
    #: Schattierung
    farbe: str = ""


@dataclass
class Rahmentabelle:
    """
    Tabelle oder Kasten mit Rahmenlinien oder Schattierung: Raster aus Spalten- und Reihengrenzen (Mitte der Linien),
    Zellen mit Teilzeilen.
    """

    seite: int
    xs: list[float]
    ys: list[float]
    zellen: list[Rahmenzelle]
    linien: list[Linie]
    #: Ober- und Unterkante im Original (Außenkanten der Rahmenlinien, beim Setzen bestimmt)
    oben: float = 0.0
    unten: float = 0.0


@dataclass
class Absatz:
    zeilen: list[Zeile]
    art: str = "text"  # text | grafik | tabelle | rahmen
    bereich: Bereich | None = None
    bild: bytes = b""
    tabelle: Tabelle | None = None
    rahmen: Rahmentabelle | None = None
    #: Rechte Kante des Blocksatzes (kann vor dem Satzspiegel enden: Einzug rechts)
    rand_rechts: float | None = None
    #: Lage im Satz: Grundlinie der ersten Zeile und Zeilenhöhe (``_satzlage``)
    satz: tuple[float, float] | None = field(default=None, repr=False)
    #: Einzeilig und beginnt dort, wo auch Zeilen anderer Absätze beginnen (``_kanten_markieren``)
    an_kante: bool = False


@dataclass
class Ergebnis:
    html: str
    hintergrund_pdf: bytes
    #: Satzspiegel in mm (Gleitkomma)
    raender: dict[str, float]
    schrift: str
    groesse_pt: float
    seiten: int
    #: Hintergrundseite je Seite (0-basiert); Seiten darüber hinaus nehmen die letzte
    hintergrund_seiten: list[int]
    seitenzahl: dict[str, Any] | None
    seitenbreite_mm: float
    seitenhoehe_mm: float
    hinweise: list[str] = field(default_factory=list)
    #: Das Original setzt mit Unterschneidung (LibreOffice, InDesign); Word setzt standardmäßig ohne
    unterschneidung: bool = False
    #: Das Original lässt eine einzelne Zeile eines Absatzes am Seitenende oder -anfang stehen (Word ohne
    #: Absatzkontrolle); der Satz nimmt sonst eine zweite Zeile mit, und die ganze Folgeseite rückt eine Zeile tiefer
    einzelzeilen: bool = False


class NichtGeeignetError(Exception):
    """Das PDF eignet sich nicht für die treue Übernahme (Scan, zu groß, kein Text)."""


# --- Lesen ---------------------------------------------------------------------------------------------------------


def _grundname(name: str) -> str:
    """Familie aus dem PostScript-Namen: „AAAAAA+Arial-BoldMT“ → „Arial“, „SourceSansPro-Regular“ → „Source Sans Pro“."""
    basis = re.sub(
        r"[-,](bold|italic|oblique|regular|roman|black|light|semibold|medium|boldmt|italicmt|bolditalicmt)\b.*$",
        "",
        name.split("+")[-1],
        flags=re.IGNORECASE,
    )
    basis = re.sub(r"(PSMT|MT|PS)$", "", basis)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", basis).strip()


def _schrift_aus_name(name: str) -> tuple[str, bool, bool]:
    """PostScript-Name → (Schlüssel der Satzschrift, fett, kursiv)."""
    roh = name.split("+")[-1]
    klein = roh.lower()
    fett = any(teil in klein for teil in ("bold", "black", "heavy", "semibold", "demi"))
    kursiv = "italic" in klein or "oblique" in klein
    basis = _grundname(name)
    kandidaten = [basis, basis.replace(" ", ""), roh]
    for kandidat in kandidaten:
        schrift = schriften.finden(kandidat)
        if schrift is not None:
            return schrift.schluessel, fett, kursiv
    if "times" in klein:
        return "tinos", fett, kursiv
    if "courier" in klein:
        return "cousine", fett, kursiv
    if "calibri" in klein:
        return "carlito", fett, kursiv
    if "cambria" in klein:
        return "caladea", fett, kursiv
    if "georgia" in klein or "garamond" in klein or "serif" in klein and "sans" not in klein:
        return "noto-serif", fett, kursiv
    return "", fett, kursiv


def _farbe(r: int, g: int, b: int) -> str:
    if max(r, g, b) < 40 and max(r, g, b) - min(r, g, b) < 12:
        return ""  # Schwarz bzw. fast Schwarz: Standardfarbe
    return f"#{r:02x}{g:02x}{b:02x}"


def _vorschub(
    raw: Any, textseite: Any, i: int, code: int, rect: Any, ursprung: float, matrix: Any, groesse: float
) -> tuple[float, float]:
    """
    Waagerechte Lage eines Zeichens: vom Ursprung um den Vorschub der Schrift (so setzen Word und der Browser).
    PDFiums „lockerer“ Kasten schließt auch die Tinte ein; kursive Buchstaben ragen über ihren Vorschub hinaus (Arial
    kursiv: E 8,0 statt 7,5 pt, r 4,7 statt 3,75 pt). Mit solchen Kästen wirkt die Zeile enger gesetzt, als sie ist,
    und der daraus berechnete Zeichenabstand staucht kursiven Text im Export um einige Prozent.
    """
    x0, x1 = rect.left, rect.right
    if abs(matrix.b) > 1e-6 or matrix.a <= 0:
        return x0, x1  # gedrehter oder gespiegelter Text: Kasten wie gemeldet
    objekt = raw.FPDFText_GetTextObject(textseite, i)
    schrift = raw.FPDFTextObj_GetFont(objekt) if objekt else None
    breite = ctypes.c_float()
    if not schrift or not raw.FPDFFont_GetGlyphWidth(schrift, code, 1000.0, ctypes.byref(breite)):
        return x0, x1
    vorschub = breite.value / 1000.0 * raw.FPDFText_GetFontSize(textseite, i) * matrix.a
    # Nur Überhänge der Tinte abschneiden; was größer ist, spricht für eine unpassende Breite (Zeichen nicht gefunden)
    if vorschub > 0 and 0 < x1 - (ursprung + vorschub) <= 0.3 * groesse:
        x1 = ursprung + vorschub
    if 0 < ursprung - x0 <= 0.3 * groesse and ursprung < x1:
        x0 = ursprung
    return x0, x1


def _zeilen_der_seite(raw: Any, seite: Any, nr: int, hoehe: float, unbekannt: Counter[str]) -> list[Zeile]:
    tp = seite.get_textpage()
    try:
        n = tp.count_chars()
        zeilen: list[Zeile] = []
        akt: Zeile | None = None
        name_buf = ctypes.create_string_buffer(256)
        flags = ctypes.c_int()
        rect = raw.FS_RECTF()
        matrix = raw.FS_MATRIX()
        ox, oy = ctypes.c_double(), ctypes.c_double()
        rr, gg, bb, aa = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
        cache: dict[str, tuple[str, bool, bool]] = {}
        for i in range(n):
            code = raw.FPDFText_GetUnicode(tp.raw, i)
            if code in (0x0D, 0x0A, 0xFFFE):
                if code in (0x0D, 0x0A):
                    akt = None
                continue
            # PDFium meldet einen Bindestrich am Zeilenende als 0x02 (Trennung oder Wortverbindung wie „KSD-“)
            zeichen = "-" if code == 0x02 else chr(code) if code else ""
            if not zeichen:
                continue
            zeichen = _SYMBOL_ERSATZ.get(zeichen, zeichen)
            raw.FPDFText_GetLooseCharBox(tp.raw, i, ctypes.byref(rect))
            raw.FPDFText_GetCharOrigin(tp.raw, i, ctypes.byref(ox), ctypes.byref(oy))
            # Schriftgröße mal Maßstab der Textmatrix (Druckertreiber setzen in Pixeln und skalieren mit 0,75)
            raw.FPDFText_GetMatrix(tp.raw, i, ctypes.byref(matrix))
            massstab = math.sqrt(abs(matrix.a * matrix.d - matrix.b * matrix.c)) or 1.0
            groesse = round(raw.FPDFText_GetFontSize(tp.raw, i) * massstab, 2)
            generiert = raw.FPDFText_IsGenerated(tp.raw, i) == 1
            if generiert and zeichen == " " and akt is not None and akt.laeufe:
                vorher = akt.laeufe[-1]
                akt.laeufe.append(
                    Lauf(" ", vorher.schrift, vorher.groesse, vorher.fett, vorher.kursiv, vorher.farbe, akt.x1, akt.x1)
                )
                akt.zeichen.append((" ", akt.x1, akt.x1))
                continue
            raw.FPDFText_GetFontInfo(tp.raw, i, name_buf, 256, ctypes.byref(flags))
            name = name_buf.value.decode("latin-1", "replace")
            if name not in cache:
                schluessel, fett, kursiv = _schrift_aus_name(name)
                if not schluessel and name:
                    unbekannt[name.split("+")[-1]] += 1
                cache[name] = (schluessel or schriften.STANDARD, fett, kursiv or bool(flags.value & 64))
            schluessel, fett, kursiv = cache[name]
            gewicht = raw.FPDFText_GetFontWeight(tp.raw, i)
            if 600 <= gewicht <= 1000:
                fett = True
            farbe = ""
            if raw.FPDFText_GetFillColor(
                tp.raw, i, ctypes.byref(rr), ctypes.byref(gg), ctypes.byref(bb), ctypes.byref(aa)
            ):
                farbe = _farbe(rr.value, gg.value, bb.value)
            grund = hoehe - oy.value
            x0, x1 = _vorschub(raw, tp.raw, i, 0x2D if code == 0x02 else code, rect, ox.value, matrix, groesse)
            if akt is None or abs(akt.grund - grund) > max(1.5, groesse * 0.35) or x0 < akt.x1 - groesse * 2:
                akt = Zeile(nr, grund, x0, x1, hoehe - rect.top, hoehe - rect.bottom)
                zeilen.append(akt)
            lauf = Lauf(zeichen, schluessel, groesse, fett, kursiv, farbe, x0, x1, quelle=name)
            akt.zeichen.append((zeichen, x0, x1))
            if akt.laeufe and akt.laeufe[-1].gleich_formatiert(lauf):
                letzter = akt.laeufe[-1]
                letzter.text += zeichen
                letzter.x1 = max(letzter.x1, x1)
            else:
                akt.laeufe.append(lauf)
            if zeichen.strip():
                akt.x0 = min(akt.x0, x0)
                akt.x1 = max(akt.x1, x1)
                akt.oben = min(akt.oben, hoehe - rect.top)
                akt.unten = max(akt.unten, hoehe - rect.bottom)
        for zeile in zeilen:
            # Leerzeichen am Ende und Anfang zählen nicht zur Zeile
            while zeile.laeufe and not zeile.laeufe[-1].text.strip():
                zeile.laeufe.pop()
            if zeile.laeufe:
                zeile.laeufe[-1].text = zeile.laeufe[-1].text.rstrip()
            while zeile.laeufe and not zeile.laeufe[0].text.strip():
                zeile.laeufe.pop(0)
            if zeile.laeufe:
                zeile.laeufe[0].text = zeile.laeufe[0].text.lstrip()
            # Zeichenliste auf denselben Text kürzen
            anfang = 0
            while anfang < len(zeile.zeichen) and not zeile.zeichen[anfang][0].strip():
                anfang += 1
            zeile.zeichen = zeile.zeichen[anfang : anfang + len(zeile.text)]
        return [z for z in zeilen if z.text.strip()]
    finally:
        tp.close()


def _bereiche_der_seite(raw: Any, seite: Any, nr: int, hoehe: float) -> list[Bereich]:
    bereiche: list[Bereich] = []
    for obj in seite.get_objects(max_depth=4):
        if obj.type not in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING):
            continue
        links_x, b, r, t = obj.get_bounds()
        if r - links_x <= 0.1 and t - b <= 0.1:
            continue
        if obj.type == raw.FPDF_PAGEOBJ_PATH and _unsichtbar(raw, obj):
            continue
        art = "bild" if obj.type == raw.FPDF_PAGEOBJ_IMAGE else "pfad"
        bereiche.append(Bereich(nr, links_x, hoehe - t, r, hoehe - b, art))
    return bereiche


def _unsichtbar(raw: Any, obj: Any) -> bool:
    """Weiße Füllflächen ohne Strich (Seitenhintergrund) zählen nicht als Grafik."""
    modus = ctypes.c_int()
    strich = ctypes.c_int()
    if not raw.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(modus), ctypes.byref(strich)):
        return False
    if strich.value:
        return False
    if modus.value == 0:
        return True
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    if raw.FPDFPageObj_GetFillColor(obj.raw, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)):
        return a.value == 0 or (r.value > 250 and g.value > 250 and b.value > 250)
    return False


# --- Analyse -------------------------------------------------------------------------------------------------------


#: Breite einiger Kleinbuchstaben (Anteil der Schriftgröße) in Arial normal und fett: Daran erkennt die Übernahme
#: fetten Text in Schriften ohne sprechenden Namen (Druckertreiber benennen sie F1, F2 …)
_BREITE_NORMAL = {"n": 0.556, "o": 0.556, "r": 0.333, "t": 0.278, "i": 0.222, "s": 0.5, "u": 0.556}
_BREITE_FETT = {"n": 0.611, "o": 0.611, "r": 0.389, "t": 0.333, "i": 0.278, "s": 0.556, "u": 0.611}


def _fett_aus_breiten(zeilen: list[Zeile]) -> None:
    """Fett für Schriften ohne erkennbaren Namen an den Zeichenbreiten erkennen."""
    abweichung: dict[str, list[float]] = {}
    for zeile in zeilen:
        i = 0
        for lauf in zeile.laeufe:
            name = lauf.quelle.split("+")[-1]
            if name and _schrift_aus_name(name)[0] == "":
                for k in range(i, i + len(lauf.text)):
                    z, x0, x1 = zeile.zeichen[k]
                    if z in _BREITE_NORMAL and lauf.groesse > 0:
                        anteil = (x1 - x0) / lauf.groesse
                        abweichung.setdefault(lauf.quelle, []).append(
                            abs(anteil - _BREITE_FETT[z]) - abs(anteil - _BREITE_NORMAL[z])
                        )
            i += len(lauf.text)
    fett = {name for name, werte in abweichung.items() if len(werte) >= 10 and statistics.median(werte) < 0}
    normal = {name for name, werte in abweichung.items() if len(werte) >= 10 and statistics.median(werte) >= 0}
    for zeile in zeilen:
        for lauf in zeile.laeufe:
            if lauf.quelle in fett:
                lauf.fett = True
            elif lauf.quelle in normal:
                lauf.fett = False


def _unterstreichungen(zeilen: list[Zeile], bereiche: list[Bereich]) -> None:
    """
    Dünne waagerechte Linien knapp unter der Grundlinie werden zur Unterstreichung genau der Zeichen darüber, Linien
    durch die Mitte der Kleinbuchstaben zur Durchstreichung. Eine Linie zählt nur, wenn sie überwiegend unter oder in
    Text liegt: Tabellenlinien laufen auch unter Lücken zwischen Zellen. In einer Tabelle wäre eine Durchstreichung
    sonst eine Rahmenlinie mitten durch die Zeile (Niederschrift S. 88: „Thomas Wermers“).
    """
    markiert: dict[tuple[int, str], list[bool]] = {}
    for bereich in bereiche:
        # Bis 2,5 pt hoch: Der Kasten einer gezogenen Linie schließt ihre Strichstärke ein (Verweise im Wahlprogramm:
        # 2 pt). Höheres ist eine Fläche, kein Strich unter dem Text
        if bereich.art != "pfad" or bereich.unten - bereich.oben > 2.5 or bereich.x1 - bereich.x0 < 4:
            continue
        mitte = (bereich.oben + bereich.unten) / 2
        for zeile in zeilen:
            if zeile.seite != bereich.seite:
                continue
            if zeile.grund - 0.5 <= mitte <= zeile.grund + max(3.5, zeile.groesse * 0.3):
                art = "unter"
            elif zeile.grund - zeile.groesse * 0.45 <= mitte <= zeile.grund - zeile.groesse * 0.15:
                art = "durch"
            else:
                continue
            unter = [
                i
                for i, (z, x0, x1) in enumerate(zeile.zeichen)
                if bereich.x0 - 0.5 <= (x0 + x1) / 2 <= bereich.x1 + 0.5
            ]
            sichtbar = [i for i in unter if zeile.zeichen[i][0].strip()]
            if not sichtbar:
                continue
            bedeckt = sum(zeile.zeichen[i][2] - zeile.zeichen[i][1] for i in sichtbar)
            # Unterstreichungen beginnen und enden mit dem Text; Tabellenlinien reichen über die Zelle hinaus
            buendig = (
                abs(zeile.zeichen[sichtbar[0]][1] - bereich.x0) < 2.0
                and abs(zeile.zeichen[sichtbar[-1]][2] - bereich.x1) < 2.0
            )
            if not buendig or bedeckt < (bereich.x1 - bereich.x0) * 0.6:
                continue
            flags = markiert.setdefault((id(zeile), art), [False] * len(zeile.zeichen))
            for i in unter:
                flags[i] = True
            bereich.rolle = "unterstreichung"
            break
    for zeile in zeilen:
        unter_flags = markiert.get((id(zeile), "unter"))
        durch_flags = markiert.get((id(zeile), "durch"))
        if unter_flags is None and durch_flags is None:
            continue
        aus = [False] * len(zeile.zeichen)
        markierung: list[tuple[bool, bool]] = list(zip(unter_flags or aus, durch_flags or aus, strict=True))
        neu: list[Lauf] = []
        pos = 0
        for lauf in zeile.laeufe:
            stueck_anfang = 0
            for k in range(1, len(lauf.text) + 1):
                ende_erreicht = k == len(lauf.text)
                if ende_erreicht or markierung[pos + k] != markierung[pos + stueck_anfang]:
                    unterstrichen, durchgestrichen = markierung[pos + stueck_anfang]
                    teil = Lauf(
                        lauf.text[stueck_anfang:k],
                        lauf.schrift,
                        lauf.groesse,
                        lauf.fett,
                        lauf.kursiv,
                        lauf.farbe,
                        lauf.x0,
                        lauf.x1,
                        unterstrichen or lauf.unterstrichen,
                        durchgestrichen or lauf.durchgestrichen,
                        quelle=lauf.quelle,
                    )
                    if neu and neu[-1].gleich_formatiert(teil):
                        neu[-1].text += teil.text
                    else:
                        neu.append(teil)
                    stueck_anfang = k
            pos += len(lauf.text)
        zeile.laeufe = neu


def _gruppen(bereiche: list[Bereich]) -> list[Bereich]:
    """Benachbarte Pfade (Rahmen, Tabellenlinien, Vektorlogos) zu einer Grafik zusammenfassen."""
    gruppen: list[Bereich] = []
    for bereich in sorted(bereiche, key=lambda b: (b.seite, b.oben, b.x0)):
        if bereich.rolle == "unterstreichung":
            continue
        for gruppe in gruppen:
            if gruppe.seite == bereich.seite and gruppe.ueberlappt(bereich, rand=3.0):
                gruppe.x0 = min(gruppe.x0, bereich.x0)
                gruppe.x1 = max(gruppe.x1, bereich.x1)
                gruppe.oben = min(gruppe.oben, bereich.oben)
                gruppe.unten = max(gruppe.unten, bereich.unten)
                if bereich.art == "bild":
                    gruppe.art = "bild"
                break
        else:
            gruppen.append(Bereich(bereich.seite, bereich.x0, bereich.oben, bereich.x1, bereich.unten, bereich.art))
    # Zusammenfassen kann neue Überlappungen ergeben
    geaendert = True
    while geaendert:
        geaendert = False
        for i, a in enumerate(gruppen):
            for b in gruppen[i + 1 :]:
                if a.seite == b.seite and a.ueberlappt(b, rand=3.0):
                    a.x0, a.x1 = min(a.x0, b.x0), max(a.x1, b.x1)
                    a.oben, a.unten = min(a.oben, b.oben), max(a.unten, b.unten)
                    if b.art == "bild":
                        a.art = "bild"
                    gruppen.remove(b)
                    geaendert = True
                    break
            if geaendert:
                break
    return gruppen


def _norm(text: str) -> str:
    return _SEITENZAHL_RE.sub("#", re.sub(r"\s+", " ", text.strip()))


def _seitenzahl_vorlage(treffer: list[Zeile], seiten: int) -> dict[str, Any] | None:
    """Vorlage der Seitenzahl aus ihren Zeilen (Text mit ``{n}``/``{gesamt}``, Lage, Schrift); markiert die Zeilen."""
    beispiel = treffer[0]
    text = beispiel.text
    nummer = str(beispiel.seite + 1)
    vorlage = re.sub(rf"(?<!\d){re.escape(nummer)}(?!\d)", "{n}", text, count=1)
    vorlage = re.sub(rf"(?<!\d){seiten}(?!\d)", "{gesamt}", vorlage, count=1) if "{n}" in vorlage else vorlage
    if "{n}" not in vorlage:
        return None
    mitte = (beispiel.x0 + beispiel.x1) / 2
    lauf = beispiel.haupt()
    seitenzahl = {
        "text": vorlage,
        "grund_mm": round(beispiel.grund / PT_JE_MM, 2),
        "x_mm": round(beispiel.x0 / PT_JE_MM, 2),
        "mitte_mm": round(mitte / PT_JE_MM, 2),
        "rechts_mm": round(beispiel.x1 / PT_JE_MM, 2),
        "ausrichtung": "",  # unten bestimmt
        "schrift": lauf.schrift,
        "groesse_pt": lauf.groesse,
        "fett": lauf.fett,
        # Weiß in einem dunklen Kasten (Koalitionsvertrag): in Schwarz wäre die Zahl auf dem Kasten kaum zu sehen
        "farbe": lauf.farbe,
        "ab_seite": min(z.seite for z in treffer) + 1,
    }
    for zeile in treffer:
        zeile.rolle = "seitenzahl"
    return seitenzahl


def _kopf_und_fuss(zeilen: list[Zeile], seiten: int, hoehe: float) -> dict[str, Any] | None:
    """Wiederkehrende Zeilen am Seitenrand: Hintergrund; enthalten sie die Seitennummer, wird daraus die Seitenzahl."""
    rand = [z for z in zeilen if z.grund < hoehe * 0.12 or z.grund > hoehe * 0.88]
    if seiten < 2:
        # Ein Blatt: nur eine eindeutige Seitenzahl („Seite 1 von 1“, „- 1 -“) wird zur Seitenzahl
        for zeile in rand:
            if _SEITENZAHL_ALLEIN_RE.match(zeile.text.strip()):
                return _seitenzahl_vorlage([zeile], seiten)
        return None
    gruppen: dict[tuple[str, int], list[Zeile]] = {}
    for zeile in rand:
        gruppen.setdefault((_norm(zeile.text), round(zeile.grund / 3)), []).append(zeile)
    seitenzahl: dict[str, Any] | None = None
    for (muster, _), treffer in gruppen.items():
        seiten_mit = {z.seite for z in treffer}
        if len(seiten_mit) < max(2, (seiten - 1) // 2):
            continue
        for zeile in treffer:
            zeile.rolle = "hintergrund"
        if "#" not in muster:
            continue
        # Enthält die Zeile auf jeder Seite deren Nummer?
        passend = all(str(z.seite + 1) in _SEITENZAHL_RE.findall(z.text) for z in treffer)
        if not passend or seitenzahl is not None:
            continue
        seitenzahl = _seitenzahl_vorlage(treffer, seiten)
        if seitenzahl is None:
            continue
        for zeile in treffer:
            zeile.rolle = "seitenzahl"
    # Dieselbe Kopf- oder Fußzeile steht auf der ersten Seite oft höher oder tiefer (eigenes Layout der ersten Seite).
    # Als Fließtext legte sie den unteren Rand des Satzspiegels fest, und Chromium füllte jede Seite zu tief: gleicher
    # Text am gleichen linken Rand im selben Seitenrand gehört ebenfalls zum Hintergrund.
    wiederkehrend = [
        (muster, treffer[0].x0, treffer[0].grund > hoehe / 2)
        for (muster, _), treffer in gruppen.items()
        if treffer[0].rolle == "hintergrund"  # nicht die Seitenzahl
    ]
    for zeile in rand:
        if zeile.rolle != "fluss":
            continue
        muster, unten = _norm(zeile.text), zeile.grund > hoehe / 2
        if any(m == muster and abs(x0 - zeile.x0) < 1 and u == unten for m, x0, u in wiederkehrend):
            zeile.rolle = "hintergrund"
    if seitenzahl is None:
        seitenzahl = _seitenzahl_einzeln(rand, seiten)
    return seitenzahl


def _seitenzahl_einzeln(rand: list[Zeile], seiten: int) -> dict[str, Any] | None:
    """
    Seitenzahl, die nicht auf genug Seiten wiederkehrt, etwa „Seite 2 von 2“ nur im Kopf der Folgeseite (die erste
    Seite hat einen eigenen Kopf). Nur eine Zeile, die allein eine Seitenzahl ist und deren Nummer zur Seite passt
    (und „von“ zur Seitenzahl des Dokuments); als Fließtext stünde sie auf einer neuen Seite an falscher Stelle, und der
    Satzspiegel der Folgeseiten begänne über dem Kopf.
    """
    gruppen: dict[tuple[str, int], list[Zeile]] = {}
    for zeile in rand:
        text = zeile.text.strip()
        if zeile.rolle != "fluss" or not _SEITENZAHL_ALLEIN_RE.match(text):
            continue
        # Schreibweise statt Zahlenwert: „Seite 02 von 02“ ließe sich nicht als Vorlage mit {n} schreiben
        zahlen = _SEITENZAHL_RE.findall(text)
        if zahlen[0] != str(zeile.seite + 1) or (len(zahlen) > 1 and zahlen[1] != str(seiten)):
            continue
        gruppen.setdefault((_norm(text), round(zeile.grund / 3)), []).append(zeile)
    if not gruppen:
        return None
    treffer = max(gruppen.values(), key=lambda g: len({z.seite for z in g}))
    return _seitenzahl_vorlage(sorted(treffer, key=lambda z: z.seite), seiten)


def _spalte(fluss: list[Zeile], breite: float) -> tuple[float, float]:
    """Linker und rechter Rand des Satzspiegels (x in pt)."""
    anfaenge = Counter(round(z.x0) for z in fluss if z.x1 - z.x0 > breite * 0.3)
    if not anfaenge:
        anfaenge = Counter(round(z.x0) for z in fluss)
    links = min(x for x, n in anfaenge.items() if n >= max(1, anfaenge.most_common(1)[0][1] * 0.25))
    enden = sorted(z.x1 for z in fluss if z.x1 - z.x0 > breite * 0.3) or sorted(z.x1 for z in fluss)
    # Rechter Rand = das Ende der längsten Zeile: Jede Zeile des Originals passt dann, und ein Wort, das dort nicht
    # mehr passte, passt auch hier nicht. Einzelne Zeilen, die deutlich über die übrigen ragen (überlange Wörter,
    # Adressen), zählen nicht.
    while len(enden) > 10 and enden[-1] - statistics.median(enden[-10:]) > 3:
        enden.pop()
    rechts = enden[-1] if enden else breite - links
    return float(links) - 0.5, rechts + 0.25


def _wiederkehrend(gruppe: Bereich, gruppen: list[Bereich], mindestens: int = 2) -> bool:
    """Grafik an derselben Stelle auf ``mindestens`` Seiten, ihre eingeschlossen (Logo, Linie des Briefpapiers)."""
    seiten = {
        andere.seite
        for andere in gruppen
        if abs(andere.x0 - gruppe.x0) < 1
        and abs(andere.oben - gruppe.oben) < 1
        and abs(andere.x1 - gruppe.x1) < 1
        and abs(andere.unten - gruppe.unten) < 1
    }
    return len(seiten | {gruppe.seite}) >= mindestens


def _nebeneinander_zusammenfassen(zeilen: list[Zeile]) -> None:
    """Zeilen des Flusses auf derselben Grundlinie, die sich nicht überlappen, zu einer Zeile verbinden (von links)."""
    gruppen: list[list[Zeile]] = []
    for zeile in sorted((z for z in zeilen if z.rolle == "fluss"), key=lambda z: (z.seite, z.grund)):
        vorige = gruppen[-1][-1] if gruppen else None
        if vorige is not None and vorige.seite == zeile.seite and zeile.grund - vorige.grund < 0.3:
            gruppen[-1].append(zeile)
        else:
            gruppen.append([zeile])
    weg: set[int] = set()
    for gruppe in gruppen:
        if len(gruppe) < 2:
            continue
        gruppe.sort(key=lambda z: z.x0)
        ziel = gruppe[0]
        for zeile in gruppe[1:]:
            if zeile.x0 <= ziel.x1 + 1:
                ziel = zeile
                continue
            vorher = ziel.laeufe[-1]
            ziel.laeufe.append(
                Lauf(" ", vorher.schrift, vorher.groesse, vorher.fett, vorher.kursiv, vorher.farbe, ziel.x1, ziel.x1)
            )
            ziel.zeichen.append((" ", ziel.x1, ziel.x1))
            ziel.laeufe += zeile.laeufe
            ziel.zeichen += zeile.zeichen
            ziel.x1 = zeile.x1
            ziel.oben, ziel.unten = min(ziel.oben, zeile.oben), max(ziel.unten, zeile.unten)
            weg.add(id(zeile))
    if weg:
        zeilen[:] = [z for z in zeilen if id(z) not in weg]


def _klassifizieren(
    zeilen: list[Zeile], gruppen: list[Bereich], links: float, rechts: float, breite: float, hoehe: float = 0.0
) -> None:
    satzbreite = rechts - links
    seiten = max((z.seite for z in zeilen), default=0) + 1
    for zeile in zeilen:
        if zeile.rolle != "fluss":
            continue
        rechtsbuendig = abs(zeile.x1 - rechts) < 3
        neben_dem_satzspiegel = zeile.x0 < links - 12 or zeile.x1 > rechts + 12
        # Angaben rechts im Briefkopf (Amt, Datum, Ansprechpartner): oben auf der ersten Seite. Weiter unten ist Text
        # rechts der Mitte Teil des Flusses (eingerückte Zeilen in einer Tabelle ohne Rahmen).
        briefkopf = zeile.seite == 0 and (not hoehe or zeile.grund < hoehe * 0.45)
        if (briefkopf and zeile.x0 > links + satzbreite * 0.45 and not rechtsbuendig) or neben_dem_satzspiegel:
            zeile.rolle = "hintergrund"
    nach_seite: dict[int, list[Zeile]] = {}
    for zeile in zeilen:
        nach_seite.setdefault(zeile.seite, []).append(zeile)

    # Zeilen neben anderen Zeilen auf fast gleicher Höhe (zweispaltige Köpfe): die am linken Rand bleibt im Fluss.
    # Stehen beide in derselben Grafik (Zellen einer Tabelle mit Rahmen, deren Text Word auf versetzte Grundlinien
    # setzt: „wöchentlic“ 0,75 pt über „14-täglich“), entscheidet erst die Grafik: Wird sie Inhalt, gehören beide in
    # ihre Zellen, sonst gilt die Regel danach.
    def grafik_der(zeile: Zeile) -> int | None:
        return next(
            (
                i
                for i, g in enumerate(gruppen)
                if g.seite == zeile.seite
                and g.oben - 1 <= zeile.grund <= g.unten + 1
                and g.x0 - 2 <= zeile.x0 <= g.x1 + 2
            ),
            None,
        )

    def nebeneinander(paare: list[tuple[Zeile, Zeile]]) -> list[tuple[Zeile, Zeile]]:
        spaeter = []
        for a, b in paare:
            if a.rolle != "fluss" or b.rolle != "fluss":
                continue
            if abs(a.grund - b.grund) < min(a.groesse, b.groesse) * 0.6 and b.x0 > a.x1 + 8:
                grafik = grafik_der(a)
                if grafik is not None and grafik == grafik_der(b):
                    spaeter.append((a, b))
                else:
                    b.rolle = "hintergrund"
        return spaeter

    in_grafik = nebeneinander([(a, b) for z in nach_seite.values() for a in z for b in z if a is not b])
    # Grafiken: im Fluss, wenn oberhalb Fließtext derselben Seite steht und kein Fließtext daneben
    for gruppe in gruppen:
        seiten_zeilen = nach_seite.get(gruppe.seite, [])
        fluss = [z for z in seiten_zeilen if z.rolle == "fluss"]
        innen = [
            z
            for z in fluss
            if gruppe.oben - 1 <= z.grund <= gruppe.unten + 1
            and gruppe.x0 - 2 <= z.x0 <= gruppe.x1 + 2
            # Eine Linie, flacher als die Zeile (ein Strich unter einem Verweis), enthält sie nicht
            and gruppe.unten - gruppe.oben >= (z.unten - z.oben) * 0.6
        ]
        neben = [z for z in fluss if z not in innen and z.unten > gruppe.oben + 1 and z.oben < gruppe.unten - 1]
        darueber = [z for z in fluss if z.grund < gruppe.oben and z not in innen]
        darunter = [z for z in fluss if z.grund > gruppe.unten and z not in innen]
        innerhalb_spalte = gruppe.x0 >= links - 15 and gruppe.x1 <= rechts + 15
        # Grafik mit Text darin (Tabelle, Kasten): Inhalt, auch wenn sie eine ganze Seite füllt und deshalb auf
        # mehreren Seiten an derselben Stelle steht
        mit_text = len(innen) >= 2
        # Briefkopf: auf der ersten Seite über allem Text, oder an derselben Stelle auf mehreren Seiten (Logo, Linie).
        # Ein Kasten mit einer Zeile Text darin muss so oft wiederkehren wie eine Kopf- oder Fußzeile: Gleich gebaute
        # Tabellenzeilen einer Niederschrift stehen sonst zufällig auf zwei Seiten an derselben Stelle.
        mindestens = max(2, (seiten - 1) // 2) if innen else 2
        briefkopf = (gruppe.seite == 0 and not darueber) or (
            _wiederkehrend(gruppe, gruppen, mindestens) and not mit_text
        )
        # Kopf oder Fuß einer Folgeseite, der nicht wiederkehrt, weil es nur eine Folgeseite gibt (Logo und Linie über
        # „Seite 2 von 2“): ohne Text, im Seitenrand über bzw. unter allem Text. Im Fluss wanderte er mit dem Text, und
        # der Satzspiegel der Folgeseiten begänne über ihm. Ein Kasten mit Text (Tabelle, Überschrift eines TOPs)
        # bleibt Inhalt, auch oben oder unten auf der Seite.
        if hoehe and gruppe.seite > 0 and not innen:
            kopf = not darueber and gruppe.unten < hoehe * 0.12
            fuss = not darunter and gruppe.oben > hoehe * 0.88
            briefkopf = briefkopf or kopf or fuss
        im_text = bool(darueber or darunter) or mit_text
        if im_text and not neben and innerhalb_spalte and not briefkopf:
            gruppe.rolle = "fluss"
            for zeile in innen:
                zeile.rolle = "grafik"
        else:
            gruppe.rolle = "hintergrund"
            # Text, der ganz in einer Hintergrundgrafik steht (Briefkopf-Kasten), gehört zum Hintergrund
            for zeile in innen:
                if gruppe.unten - gruppe.oben > zeile.unten - zeile.oben + 4:
                    zeile.rolle = "hintergrund"
    nebeneinander(in_grafik)


# --- Absätze -------------------------------------------------------------------------------------------------------


def _listenzeichen(zeile: Zeile) -> tuple[str, float] | None:
    """Listenzeichen am Zeilenanfang und Anfang des Texts danach (x in pt), wenn eine deutliche Lücke folgt."""
    zeichen = zeile.zeichen
    i = 0
    while i < len(zeichen) and not zeichen[i][0].strip():
        i += 1
    anfang = i
    while i < len(zeichen) and zeichen[i][0].strip():
        i += 1
    kandidat = "".join(z[0] for z in zeichen[anfang:i])
    if not kandidat or not _LISTENZEICHEN_RE.match(kandidat):
        return None
    ende_x = zeichen[i - 1][2]
    while i < len(zeichen) and not zeichen[i][0].strip():
        i += 1
    if i >= len(zeichen):
        return None
    text_x = zeichen[i][1]
    # Deutlich breiter als ein Leerzeichen (ein Tabulator): sonst ist es Fließtext, der mit „1.“ beginnt
    if text_x - ende_x < zeile.groesse * 0.5:
        return None
    return kandidat, text_x


def _teilzeile(zeile: Zeile, von: int, bis: int) -> Zeile:
    """Zeichen ``von`` bis ``bis`` (ohne) einer Zeile als eigene Zeile (Zelle einer Spalte)."""
    while von < bis and not zeile.zeichen[von][0].strip():
        von += 1
    while bis > von and not zeile.zeichen[bis - 1][0].strip():
        bis -= 1
    laeufe: list[Lauf] = []
    pos = 0
    for lauf in zeile.laeufe:
        anfang, ende = pos, pos + len(lauf.text)
        a, b = max(anfang, von), min(ende, bis)
        if a < b:
            teil = Lauf(
                lauf.text[a - anfang : b - anfang],
                lauf.schrift,
                lauf.groesse,
                lauf.fett,
                lauf.kursiv,
                lauf.farbe,
                lauf.x0,
                lauf.x1,
                lauf.unterstrichen,
                lauf.durchgestrichen,
                quelle=lauf.quelle,
            )
            laeufe.append(teil)
        pos = ende
    zeichen = zeile.zeichen[von:bis]
    return Zeile(
        zeile.seite,
        zeile.grund,
        zeichen[0][1] if zeichen else zeile.x0,
        zeichen[-1][2] if zeichen else zeile.x1,
        zeile.oben,
        zeile.unten,
        laeufe,
        "zelle",
        zeichen=zeichen,
    )


def _segmente(zeile: Zeile, spalten: list[float] | None = None) -> list[tuple[int, int, float, float]]:
    """
    Teile einer Zeile zwischen großen Lücken (Spalten): (Anfang, Ende, linke, rechte Kante). Mit bekannten
    ``spalten`` beginnt auch an jedem Wort, das an einer Spalte steht, ein neuer Teil: Im Blocksatz einer Zelle sind
    die Wortabstände oft so breit wie der Abstand zur nächsten Spalte.
    """
    woerter = _woerter(zeile)
    if not woerter:
        return []
    leer = _leer(zeile)
    grenze = max(3 * leer, 8.0)
    luecken = sorted(b[2] - a[3] for a, b in pairwise(woerter))
    if len(luecken) >= 3:
        # Blocksatz in einer Zelle dehnt alle Wortabstände der Zeile gleich: Sie trennen keine Spalten
        grenze = max(grenze, statistics.median(luecken) * 1.5 + 1)
    segmente = [list(woerter[0])]
    for wort in woerter[1:]:
        luecke = wort[2] - segmente[-1][3]
        an_spalte = spalten is not None and luecke > leer * 1.5 and any(abs(wort[2] - s) < 3 for s in spalten)
        if luecke > grenze or an_spalte:
            segmente.append(list(wort))
        else:
            segmente[-1][1], segmente[-1][3] = wort[1], wort[3]
    return [(int(a), int(b), float(x0), float(x1)) for a, b, x0, x1 in segmente]


def _tabellen_erkennen(fluss: list[Zeile], links: float, rechts: float) -> list[Tabelle]:
    """
    Spalten ohne Rahmen erkennen: Folgen von Zeilen, deren Teile an wenigen festen Stellen beginnen (mindestens zwei
    Zeilen mit mehreren Teilen). Ihre Zeilen werden zu Zellen einer Tabelle; eine Reihe beginnt nach einem größeren
    Abstand.
    """
    tabellen: list[Tabelle] = []
    nach_seite: dict[int, list[Zeile]] = {}
    for zeile in fluss:
        nach_seite.setdefault(zeile.seite, []).append(zeile)
    for seite, zeilen in nach_seite.items():
        zeilen.sort(key=lambda z: z.grund)
        teile = {id(z): _segmente(z) for z in zeilen}

        def liste(zeile: Zeile, teile: dict[int, list[tuple[int, int, float, float]]] = teile) -> bool:
            stuecke = teile[id(zeile)]
            erstes = zeile.text[stuecke[0][0] : stuecke[0][1]].strip() if stuecke else ""
            return len(stuecke) == 2 and bool(_LISTENZEICHEN_RE.match(erstes))

        mehrteilig = [z for z in zeilen if len(teile[id(z)]) >= 2 and not liste(z)]
        if len(mehrteilig) < 2:
            continue
        anfaenge = sorted(t[2] for z in mehrteilig for t in teile[id(z)])
        haufen: list[list[float]] = []
        for x in anfaenge:
            if haufen and x - haufen[-1][-1] < 3:
                haufen[-1].append(x)
            else:
                haufen.append([x])
        spalten = [statistics.median(h) for h in haufen if len(h) >= 2]
        # Die Zeilen auch an den Spalten teilen; dann beginnt eine Spalte dort, wo kein Text darüber hinwegläuft. Ein
        # hängender Einzug in einer Zelle (Nummer ⇥ Text) wird überlaufen und ist keine Spalte.
        teile.update({id(z): _segmente(z, spalten) for z in zeilen})
        stuecke_alle = [t for z in mehrteilig for t in teile[id(z)]]
        spalten = [
            s
            for s in spalten
            if sum(1 for t in stuecke_alle if t[2] < s - 3 and t[3] > s + 1) <= len(stuecke_alle) * 0.05
        ]
        if len(spalten) < 2:
            continue
        teile.update({id(z): _segmente(z, spalten) for z in zeilen})

        def spalte_von(x: float, spalten: list[float] = spalten) -> int | None:
            # Die Spalte, in der der Teil beginnt (auch eingerückt, etwa ein hängender Einzug in der Zelle)
            return max((i for i, s in enumerate(spalten) if s <= x + 3), default=None)

        def passt(
            zeile: Zeile, spalten: list[float] = spalten, teile: dict[int, list[tuple[int, int, float, float]]] = teile
        ) -> bool:
            stuecke = teile[id(zeile)]
            if not stuecke:
                return False
            nummern = [spalte_von(t[2]) for t in stuecke]
            if any(n is None for n in nummern) or nummern != sorted(nummern):  # type: ignore[type-var]
                return False
            # Jeder Teil endet vor der nächsten Spalte
            for stueck, nummer in zip(stuecke, nummern, strict=True):
                assert nummer is not None
                if nummer + 1 < len(spalten) and stueck[3] > spalten[nummer + 1] - 1:
                    return False
            return True

        folge: list[Zeile] = []
        kandidaten: list[Zeile | None] = [*zeilen, None]
        for kandidat in kandidaten:
            if kandidat is not None and passt(kandidat):
                # Einteilige Zeilen vor der ersten mehrteiligen (eine Überschrift) gehören nicht zur Tabelle
                if folge or len(teile[id(kandidat)]) >= 2:
                    folge.append(kandidat)
                continue
            if len(folge) >= 3 and sum(1 for z in folge if len(teile[id(z)]) >= 2 and not liste(z)) >= 2:
                tabellen.append(_tabelle_bauen(seite, folge, teile, spalten, links))
            folge = []
    return tabellen


def _tabelle_bauen(
    seite: int,
    zeilen: list[Zeile],
    teile: dict[int, list[tuple[int, int, float, float]]],
    spalten: list[float],
    links: float,
) -> Tabelle:
    # Takt: der Zeilenabstand in einer Zelle (die kleineren Abstände); eine Reihe beginnt nach einem größeren
    abstaende = sorted(a for a in (b.grund - a.grund for a, b in pairwise(zeilen)) if a > 0.5)
    takt = abstaende[len(abstaende) // 5] if abstaende else zeilen[0].groesse * 1.2
    reihen: list[list[list[Zeile]]] = []
    vorige: Zeile | None = None
    for zeile in zeilen:
        if vorige is None or zeile.grund - vorige.grund > takt * 1.3:
            reihen.append([[] for _ in spalten])
        # Teile derselben Spalte bilden eine Teilzeile (die Lücke dazwischen wird beim Setzen zum Tabulator)
        je_spalte: dict[int, list[int]] = {}
        for von, bis, x0, _ in teile[id(zeile)]:
            nummer = max(i for i, s in enumerate(spalten) if s <= x0 + 3)
            bereich = je_spalte.setdefault(nummer, [von, bis])
            bereich[1] = bis
        for nummer, (von, bis) in je_spalte.items():
            reihen[-1][nummer].append(_teilzeile(zeile, von, bis))
        zeile.rolle = "tabelle"
        vorige = zeile
    return Tabelle(seite, [links, *spalten[1:]], reihen)


# --- Tabellen mit Rahmen -------------------------------------------------------------------------------------------

#: Dickstes Rechteck (pt), das als Rahmenlinie gilt; breitere gefüllte Rechtecke sind Flächen
_LINIE_MAX = 2.5
#: Linien und Kanten, die näher beieinander liegen (pt), sind dieselbe Grenze im Raster
_RASTER_NAEHE = 2.0
#: Größtes Raster (Zellen) und meiste Linien einer Tabelle mit Rahmen; darüber bleibt die Grafik ein Bild
_RASTER_MAX_ZELLEN = 2500
_RASTER_MAX_LINIEN = 4000


def _hex(r: ctypes.c_uint, g: ctypes.c_uint, b: ctypes.c_uint) -> str:
    return f"#{r.value:02x}{g.value:02x}{b.value:02x}"


def _rahmen_teile(
    raw: Any, seite: Any, hoehe: float, bereich: Bereich, ausnahmen: list[Bereich]
) -> tuple[list[Linie], list[Flaeche]] | None:
    """
    Rahmenlinien und Flächen einer Grafik im Fluss. ``None``, wenn sie mehr enthält (Bilder, Kurven, schräge Linien,
    Formen): Dann bleibt sie ein Bild. Word zeichnet Rahmen als dünne gefüllte Rechtecke, andere Programme als Striche.
    """
    linien: list[Linie] = []
    flaechen: list[Flaeche] = []
    modus, strich = ctypes.c_int(), ctypes.c_int()
    breite = ctypes.c_float()
    matrix = raw.FS_MATRIX()
    px, py = ctypes.c_float(), ctypes.c_float()
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    for obj in seite.get_objects(max_depth=4):
        if obj.type in (raw.FPDF_PAGEOBJ_FORM, raw.FPDF_PAGEOBJ_TEXT):
            continue
        lx, ux, rx, ox = obj.get_bounds()
        oben, unten = hoehe - ox, hoehe - ux
        mx, my = (lx + rx) / 2, (oben + unten) / 2
        if not (bereich.x0 - 1 <= mx <= bereich.x1 + 1 and bereich.oben - 1 <= my <= bereich.unten + 1):
            continue
        if any(
            abs(lx - x.x0) < 0.3 and abs(rx - x.x1) < 0.3 and abs(oben - x.oben) < 0.3 and abs(unten - x.unten) < 0.3
            for x in ausnahmen
        ):
            continue  # Unterstreichung im Text der Zelle
        if obj.type != raw.FPDF_PAGEOBJ_PATH or obj.level > 0:
            return None
        if _unsichtbar(raw, obj):
            continue
        raw.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(modus), ctypes.byref(strich))
        raw.FPDFPageObj_GetMatrix(obj.raw, ctypes.byref(matrix))
        teilpfade: list[list[tuple[float, float]]] = []
        for i in range(raw.FPDFPath_CountSegments(obj.raw)):
            segment = raw.FPDFPath_GetPathSegment(obj.raw, i)
            typ = raw.FPDFPathSegment_GetType(segment)
            if typ not in (raw.FPDF_SEGMENT_MOVETO, raw.FPDF_SEGMENT_LINETO):
                return None  # Kurve
            raw.FPDFPathSegment_GetPoint(segment, ctypes.byref(px), ctypes.byref(py))
            punkt = (
                matrix.a * px.value + matrix.c * py.value + matrix.e,
                hoehe - (matrix.b * px.value + matrix.d * py.value + matrix.f),
            )
            if typ == raw.FPDF_SEGMENT_MOVETO or not teilpfade:
                teilpfade.append([punkt])
            else:
                teilpfade[-1].append(punkt)
            if raw.FPDFPathSegment_GetClose(segment):
                teilpfade[-1].append(teilpfade[-1][0])
        if strich.value and raw.FPDFPageObj_GetStrokeColor(
            obj.raw, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)
        ):
            raw.FPDFPageObj_GetStrokeWidth(obj.raw, ctypes.byref(breite))
            massstab = math.sqrt(abs(matrix.a * matrix.d - matrix.b * matrix.c)) or 1.0
            staerke, farbe = max(breite.value * massstab, 0.25), _hex(r, g, b)
            for punkte in teilpfade:
                for (x0, y0), (x1, y1) in pairwise(punkte):
                    if abs(y1 - y0) < 0.1 and abs(x1 - x0) >= 0.1:
                        linien.append(Linie(True, (y0 + y1) / 2, min(x0, x1), max(x0, x1), staerke, farbe))
                    elif abs(x1 - x0) < 0.1 and abs(y1 - y0) >= 0.1:
                        linien.append(Linie(False, (x0 + x1) / 2, min(y0, y1), max(y0, y1), staerke, farbe))
                    elif abs(x1 - x0) >= 0.1 or abs(y1 - y0) >= 0.1:
                        return None  # schräge Linie
        if modus.value and raw.FPDFPageObj_GetFillColor(
            obj.raw, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)
        ):
            if a.value == 0:
                continue
            farbe = _hex(r, g, b)
            for punkte in teilpfade:
                x0, x1 = min(p[0] for p in punkte), max(p[0] for p in punkte)
                o, u = min(p[1] for p in punkte), max(p[1] for p in punkte)
                if x1 - x0 < 0.1 and u - o < 0.1:
                    continue
                ecken = {(abs(p[0] - x0) < 0.1, abs(p[1] - o) < 0.1) for p in punkte}
                auf_kante = all(min(abs(p[0] - x0), abs(p[0] - x1)) < 0.1 for p in punkte) and all(
                    min(abs(p[1] - o), abs(p[1] - u)) < 0.1 for p in punkte
                )
                schraeg = any(abs(bx - ax) >= 0.1 and abs(by - ay) >= 0.1 for (ax, ay), (bx, by) in pairwise(punkte))
                if not auf_kante or len(ecken) < 4 or schraeg:
                    return None  # kein Rechteck (auch keine Kontur, die sich diagonal kreuzt)
                if x1 - x0 <= _LINIE_MAX and u - o <= _LINIE_MAX:
                    continue  # Eckstück, wo sich Linien treffen
                if u - o <= _LINIE_MAX:
                    linien.append(Linie(True, (o + u) / 2, x0, x1, u - o, farbe))
                elif x1 - x0 <= _LINIE_MAX:
                    linien.append(Linie(False, (x0 + x1) / 2, o, u, x1 - x0, farbe))
                elif farbe != "#ffffff":
                    flaechen.append(Flaeche(x0, o, x1, u, farbe))
    return linien, flaechen


def _haufen(werte: list[tuple[float, int]]) -> list[float]:
    """Nahe Werte zu einer Grenze zusammenfassen; die Werte mit dem höchsten Vorrang (Linien) bestimmen ihre Lage."""
    ergebnis: list[float] = []
    gruppe: list[tuple[float, int]] = []
    for wert, vorrang in sorted(werte):
        if gruppe and wert - gruppe[-1][0] > _RASTER_NAEHE:
            ergebnis.append(_haufen_mitte(gruppe))
            gruppe = []
        gruppe.append((wert, vorrang))
    if gruppe:
        ergebnis.append(_haufen_mitte(gruppe))
    return ergebnis


def _haufen_mitte(gruppe: list[tuple[float, int]]) -> float:
    hoechster = max(v for _, v in gruppe)
    werte = [w for w, v in gruppe if v == hoechster]
    return sum(werte) / len(werte)


def _linie_an(linien: list[Linie], waagerecht: bool, lage: float, von: float, bis: float) -> Linie | None:
    """Rahmenlinie an einer Grenze des Rasters, die die Strecke ``von``–``bis`` überwiegend bedeckt."""
    for linie in linien:
        if (
            linie.waagerecht == waagerecht
            and abs(linie.lage - lage) <= _RASTER_NAEHE
            and min(linie.bis, bis) - max(linie.von, von) >= (bis - von) * 0.5
        ):
            return linie
    return None


def _rahmentabelle(
    raw: Any, seite: Any, hoehe: float, bereich: Bereich, zeilen: list[Zeile], ausnahmen: list[Bereich]
) -> Rahmentabelle | None:
    """
    Grafik im Fluss als Tabelle mit Rahmen lesen (Tabellen, Kästen, schattierte Überschriften). Die Grenzen des Rasters
    kommen aus den Linien, ihren Enden und den Kanten der Flächen. Zellen werden verbunden, wo Text ohne Linie über eine
    Grenze läuft. ``None``, wenn die Grafik keine solche Tabelle ist.
    """
    teile = _rahmen_teile(raw, seite, hoehe, bereich, ausnahmen)
    if teile is None:
        return None
    linien, alle_flaechen = teile
    # Flächen in einer gleichfarbigen Fläche (Schattierung des Absatzes in der schattierten Zelle) zählen nicht
    flaechen = [
        f
        for i, f in enumerate(alle_flaechen)
        if not any(
            j != i
            and g.farbe == f.farbe
            and g.x0 - 0.2 <= f.x0
            and f.x1 <= g.x1 + 0.2
            and g.oben - 0.2 <= f.oben
            and f.unten <= g.unten + 0.2
            and (j < i or (g.x1 - g.x0) * (g.unten - g.oben) > (f.x1 - f.x0) * (f.unten - f.oben) + 0.5)
            for j, g in enumerate(alle_flaechen)
        )
    ]
    texte = [
        z
        for z in zeilen
        if z.seite == bereich.seite
        and z.rolle == "grafik"
        and bereich.oben - 1 <= z.grund <= bereich.unten + 1
        and bereich.x0 - 2 <= z.x0 <= bereich.x1 + 2
    ]
    if not texte or not (linien or flaechen):
        return None
    xs = _haufen(
        [(linie.lage, 2) for linie in linien if not linie.waagerecht]
        + [(w, 1) for linie in linien if linie.waagerecht for w in (linie.von, linie.bis)]
        + [(w, 1) for f in flaechen for w in (f.x0, f.x1)]
    )
    ys = _haufen(
        [(linie.lage, 2) for linie in linien if linie.waagerecht]
        + [(w, 1) for linie in linien if not linie.waagerecht for w in (linie.von, linie.bis)]
        + [(w, 1) for f in flaechen for w in (f.oben, f.unten)]
    )
    if len(xs) < 2 or len(ys) < 2:
        return None
    n, m = len(xs) - 1, len(ys) - 1
    if n * m > _RASTER_MAX_ZELLEN or len(linien) > _RASTER_MAX_LINIEN:
        return None
    for zeile in texte:
        if not ys[0] < zeile.grund < ys[-1]:
            return None
        if any(z.strip() and not xs[0] - 1 <= (x0 + x1) / 2 <= xs[-1] + 1 for z, x0, x1 in zeile.zeichen):
            return None

    def spalte(x: float) -> int:
        return max(0, min(n - 1, bisect.bisect_right(xs, x) - 1))

    def reihe(y: float) -> int:
        return max(0, min(m - 1, bisect.bisect_right(ys, y) - 1))

    eltern = list(range(n * m))

    def finden(k: int) -> int:
        while eltern[k] != k:
            eltern[k] = eltern[eltern[k]]
            k = eltern[k]
        return k

    def vereinen(k: int, m: int) -> bool:
        a, b = finden(k), finden(m)
        if a == b:
            return False
        eltern[max(a, b)] = min(a, b)
        return True

    # Text, der ohne Linie über eine Spaltengrenze läuft, verbindet die Zellen; ebenso eine Zeile über einer
    # Reihengrenze ohne Linie (senkrecht mittig gesetzte Zelle über mehrere Reihen)
    for zeile in texte:
        j = reihe(zeile.grund)
        leer = max(_leer(zeile) * 2.5, 5.0)
        sichtbar = [(x0, x1) for z, x0, x1 in zeile.zeichen if z.strip()]
        for (anfang1, ende), (anfang, ende2) in pairwise(sichtbar):
            # Spalte je Zeichen wie beim Verteilen unten (Mitte): „Stel|lvertretung“ blieb sonst geteilt, wenn das
            # erste „l“ über die Grenze reichte
            a, b = spalte((anfang1 + ende) / 2), spalte((anfang + ende2) / 2)
            if a != b and anfang - ende <= leer:
                for i in range(min(a, b), max(a, b)):
                    if _linie_an(linien, False, xs[i + 1], ys[j], ys[j + 1]) is None:
                        vereinen(j * n + i, j * n + i + 1)
        for k in range(1, m):
            if zeile.oben + 1 < ys[k] < zeile.unten - 1:
                for i in {spalte((x0 + x1) / 2) for x0, x1 in sichtbar}:
                    if _linie_an(linien, True, ys[k], xs[i], xs[i + 1]) is None:
                        vereinen((k - 1) * n + i, k * n + i)
    # Verbundene Zellen sind Rechtecke
    geaendert = True
    while geaendert:
        geaendert = False
        gruppen: dict[int, list[int]] = {}
        for k in range(n * m):
            gruppen.setdefault(finden(k), []).append(k)
        for mitglieder in gruppen.values():
            i0, i1 = min(k % n for k in mitglieder), max(k % n for k in mitglieder)
            j0, j1 = min(k // n for k in mitglieder), max(k // n for k in mitglieder)
            for jj in range(j0, j1 + 1):
                for ii in range(i0, i1 + 1):
                    geaendert = vereinen(mitglieder[0], jj * n + ii) or geaendert
    gruppen = {}
    for k in range(n * m):
        gruppen.setdefault(finden(k), []).append(k)
    zellen: list[Rahmenzelle] = []
    zelle_an: dict[tuple[int, int], Rahmenzelle] = {}
    for mitglieder in gruppen.values():
        i0, i1 = min(k % n for k in mitglieder), max(k % n for k in mitglieder)
        j0, j1 = min(k // n for k in mitglieder), max(k // n for k in mitglieder)
        zelle = Rahmenzelle(i0, j0, i1 - i0 + 1, j1 - j0 + 1)
        zelle.oben = _linie_an(linien, True, ys[j0], xs[i0], xs[i1 + 1])
        zelle.unten = _linie_an(linien, True, ys[j1 + 1], xs[i0], xs[i1 + 1])
        zelle.links = _linie_an(linien, False, xs[i0], ys[j0], ys[j1 + 1])
        zelle.rechts = _linie_an(linien, False, xs[i1 + 1], ys[j0], ys[j1 + 1])
        flaeche_zelle = (xs[i1 + 1] - xs[i0]) * (ys[j1 + 1] - ys[j0])
        for f in flaechen:
            breite = min(f.x1, xs[i1 + 1]) - max(f.x0, xs[i0])
            hoch = min(f.unten, ys[j1 + 1]) - max(f.oben, ys[j0])
            if breite > 0 and hoch > 0 and breite * hoch >= flaeche_zelle * 0.6:
                zelle.farbe = f.farbe
        zellen.append(zelle)
        for k in mitglieder:
            zelle_an[(k % n, k // n)] = zelle
    if {z.reihe for z in zellen} != set(range(m)):
        return None  # Reihe ganz aus verbundenen Zellen: lässt sich nicht als Tabellenzeile schreiben
    if any(z.spalten > MAX_TABLE_SPAN or z.reihen > MAX_TABLE_ROW_SPAN for z in zellen):
        return None  # Spannweite, die der Editor nicht annimmt
    for zeile in texte:
        j = reihe(zeile.grund)
        stuecke: list[list[Any]] = []
        for k, (z, x0, x1) in enumerate(zeile.zeichen):
            if not z.strip():
                continue
            zelle = zelle_an[(spalte((x0 + x1) / 2), j)]
            if stuecke and stuecke[-1][0] is zelle:
                stuecke[-1][2] = k + 1
            else:
                stuecke.append([zelle, k, k + 1])
        for zelle, von, bis in stuecke:
            zelle.zeilen.append(_teilzeile(zeile, von, bis))
    for zelle in zellen:
        zelle.zeilen.sort(key=lambda z: (z.grund, z.x0))
        # Ein Wort, das allein nicht in die Zelle passt, bricht Word zwischen zwei Buchstaben um („wöchentlic“ | „h“):
        # Schon der nächste Buchstabe passte nicht mehr bis zum rechten Innenrand (so breit wie der linke)
        rand = xs[zelle.spalte + zelle.spalten]
        for zeile, naechste in pairwise(zelle.zeilen):
            if (
                len(_woerter(zeile)) == 1
                and zeile.text.rstrip()[-1:].isalpha()
                and naechste.text[:1].islower()
                and zeile.x1 + naechste.zeichen[0][2] - naechste.zeichen[0][1] > rand - (zeile.x0 - xs[zelle.spalte])
            ):
                zeile.wortumbruch = True
    zellen.sort(key=lambda z: (z.reihe, z.spalte))
    tabelle = Rahmentabelle(bereich.seite, xs, ys, zellen, linien)
    _, oben, _, staerken = _rahmen_geometrie(tabelle)
    tabelle.oben, tabelle.unten = oben[0], oben[-1] + staerken[-1]
    return tabelle


def _absaetze(
    fluss: list[Zeile],
    links: float,
    rechts: float,
    grafiken: list[Bereich],
    tabellen: list[Tabelle] | None = None,
    rahmen: list[Rahmentabelle] | None = None,
) -> list[Absatz]:
    elemente: list[tuple[int, float, Any]] = [(z.seite, z.grund, z) for z in fluss if z.rolle != "tabelle"]
    elemente += [(g.seite, g.oben, g) for g in grafiken]
    elemente += [(t.seite, _erste_zeile(t).grund - 0.01, t) for t in tabellen or []]
    elemente += [(r.seite, r.ys[0], r) for r in rahmen or []]
    elemente.sort(key=lambda e: (e[0], e[1], e[2].x0 if isinstance(e[2], Zeile) else 0))
    absaetze: list[Absatz] = []
    akt: Absatz | None = None
    for _, _, element in elemente:
        if isinstance(element, Bereich):
            absaetze.append(Absatz([], art="grafik", bereich=element))
            akt = None
            continue
        if isinstance(element, Tabelle):
            absaetze.append(Absatz([], art="tabelle", tabelle=element))
            akt = None
            continue
        if isinstance(element, Rahmentabelle):
            absaetze.append(Absatz([], art="rahmen", rahmen=element))
            akt = None
            continue
        zeile = element
        if akt is not None and _gehoert_dazu(akt, zeile, links, rechts):
            akt.zeilen.append(zeile)
        else:
            akt = Absatz([zeile])
            absaetze.append(akt)
    return absaetze


def _erste_zeile(tabelle: Tabelle) -> Zeile:
    return min((z for reihe in tabelle.reihen[:1] for zelle in reihe for z in zelle), key=lambda z: z.grund)


def _gehoert_dazu(absatz: Absatz, zeile: Zeile, links: float, rechts: float) -> bool:
    vorige = absatz.zeilen[-1]
    if _listenzeichen(zeile) is not None:
        return False
    # Eintrag eines Inhaltsverzeichnisses: Füllzeichen bis zur Seitenzahl am Zeilenende. Jeder Eintrag ist ein Absatz;
    # verbunden wurde das Verzeichnis des Wahlprogramms zu einem Block im Blocksatz
    if _VERZEICHNIS_RE.search(vorige.text):
        return False
    haupt_alt, haupt_neu = vorige.haupt(), zeile.haupt()
    if abs(haupt_alt.groesse - haupt_neu.groesse) > 0.6 or haupt_alt.schrift != haupt_neu.schrift:
        return False
    if zeile.seite > vorige.seite + 1:
        # Dazwischen liegt eine Seite ohne Fließtext (Bild, Kapitelblatt): Sie bleibt eine eigene Seite
        # (``_seitenumbrueche``), das geht nur zwischen zwei Absätzen
        return False
    if zeile.seite != vorige.seite:
        # Fortsetzung auf der nächsten Seite: gleicher Einzug wie die Folgezeilen
        if not (_fortsetzung_x(absatz) is None or abs(zeile.x0 - (_fortsetzung_x(absatz) or zeile.x0)) < 3):
            return False
    else:
        abstand = zeile.grund - vorige.grund
        abstaende = [b.grund - a.grund for a, b in pairwise(absatz.zeilen) if a.seite == b.seite]
        erwartet = statistics.median(abstaende) if abstaende else vorige.groesse * 1.25
        if abstand > erwartet * 1.25 + 0.5 or abstand <= 0:
            return False
        folge_x = _fortsetzung_x(absatz)
        if folge_x is not None and abs(zeile.x0 - folge_x) > 3:
            return False
        if folge_x is None and len(absatz.zeilen) == 1:
            # Zweite Zeile: links höchstens so weit eingerückt wie die erste (hängender oder Erstzeileneinzug erlaubt)
            marke = _listenzeichen(vorige)
            if marke is not None:
                if abs(zeile.x0 - marke[1]) > 3:
                    return False
            elif zeile.x0 > vorige.x0 + 40 or zeile.x0 < links - 3:
                return False
    # Hätte das erste Wort der Zeile (oder sein Stück bis zu einem Bindestrich: „Ja-Stimmen:“) noch in die vorige
    # gepasst, endete diese von Hand: Absatzende nach einem Satzende, sonst ein manueller Zeilenumbruch im selben Absatz
    woerter = _woerter(zeile)
    wortbreite = 0.0
    if woerter:
        anfang, ende, x0, _ = woerter[0]
        wortbreite = zeile.zeichen[_umbruchstelle(zeile, anfang, ende) - 1][2] - x0
    if vorige.x1 + _leer(vorige) + wortbreite <= rechts - 0.3:
        # Satzende auch vor schließender Klammer oder schließendem Anführungszeichen: „… aufgeführt.)“, „… . )“
        rest = vorige.text.rstrip(SCHLIESSEND + " \t")
        satzende = rest != "" and rest[-1] in ".:!?;"
        if satzende or rechts - vorige.x1 > (rechts - links) * 0.6:
            return False
        vorige.harter_umbruch = True
    return True


def _fortsetzung_x(absatz: Absatz) -> float | None:
    if len(absatz.zeilen) < 2:
        return None
    return min(z.x0 for z in absatz.zeilen[1:])


# --- HTML ----------------------------------------------------------------------------------------------------------


def _masse(schluessel: str) -> tuple[float, float]:
    return SCHRIFT_MASSE.get(schluessel, (0.9, 0.22))


def _grundlinie_im_kasten(zeilenhoehe: float, schluessel: str, groesse: float) -> float:
    """
    Abstand der Grundlinie von der Oberkante des Zeilenkastens (pt), wie Chromium unter Linux (Gotenberg) ihn im Satz
    setzt. Der Satz nutzt ``text-rendering: geometricPrecision``, also Subpixel-Positionierung: Die Schriftgröße zählt
    auf 1/64 Pixel abgeschnitten, Aufstieg und Abstieg werden auf ganze Pixel gerundet, und wurde der Abstieg
    abgerundet, gibt der Aufstieg ihm ein Pixel ab (Blink, ``FontMetrics::AscentDescentWithHacks``). Der halbe
    Durchschuss wird abgerundet. Gemessen an Gotenberg für alle Schriften des Satzes, aufrecht und kursiv, normal und
    fett, 7 bis 24 pt, Zeilenhöhe 1,0- bis 1,5-fach: 4220 von 4224 Fällen genau, sonst ein Pixel. Die Lage auf der
    Seite rundet Chromium danach auf ganze Pixel (± 0,375 pt).
    """
    auf, ab = _masse(schluessel)
    px = math.floor(groesse * 4 / 3 * 64) / 64
    auf_px, ab_px = math.floor(auf * px + 0.5), math.floor(ab * px + 0.5)
    if ab_px < ab * px and auf_px >= 1:
        auf_px, ab_px = auf_px - 1, ab_px + 1
    hoehe_px = round(zeilenhoehe * 4 / 3 * 64) / 64
    halb = math.floor((hoehe_px - (auf_px + ab_px)) / 2)
    return (auf_px + halb) * 0.75


def _pt(wert: float) -> str:
    return f"{round(wert, 2):g}pt"


#: Chromium rechnet Längen in 1/64 Pixel (LayoutUnit), in pt: 3/256
_LAYOUT_PT = 0.75 / 64


def _zeilenhoehe_im_satz(wert: float) -> float:
    """Zeilenhöhe, wie Chromium sie setzt: ``line-height`` (zwei Stellen in pt) auf 1/64 Pixel gerundet."""
    return round(round(wert, 2) / _LAYOUT_PT) * _LAYOUT_PT


def _abstand(wert: float) -> str | None:
    """
    Senkrechter Abstand (``margin``, ``padding``) als pt-Angabe, die Chromium genau auf das nächste 1/64 Pixel setzt.
    Chromium schneidet solche Längen auf 1/64 Pixel ab (``line-height`` rundet es). Mit zwei Stellen geschrieben verlor
    so jeder Absatz im Mittel ein halbes 1/64 Pixel, über eine Seite summierte sich das (#1600). Ohne Abstand: ``None``.
    """
    schritte = round(wert / _LAYOUT_PT)
    if schritte == 0:
        return None
    # Mitte des Bereichs, den Chromium auf diese Schritte abschneidet (zur Null hin)
    return _pt((schritte + (0.5 if schritte > 0 else -0.5)) * _LAYOUT_PT)


def _stil(stile: list[str]) -> str:
    """
    Wert eines ``style``-Attributs. Maskiert: Der Schriftname steht in Anführungszeichen (``font-family: "Cousine"``)
    und beendete sonst das Attribut; die Bereinigung verwarf dann alle Angaben des Laufs oder Absatzes (#1600).
    """
    return html.escape("; ".join(stile), quote=True)


def _lauf_html(lauf: Lauf, basis_schrift: str, basis_groesse: float, text: str) -> str:
    inhalt = html.escape(text, quote=False).replace("\u00ad", "&shy;").replace("\n", "<br>")
    stile = []
    if lauf.schrift != basis_schrift:
        schrift = schriften.schrift(lauf.schrift)
        if schrift is not None:
            stile.append(f'font-family: "{schrift.name}"')
    if abs(lauf.groesse - basis_groesse) >= 0.005 and schriften.groesse_zulaessig(round(lauf.groesse, 2)):
        stile.append(f"font-size: {round(lauf.groesse, 2):g}pt")
    if stile:
        # Eine andere Schrift oder Größe teilt die feste Zeilenhöhe anders auf und machte die Zeile in Chromium höher
        # (bis zu einem Pixel, Word nur um Bruchteile): Die Zeile bestimmt allein die Schrift des Absatzes
        stile.append("line-height: 0")
    if lauf.farbe:
        stile.append(f"color: {lauf.farbe}")
    if abs(lauf.luecke) >= 0.05:
        stile.append(f"margin-left: {_pt(lauf.luecke)}")
    if abs(lauf.wortabstand) >= 0.005:
        stile.append(f"word-spacing: {round(lauf.wortabstand, 3):g}pt")
    abstand = max(-0.999, min(0.999, lauf.zeichenabstand + lauf.ersatz))
    if abs(abstand) >= 0.005:
        stile.append(f"letter-spacing: {round(abstand, 3):g}pt")
    if stile:
        inhalt = f'<span style="{_stil(stile)}">{inhalt}</span>'
    if lauf.unterstrichen:
        inhalt = f"<u>{inhalt}</u>"
    if lauf.durchgestrichen:
        inhalt = f"<s>{inhalt}</s>"
    if lauf.kursiv:
        inhalt = f"<em>{inhalt}</em>"
    if lauf.fett:
        inhalt = f"<strong>{inhalt}</strong>"
    return inhalt


def _uebergang(text: str, naechste: str) -> str:
    """
    Wie eine Zeile in die nächste übergeht: „trennung“ (Silbentrennung, das Wort läuft ohne Strich weiter),
    „verbindung“ (Bindestrich einer Wortverbindung wie „KSD-Mitarbeitende“ bleibt, kein Leerzeichen) oder „leer“.
    """
    naechstes = naechste.split(" ", 1)[0]
    if text.endswith("-") and len(text) > 1 and text[-2].isalnum() and naechstes not in _ERGAENZUNG:
        if naechstes[:1].islower():
            return "trennung"
        if naechstes[:1].isalnum():
            return "verbindung"
    return "leer"


def _im_browser(zeile: Zeile, von: int, bis: int) -> float:
    """
    Breite der Zeichen ``von`` bis ``bis`` (ohne) im Browser: Vorschübe der Schrift und je Zeichen der Zeichenabstand.
    Ersetzt der Satz die Schrift, zählen die Vorschübe der Ersatzschrift samt Ausgleich (``_ersatz_ausgleichen``): Die
    Vorschübe des Originals überschätzten eine Zeile mit enger Laufweite (InDesign) um einige Punkt.
    """
    abstand = zeile.laeufe[0].zeichenabstand if zeile.laeufe else 0.0
    if any(lauf.ersatz for lauf in zeile.laeufe):
        laeufe = [lauf for lauf in zeile.laeufe for _ in lauf.text]
        summe = 0.0
        for i in range(von, bis):
            lauf, (z, x0, x1) = laeufe[i], zeile.zeichen[i]
            vorschub = schriften.vorschub(lauf.schrift, lauf.fett, lauf.kursiv, z) if lauf.ersatz else None
            summe += (vorschub * lauf.groesse + lauf.ersatz if vorschub is not None else x1 - x0) + abstand
        return summe
    return sum(z[2] - z[1] for z in zeile.zeichen[von:bis]) + abstand * (bis - von)


def _anschluss(zeile: Zeile, naechste: Zeile, leer: float, browser: bool = False) -> tuple[float, int]:
    """
    Breite, um die eine Zeile wüchse, stünde das erste Wort der nächsten noch darin, und die Zahl der Wortabstände,
    die dabei hinzukämen. Nach einer Silbentrennung entfallen Leerzeichen und Trennstrich. ``browser``: in den Maßen
    des Browsers (Vorschübe und Zeichenabstand), sonst wie im Original gesetzt.

    Das erste Wort reicht nur bis zur ersten Stelle, an der Chromium umbrechen darf (``_umbruchstelle``): Schon
    dieses Stück darf nicht mehr passen.
    """
    woerter = _woerter(naechste)
    if not woerter or not zeile.zeichen:
        return math.inf, 0
    anfang, wort_ende, links, _ = woerter[0]
    zeichen = naechste.zeichen
    wort_ende = _umbruchstelle(naechste, anfang, wort_ende, schraegstrich=True)
    ende = len(zeile.zeichen)
    if browser:
        wort = _im_browser(naechste, anfang, wort_ende)
        strich = _im_browser(zeile, ende - 1, ende)
        # Auch das Leerzeichen trägt den Zeichenabstand, bei ersetzter Schrift auch den Ausgleich
        leer += zeile.laeufe[-1].zeichenabstand + zeile.laeufe[-1].ersatz if zeile.laeufe else 0.0
    else:
        wort = zeichen[wort_ende - 1][2] - links
        strich = zeile.zeichen[-1][2] - zeile.zeichen[-1][1]
    uebergang = _uebergang(zeile.text, naechste.text)
    if uebergang == "trennung":
        return wort - strich, 0
    if uebergang == "verbindung" or zeile.wortumbruch:
        return wort, 0
    return leer + wort, 1


def _umbruchstelle(zeile: Zeile, anfang: int, ende: int, schraegstrich: bool = False) -> int:
    """
    Ende des ersten Stücks des Worts ``anfang`` bis ``ende``, nach dem umbrochen werden darf: nach einem Bindestrich
    zwischen Buchstaben („Ja-“ | „Stimmen:“, Word und Chromium), mit ``schraegstrich`` auch nach einem Schrägstrich vor
    einem Buchstaben („Die PARTEI/“ | „ÖDP“, nur Chromium). Ohne solche Stelle das Wortende.
    """
    zeichen = zeile.zeichen
    for k in range(anfang, ende - 1):
        z, danach = zeichen[k][0], zeichen[k + 1][0]
        if z == "-" and k > anfang and zeichen[k - 1][0].isalpha() and danach.isalpha():
            return k + 1
        if schraegstrich and z == "/" and danach.isalpha():
            return k + 1
    return ende


def _zeilen_text(absatz: Absatz) -> list[tuple[Lauf, str]]:
    """Läufe des Absatzes mit Zeilenübergängen (Leerzeichen oder weiches Trennzeichen)."""
    teile: list[tuple[Lauf, str]] = []
    for i, zeile in enumerate(absatz.zeilen):
        for j, lauf in enumerate(zeile.laeufe):
            text = lauf.text
            if i > 0 and j == 0 and teile:
                letzter_lauf, letzter_text = teile[-1]
                uebergang = _uebergang(letzter_text, zeile.text)
                if absatz.zeilen[i - 1].harter_umbruch:
                    teile[-1] = (letzter_lauf, letzter_text + "\n")
                elif absatz.zeilen[i - 1].wortumbruch:
                    # Das Wort bleibt ganz; der Browser bricht an derselben Stelle um
                    teile[-1] = (letzter_lauf, letzter_text + "\u200b")
                elif uebergang == "trennung":
                    # Silbentrennung am Zeilenende: Wort zusammenführen, Trennstelle als weiches Trennzeichen
                    teile[-1] = (letzter_lauf, letzter_text[:-1] + "\u00ad")
                elif uebergang == "verbindung":
                    # Wortverbindung („KSD-Mitarbeitende“): Bindestrich bleibt, kein Leerzeichen
                    pass
                else:
                    teile[-1] = (letzter_lauf, letzter_text + " ")
            teile.append((lauf, text))
    return teile


def _woerter(zeile: Zeile, ab: int = 0) -> list[tuple[int, int, float, float]]:
    """Wörter einer Zeile ab Zeichen ``ab``: (Anfang, Ende, linke Kante, rechte Kante)."""
    woerter = []
    i = ab
    zeichen = zeile.zeichen
    while i < len(zeichen):
        while i < len(zeichen) and not zeichen[i][0].strip():
            i += 1
        if i >= len(zeichen):
            break
        anfang = i
        while i < len(zeichen) and zeichen[i][0].strip():
            i += 1
        woerter.append((anfang, i, zeichen[anfang][1], zeichen[i - 1][2]))
    return woerter


def _leer(zeile: Zeile) -> float:
    haupt = zeile.haupt()
    return LEERZEICHEN.get(haupt.schrift, 0.25) * haupt.groesse


def _umbruch_zugabe(absatz: Absatz, laengste: float) -> float:
    """
    Platz rechts über die längste Zeile eines linksbündigen Absatzes hinaus. Chromium setzt eine Zeile bis zu etwa
    1,5 pt breiter als das Original (Rundung der Zeichenbreiten); die Zeile soll trotzdem passen. Höchstens so viel,
    dass das erste Wort der nächsten Zeile (nach einer Trennung: der Rest des Worts) nicht hochrutscht.
    """
    zugabe = 1.5
    for zeile, naechste in pairwise(absatz.zeilen):
        bedarf = zeile.x1 + _anschluss(zeile, naechste, _leer(zeile))[0]
        if laengste < bedarf < math.inf:  # sonst endet die Zeile im Original vorzeitig (manueller Umbruch)
            zugabe = min(zugabe, bedarf - laengste - 1.0)
    return max(0.25, zugabe)


def _wortabstaende(absatz: Absatz, rechts: float, text_ab: int) -> None:
    """
    Wortabstände im Blocksatz, damit jede Zeile genau die Wörter des Originals trägt (je Zeile an ihren Läufen):
    - Word staucht die Abstände einer Zeile, wenn ein Wort sonst nicht mehr passt: negativer Wortabstand, gerade so
      viel, dass die Zeile passt, und nicht so viel, dass das erste Wort der nächsten Zeile noch hochrutscht.
    - Word bricht nach den Breiten der Schrift um, zeichnet aber mit gerundeten, meist schmaleren Breiten (der
      übernommene Zeichenabstand). Im Browser bliebe dann Platz für das erste Wort der nächsten Zeile: positiver
      Wortabstand, gerade so viel, dass es nicht mehr hineinpasst. Bis zum Rand dehnt der Blocksatz die Zeile ohnehin.
    - Chromium dehnt im Blocksatz auch den Tabulator hinter einem Listenzeichen, Word nicht: Der Text der ersten Zeile
      rückte um bis zu 8 pt nach rechts. In dieser Zeile füllt der Wortabstand die Zeile deshalb fast ganz, für den
      Blocksatz bleibt kaum etwas zu verteilen.
    """
    zeilen = absatz.zeilen
    for nr, zeile in enumerate(zeilen[:-1]):
        mit_tab = nr == 0 and text_ab > 0
        woerter = _woerter(zeile, text_ab if nr == 0 else 0)
        if len(woerter) < 2:
            continue
        leer = _leer(zeile)
        abstand = zeile.laeufe[0].zeichenabstand if zeile.laeufe else 0.0
        breite = rechts - woerter[0][2]
        abstaende = len(woerter) - 1
        # Wörter in den Maßen des Browsers (``_im_browser``); die Leerzeichen in der Schrift des Satzes, mit dem
        # Ausgleich einer ersetzten Schrift (``_ersatz_ausgleichen``)
        ersatz = next((lauf.ersatz for lauf in zeile.laeufe if lauf.ersatz), 0.0)
        natuerlich = sum(_im_browser(zeile, w[0], w[1]) for w in woerter) + abstaende * (leer + abstand + ersatz)
        zusatz, mehr_abstaende = _anschluss(zeile, zeilen[nr + 1], leer, browser=True)
        # Auch knapp passende Zeilen etwas stauchen: Rundungen im Browser kosten sonst das letzte Wort
        noetig = (natuerlich - breite + 0.3) / abstaende
        if noetig > 0:
            wert = noetig + 0.02
            if zusatz < math.inf:
                grenze = (natuerlich + zusatz - breite) / (abstaende + mehr_abstaende)
                wert = min(wert, max(noetig + 0.005, grenze - 0.02))
            wert = -wert
        elif not zeile.harter_umbruch and (natuerlich + zusatz < breite + 0.3 or mit_tab):
            # Ab ``unten`` passt das nächste Wort sicher nicht mehr, bis ``oben`` passt die Zeile selbst: die Mitte.
            # Auch wenn das Wort nach dieser Rechnung nur knapp passt: Im Browser passte es dann oft noch (0,2 pt Luft,
            # Niederschrift S. 98 und 101), und der Rest der Seite stand eine Zeile zu hoch.
            unten = (breite + 0.3 - natuerlich - zusatz) / (abstaende + mehr_abstaende)
            oben = (breite - natuerlich - 0.3) / abstaende
            if unten > oben:
                # Kein Wortabstand sperrt das Wort aus und lässt die Zeile passen (nach einer Trennung bleibt vom
                # nächsten Wort oft nur ein Buchstabe): Die Zeile selbst geht vor
                wert = oben
            elif mit_tab:
                wert = max(unten, oben - 0.3 / abstaende)
            else:
                wert = (unten + oben) / 2
        else:
            continue
        for lauf in zeile.laeufe:
            lauf.wortabstand = round(wert, 3)


def _ersatz_ausgleichen(zeile: Zeile, nur_im_wort: bool = False) -> None:
    """
    Nennt das PDF eine Schrift, die der Satz nicht hat (Cronos Pro, gesetzt in Arimo), sind die Zeichen im Browser
    anders breit: Zeilen brächen anders um, Text liefe über die Seite und läge auf dem Hintergrund der nächsten
    (Koalitionsvertrag: 85 statt 69 Seiten). Ein Zeichenabstand gleicht die Breite der Zeile aus; Umbrüche und Seiten
    bleiben, nur die Buchstaben sehen anders aus.

    Gemessen wird über Stücke ohne große Lücke (Tabulator), Leerzeichen eingeschlossen: Auch sie sind in der Ersatzschrift
    anders breit, und PDFs ohne eigene Leerzeichen kennen nur den Abstand zwischen den Wörtern. Im Blocksatz zählen nur
    die Wörter (``nur_im_wort``); die Leerzeichen dehnt der Satz. Ligaturen („fi“) liegen im Stück und zählen mit beiden
    Zeichen. Bei metrisch gleichen Schriften (Arimo für Arial) bleibt nichts zu tun.

    Nur Stücke aus ersetzten Läufen (und von PDFium ergänzten Leerzeichen) zählen, und nur diese Läufe bekommen den
    Ausgleich: Ein Aufzählungszeichen aus „Symbol“ vor Text in Arial ändert an der Zeile nichts (Beschlussvorlage).
    """
    if not any(_ersetzt(lauf.quelle) for lauf in zeile.laeufe):
        return
    laeufe = [lauf for lauf in zeile.laeufe for _ in lauf.text]
    eigen = {id(lauf) for lauf in zeile.laeufe if not _ersetzt(lauf.quelle) and lauf.quelle and lauf.text.strip()}
    zeichen = zeile.zeichen
    grenze = max(2 * _leer(zeile), 4.0)
    original = im_satz = 0.0
    anzahl = 0
    k = 0
    while k < len(zeichen):
        if not zeichen[k][0].strip():
            k += 1
            continue
        anfang = ende = k
        k += 1
        while k < len(zeichen):
            z, x0, _ = zeichen[k]
            if not z.strip():
                if nur_im_wort:
                    break
            elif x0 - zeichen[ende][2] > grenze:
                break
            else:
                ende = k
            k += 1
        if any(id(laeufe[i]) in eigen for i in range(anfang, ende + 1)):
            continue
        original += zeichen[ende][2] - zeichen[anfang][1]
        for i in range(anfang, ende + 1):
            lauf = laeufe[i]
            vorschub = schriften.vorschub(lauf.schrift, lauf.fett, lauf.kursiv, zeichen[i][0])
            if vorschub is None:
                return
            im_satz += vorschub * lauf.groesse
        # Sichtbar ist ein Stück aus n Zeichen Vorschübe plus n - 1 Zeichenabstände breit (der letzte folgt ihm)
        anzahl += ende - anfang
    # Einen Zeichenabstand aus der Pixelrundung (``_zeichenabstand``) setzt der Browser schon; ausgeglichen wird nur,
    # was darüber hinaus fehlt
    schon = zeile.laeufe[0].zeichenabstand if zeile.laeufe else 0.0
    if anzahl >= 5 and abs(wert := (original - im_satz) / anzahl - schon) >= 0.01:
        for lauf in zeile.laeufe:
            if id(lauf) not in eigen:
                lauf.ersatz = round(wert, 3)


@functools.cache
def _ersetzt(quelle: str) -> bool:
    """
    Setzt der Satz die Schrift ``quelle`` des PDFs mit einer anderen (unbekannte Schrift in Arimo, Garamond in Noto
    Serif)? Nicht, wenn er sie selbst hat oder ihr metrisches Gegenstück (Arimo für Arial, Carlito für Calibri).
    """
    if not quelle:
        return False
    schrift = schriften.schrift(_schrift_aus_name(quelle)[0])
    if schrift is None:
        return True
    # Metrisch gleich sind nur die Namen einer Schrift mit Office-Gegenstück (Helvetica wie Arial wie Arimo); Georgia
    # setzt Noto Serif anders breit
    gleich = (schrift.name, schrift.office_name, *schrift.ersetzt) if schrift.office_name else (schrift.name,)
    grund = _grundname(quelle).replace(" ", "").casefold()
    return grund not in {n.replace(" ", "").casefold() for n in gleich}


def _zeichenabstand(zeile: Zeile, ab: int, nur_im_wort: bool = False) -> None:
    """
    Breite der Zeile wie im Original: Manche Programme (Word im Kompatibilitätsmodus) runden jede Zeichenbreite auf
    ganze Bildschirmpixel, die Zeile wird dadurch schmaler oder breiter als mit den Breiten der Schrift. Der Mittelwert
    der Abweichung zwischen benachbarten Zeichen wird als Zeichenabstand der Läufe dieser Zeile übernommen; dann
    passt in die Zeile genau, was im Original darin stand.
    """
    leer = _leer(zeile)
    zeichen = zeile.zeichen
    abweichungen = []
    for k in range(max(ab, 0), len(zeichen) - 1):
        a, b = zeichen[k], zeichen[k + 1]
        if b[1] - a[2] > max(2 * leer, 4.0):
            continue  # Tabulator oder große Lücke
        if nur_im_wort and (not a[0].strip() or not b[0].strip()):
            continue  # Blocksatz: Wortabstände sind gedehnt
        luecke = b[1] - a[2]
        if a[0] == " " and a[2] - a[1] < 0.01:
            # Von PDFium ergänztes Leerzeichen zwischen zwei Textstücken (ohne eigene Breite): Die Lücke dahinter ist
            # das Leerzeichen selbst, nur was davon abweicht, ist Zeichenabstand
            luecke -= leer
        abweichungen.append(luecke)
    if len(abweichungen) < 8:
        return
    wert = sum(abweichungen) / len(abweichungen)
    if abs(wert) < 0.01 or abs(wert) > 0.6:
        return
    for lauf in zeile.laeufe:
        lauf.zeichenabstand = round(wert, 3)


def _luecken_setzen(zeile: Zeile, ab: int, rechts: float, tab_frei: bool) -> float | None:
    """
    Große Lücken innerhalb einer Zeile (kein Blocksatz) übernehmen. Eine einzelne Lücke wird zum Tabulator (Rückgabe:
    Tabulatorweite in pt, gemessen vom Zeilenanfang), wie Word sie setzt, etwa „Ratsantrag ⇥ Münster, 28.09.2026“.
    Mehrere Lücken (Unterschriften nebeneinander, gesperrte Zeilen in Tabellenzellen) werden zum Wortabstand der
    Leerzeichen davor. Ein Abstand vor dem folgenden Lauf (``margin-left``) ginge im Editor verloren, wenn zwei Läufe
    mit gleicher Lücke aufeinander folgen: ProseMirror fasst Läufe mit gleichen Angaben zu einem zusammen. Der
    Wortabstand gilt für jedes Leerzeichen eines Laufs und übersteht das Zusammenfassen.
    """
    leer = _leer(zeile)
    woerter = _woerter(zeile, ab)
    luecken = [
        (vorher, nachher) for vorher, nachher in pairwise(woerter) if nachher[2] - vorher[3] > max(3 * leer, 6.0)
    ]
    if not luecken:
        return None
    if len(luecken) == 1 and tab_frei and ab == 0:
        vorher, nachher = luecken[0]
        _text_ersetzen(zeile, vorher[1], nachher[0], "\t")
        return nachher[2] - zeile.x0
    #: Leerraum vor einer Lücke (Anfang, Ende) → Wortabstand je Leerzeichen
    leerraum: dict[tuple[int, int], float] = {}
    #: Rückfall, wenn zwischen den Wörtern nicht nur Leerzeichen stehen: Abstand vor dem folgenden Wort
    abstand: dict[int, float] = {}
    # Schrift je Zeichen: Ein Leerzeichen hinter einem Spiegelstrich in Courier ist doppelt so breit wie in Arial
    schrift_je_zeichen = [lauf for lauf in zeile.laeufe for _ in lauf.text]
    for vorher, nachher in luecken:
        anzahl = nachher[0] - vorher[1]
        if all(z[0] == " " for z in zeile.zeichen[vorher[1] : nachher[0]]):
            breite = sum(
                LEERZEICHEN.get(lauf.schrift, 0.25) * lauf.groesse
                for lauf in schrift_je_zeichen[vorher[1] : nachher[0]]
            )
            leerraum[(vorher[1], nachher[0])] = (nachher[2] - vorher[3] - breite) / anzahl
        else:
            abstand[nachher[0]] = max(0.0, nachher[2] - vorher[3] - leer)
    schnitte = {i for bereich in leerraum for i in bereich} | set(abstand)
    neu: list[Lauf] = []
    pos = 0
    for lauf in zeile.laeufe:
        text = lauf.text
        grenzen = [0, *[i - pos for i in sorted(schnitte) if pos < i < pos + len(text)], len(text)]
        for a, b in pairwise(grenzen):
            if a == b:
                continue
            wortabstand = next((w for (von, bis), w in leerraum.items() if von <= pos + a < bis), lauf.wortabstand)
            # Teile behalten alle Angaben des Laufs, auch den Zeichenabstand der Zeile (ohne ihn wurde eine Zeile mit
            # großen Lücken im Export um einige pt breiter, und ihr letztes Wort brach um)
            neu.append(
                replace(lauf, text=text[a:b], luecke=abstand.get(pos + a, 0.0), wortabstand=round(wortabstand, 3))
            )
        pos += len(text)
    zeile.laeufe = neu
    return None


def _text_ersetzen(zeile: Zeile, von: int, bis: int, ersatz: str) -> None:
    """Zeichen ``von`` bis ``bis`` (ohne) der Zeile durch ``ersatz`` ersetzen (im Lauf, in dem ``von`` liegt)."""
    pos = 0
    for lauf in zeile.laeufe:
        anfang, ende = pos, pos + len(lauf.text)
        if anfang <= von < ende or (von == ende and lauf is zeile.laeufe[-1]):
            lokal_von = von - anfang
            lokal_bis = min(bis, ende) - anfang
            lauf.text = lauf.text[:lokal_von] + ersatz + lauf.text[lokal_bis:]
            rest = bis - ende
            pos = ende
            # Was über den Lauf hinausreicht (nur Leerzeichen), in den folgenden Läufen entfernen
            for folgender in zeile.laeufe[zeile.laeufe.index(lauf) + 1 :]:
                if rest <= 0:
                    break
                weg = min(rest, len(folgender.text))
                folgender.text = folgender.text[weg:]
                rest -= weg
            zeile.laeufe = [lauf_ for lauf_ in zeile.laeufe if lauf_.text]
            return
        pos = ende


def _absatz_html(
    absatz: Absatz,
    vorher: Absatz | None,
    links: float,
    rechts: float,
    basis_schrift: str,
    basis_groesse: float,
    zeilenhoehen: dict[tuple[str, float], float],
    pixel: bool = False,
    abstand_vor: float | None = None,
    abstand_nach: float | None = None,
    seitenanfang: float | None = None,
) -> str:
    erste = absatz.zeilen[0]
    haupt = erste.haupt()
    groesse = haupt.groesse
    schluessel = haupt.schrift
    grund, zeilenhoehe = _satzlage(absatz, zeilenhoehen)
    stile: list[str] = []
    # Senkrechte Lage: Abstand so, dass die erste Grundlinie genau an der Stelle des Originals steht
    oben_kasten = grund - _grundlinie_im_kasten(zeilenhoehe, schluessel, groesse)
    if abstand_vor is not None:
        abstand = oben_kasten - abstand_vor  # erster Absatz einer Tabellenzelle: Abstand zur Reihe darüber
    elif vorher is not None and _letzte_seite(vorher) == erste.seite:
        unten_vorher = _unterkante(vorher, zeilenhoehen)
        abstand = oben_kasten - unten_vorher
    else:
        abstand = 0.0  # am Seitenanfang setzt die Satz-Kette den Block an den Satzspiegel
    if (oben := _abstand(abstand)) is not None:
        stile.append(f"margin-top: {oben}")
    if seitenanfang is not None and oben_kasten > seitenanfang and (innen := _abstand(oben_kasten - seitenanfang)):
        # Word behält den Abstand vor dem Absatz auch oben auf der Seite; die Satz-Kette setzt den Block aber an den
        # Satzspiegel. Ein Innenabstand oben gehört zum Block und bleibt.
        stile.append(f"padding-top: {innen}")
    # Letzter Absatz einer Zelle mit Rahmen: füllt die Zelle genau bis zur Reihe darunter; ragt sein Zeilenkasten im
    # Original über die Zelle hinaus (Word misst die Zeile knapper), zieht ein negativer Abstand die Zelle zurück
    stile.append(f"margin-bottom: {_abstand(abstand_nach or 0.0) or '0pt'}")
    stile.append(f"line-height: {_pt(zeilenhoehe)}")
    if schluessel != basis_schrift:
        schrift = schriften.schrift(schluessel)
        if schrift is not None:
            stile.append(f'font-family: "{schrift.name}"')
    if abs(groesse - basis_groesse) >= 0.005 and schriften.groesse_zulaessig(round(groesse, 2)):
        stile.append(f"font-size: {round(groesse, 2):g}pt")

    marker = _listenzeichen(erste)
    folge_x = _fortsetzung_x(absatz)
    ausrichtung = _ausrichtung(absatz, links, rechts)
    tabweite: float | None = None
    # Rechte Kante, bis zu der die Zeilen reichen dürfen (Umbruchkante)
    umbruch_rechts = rechts
    # Index des ersten Zeichens nach dem Listenzeichen (dort beginnt der Blocksatz der ersten Zeile)
    text_ab = 0
    if marker is not None:
        text_ab = next((i for i, z in enumerate(erste.zeichen) if abs(z[1] - marker[1]) < 0.01), 0)
    if ausrichtung == "justify":
        kante = rechts
        if absatz.rand_rechts is not None and absatz.rand_rechts < rechts - 0.5:
            kante = absatz.rand_rechts + 0.25
            stile.append(f"padding-right: {_pt(rechts - kante)}")
        elif absatz.rand_rechts is not None and absatz.rand_rechts + 0.25 > rechts:
            umbruch_rechts = kante = absatz.rand_rechts + 0.25
        if pixel:
            letzte = len(absatz.zeilen) - 1
            for nr, zeile in enumerate(absatz.zeilen):
                # Nur gedehnte Zeilen ohne die Wortabstände; in der letzten Zeile (und vor einem manuellen Umbruch)
                # stehen die Leerzeichen ungedehnt und zählen mit wie im linksbündigen Satz. Reicht eine solche Zeile im
                # Original über die Kante des Blocksatzes (Rundung), bleibt es bei den Wörtern: In ihrer vollen Breite
                # bräche ihr letztes Wort um.
                gedehnt = (nr < letzte and not zeile.harter_umbruch) or zeile.x1 > kante - 0.3
                _zeichenabstand(zeile, text_ab if nr == 0 else 0, nur_im_wort=gedehnt)
        for nr, zeile in enumerate(absatz.zeilen):
            _ersatz_ausgleichen(zeile, nur_im_wort=nr < len(absatz.zeilen) - 1 and not zeile.harter_umbruch)
        _wortabstaende(absatz, kante, text_ab)
    else:
        if ausrichtung == "left":
            laengste = max(z.x1 for z in absatz.zeilen)
            umbruch_rechts = max(rechts, laengste + _umbruch_zugabe(absatz, laengste))
        for nr, zeile in enumerate(absatz.zeilen):
            if pixel:
                _zeichenabstand(zeile, text_ab if nr == 0 else 0)
            _ersatz_ausgleichen(zeile)
            tab = _luecken_setzen(
                zeile, text_ab if nr == 0 else 0, rechts, tab_frei=marker is None and tabweite is None
            )
            if tab is not None:
                tabweite = tab
    teile = _zeilen_text(absatz)
    if marker is not None:
        zeichen, text_x = marker
        # Die Folgezeilen stehen am hängenden Einzug, der Text der ersten Zeile am Tabstopp. Word rundet ihn im
        # Kompatibilitätsmodus auf ein Pixel (Niederschrift S. 105: 106,62 statt 107,37 pt). Der Tabulator springt an
        # den Einzug (Chromium misst Tabstopps vom Rand des Inhalts), ein Abstand vor dem Text schiebt ihn zurück.
        einzug_x = folge_x if folge_x is not None and abs(folge_x - text_x) < 1.5 else text_x
        tab = einzug_x - erste.x0
        stile.append(f"padding-left: {_pt(einzug_x - links)}")
        stile.append(f"text-indent: {_pt(-tab)}")
        stile.append(f"tab-size: {_pt(tab)}")
        # Das Listenzeichen und die Lücke als Tabulator
        erster_lauf, erster_text = teile[0]
        rest = erster_text.split(" ", 1)[1] if " " in erster_text else ""
        if erster_text.strip() == zeichen:
            teile[0] = (erster_lauf, zeichen + "\t")
            # Folgendes Leerzeichen vor dem Text entfernen
            if len(teile) > 1:
                teile[1] = (teile[1][0], teile[1][1].lstrip())
        else:
            teile[0] = (erster_lauf, zeichen + "\t")
            teile.insert(1, (erster_lauf, rest.lstrip()))
        # Erster Lauf mit Text nach dem Listenzeichen (ein Leerzeichen dazwischen kann ein eigener Lauf sein)
        k = next((k for k in range(1, len(teile)) if teile[k][1]), None)
        if abs(text_x - einzug_x) >= 0.05 and k is not None:
            lauf, text = teile[k]
            teile[k] = (replace(lauf, luecke=text_x - einzug_x), text)
    else:
        einzug_x = folge_x if folge_x is not None else erste.x0
        # Rechtsbündig oder mittig: Die Lage jeder Zeile folgt aus der Ausrichtung, ein Einzug der ersten Zeile schöbe
        # sie zur Seite („des Rates“ über „am Mittwoch, …“ stand 105 pt zu weit rechts)
        erstzeile = erste.x0 - einzug_x
        if ausrichtung in ("right", "center"):
            einzug_x = links
            erstzeile = 0.0
            if (rand := _ausgerichtet_bis(absatz, ausrichtung, links, rechts)) is not None:
                stile.append(f"padding-right: {_pt(rand)}" if rand > 0 else f"margin-right: {_pt(rand)}")
        einzug = einzug_x - links
        if einzug >= 0.05:
            stile.append(f"padding-left: {_pt(einzug)}")
        if folge_x is not None and abs(erstzeile) >= 0.05:
            stile.append(f"text-indent: {_pt(erstzeile)}")
    if tabweite is not None:
        stile.append(f"tab-size: {_pt(tabweite)}")
    if umbruch_rechts - rechts >= 0.05:
        # Eine Zeile ragt im Original über den Satzspiegel (ein langes Wort, eine Adresse): So viel Platz rechts, wie
        # sie braucht. Mehr nicht, sonst rutschte ein Wort der nächsten Zeile hoch.
        stile.append(f"margin-right: {_pt(rechts - umbruch_rechts)}")
    if ausrichtung != "left":
        stile.append(f"text-align: {ausrichtung}")
    inhalt = "".join(_lauf_html(lauf, schluessel, groesse, text) for lauf, text in teile if text)
    return f'<p style="{_stil(stile)}">{inhalt}</p>'


def _tabelle_html(
    absatz: Absatz,
    vorher: Absatz | None,
    links: float,
    rechts: float,
    basis_schrift: str,
    basis_groesse: float,
    zeilenhoehen: dict[tuple[str, float], float],
    pixel: bool,
    seitenanfang: float | None = None,
) -> str:
    """Spalten ohne Rahmen als Tabelle: feste Spaltenbreiten, Zellen ohne Innenabstand, Abstände über die Absätze."""
    tabelle = absatz.tabelle
    assert tabelle is not None
    # Spaltengrenzen in ganzen Pixeln vom linken Rand (je Spalte gerundet verschöben sich die hinteren Spalten)
    pixel_x = [round((g - tabelle.spalten[0]) * 4 / 3) for g in [*tabelle.spalten, rechts]]
    breiten_px = [max(1, b - a) for a, b in pairwise(pixel_x)]
    grenzen = [tabelle.spalten[0] + p * 0.75 for p in pixel_x]
    erste = _erste_zeile(tabelle)
    if vorher is not None and _letzte_seite(vorher) == tabelle.seite:
        unten = _unterkante(vorher, zeilenhoehen)
    elif seitenanfang is not None:
        # Oben auf der Seite setzt die Kette die erste Reihe an den Satzspiegel; der Abstand bis zum Text steht in
        # den Absätzen der Zellen
        unten = seitenanfang
    else:
        haupt = erste.haupt()
        unten = erste.grund - _grundlinie_im_kasten(
            zeilenhoehen.get((haupt.schrift, round(haupt.groesse, 1)), haupt.groesse * 1.15),
            haupt.schrift,
            haupt.groesse,
        )
    tabelle.oben = unten
    # Absätze je Zelle; eine Reihe reicht bis zur ersten Zeile der nächsten. Den Abstand zwischen den Reihen trägt
    # wie in Word die obere Reihe: Passt sie mit ihm nicht mehr auf die Seite, wandert sie (Zeilen einer Tabelle
    # trennt Word nicht).
    zellen_absaetze = [
        [_absaetze(zz, grenzen[n], grenzen[n + 1], []) if zz else [] for n, zz in enumerate(reihe)]
        for reihe in tabelle.reihen
    ]
    oben_reihe = [
        min((_kaesten(a[0], zeilenhoehen)[0][1] for a in zellen if a), default=None) for zellen in zellen_absaetze
    ]
    reihen_html = []
    for j, zellen in enumerate(zellen_absaetze):
        unten_inhalt = max((_unterkante(a[-1], zeilenhoehen) for a in zellen if a), default=unten)
        naechste = oben_reihe[j + 1] if j + 1 < len(oben_reihe) else None
        ende = max(naechste if naechste is not None else unten_inhalt, unten)
        zellen_html = []
        for nummer, absaetze in enumerate(zellen):
            links_zelle, rechts_zelle = grenzen[nummer], grenzen[nummer + 1]
            if absaetze:
                teile = []
                vorher_zelle: Absatz | None = None
                for nr, zellabsatz in enumerate(absaetze):
                    teile.append(
                        _absatz_html(
                            zellabsatz,
                            vorher_zelle,
                            links_zelle,
                            rechts_zelle,
                            basis_schrift,
                            basis_groesse,
                            zeilenhoehen,
                            pixel,
                            abstand_vor=unten if vorher_zelle is None else None,
                            abstand_nach=(
                                ende - _unterkante(zellabsatz, zeilenhoehen) if nr == len(absaetze) - 1 else None
                            ),
                        )
                    )
                    vorher_zelle = zellabsatz
                inhalt = "".join(teile)
            else:
                # Leere Zelle: so hoch wie die Reihe (die Zeilenhöhe der Grundschrift machte sie sonst höher)
                inhalt = f'<p style="line-height: {_pt(max(0.1, ende - unten))}"></p>'
            zellen_html.append(f'<td colwidth="{breiten_px[nummer]}">{inhalt}</td>')
        reihen_html.append(f"<tr>{''.join(zellen_html)}</tr>")
        unten = ende
    tabelle.unten = unten
    return f'<table data-rahmen="ohne"><tbody>{"".join(reihen_html)}</tbody></table>'


def _strich(staerke: float) -> float:
    """Strichstärke, wie Chromium einen Rahmen zeichnet (pt): ganze Pixel, mindestens eines."""
    return max(1, math.floor(staerke * 4 / 3 + 0.01)) * 0.75


def _rahmen_geometrie(rahmen: Rahmentabelle) -> tuple[list[float], list[float], list[float], list[float]]:
    """
    Linke Kanten der Spalten und Oberkanten der Reihen (pt) mit den Strichstärken an jeder Grenze. Eine Zelle zeichnet
    ihren Rahmen oben und links in ihrem eigenen Kasten, die letzte Spalte und Reihe auch rechts und unten: Die Grenze
    beginnt deshalb an der Außenkante der Linie.
    """

    def staerken(waagerecht: bool, grenzen: list[float]) -> list[float]:
        return [
            max(
                (
                    _strich(linie.staerke)
                    for linie in rahmen.linien
                    if linie.waagerecht == waagerecht and abs(linie.lage - g) <= _RASTER_NAEHE
                ),
                default=0.0,
            )
            for g in grenzen
        ]

    tx, ty = staerken(False, rahmen.xs), staerken(True, rahmen.ys)
    return (
        [x - t / 2 for x, t in zip(rahmen.xs, tx, strict=True)],
        [y - t / 2 for y, t in zip(rahmen.ys, ty, strict=True)],
        tx,
        ty,
    )


def _rand_stil(seite: str, linie: Linie | None) -> str:
    return f"border-{seite}: {_pt(_strich(linie.staerke))} solid {linie.farbe}" if linie is not None else ""


def _rahmen_html(
    absatz: Absatz,
    vorher: Absatz | None,
    links: float,
    basis_schrift: str,
    basis_groesse: float,
    zeilenhoehen: dict[tuple[str, float], float],
    pixel: bool,
    seitenanfang: float | None = None,
) -> str:
    """
    Tabelle mit Rahmen: getrennte Zellrahmen ohne Abstand dazwischen (oben und links je Zelle, außen rechts und unten),
    Spaltenbreiten in ganzen Pixeln wie im Editor. Der Text steht über die Absatzmaße an der Stelle des Originals; der
    letzte Absatz jeder Zelle füllt sie bis zur Reihe darunter, damit jede Reihe so hoch ist wie im Original.
    """
    rahmen = absatz.rahmen
    assert rahmen is not None
    xs, ys, tx, ty = _rahmen_geometrie(rahmen)
    n, m = len(xs) - 1, len(ys) - 1
    # Spaltengrenzen in ganzen Pixeln vom linken Rand der Tabelle (TipTap liest die Spaltenbreiten als Pixel)
    pixel_x = [round((x - xs[0]) * 4 / 3) for x in xs[:-1]] + [round((xs[-1] + tx[-1] - xs[0]) * 4 / 3)]
    kante = [xs[0] + p * 0.75 for p in pixel_x]
    stile = []
    if vorher is not None and _letzte_seite(vorher) == rahmen.seite:
        if (oben := _abstand(ys[0] - _unterkante(vorher, zeilenhoehen))) is not None:
            stile.append(f"margin-top: {oben}")
    elif seitenanfang is not None and ys[0] > seitenanfang and (oben := _abstand(ys[0] - seitenanfang)):
        # Oben auf der Seite: Die Satz-Kette behält den Abstand über einer Tabelle
        stile.append(f"margin-top: {oben}")
    if abs(xs[0] - links) >= 0.05:
        stile.append(f"margin-left: {_pt(xs[0] - links)}")
    # Rechte Kante des Texts je Spaltengrenze: das Ende der längsten Zeile (wie beim Satzspiegel). Nur Zellen mit
    # mehreren Zeilen brechen um; stehen in einer Spalte nur einzeilige Zellen, bekommen sie die ganze Breite (eine
    # Nummer wie „17.“ liefe sonst bei minimal breiterer Schrift in die nächste Zeile).
    textkante: dict[int, float] = {}
    for zelle in rahmen.zellen:
        ende = zelle.spalte + zelle.spalten
        if len(zelle.zeilen) >= 2:
            for zeile in zelle.zeilen:
                textkante[ende] = max(textkante.get(ende, 0.0), zeile.x1 + 0.25)
    reihen_html = []
    for j in range(m):
        zellen_html = []
        for zelle in (z for z in rahmen.zellen if z.reihe == j):
            i0, i1 = zelle.spalte, zelle.spalte + zelle.spalten
            j1 = zelle.reihe + zelle.reihen
            letzte_spalte, letzte_reihe = i1 == n, j1 == m
            stil = [
                _rand_stil("top", zelle.oben),
                _rand_stil("left", zelle.links),
                _rand_stil("right", zelle.rechts) if letzte_spalte else "",
                _rand_stil("bottom", zelle.unten) if letzte_reihe else "",
            ]
            innen_links = kante[i0] + (_strich(zelle.links.staerke) if zelle.links else 0.0)
            innen_rechts = kante[i1] - (_strich(zelle.rechts.staerke) if zelle.rechts and letzte_spalte else 0.0)
            text_rechts = min(textkante.get(i1, innen_rechts), innen_rechts)
            if innen_rechts - text_rechts >= 0.05:
                stil.append(f"padding-right: {_pt(innen_rechts - text_rechts)}")
            if zelle.farbe:
                stil.append(f"background-color: {zelle.farbe}")
            innen_oben = ys[j] + (_strich(zelle.oben.staerke) if zelle.oben else 0.0)
            innen_unten = ys[j1]
            inhalt = ""
            if zelle.zeilen:
                absaetze = _absaetze(zelle.zeilen, innen_links, text_rechts, [])
                teile = []
                vorher_zelle: Absatz | None = None
                for nr, zellabsatz in enumerate(absaetze):
                    teile.append(
                        _absatz_html(
                            zellabsatz,
                            vorher_zelle,
                            innen_links,
                            text_rechts,
                            basis_schrift,
                            basis_groesse,
                            zeilenhoehen,
                            pixel,
                            abstand_vor=innen_oben if vorher_zelle is None else None,
                            abstand_nach=(
                                innen_unten - _unterkante(zellabsatz, zeilenhoehen) if nr == len(absaetze) - 1 else None
                            ),
                        )
                    )
                    vorher_zelle = zellabsatz
                inhalt = "".join(teile)
            else:
                # Leere Zelle: ein leerer Absatz so hoch wie die Zelle
                inhalt = f'<p style="line-height: {_pt(max(0.1, innen_unten - innen_oben))}"></p>'
            attribute = ""
            if zelle.spalten > 1:
                attribute += f' colspan="{zelle.spalten}"'
            if zelle.reihen > 1:
                attribute += f' rowspan="{zelle.reihen}"'
            breiten = ",".join(str(max(1, pixel_x[i + 1] - pixel_x[i])) for i in range(i0, i1))
            stil_text = _stil([s for s in stil if s])
            stil_attr = f' style="{stil_text}"' if stil_text else ""
            zellen_html.append(f'<td{attribute} colwidth="{breiten}"{stil_attr}>{inhalt}</td>')
        reihen_html.append(f"<tr>{''.join(zellen_html)}</tr>")
    stil_tabelle = f' style="{_stil(stile)}"' if stile else ""
    return f'<table data-rahmen="treu"{stil_tabelle}><tbody>{"".join(reihen_html)}</tbody></table>'


def _letzte_seite(absatz: Absatz) -> int:
    if absatz.art == "grafik" and absatz.bereich is not None:
        return absatz.bereich.seite
    if absatz.art == "tabelle" and absatz.tabelle is not None:
        return absatz.tabelle.seite
    if absatz.art == "rahmen" and absatz.rahmen is not None:
        return absatz.rahmen.seite
    return absatz.zeilen[-1].seite


def _unterkante(absatz: Absatz, zeilenhoehen: dict[tuple[str, float], float]) -> float:
    """Unterkante des letzten Zeilenkastens (bzw. der Grafik oder Tabelle), wie der Satz sie setzt."""
    if absatz.art == "grafik" and absatz.bereich is not None:
        return absatz.bereich.oben + _bildhoehe(absatz)
    if absatz.art == "tabelle" and absatz.tabelle is not None:
        return absatz.tabelle.unten
    if absatz.art == "rahmen" and absatz.rahmen is not None:
        return absatz.rahmen.unten
    return _kaesten(absatz, zeilenhoehen)[-1][2]


def _bildhoehe(absatz: Absatz) -> float:
    """
    Höhe eines Bilds im Satz (pt). Chromium schneidet die Breite auf 1/64 Pixel ab und rechnet die Höhe aus dem
    Seitenverhältnis des gerenderten Bilds, wieder auf 1/64 Pixel abgeschnitten. Die Höhe im Original weicht davon um
    bis zu einem halben Pixel ab; der Abstand zum nächsten Block rechnet ab der Unterkante im Satz (#1600).
    """
    bereich = absatz.bereich
    assert bereich is not None
    if absatz.bild[12:16] != b"IHDR":  # kein PNG gerendert
        return bereich.unten - bereich.oben
    breite_png = int.from_bytes(absatz.bild[16:20], "big")
    hoehe_png = int.from_bytes(absatz.bild[20:24], "big")
    # Breite in 1/64 Pixel, wie ``_grafik_html`` sie schreibt (zwei Stellen in pt)
    breite = math.floor(round(bereich.x1 - bereich.x0, 2) / _LAYOUT_PT + 1e-6)
    return math.floor(breite * hoehe_png / max(1, breite_png) + 1e-6) * _LAYOUT_PT


def _satzlage(absatz: Absatz, zeilenhoehen: dict[tuple[str, float], float]) -> tuple[float, float]:
    """
    Grundlinie der ersten Zeile und Zeilenhöhe im Satz, so dass jede Zeile des Absatzes auf demselben Pixel steht wie
    im Original. Chromium setzt jede Grundlinie auf ganze Pixel (0,75 pt), die Lage davor
    rechnet es in 1/64 Pixel. Word rechnet ebenso in Pixeln, aber mit der unrunden Zeilenhöhe der Schrift (Arial 11 pt:
    16,87 px): Meist stehen die Zeilen 17 px auseinander, jede siebte bis achte nur 16 px. Mit der häufigsten Höhe als
    Zeilenhöhe wanderte der Text deshalb je Absatz um bis zu 1 pt (#1600). Passt keine Zeilenhöhe zu allen Zeilen
    (eine Zeile mit größerer Schrift), bleibt es beim häufigsten Abstand.
    """
    if absatz.satz is not None:
        return absatz.satz
    haupt = absatz.zeilen[0].haupt()
    abstaende = [b.grund - a.grund for a, b in pairwise(absatz.zeilen) if a.seite == b.seite]
    if abstaende:
        hoehe = statistics.median(abstaende)
    else:
        hoehe = zeilenhoehen.get((haupt.schrift, round(haupt.groesse, 1)), haupt.groesse * 1.15)
    seiten = [[z.grund for z in absatz.zeilen if z.seite == s] for s in sorted({z.seite for z in absatz.zeilen})]
    # Eine Zeile: mitten auf ihr Pixel, damit kleine Abweichungen davor sie nicht auf das nächste schieben
    absatz.satz = _raster(seiten) or (round(seiten[0][0] / 0.75) * 0.75, _zeilenhoehe_im_satz(hoehe))
    return absatz.satz


def _raster(seiten: list[list[float]]) -> tuple[float, float] | None:
    """
    Grundlinie der ersten Zeile und Zeilenhöhe (pt, je auf 1/64 Pixel), mit denen Chromium jede Grundlinie auf das
    Pixel rundet, auf dem sie im Original liegt; die Zeilenhöhe möglichst nah am mittleren Abstand. ``seiten``: die
    Grundlinien des Absatzes je Seite. Die Zeilenhöhe gilt auf allen Seiten, die erste Zeile jeder Folgeseite setzt die
    Satz-Kette an den Satzspiegel; dort muss das Raster nur zu den Abständen passen. ``None``: Keine Zeilenhöhe passt
    zu allen Zeilen.
    """
    ziele = [[round(g / 0.75) for g in gruende] for gruende in seiten]
    schritte = sum(len(z) - 1 for z in ziele)
    if schritte == 0:
        return None
    mittel = sum(z[-1] - z[0] for z in ziele) / schritte
    if mittel < 4:  # keine Textzeilen untereinander
        return None
    bester: tuple[tuple[float, float], float, float] | None = None
    for k in range(round((mittel - 1) * 64), round((mittel + 1) * 64) + 1):
        schritt = k / 64
        # Je Seite: Lage der ersten Grundlinie (px), bei der jede Zeile auf ihr Pixel gerundet wird
        lagen = [
            (max(z - 0.5 - i * schritt for i, z in enumerate(zz)), min(z + 0.5 - i * schritt for i, z in enumerate(zz)))
            for zz in ziele
        ]
        spiel = min(bis - von for von, bis in lagen)
        if spiel < 2 / 64:  # mit Spiel, Chromium rundet die Hälfte nicht verlässlich
            continue
        guete = (abs(schritt - mittel), -spiel)
        if bester is None or guete < bester[0]:
            bester = (guete, schritt, sum(lagen[0]) / 2)
    if bester is None:
        return None
    _, schritt, start = bester
    return round(start * 64) / 64 * 0.75, schritt * 0.75


def _kaesten(absatz: Absatz, zeilenhoehen: dict[tuple[str, float], float]) -> list[tuple[int, float, float]]:
    """
    Lage des Absatzes je Seite, wie der Satz ihn setzt: (Seite, Ober-, Unterkante). Die erste Zeile einer Seite steht
    an ihrer Stelle im Original, jede weitere genau eine Zeilenhöhe tiefer. Weicht das Original davon ab (eine Zeile
    mit größerer Schrift ist dort etwas höher), bleibt der Fehler in diesem Absatz: Der nächste rechnet ab dieser
    Unterkante, nicht ab der des Originals.
    """
    haupt = absatz.zeilen[0].haupt()
    grund, zeilenhoehe = _satzlage(absatz, zeilenhoehen)
    versatz = _grundlinie_im_kasten(zeilenhoehe, haupt.schrift, haupt.groesse)
    kaesten: list[tuple[int, float, float]] = []
    for seite in sorted({z.seite for z in absatz.zeilen}):
        auf_der_seite = [z for z in absatz.zeilen if z.seite == seite]
        oben = (grund if seite == absatz.zeilen[0].seite else auf_der_seite[0].grund) - versatz
        kaesten.append((seite, oben, oben + len(auf_der_seite) * zeilenhoehe))
    return kaesten


def _kanten_markieren(absaetze: list[Absatz]) -> None:
    """
    Einzeilige Absätze, die genau dort beginnen, wo auch Zeilen anderer Absätze beginnen (ein Einzug), sind
    linksbündig, auch wenn sie zufällig kurz vor dem rechten Rand oder um die Mitte enden: „von der Verwaltung
    (Oberbürgermeister …):“ endet in der Niederschrift je nach Seite 0,5 bis 2,5 pt vor dem Rand, beginnt aber stets
    am Einzug von „auf Vorschlag der SPD-Fraktion:“. Rechtsbündig gesetzt stand die Zeile bis zu 2,5 pt daneben.
    """
    text = [a for a in absaetze if a.art == "text" and a.zeilen]
    # Anfänge aller Zeilen in Schritten von 0,1 pt
    anfaenge = Counter(round(z.x0 * 10) for a in text for z in a.zeilen)
    for absatz in text:
        if len(absatz.zeilen) == 1:
            schritt = round(absatz.zeilen[0].x0 * 10)
            # Mehr als die eigene Zeile beginnt an dieser Stelle (± 0,1 pt)
            absatz.an_kante = sum(anfaenge[schritt + d] for d in (-1, 0, 1)) > 1


def _ausrichtung(absatz: Absatz, links: float, rechts: float) -> str:
    zeilen = absatz.zeilen
    mitte = (links + rechts) / 2
    # Am Einzug anderer Absätze bleibt eine Zeile linksbündig (``_kanten_markieren``), ebenso ein Listenpunkt, dessen
    # Zeilen zufällig um die Mitte liegen (Wahlprogramm: „● Europäische Bürger*innen-Initiativen …“ stand mittig)
    if not absatz.an_kante and _listenzeichen(zeilen[0]) is None:
        if all(abs(z.x1 - rechts) < 2.5 for z in zeilen) and any(z.x0 > links + 20 for z in zeilen):
            return "right"
        if all(abs((z.x0 + z.x1) / 2 - mitte) < 3 for z in zeilen) and all(z.x0 > links + 10 for z in zeilen):
            return "center"
    innen = zeilen[:-1]
    if len(innen) >= 2:
        # Blocksatz: die meisten Zeilen enden an derselben Kante, am Satzspiegel oder kurz davor (Einzug rechts)
        kante = statistics.median(z.x1 for z in innen)
        am_rand = [z for z in innen if abs(z.x1 - kante) < 0.8]
        # Im Blocksatz reicht keine Zeile über die Kante hinaus. Tut es eine, ist der Absatz linksbündig und einige
        # Zeilen enden nur zufällig an derselben Stelle (sonst würde die Kante zum Einzug rechts, und die längere
        # Zeile bräche im Export um).
        ueber_kante = any(z.x1 > kante + 1.5 for z in innen)
        if kante > rechts - 20 and not ueber_kante and len(am_rand) >= max(2, round(len(innen) * 0.6)):
            absatz.rand_rechts = max(z.x1 for z in am_rand)
            # Zeilen, die nicht bis zur Kante reichen, enden mit einem manuellen Zeilenumbruch: Word dehnt sie nicht
            for zeile in innen:
                zeile.harter_umbruch = abs(zeile.x1 - kante) >= 1.5
            return "justify"
    if len(zeilen) == 2 and len(_woerter(zeilen[0])) >= 2:
        # Nur eine Zeile vor der letzten: Blocksatz, wenn sie am Rand endet. Ihre Kante misst der Vorschub, nicht die
        # Tinte; knapp davor zählt sie mit, wenn die Wortabstände sichtbar gedehnt sind. Ein einzelnes Wort lässt
        # sich nicht ausgleichen („Betrag“ über „€“ im Tabellenkopf): linksbündig, mit Platz bis vor das nächste Wort.
        abstand = abs(zeilen[0].x1 - rechts)
        if abstand < 1.0:
            return "justify"
        if abstand < 3.0 and _gedehnt(zeilen[0]):
            # Die gedehnte Zeile zeigt die Kante des Blocksatzes (bis 3 pt vor dem Ende der längsten Zeile: In Word
            # im Kompatibilitätsmodus enden gedehnte Zeilen je nach Rundung bis 2,7 pt davor)
            absatz.rand_rechts = zeilen[0].x1
            return "justify"
    return "left"


def _ausgerichtet_bis(absatz: Absatz, ausrichtung: str, links: float, rechts: float) -> float | None:
    """
    Abstand rechts (positiv: Innenabstand, negativ: Außenabstand), damit ein mittiger Absatz um die Mitte seiner Zeilen
    im Original steht und ein rechtsbündiger an deren Ende. Die rechte Kante des Satzspiegels ist das Ende der längsten
    Zeile, Word richtet aber am echten Rand oder in einer Zelle an seinen Innenrändern aus: Die Titel der Niederschrift
    standen 0,7 pt, „Nr.“ im Tabellenkopf 2,8 pt neben dem Original. ``None``, wenn nichts zu verschieben ist oder eine
    Zeile im schmaleren Kasten umbrechen könnte.
    """
    enden = [(z.x0, max((b for c, _, b in z.zeichen if c.strip()), default=z.x1)) for z in absatz.zeilen]
    if ausrichtung == "center":
        mitte = statistics.median((x0 + x1) / 2 for x0, x1 in enden)
        kante = 2 * mitte - links
        # Jede Zeile braucht im Kasten links bis ``kante`` ihre Breite und etwas Luft für die Rundung im Browser
        if kante - links < max(x1 - x0 for x0, x1 in enden) + 1.0:
            return None
    else:
        kante = max(x1 for _, x1 in enden)
    rand = rechts - kante
    return rand if abs(rand) >= 0.05 else None


def _gedehnt(zeile: Zeile) -> bool:
    """Die Wortabstände der Zeile sind deutlich breiter als ein Leerzeichen (Median, ein Tabulator zählt nicht)."""
    woerter = _woerter(zeile)
    luecken = [b[2] - a[3] for a, b in pairwise(woerter)]
    return bool(luecken) and statistics.median(luecken) > 1.5 * _leer(zeile)


def _grafik_html(
    absatz: Absatz,
    vorher: Absatz | None,
    links: float,
    zeilenhoehen: dict[tuple[str, float], float],
    seitenanfang: float | None = None,
) -> str:
    bereich = absatz.bereich
    assert bereich is not None
    stile = []
    if vorher is not None and _letzte_seite(vorher) == bereich.seite:
        stile.append(f"margin-top: {_abstand(bereich.oben - _unterkante(vorher, zeilenhoehen)) or '0pt'}")
    elif seitenanfang is not None and bereich.oben > seitenanfang and (oben := _abstand(bereich.oben - seitenanfang)):
        # Oben auf der Seite: Die Satz-Kette behält den Abstand über einem Bild
        stile.append(f"margin-top: {oben}")
    if bereich.x0 - links > 0.3:
        stile.append(f"margin-left: {_pt(bereich.x0 - links)}")
    stile.append("margin-bottom: 0pt")
    stile.append(f"width: {_pt(bereich.x1 - bereich.x0)}")
    daten = base64.b64encode(absatz.bild).decode("ascii")
    return f'<img src="data:image/png;base64,{daten}" alt="" style="{_stil(stile)}">'


# --- Hintergrund und Grafiken --------------------------------------------------------------------------------------


def _zusammenfassen(grafiken: list[Bereich], fluss: list[Zeile]) -> list[Bereich]:
    """
    Grafiken im Fluss, die dicht untereinander stehen (Zeilen einer Tabelle mit eigenem Rahmen), zu einem Bild
    zusammenfassen, wenn kein Fließtext dazwischen steht: ein Bild statt vieler, ohne Rundung je Zeile.
    """
    ergebnis: list[Bereich] = []
    for grafik in sorted(grafiken, key=lambda g: (g.seite, g.oben)):
        vorige = ergebnis[-1] if ergebnis else None
        if (
            vorige is not None
            and vorige.seite == grafik.seite
            and 0 <= grafik.oben - vorige.unten < 8
            and min(vorige.x1, grafik.x1) - max(vorige.x0, grafik.x0)
            > 0.8 * min(vorige.x1 - vorige.x0, grafik.x1 - grafik.x0)
            and not any(z.seite == grafik.seite and vorige.unten < z.grund < grafik.oben for z in fluss)
        ):
            vorige.x0, vorige.x1 = min(vorige.x0, grafik.x0), max(vorige.x1, grafik.x1)
            vorige.unten = max(vorige.unten, grafik.unten)
            continue
        ergebnis.append(grafik)
    return ergebnis


def _grafik_rendern(pdf: Any, bereich: Bereich) -> bytes:
    seite = pdf[bereich.seite]
    breite, hoehe = seite.get_size()
    rand = 0.8
    crop = (
        max(0.0, bereich.x0 - rand),
        max(0.0, hoehe - bereich.unten - rand),
        max(0.0, breite - bereich.x1 - rand),
        max(0.0, bereich.oben - rand),
    )
    bild = seite.render(scale=GRAFIK_SKALA, crop=crop).to_pil().convert("RGB")
    puffer = io.BytesIO()
    # Tabellen und Kästen sind meist schwarz-weiß: dann Graustufen (ein Drittel der Größe); Farbbilder als Palette
    from PIL import ImageChops

    rot, gruen, blau = bild.split()
    if not ImageChops.difference(rot, gruen).getbbox() and not ImageChops.difference(rot, blau).getbbox():
        bild = bild.convert("L")
    elif bild.width * bild.height > 250_000:
        bild = bild.convert("P", palette=1, colors=256)  # 1 = Image.Palette.ADAPTIVE
    bild.save(puffer, format="PNG", optimize=True)
    # Bereich an die gerenderte Kante anpassen
    bereich.x0, bereich.x1 = crop[0], breite - crop[2]
    bereich.oben, bereich.unten = crop[3], hoehe - crop[1]
    return puffer.getvalue()


def _weg(
    raw: Any, typ: int, kasten: tuple[float, float, float, float], weg_zeilen: list[Zeile], weg_bereiche: list[Bereich]
) -> bool:
    """Gehört ein Objekt (``kasten``: links, oben, rechts, unten auf der Seite) zum Fließtext oder einer Grafik im Fluss?"""
    links_x, oben, r, unten = kasten
    mx, my = (links_x + r) / 2, (oben + unten) / 2
    if typ == raw.FPDF_PAGEOBJ_TEXT:
        for zeile in weg_zeilen:
            if zeile.oben - 1.5 <= my <= zeile.unten + 1.5 and zeile.x0 - 2 <= mx <= zeile.x1 + 2:
                return True
    for bereich in weg_bereiche:
        im_bereich = bereich.x0 - 1 <= mx <= bereich.x1 + 1 and bereich.oben - 1 <= my <= bereich.unten + 1
        if im_bereich and (typ != raw.FPDF_PAGEOBJ_TEXT or bereich.rolle == "fluss"):
            return True
    return False


#: Ein Objekt der Seite in der Reihenfolge des Inhaltsstroms: Art (FPDF_PAGEOBJ_*), weg, Objekte eines Formulars
_Objekt = tuple[int, bool, list[Any] | None]


def _objekte(
    raw: Any,
    behaelter: Any,
    formular: bool,
    hoehe: float,
    matrix: tuple[float, ...],
    weg_zeilen: list[Zeile],
    weg_bereiche: list[Bereich],
) -> list[_Objekt]:
    """
    Objekte einer Seite oder eines Formulars in der Reihenfolge des Inhaltsstroms, je mit der Entscheidung, ob es
    wegfällt. PDFium nennt die Lage von Objekten in einem Formular in dessen Koordinaten: ``matrix`` bildet sie auf
    die Seite ab.
    """
    anzahl = raw.FPDFFormObj_CountObjects(behaelter) if formular else raw.FPDFPage_CountObjects(behaelter)
    objekte: list[_Objekt] = []
    for i in range(anzahl):
        obj = raw.FPDFFormObj_GetObject(behaelter, i) if formular else raw.FPDFPage_GetObject(behaelter, i)
        typ = raw.FPDFPageObj_GetType(obj)
        if typ == raw.FPDF_PAGEOBJ_FORM:
            m = raw.FS_MATRIX()
            raw.FPDFPageObj_GetMatrix(obj, m)
            a, b, c, d, e, f = matrix
            # Formular in Formular: erst die eigene Matrix, dann die des Behälters
            innen = (
                m.a * a + m.b * c,
                m.a * b + m.b * d,
                m.c * a + m.d * c,
                m.c * b + m.d * d,
                m.e * a + m.f * c + e,
                m.e * b + m.f * d + f,
            )
            kinder = _objekte(raw, obj, True, hoehe, innen, weg_zeilen, weg_bereiche)
            objekte.append((typ, False, kinder))
            continue
        werte = [ctypes.c_float() for _ in range(4)]
        raw.FPDFPageObj_GetBounds(obj, *(ctypes.byref(w) for w in werte))
        links_x, unten_y, rechts_x, oben_y = (w.value for w in werte)
        a, b, c, d, e, f = matrix
        ecken = [(x, y) for x in (links_x, rechts_x) for y in (unten_y, oben_y)]
        xs = [a * x + c * y + e for x, y in ecken]
        ys = [b * x + d * y + f for x, y in ecken]
        kasten = (min(xs), hoehe - max(ys), max(xs), hoehe - min(ys))
        objekte.append((typ, _weg(raw, typ, kasten, weg_zeilen, weg_bereiche), None))
    return objekte


class _NichtZuordenbarError(Exception):
    """Die Befehle des Inhaltsstroms passen nicht zu den Objekten, die PDFium liest."""


#: Befehle, aus denen PDFium je ein Objekt macht
_TEXT_BEFEHLE = {b"Tj", b"TJ", b"'", b'"'}
_PFAD_BEFEHLE = {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"}


def _befehle_filtern(
    raw: Any, befehle: list[Any], objekte: list[_Objekt], ressourcen: Any, schreiber: Any, zaehler: list[int]
) -> list[Any]:
    """
    Befehle eines Inhaltsstroms ohne die der wegfallenden Objekte. Text: der Befehl entfällt (bei ``'`` und ``"``
    bleibt der Zeilenwechsel), Pfad: gemalt wird nicht mehr (``n``, ein Beschnitt davor bleibt), Bild und Schattierung:
    der Befehl entfällt. Ein Formular mit wegfallenden Objekten wird für diese Seite kopiert und gefiltert.

    Ein Textbefehl rückt die Textposition um seine Breite weiter. Folgt im selben Textblock ein Text, der bleibt, ohne
    dass die Position dazwischen neu gesetzt wird, bleibt der Befehl stehen, aber unsichtbar (Darstellungsart 3):
    Sonst rückte der verbliebene Text nach links.
    """
    from pypdf.generic import ContentStream, NameObject, NumberObject

    position = 0

    def naechstes(art: int) -> _Objekt:
        nonlocal position
        if position >= len(objekte) or objekte[position][0] != art:
            raise _NichtZuordenbarError
        position += 1
        return objekte[position - 1]

    def folgender_text_bleibt(ab: int) -> bool:
        """
        Bleibt ein späterer Text im selben Block ohne neue Position (Td, Tm, T*)? Er setzt nach dem Vorschub aller
        Textbefehle davor an, auch wenn mehrere hintereinander wegfallen.
        """
        naechster = position
        for _, folgender in befehle[ab:]:
            if folgender in (b"Tj", b"TJ"):
                if naechster < len(objekte) and not objekte[naechster][1]:
                    return True
                naechster += 1
            elif folgender in (b"ET", b"Td", b"TD", b"Tm", b"T*", b"'", b'"'):
                return False
        return False

    xobjekte = ressourcen.get("/XObject") if ressourcen is not None else None
    xobjekte = xobjekte.get_object() if xobjekte is not None else None
    neu: list[Any] = []
    # Darstellungsart des Texts (Tr) samt Stapel für q/Q, damit ein unsichtbar gesetzter Befehl sie wiederherstellt
    darstellung: Any = NumberObject(0)
    gesichert: list[Any] = []
    for nummer, (operanden, befehl) in enumerate(befehle):
        if befehl == b"Tr" and operanden:
            darstellung = operanden[0]
        elif befehl == b"q":
            gesichert.append(darstellung)
        elif befehl == b"Q" and gesichert:
            darstellung = gesichert.pop()
        if befehl in _TEXT_BEFEHLE:
            if naechstes(raw.FPDF_PAGEOBJ_TEXT)[1]:
                if folgender_text_bleibt(nummer + 1):
                    neu += [([NumberObject(3)], b"Tr"), (operanden, befehl), ([darstellung], b"Tr")]
                elif befehl == b"'":
                    neu.append(([], b"T*"))
                elif befehl == b'"':
                    neu += [([operanden[0]], b"Tw"), ([operanden[1]], b"Tc"), ([], b"T*")]
                continue
        elif befehl in _PFAD_BEFEHLE:
            if naechstes(raw.FPDF_PAGEOBJ_PATH)[1]:
                neu.append(([], b"n"))
                continue
        elif befehl == b"sh":
            if naechstes(raw.FPDF_PAGEOBJ_SHADING)[1]:
                continue
        elif befehl == b"INLINE IMAGE":
            if naechstes(raw.FPDF_PAGEOBJ_IMAGE)[1]:
                continue
        elif befehl == b"Do":
            if xobjekte is None or operanden[0] not in xobjekte:
                raise _NichtZuordenbarError
            xobjekt = xobjekte[operanden[0]].get_object()
            art = xobjekt.get("/Subtype")
            if art == "/Image":
                if naechstes(raw.FPDF_PAGEOBJ_IMAGE)[1]:
                    continue
            elif art == "/Form":
                _, _, kinder = naechstes(raw.FPDF_PAGEOBJ_FORM)
                if kinder is not None and _irgendwas_weg(kinder):
                    innen = ContentStream(xobjekt, schreiber)
                    eigene = xobjekt.get("/Resources")
                    innen.operations = _befehle_filtern(
                        raw,
                        innen.operations,
                        kinder,
                        eigene.get_object() if eigene is not None else ressourcen,
                        schreiber,
                        zaehler,
                    )
                    # Eine echte Kopie: ``clone`` gibt ein Objekt desselben Schreibers sonst unverändert zurück, und
                    # andere Seiten mit demselben Formular verlören ihren Text
                    kopie = xobjekt.clone(schreiber, force_duplicate=True)
                    kopie.set_data(innen.get_data())
                    zaehler[0] += 1
                    name = NameObject(f"/MdHg{zaehler[0]}")
                    xobjekte[name] = schreiber._add_object(kopie)
                    neu.append(([name], b"Do"))
                    continue
            else:
                raise _NichtZuordenbarError
        neu.append((operanden, befehl))
    if position != len(objekte):
        raise _NichtZuordenbarError
    return neu


def _irgendwas_weg(objekte: list[_Objekt]) -> bool:
    return any(weg or (kinder is not None and _irgendwas_weg(kinder)) for _, weg, kinder in objekte)


def _hintergrund(
    raw: Any,
    pdf: Any,
    daten: bytes,
    hoehe: float,
    weg_zeilen_je_seite: dict[int, list[Zeile]],
    weg_bereiche_je_seite: dict[int, list[Bereich]],
) -> bytes | None:
    """
    Die Originalseiten ohne Fließtext und Grafiken im Fluss. Gestrichen werden nur die Befehle dieser Objekte im
    Inhaltsstrom; alles andere bleibt Byte für Byte. Baut PDFium den Inhalt einer Seite neu auf, verliert es manche
    Farbräume (ICC-Farben aus InDesign: Das hellgraue Titelblatt des Koalitionsvertrags wurde schwarz). ``None``, wenn
    sich Befehle und Objekte nicht eindeutig zuordnen lassen.
    """
    from pypdf import PdfWriter
    from pypdf.generic import ContentStream

    try:
        schreiber = PdfWriter(clone_from=io.BytesIO(daten))
        zaehler = [0]
        for nr, seite in enumerate(schreiber.pages):
            weg_zeilen = weg_zeilen_je_seite.get(nr, [])
            weg_bereiche = weg_bereiche_je_seite.get(nr, [])
            if not weg_zeilen and not weg_bereiche:
                continue
            # Die Seite von PDFium festhalten: Gibt Python sie frei, schließt PDFium sie, und der Griff zählt null Objekte
            seite_pdfium = pdf[nr]
            objekte = _objekte(raw, seite_pdfium.raw, False, hoehe, (1, 0, 0, 1, 0, 0), weg_zeilen, weg_bereiche)
            if not _irgendwas_weg(objekte):
                continue
            inhalt = seite.get_contents()
            if inhalt is None:
                raise _NichtZuordenbarError
            if not isinstance(inhalt, ContentStream):
                inhalt = ContentStream(inhalt, schreiber)
            ressourcen = seite.get("/Resources")
            inhalt.operations = _befehle_filtern(
                raw,
                inhalt.operations,
                objekte,
                ressourcen.get_object() if ressourcen is not None else None,
                schreiber,
                zaehler,
            )
            seite.replace_contents(inhalt)
        puffer = io.BytesIO()
        schreiber.write(puffer)
        return puffer.getvalue()
    except _NichtZuordenbarError:
        logger.info("Hintergrund: Inhaltsstrom und Objekte passen nicht zusammen, PDFium baut die Seiten neu auf")
        return None
    except Exception:
        logger.warning(
            "Hintergrund über den Inhaltsstrom fehlgeschlagen, PDFium baut die Seiten neu auf", exc_info=True
        )
        return None


def _entfernen(raw: Any, seite: Any, hoehe: float, weg_zeilen: list[Zeile], weg_bereiche: list[Bereich]) -> None:
    """Fließtext und Grafiken im Fluss aus einer Seite des Hintergrunds entfernen (PDFium baut die Seite neu auf)."""
    zu_entfernen = []
    for obj in seite.get_objects(max_depth=4):
        if obj.type == raw.FPDF_PAGEOBJ_FORM:
            continue
        links_x, b, r, t = obj.get_bounds()
        if _weg(raw, obj.type, (links_x, hoehe - t, r, hoehe - b), weg_zeilen, weg_bereiche):
            zu_entfernen.append(obj)
    for obj in zu_entfernen:
        eltern = obj.container if hasattr(obj, "container") else None
        if eltern is not None and getattr(eltern, "type", None) == raw.FPDF_PAGEOBJ_FORM:
            raw.FPDFFormObj_RemoveObject(eltern.raw, obj.raw)
        else:
            seite.remove_obj(obj)
    seite.gen_content()


# --- Briefpapier als Vorlage ---------------------------------------------------------------------------------------

#: Höchstens so viele verschiedene Textzeilen nennt ``hintergrund_texte`` (Kopf- und Fußzeilen, Absender)
MAX_HINTERGRUND_TEXTE = 50


def _text_der_zeile(zeile: Zeile) -> str:
    return " ".join(zeile.text.split())


def hintergrund_texte(daten: bytes) -> list[str]:
    """
    Textzeilen eines Briefpapiers (Hintergrund eines übernommenen PDFs), jede einmal, in Lesereihenfolge.

    Für „Als Vorlage speichern“: Eine Kopfzeile wie „Antrag an den Rat Nr. A-R/0067/2026“ gehört zum Original, nicht zur
    Vorlage; die Person wählt sie ab (``ohne_texte``). Logos und Linien sind keine Textzeilen.
    """
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    texte: list[str] = []
    pdf = pdfium.PdfDocument(daten)
    try:
        for nr in range(len(pdf)):
            seite = pdf[nr]
            for zeile in _zeilen_der_seite(raw, seite, nr, seite.get_size()[1], Counter()):
                text = _text_der_zeile(zeile)
                if text and text not in texte:
                    texte.append(text)
                if len(texte) >= MAX_HINTERGRUND_TEXTE:
                    return texte
    finally:
        pdf.close()
    return texte


def _formulare_entfernen(raw: Any, seite: Any, hoehe: float, weg_zeilen: list[Zeile]) -> None:
    """
    Formular-Objekte (Form XObject) der Seite, die ganz in einer weggelassenen Textzeile liegen. Word und LibreOffice
    legen Kopf- und Fußzeilen oft so an. Text darin meldet PDFium in den Koordinaten des Formulars, und was aus einem
    Formular entfernt wird, schreibt es nicht zurück; ein Formular, das nur diese Zeile trägt, geht deshalb als Ganzes.
    Logos und Linien passen nie in den Kasten einer Textzeile und bleiben.
    """
    weg = []
    for obj in seite.get_objects(max_depth=1):
        if obj.type != raw.FPDF_PAGEOBJ_FORM:
            continue
        links_x, unten_y, rechts_x, oben_y = obj.get_bounds()
        oben, unten = hoehe - oben_y, hoehe - unten_y
        for zeile in weg_zeilen:
            if (
                zeile.x0 - 3 <= links_x
                and rechts_x <= zeile.x1 + 3
                and zeile.oben - 3 <= oben
                and unten <= zeile.unten + 3
            ):
                weg.append(obj)
                break
    for obj in weg:
        seite.remove_obj(obj)
    if weg:
        seite.gen_content()


def ohne_texte(daten: bytes, texte: set[str]) -> bytes:
    """Das Briefpapier ohne die Textzeilen ``texte`` (wie ``hintergrund_texte`` sie nennt); alles andere bleibt."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    pdf = pdfium.PdfDocument(daten)
    try:
        for nr in range(len(pdf)):
            seite = pdf[nr]
            hoehe = seite.get_size()[1]
            weg = [z for z in _zeilen_der_seite(raw, seite, nr, hoehe, Counter()) if _text_der_zeile(z) in texte]
            if weg:
                _entfernen(raw, seite, hoehe, weg, [])
                _formulare_entfernen(raw, seite, hoehe, weg)
        puffer = io.BytesIO()
        pdf.save(puffer)
        return puffer.getvalue()
    finally:
        pdf.close()


# --- Ablauf --------------------------------------------------------------------------------------------------------


def uebernehmen(daten: bytes) -> Ergebnis:
    """PDF analysieren und in Fließtext (HTML) und Hintergrund (PDF) teilen. Wirft ``NichtGeeignetError``."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    try:
        pdf = pdfium.PdfDocument(daten)
    except pdfium.PdfiumError as exc:
        raise NichtGeeignetError("PDF nicht lesbar") from exc
    try:
        seiten = len(pdf)
        if seiten == 0 or seiten > MAX_SEITEN:
            raise NichtGeeignetError("zu viele Seiten")
        breite, hoehe = pdf[0].get_size()
        unbekannt: Counter[str] = Counter()
        zeilen: list[Zeile] = []
        bereiche: list[Bereich] = []
        for nr in range(seiten):
            seite = pdf[nr]
            w, h = seite.get_size()
            if abs(w - breite) > 2 or abs(h - hoehe) > 2:
                raise NichtGeeignetError("unterschiedliche Seitengrößen")
            zeilen += _zeilen_der_seite(raw, seite, nr, hoehe, unbekannt)
            bereiche += _bereiche_der_seite(raw, seite, nr, hoehe)
        if sum(len(z.text) for z in zeilen) < 20:
            raise NichtGeeignetError("kein Text")

        _fett_aus_breiten(zeilen)
        _unterstreichungen(zeilen, bereiche)
        seitenzahl = _kopf_und_fuss(zeilen, seiten, hoehe)
        # Zeilen nebeneinander auf derselben Grundlinie (Zellen einer Tabelle ohne Rahmen, die Word einzeln schreibt;
        # ein Kopf mit Datum rechts): eine Zeile mit Lücke. Beim Setzen wird die Lücke zur Spalte einer Tabelle oder
        # zum Tabulator.
        _nebeneinander_zusammenfassen(zeilen)
        kandidaten = [z for z in zeilen if z.rolle == "fluss"]
        links, rechts = _spalte(kandidaten, breite)
        gruppen = _gruppen(bereiche)
        _klassifizieren(zeilen, gruppen, links, rechts, breite, hoehe)
        # Zweiter Durchgang mit dem bereinigten Fluss
        fluss = [z for z in zeilen if z.rolle == "fluss"]
        if not fluss:
            raise NichtGeeignetError("kein Fließtext")
        links, rechts = _spalte(fluss, breite)
        im_fluss = _zusammenfassen([g for g in gruppen if g.rolle == "fluss"], fluss)
        tabellen = _tabellen_erkennen(fluss, links, rechts)
        # Tabellen und Kästen mit Rahmen werden echte Tabellen; was sich nicht so lesen lässt, bleibt ein Bild
        unterstreichungen = [b for b in bereiche if b.rolle == "unterstreichung"]
        rahmen: list[Rahmentabelle] = []
        bilder: list[Bereich] = []
        for grafik in im_fluss:
            tabelle = (
                _rahmentabelle(
                    raw,
                    pdf[grafik.seite],
                    hoehe,
                    grafik,
                    zeilen,
                    [u for u in unterstreichungen if u.seite == grafik.seite],
                )
                if grafik.art == "pfad"
                else None
            )
            if tabelle is not None:
                rahmen.append(tabelle)
            else:
                bilder.append(grafik)
        absaetze = _absaetze(fluss, links, rechts, bilder, tabellen, rahmen)
        _kanten_markieren(absaetze)
        # Zeichenbreiten auf Pixel gerundet (Word im Kompatibilitätsmodus): Breite je Zeile über den Zeichenabstand
        pixel = _pixelgerundet(fluss)
        for absatz in absaetze:
            if absatz.art == "grafik" and absatz.bereich is not None:
                absatz.bild = _grafik_rendern(pdf, absatz.bereich)

        # Grundschrift: häufigste Schrift und Größe im Fließtext
        zaehler: Counter[tuple[str, float]] = Counter()
        for zeile in fluss:
            for lauf in zeile.laeufe:
                zaehler[(lauf.schrift, round(lauf.groesse, 2))] += len(lauf.text)
        (basis_schrift, basis_groesse), _ = zaehler.most_common(1)[0]
        # Schrift des Originals, die den meisten Text setzt (PostScript-Name)
        quellen: Counter[str] = Counter()
        for zeile in fluss:
            for lauf in zeile.laeufe:
                quellen[lauf.quelle] += len(lauf.text.strip())
        basis_quelle = quellen.most_common(1)[0][0] if quellen else ""
        # Zeilenhöhe je Schrift und Größe aus mehrzeiligen Absätzen (für einzeilige Absätze)
        hoehen: dict[tuple[str, float], list[float]] = {}
        for absatz in absaetze:
            if absatz.art != "text":
                continue
            haupt = absatz.zeilen[0].haupt()
            for a, b in pairwise(absatz.zeilen):
                if a.seite == b.seite:
                    hoehen.setdefault((haupt.schrift, round(haupt.groesse, 1)), []).append(b.grund - a.grund)
        zeilenhoehen = {k: statistics.median(v) for k, v in hoehen.items()}

        teile: list[str] = []
        vorher: Absatz | None = None
        unten_grenze = _untere_grenze(absaetze, zeilenhoehen)
        # Oberkante des Satzspiegels (erste und Folgeseiten): Absätze, die im Original tiefer auf der Seite beginnen,
        # behalten den Unterschied
        oben_erste, oben_folge, _ = _satzspiegel(absaetze, zeilenhoehen, seiten, hoehe)
        for absatz in absaetze:
            teile += ['<div data-page-break="true"></div>'] * _seitenumbrueche(
                vorher, absatz, unten_grenze, zeilenhoehen
            )
            seite_neu = vorher is None or _letzte_seite(vorher) != _erste_seite(absatz)
            seitenanfang = (oben_erste if _erste_seite(absatz) == 0 else oben_folge) if seite_neu else None
            if absatz.art == "grafik":
                teile.append(_grafik_html(absatz, vorher, links, zeilenhoehen, seitenanfang))
            elif absatz.art == "tabelle":
                teile.append(
                    _tabelle_html(
                        absatz,
                        vorher,
                        links,
                        rechts,
                        basis_schrift,
                        basis_groesse,
                        zeilenhoehen,
                        pixel,
                        seitenanfang=seitenanfang,
                    )
                )
            elif absatz.art == "rahmen":
                teile.append(
                    _rahmen_html(absatz, vorher, links, basis_schrift, basis_groesse, zeilenhoehen, pixel, seitenanfang)
                )
            else:
                teile.append(
                    _absatz_html(
                        absatz,
                        vorher,
                        links,
                        rechts,
                        basis_schrift,
                        basis_groesse,
                        zeilenhoehen,
                        pixel,
                        seitenanfang=seitenanfang,
                    )
                )
            vorher = absatz

        # Satzspiegel: oben je erste und Folgeseiten, unten aus der tiefsten Zeile
        oben_erste, oben_folge, unten_max = _satzspiegel(absaetze, zeilenhoehen, seiten, hoehe)
        raender = {
            "oben": oben_erste / PT_JE_MM,
            "oben_folge": oben_folge / PT_JE_MM,
            **(
                {"oben_fortsetzung": fortsetzung / PT_JE_MM}
                if (fortsetzung := _fortsetzung_oben(absaetze, zeilenhoehen, oben_folge)) is not None
                else {}
            ),
            "unten": (hoehe - unten_max) / PT_JE_MM,
            "unten_folge": (hoehe - unten_max) / PT_JE_MM,
            "links": links / PT_JE_MM,
            "rechts": (breite - rechts) / PT_JE_MM,
        }
        if seitenzahl is not None:
            mitte = (links + rechts) / 2
            x_mitte = seitenzahl["mitte_mm"] * PT_JE_MM
            if abs(x_mitte - (breite / 2)) < 6 or abs(x_mitte - mitte) < 6:
                seitenzahl["ausrichtung"] = "mitte"
            elif abs(seitenzahl["rechts_mm"] * PT_JE_MM - rechts) < 6 or seitenzahl["x_mm"] * PT_JE_MM > breite / 2:
                seitenzahl["ausrichtung"] = "rechts"
            else:
                seitenzahl["ausrichtung"] = "links"

        # Hintergrund: Originalseiten ohne Fließtext und ohne Grafiken im Fluss
        weg_zeilen_je_seite: dict[int, list[Zeile]] = {}
        for zeile in zeilen:
            if zeile.rolle in ("fluss", "grafik", "seitenzahl", "tabelle"):
                weg_zeilen_je_seite.setdefault(zeile.seite, []).append(zeile)
        weg_bereiche_je_seite: dict[int, list[Bereich]] = {}
        for bereich in im_fluss:
            weg_bereiche_je_seite.setdefault(bereich.seite, []).append(bereich)
        for bereich in bereiche:
            if bereich.rolle == "unterstreichung":
                weg_bereiche_je_seite.setdefault(bereich.seite, []).append(
                    Bereich(
                        bereich.seite, bereich.x0, bereich.oben, bereich.x1, bereich.unten, "pfad", "unterstreichung"
                    )
                )
        hintergrund_pdf = _hintergrund(raw, pdf, daten, hoehe, weg_zeilen_je_seite, weg_bereiche_je_seite)
        if hintergrund_pdf is None:
            # Rückfall: PDFium entfernt die Objekte und baut den Inhalt neu auf (verliert manche Farbräume)
            hintergrund = pdfium.PdfDocument(daten)
            try:
                for nr in range(seiten):
                    _entfernen(
                        raw, hintergrund[nr], hoehe, weg_zeilen_je_seite.get(nr, []), weg_bereiche_je_seite.get(nr, [])
                    )
                puffer = io.BytesIO()
                hintergrund.save(puffer)
                hintergrund_pdf = puffer.getvalue()
            finally:
                hintergrund.close()

        hinweise = []
        if unbekannt:
            namen = ", ".join(sorted(unbekannt)[:3])
            hinweise.append(f"Nicht enthaltene Schriften ({namen}) wurden durch Arimo ersetzt.")
        return Ergebnis(
            html="\n".join(teile),
            hintergrund_pdf=hintergrund_pdf,
            raender={k: round(v, 3) for k, v in raender.items()},
            schrift=basis_schrift,
            groesse_pt=float(basis_groesse),
            seiten=seiten,
            hintergrund_seiten=list(range(seiten)),
            seitenzahl=seitenzahl,
            seitenbreite_mm=round(breite / PT_JE_MM, 2),
            seitenhoehe_mm=round(hoehe / PT_JE_MM, 2),
            hinweise=hinweise,
            # Unterschneidet das Original, dann mit den Paaren seiner Schrift. Ersetzt der Satz sie, unterschnitte der
            # Browser mit den Paaren der Ersatzschrift, und der Ausgleich der Breite (``_ersatz_ausgleichen``) stimmte
            # nicht mehr: Er enthält die Unterschneidung des Originals schon
            unterschneidung=not pixel and _mit_unterschneidung(fluss) and not _ersetzt(basis_quelle),
            einzelzeilen=_einzelzeilen(absaetze),
        )
    finally:
        pdf.close()


def _pixelgerundet(zeilen: list[Zeile]) -> bool:
    """
    Hat das Original die Zeichen auf ganze Bildschirmpixel (96 dpi, 0,75 pt) gesetzt? Word im Kompatibilitätsmodus
    rundet jede Zeichenbreite so; dann stehen fast alle Zeichen im Abstand eines Vielfachen von 0,75 pt.
    """
    schritte = treffer = 0
    for zeile in zeilen:
        for a, b in pairwise(zeile.zeichen):
            if not a[0].strip() or not b[0].strip():
                continue
            schritt = (b[1] - a[1]) / 0.75
            schritte += 1
            if abs(schritt - round(schritt)) < 0.04:
                treffer += 1
    return schritte > 100 and treffer / schritte > 0.8


def _einzelzeilen(absaetze: list[Absatz]) -> bool:
    """
    Steht im Original eine einzelne Zeile eines geteilten Absatzes allein am Ende oder Anfang einer Seite? Eine Zeile
    in anderer Schrift als die übrigen zählt nicht: Das ist eine Überschrift, die nur mit dem Absatz verbunden wurde
    (Koalitionsvertrag: „Konkrete Projekte“ in Cronos fett oben auf der Seite).
    """
    for absatz in absaetze:
        if absatz.art != "text" or len(absatz.zeilen) < 2:
            continue
        je_seite = Counter(z.seite for z in absatz.zeilen)
        if len(je_seite) < 2:
            continue
        for seite, anzahl in je_seite.items():
            if anzahl != 1:
                continue
            allein = next(z for z in absatz.zeilen if z.seite == seite)
            uebrige = {(z.haupt().quelle, z.haupt().fett) for z in absatz.zeilen if z is not allein}
            if uebrige == {(allein.haupt().quelle, allein.haupt().fett)}:
                return True
    return False


def _mit_unterschneidung(zeilen: list[Zeile]) -> bool:
    """
    Setzt das Original mit Unterschneidung? Ohne sie folgt jedes Zeichen eines Worts genau auf das Ende des vorigen;
    mit ihr rücken Paare wie „To“ oder „Ve“ zusammen. Ab einem kleinen Anteil verschobener Paare gilt das Dokument als
    unterschnitten. Word schreibt Lagen gerundet (bis etwa 0,17 pt neben dem Ende des vorigen Zeichens): Das ist keine
    Unterschneidung. Als solche gesetzt rückte „Münster, 25.11.2026“ im Antrag aus Word 1,1 pt nach rechts („r,“).
    """
    paare = verschoben = 0
    for zeile in zeilen:
        zeichen = zeile.zeichen
        for a, b in pairwise(zeichen):
            if not a[0].strip() or not b[0].strip():
                continue
            paare += 1
            if abs(b[1] - a[2]) > 0.18:
                verschoben += 1
    return paare > 50 and verschoben / paare > 0.002


def _erste_seite(absatz: Absatz) -> int:
    if absatz.art == "grafik" and absatz.bereich is not None:
        return absatz.bereich.seite
    if absatz.art == "tabelle" and absatz.tabelle is not None:
        return absatz.tabelle.seite
    if absatz.art == "rahmen" and absatz.rahmen is not None:
        return absatz.rahmen.seite
    return absatz.zeilen[0].seite


def _untere_grenze(absaetze: list[Absatz], zeilenhoehen: dict[tuple[str, float], float]) -> float:
    """Tiefste Unterkante des Fließtexts im Original (Näherung der unteren Satzspiegelkante)."""
    tiefste = 0.0
    for absatz in absaetze:
        if absatz.art == "text":
            tiefste = max(tiefste, _unterkante(absatz, zeilenhoehen))
        elif absatz.art == "grafik" and absatz.bereich is not None:
            tiefste = max(tiefste, absatz.bereich.unten)
        elif absatz.art == "rahmen" and absatz.rahmen is not None:
            tiefste = max(tiefste, absatz.rahmen.unten)
        elif absatz.art == "tabelle" and absatz.tabelle is not None:
            for zeile in (z for reihe in absatz.tabelle.reihen for zelle in reihe for z in zelle):
                haupt = zeile.haupt()
                hoehe = zeilenhoehen.get((haupt.schrift, round(haupt.groesse, 1)), haupt.groesse * 1.15)
                oben = zeile.grund - _grundlinie_im_kasten(hoehe, haupt.schrift, haupt.groesse)
                tiefste = max(tiefste, oben + hoehe)
    return tiefste


def _seitenumbrueche(
    vorher: Absatz | None, absatz: Absatz, unten_grenze: float, zeilenhoehen: dict[tuple[str, float], float]
) -> int:
    """
    Seitenumbrüche vor ``absatz``. Seiten ohne Fließtext (Titel- und Kapitelblätter, deren Bild und Text im Hintergrund
    stehen) bleiben eigene Seiten: je eine Seite vor dem ersten Absatz und zwischen zwei Absätzen ein Umbruch je
    übersprungener Seite. Ohne sie rückte der Text späterer Seiten auf diese Blätter, über ihren Hintergrund
    (Wahlprogramm: das Inhaltsverzeichnis von Seite 3 auf dem Titelblatt). Die Satz-Kette zählt den ersten Umbruch als
    erledigt, wenn der Fluss ohnehin eine neue Seite beginnt. Sonst ein Umbruch nur, wo das Original ihn erzwang.
    """
    erste = _erste_seite(absatz)
    if vorher is None:
        return erste
    sprung = erste - _letzte_seite(vorher)
    if sprung >= 2:
        return sprung
    return 1 if _erzwungener_umbruch(vorher, absatz, unten_grenze, zeilenhoehen) else 0


def _erzwungener_umbruch(
    vorher: Absatz, absatz: Absatz, unten_grenze: float, zeilenhoehen: dict[tuple[str, float], float]
) -> bool:
    """
    Beginnt ``absatz`` im Original auf einer neuen Seite, obwohl auf der vorigen noch Platz war? Dann kam der Umbruch
    nicht aus Platzmangel (manueller Seitenumbruch, „Absätze nicht trennen“, Tabellenzeile zusammenhalten); er wird
    als Seitenumbruch übernommen. Ein Umbruch aus Platzmangel ergibt sich im Satz von selbst.
    """
    if absatz.art == "text" and any(z.seite != absatz.zeilen[0].seite for z in absatz.zeilen):
        return False
    if _erste_seite(absatz) <= _letzte_seite(vorher):
        return False
    platz = unten_grenze - _unterkante(vorher, zeilenhoehen)
    if absatz.art == "text":
        haupt = absatz.zeilen[0].haupt()
        takt = zeilenhoehen.get((haupt.schrift, round(haupt.groesse, 1)), haupt.groesse * 1.2)
        teilbar = len(absatz.zeilen) >= 4
        bedarf = takt * 2 if teilbar else takt * len(absatz.zeilen)
    elif absatz.art == "grafik" and absatz.bereich is not None:
        bedarf = absatz.bereich.unten - absatz.bereich.oben
    elif absatz.art == "tabelle" and absatz.tabelle is not None:
        erste = absatz.tabelle.reihen[0]
        zeilen_der_reihe = max(len(zelle) for zelle in erste) or 1
        bedarf = zeilen_der_reihe * _erste_zeile(absatz.tabelle).groesse * 1.2
    elif absatz.art == "rahmen" and absatz.rahmen is not None:
        bedarf = absatz.rahmen.ys[1] - absatz.rahmen.ys[0]  # die erste Reihe
    else:
        return False
    # Schon wenn er bis auf 1 pt passen könnte: Die Satz-Kette setzt ihn sonst auf die vorige Seite (Word schob ihn
    # etwa mit „Absätze nicht trennen“ weiter); bricht sie dort ohnehin um, zählt der Umbruch als erledigt
    return platz > bedarf - 1


def _satzspiegel(
    absaetze: list[Absatz], zeilenhoehen: dict[tuple[str, float], float], seiten: int, hoehe: float
) -> tuple[float, float, float]:
    oben_je_seite: dict[int, float] = {}
    unten_max = 0.0
    for absatz in absaetze:
        if absatz.art == "grafik" and absatz.bereich is not None:
            b = absatz.bereich
            oben_je_seite.setdefault(b.seite, b.oben)
            unten_max = max(unten_max, b.unten)
            continue
        if absatz.art == "tabelle" and absatz.tabelle is not None:
            t = absatz.tabelle
            erste = _erste_zeile(t)
            haupt = erste.haupt()
            oben = erste.grund - _grundlinie_im_kasten(
                zeilenhoehen.get((haupt.schrift, round(haupt.groesse, 1)), haupt.groesse * 1.15),
                haupt.schrift,
                haupt.groesse,
            )
            if t.seite not in oben_je_seite or oben < oben_je_seite[t.seite]:
                oben_je_seite[t.seite] = oben
            unten_max = max(unten_max, t.unten)
            continue
        if absatz.art == "rahmen" and absatz.rahmen is not None:
            r = absatz.rahmen
            if r.seite not in oben_je_seite or r.oben < oben_je_seite[r.seite]:
                oben_je_seite[r.seite] = r.oben
            unten_max = max(unten_max, r.unten)
            continue
        for seite, oben, unten in _kaesten(absatz, zeilenhoehen):
            if seite not in oben_je_seite or oben < oben_je_seite[seite]:
                oben_je_seite[seite] = oben
            unten_max = max(unten_max, unten)
    oben_erste = oben_je_seite.get(0, 72.0)
    folge = [v for k, v in oben_je_seite.items() if k > 0]
    oben_folge = min(folge) if folge else oben_erste
    return oben_erste, oben_folge, unten_max + 0.2


def _fortsetzung_oben(
    absaetze: list[Absatz], zeilenhoehen: dict[tuple[str, float], float], oben_folge: float
) -> float | None:
    """
    Oberkante der Absätze, die auf einer Folgeseite weiterlaufen. Die Satz-Kette setzt ihre erste Zeile dort genau an
    den Satzspiegel; ein Absatz, der eine Seite beginnt, rückt dagegen mit Innenabstand an seine Stelle. Liegt sein
    Kasten höher als die Fortsetzungen (ein Kopf 1 pt darüber), stünden ohne eigene Oberkante alle fortgesetzten Seiten
    1 pt zu hoch (Wahlprogramm). ``None``, wenn es keine gibt oder sie mehr als 3 pt unter dem Satzspiegel liegt.
    """
    oben_je_seite: dict[int, float] = {}
    fortsetzung: dict[int, float] = {}
    for absatz in absaetze:
        if absatz.art != "text":
            continue
        for nr, (seite, oben, _) in enumerate(_kaesten(absatz, zeilenhoehen)):
            oben_je_seite[seite] = min(oben, oben_je_seite.get(seite, oben))
            if nr > 0 and seite > 0:
                fortsetzung.setdefault(seite, oben)
    werte = [v for k, v in fortsetzung.items() if oben_je_seite.get(k) == v]
    if not werte:
        return None
    oben = min(werte)
    return oben if oben_folge + 0.05 < oben <= oben_folge + 3 else None
