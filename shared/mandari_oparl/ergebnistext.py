# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis der Beschlussfassung, abgeleitet aus dem Ergebnistext eines Tagesordnungspunkts (Issue #538).

Fremde Ratsinformationssysteme liefern das Ergebnis nicht als ``mandari:vote``, sondern nur als Text in OParl
``AgendaItem.result``: „einstimmig beschlossen“, „zur Kenntnis genommen“, „17 Ja-Stimme(n), 0 Gegenstimme(n)“.
``abgeleitetes_ergebnis`` ordnet solche Texte einem Code aus ``RESULT_LABELS`` zu. Das Ergebnis ist abgeleitet und
keine Angabe der Quelle: Es steht in einer eigenen Spalte (``vote_result_derived``), gilt nur, wenn die Quelle kein
``mandari:vote`` nennt, und geht nie in die Ausgabe der Erweiterungen.

Die Zuordnung ist vorsichtig. Leer bleibt, was keine Entscheidung des Gremiums ist oder nicht eindeutig: eine
Empfehlung an ein anderes Gremium, eine Verweisung, eine Lesung, „ohne Votum“, „teilweise beschlossen“ und Texte, die
zwei Ergebnisse nennen. Stimmenzahlen ergeben angenommen bei mehr Ja- als Nein-Stimmen und abgelehnt bei
Stimmengleichheit oder mehr Nein-Stimmen; ohne abgegebene Stimme bleibt es leer.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

#: Spalten, die ``derived_agenda_item_columns`` liefert (eigene Liste, weil ältere Datenmigrationen
#: ``AGENDA_ITEM_COLUMNS`` verwenden und diese Spalte dort noch nicht kennen)
DERIVED_AGENDA_ITEM_COLUMNS: Final[tuple[str, ...]] = ("vote_result_derived",)

#: Nur der Anfang zählt: Manche Quellen hängen den ganzen Beschlusstext an, und der kann „abgelehnt“ enthalten
_ANFANG: Final = 160

#: Keine Entscheidung dieses Gremiums oder nicht eindeutig: dann bleibt das Ergebnis leer
_KEIN_ERGEBNIS: Final = re.compile(
    r"empf(?:ohlen|iehlt|ehlung)|verwiesen|überwiesen|verweis|eingebracht|lesung|nichtbefassung|teilweise|"
    r"getrennte abstimmung|nicht (?:beraten|behandelt|befasst|abgestimmt)|keine (?:beschlussfassung|abstimmung)|"
    r"ohne (?:votum|abstimmung)"
)
#: Verneinte Zustimmung („nicht beschlossen“) zählt als abgelehnt, nicht zusätzlich als beschlossen
_VERNEINT: Final = re.compile(r"nicht (?:beschlossen|zugestimmt|angenommen)")
#: Ergebnisse mit eigenem Wortlaut, in der Reihenfolge der Prüfung
_ERGEBNISSE: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("rejected", re.compile(r"abgelehnt|zurückgewiesen|mehrheitlich dagegen|keine mehrheit")),
    ("withdrawn", re.compile(r"zurückgezogen|abgesetzt|von der tagesordnung (?:ab)?gesetzt")),
    ("deferred", re.compile(r"vertag|zurückgestellt|(?:ge|ver)schoben")),
    ("noted", re.compile(r"kenntnis|entgegennahme")),
    (
        "approved",
        re.compile(
            r"beschlossen|angenommen|zugestimmt|genehmigt|beschluss (?:wird )?gefasst|folgender beschluss|"
            r"einstimmiger beschluss"
        ),
    ),
)
#: Angenommen nur über die Mehrheit, wenn kein anderes Ergebnis genannt ist („einstimmig, 0 Enthaltungen“)
_MEHRHEIT: Final = re.compile(r"einstimmig|mehrheitlich|mit (?:großer |breiter )?mehrheit|stimmenmehrheit")
#: Stimmenzahlen: „17 Ja-Stimme(n)“, „15 Stimmen dafür“, „Ja-Stimmen: 3“, „ja 19“
_JA: Final = (
    re.compile(r"(\d+)\s*ja-?\s*stimme"),
    re.compile(r"(\d+)\s*stimmen dafür"),
    re.compile(r"ja-?\s*stimmen?\s*:?\s*(\d+)"),
    re.compile(r"\bja\s*(\d+)"),
)
_NEIN: Final = (
    re.compile(r"(\d+)\s*(?:gegenstimme|nein-?\s*stimme)"),
    re.compile(r"(\d+)\s*(?:stimmen )?dagegen"),
    re.compile(r"nein-?\s*stimmen?\s*:?\s*(\d+)"),
    re.compile(r"\bnein\s*(\d+)"),
)


def _zahl(text: str, muster: tuple[re.Pattern[str], ...]) -> int | None:
    for regel in muster:
        treffer = regel.search(text)
        if treffer:
            return int(treffer.group(1))
    return None


def abgeleitetes_ergebnis(text: Any) -> str | None:
    """Code aus ``RESULT_LABELS`` für einen Ergebnistext oder ``None``, wenn er keine eindeutige Entscheidung nennt."""
    if not isinstance(text, str):
        return None
    norm = " ".join(text.lower().split())[:_ANFANG]
    if not norm or _KEIN_ERGEBNIS.search(norm):
        return None
    norm = _VERNEINT.sub("abgelehnt", norm)
    genannt = {code for code, regel in _ERGEBNISSE if regel.search(norm)}
    if len(genannt) > 1:
        return None
    if genannt:
        return genannt.pop()
    if _MEHRHEIT.search(norm):
        return "approved"
    ja, nein = _zahl(norm, _JA), _zahl(norm, _NEIN)
    if ja is None or nein is None or ja + nein == 0:
        return None
    return "approved" if ja > nein else "rejected"


def derived_agenda_item_columns(data: Mapping[str, Any]) -> dict[str, Any]:
    """Abgeleitete Spalten aus einem OParl-``AgendaItem`` (Schlüssel aus ``DERIVED_AGENDA_ITEM_COLUMNS``)."""
    return {"vote_result_derived": abgeleitetes_ergebnis(data.get("result"))}
