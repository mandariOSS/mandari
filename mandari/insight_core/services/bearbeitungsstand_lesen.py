# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bericht „Bearbeitungsstand der Ratsanträge“ lesen: je Antragsnummer Stand, Begründung und Zeitpunkt der Verwaltung.

Die Stadt Münster legt dem Rat halbjährlich eine Berichtsvorlage vor, die jeden offenen Antrag nennt. Sie ist
gleichförmig gegliedert; gelesen wird mit festen Regeln, ohne Sprachmodell:

* **Abschnitte** beginnen mit einer römischen Zahl am Zeilenanfang („III.)  Folgende Anträge wurden …“). Ihr
  einleitender Satz sagt, was für alle Einträge darunter gilt: nicht erledigt, damit erledigt (durch eine Vorlage) oder
  aus Sicht der Verwaltung erledigt. Ein Abschnitt ohne diese Aussage bleibt weg.
* **Einträge** beginnen mit einer Antragsnummer, die allein in ihrer Zeile steht. Nummern im Fließtext („A-R/0006/2021
  (SPD): …“) sind Verweise und zählen nicht.
* **Begründung** steht zwischen „Begründung zum Bearbeitungsstand:“ und „voraussichtlich abgearbeitet“, der
  **Zeitpunkt** danach.
* **Erledigt mit** nennt Vorlage, Gremium, Datum und Ergebnis in eigenen Zeilen.
* **Aus Sicht der Verwaltung erledigt:** Betreff und Begründung stehen ohne Trennung hintereinander. Die Begründung gibt
  es deshalb nur, wenn der bekannte Titel des Antrags davor steht (``begruendung_nach_titel``).

Was nicht sicher lesbar ist, bleibt leer: nie ein geschätzter Zeitpunkt, nie eine halbe Begründung. Seitenzahlen kommen
aus der Seitenmarke des Berichts („- 16 -“).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from itertools import pairwise
from typing import Final

__all__ = [
    "ERLEDIGT",
    "ERLEDIGT_VERWALTUNG",
    "OFFEN",
    "Eintrag",
    "begruendung_nach_titel",
    "ist_bericht",
    "lesen",
    "titel_passt",
]

#: Steht unter den nicht erledigten Anträgen
OFFEN: Final = "offen"
#: Abschließend bearbeitet, mit der genannten Vorlage oder Beratung
ERLEDIGT: Final = "erledigt"
#: Aus Sicht der Verwaltung erledigt, ohne eigene Vorlage
ERLEDIGT_VERWALTUNG: Final = "erledigt_verwaltung"

_TITEL: Final = re.compile(r"\bbearbeitungsstand der (?:rats)?antr[aä]ge\b", re.IGNORECASE)
_EINTRAG: Final = re.compile(r"^[ \t]*(A-?[A-ZÄÖÜ]{1,4}/\d{4}/\d{4})[ \t]*$", re.MULTILINE)
_ABSCHNITT: Final = re.compile(r"^[ \t]*[IVX]{1,5}\.\)?[ \t]+(?=Folgende\b)", re.MULTILINE)
#: Kopf jeder Seite ab der zweiten: „- 16 -“, darunter die Nummer der Vorlage
_SEITE: Final = re.compile(
    r"^[ \t]*-[ \t]*(\d{1,3})[ \t]*-[ \t]*\n(?:[ \t]*V/\d{4}/\d{4}(?:/\d+)?[ \t]*(?:\n|\Z))?", re.MULTILINE
)
_TABELLENKOPF: Final = re.compile(r"^[ \t]*Antragsnummer\b", re.MULTILINE)
_BEGRUENDUNG: Final = re.compile(r"^[ \t]*Begründung zum Bearbeitungsstand[ \t]*:?[ \t]*", re.MULTILINE)
_ZEITPUNKT: Final = re.compile(r"\bvoraussichtlich\s+abgearbeitet(?:\s+am)?\s*:[ \t]*", re.IGNORECASE)
_VORLAGE: Final = re.compile(r"(?:^|[ \t])(V/\d{4}/\d{4}(?:/\d+)?)[ \t]*$", re.MULTILINE)
_SITZUNG: Final = re.compile(
    r"^[ \t]*([A-ZÄÖÜ][A-Za-zÄÖÜäöüß\- ]{1,60}),[ \t]*(\d{2})\.(\d{2})\.(\d{4})[ \t]*$", re.MULTILINE
)
#: Was am Ende eines Eintrags schon zum nächsten Teil gehört: Abschnittszahl, Zwischenüberschrift, Unterschrift
_NACHSPANN: Final = re.compile(
    r"^[ \t]*(?:(?:[IVX]{1,5}\.\)?|Anregungen de[rs] .{3,160}?\ban\s+den\s+Rat|gez\..*)\s*)+\Z",
    re.MULTILINE | re.DOTALL,
)
#: Trennung am Zeilenende; „Ausschuss-\nund“ und „IT-\nService“ behalten ihren Bindestrich
_TRENNUNG: Final = re.compile(r"(?<=[a-zäöüß])-[ \t]*\n[ \t]*(?!(?:und|oder|bzw|sowie|als|noch|bis)\b)(?=[a-zäöüß])")
_BINDESTRICH: Final = re.compile(r"(?<=\w)-[ \t]*\n[ \t]*(?=[A-ZÄÖÜ0-9])")

#: Satzzeichen, mit denen der Titel im Bericht endet („… Südviertel!“), bevor die Begründung beginnt
_NACH_TITEL: Final = re.compile(r"^[\s!?.,;:–\-“”\"')]+")

#: Längerer Text ist kein Ergebnis mehr, sondern der nächste Tabelleninhalt
ERGEBNIS_ZEICHEN: Final = 160


@dataclass(frozen=True)
class Eintrag:
    """Was der Bericht zu einer Antragsnummer sagt; leere Felder nennt er nicht oder nicht sicher lesbar."""

    nummer: str
    stand: str
    seite: int
    begruendung: str = ""
    zeitpunkt: str = ""
    #: „Erledigt mit“: Vorlage, Gremium (Kürzel des Berichts), Sitzungstag und Ergebnis
    vorlage: str = ""
    gremium: str = ""
    sitzung: date | None = None
    ergebnis: str = ""
    #: Antragsteller und Betreff, wie sie im Bericht stehen; bei erledigten Einträgen samt allem, was darauf folgt
    betreff: str = ""


def ist_bericht(titel: str | None) -> bool:
    """Ist die Vorlage nach ihrem Titel ein Bericht zum Bearbeitungsstand der Ratsanträge?"""
    return bool(_TITEL.search(" ".join((titel or "").split())))


def fliesstext(text: str) -> str:
    """Zeilen des PDFs als Fließtext: Silbentrennung zusammengefügt, Leerraum verdichtet."""
    text = _TRENNUNG.sub("", text)
    return " ".join(_BINDESTRICH.sub("-", text).split())


def _stand(einleitung: str) -> str | None:
    """Stand der Einträge nach dem einleitenden Satz des Abschnitts; ``None``, wenn er keinen sagt."""
    satz = fliesstext(einleitung).lower()
    if "nicht erledigt" in satz or "noch bearbeitet" in satz:
        return OFFEN
    if "aus sicht der verwaltung" in satz and "erledigt" in satz:
        return ERLEDIGT_VERWALTUNG
    if "damit erledigt" in satz:
        return ERLEDIGT
    return None


def _erledigt_mit(block: str) -> Eintrag:
    """Vorlage und Beratung eines erledigten Eintrags; bei mehreren Beratungen keine davon (nicht eindeutig)."""
    vorlagen = list(dict.fromkeys(_VORLAGE.findall(block)))
    sitzungen = list(_SITZUNG.finditer(block))
    eintrag = Eintrag("", ERLEDIGT, 0, vorlage=vorlagen[0] if len(vorlagen) == 1 else "")
    if len(sitzungen) != 1:
        return eintrag
    treffer = sitzungen[0]
    try:
        tag = date(int(treffer[4]), int(treffer[3]), int(treffer[2]))
    except ValueError:
        return eintrag
    ergebnis = fliesstext(block[treffer.end() :])
    return replace(
        eintrag,
        gremium=" ".join(treffer[1].split()),
        sitzung=tag,
        ergebnis=ergebnis if len(ergebnis) <= ERGEBNIS_ZEICHEN else "",
    )


def _eintrag(nummer: str, stand: str, seite: int, block: str) -> Eintrag:
    if stand == ERLEDIGT:
        return replace(_erledigt_mit(block), nummer=nummer, seite=seite, betreff=fliesstext(block))
    beginn = _BEGRUENDUNG.search(block)
    if stand == ERLEDIGT_VERWALTUNG or beginn is None:
        return Eintrag(nummer, stand, seite, betreff=fliesstext(block))
    betreff, rest = fliesstext(block[: beginn.start()]), block[beginn.end() :]
    zeitpunkte = list(_ZEITPUNKT.finditer(rest))
    if not zeitpunkte:
        return Eintrag(nummer, stand, seite, betreff=betreff, begruendung=fliesstext(rest))
    letzter = zeitpunkte[-1]
    return Eintrag(
        nummer,
        stand,
        seite,
        betreff=betreff,
        begruendung=fliesstext(rest[: letzter.start()]),
        zeitpunkt=fliesstext(rest[letzter.end() :]),
    )


def lesen(text: str) -> list[Eintrag]:
    """Alle Einträge des Berichts in seiner Reihenfolge; leer, wenn er nicht wie erwartet gegliedert ist.

    Steht eine Nummer mehrfach darin, gilt sie nur, wenn alle Stellen denselben Stand nennen (dann die erste).
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
    # Seitenköpfe herausnehmen (sie stehen mitten in Begründungen) und die Seite je Stelle merken
    seiten: list[tuple[int, int]] = [(0, 1)]
    teile: list[str] = []
    ende = laenge = 0
    for marke in _SEITE.finditer(text):
        teile.append(text[ende : marke.start()])
        laenge += marke.start() - ende
        ende = marke.end()
        seiten.append((laenge, int(marke[1])))
    teile.append(text[ende:])
    text = "".join(teile)

    def seite(stelle: int) -> int:
        return next(nummer for beginn, nummer in reversed(seiten) if beginn <= stelle)

    gefunden: dict[str, Eintrag] = {}
    widerspruch: set[str] = set()
    abschnitte = [m.end() for m in _ABSCHNITT.finditer(text)]
    for von, bis in pairwise([*abschnitte, len(text)]):
        abschnitt = text[von:bis]
        kopf = _TABELLENKOPF.search(abschnitt)
        stand = _stand(abschnitt[: kopf.start()]) if kopf else None
        if stand is None:
            continue
        for stelle, naechste in pairwise([*_EINTRAG.finditer(abschnitt), None]):
            if stelle is None:  # nur für die Typen: ``None`` steht allein am Ende
                continue
            block = abschnitt[stelle.end() : naechste.start() if naechste else len(abschnitt)]
            folgekopf = _TABELLENKOPF.search(block)
            block = _NACHSPANN.sub("", block[: folgekopf.start()] if folgekopf else block)
            eintrag = _eintrag(stelle[1], stand, seite(von + stelle.start()), block)
            vorhanden = gefunden.setdefault(eintrag.nummer, eintrag)
            if vorhanden.stand != eintrag.stand:
                widerspruch.add(eintrag.nummer)
    return [eintrag for nummer, eintrag in gefunden.items() if nummer not in widerspruch]


def _zeichen(text: str) -> str:
    """Nur Buchstaben und Ziffern, klein: Der Bericht trennt Betreffe anders und setzt Striche anders als das RIS."""
    return "".join(z for z in unicodedata.normalize("NFC", text).lower() if z.isalnum())


def titel_passt(eintrag: Eintrag, titel: str | None) -> bool:
    """Meint der Eintrag wirklich diesen Antrag? Die meisten längeren Wörter des Titels müssen im Betreff stehen.

    Schützt vor einem Zahlendreher in der Nummer: Lieber fehlt ein Stand, als dass er am falschen Antrag hängt.
    """
    woerter = {_zeichen(wort) for wort in (titel or "").split()}
    woerter = {wort for wort in woerter if len(wort) >= 5}
    betreff = _zeichen(eintrag.betreff)
    return bool(woerter) and sum(wort in betreff for wort in woerter) * 10 >= len(woerter) * 6


def begruendung_nach_titel(betreff: str, titel: str | None) -> str:
    """Begründung aus „Antragsteller Betreff Begründung“: alles hinter dem Titel des Antrags, sonst leer."""
    betreff = unicodedata.normalize("NFC", betreff)
    gesucht = _zeichen(titel or "")
    stellen = [i for i, z in enumerate(betreff) if z.isalnum()]
    beginn = "".join(betreff[i].lower() for i in stellen).find(gesucht) if len(gesucht) >= 8 else -1
    if beginn < 0:
        return ""
    return _NACH_TITEL.sub("", betreff[stellen[beginn + len(gesucht) - 1] + 1 :]).strip()
