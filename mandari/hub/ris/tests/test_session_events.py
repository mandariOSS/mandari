# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisse aus Session-Zuständen (``hub.ris.session_events``, Issues #533–#535, #860): Sichtbarkeit je Feld und Übergang.

Die Zustände stehen hier ohne Datenbank; die Fachfunktionen prüft ``apps/session/tests/test_drehscheibe_sitzungen.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from hub.contracts.registry import get_registry
from hub.ris.mapping.session import SessionUris
from hub.ris.session_events import (
    DATE_ONLY,
    FULL,
    HIDDEN,
    RECORD_KINDS,
    AgendaItemState,
    ConsultationState,
    FileState,
    MeetingState,
    PaperState,
    ProtocolState,
    RecordState,
    SessionEvents,
)

BASIS = "https://mandari.example/session/nord/api/oparl/"
SITZUNG = uuid.UUID("00000000-0000-4000-8000-000000000001")
ANDERE = uuid.UUID("00000000-0000-4000-8000-000000000002")
TOP = uuid.UUID("00000000-0000-4000-8000-000000000003")
VORLAGE = uuid.UUID("00000000-0000-4000-8000-000000000004")
STATION = uuid.UUID("00000000-0000-4000-8000-000000000005")
DATEI = uuid.UUID("00000000-0000-4000-8000-000000000006")
ANTRAG = uuid.UUID("00000000-0000-4000-8000-000000000007")
PROTOKOLL = uuid.UUID("00000000-0000-4000-8000-000000000008")


@pytest.fixture
def events() -> SessionEvents:
    return SessionEvents(tenant_id=uuid.uuid4(), uris=SessionUris(BASIS))


def sitzung(publicity: str = FULL, **felder: Any) -> MeetingState:
    werte = {
        "name": "Rat",
        "start": datetime(2031, 3, 1, 17, tzinfo=UTC),
        "end": None,
        "meetingState": "scheduled",
        "cancelled": False,
        "organization": (ANDERE,),
        "location": ("Rathaus", "", "", "", ""),
        "mandari_meetingFormat": None,
    }
    werte.update(felder)
    return MeetingState(id=SITZUNG, publicity=publicity, fields=werte, organizations=(ANDERE,))


def top(
    *, published: bool = True, meeting: uuid.UUID = SITZUNG, paper_published: bool = True, **felder: Any
) -> AgendaItemState:
    werte = {
        "name": "Radweg",
        "number": "1",
        "order": 1,
        "public": published,
        "withdrawn": False,
        "consultation": VORLAGE,
    }
    werte.update(felder)
    return AgendaItemState(
        id=TOP, meeting_id=meeting, published=published, fields=werte, paper_id=VORLAGE, paper_published=paper_published
    )


def kurz(drafts: list[Any]) -> list[tuple[str, str, str]]:
    return [(d.type, d.aggregate_type, d.visibility) for d in drafts]


def test_oeffentlich_auf_termin_nimmt_ort_zurueck(events: SessionEvents) -> None:
    drafts = events.meeting_drafts(sitzung(FULL), sitzung(DATE_ONLY))
    assert kurz(drafts) == [
        ("ris.meeting.changed", "Meeting", "oeffentlich"),
        ("ris.meeting.changed", "Meeting", "nichtoeffentlich"),
        ("ris.object.depublished", "Location", "oeffentlich"),
    ]
    assert drafts[0].payload["changed"] == ["location"], "Der Ort verschwindet für die Öffentlichkeit"
    assert drafts[1].payload["changed"] == ["public"]
    assert drafts[2].payload["reason"] == "nichtoeffentlich"


def test_ort_geloescht_bei_oeffentlicher_sitzung(events: SessionEvents) -> None:
    drafts = events.meeting_drafts(sitzung(), sitzung(location=None))
    assert kurz(drafts) == [
        ("ris.meeting.changed", "Meeting", "oeffentlich"),
        ("ris.object.depublished", "Location", "oeffentlich"),
    ]
    assert drafts[1].payload["reason"] == "quelle_geloescht"


def test_verborgene_sitzung_geloescht_meldet_nichts(events: SessionEvents) -> None:
    assert events.meeting_drafts(sitzung(HIDDEN), None) == []
    assert kurz(events.meeting_drafts(sitzung(), None)) == [
        ("ris.object.depublished", "Meeting", "oeffentlich"),
        ("ris.object.depublished", "Location", "oeffentlich"),
    ]


def test_unveraenderte_sitzung_meldet_nichts(events: SessionEvents) -> None:
    assert events.meeting_drafts(sitzung(), sitzung()) == []
    assert events.meeting_drafts(None, None) == []


def test_top_in_andere_sitzung_verschoben(events: SessionEvents) -> None:
    drafts = events.agenda_drafts({TOP: top()}, {TOP: top(meeting=ANDERE)})
    assert kurz(drafts) == [("ris.agendaitem.changed", "AgendaItem", "oeffentlich")]
    assert drafts[0].payload["change"] == "moved"
    assert drafts[0].payload["previous_meeting"] == str(events.ref("meeting", SITZUNG))
    assert drafts[0].payload["meeting"] == str(events.ref("meeting", ANDERE))


def test_vorlage_wird_unveroeffentlicht(events: SessionEvents) -> None:
    """Die Vorlage geht zurück in den Entwurf: öffentlich verschwindet der Bezug, intern bleibt er."""
    drafts = events.agenda_drafts({TOP: top()}, {TOP: top(paper_published=False)})
    assert kurz(drafts) == [("ris.agendaitem.changed", "AgendaItem", "oeffentlich")]
    assert drafts[0].payload["changed"] == ["consultation"]
    assert "paper" not in drafts[0].payload


def test_nichtoeffentlicher_top_nennt_seine_vorlage(events: SessionEvents) -> None:
    drafts = events.agenda_drafts({}, {TOP: top(published=False, paper_published=False)})
    assert kurz(drafts) == [("ris.agendaitem.changed", "AgendaItem", "nichtoeffentlich")]
    assert drafts[0].payload["paper"] == str(events.ref("paper", VORLAGE))


def test_unbekannte_versandart(events: SessionEvents) -> None:
    with pytest.raises(ValueError):
        events.invited_draft(SITZUNG, uuid.uuid4(), "brieftaube")


# -- Vorlagen, Beratungen, Anlagen (Issue #534) ---------------------------------------------------------------


def vorlage(*, published: bool = True, public: bool = True, **felder: Any) -> PaperState:
    werte: dict[str, Any] = {
        "name": "Radweg",
        "reference": "2026/0001",
        "date": None,
        "paperType": "proposal",
        "originatorPerson": None,
        "originatorOrganization": None,
        "underDirectionOf": ANDERE,
        "status": "approved" if published else "draft",
        "public": public,
        "mainText": "",
        "resolutionText": "",
    }
    werte.update(felder)
    return PaperState(id=VORLAGE, published=published, fields=werte, submission_id=ANTRAG)


def station(*, published: bool = True, meeting_public: bool = True, item: uuid.UUID | None = None) -> ConsultationState:
    werte: dict[str, Any] = {
        "organization": ANDERE,
        "meeting": SITZUNG,
        "agendaItem": item,
        "role": "decision",
        "authoritative": True,
        "order": 1,
        "result": "",
    }
    return ConsultationState(
        id=STATION,
        paper_id=VORLAGE,
        published=published,
        fields=werte,
        meeting_public=meeting_public,
        item_public=item is not None and meeting_public,
        paper_public=True,
    )


def anlage(**felder: Any) -> FileState:
    werte: dict[str, Any] = {
        "name": "plan.pdf",
        "version": (1, "a"),
        "paper": VORLAGE,
        "meeting": None,
        "agendaItem": None,
    }
    werte.update(felder)
    return FileState(id=DATEI, published=True, fields=werte, paper_published=True)


def test_veroeffentlicht_angelegte_vorlage_nennt_einreichung_nur_nichtoeffentlich(events: SessionEvents) -> None:
    drafts = events.paper_drafts(None, vorlage())
    assert kurz(drafts) == [
        ("ris.paper.created", "Paper", "nichtoeffentlich"),
        ("ris.paper.released", "Paper", "oeffentlich"),
    ]
    assert drafts[0].payload["submission"] == str(ANTRAG)
    assert "submission" not in drafts[1].payload


def test_nichtoeffentliche_vorlage_zurueckgenommen_aus_dem_entwurf(events: SessionEvents) -> None:
    drafts = events.paper_drafts(vorlage(), vorlage(published=False, public=False))
    assert drafts[0].payload["reason"] == "nichtoeffentlich"
    drafts = events.paper_drafts(vorlage(), vorlage(published=False, status="draft"))
    assert drafts[0].payload["reason"] == "zurueckgenommen"


def test_station_in_nichtoeffentlicher_sitzung(events: SessionEvents) -> None:
    drafts = events.consultation_drafts({}, {STATION: station(meeting_public=False)})
    assert kurz(drafts) == [("ris.consultation.changed", "Consultation", "oeffentlich")]
    assert set(drafts[0].payload) == {"consultation", "paper", "change"}


def test_station_terminiert(events: SessionEvents) -> None:
    drafts = events.consultation_drafts({STATION: station()}, {STATION: station(item=TOP)})
    assert kurz(drafts) == [("ris.consultation.changed", "Consultation", "oeffentlich")]
    assert drafts[0].payload["change"] == "scheduled"
    assert drafts[0].payload["agenda_item"] == str(events.ref("agendaitem", TOP))


def test_anlage_ersetzt_und_umbenannt(events: SessionEvents) -> None:
    assert events.file_drafts({DATEI: anlage()}, {DATEI: anlage(version=(2, "b"))})[0].payload["change"] == "replaced"
    assert events.file_drafts({DATEI: anlage()}, {DATEI: anlage(name="Plan.pdf")})[0].payload["change"] == "renamed"
    assert events.file_drafts({DATEI: anlage()}, {DATEI: anlage()}) == []


def test_anlage_an_anderer_vorlage_nennt_die_fruehere(events: SessionEvents) -> None:
    """Die frühere Vorlage gibt die Anlage nicht mehr aus; der Änderungsfeed nennt auch sie (Issue #1229)."""
    neue = uuid.UUID("00000000-0000-4000-8000-000000000009")
    drafts = events.file_drafts({DATEI: anlage()}, {DATEI: anlage(paper=neue)})

    assert kurz(drafts) == [("ris.file.changed", "File", "oeffentlich")]
    assert drafts[0].payload == {
        "file": str(events.ref("file", DATEI)),
        "change": "added",
        "paper": str(events.ref("paper", neue)),
        "previous_paper": str(events.ref("paper", VORLAGE)),
    }
    get_registry().validate_payload("ris.file.changed", 1, drafts[0].payload)
    # Ohne neue Zugehörigkeit nennt die Nutzlast keine früheren Bezüge
    umbenannt = events.file_drafts({DATEI: anlage()}, {DATEI: anlage(name="Plan.pdf")})[0].payload
    assert not any(name.startswith("previous_") for name in umbenannt)


def test_anlage_vom_tagesordnungspunkt_an_die_sitzung(events: SessionEvents) -> None:
    def zustand(**felder: Any) -> FileState:
        werte = {"name": "plan.pdf", "version": (1, "a"), "paper": None, "meeting": None, "agendaItem": None}
        werte.update(felder)
        return FileState(id=DATEI, published=True, fields=werte, meeting_public=True, item_public=True)

    drafts = events.file_drafts({DATEI: zustand(agendaItem=TOP)}, {DATEI: zustand(meeting=SITZUNG)})

    payload = drafts[0].payload
    assert payload["meeting"] == str(events.ref("meeting", SITZUNG))
    assert payload["previous_agenda_item"] == str(events.ref("agendaitem", TOP))
    assert "agenda_item" not in payload and "previous_meeting" not in payload


def test_nie_oeffentlicher_frueherer_bezug_bleibt_ungenannt(events: SessionEvents) -> None:
    """Hing die Anlage an einem nichtöffentlichen Tagesordnungspunkt, nennt das öffentliche Ereignis ihn nicht."""
    vorher = FileState(
        id=DATEI,
        published=True,
        fields={"name": "plan.pdf", "version": (1, "a"), "paper": VORLAGE, "meeting": None, "agendaItem": TOP},
        paper_published=True,
        item_public=False,
    )
    nachher = anlage()

    drafts = events.file_drafts({DATEI: vorher}, {DATEI: nachher})

    assert kurz(drafts) == [("ris.file.changed", "File", "nichtoeffentlich")]
    assert all(not name.startswith("previous_") for name in drafts[0].payload)


# -- Niederschrift (Issue #535) ---------------------------------------------------------------------------------


def niederschrift(status: str, datei: uuid.UUID | None = None, **werte: Any) -> ProtocolState:
    return ProtocolState(id=PROTOKOLL, meeting_id=SITZUNG, status=status, file_id=datei, **werte)


def test_niederschrift_berichtigt_oder_erneuert(events: SessionEvents) -> None:
    vorher = niederschrift("published", DATEI, file_created_at=datetime(2026, 10, 1, tzinfo=UTC))
    berichtigt = niederschrift("published", ANTRAG, last_correction_at=datetime(2026, 10, 2, tzinfo=UTC))
    erneuert = niederschrift("published", ANTRAG, last_correction_at=datetime(2026, 9, 30, tzinfo=UTC))
    assert events.protocol_drafts(vorher, berichtigt, meeting_full=True)[0].payload["change"] == "corrected"
    assert events.protocol_drafts(vorher, erneuert, meeting_full=True)[0].payload["change"] == "renewed"


def test_niederschrift_nichtoeffentlicher_sitzung_nur_intern(events: SessionEvents) -> None:
    """Ohne öffentliche Fassung (nichtöffentliche Sitzung) gibt es nichts Öffentliches zu melden."""
    drafts = events.protocol_drafts(niederschrift("approved"), niederschrift("published"), meeting_full=False)
    assert drafts == []
    drafts = events.protocol_drafts(niederschrift("review"), niederschrift("published"), meeting_full=False)
    assert kurz(drafts) == [("ris.protocol.approved", "Meeting", "nichtoeffentlich")]
    assert drafts[0].payload["mode"] == "direct"


def test_genehmigung_in_der_folgesitzung(events: SessionEvents) -> None:
    drafts = events.protocol_drafts(
        niederschrift("review"), niederschrift("approved", approval_meeting_id=ANDERE), meeting_full=True
    )
    assert drafts[0].payload["mode"] == "follow_up"
    assert drafts[0].payload["approved_in"] == str(events.ref("meeting", ANDERE))


def test_genehmigung_ohne_gewaehlte_sitzung_ist_folgesitzung(events: SessionEvents) -> None:
    """``direct`` heißt „ohne Genehmigungsschritt“ (Prüfung → veröffentlicht), nicht „ohne gewählte Sitzung“."""
    drafts = events.protocol_drafts(niederschrift("review"), niederschrift("approved"), meeting_full=True)
    assert drafts[0].payload["mode"] == "follow_up"
    assert "approved_in" not in drafts[0].payload
    assert drafts[0].payload["protocol"] == str(events.protocol_id(SITZUNG))
    assert drafts[0].payload["protocol"] != str(PROTOKOLL), "Nie die interne Kennung der Niederschrift"


def test_niederschrift_ohne_freischaltung_nichts_oeffentliches(events: SessionEvents) -> None:
    vorher = niederschrift("published", DATEI, interface_open=False)
    neu = niederschrift("published", ANTRAG, interface_open=False)
    assert events.protocol_drafts(vorher, neu, meeting_full=False) == []
    assert events.protocol_drafts(vorher, niederschrift("approved", interface_open=False), meeting_full=False) == []
    assert events.protocol_drafts(vorher, None, meeting_full=False) == []


# -- Abstimmung und Umsetzung folgen dem TOP (Issue #535) -------------------------------------------------------


def beschluss(
    *, published: bool = True, result: str = "approved", status: str = "open", frei: bool = False
) -> AgendaItemState:
    """TOP mit Beschluss; ``frei``: Umsetzungsstand nach der Regel der Beschlusskontrolle öffentlich."""
    decision = {
        "result": result,
        "votingMethod": "summary",
        "votes": (10, 0, 0),
        "resolutionNumber": "",
        "implementationStatus": status,
    }
    return AgendaItemState(
        id=TOP,
        meeting_id=SITZUNG,
        published=published,
        fields={"name": "Radweg", "number": "1", "order": 1, "public": published, "withdrawn": False},
        decision=decision,
        implementation_public=frei,
    )


def _arten(drafts: list[Any]) -> list[tuple[str, str, str]]:
    return [(d.type, d.aggregate_type, d.visibility) for d in drafts]


def test_abstimmung_mit_dem_top_zurueckgenommen_und_wieder_veroeffentlicht(events: SessionEvents) -> None:
    zurueck = events.agenda_drafts({TOP: beschluss()}, {TOP: beschluss(published=False)})
    assert _arten(zurueck) == [
        ("ris.object.depublished", "AgendaItem", "oeffentlich"),
        ("ris.agendaitem.changed", "AgendaItem", "nichtoeffentlich"),
        ("ris.object.depublished", "Voting", "oeffentlich"),
    ]
    assert zurueck[2].payload["reason"] == "nichtoeffentlich"
    # Der Punkt meldet seine Rücknahme selbst; die der Abstimmung nennt ihn nicht (sonst folgte im Feed ein upsert)
    assert "agenda_item" not in zurueck[2].payload and "meeting" not in zurueck[2].payload

    wieder = events.agenda_drafts({TOP: beschluss(published=False)}, {TOP: beschluss()})
    assert _arten(wieder) == [
        ("ris.agendaitem.changed", "AgendaItem", "oeffentlich"),
        ("ris.voting.recorded", "Voting", "oeffentlich"),
    ]


def test_geloeschter_top_nimmt_seine_abstimmung_mit(events: SessionEvents) -> None:
    drafts = events.agenda_drafts({TOP: beschluss(result="rejected")}, {})
    assert [(d.aggregate_type, d.payload["reason"]) for d in drafts] == [
        ("AgendaItem", "quelle_geloescht"),
        ("Voting", "quelle_geloescht"),
    ]
    assert "agenda_item" not in drafts[1].payload
    assert events.agenda_drafts({TOP: beschluss(published=False)}, {})[-1].aggregate_type == "AgendaItem"


def test_zurueckgenommenes_ergebnis_nimmt_die_abstimmung_am_punkt_zurueck(events: SessionEvents) -> None:
    # Ergebnis zurückgenommen, der Punkt bleibt öffentlich: Die Rücknahme nennt ihn (Issue #538, Folgepunkt aus #705)
    drafts = events.agenda_drafts({TOP: beschluss()}, {TOP: beschluss(result="pending")})
    ruecknahme = [d for d in drafts if d.aggregate_type == "Voting"]
    assert [(d.type, d.payload["reason"]) for d in ruecknahme] == [("ris.object.depublished", "zurueckgenommen")]
    assert ruecknahme[0].payload["agenda_item"] == str(events.ref("agendaitem", TOP))
    assert ruecknahme[0].payload["meeting"] == str(events.ref("meeting", SITZUNG))


def test_umsetzungsstand_nur_nach_der_regel_der_beschlusskontrolle(events: SessionEvents) -> None:
    # Ohne Freigabe (Opt-in, angenommen …): intern
    drafts = events.agenda_drafts({TOP: beschluss()}, {TOP: beschluss(status="done")})
    assert _arten(drafts) == [("ris.agendaitem.changed", "AgendaItem", "nichtoeffentlich")]
    # Mit Freigabe: öffentlich, mit früherem Stand nur, wenn auch der öffentlich war
    drafts = events.agenda_drafts({TOP: beschluss(frei=True)}, {TOP: beschluss(status="done", frei=True)})
    assert _arten(drafts) == [("ris.resolution.implementation_changed", "AgendaItem", "oeffentlich")]
    assert drafts[0].payload["previous_status"] == "open"
    drafts = events.agenda_drafts({TOP: beschluss()}, {TOP: beschluss(frei=True)})
    assert drafts[0].payload == {"agenda_item": str(events.ref("agendaitem", TOP)), "status": "open"}
    # Freigabe zurückgenommen, TOP weiter veröffentlicht: öffentlich „neu lesen“, ohne Stand
    drafts = events.agenda_drafts({TOP: beschluss(frei=True)}, {TOP: beschluss()})
    assert _arten(drafts) == [("ris.agendaitem.changed", "AgendaItem", "oeffentlich")]
    assert drafts[0].payload["changed"] == ["implementationStatus"]
    # TOP nicht mehr veröffentlicht: seine Rücknahme genügt
    drafts = events.agenda_drafts({TOP: beschluss(frei=True)}, {TOP: beschluss(published=False)})
    assert "ris.resolution.implementation_changed" not in {d.type for d in drafts}
    assert all(d.visibility == "nichtoeffentlich" or d.type == "ris.object.depublished" for d in drafts)


# -- Stammdaten (Issue #860) ---------------------------------------------------------------------------

GREMIUM = uuid.UUID("00000000-0000-4000-8000-000000000009")
PERSON = uuid.UUID("00000000-0000-4000-8000-00000000000a")
MITGLIEDSCHAFT = uuid.UUID("00000000-0000-4000-8000-00000000000b")
PERIODE = uuid.UUID("00000000-0000-4000-8000-00000000000c")


def stammdatum(kind: str, pk: Any, *, published: bool = True, **felder: Any) -> RecordState:
    werte: dict[str, Any] = dict.fromkeys(RECORD_KINDS[kind].fields)
    if kind == "membership":
        werte.update(person=PERSON, organization=GREMIUM, role="member", votingRight=True)
    werte.update(felder)
    return RecordState(kind=kind, id=pk, published=published, fields=werte)


def _gueltig(drafts: list[Any]) -> None:
    for draft in drafts:
        get_registry().validate_payload(draft.type, 1, draft.payload)


def test_stammdaten_neu_geaendert_unveraendert(events: SessionEvents) -> None:
    neu = events.record_drafts(None, stammdatum("organization", GREMIUM, name="Rat"))
    assert kurz(neu) == [("ris.organization.changed", "Organization", "oeffentlich")]
    assert neu[0].payload == {"organization": str(events.ref("organization", GREMIUM)), "change": "added"}

    vorher = stammdatum("person", PERSON, name="Petra Muster", familyName="Muster")
    nachher = stammdatum("person", PERSON, name="Petra Beispiel", familyName="Beispiel")
    geaendert = events.record_drafts(vorher, nachher)
    assert kurz(geaendert) == [("ris.person.changed", "Person", "oeffentlich")]
    assert geaendert[0].payload["changed"] == ["name", "familyName"]
    assert events.record_drafts(vorher, vorher) == []
    _gueltig(neu + geaendert)


def test_mitgliedschaft_nennt_person_und_gremium(events: SessionEvents) -> None:
    drafts = events.record_drafts(
        stammdatum("membership", MITGLIEDSCHAFT), stammdatum("membership", MITGLIEDSCHAFT, endDate=datetime(2031, 1, 1))
    )
    assert drafts[0].payload == {
        "membership": str(events.ref("membership", MITGLIEDSCHAFT)),
        "change": "changed",
        "changed": ["endDate"],
        "person": str(events.ref("person", PERSON)),
        "organization": str(events.ref("organization", GREMIUM)),
    }
    _gueltig(drafts)


def test_geloeschte_wahlperiode_und_mitgliedschaft_werden_zurueckgenommen(events: SessionEvents) -> None:
    drafts = events.records_drafts({PERIODE: stammdatum("legislativeterm", PERIODE, name="2025–2030")}, {})
    assert kurz(drafts) == [("ris.object.depublished", "LegislativeTerm", "oeffentlich")]
    assert drafts[0].payload["reason"] == "quelle_geloescht"
    weg = events.record_drafts(stammdatum("membership", MITGLIEDSCHAFT), None)
    # Die Rücknahme nennt die Person, in die die Mitgliedschaft eingebettet war (Änderungsfeed, #1229)
    assert weg[0].payload["person"] == str(events.ref("person", PERSON))
    # Vor der Freischaltung kannte sie niemand
    assert events.record_drafts(stammdatum("membership", MITGLIEDSCHAFT, published=False), None) == []
    _gueltig(drafts + weg)


def test_stammdaten_vor_der_freischaltung_nur_nichtoeffentlich(events: SessionEvents) -> None:
    neu = events.record_drafts(None, stammdatum("legislativeterm", PERIODE, published=False, name="2025–2030"))
    assert kurz(neu) == [("ris.legislativeterm.changed", "LegislativeTerm", "nichtoeffentlich")]
    # Die Freischaltung selbst meldet nichts; ein Feld, das sich zugleich ändert, nur nichtöffentlich
    vorher = stammdatum("body", "mandant", published=False, name="Bezirk Nord")
    assert events.record_drafts(vorher, stammdatum("body", "mandant", name="Bezirk Nord")) == []
    umbenannt = events.record_drafts(vorher, stammdatum("body", "mandant", name="Bezirk Nordost"))
    assert kurz(umbenannt) == [("ris.body.changed", "Body", "nichtoeffentlich")]
    # Die Körperschaft trägt die Kennung des Body der Schnittstelle
    assert umbenannt[0].payload == {"body": str(events.body_id), "change": "changed", "changed": ["name"]}
    _gueltig(neu + umbenannt)


# =============================================================================
# Welche Objekte der Feed nennt (Stempel für ``modified``, Issue #1229)
# =============================================================================


def test_announced_nennt_was_der_feed_nennt() -> None:
    """
    ``SessionEvents.announced``: das Objekt öffentlicher Ereignisse ``ris.*``, bei der Abstimmung den TOP, bei der
    veröffentlichten Niederschrift auch die Datei; nichts aus nichtöffentlichen oder internen Ereignissen und nichts
    ohne Eintrag im Feed (Ablauf im Cockpit).
    """
    from apps.events.models import Operation, Visibility
    from hub.ris.retraction import Draft

    sitzung, punkt, abstimmung, datei, geheim, ablauf = (uuid.uuid4() for _ in range(6))
    entwuerfe = [
        Draft("ris.meeting.changed", "Meeting", sitzung, Visibility.OEFFENTLICH, Operation.UPSERT, {}),
        Draft(
            "ris.voting.recorded",
            "Voting",
            abstimmung,
            Visibility.OEFFENTLICH,
            Operation.UPSERT,
            {"voting": str(abstimmung), "agenda_item": str(punkt)},
        ),
        Draft(
            "ris.protocol.published",
            "Meeting",
            sitzung,
            Visibility.OEFFENTLICH,
            Operation.UPSERT,
            {"meeting": str(sitzung), "file": str(datei)},
        ),
        Draft("ris.agendaitem.changed", "AgendaItem", geheim, Visibility.NICHTOEFFENTLICH, Operation.UPSERT, {}),
        Draft("ris.protocol.draft_proposed", "Protocol", uuid.uuid4(), Visibility.INTERN, Operation.UPSERT, {}),
        Draft("ris.broadcast.paused", "Broadcast", ablauf, Visibility.OEFFENTLICH, Operation.UPSERT, {}),
    ]

    assert SessionEvents.announced(entwuerfe) == {sitzung, punkt, datei}
    assert SessionEvents.announced([]) == set()
