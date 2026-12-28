# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Stadtteil im Bürgerportal (Issue #2030): „Was steht in Hiltrup an, was wurde beschlossen?“

- ``gliederung``: die Stadtteile einer Kommune aus den Flächen (``Stadtteilflaeche``). OpenStreetMap führt je Kommune
  eine oder zwei Ebenen (9 und 10). Stadtteile sind die Ebene mit den meisten Flächen, Stadtbezirke die Ebene 9
  darüber, falls es sie gibt. Gemarkungen und Flächen ohne Ebene (Wohnplätze) zählen nicht.
- ``zuordnung``: Vorgänge der letzten ``ZEITRAUM_MONATE`` je Stadtteil nach dem Titel, sonst nach ihren Orten
  (``PaperLocation``, Regeln an ``zuordnen``). Vorberechnet (``schedules.stadtteile_zuordnen``), sonst rechnet der
  erste Abruf.
- ``inhalt``: was auf der Seite eines Stadtteils steht.
- ``bezirksgremium``: Bezirksvertretung bzw. Ortsbeirat des Stadtteils über den Namen.

Zwischengespeichert sind nur Kennungen. Seiten und Feed lesen die Vorgänge bei jedem Aufruf über die öffentlichen
Selektoren: Was die Kommune zurücknimmt, verschwindet sofort.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from django.core.cache import cache
from django.core.paginator import Page, Paginator
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from hub.ris import selectors as ris_selectors
from insight_search.komposita import falte

from ..models import (
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    PaperLocation,
    Stadtteilflaeche,
)
from . import fraktionskuerzel, kurzfassung, stadtteile
from .beschlussliste import GRUPPE_BEZIRK, gremiengruppe
from .ergebnis import Ergebnis, ergebnis
from .paper_locations import point_key

#: So weit zurück reichen Zuordnung, Seite und Übersicht
ZEITRAUM_MONATE: Final = 24
_ZEITRAUM: Final = timedelta(days=731)
#: Seiten gibt es nur für Kommunen mit so vielen zugeordneten Vorgängen, verteilt auf so viele Stadtteile
MIN_VORGAENGE: Final = 60
MIN_STADTTEILE: Final = 3
#: Mit weniger Vorgängen steht die Seite eines Stadtteils nicht im Index der Suchmaschinen
MIN_FUER_INDEX: Final = 3
#: Orte, die nur im Dokument stehen, ordnen einen Vorgang höchstens so vielen Stadtteilen zu
HOECHSTENS_AUS_DOKUMENT: Final = 3
#: Ab so vielen beratenden Bezirken ist ein Vorgang stadtweit (wie ``orte_anzeige.MIN_BEZIRKE_STADTWEIT``)
BEZIRKE_STADTWEIT: Final = 3
#: So viele Vorgänge je Stadtteil merkt sich die Zuordnung (neueste zuerst)
JE_STADTTEIL: Final = 400
#: So viele angesetzte Beratungen stehen offen da, weitere zum Aufklappen; „Zuletzt“ blättert weiter
ANGESETZT_OFFEN: Final = 10
ZULETZT_JE_SEITE: Final = 20
#: So viele Stadtteile nennen Startseite und Nachbarschaft
EINSTIEGE_HOECHSTENS: Final = 12
#: Der Zeitplan rechnet stündlich; fällt er aus, gilt die Zuordnung noch so lange (Sekunden)
CACHE_SEKUNDEN: Final = 6 * 3600
_CACHE_FASSUNG: Final = 1

_UMLAUTE: Final = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
#: Namen, die im Titel keinen Stadtteil meinen, auch wenn einer so heißt (gefaltet)
_ALLGEMEIN: Final = frozenset(
    {"mitte", "nord", "norden", "sud", "suden", "ost", "osten", "west", "westen", "zentrum", "hafen", "flughafen"}
    | {"bahnhof", "stadt", "markt", "industriegebiet", "gewerbegebiet"}
)
#: Bis zu dieser Länge ist ein Name im Titel nur mit passendem Wort davor ein Stadtteil: „Köln-Weiß“, „in Poll“,
#: aber nicht „Weiß“ oder „Poll“ allein (Farbe, Nachname)
_KURZ: Final = 5
_DAVOR_ORT: Final = re.compile(
    r"\b(?:in|aus|nach|für|bei|Stadtteil|Stadtteils|Ortsteil|Ortsteils|Ortschaft|Ortslage|Veedel)\s+$", re.IGNORECASE
)
#: „Bezirksvertretung 8 (Kalk)“, „Stadtbezirk 7, Köln-Porz“, „BV-Hiltrup“: gemeint ist der Bezirk, nicht der Stadtteil
_DAVOR_BEZIRK: Final = re.compile(
    r"\b(?:Bezirks?(?:vertretung|verwaltung|amt|rathaus)|(?:Stadt)?bezirk|BV)(?:e?s|en)?\W{1,3}(?:\d{1,2}\W{1,3})?"
    r"(?:[^\W\d]+[-\s])?$",
    re.IGNORECASE,
)
_WORT_DAVOR: Final = re.compile(r"([^\s\-/(„\"]+)-$")
_WORT_DANACH: Final = re.compile(r"-([^\W\d_]+)")
#: Wörter im Namen eines Gremiums oder Bezirks, die nichts über den Bezirk sagen (gefaltet)
_GREMIUM_WOERTER: Final = frozenset(
    {"bezirksvertretung", "bezirksvertretungen", "stadtbezirk", "bezirk", "ortsbeirat", "ortsrat", "ortschaftsrat"}
    | {"stadtteilvertretung", "bezirksrat", "stadtbezirksrat", "bv", "fur", "den", "die", "der", "des", "stadt"}
)


# =============================================================================
# Stadtteile einer Kommune
# =============================================================================


@dataclass(frozen=True)
class Stadtteil:
    """Ein Stadtteil mit seinen Flächen; ``bezirk`` ist der Name des Stadtbezirks (leer: keiner)."""

    name: str
    slug: str
    bezirk: str
    flaechen: tuple[stadtteile.Flaeche, ...] = field(repr=False)

    def enthaelt(self, lat: float, lon: float) -> bool:
        return any(flaeche.enthaelt(lat, lon) for flaeche in self.flaechen)

    @property
    def bezirk_text(self) -> str:
        """„Stadtbezirk Kalk“; Namen, die das Wort schon tragen, unverändert („Stadtbezirk Bonn“)."""
        if not self.bezirk or "bezirk" in self.bezirk.casefold():
            return self.bezirk
        return f"Stadtbezirk {self.bezirk}"


@dataclass(frozen=True)
class Gliederung:
    """Stadtteile einer Kommune nach Namen, dazu die Namen ihrer Stadtbezirke."""

    stadtteile: tuple[Stadtteil, ...]
    bezirke: tuple[str, ...]

    def nach_slug(self, slug: str) -> Stadtteil | None:
        return next((stadtteil for stadtteil in self.stadtteile if stadtteil.slug == slug), None)


_LEER: Final = Gliederung((), ())
_gliederungen: dict[str, tuple[list[stadtteile.Flaeche], Gliederung]] = {}


def stadtteil_slug(name: str) -> str:
    """„Sentruper Höhe“ → ``sentruper-hoehe``, „Bocklemünd/Mengenich“ → ``bocklemuend-mengenich``."""
    return slugify(re.sub(r"[/,]", " ", name).translate(_UMLAUTE))


def gliederung(body_id: Any) -> Gliederung:
    """Stadtteile der Kommune; ohne Flächen leer. Rechnet neu, sobald die Flächen neu geladen sind."""
    flaechen = stadtteile.flaechen_der_kommune(body_id)
    if not flaechen:
        return _LEER
    gemerkt = _gliederungen.get(str(body_id))
    if gemerkt is None or gemerkt[0] is not flaechen:
        gemerkt = (flaechen, _gliedern(flaechen))
        _gliederungen[str(body_id)] = gemerkt
    return gemerkt[1]


def _gliedern(flaechen: Sequence[stadtteile.Flaeche]) -> Gliederung:
    ebenen: dict[int, list[stadtteile.Flaeche]] = {9: [], 10: []}
    for flaeche in flaechen:
        if flaeche.ebene in ebenen and not flaeche.name.casefold().startswith("gemarkung"):
            ebenen[flaeche.ebene].append(flaeche)
    unten = 10 if len(ebenen[10]) >= len(ebenen[9]) else 9
    bezirke = ebenen[9] if unten == 10 else []
    je_slug: dict[str, list[stadtteile.Flaeche]] = defaultdict(list)
    for flaeche in ebenen[unten]:
        slug = stadtteil_slug(flaeche.name)
        if slug:
            je_slug[slug].append(flaeche)
    gefunden = []
    for slug, eigene in je_slug.items():
        lat, lon = eigene[0].mitte
        bezirk = next((b.name for b in bezirke if b.enthaelt(lat, lon)), "")
        gefunden.append(Stadtteil(name=eigene[0].name, slug=slug, bezirk=bezirk, flaechen=tuple(eigene)))
    gefunden.sort(key=lambda stadtteil: stadtteil.slug)
    return Gliederung(tuple(gefunden), tuple(dict.fromkeys(b.name for b in bezirke)))


# =============================================================================
# Nennung im Titel
# =============================================================================


def _woerter(text: str) -> list[str]:
    return [wort for wort in re.split(r"[^\w]+", text) if wort]


class Titelsuche:
    """
    Stadtteile, die der Titel eines Vorgangs nennt: ganze Namen, Groß- und Kleinschreibung zählt.

    ``finde`` liefert sichere Nennungen und solche, die auch den Stadtbezirk meinen können („Radwege in Porz“: der
    Kölner Stadtteil Porz oder der ganze Bezirk). „Porz-Eil“ nennt Eil, „Blau-Weiß“ nicht den Stadtteil Weiß.
    """

    def __init__(self, gliederung_: Gliederung, kommune: str) -> None:
        self._slugs: dict[str, str] = {}
        for stadtteil in gliederung_.stadtteile:
            for name in {stadtteil.name, *stadtteil.name.split("/")}:
                name = " ".join(name.split())
                if len(name) >= 3 and falte(name) not in _ALLGEMEIN:
                    self._slugs.setdefault(name, stadtteil.slug)
        eigen = {falte(wort) for wort in _woerter(kommune)}
        #: Wörter vor dem Bindestrich, nach denen ein Stadtteil folgt: „Köln-“, „Porz-“, „Hiltrup-“
        self._davor = eigen | {
            falte(wort)
            for name in (*gliederung_.bezirke, *(s.name for s in gliederung_.stadtteile))
            for wort in _woerter(name)
        }
        bezirke = {"".join(falte(w) for w in _woerter(name) if falte(w) not in eigen) for name in gliederung_.bezirke}
        self._wie_bezirk = {name for name in self._slugs if falte(name) in bezirke}
        namen = sorted(self._slugs, key=len, reverse=True)
        # Leerzeichen und Bindestrich sind austauschbar: „Berg-Fidel“, „Berg Fidel“
        muster = "|".join(re.sub(r"(?:\\ |\\-|-| )", r"[\\s-]", re.escape(name)) for name in namen)
        self._muster = re.compile(rf"(?<!\w)(?:{muster})(?!\w)") if namen else None
        self._name = {self._schluessel(name): name for name in namen}

    @staticmethod
    def _schluessel(name: str) -> str:
        return re.sub(r"[\s-]", " ", name)

    def finde(self, titel: str) -> tuple[set[str], set[str]]:
        """(sicher genannte, vielleicht nur als Bezirk genannte) Stadtteile als Slugs."""
        sicher: set[str] = set()
        offen: set[str] = set()
        if self._muster is None or not titel:
            return sicher, offen
        for treffer in self._muster.finditer(titel):
            name = self._name[self._schluessel(treffer.group())]
            davor, danach = titel[: treffer.start()], titel[treffer.end() :]
            bindestrich = davor.endswith("-")
            if bindestrich and not self._bindestrich_passt(davor) and not _DAVOR_BEZIRK.search(davor):
                continue
            if len(name) <= _KURZ and not bindestrich and not _DAVOR_ORT.search(davor):
                continue
            weiter = _WORT_DANACH.match(danach)
            if weiter and weiter.group(1) in self._slugs:
                continue  # „Porz-Eil“: gemeint ist Eil
            if name not in self._wie_bezirk:
                sicher.add(self._slugs[name])
            elif not _DAVOR_BEZIRK.search(davor):
                offen.add(self._slugs[name])
        return sicher, offen - sicher

    def _bindestrich_passt(self, davor: str) -> bool:
        wort = _WORT_DAVOR.search(davor)
        if wort is None:
            return True  # „Porz-Mitte, -Eil“
        text = wort.group(1)
        return falte(text) in self._davor or (len(text) <= 2 and text.isupper())


# =============================================================================
# Zuordnung
# =============================================================================


@dataclass(frozen=True)
class Zuordnung:
    """Kennungen der Vorgänge je Stadtteil (Slug), neueste zuerst; ``anzahl`` ohne die Grenze ``JE_STADTTEIL``."""

    vorgaenge: Mapping[str, Sequence[str]]
    anzahl: Mapping[str, int]
    #: Zahl der Vorgänge mit mindestens einem Stadtteil
    gesamt: int

    @property
    def genug(self) -> bool:
        """Genug zugeordnet, damit sich Seiten je Stadtteil lohnen?"""
        belegt = sum(1 for zahl in self.anzahl.values() if zahl >= MIN_FUER_INDEX)
        return self.gesamt >= MIN_VORGAENGE and belegt >= MIN_STADTTEILE


_OHNE_ZUORDNUNG: Final = Zuordnung({}, {}, 0)

Punkt = tuple[float, float]


@dataclass
class Lage:
    """Wo ein Vorgang spielt: verlässliche Orte, Orte nur aus dem Dokument und die Bezirke, die ihn berieten."""

    #: Straße im Titel, Angabe der Kommune, amtlicher Umring, von Hand oder von der KI-Prüfung bestätigt
    sicher: list[Punkt] = field(default_factory=list)
    aus_dokument: list[Punkt] = field(default_factory=list)
    #: Kerne der Bezirksgremien (``_kern``), etwa {hiltrup}
    bezirke: set[frozenset[str]] = field(default_factory=set)


_OHNE_LAGE: Final = Lage()


def zuordnen(
    gliederung_: Gliederung,
    kommune: str,
    vorgaenge: Iterable[tuple[Any, str | None]],
    lagen: Mapping[Any, Lage],
    *,
    mit_bezirksgremien: bool,
) -> Zuordnung:
    """
    Stadtteile je Vorgang aus (Kennung, Titel), in der Reihenfolge der Liste, und seiner ``Lage``. Es gilt der erste
    Treffer:

    1. Der Titel nennt einen Stadtteil: genau die genannten. Orte findet der Verortungslauf, sie können falsch sein
       (das „Schulzentrum Wolbeck“ lag so in Kinderhaus).
    2. Verlässliche Orte, wenn es keine Sammelvorlage ist (``stadtteile.SAMMEL_ORTE``).
    3. Orte aus dem Dokument. Berichte und Haushaltspläne nennen viele Straßen, deshalb nur in Stadtteilen, deren
       Bezirksgremium den Vorgang beraten hat, bei höchstens ``HOECHSTENS_AUS_DOKUMENT`` Stadtteilen und weniger als
       ``BEZIRKE_STADTWEIT`` Bezirken. In Kommunen ohne Bezirksgremien nur, wenn alle Orte in einem Stadtteil liegen.
    4. Ein Name im Titel, der auch der des Stadtbezirks ist („Radwege in Porz“).
    """
    suche = Titelsuche(gliederung_, kommune)
    kern = {s.slug: _kern(s.bezirk or s.name, kommune) for s in gliederung_.stadtteile}

    def an(punkte: Sequence[Punkt]) -> set[str]:
        if not punkte or len(punkte) >= stadtteile.SAMMEL_ORTE:
            return set()
        return {s.slug for s in gliederung_.stadtteile if any(s.enthaelt(lat, lon) for lat, lon in punkte)}

    def nach_dokument(lage: Lage) -> set[str]:
        ziele = an(lage.aus_dokument)
        if not mit_bezirksgremien:
            return ziele if len(ziele) == 1 else set()
        if len(lage.bezirke) >= BEZIRKE_STADTWEIT:
            return set()
        ziele = {slug for slug in ziele if any(kern[slug] <= bezirk for bezirk in lage.bezirke)}
        return ziele if len(ziele) <= HOECHSTENS_AUS_DOKUMENT else set()

    kennungen: dict[str, list[str]] = defaultdict(list)
    anzahl: dict[str, int] = defaultdict(int)
    gesamt = 0
    for kennung, titel in vorgaenge:
        genannt, vielleicht = suche.finde(titel or "")
        lage = lagen.get(kennung, _OHNE_LAGE)
        ziele = genannt or an(lage.sicher) or nach_dokument(lage) or vielleicht
        for slug in ziele:
            anzahl[slug] += 1
            if len(kennungen[slug]) < JE_STADTTEIL:
                kennungen[slug].append(str(kennung))
        gesamt += bool(ziele)
    return Zuordnung(dict(kennungen), dict(anzahl), gesamt)


def _schluessel(body_id: Any) -> str:
    return f"insight:stadtteilseiten:{_CACHE_FASSUNG}:{body_id}"


def _bezirksgremien(body: OParlBody) -> list[OParlOrganization]:
    return [
        gremium
        for gremium in ris_selectors.public_organizations([body])
        if gremiengruppe(gremium.name, gremium.classification) == GRUPPE_BEZIRK
    ]


def _lagen(body: OParlBody, seit: datetime, gremien: Sequence[OParlOrganization]) -> dict[Any, Lage]:
    """Orte und beratende Bezirke der Vorgänge seit ``seit`` (drei Abfragen)."""
    lagen: dict[Any, Lage] = defaultdict(Lage)
    im_titel: dict[Any, set[Punkt]] = defaultdict(set)
    for kennung, eintraege in (
        ris_selectors.public_papers([body])
        .filter(date__gte=seit.date(), pk__in=PaperLocation.objects.filter(body=body).values("paper_id"))
        .values_list("pk", "locations")
        .iterator()
    ):
        for eintrag in eintraege if isinstance(eintraege, list) else ():
            if isinstance(eintrag, dict) and eintrag.get("fundstelle") == "titel":
                with contextlib.suppress(KeyError, TypeError, ValueError):
                    im_titel[kennung].add(point_key(eintrag["lat"], eintrag["lon"]))
    for kennung, lat, lon, herkunft, status, urteil in (
        PaperLocation.objects.filter(body=body, paper__date__gte=seit.date())
        .exclude(status__in=PaperLocation.STATUS_UNSICHTBAR)
        .values_list("paper_id", "latitude", "longitude", "source", "status", "ki_urteil")
        .iterator()
    ):
        punkt = point_key(lat, lon)
        # „ai_check“ hat die KI ergänzt, nicht geprüft: wie ein Ort aus dem Dokument
        geprueft = urteil == PaperLocation.KI_PASST and herkunft != "ai_check"
        verlaesslich = (
            herkunft in ("oparl", "plan_boundary", "manual")
            or status == PaperLocation.STATUS_CONFIRMED
            or geprueft
            or punkt in im_titel[kennung]
        )
        (lagen[kennung].sicher if verlaesslich else lagen[kennung].aus_dokument).append(punkt)
    if gremien:
        kommune = body.get_display_name()
        kerne = {gremium.pk: _kern(gremium.name or "", kommune) for gremium in gremien}
        sitzungen: dict[str, set[frozenset[str]]] = defaultdict(set)
        for sitzung, gremium_id in OParlMeeting.objects.filter(
            organizations__in=list(kerne), deleted=False, start__gte=seit
        ).values_list("external_id", "organizations"):
            if gremium_id in kerne:
                sitzungen[sitzung].add(kerne[gremium_id])
        for vorgang_id, sitzung_kennung in OParlConsultation.objects.filter(
            paper__body=body, meeting_external_id__in=list(sitzungen), deleted=False
        ).values_list("paper_id", "meeting_external_id"):
            lagen[vorgang_id].bezirke |= sitzungen[sitzung_kennung or ""]
    return dict(lagen)


def berechnen(body: OParlBody) -> Zuordnung:
    """Zuordnung aus dem Bestand rechnen und zwischenspeichern."""
    seit = timezone.now() - _ZEITRAUM
    gremien = _bezirksgremien(body)
    vorgaenge = (
        ris_selectors.public_papers([body])
        .filter(Q(date__gte=seit.date()) | Q(date__isnull=True, oparl_created__gte=seit))
        .order_by("-date", "-oparl_created", "pk")
        .values_list("pk", "name")
    )
    stand = zuordnen(
        gliederung(body.pk),
        body.get_display_name(),
        vorgaenge.iterator(),
        _lagen(body, seit, gremien),
        mit_bezirksgremien=bool(gremien),
    )
    cache.set(
        _schluessel(body.pk),
        {"vorgaenge": stand.vorgaenge, "anzahl": stand.anzahl, "gesamt": stand.gesamt},
        CACHE_SEKUNDEN,
    )
    return stand


def zuordnung(body: OParlBody, *, rechnen: bool = True) -> Zuordnung:
    """
    Zuordnung der Kommune aus dem Zwischenspeicher, sonst neu gerechnet; ohne Flächen leer. Mit ``rechnen=False``
    (Einstiege auf anderen Seiten) bleibt sie ohne Zwischenspeicher leer, statt deren Aufruf aufzuhalten.
    """
    if not gliederung(body.pk).stadtteile:
        return _OHNE_ZUORDNUNG
    gemerkt = cache.get(_schluessel(body.pk))
    if isinstance(gemerkt, dict):
        return Zuordnung(gemerkt["vorgaenge"], gemerkt["anzahl"], gemerkt["gesamt"])
    return berechnen(body) if rechnen else _OHNE_ZUORDNUNG


def vorberechnen() -> int:
    """Zuordnung aller gelisteten Kommunen mit Flächen erneuern (Zeitplan); Rückgabe: Zahl der Kommunen."""
    mit_flaechen = set(Stadtteilflaeche.objects.values_list("body_id", flat=True).distinct())
    anzahl = 0
    for body in ris_selectors.listed_bodies().filter(pk__in=mit_flaechen):
        if gliederung(body.pk).stadtteile:
            berechnen(body)
            anzahl += 1
    return anzahl


# =============================================================================
# Übersicht und Einstiege
# =============================================================================


@dataclass(frozen=True)
class Verweis:
    """Ein Stadtteil in einer Auswahl: Name, Slug und Zahl seiner Vorgänge."""

    name: str
    slug: str
    anzahl: int


@dataclass(frozen=True)
class Bezirk:
    """Ein Stadtbezirk der Übersicht mit seinen Stadtteilen; ohne Stadtbezirke ein Eintrag ohne Namen."""

    name: str
    stadtteile: tuple[Verweis, ...]


def verweise(body: OParlBody) -> list[Verweis]:
    """Stadtteile mit Vorgängen nach Namen; leer, wenn die Kommune keine Seiten je Stadtteil hat."""
    return _verweise(body, zuordnung(body))


def einstiege(body: OParlBody | None) -> list[Verweis]:
    """
    Auswahl für Startseite und Nachbarschaft: die ``EINSTIEGE_HOECHSTENS`` Stadtteile mit den meisten Vorgängen, nach
    Namen. Rechnet nicht selbst (``zuordnung(rechnen=False)``).
    """
    if body is None:
        return []
    meiste = sorted(_verweise(body, zuordnung(body, rechnen=False)), key=lambda v: -v.anzahl)[:EINSTIEGE_HOECHSTENS]
    return sorted(meiste, key=lambda verweis: verweis.slug)


def _verweise(body: OParlBody, stand: Zuordnung) -> list[Verweis]:
    if not body.slug or not stand.genug:
        return []
    return [
        Verweis(stadtteil.name, stadtteil.slug, stand.anzahl[stadtteil.slug])
        for stadtteil in gliederung(body.pk).stadtteile
        if stand.anzahl.get(stadtteil.slug)
    ]


def uebersicht(body: OParlBody) -> list[Bezirk]:
    """Stadtteile mit Vorgängen, nach Stadtbezirk gruppiert; leer, wenn es keine Seiten je Stadtteil gibt."""
    eigene = {stadtteil.slug: stadtteil for stadtteil in gliederung(body.pk).stadtteile}
    gruppen: dict[str, list[Verweis]] = defaultdict(list)
    for verweis in verweise(body):
        gruppen[eigene[verweis.slug].bezirk_text].append(verweis)
    # Stadtteile ohne Bezirk (Rand der Kommune) zuletzt
    namen = sorted(gruppen, key=lambda name: (not name, falte(name)))
    return [Bezirk(name, tuple(gruppen[name])) for name in namen]


def des_vorgangs(paper: OParlPaper, hoechstens: int = 3) -> list[Verweis]:
    """Stadtteile, auf deren Seite der Vorgang steht; leer bei mehr als ``hoechstens`` (dann sagt die Angabe nichts)."""
    stand = zuordnung(paper.body, rechnen=False)
    kennung = str(paper.pk)
    gefunden = [v for v in _verweise(paper.body, stand) if kennung in stand.vorgaenge.get(v.slug, ())]
    return gefunden if len(gefunden) <= hoechstens else []


def seite_zum_namen(body: OParlBody, name: str) -> Verweis | None:
    """Seite zu einem in der Suche erkannten Stadtteil; ``None`` für Stadtbezirke und ohne Vorgänge."""
    slug = stadtteil_slug(name)
    return next((v for v in _verweise(body, zuordnung(body, rechnen=False)) if v.slug == slug), None)


# =============================================================================
# Seite eines Stadtteils
# =============================================================================


@dataclass
class Eintrag:
    """Ein Vorgang auf der Seite mit seiner nächsten oder letzten Beratung (ohne Beratung ohne ``zeitpunkt``)."""

    vorgang: OParlPaper
    zeitpunkt: datetime | None
    gremium: str
    ergebnis: Ergebnis | None
    #: Zahl der Vorgänge mit gleichem Titel vom selben Tag, die dieser Eintrag vertritt (mit ihm)
    gleiche: int = 1


@dataclass
class Inhalt:
    #: Nur auf der ersten Seite; ``weitere``: angesetzte Beratungen über ``ANGESETZT_OFFEN`` hinaus
    angesetzt: list[Eintrag]
    weitere: list[Eintrag]
    zuletzt: list[Eintrag]
    #: Seite der Liste „Zuletzt“ (für die Seitenwahl)
    seite: Page[Any]
    #: Zahl der Vorgänge im Zeitraum
    anzahl: int
    #: Orte der gezeigten Vorgänge im Stadtteil mit Titel und Adresse der Vorgänge (für die Karte)
    orte: list[dict[str, Any]]

    @property
    def mit_kurzfassung(self) -> bool:
        return any(getattr(e.vorgang, "vorschau", "") for e in (*self.angesetzt, *self.weitere, *self.zuletzt))


def vorgang_ids(body: OParlBody, stadtteil: Stadtteil) -> list[uuid.UUID]:
    """Kennungen der Vorgänge des Stadtteils, neueste zuerst."""
    return [uuid.UUID(kennung) for kennung in zuordnung(body).vorgaenge.get(stadtteil.slug, ())]


#: Vorgang und die Beratung, mit der er in der Liste steht (ohne Beratung: ``None``)
_Zeile = tuple[uuid.UUID, ris_selectors.ConsultationStep | None]


def inhalt(body: OParlBody, stadtteil: Stadtteil, jetzt: datetime | None = None, *, seite: str | int = 1) -> Inhalt:
    """
    Angesetzte Beratungen (nächste zuerst) und zuletzt Beratenes (neuestes zuerst), jeder Vorgang einmal. Vorgänge mit
    gleichem Titel zum selben Termin (ein Antrag und die Vorlage dazu) stehen als ein Eintrag da.
    """
    jetzt = jetzt or timezone.now()
    daten = (
        ris_selectors.public_papers([body])
        .filter(pk__in=vorgang_ids(body, stadtteil))
        .order_by("-date", "pk")
        .values_list("pk", "name", "date")
    )
    verlaeufe = ris_selectors.public_consultation_history(kennung for kennung, _, _ in daten)
    # Je Gruppe (Zeitpunkt, Titel): beide Listen sortieren nach dem Zeitpunkt
    angesetzt: dict[tuple[str, str], list[_Zeile]] = defaultdict(list)
    zuletzt: dict[tuple[str, str], list[_Zeile]] = defaultdict(list)
    for kennung, name, datum in daten:
        titel = " ".join((name or str(kennung)).casefold().split())
        termine = [(s.date, s) for s in verlaeufe.get(kennung, []) if s.date is not None and not s.cancelled]
        kommend = next(((beginn, s) for beginn, s in termine if beginn > jetzt), None)
        if kommend is not None:
            angesetzt[(kommend[0].isoformat(), titel)].append((kennung, kommend[1]))
        elif termine:
            beginn, schritt = termine[-1]
            zuletzt[(timezone.localtime(beginn).date().isoformat(), titel)].append((kennung, schritt))
        else:
            zuletzt[(datum.isoformat() if datum else "", titel)].append((kennung, None))
    blatt = Paginator(sorted(zuletzt, reverse=True), ZULETZT_JE_SEITE).get_page(seite)
    oben = [angesetzt[gruppe] for gruppe in sorted(angesetzt)] if blatt.number == 1 else []
    unten = [zuletzt[gruppe] for gruppe in blatt.object_list]

    vorgaenge = ris_selectors.public_papers_by_ids([body], [k for zeilen in (*oben, *unten) for k, _ in zeilen])
    fraktionskuerzel.anhaengen(vorgaenge.values())
    kurzfassung.anhaengen(list(vorgaenge.values()))
    kommende = [_eintrag(zeilen, vorgaenge) for zeilen in oben]
    return Inhalt(
        angesetzt=kommende[:ANGESETZT_OFFEN],
        weitere=kommende[ANGESETZT_OFFEN:],
        zuletzt=[_eintrag(zeilen, vorgaenge) for zeilen in unten],
        seite=blatt,
        anzahl=max(len(daten), zuordnung(body).anzahl.get(stadtteil.slug, 0)),
        orte=_orte(stadtteil, vorgaenge),
    )


def _eintrag(zeilen: Sequence[_Zeile], vorgaenge: Mapping[uuid.UUID, OParlPaper]) -> Eintrag:
    """Eintrag aus Vorgängen gleichen Titels: der mit Ergebnis vertritt die übrigen."""
    kennung, schritt = next((zeile for zeile in zeilen if zeile[1] is not None and zeile[1].result), zeilen[0])
    return Eintrag(
        vorgang=vorgaenge[kennung],
        zeitpunkt=schritt.date if schritt is not None else None,
        gremium=(schritt.organization_name or "") if schritt is not None else "",
        ergebnis=ergebnis(schritt.result) if schritt is not None else None,
        gleiche=len(zeilen),
    )


def _orte(stadtteil: Stadtteil, vorgaenge: Mapping[uuid.UUID, OParlPaper]) -> list[dict[str, Any]]:
    """Sichtbare Orte dieser Vorgänge, soweit sie im Stadtteil liegen, mit den Vorgängen dazu."""
    je_punkt: dict[tuple[float, float], dict[uuid.UUID, None]] = defaultdict(dict)
    for kennung, lat, lon in (
        PaperLocation.objects.filter(paper_id__in=list(vorgaenge))
        .exclude(status__in=PaperLocation.STATUS_UNSICHTBAR)
        .values_list("paper_id", "latitude", "longitude")
    ):
        je_punkt[(round(float(lat), 5), round(float(lon), 5))][kennung] = None
    return [
        {
            "at": list(punkt),
            "papers": [
                {
                    "title": vorgaenge[kennung].titel_oeffentlich or "Vorgang",
                    "url": reverse("insight_core:insight:paper_detail", args=[kennung]),
                }
                for kennung in kennungen
            ],
        }
        for punkt, kennungen in je_punkt.items()
        if stadtteil.enthaelt(*punkt)
    ]


# =============================================================================
# Bezirksvertretung
# =============================================================================


def _kern(name: str, kommune: str) -> frozenset[str]:
    """
    Wörter, die einen Bezirk ausmachen: „Bezirksvertretung 8 (Kalk)“ → {kalk}. Bleibt nichts, zählen die Ziffern
    („Stadtbezirk 1“), dann der Name der Kommune („Stadtbezirk Bonn“).
    """
    alle = {falte(wort) for wort in _woerter(name)} - _GREMIUM_WOERTER - {""}
    eigen = {falte(wort) for wort in _woerter(kommune)}
    ziffern = {wort for wort in alle if wort.isdigit()}
    return frozenset(alle - ziffern - eigen or ziffern or alle)


def bezirksgremium(body: OParlBody, stadtteil: Stadtteil) -> OParlOrganization | None:
    """Bezirksvertretung (oder Ortsbeirat) des Stadtteils: nach dem Stadtbezirk, sonst nach dem Stadtteil selbst."""
    kommune = body.get_display_name()
    kandidaten = [(gremium, _kern(gremium.name or "", kommune)) for gremium in _bezirksgremien(body)]
    for name in (stadtteil.bezirk, stadtteil.name):
        gesucht = _kern(name, kommune) if name else frozenset()
        passend = [(len(kern), gremium) for gremium, kern in kandidaten if gesucht and gesucht <= kern]
        if passend:
            return min(passend, key=lambda paar: (paar[0], paar[1].name or ""))[1]
    return None
