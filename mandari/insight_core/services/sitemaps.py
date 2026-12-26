# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitemaps des Bürgerportals (Issue #914): die öffentlichen Vorgänge und Sitzungen der gelisteten Kommunen, die etwas zu
bieten haben (Issue #1145, ``indexierung.vorgaenge_mit_inhalt``, ``indexierung.sitzungen_mit_inhalt``). Suchmaschinen
rufen je Tag nur wenige Hundert Seiten ab; die Sitemap nennt ihnen die, für die sich das lohnt.

Je Kommune gibt es eine Grund-Sitemap (Stadtseite und ihre Listen, Gremien, Personen mit laufender Mitgliedschaft,
Ratsfragen) und für Vorgänge und Sitzungen nummerierte Dateien mit höchstens ``EINTRAEGE_JE_DATEI`` Adressen:
``/sitemap-insight-<slug>-vorgaenge-<n>.xml``. Alle Pfade beginnen mit ``/sitemap-insight-``; nur dieser Präfix
geht in der Produktion an Django.

Die Dateien teilen den Bestand in der Reihenfolge des Eingangs (``created_at``, dann ``id``) auf: Neue Einträge
landen meist in der letzten Datei; bekommt ein älterer Vorgang Text, rückt er an seine Stelle. Der Container hat wenig
Speicher, deshalb lesen alle Abfragen nur die nötigen Spalten (``values_list``) und laufen über ``iterator``.

Vorberechnet (Issues #1259, #1934): Aufteilung und Einträge lesen den ganzen Bestand einer Kommune, in Produktion bis
zu 30 Sekunden. Deshalb rechnet der Zeitplan ``insight_core.schedules.sitemap_aufteilen`` beides im Worker vor, je
Kommune und Art in einem Durchgang, und speichert es (``SitemapAufteilung`` für den Index, ``SitemapDatei`` je Datei),
neu, sobald es älter als ``ERNEUERN_NACH`` ist. Index und Dateien lesen nur die gespeicherten Werte, mit oder ohne
Cache. Geschrieben wird eine Datei nur, wenn sich ihre Einträge geändert haben. Was seit der Berechnung
zurückgenommen wurde, lässt der Abruf weg (``_zurueckgenommen``). Fehlt eine Aufteilung (neu gelistete
Kommune, geänderte Dateigröße) oder ist sie älter als ``HOECHSTENS_ALT`` (kein Worker), rechnet der Index sie selbst,
aber höchstens ``INDEX_RECHENZEIT_SEKUNDEN`` je Abruf; was dann noch fehlt, erscheint nach dem nächsten Lauf des
Zeitplans.

Vorlagen mit Personenbezug nach Art oder Titel (Issue #1560) sortiert Python aus, nach der Auswahl der Datenbank: Zehn
Textmuster über jeden Vorgang der Kommune kosteten dort mehr als alles andere zusammen.

``lastmod`` ist nur ein glaubhafter Änderungszeitpunkt (``aenderungszeitpunkt``, Issue #939): Manche Quellen tragen
statt des echten Werts einen Ersatzwert ein (Bonn: 1999-12-31 bei fast allen Vorgängen), und solche Angaben schwächen
bei Suchmaschinen das Vertrauen in alle ``lastmod`` der Domain. Ohne glaubhaften Zeitpunkt fehlt ``lastmod``.

``priority`` und ``changefreq`` gewichten die Stadtseite einer Kommune vor ihren Listen und diese vor den einzelnen
Vorgängen und Sitzungen; ältere Einträge (Datum bzw. Termin vor mehr als ``AKTUELL``) stehen am Ende. Google wertet
beide Angaben nicht aus, andere Suchmaschinen schwach; den Ausschlag geben die Links auf die Stadtseite (Brotkrumen
jeder Detailseite). Die Angaben widersprechen dem aber wenigstens nicht mehr: Vorher trug jede Sitzung von 2021 eine
höhere Priorität als die Listen.

Das gilt auch für die Stadtseite und die Grund-Sitemap im Index: Sie tragen die jüngste glaubhafte Änderung der
Vorgänge und Sitzungen der Kommune (``aenderung_der_kommune``, ``juengste_aenderung``), nicht den letzten Abgleich.
Der Abgleich läuft mehrmals am Tag, auch wenn sich nichts geändert hat; ein ``lastmod``, das jedes Mal mitläuft,
sagt Suchmaschinen nichts über den Inhalt.
"""

from __future__ import annotations

import hashlib
import time
import uuid
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Any

from django.db import connection, transaction
from django.db.models import Case, DateTimeField, F, Q, QuerySet, When
from django.utils import timezone
from django.utils.dateparse import parse_datetime

#: Höchstens so viele Adressen je Datei (das Protokoll erlaubt 50.000; kleinere Dateien antworten schneller)
EINTRAEGE_JE_DATEI = 10_000
#: Älter als das rechnet der Zeitplan eine gespeicherte Aufteilung samt Einträgen neu, also einmal am Tag: So lange
#: dürfen Suchmaschinen und Zwischenspeicher auch die Antworten halten. Neue Seiten meldet IndexNow sofort
ERNEUERN_NACH = timedelta(hours=24)
#: Älter als das gilt eine Aufteilung als liegen geblieben (läuft kein Worker?): Der Index rechnet sie dann selbst
HOECHSTENS_ALT = timedelta(hours=48)
#: So lange darf der Index je Abruf selbst rechnen; den Rest übernimmt der Zeitplan
INDEX_RECHENZEIT_SEKUNDEN = 5.0
#: So lange rechnet ein Lauf des Zeitplans höchstens (Zeitgrenze der Warteschlange ``default``: 5 Minuten); was
#: offen bleibt, kommt im nächsten Lauf zuerst
ZEITPLAN_RECHENZEIT_SEKUNDEN = 240.0
#: Um so viel früher als die Berechnung beginnt die Suche nach Rücknahmen: Der Ingestor setzt den Zeitpunkt der Markierung
#: vor dem Schreiben, die Berechnung kann den Vorgang also noch gesehen haben
RUECKNAHME_SPIELRAUM = timedelta(hours=1)
#: Aktuell ist ein Vorgang bzw. eine Sitzung, deren Datum bzw. Termin höchstens so weit zurückliegt; Künftiges auch
AKTUELL = timedelta(days=365)
#: Gremien, Personen und Ratsfragen der Grund-Sitemap: je höchstens so viele
GRUND_HOECHSTENS = 5_000
#: Reihenfolge der Aufteilung: Eingang, dann Kennung (eindeutig, stabil)
REIHENFOLGE = ("created_at", "id")

#: Frühester glaubhafter Änderungszeitpunkt. Ältere Werte sind Ersatzwerte der Quelle, keine Änderungen: Bonn trägt
#: 1999-12-31 bei fast allen Vorgängen ein (Issue #939). Grenze in UTC, also liegt auch ein Ersatzwert
#: „2000-01-01 00:00“ deutscher Zeit davor.
FRUEHESTE_AENDERUNG = datetime(2000, 1, 1, tzinfo=UTC)
#: So weit darf ein Änderungszeitpunkt in der Zukunft liegen (abweichende Uhren und Zeitzonen der Quellen); was
#: später liegt, ist kein glaubhafter Änderungszeitpunkt
ZUKUNFT_SPIELRAUM = timedelta(days=1)
#: Änderungszeitpunkt der RIS-Objekte laut Quelle, in dieser Reihenfolge. Nicht ``updated_at``: Der Abgleich setzt
#: es bei jedem Lauf neu, auch wenn sich nichts geändert hat (Upsert im Ingestor mit ``updated_at = now()``).
RIS_ZEITPUNKTE = ("oparl_modified", "oparl_created")
#: Änderungszeitpunkt der Ratsfragen: ``updated_at`` ändert sich nur mit der Seite (Freischalten, Antwort,
#: Freischalten der Antwort, Bearbeitung); die Erinnerung an das Ratsmitglied schreibt es nicht.
FRAGE_ZEITPUNKTE = ("updated_at",)


def ist_aktuell(datum: date | datetime | None, jetzt: datetime) -> bool:
    """Liegt das Datum (Vorgang) bzw. der Termin (Sitzung) höchstens ``AKTUELL`` zurück oder in der Zukunft?"""
    if datum is None:
        return False
    grenze = jetzt - AKTUELL
    if isinstance(datum, datetime):
        return (datum.replace(tzinfo=UTC) if timezone.is_naive(datum) else datum) >= grenze
    return datum >= grenze.date()


@dataclass(frozen=True)
class Art:
    """Eine aufgeteilte Art: Vorgänge oder Sitzungen, mit ``changefreq`` und ``priority`` aktueller und älterer Einträge."""

    kennung: str
    pfad: str
    #: Feld mit dem Datum des Vorgangs bzw. dem Termin der Sitzung (``ist_aktuell``)
    datumsfeld: str
    aktuell: tuple[str, str]
    aelter: tuple[str, str] = ("yearly", "0.3")

    def bestand(self, body_id: Any) -> QuerySet[Any]:
        """Nicht gelöschte Vorgänge bzw. Sitzungen der Kommune, aus der Lese-Fassade (Issue #1593)."""
        from hub.ris import selectors as ris_selectors

        if self.kennung == "vorgaenge":
            return ris_selectors.public_papers([body_id])
        return ris_selectors.public_meetings([body_id])

    def angaben(self, datum: date | datetime | None, jetzt: datetime) -> tuple[str, str]:
        """``changefreq`` und ``priority`` eines Eintrags nach seinem Datum bzw. Termin."""
        return self.aktuell if ist_aktuell(datum, jetzt) else self.aelter


ARTEN: dict[str, Art] = {
    "vorgaenge": Art("vorgaenge", "/insight/vorgaenge/", "date", ("monthly", "0.6")),
    "sitzungen": Art("sitzungen", "/insight/termine/", "start", ("weekly", "0.6")),
}


@dataclass(frozen=True)
class Datei:
    """Eine nummerierte Sitemap-Datei im Index."""

    art: Art
    seite: int
    eintraege: int
    lastmod: datetime | None


def aenderungszeitpunkt(felder: tuple[str, ...] = RIS_ZEITPUNKTE, *, jetzt: datetime | None = None) -> Case:
    """
    Glaubhafter Änderungszeitpunkt als Datenbank-Ausdruck (Issue #939): das erste der ``felder``, dessen Wert
    zwischen ``FRUEHESTE_AENDERUNG`` und ``jetzt`` plus ``ZUKUNFT_SPIELRAUM`` liegt, sonst ``NULL`` – dann trägt
    der Eintrag kein ``lastmod``.

    Die Datenbank wertet ihn je Zeile aus: Die Abfragen lesen weiter nur Kennung und Zeitpunkt, und die Aufteilung
    bildet daraus die letzte Änderung je Datei.
    """
    obergrenze = (jetzt or timezone.now()) + ZUKUNFT_SPIELRAUM
    return Case(
        *(
            When(Q(**{f"{feld}__gte": FRUEHESTE_AENDERUNG, f"{feld}__lte": obergrenze}), then=F(feld))
            for feld in felder
        ),
        default=None,
        output_field=DateTimeField(),
    )


def _bestand(art: Art, body_id: Any) -> QuerySet[Any]:
    from .indexierung import sitzungen_mit_inhalt, vorgaenge_mit_inhalt

    auswahl = vorgaenge_mit_inhalt if art.kennung == "vorgaenge" else sitzungen_mit_inhalt
    return auswahl(art.bestand(body_id), timezone.now())


#: Ein Eintrag: Kennung, letzte glaubhafte Änderung, Datum des Vorgangs bzw. Termin der Sitzung
Eintrag = tuple[Any, datetime | None, date | datetime | None]


def _alle_eintraege(art: Art, body_id: Any) -> Iterator[Eintrag]:
    """Alle Einträge einer Kommune in der Reihenfolge der Aufteilung: eine Abfrage über den Bestand, gestreamt."""
    from .personenbezug import grund_nach_art

    vorgaenge = art.kennung == "vorgaenge"
    worte = ("paper_type", "name") if vorgaenge else ()
    zeilen = (
        _bestand(art, body_id)
        .order_by(*REIHENFOLGE)
        .values_list("id", aenderungszeitpunkt(), art.datumsfeld, *worte)
        .iterator(chunk_size=2_000)
    )
    for kennung, geaendert, datum, *angaben in zeilen:
        # Vorlagen mit kritischem Personenbezug tragen ``noindex`` und stehen nicht in der Sitemap (Issue #1560)
        if vorgaenge and grund_nach_art(*angaben):
            continue
        yield kennung, geaendert, datum


def _packen(eintraege: Iterable[Eintrag]) -> bytes:
    """Einträge einer Datei als gepackter Text, je Zeile Kennung, letzte Änderung und Datum (ISO 8601 oder leer)."""
    zeilen = (
        f"{kennung.hex} {geaendert.isoformat() if geaendert else ''} {datum.isoformat() if datum else ''}"
        for kennung, geaendert, datum in eintraege
    )
    return zlib.compress("\n".join(zeilen).encode())


def _auspacken(inhalt: bytes) -> Iterator[Eintrag]:
    for zeile in zlib.decompress(inhalt).decode().splitlines():
        kennung, geaendert, datum = zeile.split(" ")
        yield (
            uuid.UUID(kennung),
            datetime.fromisoformat(geaendert) if geaendert else None,
            (datetime.fromisoformat(datum) if "T" in datum else date.fromisoformat(datum)) if datum else None,
        )


def _zeitpunkt(wert: str | None) -> datetime | None:
    """Gespeicherter Zeitpunkt (ISO 8601); ohne Zeitzone gilt UTC."""
    if wert is None:
        return None
    zeitpunkt = parse_datetime(str(wert))
    if zeitpunkt is not None and timezone.is_naive(zeitpunkt):
        zeitpunkt = zeitpunkt.replace(tzinfo=UTC)
    return zeitpunkt


def _gespeichert(dateien: list[Datei]) -> list[list[Any]]:
    """Dateien als JSON: je Datei Seite, Zahl der Einträge und letzte Änderung (ISO 8601 oder ``None``)."""
    return [[d.seite, d.eintraege, d.lastmod.isoformat() if d.lastmod else None] for d in dateien]


def _aus_gespeichertem(art: Art, werte: Any) -> list[Datei]:
    return [
        Datei(art=art, seite=int(seite), eintraege=int(anzahl), lastmod=_zeitpunkt(lastmod))
        for seite, anzahl, lastmod in (werte if isinstance(werte, list) else [])
    ]


def _nacheinander(art: Art, body_id: Any) -> None:
    """
    Eine Berechnung je Kommune und Art schreibt zur Zeit, bis die Transaktion endet: Sonst mischten Worker und Abruf
    Dateien zweier Stände. Nur PostgreSQL; SQLite (Tests) schreibt ohnehin nacheinander.
    """
    if connection.vendor != "postgresql":
        return
    kennung = hashlib.blake2b(f"insight.sitemap:{body_id}:{art.kennung}".encode(), digest_size=8).digest()
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [int.from_bytes(kennung, "big", signed=True)])


def aufteilen(art: Art, body_id: Any) -> list[Datei]:
    """
    Dateien einer Kommune und Art in einem Durchgang über den Bestand berechnen und speichern: die Aufteilung für den
    Index und die Einträge jeder Datei. Eine Datei, deren Einträge gleich geblieben sind, wird nicht neu geschrieben.
    """
    from ..models import SitemapAufteilung, SitemapDatei

    # Vor dem Lesen: Ab hier zählt eine Rücknahme als später (``_zurueckgenommen``)
    berechnet_am = timezone.now()
    dateien: list[Datei] = []
    inhalte: list[bytes] = []
    for seite, eintraege in enumerate(batched(_alle_eintraege(art, body_id), EINTRAEGE_JE_DATEI), start=1):
        lastmod = max((geaendert for _, geaendert, _ in eintraege if geaendert is not None), default=None)
        dateien.append(Datei(art=art, seite=seite, eintraege=len(eintraege), lastmod=lastmod))
        inhalte.append(_packen(eintraege))
    with transaction.atomic():
        _nacheinander(art, body_id)
        gespeichert = SitemapDatei.objects.filter(body_id=body_id, art=art.kennung)
        gespeichert.filter(seite__gt=len(dateien)).delete()
        bisher = {seite: bytes(inhalt) for seite, inhalt in gespeichert.values_list("seite", "eintraege")}
        for seite, inhalt in enumerate(inhalte, start=1):
            if bisher.get(seite) != inhalt:
                SitemapDatei.objects.update_or_create(
                    body_id=body_id,
                    art=art.kennung,
                    seite=seite,
                    defaults={"eintraege": inhalt, "berechnet_am": berechnet_am},
                )
        gespeichert.update(berechnet_am=berechnet_am)
        SitemapAufteilung.objects.update_or_create(
            body_id=body_id,
            art=art.kennung,
            defaults={
                "eintraege_je_datei": EINTRAEGE_JE_DATEI,
                "dateien": _gespeichert(dateien),
                "berechnet_am": berechnet_am,
            },
        )
    return dateien


def _gespeicherte(body_ids: list[Any]) -> dict[tuple[Any, str], tuple[datetime, list[Datei]]]:
    """Gespeicherte Aufteilungen dieser Kommunen mit der geltenden Dateigröße, in einer Abfrage."""
    from ..models import SitemapAufteilung

    zeilen = SitemapAufteilung.objects.filter(
        body_id__in=body_ids, art__in=list(ARTEN), eintraege_je_datei=EINTRAEGE_JE_DATEI
    ).values_list("body_id", "art", "berechnet_am", "dateien")
    return {
        (body_id, kennung): (berechnet, _aus_gespeichertem(ARTEN[kennung], werte))
        for body_id, kennung, berechnet, werte in zeilen
    }


def index_dateien(body_ids: Iterable[Any]) -> dict[tuple[Any, str], list[Datei]]:
    """
    Nummerierte Dateien je Kommune und Art (Schlüssel ``(body_id, art.kennung)``) für den Sitemap-Index.

    Aus der Vorberechnung, eine Abfrage für alle Kommunen. Fehlende und liegen gebliebene Aufteilungen (älter als
    ``HOECHSTENS_ALT``) rechnet der Index selbst, solange ``INDEX_RECHENZEIT_SEKUNDEN`` nicht verbraucht sind;
    danach gilt eine liegen gebliebene weiter, und eine fehlende fehlt im Index bis zum nächsten Lauf des Zeitplans.
    """
    kennungen = list(body_ids)
    gespeichert = _gespeicherte(kennungen)
    grenze = timezone.now() - HOECHSTENS_ALT
    frist = time.monotonic() + INDEX_RECHENZEIT_SEKUNDEN
    ergebnis: dict[tuple[Any, str], list[Datei]] = {}
    for body_id in kennungen:
        for art in ARTEN.values():
            eintrag = gespeichert.get((body_id, art.kennung))
            if (eintrag is None or eintrag[0] < grenze) and time.monotonic() < frist:
                ergebnis[(body_id, art.kennung)] = aufteilen(art, body_id)
            elif eintrag is not None:
                ergebnis[(body_id, art.kennung)] = eintrag[1]
    return ergebnis


def juengste_aenderung(dateien: Iterable[Datei]) -> datetime | None:
    """Jüngste glaubhafte Änderung über mehrere Dateien; ``None``, wenn keine von ihnen eine nennt."""
    return max((datei.lastmod for datei in dateien if datei.lastmod is not None), default=None)


def aenderung_der_kommune(body_id: Any) -> datetime | None:
    """
    Jüngste glaubhafte Änderung der Vorgänge und Sitzungen einer Kommune: ``lastmod`` ihrer Stadtseite, die die
    nächsten Sitzungen, die neuesten Vorgänge und die letzten Beschlüsse zeigt (Issue #939). ``None`` ohne
    glaubhaften Zeitpunkt.

    Aus der Vorberechnung wie im Index (``index_dateien``): eine Abfrage, und Stadtseite und Grund-Sitemap im Index
    nennen denselben Wert.
    """
    return juengste_aenderung(datei for dateien in index_dateien([body_id]).values() for datei in dateien)


def aufteilungen_erneuern(
    *, aelter_als: timedelta = ERNEUERN_NACH, rechenzeit: float = ZEITPLAN_RECHENZEIT_SEKUNDEN
) -> int:
    """
    Aufteilungen der gelisteten Kommunen vorberechnen (Zeitplan ``sitemap_aufteilen``): fehlende zuerst, dann die
    ältesten, jede, die älter als ``aelter_als`` ist. Nach ``rechenzeit`` Sekunden endet der Lauf, der nächste macht
    weiter. Aufteilungen von Kommunen, die nicht mehr gelistet sind oder nicht mehr bestehen, entfallen. Rückgabe:
    Zahl der neu berechneten Aufteilungen.
    """
    from hub.ris import selectors as ris_selectors

    from ..models import SitemapAufteilung, SitemapDatei

    body_ids = ris_selectors.listed_body_ids()
    for modell in (SitemapAufteilung, SitemapDatei):
        modell.objects.exclude(body_id__in=body_ids).delete()
    # Eine Aufteilung ohne Einträge derselben Berechnung (von einem Image vor #1934) gilt als fehlend
    mit_eintraegen = set(SitemapDatei.objects.values_list("body_id", "art", "berechnet_am").distinct())
    stand = {
        (body_id, kennung): berechnet
        for body_id, kennung, berechnet, dateien in SitemapAufteilung.objects.filter(
            body_id__in=body_ids, eintraege_je_datei=EINTRAEGE_JE_DATEI
        ).values_list("body_id", "art", "berechnet_am", "dateien")
        if not dateien or (body_id, kennung, berechnet) in mit_eintraegen
    }
    grenze = timezone.now() - aelter_als
    faellig: list[tuple[datetime | None, Any, Art]] = []
    for body_id in body_ids:
        for art in ARTEN.values():
            berechnet = stand.get((body_id, art.kennung))
            if berechnet is None or berechnet <= grenze:
                faellig.append((berechnet, body_id, art))
    # Fehlende zuerst, dann die ältesten (stabil: sonst in der Reihenfolge der Kommunen)
    faellig.sort(key=lambda eintrag: (eintrag[0] is not None, eintrag[0] or grenze))
    frist = time.monotonic() + rechenzeit
    anzahl = 0
    for _berechnet, body_id, art in faellig:
        if time.monotonic() >= frist:
            break
        aufteilen(art, body_id)
        anzahl += 1
    return anzahl


def _zurueckgenommen(art: Art, body_id: Any, seit: datetime) -> set[Any]:
    """Vorgänge bzw. Sitzungen der Kommune, die seit der Berechnung als gelöscht markiert sind."""
    from ..models import OParlMeeting, OParlPaper

    modell: Any = OParlPaper if art.kennung == "vorgaenge" else OParlMeeting
    markiert = modell.objects.filter(body_id=body_id, deleted=True, deleted_at__gte=seit - RUECKNAHME_SPIELRAUM)
    return set(markiert.order_by().values_list("id", flat=True))


def eintraege(art: Art, body_id: Any, seite: int) -> Iterator[Eintrag]:
    """
    Einträge einer Datei (``seite`` ab 1) aus der Vorberechnung, ohne inzwischen Zurückgenommenes; leer, wenn es die
    Datei nicht gibt.

    Nur ohne Vorberechnung in der geltenden Dateigröße (neu gelistete Kommune, erster Abruf nach einem Update) rechnet
    der Abruf sie selbst.
    """
    from ..models import SitemapAufteilung, SitemapDatei

    aufteilung = SitemapAufteilung.objects.filter(
        body_id=body_id, art=art.kennung, eintraege_je_datei=EINTRAEGE_JE_DATEI
    ).values_list("berechnet_am", "dateien")
    datei = SitemapDatei.objects.filter(body_id=body_id, art=art.kennung, seite=seite)
    stand = aufteilung.first()
    if stand is not None and seite > len(stand[1]):
        return
    inhalt = datei.filter(berechnet_am=stand[0]).values_list("eintraege", flat=True).first() if stand else None
    if stand is None or inhalt is None:
        aufteilen(art, body_id)
        stand = aufteilung.first()
        inhalt = datei.values_list("eintraege", flat=True).first()
    if stand is None or inhalt is None:
        return
    entfallen = _zurueckgenommen(art, body_id, stand[0])
    for eintrag in _auspacken(bytes(inhalt)):
        if eintrag[0] not in entfallen:
            yield eintrag


def vergessen(body_id: Any) -> int:
    """Vorberechnung einer gelöschten Kommune entfernen (``body_deletion``). Rückgabe: Zahl der Zeilen."""
    from ..models import SitemapAufteilung, SitemapDatei

    return sum(modell.objects.filter(body_id=body_id).delete()[0] for modell in (SitemapAufteilung, SitemapDatei))


def gremien(body_id: Any) -> Iterator[tuple[Any, datetime | None]]:
    from hub.ris import selectors as ris_selectors

    return (
        ris_selectors.public_organizations([body_id], include_ended=True)
        .values_list("id", aenderungszeitpunkt())[:GRUND_HOECHSTENS]
        .iterator(chunk_size=2_000)
    )


def personen(body_id: Any) -> Iterator[tuple[Any, datetime | None]]:
    """Nur Personen mit laufendem Amt (Issues #914, #1560): Für die übrigen gibt es keine Seite."""
    from hub.ris import selectors as ris_selectors

    return (
        ris_selectors.public_persons([body_id])
        .order_by("family_name", "given_name", "id")
        .values_list("id", aenderungszeitpunkt())[:GRUND_HOECHSTENS]
        .iterator(chunk_size=2_000)
    )


def ratsfragen(body_id: Any) -> Iterator[tuple[Any, datetime | None]]:
    from ..models import PublicQuestion
    from .personen_sichtbarkeit import an_oeffentliche

    return (
        an_oeffentliche(PublicQuestion.objects.filter(body_id=body_id, status="published"))
        .order_by("-published_at")
        .values_list("id", aenderungszeitpunkt(FRAGE_ZEITPUNKTE))[:GRUND_HOECHSTENS]
        .iterator(chunk_size=2_000)
    )
