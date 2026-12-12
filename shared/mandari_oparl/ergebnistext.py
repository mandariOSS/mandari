# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis der Beschlussfassung, abgeleitet aus dem Ergebnistext eines Tagesordnungspunkts (Issue #538).

Fremde Ratsinformationssysteme liefern das Ergebnis nicht als ``mandari:vote``, sondern nur als Text in OParl
``AgendaItem.result``: „einstimmig beschlossen“, „zur Kenntnis genommen“, „17 Ja-Stimme(n), 0 Gegenstimme(n)“.
``abgeleitetes_ergebnis`` ordnet solche Texte einem Code aus ``RESULT_LABELS`` zu. Das Ergebnis ist abgeleitet und
keine Angabe der Quelle: Es steht in einer eigenen Spalte (``vote_result_derived``), gilt nur, wenn die Quelle kein
Ergebnis nennt (``vote_result`` leer: kein ``mandari:vote`` oder dort das Ergebnis „unbekannt“), und geht nie in die
Ausgabe der Erweiterungen.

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

#: Keine Entscheidung dieses Gremiums oder nicht eindeutig: dann bleibt das Ergebnis leer. Verneint sind nur
#: Zustimmungen eindeutig (``_VERNEINT``); „nicht abgelehnt“ oder „nicht zurückgezogen“ sagen nicht, was geschah.
_KEIN_ERGEBNIS: Final = re.compile(
    r"empf(?:ohlen|iehlt|ehlung)|verwiesen|überwiesen|verweis|eingebracht|lesung|nichtbefassung|teilweise|"
    r"getrennte abstimmung|nicht (?:beraten|behandelt|befasst|abgestimmt)|keine (?:beschlussfassung|abstimmung)|"
    r"ohne (?:votum|abstimmung)|"
    r"nicht (?:abgelehnt|zurückgewiesen|zurückgezogen|abgesetzt|vertagt|zurückgestellt|verschoben|geschoben)"
)
#: Verneinte Zustimmung („nicht beschlossen“) zählt als abgelehnt, nicht zusätzlich als beschlossen
_VERNEINT: Final = re.compile(r"nicht (?:beschlossen|zugestimmt|angenommen|genehmigt)")
#: Ergebnisse mit eigenem Wortlaut, in der Reihenfolge der Prüfung
_ERGEBNISSE: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("rejected", re.compile(r"abgelehnt|zurückgewiesen|(?:einstimmig|mehrheitlich) dagegen|keine mehrheit")),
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
#: Angenommen nur über die Mehrheit, wenn kein anderes Ergebnis genannt ist („einstimmig, 0 Enthaltungen“) und keine
#: Gegenrichtung („einstimmig dagegen“ steht unter abgelehnt, „mit Mehrheit gegen …“ bleibt offen)
_MEHRHEIT: Final = re.compile(r"einstimmig|mehrheitlich|mit (?:großer |breiter )?mehrheit|stimmenmehrheit")
_GEGEN: Final = re.compile(r"\b(?:da)?gegen\b")
#: Stimmenzahlen in zwei Schreibweisen. Welche gilt, entscheidet, was zuerst steht: eine Zahl („17 Ja-Stimme(n), 2
#: Gegenstimme(n)“, „15 Stimmen dafür, 2 dagegen“) oder eine Bezeichnung („Ja-Stimmen: 17 Nein-Stimmen: 2“, „ja 19“).
#: Gemischt gelesen hielte „Ja-Stimmen: 17 Nein-Stimmen: 2“ die 17 für die Zahl der Nein-Stimmen.
_ZAHL_ZUERST: Final = {
    "ja": (re.compile(r"(\d+)\s*ja-?\s*stimme"), re.compile(r"(\d+)\s*stimmen dafür")),
    "nein": (re.compile(r"(\d+)\s*(?:gegenstimme|nein-?\s*stimme)"), re.compile(r"(\d+)\s*(?:stimmen )?dagegen")),
}
_BEZEICHNUNG_ZUERST: Final = {
    "ja": (re.compile(r"ja-?\s*stimmen?\s*:?\s*(\d+)"), re.compile(r"\bja\s*:?\s*(\d+)")),
    "nein": (re.compile(r"(?:nein-?\s*stimmen?|gegenstimmen?)\s*:?\s*(\d+)"), re.compile(r"\bnein\s*:?\s*(\d+)")),
}
_BEZEICHNUNG: Final = re.compile(r"\bja\b|ja-?\s*stimme|\bnein\b|nein-?\s*stimme|gegenstimme|dafür|dagegen")
_ZIFFER: Final = re.compile(r"\d")
#: Je Seite eine Bezeichnung; zwei („…; 1 Ja-Stimmen, 11 Nein-Stimmen“) heißen zwei Abstimmungen, gleich in welcher Form
_JA_WORT: Final = re.compile(r"ja-?\s*stimme|\bja\b|dafür")
_NEIN_WORT: Final = re.compile(r"nein-?\s*stimme|gegenstimme|\bnein\b|dagegen")


def _stimmen(text: str) -> tuple[int | None, int | None]:
    """
    Ja- und Nein-Stimmen in der Schreibweise, mit der der Text beginnt (``None``, wenn eine Zahl fehlt).

    Nennt der Text mehrere Abstimmungen („Ja-Stimmen: 10 Nein-Stimmen: 2; Ja-Stimmen: 1 Nein-Stimmen: 11“), ist er
    nicht eindeutig: beide Zahlen ``None``.
    """
    ziffer, bezeichnung = _ZIFFER.search(text), _BEZEICHNUNG.search(text)
    if ziffer is None or bezeichnung is None:
        return None, None
    muster = _ZAHL_ZUERST if ziffer.start() < bezeichnung.start() else _BEZEICHNUNG_ZUERST
    if _mehrere_abstimmungen(text):
        return None, None
    ja, nein = _zahlen(text, muster["ja"]), _zahlen(text, muster["nein"])
    if len(ja) > 1 or len(nein) > 1:
        return None, None
    return (ja[0] if ja else None), (nein[0] if nein else None)


def _mehrere_abstimmungen(text: str) -> bool:
    """Steht „Ja“ oder „Nein“ mehr als einmal da, nennt der Text mehrere Abstimmungen; das geht jedem Ergebnis vor."""
    return len(_JA_WORT.findall(text)) > 1 or len(_NEIN_WORT.findall(text)) > 1


def _zahlen(text: str, muster: tuple[re.Pattern[str], ...]) -> list[int]:
    """Alle Zahlen einer Seite über alle Regeln, nach Stelle im Text (jede Zahl einmal, auch bei gemischter Form)."""
    je_stelle = {treffer.start(1): int(treffer.group(1)) for regel in muster for treffer in regel.finditer(text)}
    return [je_stelle[stelle] for stelle in sorted(je_stelle)]


def abgeleitetes_ergebnis(text: Any) -> str | None:
    """Code aus ``RESULT_LABELS`` für einen Ergebnistext oder ``None``, wenn er keine eindeutige Entscheidung nennt."""
    if not isinstance(text, str):
        return None
    norm = " ".join(text.lower().split())[:_ANFANG]
    if not norm or _KEIN_ERGEBNIS.search(norm) or _mehrere_abstimmungen(norm):
        return None
    norm = _VERNEINT.sub("abgelehnt", norm)
    genannt = {code for code, regel in _ERGEBNISSE if regel.search(norm)}
    if len(genannt) > 1:
        return None
    if genannt:
        return genannt.pop()
    if _MEHRHEIT.search(norm) and not _GEGEN.search(norm):
        return "approved"
    ja, nein = _stimmen(norm)
    if ja is None or nein is None or ja + nein == 0:
        return None
    return "approved" if ja > nein else "rejected"


def derived_agenda_item_columns(data: Mapping[str, Any]) -> dict[str, Any]:
    """Abgeleitete Spalten aus einem OParl-``AgendaItem`` (Schlüssel aus ``DERIVED_AGENDA_ITEM_COLUMNS``)."""
    return {"vote_result_derived": abgeleitetes_ergebnis(data.get("result"))}
