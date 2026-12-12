# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Art für Unterlagen ohne Vorgang: Anfragen, die ein Ratsinformationssystem nur als Tagesordnungspunkt liefert.

Manche Quellen führen Anfragen nicht als Vorlage (OParl ``Paper``), sondern nur als Tagesordnungspunkt ohne Beratung,
mit der Anfrage als Anlage und der Antwort als Beschlussdatei (Darmstadt seit 2020). Der Filter „Art“ der Suche kennt
nur Vorgänge; diese Anfragen fielen damit heraus. Der Suchindex gibt deshalb jeder Datei ohne Vorgang eine Art, die aus
dem Namen ihres Tagesordnungspunkts oder aus ihrem eigenen Namen folgt (``art_ohne_vorgang``), und der Filter ordnet
die Arten der Vorgänge derselben Klasse zu (``klasse_der_art``): „Große Anfragen“ einer Kommune umfasst dann auch die
Großen Anfragen, die nur als Tagesordnungspunkt vorliegen.

Erkannt werden nur Anfragen. Die Art ist abgeleitet und keine Angabe der Quelle; sie steht nur im Suchindex.
"""

from __future__ import annotations

import re
from typing import Final

#: Kein Buchstabe davor: „Anfrage“ am Wortanfang, auch nach Ziffer, Unterstrich oder Bindestrich („2026_06_Anfrage“)
_ANFANG: Final = r"(?<![a-zäöüß])"
#: Regeln in dieser Reihenfolge, erste passende gewinnt. Unterlagen: nur die Einzahl („Anfrage“), denn die Mehrzahl
#: steht meist im Namen des Sammelpunkts („Mitteilungen und Anfragen“), dessen Anlagen alles Mögliche sein können
_UNTERLAGE: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(_ANFANG + r"gro(?:ß|ss)en?\s+anfrage(?![a-zäöüß])", re.IGNORECASE), "Große Anfrage"),
    (re.compile(_ANFANG + r"kleinen?\s+anfrage(?![a-zäöüß])", re.IGNORECASE), "Kleine Anfrage"),
    (re.compile(_ANFANG + r"(?:b(?:ü|ue)rger|einwohner)(?:an)?frage(?![a-zäöüß])", re.IGNORECASE), "Einwohnerfrage"),
    (re.compile(_ANFANG + r"anfrage(?![a-zäöüß])", re.IGNORECASE), "Anfrage"),
)
#: Dieselben Klassen für die Art eines Vorgangs, hier auch in der Mehrzahl („Große Anfragen“) und nur am Anfang
_ART: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"^gro(?:ß|ss)en?\s+anfragen?(?![a-zäöüß])", re.IGNORECASE), "Große Anfrage"),
    (re.compile(r"^kleinen?\s+anfragen?(?![a-zäöüß])", re.IGNORECASE), "Kleine Anfrage"),
    (re.compile(r"^(?:b(?:ü|ue)rger|einwohner)(?:an)?fragen?(?![a-zäöüß])", re.IGNORECASE), "Einwohnerfrage"),
    (re.compile(r"^anfragen?(?![a-zäöüß])", re.IGNORECASE), "Anfrage"),
)


def art_ohne_vorgang(*namen: str | None) -> str:
    """Art einer Unterlage ohne Vorgang aus den Namen (Tagesordnungspunkt zuerst, dann Datei); leer, wenn keine passt.

    Je Name gilt die erste passende Regel; der erste Name mit einer Art entscheidet.
    """
    for name in namen:
        text = " ".join(str(name or "").split())
        if not text:
            continue
        for muster, art in _UNTERLAGE:
            if muster.search(text):
                return art
    return ""


def klasse_der_art(art: str | None) -> str:
    """Klasse einer Art (Originalwert oder zusammengefasste Bezeichnung) unter den Arten ohne Vorgang; sonst leer.

    „Große Anfragen“ → „Große Anfrage“, „Anfrage“ → „Anfrage“, „Magistratsvorlage“ → „“.
    """
    text = " ".join(str(art or "").split())
    for muster, klasse in _ART:
        if muster.search(text):
            return klasse
    return ""


def klassen(arten: list[str] | tuple[str, ...] | set[str]) -> set[str]:
    """Klassen der gewählten Arten; leer, wenn keine eine Anfrage ist."""
    return {klasse for art in arten if (klasse := klasse_der_art(art))}
