# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Pseudonyme vor der Weitergabe an einen KI-Dienst (Issue #2076, Grundschutz++ ASST.3.7).

Texte aus Work enthalten Namen und Kontaktdaten, die der KI-Dienst für seine Aufgabe nicht braucht. ``verbergen`` setzt
dafür Platzhalter ein (``[Name 1]``, ``[Telefon 1]``), ``einsetzen`` macht das in der Antwort rückgängig. Die
Zuordnung steht nur im Arbeitsspeicher dieses einen Aufrufs: Sie wird nicht gespeichert und nie mitgeschickt.

Erkannt werden

- E-Mail-Adressen, Telefonnummern, IBAN, Kartennummern und vollständige Anschriften (Straße, Hausnummer, Postleitzahl
  und Ort). Eine Straße allein bleibt stehen, sie ist in kommunalen Texten meist der Gegenstand.
- Namen nach einer Anrede („Frau Dr. Anna Beispiel“), nach „mein Name ist“ und „gez.“, unter einer Grußformel sowie die
  übergebenen ``namen``, etwa die Mitglieder einer Organisation. Ist ein Name einmal erkannt, verschwindet er überall im
  Text, auch ohne Anrede.

Jedes Wort eines Namens bekommt seinen eigenen Platzhalter. „Anna Beispiel“ und „Frau Beispiel“ bleiben so für das
Modell dieselbe Person, und die Antwort bekommt genau die ursprüngliche Schreibweise zurück.

Nicht erkannt werden Namen ohne einen dieser Hinweise. Das ist eine Verringerung, keine Garantie; die Oberfläche
verspricht deshalb keine anonyme Verarbeitung.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

HINWEIS: Final = (
    "Angaben in eckigen Klammern wie [Name 1] oder [Telefon 1] sind Platzhalter für vertrauliche Angaben. "
    "Übernimm sie Zeichen für Zeichen, erfinde keine neuen und erkläre sie nicht."
)

#: Großbuchstaben lateinischer Schriften, auch „Ş“ oder „Ł“ (``re`` kennt keine Klasse dafür)
_GROSS: Final = "".join(zeichen for zeichen in map(chr, range(0x41, 0x250)) if zeichen.isupper())
_WORT: Final = rf"[{_GROSS}][\w'’-]+"
#: Amts- und Funktionsbezeichnungen zwischen Anrede und Name sind kein Teil des Namens
_TITEL: Final = (
    r"(?:Dr\.|Prof\.|Dipl\.-\w+\.?|"
    r"\w*(?:meister|direktor|präsident|minister|dezernent|vorsteher|referent|sprecher|rat|rät|vorsitzend|kämmer)"
    r"(?:in|er|erin|e|en|n|s)?)"
)
_NAME: Final = rf"({_WORT}(?:[ \t]+(?:von|van|de|zu|der)){{0,2}}(?:[ \t]+{_WORT}){{0,2}})"

#: Namen, die an ihrer Umgebung zu erkennen sind; ``i:`` nur für die Einleitung, der Name selbst beginnt groß
_AN_ANREDE: Final = re.compile(rf"\b(?:Herrn?|Frau|Eheleute|Familie)[ \t]+(?:(?i:{_TITEL})[ \t]+){{0,3}}{_NAME}")
_AM_ABSENDER: Final = (
    re.compile(
        rf"\b(?i:(?:mein name ist|ich hei(?:ß|ss)e|gez\.|gezeichnet:?))[ \t]+(?:(?i:{_TITEL})[ \t]+){{0,3}}{_NAME}"
    ),
    re.compile(
        r"(?i:gr(?:ü|ue)(?:ß|ss)en?|hochachtungsvoll|\bmfg\b|\bvg\b|\blg\b)[^\n]{0,30}\n\s{0,10}"
        rf"(?:(?i:{_TITEL})[ \t]+){{0,3}}{_NAME}[ \t]*(?=\n|$)"
    ),
)
#: Wörter, die nach einer Anrede stehen können, ohne ein Name zu sein
_KEIN_NAME: Final = frozenset({"Und", "Oder", "Kollegin", "Kollegen", "Kollege", "Damen", "Herren", "Herr", "Frau"})

_FESTE: Final = (
    ("E-Mail", re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b")),
    ("Karte", re.compile(r"(?<![\d-])\d{4}(?:[ -]?\d{4}){3}(?![\d-])")),
    (
        "Anschrift",
        re.compile(
            rf"\b{_WORT}(?:[ \t]+{_WORT}){{0,3}}[ \t]+\d{{1,4}}[ \t]?[a-z]?[ \t]*[,\n][ \t]*\d{{5}}[ \t]+{_WORT}"
        ),
    ),
    ("Telefon", re.compile(r"(?<![\w.,/-])(?:\+\d{2}|0)[\d ()/-]{7,20}\d(?![\d/-])")),
)
#: Weniger Ziffern hat keine deutsche Rufnummer mit Vorwahl; kürzere Folgen sind meist Vorlagennummern
_TELEFON_ZIFFERN: Final = 9

_PLATZHALTER: Final = re.compile(r"\[\s*(E-Mail|IBAN|Karte|Anschrift|Telefon|Name)\s+(\d{1,4})\s*\]", re.IGNORECASE)


class Pseudonyme:
    """
    Platzhalter eines Aufrufs. ``namen``: bekannte volle Namen; ``anreden=False`` lässt Namen nach einer Anrede stehen
    (für Texte, in denen sie Gegenstand der Frage sind) und verbirgt nur den Absender.
    """

    def __init__(self, namen: Iterable[str] = (), *, anreden: bool = True) -> None:
        self._bekannt = tuple(name for name in (" ".join(str(roh).split()) for roh in namen) if " " in name)
        self._anreden = anreden
        self._je_wert: dict[tuple[str, str], str] = {}
        self._je_platzhalter: dict[str, str] = {}
        self._belegt: set[str] = set()

    def __bool__(self) -> bool:
        """Ob etwas verborgen wurde."""
        return bool(self._je_platzhalter)

    def _platzhalter(self, art: str, wert: str) -> str:
        vorhanden = self._je_wert.get((art, wert))
        if vorhanden:
            return vorhanden
        nummer = 1 + sum(1 for a, _wert in self._je_wert if a == art)
        # Steht „[Name 1]“ schon im Text, bekäme die Antwort dort sonst einen fremden Namen
        while f"{art} {nummer}".lower() in self._belegt:
            nummer += 1
        self._belegt.add(f"{art} {nummer}".lower())
        platzhalter = f"[{art} {nummer}]"
        self._je_wert[(art, wert)] = platzhalter
        self._je_platzhalter[platzhalter.lower()] = wert
        return platzhalter

    def _namen_in(self, texte: list[str]) -> list[str]:
        muster = [*_AM_ABSENDER, *([_AN_ANREDE] if self._anreden else [])]
        gefunden = [treffer.group(1) for text in texte for m in muster for treffer in m.finditer(text)]
        gefunden += [name for name in self._bekannt if any(name in text for text in texte)]
        woerter = (wort for name in gefunden for wort in name.split())
        return [w for w in dict.fromkeys(woerter) if len(w) > 2 and w[0].isupper() and w not in _KEIN_NAME]

    def verbergen(self, texte: Iterable[str]) -> list[str]:
        """Die Texte mit Platzhaltern; gleiche Angaben bekommen in allen denselben."""
        ergebnis = [str(text) for text in texte]
        for text in ergebnis:
            self._belegt.update(f"{art} {int(nummer)}".lower() for art, nummer in _PLATZHALTER.findall(text))
        namen = self._namen_in(ergebnis)
        for art, muster in _FESTE:

            def ersetzen(treffer: re.Match[str], art: str = art) -> str:
                wert = treffer.group(0)
                if art == "Telefon" and sum(z.isdigit() for z in wert) < _TELEFON_ZIFFERN:
                    return wert
                return self._platzhalter(art, wert)

            ergebnis = [muster.sub(ersetzen, text) for text in ergebnis]
        if namen:
            # Längere zuerst; das Genitiv-s bleibt außerhalb des Platzhalters („Beispiels“ → „[Name 1]s“)
            alle = "|".join(re.escape(wort) for wort in sorted(namen, key=len, reverse=True))
            suche = re.compile(rf"(?<![\w-])({alle})(?=s?(?![\w]))")
            ergebnis = [suche.sub(lambda t: self._platzhalter("Name", t.group(1)), text) for text in ergebnis]
        return ergebnis

    def einsetzen(self, text: str) -> str:
        """Platzhalter in der Antwort durch die ursprünglichen Angaben ersetzen; unbekannte bleiben stehen."""

        def zurueck(treffer: re.Match[str]) -> str:
            return self._je_platzhalter.get(f"[{treffer.group(1)} {int(treffer.group(2))}]".lower(), treffer.group(0))

        return _PLATZHALTER.sub(zurueck, text) if self else text
