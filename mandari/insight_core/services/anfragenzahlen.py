# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragen in Zahlen je Kommune (Issue #1769): Eingänge je Monat, Anteil beantworteter Anfragen, Dauer bis zur Antwort und
offene Anfragen, je Gremium.

Zwei Quellen, nie gemischt:

- **Ratsinformationssystem** (``RIS``): abgeleitet aus den OParl-Daten, mit denselben Regeln wie die Seite eines
  Vorgangs (``vorgang_weg``): Was eine Anfrage ist, was als Antwort gilt und wann sie aussteht. Vorberechnet
  (``schedules.anfragen_zaehlen``), Seiten lesen den Stand.
- **Verwaltung** (``VERWALTUNG``): die Kennzahlen aus mandari Session zu Anträgen und Anfragen, ohne nichtöffentliche
  Vorgänge. Nur mit dem Schalter des Mandanten; ohne ihn gibt es für diese Kommune keine Seite, auch keine
  abgeleitete (``insight_core.portal.antragszahlen``).

Grenzen:

- **Mindestfallzahl:** Anteil und Dauer erst ab ``MINDESTFALLZAHL`` Anfragen, Gremien mit weniger stehen zusammen.
- Veröffentlicht das Ratsinformationssystem Antworten nicht erkennbar (``antworten_bekannt``), nennt die Seite nur die
  Eingänge. Sonst sähe es so aus, als antwortete die Verwaltung nicht.
- Keine Auswertung nach Personen oder Fraktionen.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from itertools import batched
from statistics import median
from typing import Any, Final

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.common.saeulen import saeulen
from hub.ris import selectors as ris_selectors

from ..models import OParlBody, OParlPaper
from . import vorgang_weg
from .ergebnis import ANTWORT_OFFEN
from .paper_status import paper_status, status_eintraege

RIS: Final = "ris"
VERWALTUNG: Final = "verwaltung"

#: Ab so vielen Anfragen nennt die Seite Anteil und Dauer bzw. ein Gremium einzeln; eine Kommune braucht so viele im Jahr
MINDESTFALLZAHL: Final = 5
#: So viele Jahre stehen zur Wahl, das laufende eingeschlossen
JAHRE: Final = 3
#: Antworten gelten als erkennbar, wenn von den Anfragen, die älter als ``REIF`` sind, mindestens dieser Anteil eine hat
ANTWORTEN_ANTEIL: Final = 0.25
REIF: Final = timedelta(days=90)
#: Alter offener Anfragen: Obergrenze in Tagen und Bezeichnung (älter als ein Jahr heißt „keine Antwort bekannt“)
ALTERSSTUFEN: Final = ((28, "bis 4 Wochen"), (91, "bis 3 Monate"), (182, "bis 6 Monate"), (None, "über 6 Monate"))
OHNE_GREMIUM: Final = "Ohne Beratung in einem Gremium"

#: Der Zeitplan rechnet alle sechs Stunden; fällt er aus, gilt der Stand noch so lange (Sekunden)
CACHE_SEKUNDEN: Final = 24 * 3600
QUELLE_CACHE_SEKUNDEN: Final = 300
_CACHE_FASSUNG: Final = 1
_JE_ABFRAGE: Final = 500


@dataclass(frozen=True)
class Anfrage:
    """Eine Anfrage, auf das für die Zählung Nötige verkürzt; ``antwort_am`` fehlt bei Antworten ohne Datum."""

    eingang: date
    gremium: str = ""
    beantwortet: bool = False
    offen: bool = False
    antwort_am: date | None = None

    @property
    def dauer(self) -> int | None:
        if self.antwort_am is None or self.antwort_am < self.eingang:
            return None
        return (self.antwort_am - self.eingang).days


@dataclass(frozen=True)
class Dauer:
    """Tage bis zur Antwort; ``None`` heißt zu wenige Anfragen für eine Aussage."""

    anzahl: int = 0
    median: int | None = None
    p90: int | None = None

    @classmethod
    def aus(cls, anfragen: Iterable[Anfrage]) -> Dauer:
        tage = sorted(a.dauer for a in anfragen if a.dauer is not None)
        if len(tage) < MINDESTFALLZAHL:
            return cls(len(tage))
        # Nächster Rang: neun von zehn Antworten kamen nach höchstens so vielen Tagen
        return cls(len(tage), round(median(tage)), tage[math.ceil(0.9 * len(tage)) - 1])


@dataclass(frozen=True)
class Zeile:
    """Ein Gremium: Anfragen des Jahres, davon beantwortet (Prozent) und Tage bis zur Antwort."""

    name: str
    eingaenge: int
    anteil: int | None
    dauer: Dauer


@dataclass
class Jahr:
    """Zahlen eines Jahres. ``offen`` und ``alter`` gelten für heute und stehen nur beim laufenden Jahr."""

    jahr: int
    monate: list[dict[str, Any]] = field(default_factory=list)
    eingaenge: int = 0
    beantwortet: int = 0
    offen: int = 0
    unbekannt: int = 0
    anteil: int | None = None
    dauer: Dauer = field(default_factory=Dauer)
    gremien: list[Zeile] = field(default_factory=list)


# =============================================================================
# Ableiten aus dem Ratsinformationssystem
# =============================================================================


def _anfragen(body: OParlBody, seit: date, jetzt: datetime) -> Iterator[Anfrage]:
    """Anfragen der Kommune ab ``seit`` mit ihrem Stand nach den Regeln der Vorgangsseite; je 500 vier Abfragen."""
    kandidaten = ris_selectors.public_inquiry_candidates([body], since=seit).iterator(chunk_size=_JE_ABFRAGE)
    gezaehlt = (p for p in kandidaten if vorgang_weg.ist_anfrage(p.paper_type, p.name))
    for teil in batched(gezaehlt, _JE_ABFRAGE):
        yield from _staende(teil, jetzt)


def _staende(papers: Sequence[OParlPaper], jetzt: datetime) -> Iterator[Anfrage]:
    kennungen = [paper.pk for paper in papers]
    verbunden = ris_selectors.related_public_papers_of(papers)
    verlaeufe = ris_selectors.public_consultation_history(kennungen)
    dateien: dict[Any, list[Any]] = defaultdict(list)
    for datei in ris_selectors.visible_files_of_papers(kennungen):
        dateien[datei.paper_id].append(datei)
    for paper in papers:
        schritte = verlaeufe.get(paper.pk, [])
        verlauf = status_eintraege(schritte)
        stand = vorgang_weg.anfrage_stand(
            paper,
            vorgang_weg.antworten_auf(paper, verbunden[paper.pk]),
            vorgang_weg.haupt_und_antwortdatei(dateien[paper.pk], paper)[1],
            verlauf,
            paper_status(verlauf, jetzt),
            jetzt,
        )
        if not stand.beantwortet and not stand.luecke:
            continue  # zurückgezogen oder erledigt: niemand erwartet eine Antwort
        eingang = paper.date
        if eingang is None:  # nie, die Auswahl verlangt ein Datum
            continue
        yield Anfrage(
            eingang=timezone.localdate(eingang) if isinstance(eingang, datetime) else eingang,
            gremium=next((s.organization_name for s in schritte if s.organization_name), ""),
            beantwortet=stand.beantwortet,
            offen=stand.schluessel == ANTWORT_OFFEN,
            antwort_am=stand.am,
        )


def antworten_bekannt(anfragen: Sequence[Anfrage], heute: date) -> bool:
    """Veröffentlicht die Kommune Antworten so, dass wir sie erkennen? Sonst nennt die Seite nur Eingänge."""
    reif = [a for a in anfragen if a.eingang <= heute - REIF]
    beantwortet = sum(1 for a in reif if a.beantwortet)
    return beantwortet >= MINDESTFALLZAHL and beantwortet >= ANTWORTEN_ANTEIL * len(reif)


def _anteil(anfragen: Sequence[Anfrage]) -> int | None:
    if len(anfragen) < MINDESTFALLZAHL:
        return None
    return round(sum(1 for a in anfragen if a.beantwortet) / len(anfragen) * 100)


def _je_gremium(eingegangen: Sequence[Anfrage]) -> list[Zeile]:
    """Je Gremium, die meisten Anfragen zuerst; kleine Gremien zusammen und Anfragen ohne Gremium am Ende."""
    gruppen: dict[str, list[Anfrage]] = defaultdict(list)
    for anfrage in eingegangen:
        gruppen[anfrage.gremium or OHNE_GREMIUM].append(anfrage)
    ohne = gruppen.pop(OHNE_GREMIUM, [])
    gross = {name: teil for name, teil in gruppen.items() if len(teil) >= MINDESTFALLZAHL}
    klein = [name for name in gruppen if name not in gross]
    if not gross:
        return []
    zeilen = [_zeile(name, teil) for name, teil in gross.items()]
    zeilen.sort(key=lambda z: (-z.eingaenge, z.name.casefold()))
    if klein:
        name = f"Gremien mit weniger als {MINDESTFALLZAHL} Anfragen ({len(klein)})"
        zeilen.append(_zeile(name, [a for k in klein for a in gruppen[k]]))
    if ohne:
        zeilen.append(_zeile(OHNE_GREMIUM, ohne))
    return zeilen


def _zeile(name: str, anfragen: Sequence[Anfrage]) -> Zeile:
    return Zeile(name, len(anfragen), _anteil(anfragen), Dauer.aus(anfragen))


def _jahr(jahr: int, anfragen: Sequence[Anfrage], heute: date) -> Jahr:
    eingegangen = [a for a in anfragen if a.eingang.year == jahr and a.eingang <= heute]
    letzter = heute.month if jahr == heute.year else 12
    return Jahr(
        jahr=jahr,
        monate=[
            {"erster": date(jahr, monat, 1), "eingaenge": sum(1 for a in eingegangen if a.eingang.month == monat)}
            for monat in range(1, letzter + 1)
        ],
        eingaenge=len(eingegangen),
        beantwortet=sum(1 for a in eingegangen if a.beantwortet),
        offen=sum(1 for a in eingegangen if a.offen),
        unbekannt=sum(1 for a in eingegangen if not a.beantwortet and not a.offen),
        anteil=_anteil(eingegangen),
        # Nach dem Jahr der Antwort: Im laufenden Jahr zählten sonst nur die schnell beantworteten
        dauer=Dauer.aus(a for a in anfragen if a.antwort_am is not None and a.antwort_am.year == jahr),
        gremien=_je_gremium(eingegangen),
    )


def _alter(anfragen: Iterable[Anfrage], heute: date) -> list[tuple[str, int]]:
    stufen = [0] * len(ALTERSSTUFEN)
    for anfrage in anfragen:
        if anfrage.offen:
            tage = (heute - anfrage.eingang).days
            stufen[next(i for i, (bis, _) in enumerate(ALTERSSTUFEN) if bis is None or tage <= bis)] += 1
    return [(name, anzahl) for (_, name), anzahl in zip(ALTERSSTUFEN, stufen, strict=True)]


def auswerten(anfragen: Sequence[Anfrage], heute: date) -> dict[str, Any]:
    """Zahlen aller Jahre mit genug Anfragen, das neueste zuerst; leer ohne ein solches Jahr."""
    jahre = [_jahr(jahr, anfragen, heute) for jahr in range(heute.year, heute.year - JAHRE, -1)]
    jahre = [jahr for jahr in jahre if jahr.eingaenge >= MINDESTFALLZAHL]
    if not jahre:
        return {}
    alter = _alter(anfragen, heute)
    return {
        "jahre": {jahr.jahr: asdict(jahr) for jahr in jahre},
        "alter": alter,
        "offen": sum(anzahl for _, anzahl in alter),
        "antworten_bekannt": antworten_bekannt(anfragen, heute),
    }


# =============================================================================
# Vorberechneter Stand
# =============================================================================


def _schluessel(body_id: Any) -> str:
    return f"insight:anfragenzahlen:{_CACHE_FASSUNG}:{body_id}"


def berechnen(body: OParlBody, jetzt: datetime | None = None) -> dict[str, Any]:
    """Anfragen der Kommune auswerten und zwischenspeichern; ein Jahr mehr als gezeigt, für Antworten aus dem Vorjahr."""
    jetzt = jetzt or timezone.now()
    heute = timezone.localdate(jetzt)
    stand = auswerten(list(_anfragen(body, date(heute.year - JAHRE, 1, 1), jetzt)), heute)
    cache.set(_schluessel(body.pk), stand, CACHE_SEKUNDEN)
    return stand


def stand(body: OParlBody) -> dict[str, Any]:
    """Vorberechnete Zahlen, ohne Zwischenspeicher frisch gerechnet; leer, wenn die Kommune zu wenige Anfragen hat."""
    werte = cache.get(_schluessel(body.pk))
    return werte if isinstance(werte, dict) else berechnen(body)


def vorberechnen() -> int:
    """Zahlen aller gelisteten Kommunen erneuern (Zeitplan); Rückgabe: Zahl der Kommunen."""
    anzahl = 0
    for body in ris_selectors.listed_bodies():
        berechnen(body)
        anzahl += 1
    return anzahl


# =============================================================================
# Seite
# =============================================================================


def gewaehltes_jahr(jahre: Sequence[int], angabe: str, heute: date) -> int:
    """Jahr aus der Adresse, wenn es zur Wahl steht; sonst das neueste, im ersten Quartal das Jahr davor."""
    if angabe.isascii() and angabe.isdigit() and int(angabe) in jahre:
        return int(angabe)
    if jahre[0] == heute.year and heute.month < 4 and len(jahre) > 1:
        return jahre[1]
    return jahre[0]


@dataclass(frozen=True)
class Tabelle:
    """Aufschlüsselung der Seite: Überschrift, Name der ersten Spalte, übrige Spalten und Zeilen (Name, Werte)."""

    titel: str
    kopf: str
    spalten: tuple[str, ...]
    zeilen: list[tuple[str, list[str]]]


@dataclass
class Seite:
    """Inhalt der Seite, gleich für beide Quellen; Werte sind schon ausgeschrieben („43 Tage“, „–“)."""

    quelle: str
    jahr: int
    jahre: list[int]
    saeulen: list[dict[str, Any]]
    eingaenge: int
    #: Namen der gestapelten Teile; leer, wenn es nur einen gibt
    legende: tuple[str, ...] = ()
    offen: int = 0
    alter: list[tuple[str, int]] = field(default_factory=list)
    dauer: list[tuple[str, str]] = field(default_factory=list)
    dauer_hinweis: str = ""
    tabellen: list[Tabelle] = field(default_factory=list)
    wartegruende: list[tuple[str, str]] = field(default_factory=list)
    antworten_bekannt: bool = True

    @property
    def der_verwaltung(self) -> bool:
        return self.quelle == VERWALTUNG

    @property
    def titel(self) -> str:
        return "Anträge und Anfragen" if self.der_verwaltung else "Anfragen an die Verwaltung"


def _tage(wert: int | None) -> str:
    return "–" if wert is None else "1 Tag" if wert == 1 else f"{wert} Tage"


def _tage_dativ(wert: int | None) -> str:
    return "–" if wert is None else "1 Tag" if wert == 1 else f"{wert} Tagen"


def _prozent(wert: int | None) -> str:
    return "–" if wert is None else f"{wert} %"


def _zu_wenige(anzahl: int, wort: str) -> str:
    return f"Bisher {anzahl} {wort}. Angaben zur Dauer gibt es ab {MINDESTFALLZAHL}."


def _aus_ris(stand: dict[str, Any], jahr: int) -> Seite:
    zahlen = stand["jahre"][jahr]
    bekannt = stand["antworten_bekannt"]
    seite = Seite(
        quelle=RIS,
        jahr=jahr,
        jahre=list(stand["jahre"]),
        saeulen=saeulen((monat["erster"], (monat["eingaenge"],)) for monat in zahlen["monate"]),
        eingaenge=zahlen["eingaenge"],
        antworten_bekannt=bekannt,
    )
    spalten: tuple[str, ...] = ("Anfragen",)
    if bekannt:
        seite.offen, seite.alter = stand["offen"], stand["alter"]
        seite.dauer = [("Beantwortet", f"{zahlen['beantwortet']} von {zahlen['eingaenge']}")]
        if zahlen["offen"]:
            seite.dauer.append(("Noch offen", str(zahlen["offen"])))
        if zahlen["unbekannt"]:
            seite.dauer.append(("Keine Antwort bekannt", str(zahlen["unbekannt"])))
        dauer = zahlen["dauer"]
        if dauer["median"] is None:
            seite.dauer_hinweis = _zu_wenige(dauer["anzahl"], "Antworten mit Datum")
        else:
            seite.dauer += [
                ("Übliche Dauer", _tage(dauer["median"])),
                ("9 von 10 in höchstens", _tage_dativ(dauer["p90"])),
            ]
        spalten = ("Anfragen", "Beantwortet", "Übliche Dauer")
    zeilen = [
        (
            zeile["name"],
            [str(zeile["eingaenge"]), _prozent(zeile["anteil"]), _tage(zeile["dauer"]["median"])][: len(spalten)],
        )
        for zeile in zahlen["gremien"]
    ]
    if zeilen:
        seite.tabellen = [Tabelle("Nach Gremium", "Gremium", spalten, zeilen)]
    return seite


def _aus_verwaltung(werte: dict[str, Any], jahr: int, jahre: list[int]) -> Seite:
    """``werte`` aus ``insight_core.portal.antragszahlen`` (Kennzahlen von mandari Session)."""
    zahlen = werte["zahlen"]
    dauer = [("Abgeschlossen", str(zahlen.dauer.anzahl))]
    hinweis = ""
    if zahlen.dauer.median is None:
        hinweis = _zu_wenige(zahlen.dauer.anzahl, "abgeschlossen")
    else:
        dauer += [
            ("Übliche Dauer", _tage(zahlen.dauer.median)),
            ("9 von 10 in höchstens", _tage_dativ(zahlen.dauer.p90)),
        ]
        if zahlen.dauer.fristgerecht is not None:
            dauer.append(("Fristgerecht", _prozent(zahlen.dauer.fristgerecht)))
    spalten = ("Eingänge", "Offen", "Abgeschlossen", "Übliche Dauer", "Fristgerecht")

    def tabelle(titel: str, kopf: str, zeilen: Iterable[Any]) -> Tabelle:
        return Tabelle(
            titel,
            kopf,
            spalten,
            [
                (
                    z.name,
                    [
                        str(z.eingaenge),
                        str(z.offen),
                        str(z.dauer.anzahl),
                        _tage(z.dauer.median),
                        _prozent(z.dauer.fristgerecht),
                    ],
                )
                for z in zeilen
            ],
        )

    tabellen = [tabelle("Nach Gremium", "Gremium", werte["gremien"]), tabelle("Nach Amt", "Amt", werte["aemter"])]
    return Seite(
        quelle=VERWALTUNG,
        jahr=jahr,
        jahre=jahre,
        saeulen=saeulen((monat.erster, (monat.anfragen, monat.antraege)) for monat in zahlen.monate),
        eingaenge=zahlen.eingaenge,
        legende=("Anfragen", "Anträge"),
        offen=zahlen.offen,
        alter=zahlen.alter,
        dauer=dauer,
        dauer_hinweis=hinweis,
        tabellen=[t for t in tabellen if t.zeilen],
        wartegruende=[
            (
                grund.name,
                f"{grund.vorgaenge} {'Vorgang' if grund.vorgaenge == 1 else 'Vorgänge'}"
                + (f", meist {_tage(grund.tage)}" if grund.tage is not None else ""),
            )
            for grund in zahlen.wartegruende
        ],
    )


def seite(body: OParlBody, angabe: str = "") -> Seite | None:
    """Seite für das Jahr ``angabe`` (Adresse) oder das übliche; ``None``, wenn die Kommune keine Zahlen zeigt."""
    from .. import portal

    heute = timezone.localdate()
    quelle = portal.antragszahlen_quelle(body)
    if quelle == RIS:
        werte = stand(body)
        if not werte:
            return None
        return _aus_ris(werte, gewaehltes_jahr(list(werte["jahre"]), angabe, heute))
    if quelle == VERWALTUNG:
        jahre = portal.antragszahlen(body, heute.year)["jahre"][:JAHRE]
        jahr = gewaehltes_jahr(jahre, angabe, heute)
        return _aus_verwaltung(portal.antragszahlen(body, jahr), jahr, jahre)
    return None


def adresse(body: OParlBody | None) -> str:
    """Adresse der Seite, wenn die Kommune eine hat, sonst leer – auch vor dem ersten Lauf des Zeitplans."""
    from .. import portal

    if body is None or not body.slug:
        return ""
    werte = cache.get(_schluessel(body.pk))
    if werte is None:
        return ""
    # Kurz gemerkt, damit Listen keine Abfrage mehr brauchen; die Seite selbst prüft den Schalter bei jedem Aufruf
    schluessel = f"insight:anfragenzahlen:quelle:{body.pk}"
    quelle = cache.get_or_set(schluessel, lambda: portal.antragszahlen_quelle(body), QUELLE_CACHE_SEKUNDEN)
    if quelle == RIS and not werte:
        return ""
    return reverse("insight_core:insight:portal_inquiries", args=[body.slug]) if quelle else ""
