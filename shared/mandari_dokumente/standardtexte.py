"""
Standardtexte einer Kommune (Issue #1824): Zeilen, die in vielen Dokumenten derselben Kommune gleich stehen.

Vorlagen und Anträge einer Stadt folgen festen Formularen: „Beschlussvorschlag“, „Auskunft erteilt“, der Block
„Unmittelbare grundsätzliche Relevanz für Querschnittsthemen: Demographie, Gleichstellung, Inklusion, Klimaschutz,
Migration“, die Unterschrift des Oberbürgermeisters. Solche Zeilen sagen über den Inhalt nichts, machen aber jedes
Dokument zum Treffer für „Klimaschutz“ oder den Namen des Oberbürgermeisters. Sie werden je Kommune gelernt (Anteil
der Dokumente, in denen eine Zeile steht) und vor dem Suchindex und der KI-Recherche aus dem Text genommen.

Eine Zeile wird zum Vergleich vereinheitlicht (``normalisiere``): Kleinbuchstaben, jede Zahl als ``#``, Satzzeichen
weg. So gelten „Vorlagen-Nr.: V/0123/2026“ und „Vorlagen-Nr.: V/0456/2026“ als dieselbe Zeile. Zu kurze Zeilen
lernt ``lernen`` nicht, ebenso keine Zeilen, die eine Fraktion, Partei oder Gruppe nennen (``GESCHUETZT``): Wer
einen Antrag stellt, bleibt auffindbar, auch wenn die Zeile in vielen Anträgen steht.

Zwei Arten der Anwendung:

* ``entfernen``: Standardzeilen fallen weg (Suchindex, Vorschau).
* ``maskieren``: Standardzeilen werden zu Leerzeichen gleicher Länge. Positionen im Text bleiben gültig (Abschnitte
  der Vektorsuche mit ``anfang``/``ende``, Fundstellen der KI).

Ohne Django- und Datenbankbezug: Speichern und Laden der gelernten Zeilen bleibt beim Aufrufer (Anwendung:
``insight_search.standardtexte``, Ingestor: ``storage.database.standardzeilen``).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Final

#: Kürzer (nach dem Vereinheitlichen) lernt ``lernen`` keine Zeile: „Anlage 1“, „Seite 2“ sagen nichts über ein
#: Formular und gefährden nichts, aber unter dieser Länge sind auch inhaltliche Stichwörter („Radverkehr“) häufig.
MIN_ZEICHEN: Final = 8
#: Länger lernt ``lernen`` keine Zeile (Spalte ``zeile`` in der Datenbank); Absätze dieser Länge sind selten Formular.
MAX_ZEICHEN: Final = 300
#: Standard der Schwellen: Eine Zeile ist Standardtext, wenn sie in mindestens diesem Anteil der Dokumente steht …
MINDESTANTEIL: Final = 0.03
#: … und in mindestens so vielen Dokumenten (kleine Stichproben lernen sonst Zufälle).
MINDESTENS: Final = 30

#: Zeilen mit diesen Wörtern lernt ``lernen`` nie: Sie nennen, wer einen Antrag stellt oder unterschreibt.
GESCHUETZT: Final = re.compile(
    r"\b(?:fraktion\w*|partei\w*|gruppe\w*|ratsgruppe\w*|ratsmitglied\w*|einzelmandat\w*|buendnis|bündnis|"
    r"grüne\w*|gruene\w*|spd|cdu|csu|fdp|linke\w*|volt|afd|ödp|oedp|piraten\w*|freie wähler|uwg|bsw|tierschutz\w*)\b"
)

_ZAHL = re.compile(r"\d+")
_KEIN_WORT = re.compile(r"[^\w#]+")
_ZEILE = re.compile(r"[^\n]*\n|[^\n]+$")


def normalisiere(zeile: str) -> str:
    """Vergleichsform einer Zeile: Kleinbuchstaben, Zahlen als ``#``, ohne Satzzeichen, einfache Leerzeichen."""
    text = unicodedata.normalize("NFKC", zeile).lower()
    text = _ZAHL.sub("#", text)
    text = _KEIN_WORT.sub(" ", text).replace("_", " ")
    return " ".join(text.split())


def lernbar(normalisiert: str) -> bool:
    """Darf die (vereinheitlichte) Zeile als Standardtext gelernt werden?"""
    if not MIN_ZEICHEN <= len(normalisiert) <= MAX_ZEICHEN:
        return False
    if not any(zeichen.isalpha() for zeichen in normalisiert):
        return False  # nur Zahlen und Zeichen („# # #“): Tabellenreste, kein Formulartext
    return GESCHUETZT.search(normalisiert) is None


@dataclass(frozen=True)
class Gelernt:
    """Eine gelernte Standardzeile: Vergleichsform, Zahl der Dokumente und ihr Anteil an der Stichprobe."""

    zeile: str
    dokumente: int
    anteil: float


def zeilen_eines_dokuments(text: str | None) -> set[str]:
    """Die lernbaren Zeilen eines Dokuments, jede einmal (Dokumenthäufigkeit)."""
    gefunden: set[str] = set()
    for zeile in (text or "").splitlines():
        normalisiert = normalisiere(zeile)
        if lernbar(normalisiert):
            gefunden.add(normalisiert)
    return gefunden


def lernen(
    texte: Iterable[str | None], mindestanteil: float = MINDESTANTEIL, mindestens: int = MINDESTENS
) -> tuple[list[Gelernt], int]:
    """
    Standardzeilen aus den Texten der Dokumente einer Kommune: Zeilen, die in mindestens ``mindestanteil`` der
    Dokumente und in mindestens ``mindestens`` Dokumenten stehen. Rückgabe: die Zeilen (häufigste zuerst) und die
    Zahl der Dokumente mit Text.
    """
    haeufigkeit: Counter[str] = Counter()
    dokumente = 0
    for text in texte:
        zeilen = zeilen_eines_dokuments(text)
        if not zeilen:
            continue
        dokumente += 1
        haeufigkeit.update(zeilen)
    if not dokumente:
        return [], 0
    grenze = max(mindestens, mindestanteil * dokumente)
    gelernt = [
        Gelernt(zeile=zeile, dokumente=anzahl, anteil=anzahl / dokumente)
        for zeile, anzahl in haeufigkeit.most_common()
        if anzahl >= grenze
    ]
    return gelernt, dokumente


def entfernen(text: str, standard: Collection[str]) -> str:
    """Text ohne die Standardzeilen; die übrigen Zeilen unverändert. Ohne Standardzeilen der Text selbst."""
    if not standard or not text:
        return text
    return "".join(zeile for zeile in _ZEILE.findall(text) if normalisiere(zeile) not in standard)


def maskieren(text: str, standard: Collection[str]) -> str:
    """Text mit Leerzeichen statt der Standardzeilen, gleich lang: Positionen bleiben gültig."""
    if not standard or not text:
        return text
    teile = []
    for zeile in _ZEILE.findall(text):
        if normalisiere(zeile) in standard:
            ende = "\n" if zeile.endswith("\n") else ""
            teile.append(" " * (len(zeile) - len(ende)) + ende)
        else:
            teile.append(zeile)
    return "".join(teile)
