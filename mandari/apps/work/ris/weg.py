# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Weg einer Vorlage aus Sicht der eigenen Organisation (Issue #1855), eine Quelle für alle Ansichten.

Vorgangsseite der Recherche (``neu.vorgang``), Reiter „Beratungsverlauf“ der Sitzungsvorbereitung
(``apps.work.meetings.verlauf``), Fraktionssitzung (``apps.work.faction.sitzung``) und Schnittstelle
(``apps.work.abfragen``) lesen dieselben Stationen und nennen denselben Stand wie Insight:

- Beratungen aus ``hub.ris.selectors.consultation_history``, Stand-Satz und Zustände aus
  ``insight_core.services.paper_status``, verbundene Vorlagen und Berichte der Verwaltung aus
  ``insight_core.services.vorgang_weg``,
- neue Fassungen, Ergänzungen und Änderungsanträge, auch als Datei (``hub.ris.folgeberatung``),
- die Spur der Organisation: Position, Rede und Ergebnis je Beratung, die Fraktionssitzungen dazwischen und das eigene
  Dokument, aus dem die Vorlage wurde.

Positionen gibt es nur mit ``meetings.prepare``, Fraktionssitzungen nur, soweit die Person sie sehen darf
(``apps.work.faction.rueckfluss``). Gelesen wird nur.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any, Final

from django.urls import reverse
from django.utils import timezone

from hub.ris import folgeberatung
from hub.ris import selectors as ris
from insight_core.services import vorgang_weg
from insight_core.services.paper_status import PaperStatus, paper_status, verfahren

from . import fraktion

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.faction.rueckfluss import Fraktionsberatung
    from insight_core.models import OParlPaper

#: Arten der Stationen; die übrigen heißen wie in ``vorgang_weg`` (Stammvorlage, Folgevorlage, Antwort, Bericht, Lücke)
BERATUNG: Final = vorgang_weg.BERATUNG
FRAKTION: Final = "fraktion"
#: Neue Fassung als Datei an derselben Vorlage oder als verwandte Vorlage
FASSUNG: Final = "fassung"

#: Zustände einer Station als Wort; „beraten“ und ein unbekannter Termin sagen das Datum bzw. sein Fehlen
ZUSTAENDE: Final[dict[str, str]] = {
    "past": "beraten",
    "latest": "zuletzt beraten",
    "upcoming": "geplant",
    "cancelled": "Sitzung abgesagt",
    "undated": "Termin unbekannt",
    "expected": "voraussichtlich",
}


@dataclass(frozen=True)
class Station:
    """
    Eine Station auf dem Weg: Beratung eines Gremiums, Fraktionssitzung, verbundene Vorlage, neue Fassung, Bericht der
    Verwaltung oder benannte Lücke.
    """

    art: str
    titel: str
    wann: date | datetime | None = None
    #: Text statt eines Datums („Als Nächstes“, „offen“)
    datum_text: str = ""
    #: Das Datum ist nur voraussichtlich, die Quelle nennt noch keine Sitzung
    voraussichtlich: bool = False
    #: past, latest, upcoming, cancelled, undated, expected, open
    zustand: str = "past"
    #: „vertagt“, „verwiesen“, „abgesetzt“ oder „zurückgezogen“, wenn das Gremium nicht in der Sache entschieden hat
    sonderweg: str = ""
    detail: str = ""
    ergebnis: str = ""
    entscheidet: bool = False
    oeffentlich: bool = True
    #: Was die Station für frühere bedeutet („bezieht sich auf die frühere Fassung“)
    hinweis: str = ""
    #: Wortlaut der Verwaltung
    zitat: str = ""
    #: Vorlage, um die es geht (verbundene Vorlagen)
    vorlage_id: uuid.UUID | None = None
    sitzung_id: uuid.UUID | None = None
    punkt_id: uuid.UUID | None = None
    top: str = ""
    position: fraktion.Position | None = None
    beratung: Fraktionsberatung | None = None

    @property
    def zustand_text(self) -> str:
        """Zustand als Wort: der Sonderweg, sonst „beraten“, „geplant“ …; leer bei allem, was keine Beratung ist."""
        if self.art == BERATUNG or (self.art == FRAKTION and self.zustand == "upcoming"):
            return self.sonderweg or ZUSTAENDE.get(self.zustand, "")
        return ""


@dataclass(frozen=True)
class Eingebracht:
    """Anfang des Wegs: Datum, Art und antragstellende Fraktionen, dazu das eigene Dokument dahinter."""

    wann: date | None
    art: str
    von: str = ""
    dokument: fraktion.Dokument | None = None


@dataclass(frozen=True)
class Weg:
    """Weg einer Vorlage. ``verlauf`` sind die Beratungen, wie ``paper_status`` sie erwartet, ``stand`` der ganze Satz."""

    paper: OParlPaper
    verlauf: list[dict[str, Any]]
    status: PaperStatus
    stand: str
    eingebracht: Eingebracht | None
    stationen: list[Station]
    dokumente: list[fraktion.Dokument]

    @property
    def punkte(self) -> list[uuid.UUID]:
        """Tagesordnungspunkte, unter denen die Vorlage beraten wird."""
        return [eintrag["agenda_item"].pk for eintrag in self.verlauf if eintrag["agenda_item"] is not None]

    @property
    def mit_position(self) -> list[Station]:
        """Beratungen, zu denen die Organisation eine Position hat."""
        return [station for station in self.stationen if station.position is not None]


def _text(wert: object) -> str:
    return " ".join(str(wert or "").split())


def _zeitpunkt(wert: date | datetime | None) -> datetime | None:
    """Vergleichbarer Zeitpunkt; ein Tag ohne Uhrzeit zählt ab seinem Ende (die Fraktion berät vorher)."""
    if wert is None:
        return None
    if not isinstance(wert, datetime):
        wert = datetime.combine(wert, time.max)
    return wert if timezone.is_aware(wert) else timezone.make_aware(wert)


def _tag(wert: date | datetime) -> date:
    if isinstance(wert, datetime):
        return timezone.localdate(wert) if timezone.is_aware(wert) else wert.date()
    return wert


def _beratung(station: vorgang_weg.Station, positionen: Mapping[uuid.UUID, fraktion.Position]) -> Station:
    """Beratung eines Gremiums mit Zustand, Ergebnis und Position der Organisation."""
    eintrag: Mapping[str, Any] = station.bezug
    punkt, sitzung = eintrag["agenda_item"], eintrag["meeting"]
    ergebnis = _text(eintrag.get("result"))
    sonderweg = verfahren(ergebnis) if station.zustand in ("past", "latest") else ""
    hinweis = ""
    if punkt is not None and punkt.deleted and not ergebnis:
        hinweis = "Der Punkt steht nicht mehr auf der Tagesordnung."
    return Station(
        art=BERATUNG,
        titel=eintrag.get("organization_name") or "Gremium",
        wann=station.datum,
        voraussichtlich=not eintrag.get("date") and station.datum is not None,
        zustand=station.zustand,
        sonderweg=sonderweg,
        detail=station.detail,
        # „vertagt“ sagt schon der Sonderweg
        ergebnis="" if ergebnis.casefold() == sonderweg.casefold() else ergebnis,
        entscheidet=bool(eintrag.get("authoritative")),
        oeffentlich=eintrag.get("public", True) is not False,
        hinweis=hinweis,
        sitzung_id=sitzung.pk if sitzung is not None else None,
        punkt_id=punkt.pk if punkt is not None else None,
        top=_text(eintrag.get("agenda_number")),
        position=positionen.get(punkt.pk) if punkt is not None else None,
    )


def _sonstige(station: vorgang_weg.Station) -> Station:
    """Verbundene Vorlage, Antwort, Bericht der Verwaltung oder benannte Lücke, wie Insight sie nennt."""
    return Station(
        art=station.art,
        titel=station.titel,
        wann=station.datum,
        datum_text=station.datum_text,
        zustand=station.zustand,
        detail=station.detail,
        zitat=f"{station.zitat} {station.zitat_rest}".strip(),
        vorlage_id=getattr(station.bezug, "pk", None),
    )


def _mit_fassungen(stationen: list[Station], fassungen: Iterable[folgeberatung.Fassung]) -> list[Station]:
    """
    Neue Fassungen kennzeichnen (Folgevorlagen stehen schon da) bzw. ergänzen. Hat die Organisation nur vorher eine
    Position festgelegt, sagt die erste neue Fassung danach, dass diese sich auf die frühere bezieht.
    """
    liste = list(stationen)
    for fassung in fassungen:
        kennung = fassung.vorlage.pk if fassung.vorlage is not None else None
        stelle = next((i for i, s in enumerate(liste) if kennung is not None and s.vorlage_id == kennung), None)
        if stelle is None:
            titel = "Neue Fassung oder Ergänzung"
            neu = Station(art=FASSUNG, titel=titel, wann=fassung.tag, detail=fassung.name, vorlage_id=kennung)
            liste.insert(_stelle(liste, neu.wann), neu)
        else:
            liste[stelle] = replace(liste[stelle], art=FASSUNG)
    letzte = next((i for i in range(len(liste) - 1, -1, -1) if liste[i].position is not None), None)
    if letzte is None or (seit := liste[letzte].wann) is None:
        return liste
    for i, station in enumerate(liste):
        if station.art == FASSUNG and station.wann is not None and _tag(station.wann) > _tag(seit):
            satz = f"Die Position vom {_tag(seit):%d.%m.%Y} bezieht sich auf die frühere Fassung."
            liste[i] = replace(station, hinweis=satz)
            break
    return liste


def _stelle(liste: Sequence[Station], wann: date | datetime | None) -> int:
    """Stelle nach Datum: vor der ersten späteren Station und vor denen ohne Termin."""
    zeitpunkt = _zeitpunkt(wann)
    if zeitpunkt is None:
        return len(liste)
    for i, station in enumerate(liste):
        spaeter = _zeitpunkt(station.wann)
        if spaeter is None or spaeter > zeitpunkt:
            return i
    return len(liste)


def _fraktionssitzung(beratung: Fraktionsberatung) -> Station:
    return Station(
        art=FRAKTION,
        titel=beratung.sitzung,
        wann=beratung.beginn,
        zustand="upcoming" if beratung.steht_an else "past",
        detail=f"TOP {beratung.nummer}" if beratung.nummer else "",
        oeffentlich=not beratung.intern,
        top=beratung.nummer,
        beratung=beratung,
    )


def _eingebracht(paper: OParlPaper, dokumente: Iterable[fraktion.Dokument]) -> Eingebracht | None:
    """Datum, Art und Antragsteller laut RIS; das eigene Dokument, wenn die Vorlage daraus entstand."""
    from insight_core.services.vorgang_urheber import urheber_je_vorgang

    eigenes = next((d for d in dokumente if d.eingereicht), None)
    if paper.date is None and eigenes is None:
        return None
    urheber = urheber_je_vorgang([paper.pk]).get(paper.pk, [])
    von = ", ".join(u.anzeigename for u in urheber if u.anzeigename)
    return Eingebracht(wann=paper.date, art=paper.paper_type or "Vorlage", von=von, dokument=eigenes)


@dataclass(frozen=True)
class _Grundlage:
    """Was Insight über den Vorgang sagt, ohne die Spur der Organisation."""

    verlauf: list[dict[str, Any]]
    status: PaperStatus
    insight: vorgang_weg.WegDesVorgangs
    verbunden: dict[str, list[OParlPaper]]

    @property
    def stand(self) -> str:
        """Stand-Satz mit der Ergänzung der Vorgangsseite (Folge einer Verweisung, letzter Bericht der Verwaltung)."""
        return " ".join(satz for satz in (self.status.text, self.insight.nachsatz) if satz)


def _grundlage(paper: OParlPaper, jetzt: datetime, *, nur_oeffentlich: bool = False) -> _Grundlage:
    verlauf = ris.consultation_history(paper)
    if nur_oeffentlich:
        verlauf = [{**e, "result": None} if e["public"] is False else e for e in verlauf]
    verbunden = ris.related_public_papers(paper)
    status = paper_status(verlauf, jetzt)
    insight = vorgang_weg.weg_des_vorgangs(paper, verlauf, status, verbunden=verbunden, now=jetzt)
    return _Grundlage(verlauf=verlauf, status=status, insight=insight, verbunden=verbunden)


def stand_der_vorlage(paper: OParlPaper) -> str:
    """Nur der Stand-Satz (Kopf eines TOPs der Fraktionssitzung), ohne Positionen und Dokumente der Organisation."""
    return _grundlage(paper, timezone.now()).stand


def weg_der_vorlage(
    organization: Organization,
    paper: OParlPaper,
    *,
    membership: Membership | None = None,
    nur_oeffentlich: bool = False,
    jetzt: datetime | None = None,
) -> Weg:
    """
    Weg der Vorlage mit der Spur der Organisation. ``membership`` ist die Person, für die er entsteht: Positionen mit
    „Sitzungen vorbereiten“, Fraktionssitzungen und Dokumente, soweit sie sie sehen darf. ``nur_oeffentlich`` lässt
    Nichtöffentliches weg (Schnittstelle): Ergebnis und Position nichtöffentlicher Punkte, interne TOPs der Fraktion.
    """
    from apps.work.faction.rueckfluss import beratungen_der_fraktion

    grundlage = _grundlage(paper, jetzt or timezone.now(), nur_oeffentlich=nur_oeffentlich)
    verlauf = grundlage.verlauf
    positionen: dict[uuid.UUID, fraktion.Position] = {}
    if fraktion.darf(membership, "meetings.prepare"):
        punkte = [
            e["agenda_item"].pk for e in verlauf if e["agenda_item"] and not (nur_oeffentlich and not e["public"])
        ]
        positionen = fraktion.positionen(organization, punkte)
    stationen = [
        _beratung(station, positionen) if station.art == BERATUNG else _sonstige(station)
        for station in grundlage.insight.stationen
        if station.art != vorgang_weg.VORLAGE
    ]
    if paper.date is not None:
        fassungen = folgeberatung.fassungen(paper, paper.date, verbunden=grundlage.verbunden)
        stationen = _mit_fassungen(stationen, fassungen)
    alle_punkte = [e["agenda_item"].pk for e in verlauf if e["agenda_item"] is not None]
    for beratung in beratungen_der_fraktion(membership, paper, alle_punkte):
        if not (nur_oeffentlich and beratung.intern):
            stationen.insert(_stelle(stationen, beratung.beginn), _fraktionssitzung(beratung))
    dokumente = fraktion.dokumente_zu_vorlagen(organization, membership, [paper.pk]).get(paper.pk, [])
    return Weg(
        paper=paper,
        verlauf=verlauf,
        status=grundlage.status,
        stand=grundlage.stand,
        eingebracht=_eingebracht(paper, dokumente),
        stationen=stationen,
        dokumente=dokumente,
    )


def seite(organization: Organization, station: Station) -> str:
    """Adresse der Station in der Recherche: die Sitzung bzw. die verbundene Vorlage, bei der Fraktion deren TOP."""
    slug = organization.slug
    if station.beratung is not None:
        return station.beratung.url
    if station.sitzung_id is not None:
        return reverse("work:ris_meeting_detail", kwargs={"org_slug": slug, "meeting_id": station.sitzung_id})
    if station.vorlage_id is not None:
        return reverse("work:ris_paper_detail", kwargs={"org_slug": slug, "paper_id": station.vorlage_id})
    return ""


def vorbereitung(organization: Organization, station: Station) -> str:
    """Adresse der Vorbereitung dieser Beratung, mit dem TOP; leer ohne Sitzung."""
    if station.sitzung_id is None:
        return ""
    adresse = reverse("work:meeting_prepare", kwargs={"org_slug": organization.slug, "meeting_id": station.sitzung_id})
    return f"{adresse}#top-{station.punkt_id}" if station.punkt_id is not None else adresse
