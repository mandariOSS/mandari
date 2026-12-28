# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fragen in der Suche (Issue #2022): „Wann wird der Radweg an der Hammer Straße gebaut?“ sucht nach „Radweg Hammer Straße“.

Die Wortsuche verlangt jedes Wort der Eingabe. In einer Frage stehen aber Wörter, die in keiner Vorlage zum Thema
vorkommen müssen („wann“, „gebaut“, „teurer“); mit ihnen blieben nur lange Dokumente übrig, die zufällig alles
enthalten. Eine feste Wortliste, kein Sprachmodell und kein externer Dienst:

* **Fragewörter, Hilfsverben, Fürwörter, Artikel** entfallen.
* **Wörter zum Stand oder zur Veränderung** („gebaut“, „geplant“, „teurer“, „neue“) sind keine Pflicht mehr; Treffer,
  die sie nennen, stehen weiter oben.

Das gilt nur, wenn die Eingabe eine Frage ist (Fragezeichen, Fragewort oder Verb am Anfang) und danach noch ein
Suchwort übrig bleibt. Jede andere Eingabe bleibt, wie sie ist.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from insight_search.komposita import falte

__all__ = ["Frage", "ist_nebenwort", "ohne_satzende", "rest_wie_eingabe", "zerlegen"]


def _liste(woerter: str) -> frozenset[str]:
    return frozenset(falte(wort) for wort in woerter.split())


_FRAGEWOERTER: Final = _liste(
    "wann wo wohin woher was wer wen wem wessen wie wieso weshalb warum wozu wofür womit woran worum worüber wovon "
    "wieviel wieviele welche welcher welches welchen welchem ob"
)
#: Verben, mit denen eine Frage beginnt („Wird …“, „Gibt es …“)
_VERBEN: Final = _liste(
    "ist sind war waren wird werden wurde wurden hat haben hatte hatten kann können könnte darf dürfen soll sollen "
    "sollte muss müssen will wollen möchte gibt gab kommt kommen geht gehen macht machen bekommt bekommen bleibt bleiben"
)
_NEBENWOERTER: Final = _liste(
    "der die das des dem den ein eine einer eines einem einen kein keine keinen "
    "in im ins an am ans auf aus bei beim für mit nach von vom vor zu zum zur über um und oder denn als "
    "es er sie wir ich man mir mich uns ihr mein meine meinem meinen meiner unser unsere unserem unseren unserer "
    "hier dort da dazu damit daraus eigentlich noch schon jetzt gerade aktuell derzeit endlich bald wieder weiter auch "
    "nur mal nun viel viele hoch lange oft passiert geschieht läuft steht stehen worden sein tagt tagen findet finden "
    "statt beginnt"
)
#: Stand oder Veränderung: nicht mehr Pflicht, aber ein Treffer mit dem Wort zählt mehr
_STANDWOERTER: Final = _liste(
    "gebaut geplant beschlossen entschieden erweitert saniert renoviert modernisiert erneuert eröffnet geöffnet "
    "geschlossen gesperrt fertig fertiggestellt umgesetzt umgebaut ausgebaut abgerissen geändert verändert verlängert "
    "eingeführt abgeschafft erhöht gesenkt gekürzt teurer billiger günstiger teuer neu neue neuer neues neuen kostet "
    "kosten"
)
_WEG: Final = _FRAGEWOERTER | _VERBEN | _NEBENWOERTER
_SATZZEICHEN: Final = '?!.,;:„“”"()'
#: Satzende eines Rests, der keine Frage ist (``rest_wie_eingabe``); freistehend, so tippt es niemand
_AUSSAGE: Final = " ."


@dataclass(frozen=True)
class Frage:
    """Zerlegte Frage: ``kern`` sind die Suchwörter (Pflicht), ``dazu`` Wörter, die nur die Reihenfolge ändern."""

    kern: str
    dazu: tuple[str, ...] = ()


def ist_nebenwort(gefaltet: str) -> bool:
    """Trägt das Wort (Vergleichsform, ``komposita.falte``) in einer Frage keine Suche?"""
    return gefaltet in _WEG or gefaltet in _STANDWOERTER


def _ist_frage(woerter: list[str], eingabe: str) -> bool:
    if eingabe.endswith(_AUSSAGE):
        return False
    # Auch „…?!“ und „…?“ in Anführungszeichen
    text = eingabe.rstrip()
    if "?" in text[len(text.rstrip(_SATZZEICHEN)) :]:
        return True
    erstes = falte(woerter[0])
    return erstes in _FRAGEWOERTER or (erstes in _VERBEN and len(woerter) >= 3)


def zerlegen(eingabe: str) -> Frage | None:
    """Die Suchwörter einer Frage; ``None``, wenn die Eingabe keine Frage ist oder kein Suchwort übrig bliebe."""
    woerter = [wort for wort in (roh.strip(_SATZZEICHEN) for roh in eingabe.split()) if wort]
    if len(woerter) < 2 or not _ist_frage(woerter, eingabe):
        return None
    kern, dazu = [], []
    for wort in woerter:
        gefaltet = falte(wort)
        if gefaltet in _STANDWOERTER:
            dazu.append(wort)
        elif gefaltet not in _WEG:
            kern.append(wort)
    if not kern:
        return None
    return Frage(" ".join(kern), tuple(dazu))


def rest_wie_eingabe(rest: str, eingabe: str) -> str:
    """Rest der Eingabe nach Abzug erkannter Filter, der genau dann als Frage gilt, wenn die Eingabe eine war.

    „Anträge werden zum Radweg beschlossen“ ist keine Frage. Ohne „Anträge“ (Filter „Art“) begänne der Rest mit einem
    Verb und gälte als eine; „beschlossen“ wäre dann keine Pflicht mehr. Umgekehrt verliert eine Frage ihr
    Fragezeichen, wenn es am entfernten Wort stand. Ein Satzzeichen am Ende hält deshalb fest, was die Eingabe war;
    Wörter und Reihenfolge bleiben, denn ein Straßenwort ist am Anfang Pflicht, dahinter nicht.
    """
    rest_ist_frage = zerlegen(rest) is not None
    if zerlegen(eingabe) is not None:
        return rest if rest_ist_frage or "?" in rest else f"{rest} ?"
    return f"{rest}{_AUSSAGE}" if rest_ist_frage else rest


def ohne_satzende(text: str) -> str:
    """Der Text ohne das Satzende aus ``rest_wie_eingabe``: Es ist kein Suchwort."""
    return text.removesuffix(_AUSSAGE)
