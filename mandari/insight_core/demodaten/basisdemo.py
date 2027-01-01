# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kommune „Musterstadt (Demo)“ der Basisdemo im RIS-Bestand (``setup_demo_environment``, Issue #1588).

Fiktive Kommune mit Gremien, Fraktionen, Personen, Sitzungen, Tagesordnungspunkten, Vorlagen (mit Orten für die
Karte), Beratungen und kleinen PDF-Dateien (synthetisch, ohne OCR). Alle Objekte entstehen über feste Demo-Kennungen
(``external_id`` mit Präfix ``https://demo.mandari.invalid/oparl/...``) per ``update_or_create``; ein wiederholter Lauf
aktualisiert statt zu duplizieren. Den Bestand der Musterstadt ergänzt ``setup_demo_insight``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from apps.common.demo_daten import DEMO_BODY_SLUG, DEMO_OPARL_PREFIX, DEMO_START_DATE, demo_ext, termin_am_sitzungstag
from apps.common.demo_pdf import demo_pdf
from insight_core.demodaten import quellen_entfernen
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
    PaperLocation,
)

DEMO_SOURCE_URL = f"{DEMO_OPARL_PREFIX}/system"
DEMO_MEDIA_SUBDIR = "demo"
#: Mitte der fiktiven Musterstadt auf der Karte (bisher die Standardmitte der Karte in Work)
DEMO_KARTENMITTE = (51.5, 7.5)
#: Orte der Demo-Vorgänge (Schlüssel aus den Vorlagen): Bezeichnung, Breite, Länge – fiktiv um die Kartenmitte
DEMO_ORTE: dict[str, list[tuple[str, float, float]]] = {
    "spielplatz": [("Spielplatz am Stadtpark", 51.5031, 7.4948)],
    "radweg": [("Bahnhofstraße", 51.4978, 7.5052), ("Bahnhofstraße / Am Anger", 51.4993, 7.5079)],
    "grundschule": [("Grundschule Am Anger", 51.5011, 7.5094)],
    "ladesaeulen": [("Parkplatz am Rathaus", 51.5004, 7.5009), ("Bahnhofsvorplatz", 51.4969, 7.5031)],
    "bplan": [("Am Stadtpark", 51.5044, 7.4931)],
    "beleuchtung": [("Musterviertel", 51.4952, 7.4968)],
    "trinkbrunnen": [
        ("Marktplatz", 51.5009, 7.4996),
        ("Stadtpark", 51.5036, 7.4957),
        ("Bahnhofsvorplatz", 51.4969, 7.5031),
    ],
    "feuerwehr": [("Feuerwache Nord", 51.5072, 7.5023)],
}

#: Zähler der Ausgabe: Bezeichnung und Anzahl (``Command._count`` des Befehls)
Zaehlen = Callable[[str, int], None]


@dataclass(frozen=True)
class Musterstadt:
    """Die angelegte Kommune und ihre Objekte je Demo-Schlüssel, für Work und Session."""

    body: OParlBody
    gremien: dict[str, OParlOrganization]
    personen: dict[str, OParlPerson]
    sitzungen: dict[str, OParlMeeting]
    vorlagen: dict[str, OParlPaper]


def musterstadt_anlegen(aufbautag: date, zaehlen: Zaehlen) -> Musterstadt:
    """
    Kommune der Basisdemo anlegen bzw. aktualisieren.

    Sitzungen liegen relativ zu ``aufbautag``, immer an einem Werktag um 17 Uhr Ortszeit (``termin_am_sitzungstag``).
    """
    now = timezone.now()
    today = timezone.localdate(now)

    source, _ = OParlSource.objects.update_or_create(
        url=DEMO_SOURCE_URL,
        defaults={
            "name": "Mandari Demo-Quelle (synthetische Daten)",
            # Bewusst inaktiv: Der Sync-Daemon darf diese Quelle nie abrufen.
            "is_active": False,
            "sync_config": {"demo": True},
        },
    )

    body, _ = OParlBody.objects.update_or_create(
        external_id=demo_ext("body", "musterstadt"),
        defaults={
            "source": source,
            "name": "Stadt Musterstadt (Demo)",
            "short_name": "Musterstadt (Demo)",
            "display_name": "Musterstadt (Demo)",
            "slug": DEMO_BODY_SLUG,
            # Per URL erreichbar, aber nicht in Kommunenauswahl und Listen
            "is_listed": False,
            "description": (
                "Willkommen im Demo-Ratsinformationssystem der fiktiven Stadt Musterstadt. "
                "Alle Daten sind synthetisch und dienen ausschließlich der Demonstration von mandari."
            ),
            "classification": "Kreisangehörige Stadt (Demo)",
            # Mitte der Karte (Work und Insight); die Orte der Vorgänge liegen darum (DEMO_ORTE)
            "latitude": DEMO_KARTENMITTE[0],
            "longitude": DEMO_KARTENMITTE[1],
            "deleted": False,
            "oparl_created": now,
            "oparl_modified": now,
        },
    )
    zaehlen("Insight: Kommune", 1)

    OParlLegislativeTerm.objects.update_or_create(
        external_id=demo_ext("term", "2024-2029"),
        defaults={
            "body": body,
            "name": "Wahlperiode 2024-2029 (Demo)",
            "start_date": today.replace(year=today.year - 2),
            "end_date": today.replace(year=today.year + 3),
            "deleted": False,
        },
    )

    # --- Gremien und Fraktionen -----------------------------------
    gremien_def = [
        ("rat", "Rat der Stadt Musterstadt", "Rat", "Gremium"),
        ("hauptausschuss", "Hauptausschuss", "Ausschuss", "Gremium"),
        ("bauausschuss", "Ausschuss für Bauen und Verkehr", "Ausschuss", "Gremium"),
        ("fraktion-bunte-liste", "Fraktion Bunte Liste (Demo)", "Fraktion", "Fraktion"),
        ("fraktion-zukunft", "Fraktion Zukunft (Demo)", "Fraktion", "Fraktion"),
    ]
    orgs: dict[str, OParlOrganization] = {}
    for key, name, classification, org_type in gremien_def:
        orgs[key], _ = OParlOrganization.objects.update_or_create(
            external_id=demo_ext("organization", key),
            defaults={
                "body": body,
                "name": name,
                "short_name": name if len(name) <= 40 else classification,
                "organization_type": org_type,
                "classification": classification,
                "deleted": False,
                "oparl_created": now,
                "oparl_modified": now,
            },
        )
    zaehlen("Insight: Gremien/Fraktionen", len(gremien_def))

    # --- Personen -------------------------------------------------
    personen_def = [
        ("anna-amberg", "Anna", "Amberg", "fraktion-bunte-liste"),
        ("bernd-birkholz", "Bernd", "Birkholz", "fraktion-bunte-liste"),
        ("clara-cornelsen", "Clara", "Cornelsen", "fraktion-bunte-liste"),
        ("dieter-dahl", "Dieter", "Dahl", "fraktion-bunte-liste"),
        ("elif-erden", "Elif", "Erden", "fraktion-zukunft"),
        ("frank-feldmann", "Frank", "Feldmann", "fraktion-zukunft"),
        ("gisela-grote", "Gisela", "Grote", "fraktion-zukunft"),
        ("hakan-heller", "Hakan", "Heller", "fraktion-zukunft"),
    ]
    persons: dict[str, OParlPerson] = {}
    for key, given, family, _faction in personen_def:
        persons[key], _ = OParlPerson.objects.update_or_create(
            external_id=demo_ext("person", key),
            defaults={
                "body": body,
                "name": f"{given} {family}",
                "given_name": given,
                "family_name": family,
                "deleted": False,
                "oparl_created": now,
                "oparl_modified": now,
            },
        )
    zaehlen("Insight: Personen", len(personen_def))

    # --- Mitgliedschaften -----------------------------------------
    membership_count = 0
    for key, _given, _family, faction in personen_def:
        person = persons[key]
        # Fraktion
        OParlMembership.objects.update_or_create(
            external_id=demo_ext("membership", f"{key}-{faction}"),
            defaults={
                "person": person,
                "organization": orgs[faction],
                "role": "Mitglied",
                "voting_right": True,
                "start_date": DEMO_START_DATE,
                "deleted": False,
            },
        )
        # Rat
        OParlMembership.objects.update_or_create(
            external_id=demo_ext("membership", f"{key}-rat"),
            defaults={
                "person": person,
                "organization": orgs["rat"],
                "role": "Ratsmitglied",
                "voting_right": True,
                "start_date": DEMO_START_DATE,
                "deleted": False,
            },
        )
        membership_count += 2
    # Ausschussbesetzung + Vorsitz
    ausschuss_zuordnung = [
        ("anna-amberg", "hauptausschuss", "Vorsitzende"),
        ("elif-erden", "hauptausschuss", "Stellv. Vorsitzende"),
        ("bernd-birkholz", "hauptausschuss", "Mitglied"),
        ("frank-feldmann", "bauausschuss", "Vorsitzender"),
        ("clara-cornelsen", "bauausschuss", "Stellv. Vorsitzende"),
        ("hakan-heller", "bauausschuss", "Mitglied"),
    ]
    for person_key, org_key, role in ausschuss_zuordnung:
        OParlMembership.objects.update_or_create(
            external_id=demo_ext("membership", f"{person_key}-{org_key}"),
            defaults={
                "person": persons[person_key],
                "organization": orgs[org_key],
                "role": role,
                "voting_right": True,
                "start_date": DEMO_START_DATE,
                "deleted": False,
            },
        )
        membership_count += 1
    zaehlen("Insight: Mitgliedschaften", membership_count)

    # --- Sitzungen ------------------------------------------------
    sitzungen_def = [
        ("rat-1", "rat", "Sitzung des Rates der Stadt Musterstadt", -84, "Ratssaal"),
        ("rat-2", "rat", "Sitzung des Rates der Stadt Musterstadt", -28, "Ratssaal"),
        ("rat-3", "rat", "Sitzung des Rates der Stadt Musterstadt", 14, "Ratssaal"),
        ("haupt-1", "hauptausschuss", "Sitzung des Hauptausschusses", -42, "Sitzungssaal 1"),
        ("haupt-2", "hauptausschuss", "Sitzung des Hauptausschusses", 7, "Sitzungssaal 1"),
        ("bau-1", "bauausschuss", "Sitzung des Ausschusses für Bauen und Verkehr", -35, "Sitzungssaal 2"),
    ]
    meetings: dict[str, OParlMeeting] = {}
    for key, org_key, name, day_offset, room in sitzungen_def:
        start = termin_am_sitzungstag(aufbautag, day_offset)
        meeting, _ = OParlMeeting.objects.update_or_create(
            external_id=demo_ext("meeting", key),
            defaults={
                "body": body,
                "name": name,
                "meeting_state": "terminiert" if day_offset > 0 else "durchgeführt",
                "start": start,
                "end": start + timedelta(hours=3),
                "location_name": f"Rathaus Musterstadt, {room}",
                "location_address": "Rathausplatz 1, 12345 Musterstadt",
                "cancelled": False,
                "deleted": False,
                "oparl_created": now,
                "oparl_modified": now,
            },
        )
        meeting.organizations.set([orgs[org_key]])
        meetings[key] = meeting
    zaehlen("Insight: Sitzungen", len(sitzungen_def))

    # --- Vorlagen -------------------------------------------------
    papers_def = [
        ("spielplatz", "Sanierung des Spielplatzes am Stadtpark", "Beschlussvorlage", "V/2026/D-001", -90),
        ("radweg", "Lückenschluss Radweg Bahnhofstraße", "Beschlussvorlage", "V/2026/D-002", -80),
        ("haushalt", "Haushaltssatzung und Haushaltsplan 2026", "Beschlussvorlage", "V/2026/D-003", -70),
        ("baumschutz", "Neufassung der Baumschutzsatzung", "Beschlussvorlage", "V/2026/D-004", -60),
        ("grundschule", "Energetische Sanierung der Grundschule Am Anger", "Beschlussvorlage", "V/2026/D-005", -55),
        ("ladesaeulen", "Errichtung von Ladesäulen im Stadtgebiet", "Beschlussvorlage", "V/2026/D-006", -50),
        (
            "bplan",
            "Bebauungsplan Nr. 12 'Am Stadtpark' - Aufstellungsbeschluss",
            "Beschlussvorlage",
            "V/2026/D-007",
            -45,
        ),
        ("beleuchtung", "Anfrage: Ausfall der Straßenbeleuchtung im Musterviertel", "Anfrage", "A/2026/D-008", -40),
        ("trinkbrunnen", "Antrag: Öffentliche Trinkwasserbrunnen in der Innenstadt", "Antrag", "A/2026/D-009", -38),
        ("laerm", "Mitteilung: Fortschreibung des Lärmaktionsplans", "Mitteilungsvorlage", "M/2026/D-010", -30),
        ("jugendbeirat", "Antrag: Einrichtung eines Jugendbeirats", "Antrag", "A/2026/D-011", -21),
        ("feuerwehr", "Feuerwehrbedarfsplan 2026-2031", "Beschlussvorlage", "V/2026/D-012", -14),
    ]
    papers: dict[str, OParlPaper] = {}
    for key, name, paper_type, reference, day_offset in papers_def:
        papers[key], _ = OParlPaper.objects.update_or_create(
            external_id=demo_ext("paper", key),
            defaults={
                "body": body,
                "name": name,
                "reference": reference,
                "paper_type": paper_type,
                "date": today + timedelta(days=day_offset),
                "georef_status": "no_locations",
                "deleted": False,
                "oparl_created": now,
                "oparl_modified": now,
            },
        )
    zaehlen("Insight: Vorlagen", len(papers_def))
    zaehlen("Insight: Orte", _verorten(papers))

    # --- Tagesordnungen + Beratungen ------------------------------
    # (meeting_key, [(TOP-Nr, Titel, paper_key|None, result)])
    agenda_def: list[tuple[str, list[tuple[str, str, str | None, str]]]] = [
        (
            "rat-1",
            [
                ("1", "Eröffnung und Feststellung der Tagesordnung", None, ""),
                ("2", "Sanierung des Spielplatzes am Stadtpark", "spielplatz", "Einstimmig beschlossen"),
                ("3", "Lückenschluss Radweg Bahnhofstraße", "radweg", "Mehrheitlich beschlossen"),
                ("4", "Anfragen und Mitteilungen", None, ""),
            ],
        ),
        (
            "rat-2",
            [
                ("1", "Eröffnung und Feststellung der Tagesordnung", None, ""),
                ("2", "Haushaltssatzung und Haushaltsplan 2026", "haushalt", "Mehrheitlich beschlossen"),
                ("3", "Neufassung der Baumschutzsatzung", "baumschutz", "Verwiesen in den Bauausschuss"),
                ("4", "Anfrage: Ausfall der Straßenbeleuchtung im Musterviertel", "beleuchtung", "Beantwortet"),
            ],
        ),
        (
            "rat-3",
            [
                ("1", "Eröffnung und Feststellung der Tagesordnung", None, ""),
                ("2", "Antrag: Öffentliche Trinkwasserbrunnen in der Innenstadt", "trinkbrunnen", ""),
                ("3", "Antrag: Einrichtung eines Jugendbeirats", "jugendbeirat", ""),
                ("4", "Feuerwehrbedarfsplan 2026-2031", "feuerwehr", ""),
            ],
        ),
        (
            "haupt-1",
            [
                ("1", "Eröffnung", None, ""),
                ("2", "Energetische Sanierung der Grundschule Am Anger", "grundschule", "Empfehlung an den Rat"),
                ("3", "Mitteilung: Fortschreibung des Lärmaktionsplans", "laerm", "Zur Kenntnis genommen"),
            ],
        ),
        (
            "haupt-2",
            [
                ("1", "Eröffnung", None, ""),
                ("2", "Feuerwehrbedarfsplan 2026-2031 (Vorberatung)", "feuerwehr", ""),
                ("3", "Antrag: Einrichtung eines Jugendbeirats (Vorberatung)", "jugendbeirat", ""),
            ],
        ),
        (
            "bau-1",
            [
                ("1", "Eröffnung", None, ""),
                ("2", "Errichtung von Ladesäulen im Stadtgebiet", "ladesaeulen", "Einstimmig beschlossen"),
                (
                    "3",
                    "Bebauungsplan Nr. 12 'Am Stadtpark' - Aufstellungsbeschluss",
                    "bplan",
                    "Mehrheitlich beschlossen",
                ),
            ],
        ),
    ]
    top_count = 0
    consultation_count = 0
    for meeting_key, tops in agenda_def:
        meeting = meetings[meeting_key]
        for order, (number, title, paper_key, result) in enumerate(tops, start=1):
            item_ext = demo_ext("agendaitem", f"{meeting_key}-{number}")
            OParlAgendaItem.objects.update_or_create(
                external_id=item_ext,
                defaults={
                    "meeting": meeting,
                    "number": number,
                    "order": order,
                    "name": title,
                    "public": True,
                    "result": result,
                    "deleted": False,
                    "oparl_created": now,
                    "oparl_modified": now,
                },
            )
            top_count += 1
            if paper_key:
                is_council = meeting_key.startswith("rat")
                OParlConsultation.objects.update_or_create(
                    external_id=demo_ext("consultation", f"{meeting_key}-{number}-{paper_key}"),
                    defaults={
                        "body": body,
                        "paper": papers[paper_key],
                        "paper_external_id": papers[paper_key].external_id,
                        "meeting_external_id": meeting.external_id,
                        "agenda_item_external_id": item_ext,
                        "role": "Entscheidung" if is_council else "Vorberatung",
                        "authoritative": is_council,
                        "deleted": False,
                    },
                )
                consultation_count += 1
    zaehlen("Insight: Tagesordnungspunkte", top_count)
    zaehlen("Insight: Beratungen", consultation_count)

    zaehlen("Insight: Dateien (PDF)", _dateien(body, papers, now))
    return Musterstadt(body=body, gremien=orgs, personen=persons, sitzungen=meetings, vorlagen=papers)


def _dateien(body: OParlBody, papers: dict[str, OParlPaper], now: datetime) -> int:
    """Kleine generierte PDFs mit Text an den Vorlagen, im Media-Verzeichnis unter ``demo/``; liefert ihre Zahl."""
    files_def = [
        (
            "spielplatz-vorlage",
            "spielplatz",
            "Beschlussvorlage Spielplatz-Sanierung (Demo)",
            "demo-vorlage-spielplatz.pdf",
            [
                "Beschlussvorlage V/2026/D-001 - Sanierung des Spielplatzes am Stadtpark",
                "",
                "Sachverhalt: Der Spielplatz am Stadtpark ist in die Jahre gekommen.",
                "Mehrere Spielgeräte entsprechen nicht mehr den aktuellen Sicherheitsnormen.",
                "Die Verwaltung schlägt eine vollständige Sanierung mit neuen, inklusiven",
                "Spielgeräten vor. Die Kosten betragen voraussichtlich 180.000 Euro brutto.",
                "",
                "Beschlussvorschlag: Der Rat beauftragt die Verwaltung, die Sanierung des",
                "Spielplatzes am Stadtpark im Haushaltsjahr 2026 umzusetzen.",
            ],
        ),
        (
            "radweg-vorlage",
            "radweg",
            "Beschlussvorlage Radweg Bahnhofstraße (Demo)",
            "demo-vorlage-radweg.pdf",
            [
                "Beschlussvorlage V/2026/D-002 - Lückenschluss Radweg Bahnhofstraße",
                "",
                "Sachverhalt: Zwischen Bahnhof und Stadtpark fehlt auf 400 Metern ein",
                "durchgängiger Radweg. Der Lückenschluss erhöht die Verkehrssicherheit",
                "insbesondere für den Schulverkehr. Die Kosten betragen voraussichtlich",
                "95.000 Euro brutto, eine Landesförderung von 60 Prozent ist beantragt.",
                "",
                "Beschlussvorschlag: Der Rat beschließt den Lückenschluss des Radwegs",
                "in der Bahnhofstraße gemäß Anlage 1.",
            ],
        ),
        # Unterlagen der kommenden Ratssitzung (rat-3): Die Fraktion bereitet sie in Work vor und sieht
        # je TOP die Dokumente aus dem RIS – ohne Datei an der Vorlage bliebe der Abschnitt dort leer
        (
            "trinkbrunnen-antrag",
            "trinkbrunnen",
            "Antrag Trinkwasserbrunnen in der Innenstadt (Demo)",
            "demo-antrag-trinkbrunnen.pdf",
            [
                "Antrag A/2026/D-009 - Öffentliche Trinkwasserbrunnen in der Innenstadt",
                "",
                "Antragstellerin: Musterfraktion (Demo)",
                "",
                "Beschlussvorschlag: Die Verwaltung errichtet bis Sommer 2026 drei öffentliche",
                "Trinkwasserbrunnen in der Innenstadt (Marktplatz, Stadtpark, Bahnhofsvorplatz).",
                "",
                "Begründung: Angesichts zunehmender Hitzetage verbessert kostenloses Trinkwasser",
                "die Aufenthaltsqualität und die Gesundheitsvorsorge in der Innenstadt.",
                "Kosten: ca. 45.000 Euro brutto aus dem Klimafolgenanpassungs-Budget.",
            ],
        ),
        (
            "jugendbeirat-antrag",
            "jugendbeirat",
            "Antrag Jugendbeirat (Demo)",
            "demo-antrag-jugendbeirat.pdf",
            [
                "Antrag A/2026/D-011 - Einrichtung eines Jugendbeirats",
                "",
                "Beschlussvorschlag: Der Rat beschließt die Einrichtung eines Jugendbeirats",
                "zum Schuljahr 2026/27.",
                "",
                "Begründung: Junge Menschen sollen frühzeitig und verbindlich an kommunalen",
                "Entscheidungen beteiligt werden.",
            ],
        ),
        (
            "feuerwehr-vorlage",
            "feuerwehr",
            "Beschlussvorlage Feuerwehrbedarfsplan 2026-2031 (Demo)",
            "demo-vorlage-feuerwehr.pdf",
            [
                "Beschlussvorlage V/2026/D-012 - Feuerwehrbedarfsplan 2026-2031",
                "",
                "Sachverhalt: Der Feuerwehrbedarfsplan wird für die Jahre 2026 bis 2031",
                "fortgeschrieben. Er beschreibt Schutzziele, Standorte und Fahrzeugbedarf.",
                "Investitionen: ca. 420.000 Euro brutto über fünf Jahre.",
                "",
                "Beschlussvorschlag: Der Rat beschließt den Feuerwehrbedarfsplan 2026-2031.",
            ],
        ),
    ]
    media_dir = Path(settings.MEDIA_ROOT) / DEMO_MEDIA_SUBDIR
    media_dir.mkdir(parents=True, exist_ok=True)
    site_url = getattr(settings, "SITE_URL", "").rstrip("/")
    media_url = settings.MEDIA_URL if settings.MEDIA_URL.startswith("/") else f"/{settings.MEDIA_URL}"
    for key, paper_key, name, filename, lines in files_def:
        pdf_bytes = demo_pdf(name, lines)[0]
        (media_dir / filename).write_bytes(pdf_bytes)
        file_url = f"{site_url}{media_url}{DEMO_MEDIA_SUBDIR}/{filename}"
        OParlFile.objects.update_or_create(
            external_id=demo_ext("file", key),
            defaults={
                "body": body,
                "paper": papers[paper_key],
                "name": name,
                "file_name": filename,
                "mime_type": "application/pdf",
                "size": len(pdf_bytes),
                "access_url": file_url,
                "download_url": file_url,
                "text_content": "\n".join(lines),
                "text_extraction_status": "completed",
                "text_extraction_method": "none",
                "text_extracted_at": now,
                "page_count": 1,
                "deleted": False,
                "oparl_created": now,
                "oparl_modified": now,
            },
        )
    return len(files_def)


def _verorten(papers: dict[str, OParlPaper]) -> int:
    """
    Orte der Vorgänge (Issue #853): Karte in Work und Insight zeigt Punkte, auch nach dem nächtlichen Neuaufbau.

    Wie eine bestätigte Verortung von Hand: ``locations`` am Vorgang (Anzeige) und je Ort eine Zeile in
    ``PaperLocation`` (Karte, Umkreissuche). Feste Punkte je Vorgang; ein wiederholter Lauf legt keinen doppelt an.
    """
    anzahl = 0
    for key, orte in DEMO_ORTE.items():
        paper = papers[key]
        paper.locations = [
            {"lat": lat, "lon": lon, "name": name, "source": "manual", "confidence": 1.0} for name, lat, lon in orte
        ]
        paper.georef_status = "completed"
        paper.georef_method = "manual"
        paper.save(update_fields=["locations", "georef_status", "georef_method", "updated_at"])
        punkte = []
        for name, lat, lon in orte:
            zeile, _ = PaperLocation.objects.update_or_create(
                paper=paper,
                latitude=lat,
                longitude=lon,
                defaults={
                    "body": paper.body,
                    "name": name,
                    "source": "manual",
                    "confidence": 1.0,
                    "status": PaperLocation.STATUS_CONFIRMED,
                },
            )
            punkte.append(zeile.pk)
        PaperLocation.objects.filter(paper=paper).exclude(pk__in=punkte).delete()
        anzahl += len(orte)
    return anzahl


def musterstadt_entfernen() -> tuple[int, int]:
    """
    Kommune der Basisdemo samt Quelle entfernen (``quellen_entfernen``); liefert die Zahl der abgeleiteten Objekte
    (Geodaten, Abos, Ratsfragen) und die Zahl der mit der Quelle gelöschten Objekte.
    """
    return quellen_entfernen(OParlSource.objects.filter(url=DEMO_SOURCE_URL))


def demo_dateien_entfernen() -> int:
    """PDF-Dateien der Demo (``demo-*.pdf``) im Media-Verzeichnis löschen; liefert ihre Zahl."""
    media_dir = Path(settings.MEDIA_ROOT) / DEMO_MEDIA_SUBDIR
    removed_files = 0
    if media_dir.is_dir():
        for pdf in media_dir.glob("demo-*.pdf"):
            pdf.unlink(missing_ok=True)
            removed_files += 1
    return removed_files
