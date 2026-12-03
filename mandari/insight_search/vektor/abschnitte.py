# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Texte in Abschnitte für die Vektorsuche teilen (Issue #1694), ohne Django.

Ein Einbettungsmodell fasst einen Text in einem Vektor zusammen; je länger der Text, desto mehr verschwimmt
er. Dateien (Text der Texterkennung) werden deshalb in Abschnitte von rund ``ZIEL`` Zeichen geteilt
(etwa 300 bis 400 Token für deutsche Texte), an Absätzen und Satzenden, mit etwas Überlappung, damit ein
Gedanke an der Grenze in beiden Abschnitten steht.

Ein Abschnitt merkt sich nur seine **Lage im Quelltext** (``anfang``, ``ende``), nicht den Text: Der Text steht
schon in der Datenbank (``OParlFile.text_content``), eine zweite Kopie kostete bei rund 4 GB Text ebenso viel
Platz. ``text`` ist der bereinigte Ausschnitt (Trennstriche am Zeilenende verbunden, Leerraum zusammengefasst).

``einbettungstext`` stellt jedem Abschnitt eine Kopfzeile voran (Art, Aktenzeichen, Titel): Ein Abschnitt aus
der Mitte einer Begründung nennt sein Thema oft nicht, der Kopf schon. ``pruefsumme`` erkennt unveränderte
Abschnitte, damit sie nicht neu eingebettet werden.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Final

#: Zielgröße, Höchstgröße und Überlappung eines Abschnitts in Zeichen
ZIEL: Final = 1200
HOECHSTENS: Final = 1600
UEBERLAPPUNG: Final = 200
#: Höchstens so viele Abschnitte je Text, ``0`` = alle. Der Text der Texterkennung gehört vollständig in die
#: Vektorsuche (Sven, 02.12.2026); seine Länge begrenzt schon die Texterkennung.
MAX_ABSCHNITTE: Final = 0
#: Kürzere Abschnitte (Seitenzahlen, Kopfzeilen) entfallen
MINDESTENS: Final = 40

#: Grenzen: Absatz (Leerzeile) oder Satzende vor einem Großbuchstaben, einer Ziffer oder einem Anführungszeichen
_ABSATZ: Final = re.compile(r"\n[ \t\f\r]*\n\s*")
_SATZ: Final = re.compile(r"(?<=[.!?:;])\s+(?=[A-ZÄÖÜ0-9„\"(\-•])")
_TRENNUNG: Final = re.compile(r"(?<=[a-zäöüß])-[ \t]*\r?\n[ \t]*(?=[a-zäöüß])")
_LEERRAUM: Final = re.compile(r"\s+")
#: Steuerzeichen und Ersatzzeichen aus der Texterkennung (wie ``search_presentation.clean_snippet``)
_STEUERZEICHEN: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")


@dataclass(frozen=True)
class Abschnitt:
    """Ein Abschnitt: Nummer im Text, Lage im Quelltext (Zeichen) und bereinigter Text."""

    nummer: int
    anfang: int
    ende: int
    text: str


def bereinige(text: str) -> str:
    """Trennstriche am Zeilenende verbinden, Steuerzeichen und Leerraum (auch Zeilenwechsel) zu einem Leerzeichen."""
    return _LEERRAUM.sub(" ", _STEUERZEICHEN.sub(" ", _TRENNUNG.sub("", text))).strip()


def _einheiten(text: str, hoechstens: int) -> list[tuple[int, int]]:
    """Absätze und Sätze als Lage im Text; längere als ``hoechstens`` an Leerraum geteilt."""
    grenzen = {0, len(text)}
    for treffer in _ABSATZ.finditer(text):
        grenzen.add(treffer.end())
    for treffer in _SATZ.finditer(text):
        grenzen.add(treffer.end())
    punkte = sorted(grenzen)
    einheiten: list[tuple[int, int]] = []
    for anfang, ende in zip(punkte, punkte[1:], strict=False):
        while anfang < ende and text[anfang].isspace():
            anfang += 1
        while ende > anfang and text[ende - 1].isspace():
            ende -= 1
        while ende - anfang > hoechstens:
            schnitt = text.rfind(" ", anfang + hoechstens // 2, anfang + hoechstens)
            if schnitt <= anfang:
                schnitt = anfang + hoechstens
            einheiten.append((anfang, schnitt))
            anfang = schnitt
            while anfang < ende and text[anfang].isspace():
                anfang += 1
        if ende > anfang:
            einheiten.append((anfang, ende))
    return einheiten


def zerlege(
    text: str | None,
    *,
    ziel: int = ZIEL,
    hoechstens: int = HOECHSTENS,
    ueberlappung: int = UEBERLAPPUNG,
    max_abschnitte: int = MAX_ABSCHNITTE,
) -> list[Abschnitt]:
    """
    Teilt ``text`` in Abschnitte von etwa ``ziel`` (höchstens ``hoechstens``) Zeichen.

    Absätze und Sätze bleiben ganz, solange sie passen; ein Abschnitt beginnt mit den letzten Einheiten des
    vorigen, soweit sie zusammen höchstens ``ueberlappung`` Zeichen lang sind. Höchstens ``max_abschnitte``
    Abschnitte (``0`` = ohne Grenze), kürzere als ``MINDESTENS`` Zeichen entfallen.
    """
    if not text:
        return []
    einheiten = _einheiten(text, hoechstens)
    abschnitte: list[Abschnitt] = []
    start = 0
    while start < len(einheiten):
        ende = start + 1
        while ende < len(einheiten) and einheiten[ende][1] - einheiten[start][0] <= ziel:
            ende += 1
        # Eine weitere Einheit, wenn der Abschnitt sonst deutlich unter dem Ziel bliebe und sie noch passt
        if (
            ende < len(einheiten)
            and einheiten[ende - 1][1] - einheiten[start][0] < ziel // 2
            and einheiten[ende][1] - einheiten[start][0] <= hoechstens
        ):
            ende += 1
        anfang_zeichen, ende_zeichen = einheiten[start][0], einheiten[ende - 1][1]
        bereinigt = bereinige(text[anfang_zeichen:ende_zeichen])
        if len(bereinigt) >= MINDESTENS:
            abschnitte.append(Abschnitt(len(abschnitte), anfang_zeichen, ende_zeichen, bereinigt))
            if max_abschnitte and len(abschnitte) >= max_abschnitte:
                break
        if ende >= len(einheiten):
            break
        # Überlappung: zurück um die letzten Einheiten, aber immer mindestens eine Einheit vorwärts
        naechster = ende
        while naechster - 1 > start and einheiten[ende - 1][1] - einheiten[naechster - 1][0] <= ueberlappung:
            naechster -= 1
        start = max(naechster, start + 1)
    return abschnitte


def einbettungstext(kopf: str, text: str) -> str:
    """Text, den das Modell einbettet: Kopfzeile (Art, Aktenzeichen, Titel) und Abschnitt."""
    kopf = bereinige(kopf)
    return f"{kopf}\n\n{text}" if kopf else text


def pruefsumme(modell: str, text: str) -> bytes:
    """Prüfsumme aus Modell und eingebettetem Text (16 Byte): gleich, wenn sich nichts geändert hat."""
    return hashlib.sha256(f"{modell}\x00{text}".encode()).digest()[:16]
