# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche über die eigenen Inhalte für die Seite (Issue #1698): Treffer nach Gruppe, nur was die Person sehen darf.

Ablauf je Anfrage:

1. Bestand der Organisation aus dem Speicher (``ablage.bestand``, prüft den Stand in der Datenbank).
2. Wörter (mit kommunalen Synonymen und einem Tippfehler) und, wenn eingerichtet, Bedeutung; verschmolzen
   (``kern.Bestand.suchen``).
3. Rechte für die besten ``MAX_KANDIDATEN`` Treffer **je Art** mit den Abfragen der Ansichten (``arten``): Wer eine
   Art nicht sehen darf, verliert so keine Treffer anderer Arten, die weiter hinten stehen. Was die
   Person nicht sehen darf, gelöschte und entzogene Inhalte fallen hier heraus, bevor etwas angezeigt wird.
4. Texte nur für die gezeigten Treffer nachladen, Ausschnitte bilden (``kern.ausschnitt``); bei Dokumenten im
   Ordner für Vereidigte kein Ausschnitt (``arten.Sicht.ausschnitt``).

Ohne Gruppe (Reiter „Alles“) zeigt die Seite je Gruppe die ersten ``JE_GRUPPE`` Treffer, mit Gruppe eine Seite zu
``SEITE`` Treffern dieser Gruppe; die Zahlen der Reiter kommen aus derselben Suche.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache
from typing import Any, Final

from django.utils.dateparse import parse_date, parse_datetime

from . import ablage, bedeutung, kern
from .arten import GRUPPEN, NACH_ART, NACH_GRUPPE, Sicht

logger = logging.getLogger(__name__)

#: Höchstens so viele Treffer je Art gehen in die Rechteprüfung (die besten zuerst)
MAX_KANDIDATEN: Final = 300
#: Treffer je Gruppe auf dem Reiter „Alles“
JE_GRUPPE: Final = 5
#: Treffer je Seite in einer Gruppe
SEITE: Final = 25


@dataclass
class Treffer:
    """Ein Treffer für die Vorlage."""

    art: str
    art_label: str
    url: str
    titel: list[tuple[str, bool]]
    ausschnitt: list[tuple[str, bool]]
    bezug: str
    datum: date | datetime | None
    noe: bool
    quelle: str


@dataclass
class Gruppenergebnis:
    key: str
    label: str
    anzahl: int
    treffer: list[Treffer] = field(default_factory=list)
    #: Adresse aller Treffer der Gruppe (Reiter), wenn mehr da sind als gezeigt
    mehr_url: str = ""


@dataclass
class Ergebnis:
    gruppen: list[Gruppenergebnis]
    anzahl: int
    #: Mindestens eine Gruppe hat mehr Treffer, als die Rechteprüfung angesehen hat
    gekappt: bool = False
    #: Treffer nach Bedeutung waren dabei (Einbettung eingerichtet)
    mit_bedeutung: bool = False


@cache
def _synonyme() -> dict[str, tuple[str, ...]]:
    from insight_search.synonyms import GERMAN_MUNICIPAL_SYNONYMS

    return kern.synonymtabelle(GERMAN_MUNICIPAL_SYNONYMS)


def _datum(wert: Any) -> date | datetime | None:
    if not wert:
        return None
    return parse_datetime(str(wert)) or parse_date(str(wert))


def suchen(organization: Any, membership: Any, text: str, *, gruppe: str = "", seite: int = 1) -> Ergebnis:
    """Treffer der eigenen Inhalte für die Person, gruppiert. Die Zahl je Gruppe gilt immer für alle Gruppen (Reiter);
    ``gruppe`` zeigt nur deren Treffer, seitenweise."""
    if membership is None or getattr(membership, "is_guest", False):
        return Ergebnis([], 0)
    a = kern.anfrage(text, _synonyme())
    if a.leer:
        return Ergebnis([], 0)
    gruppe = gruppe if gruppe in NACH_GRUPPE else ""
    vektor, modell, schwelle = bedeutung.abfragevektor(text)
    with ablage.gesperrt(organization) as bestand:
        funde = bestand.suchen(
            a,
            abfragevektor=vektor,
            modell=modell,
            schwelle=schwelle,
            texte=lambda schluessel: ablage.texte(organization, schluessel),
        )
    je_art: dict[str, int] = {}
    kandidaten: list[kern.Fund] = []
    for f in funde:
        zahl = je_art.get(f.eintrag.art, 0)
        if zahl < MAX_KANDIDATEN:
            kandidaten.append(f)
        je_art[f.eintrag.art] = zahl + 1
    gekappt = any(zahl > MAX_KANDIDATEN for zahl in je_art.values())
    sichtbar = _rechte(membership, kandidaten)
    erlaubt = [(f, sichtbar[f.eintrag.schluessel]) for f in kandidaten if f.eintrag.schluessel in sichtbar]

    je_gruppe: dict[str, list[tuple[kern.Fund, Sicht]]] = {}
    for fund, sicht in erlaubt:
        je_gruppe.setdefault(NACH_ART[fund.eintrag.art].gruppe, []).append((fund, sicht))
    gezeigt: dict[str, list[tuple[kern.Fund, Sicht]]] = {}
    for key, liste in je_gruppe.items():
        if not gruppe:
            gezeigt[key] = liste[:JE_GRUPPE]
        elif key == gruppe:
            anfang = (max(1, seite) - 1) * SEITE
            gezeigt[key] = liste[anfang : anfang + SEITE]
    texte = ablage.texte(
        organization,
        [f.eintrag.schluessel for liste in gezeigt.values() for f, sicht in liste if sicht.ausschnitt],
    )
    gruppen = [
        Gruppenergebnis(
            g.key,
            g.label,
            len(je_gruppe[g.key]),
            [_treffer(organization, f, sicht, a, texte) for f, sicht in gezeigt.get(g.key, [])],
        )
        for g in GRUPPEN
        if g.key in je_gruppe
    ]
    return Ergebnis(gruppen, len(erlaubt), gekappt, vektor is not None)


def _rechte(membership: Any, funde: list[kern.Fund]) -> dict[str, Sicht]:
    """Rechteprüfung je Art mit den Abfragen der Ansichten; Schlüssel der sichtbaren Treffer."""
    je_art: dict[str, list[str]] = {}
    for f in funde:
        je_art.setdefault(f.eintrag.art, []).append(f.eintrag.objekt)
    ergebnis: dict[str, Sicht] = {}
    for art, kennungen in je_art.items():
        quelle = NACH_ART.get(art)
        if quelle is None:
            continue
        for kennung, sicht in quelle.sichtbar(membership, kennungen).items():
            ergebnis[kern.schluessel(art, kennung)] = sicht
    return ergebnis


def _treffer(organization: Any, f: kern.Fund, sicht: Sicht, a: kern.Anfrage, texte: dict[str, str]) -> Treffer:
    e = f.eintrag
    quelle = NACH_ART[e.art]
    titel = e.titel or (e.meta.get("bezug") if e.art.endswith("kommentar") else "") or quelle.label
    ausschnitt = kern.ausschnitt(texte.get(e.schluessel, ""), a, f.abschnitt) if sicht.ausschnitt else []
    bezug = str(e.meta.get("bezug", "")) if titel != e.meta.get("bezug") else ""
    return Treffer(
        art=e.art,
        art_label=quelle.label,
        url=quelle.adresse(organization.slug, e.objekt, e.meta),
        titel=kern.markieren(titel, a),
        ausschnitt=ausschnitt,
        bezug=bezug,
        datum=_datum(e.meta.get("datum")),
        noe=sicht.noe,
        quelle=f.quelle,
    )
