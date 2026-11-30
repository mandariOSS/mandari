# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS-Bestand der Lasttest-Daten (``generate_load_data``, Issues #228, #1588).

Je Lasttest-Mandant eine Kommune mit denselben Gremien, Personen, Sitzungen, Vorlagen und Dateien wie im
Sitzungsdienst, direkt in den Tabellen und ohne Ingestor. Kennungen, Namen und Mengen gibt der Befehl vor; hier steht
nur, wie daraus Objekte des RIS-Bestands werden. Große Mengen gehen gesammelt in die Datenbank (``bulk_create``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
)

BULK = 500
#: Gremienart des Sitzungsdienstes → Einordnung im RIS
EINORDNUNG = {"council": "Rat", "committee": "Ausschuss"}
#: Rolle im Gremium (Sitzungsdienst) → Rolle der Mitgliedschaft im RIS
ROLLE = {"chair": "Vorsitz", "deputy_chair": "Stellv. Vorsitz"}
#: Art der Vorlage (Sitzungsdienst) → Art im RIS
VORLAGENART = {
    "proposal": "Beschlussvorlage",
    "report": "Mitteilungsvorlage",
    "motion": "Antrag",
    "inquiry": "Anfrage",
    "bylaw": "Satzung",
}


@dataclass(frozen=True)
class Datei:
    """Anlage einer Vorlage; ``adresse`` dient als Zugriffs- und Download-Adresse."""

    kennung: str
    vorlage: OParlPaper
    name: str
    dateiname: str
    groesse: int
    adresse: str
    text: str


@dataclass(frozen=True)
class Top:
    """Tagesordnungspunkt einer gespiegelten Sitzung."""

    kennung: str
    sitzung: OParlMeeting
    nummer: int
    name: str
    oeffentlich: bool
    beschlossen: bool


@dataclass(frozen=True)
class Beratung:
    """Beratung einer Vorlage an einem Tagesordnungspunkt; ``entscheidung``: im Rat (sonst Vorberatung)."""

    kennung: str
    vorlage: OParlPaper
    sitzung_kennung: str
    top_kennung: str
    entscheidung: bool


def kommune_anlegen(
    *, quelle_url: str, kennung: str, wahlperiode: str, name: str, kurzname: str, slug: str, jetzt: datetime
) -> OParlBody:
    """Quelle (inaktiv, der Sync-Daemon ruft sie nie ab), Kommune und Wahlperiode über zwei Jahre zurück."""
    quelle = OParlSource.objects.create(
        url=quelle_url,
        name=f"Lasttest-Quelle {name}",
        # Der Sync-Daemon darf diese Quelle nie abrufen
        is_active=False,
        sync_config={"lasttest": True},
    )
    body = OParlBody.objects.create(
        source=quelle,
        external_id=kennung,
        name=name,
        short_name=kurzname,
        display_name=name,
        slug=slug,
        is_listed=True,
        description="Synthetische Lasttest-Daten (Issue #228). Alle Inhalte sind erfunden.",
        classification="Lasttest",
        deleted=False,
        oparl_created=jetzt,
        oparl_modified=jetzt,
    )
    heute = jetzt.date()
    OParlLegislativeTerm.objects.create(
        external_id=wahlperiode,
        body=body,
        name="Wahlperiode (Lasttest)",
        start_date=heute.replace(year=heute.year - 2),
        end_date=heute.replace(year=heute.year + 3),
        deleted=False,
    )
    return body


def gremien_anlegen(
    body: OParlBody, gremien: Sequence[tuple[str, str, str]], jetzt: datetime
) -> list[OParlOrganization]:
    """Gremien aus (Kennung, Name, Art im Sitzungsdienst), in dieser Reihenfolge."""
    return [
        OParlOrganization.objects.create(
            external_id=kennung,
            body=body,
            name=name,
            short_name=name[:40],
            organization_type="Gremium",
            classification=EINORDNUNG.get(art, "Beirat"),
            deleted=False,
            oparl_created=jetzt,
            oparl_modified=jetzt,
        )
        for kennung, name, art in gremien
    ]


def personen_anlegen(body: OParlBody, personen: Sequence[tuple[str, str, str]], jetzt: datetime) -> list[OParlPerson]:
    """Personen aus (Kennung, Vorname, Nachname), in dieser Reihenfolge."""
    return OParlPerson.objects.bulk_create(
        [
            OParlPerson(
                external_id=kennung,
                body=body,
                name=f"{vorname} {nachname}",
                given_name=vorname,
                family_name=nachname,
                deleted=False,
                oparl_created=jetzt,
                oparl_modified=jetzt,
            )
            for kennung, vorname, nachname in personen
        ],
        batch_size=BULK,
    )


def mitgliedschaften_anlegen(
    mitgliedschaften: Sequence[tuple[str, OParlPerson, OParlOrganization, str, date]],
) -> int:
    """Mitgliedschaften aus (Kennung, Person, Gremium, Rolle im Sitzungsdienst, Beginn), alle mit Stimmrecht."""
    OParlMembership.objects.bulk_create(
        [
            OParlMembership(
                external_id=kennung,
                person=person,
                organization=gremium,
                role=ROLLE.get(rolle, "Mitglied"),
                voting_right=True,
                start_date=beginn,
                deleted=False,
            )
            for kennung, person, gremium, rolle, beginn in mitgliedschaften
        ],
        batch_size=BULK,
    )
    return len(mitgliedschaften)


def vorlagen_anlegen(
    body: OParlBody, vorlagen: Sequence[tuple[str, str, str, str, date]], jetzt: datetime
) -> list[OParlPaper]:
    """Vorlagen aus (Kennung, Betreff, Aktenzeichen, Art im Sitzungsdienst, Datum), in dieser Reihenfolge."""
    return OParlPaper.objects.bulk_create(
        [
            OParlPaper(
                external_id=kennung,
                body=body,
                name=name,
                reference=aktenzeichen,
                paper_type=VORLAGENART[art],
                date=datum,
                georef_status="no_locations",
                deleted=False,
                oparl_created=jetzt,
                oparl_modified=jetzt,
            )
            for kennung, name, aktenzeichen, art, datum in vorlagen
        ],
        batch_size=BULK,
    )


def dateien_anlegen(body: OParlBody, dateien: Sequence[Datei], jetzt: datetime) -> int:
    """PDF-Anlagen der Vorlagen (Text schon ausgelesen, eine Seite)."""
    OParlFile.objects.bulk_create(
        [
            OParlFile(
                external_id=datei.kennung,
                body=body,
                paper=datei.vorlage,
                name=datei.name,
                file_name=datei.dateiname,
                mime_type="application/pdf",
                size=datei.groesse,
                access_url=datei.adresse,
                download_url=datei.adresse,
                text_content=datei.text,
                text_extraction_status="completed",
                text_extraction_method="none",
                page_count=1,
                deleted=False,
                oparl_created=jetzt,
                oparl_modified=jetzt,
            )
            for datei in dateien
        ],
        batch_size=BULK,
    )
    return len(dateien)


def sitzungen_anlegen(
    body: OParlBody,
    sitzungen: Sequence[tuple[str, str, bool, datetime, OParlOrganization]],
    *,
    ort: str,
    jetzt: datetime,
) -> list[OParlMeeting]:
    """Sitzungen aus (Kennung, Name, vergangen, Beginn, Gremium), je drei Stunden, in dieser Reihenfolge."""
    gespeichert = OParlMeeting.objects.bulk_create(
        [
            OParlMeeting(
                external_id=kennung,
                body=body,
                name=name,
                meeting_state="durchgeführt" if vergangen else "terminiert",
                start=beginn,
                end=beginn + timedelta(hours=3),
                location_name=ort,
                cancelled=False,
                deleted=False,
                oparl_created=jetzt,
                oparl_modified=jetzt,
            )
            for kennung, name, vergangen, beginn, _gremium in sitzungen
        ],
        batch_size=BULK,
    )
    for sitzung, (*_, gremium) in zip(gespeichert, sitzungen, strict=True):
        sitzung.organizations.add(gremium)
    return gespeichert


def tagesordnungen_anlegen(
    body: OParlBody, tops: Sequence[Top], beratungen: Sequence[Beratung], jetzt: datetime
) -> None:
    """Tagesordnungspunkte und Beratungen; Vorlagen-TOPs vergangener Sitzungen sind beschlossen."""
    OParlAgendaItem.objects.bulk_create(
        [
            OParlAgendaItem(
                external_id=top.kennung,
                meeting=top.sitzung,
                number=str(top.nummer),
                order=top.nummer,
                name=top.name,
                public=top.oeffentlich,
                result="Beschlossen" if top.beschlossen else "",
                deleted=False,
                oparl_created=jetzt,
                oparl_modified=jetzt,
            )
            for top in tops
        ],
        batch_size=BULK,
    )
    OParlConsultation.objects.bulk_create(
        [
            OParlConsultation(
                external_id=beratung.kennung,
                body=body,
                paper=beratung.vorlage,
                paper_external_id=beratung.vorlage.external_id,
                meeting_external_id=beratung.sitzung_kennung,
                agenda_item_external_id=beratung.top_kennung,
                role="Entscheidung" if beratung.entscheidung else "Vorberatung",
                authoritative=beratung.entscheidung,
                deleted=False,
            )
            for beratung in beratungen
        ],
        batch_size=BULK,
    )


def lastdaten_entfernen(url_praefix: str) -> int:
    """Quellen, deren Adresse mit ``url_praefix`` beginnt, samt Kommunen und Bestand löschen."""
    anzahl, _ = OParlSource.objects.filter(url__startswith=url_praefix).delete()
    return int(anzahl)
