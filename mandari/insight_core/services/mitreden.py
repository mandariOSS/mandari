# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitreden im Bürgerportal (Issue #2034): wo man in einer Sitzung fragen und wie man eine Anregung einreichen kann.

- ``ist_fragestunde``: Ist der Tagesordnungspunkt eine Einwohnerfragestunde? Einzelne Einwohnerfragen und Fragestunden
  nur für Ratsmitglieder sind keine.
- ``stand``: Gremien, in denen die Einwohnerfragestunde üblich ist, gezählt an den Tagesordnungen der letzten 24
  Monate, und ob eine angesetzt ist. Vorberechnet (``schedules.fragestunden_zaehlen``), damit andere Seiten nicht selbst rechnen.
- ``termine`` und ``der_sitzung``: Einwohnerfragestunden angesetzter Sitzungen. Steht die Tagesordnung fest, gilt nur sie; vorher
  sagt mandari „in der Regel“.
- ``anregungsweg``: Recht auf Anregungen und Beschwerden nach dem Kommunalrecht des Landes, nur wo der Wortlaut des
  Gesetzes geprüft ist (Nordrhein-Westfalen und Niedersachsen, Stand Dezember 2026).

Die Texte nennen Wege und fordern zu nichts auf. Wer fragen darf, regelt die Geschäftsordnung; das steht auf der Seite.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from hub.ris import selectors as ris_selectors

from ..models import OParlBody, OParlMeeting

# =============================================================================
# Einwohnerfragestunde erkennen
# =============================================================================

#: Grobe Vorauswahl in der Datenbank, die Entscheidung trifft ``ist_fragestunde``
VORAUSWAHL: Final = r"(einwohn|bürger|zuhörer).*(frage|sprech)|frage.*(einwohn|bürger|zuhörer)"

_WER: Final = r"(?:einwohn|bürger(?!meister)|zuhörer)\w*"
_INNEN_RE: Final = re.compile(r"\s?[*:_/·-]+\s?innen")
_NUMMER_RE: Final = re.compile(r"^(?:top\s*)?\d+[.)]?\s+")
_FRAGESTUNDE_RE: Final = re.compile(
    r"^(?:durchführung einer |(?:mündliche|schriftliche|öffentliche|allgemeine|offene) )?(?:"
    # „Einwohnerfragestunde (maximal 30 Minuten)“, nicht „Einwohnerfragestunde: Zukunft der Kita“
    r"(?:einwohner|bürger)(?:innen)?[- ]?(?:fragestunde|fragezeit|sprechzeit)"
    r"(?:$|\s?[(/]|\s(?:gem|nach\s§|öffentlich|im\s|für\s)|\s?[-–]\s?(?:keine|nach\s|unbesetzt))"
    rf"|fragestunde (?:für|der|des|von|mit) [^:]*{_WER}"
    rf"|(?:an)?fragen(?: und anregungen)? (?:von|der|aus der) {_WER}(?: und {_WER})?(?:$|\s(?:gem|nach)|\s?\()"
    r")"
)


def ist_fragestunde(titel: str | None) -> bool:
    """Ist der Tagesordnungspunkt eine Einwohnerfragestunde („Fragestunde für Einwohnerinnen und Einwohner“)?"""
    text = _INNEN_RE.sub("innen", " ".join((titel or "").split()).casefold())
    return bool(_FRAGESTUNDE_RE.search(_NUMMER_RE.sub("", text)))


# =============================================================================
# Regel je Gremium
# =============================================================================

ZEITRAUM_MONATE: Final = 24
_ZEITRAUM: Final = timedelta(days=731)
#: Üblich ist die Fragestunde ab so vielen Sitzungen mit Tagesordnung und in diesem Anteil davon
MIN_SITZUNGEN: Final = 3
ANTEIL: Final = 0.75
#: Ein Gremium ohne Sitzung in dieser Zeit zählt nicht mehr (alte Wahlperiode)
_AKTIV: Final = timedelta(days=365)
#: Der Zeitplan rechnet alle sechs Stunden; fällt er aus, gilt die Zählung noch so lange (Sekunden)
CACHE_SEKUNDEN: Final = 24 * 3600
_CACHE_FASSUNG: Final = 1


def _schluessel(body_id: Any) -> str:
    return f"insight:mitreden:{_CACHE_FASSUNG}:{body_id}"


@dataclass(frozen=True)
class Stand:
    """
    Vorberechnetes je Kommune: Gremien mit üblicher Einwohnerfragestunde und der Beginn der letzten angesetzten
    Sitzung, auf deren Tagesordnung eine steht.
    """

    gremien: frozenset[uuid.UUID] = frozenset()
    fest_bis: datetime | None = None

    def hat_fragestunden(self, jetzt: datetime) -> bool:
        return bool(self.gremien) or (self.fest_bis is not None and self.fest_bis > jetzt)


def berechnen(body: OParlBody, jetzt: datetime | None = None) -> Stand:
    """Gremien mit üblicher Einwohnerfragestunde zählen, angesetzte suchen und beides zwischenspeichern."""
    jetzt = jetzt or timezone.now()
    sitzungen = ris_selectors.public_meetings([body]).filter(
        start__gte=jetzt - _ZEITRAUM, start__lt=jetzt, cancelled=False
    )
    je_gremium: dict[uuid.UUID, dict[uuid.UUID, datetime]] = defaultdict(dict)
    zeilen = ris_selectors.with_public_agenda(sitzungen).filter(organizations__isnull=False)
    for sitzung, gremium, beginn in zeilen.order_by().values_list("pk", "organizations", "start"):
        if beginn is not None:  # immer, der Filter verlangt einen Beginn
            je_gremium[gremium][sitzung] = beginn
    mit = {
        punkt.meeting_id
        for punkt in ris_selectors.public_agenda_items_titled(sitzungen, VORAUSWAHL)
        if ist_fragestunde(punkt.name)
    }
    ueblich = {
        gremium
        for gremium, beginne in je_gremium.items()
        if len(beginne) >= MIN_SITZUNGEN
        and len(mit & beginne.keys()) >= ANTEIL * len(beginne)
        and max(beginne.values()) >= jetzt - _AKTIV
    }
    bestehende = ris_selectors.public_organizations([body]).filter(pk__in=ueblich)
    beginne_fest = [termin.sitzung.start for termin in termine(_kommende(body, jetzt), frozenset(), jetzt)]
    ergebnis = Stand(
        gremien=frozenset(bestehende.values_list("pk", flat=True)),
        fest_bis=max((beginn for beginn in beginne_fest if beginn is not None), default=None),
    )
    werte = {
        "gremien": sorted(str(gremium) for gremium in ergebnis.gremien),
        "fest_bis": ergebnis.fest_bis.isoformat() if ergebnis.fest_bis else "",
    }
    cache.set(_schluessel(body.pk), werte, CACHE_SEKUNDEN)
    return ergebnis


def stand(body: OParlBody, *, rechnen: bool = True) -> Stand:
    """
    Vorberechneter Stand der Kommune. Mit ``rechnen=False`` (Hinweise auf anderen Seiten) ohne Zwischenspeicher leer,
    statt deren Aufruf aufzuhalten.
    """
    werte = cache.get(_schluessel(body.pk))
    if isinstance(werte, dict):
        fest_bis = werte["fest_bis"]
        return Stand(
            gremien=frozenset(uuid.UUID(wert) for wert in werte["gremien"]),
            fest_bis=datetime.fromisoformat(fest_bis) if fest_bis else None,
        )
    return berechnen(body) if rechnen else Stand()


def vorberechnen() -> int:
    """Zählung aller gelisteten Kommunen erneuern (Zeitplan); Rückgabe: Zahl der Kommunen."""
    anzahl = 0
    for body in ris_selectors.listed_bodies():
        berechnen(body)
        anzahl += 1
    return anzahl


# =============================================================================
# Angesetzte Sitzungen
# =============================================================================

#: Vorschau: so weit voraus
VORSCHAU: Final = timedelta(days=120)


@dataclass(frozen=True)
class Fragestunde:
    """
    Einwohnerfragestunde einer angesetzten Sitzung: ``fest`` heißt, sie steht auf der veröffentlichten Tagesordnung
    (dann mit ``nummer`` und ``punkt_id``), sonst ist sie in dem Gremium üblich.
    """

    fest: bool
    nummer: str = ""
    punkt_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Termin:
    """Eine angesetzte Sitzung mit Einwohnerfragestunde."""

    sitzung: OParlMeeting
    gremium: str
    fragestunde: Fragestunde


def _ueblich(sitzung: OParlMeeting, gremien: frozenset[uuid.UUID]) -> bool:
    """Üblich nur, wenn es für alle beteiligten Gremien gilt (gemeinsame Sitzungen)."""
    beteiligte = [gremium.pk for gremium in sitzung.organizations.all()]
    return bool(beteiligte) and gremien.issuperset(beteiligte)


def _aus_punkten(punkte: Iterable[Any]) -> Fragestunde | None:
    """Einwohnerfragestunde aus den öffentlichen Punkten einer Tagesordnung, bei mehreren die erste."""
    for punkt in punkte:
        if punkt.public and ist_fragestunde(punkt.name):
            return Fragestunde(fest=True, nummer=(punkt.number or "").strip(), punkt_id=punkt.pk)
    return None


def _angesetzt(sitzung: OParlMeeting, jetzt: datetime) -> bool:
    return bool(sitzung.start and sitzung.start > jetzt and not sitzung.cancelled and not sitzung.deleted)


def _kommende(body: OParlBody, jetzt: datetime) -> list[OParlMeeting]:
    """Angesetzte Sitzungen der Vorschau mit ihren Gremien."""
    kommende = ris_selectors.public_upcoming_meetings([body], since=jetzt).filter(start__lte=jetzt + VORSCHAU)
    return list(kommende.prefetch_related("organizations"))


def termine(
    sitzungen: Sequence[OParlMeeting], gremien: frozenset[uuid.UUID], jetzt: datetime | None = None
) -> list[Termin]:
    """
    Angesetzte Sitzungen mit Einwohnerfragestunde in der übergebenen Reihenfolge. Zwei Abfragen; die Gremien der
    Sitzungen müssen vorgeladen sein.
    """
    jetzt = jetzt or timezone.now()
    kommende = [sitzung for sitzung in sitzungen if _angesetzt(sitzung, jetzt)]
    if not kommende:
        return []
    bestand = ris_selectors.existing_meetings_by_ids([sitzung.pk for sitzung in kommende])
    je_sitzung: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for punkt in ris_selectors.public_agenda_items_titled(bestand, VORAUSWAHL):
        je_sitzung[punkt.meeting_id].append(punkt)
    # Auch eine Tagesordnung nur aus nichtöffentlichen Punkten liegt vor: dann gilt sie, nicht die Regel
    mit_tagesordnung = set(ris_selectors.with_agenda(bestand).values_list("pk", flat=True))
    gefunden = []
    for sitzung in kommende:
        fragestunde = _aus_punkten(je_sitzung.get(sitzung.pk, ()))
        if fragestunde is None and sitzung.pk not in mit_tagesordnung and _ueblich(sitzung, gremien):
            fragestunde = Fragestunde(fest=False)
        if fragestunde is not None:
            gefunden.append(Termin(sitzung, sitzung.get_display_name(), fragestunde))
    return gefunden


def der_sitzung(sitzung: OParlMeeting, punkte: Sequence[Any], jetzt: datetime | None = None) -> Fragestunde | None:
    """Für die Sitzungsseite: aus der dort schon geladenen Tagesordnung, ohne eigene Rechnung."""
    if not _angesetzt(sitzung, jetzt or timezone.now()):
        return None
    if punkte:
        return _aus_punkten(punkte)
    return Fragestunde(fest=False) if _ueblich(sitzung, stand(sitzung.body, rechnen=False).gremien) else None


# =============================================================================
# Anregungen und Beschwerden
# =============================================================================

_GO_NRW: Final = (
    "https://recht.nrw.de/lrgv/gesetz/"
    "01012026-gemeindeordnung-fuer-das-land-nordrhein-westfalen-bekanntmachung-der/#ss-24-anregungen-und-beschwerden"
)
_KRO_NRW: Final = (
    "https://recht.nrw.de/lrgv/gesetz/"
    "01112025-kreisordnung-fuer-das-land-nordrhein-westfalen-bekanntmachung-der-neufassung/"
    "#ss-21-anregungen-und-beschwerden"
)
_NKOMVG: Final = "https://voris.wolterskluwer-online.de/browse/document/4eae4e2d-9510-3546-8f74-eef2ae18b49b"

#: Kreise mit eigenem Namen der Vertretung (Städteregionstag, Regionsversammlung): ohne geprüften Text
_OHNE_TEXT: Final = frozenset({"05334", "03241"})


@dataclass(frozen=True)
class Anregungsweg:
    """Weg für Anregungen und Beschwerden: Text nach dem Gesetz, Name der Norm und ihre amtliche Fundstelle."""

    text: str
    norm: str
    quelle: str


def anregungsweg(body: OParlBody) -> Anregungsweg | None:
    """
    Recht auf Anregungen und Beschwerden nach dem Gemeindeschlüssel: 8 Stellen Gemeinde, 5 Stellen Kreis. ``None`` für
    andere Körperschaften und Länder, deren Regelung nicht geprüft ist.
    """
    ags = (body.ags or "").strip()
    if len(ags) not in (5, 8) or not ags.isdecimal() or ags in _OHNE_TEXT:
        return None
    kreis = len(ags) == 5
    if ags.startswith("05"):
        # § 24 Abs. 1 GO NRW, § 21 Abs. 1 KrO NRW; Bezirksvertretungen gibt es nur in kreisfreien Städten
        an = "den Kreistag" if kreis else "den Rat oder die Bezirksvertretung" if ags.endswith("000") else "den Rat"
        wo = "im Kreis" if kreis else "in der Gemeinde"
        return Anregungsweg(
            f"Wer seit mindestens drei Monaten {wo} wohnt, kann sich mit Anregungen oder Beschwerden an {an} wenden, "
            "allein oder gemeinsam mit anderen. Textform genügt, zum Beispiel eine E-Mail. Über die Stellungnahme "
            "dazu werden Sie unterrichtet. Einzelheiten regelt die Hauptsatzung.",
            "§ 21 Kreisordnung NRW" if kreis else "§ 24 Gemeindeordnung NRW",
            _KRO_NRW if kreis else _GO_NRW,
        )
    if ags.startswith("03"):
        # § 34 NKomVG
        return Anregungsweg(
            f"Jede Person kann sich schriftlich mit Anregungen und Beschwerden an den {'Kreistag' if kreis else 'Rat'} "
            "wenden, allein oder gemeinsam mit anderen. Sie werden darüber informiert, wie Ihre Eingabe behandelt "
            "wurde. Einzelheiten regelt die Hauptsatzung.",
            "§ 34 Niedersächsisches Kommunalverfassungsgesetz",
            _NKOMVG,
        )
    return None


# =============================================================================
# Seite und Hinweise
# =============================================================================

#: So viele Sitzungen nennt die Seite
TERMINE_HOECHSTENS: Final = 10


def adresse(body: OParlBody | None, jetzt: datetime | None = None) -> str:
    """Adresse der Seite „Mitreden“; leer, wenn die Kommune keine hat. Rechnet nicht selbst."""
    if body is None or not body.slug:
        return ""
    if anregungsweg(body) is None and not stand(body, rechnen=False).hat_fragestunden(jetzt or timezone.now()):
        return ""
    return reverse("insight_core:insight:portal_participation", kwargs={"slug": body.slug})


@dataclass(frozen=True)
class Seite:
    """Inhalt der Seite „Mitreden“: angesetzte Sitzungen mit Fragestunde, Gremien mit üblicher und der Weg für Anregungen."""

    termine: list[Termin]
    gremien: list[Any]
    anregung: Anregungsweg | None

    @property
    def fragestunden(self) -> bool:
        return bool(self.termine or self.gremien)


def seite(body: OParlBody, jetzt: datetime | None = None) -> Seite | None:
    """Inhalt der Seite, ``None`` ohne jede Angabe."""
    jetzt = jetzt or timezone.now()
    ueblich = stand(body).gremien
    gremien = (
        list(ris_selectors.public_organizations([body]).filter(pk__in=ueblich).order_by("name")) if ueblich else []
    )
    angesetzt = termine(_kommende(body, jetzt), ueblich, jetzt)
    inhalt = Seite(angesetzt[:TERMINE_HOECHSTENS], gremien, anregungsweg(body))
    return inhalt if inhalt.fragestunden or inhalt.anregung else None


@dataclass(frozen=True)
class Hinweis:
    """Hinweis auf einer anderen Seite: Weg zur Seite „Mitreden“ und die angesetzten Sitzungen mit Fragestunde."""

    adresse: str
    termine: list[Termin] = field(default_factory=list)


def am_vorgang(
    body: OParlBody, verlauf: Iterable[Mapping[str, Any]], *, offen: bool, jetzt: datetime | None = None
) -> Hinweis | None:
    """
    Hinweis für einen offenen Vorgang oder einen mit angesetzter öffentlicher Beratung, sonst ``None``. ``verlauf`` ist
    der Beratungsverlauf aus ``hub.ris.selectors.consultation_history`` mit vorgeladenen Gremien.
    """
    jetzt = jetzt or timezone.now()
    kommende = {
        eintrag["meeting"].pk: eintrag["meeting"]
        for eintrag in verlauf
        if eintrag.get("meeting") is not None
        and eintrag.get("public") is not False
        and _angesetzt(eintrag["meeting"], jetzt)
    }
    if not (offen or kommende):
        return None
    ziel = adresse(body, jetzt)
    if not ziel:
        return None
    return Hinweis(ziel, termine(list(kommende.values()), stand(body, rechnen=False).gremien, jetzt))


def am_gremium(
    body: OParlBody, gremium: uuid.UUID, sitzungen: Sequence[OParlMeeting], jetzt: datetime | None = None
) -> Hinweis | None:
    """
    Hinweis zu den nächsten Sitzungen eines Gremiums mit vorgeladenen Gremien. Ohne ``termine`` gilt „in der Regel“ für
    alle; ``None``, wenn keine Fragestunde ansteht und keine üblich ist.
    """
    jetzt = jetzt or timezone.now()
    ueblich = stand(body, rechnen=False).gremien
    gefunden = termine(sitzungen, ueblich, jetzt)
    immer = (
        gremium in ueblich
        and len(gefunden) == len(sitzungen)
        and not any(termin.fragestunde.fest for termin in gefunden)
    )
    ziel = adresse(body, jetzt)
    if not ziel or not (gefunden or immer):
        return None
    return Hinweis(ziel, [] if immer else gefunden)
