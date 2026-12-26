# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abbildung des RIS-Bestands auf das kanonische RIS-Modell (``hub/ris/mapping/bestand.py``).

- Die Abbildung selbst: Adressen, Verweise nur auf die eigene Schnittstelle, gekürzte Objekte.
- Der Aggregator gibt genau diese Abbildung aus – er übersetzt nicht selbst.
- Verweise über Kennungen der Quelle kosten je Seite eine Abfrage je Typ, nicht je Objekt.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from hub.api import aggregator, kommparl
from hub.api.tests.konformitaet import pruefe
from hub.ris.mapping import bestand
from hub.ris.mapping.bestand import BestandMapping, BestandUris, RefContext
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
)

pytestmark = pytest.mark.django_db

SITE = "https://mandari.example"
API = f"{SITE}/oparl/v1"
RIS = "https://ris.example/oparl"
ZEIT = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def _abbildung() -> BestandMapping:
    return BestandMapping(f"{SITE}/oparl", SITE)


@pytest.fixture
def welt() -> Any:
    cache.clear()
    with override_settings(SITE_URL=SITE, OPARL_BASE_URL=f"{SITE}/oparl", OPARL_API_RATE_LIMIT=0, OPARL_LICENSE_URL=""):
        source = OParlSource.objects.create(name="Musterstadt", url=f"{RIS}/system")
        body = OParlBody.objects.create(
            external_id=f"{RIS}/body/1", source=source, name="Stadt Musterstadt", slug="musterstadt"
        )
        periode = OParlLegislativeTerm.objects.create(
            external_id=f"{RIS}/term/1", body=body, name="2025–2030", start_date=date(2025, 11, 1)
        )
        rat = OParlOrganization.objects.create(
            external_id=f"{RIS}/organization/1", body=body, name="Rat", organization_type="Gremium"
        )
        person = OParlPerson.objects.create(
            external_id=f"{RIS}/person/1", body=body, family_name="Muster", given_name="Petra"
        )
        mitgliedschaft = OParlMembership.objects.create(
            external_id=f"{RIS}/membership/1", person=person, organization=rat, role="Mitglied"
        )
        ort = OParlLocation.objects.create(external_id=f"{RIS}/location/1", body=body, description="Rathaus")
        sitzung = OParlMeeting.objects.create(
            external_id=f"{RIS}/meeting/1",
            body=body,
            name="Ratssitzung",
            start=ZEIT,
            raw_json={"location": {"id": ort.external_id}, "invitation": f"{RIS}/file/2"},
        )
        sitzung.organizations.add(rat)
        top = OParlAgendaItem.objects.create(
            external_id=f"{RIS}/agendaitem/1", meeting=sitzung, number="1", order=1, name="Radweg"
        )
        vorlage = OParlPaper.objects.create(
            external_id=f"{RIS}/paper/1",
            body=body,
            name="Radweg",
            reference="V/2026/1",
            raw_json={"mainFile": {"id": f"{RIS}/file/1"}},
        )
        datei = OParlFile.objects.create(
            external_id=f"{RIS}/file/1",
            body=body,
            paper=vorlage,
            name="Begründung",
            access_url=f"{RIS}/file/1/download",
            text_content="Erkannter Text",
        )
        einladung = OParlFile.objects.create(external_id=f"{RIS}/file/2", body=body, meeting=sitzung, name="Einladung")
        beratung = OParlConsultation.objects.create(
            external_id=f"{RIS}/consultation/1",
            body=body,
            paper=vorlage,
            paper_external_id=vorlage.external_id,
            meeting_external_id=sitzung.external_id,
            agenda_item_external_id=top.external_id,
            role="Entscheidung",
            authoritative=True,
        )
        yield {
            "body": body,
            "legislativeterm": periode,
            "organization": rat,
            "person": person,
            "membership": mitgliedschaft,
            "location": ort,
            "meeting": sitzung,
            "agendaitem": top,
            "paper": vorlage,
            "file": datei,
            "einladung": einladung,
            "consultation": beratung,
        }
    cache.clear()


def _json(pfad: str) -> dict[str, Any]:
    antwort = Client().get(pfad)
    assert antwort.status_code == 200, (pfad, antwort.status_code)
    return cast(dict[str, Any], antwort.json())


# =============================================================================
# Adressen
# =============================================================================


def test_uris_sind_die_adressen_der_schnittstelle() -> None:
    uris = BestandUris(f"{SITE}/oparl/", f"{SITE}/")

    assert uris.system() == f"{API}/system"
    assert uris.bodies() == f"{API}/bodies"
    assert uris.obj("meeting", 7) == f"{API}/meeting/7"
    assert uris.list(7, "meetings") == f"{API}/body/7/meetings"
    assert uris.web("termine/7/") == f"{SITE}/insight/termine/7/"
    assert uris.changes(7) == f"{API}/body/7/changes"
    assert uris.snapshot(7) == f"{API}/body/7/snapshot"
    assert uris.kommparl_changes(7) == f"{API}/body/7/kommparl/changes"
    assert uris.kommparl_snapshot(7) == f"{API}/body/7/kommparl/snapshot"


def test_body_nennt_den_aenderungsfeed_nur_wenn_die_ausgabe_ihn_anbietet(welt: dict[str, Any]) -> None:
    ohne = _abbildung().body(welt["body"])
    mit = BestandMapping(f"{SITE}/oparl", SITE, changes=True).body(welt["body"])

    feed = ("kommparl:changes", "kommparl:snapshot", "mandari:changes", "mandari:snapshot")
    assert not set(feed) & set(ohne)
    assert mit["kommparl:changes"] == f"{API}/body/{welt['body'].pk}/kommparl/changes"
    assert mit["kommparl:snapshot"] == f"{API}/body/{welt['body'].pk}/kommparl/snapshot"
    # Abgekündigt, mit den bisherigen Adressen
    assert mit["mandari:changes"] == f"{API}/body/{welt['body'].pk}/changes"
    assert mit["mandari:snapshot"] == f"{API}/body/{welt['body'].pk}/snapshot"
    assert {name: wert for name, wert in mit.items() if name not in feed} == ohne
    assert pruefe(mit, "Body") == []


def test_system_nennt_die_erfuellten_kennungen_aus_kommparl() -> None:
    assert "kommparl:conformsTo" not in _abbildung().system()
    mit = BestandMapping(f"{SITE}/oparl", SITE, conforms_to=["https://schema.kommparl.de/0.1/"]).system()
    assert mit["kommparl:conformsTo"] == ["https://schema.kommparl.de/0.1/"]
    assert pruefe(mit, "System") == []


def test_system_nennt_die_lizenz_nur_wenn_der_betreiber_sie_festlegt() -> None:
    assert "license" not in _abbildung().system()
    mit = BestandMapping(f"{SITE}/oparl", SITE, license_url="https://www.govdata.de/dl-de/zero-2-0").system()
    assert mit["license"] == "https://www.govdata.de/dl-de/zero-2-0"
    assert mit["id"] == f"{API}/system" and mit["body"] == f"{API}/bodies"
    assert pruefe(mit, "System") == []


# =============================================================================
# Der Aggregator gibt genau diese Abbildung aus
# =============================================================================

#: Objekttyp -> (Segment der Liste je Kommune oder None, Abbildung, Auflösung der Verweise)
ARTEN: dict[str, tuple[str | None, Any, Any]] = {
    "organization": ("organizations", BestandMapping.organization, RefContext.empty),
    "person": ("people", BestandMapping.person, RefContext.empty),
    "membership": (None, BestandMapping.membership, RefContext.empty),
    "legislativeterm": (None, BestandMapping.legislative_term, RefContext.empty),
    "meeting": ("meetings", BestandMapping.meeting, RefContext.for_meetings),
    "agendaitem": (None, BestandMapping.agenda_item, RefContext.for_agenda_items),
    "paper": ("papers", BestandMapping.paper, RefContext.for_papers),
    "consultation": (None, BestandMapping.consultation, RefContext.for_consultations),
    "location": ("locations", BestandMapping.location, RefContext.empty),
}


@pytest.mark.parametrize("art", sorted(ARTEN))
def test_aggregator_gibt_die_abbildung_aus(welt: dict[str, Any], art: str) -> None:
    segment, abbilden, verweise = ARTEN[art]
    objekt = type(welt[art]).objects.get(pk=welt[art].pk)
    erwartet = abbilden(_abbildung(), objekt, verweise([objekt]))

    assert erwartet["id"] == f"{API}/{art}/{objekt.pk}"
    assert _json(f"/oparl/v1/{art}/{objekt.pk}") == erwartet
    if segment:
        assert _json(f"/oparl/v1/body/{welt['body'].pk}/{segment}")["data"] == [erwartet]


def test_datei_mit_text_nur_am_objekt_endpunkt(welt: dict[str, Any]) -> None:
    abbildung = _abbildung()

    assert _json(f"/oparl/v1/file/{welt['file'].pk}") == abbildung.file_with_text(welt["file"])
    assert abbildung.file_with_text(welt["file"])["text"] == "Erkannter Text"
    eingebettet = _json(f"/oparl/v1/paper/{welt['paper'].pk}")["mainFile"]
    assert eingebettet == abbildung.file(welt["file"]) and "text" not in eingebettet


def test_dateityp_ist_ein_vollstaendiger_mime_type(welt: dict[str, Any]) -> None:
    # ALLRIS nennt nur „pdf“
    datei = welt["file"]
    for quelle, ausgabe in (("pdf", "application/pdf"), ("image/png", "image/png")):
        datei.mime_type = quelle
        assert _abbildung().file(datei)["mimeType"] == ausgabe


def test_gesperrte_datei_ohne_text(welt: dict[str, Any]) -> None:
    """In der Quelle nicht mehr abrufbar (Löschabgleich, #787): kein Text, sonst dieselbe Ausgabe."""
    datei = welt["file"]
    vorher = _json(f"/oparl/v1/file/{datei.pk}")
    assert vorher["text"] == "Erkannter Text"

    OParlFile.objects.filter(pk=datei.pk).update(source_missing_since=ZEIT)
    cache.clear()
    nachher = _json(f"/oparl/v1/file/{datei.pk}")
    assert "text" not in nachher
    assert nachher == {key: value for key, value in vorher.items() if key != "text"}


def test_system_und_body_aus_der_abbildung(welt: dict[str, Any]) -> None:
    abbildung = _abbildung()
    body = abbildung.body(welt["body"])

    # Das System nennt dazu die erfüllten Kennungen aus kommParl (``hub.api.kommparl.conforms_to``)
    system = BestandMapping(f"{SITE}/oparl", SITE, conforms_to=kommparl.conforms_to(feed_offered=False)).system()
    assert _json("/oparl/v1/system") == system
    assert _json(f"/oparl/v1/body/{welt['body'].pk}") == body
    assert _json("/oparl/v1/bodies")["data"] == [body]
    assert body["legislativeTerm"] == [abbildung.legislative_term(welt["legislativeterm"])]


def test_body_nennt_den_stand_des_abrufs_und_nur_echte_adressen(welt: dict[str, Any]) -> None:
    """Issue #1441: eigener Abrufzeitpunkt am Body; leere Einträge der Quelle in ``equivalent`` fallen weg."""
    body = welt["body"]
    pfad = f"/oparl/v1/body/{body.pk}"
    assert "mandari:freshness" not in _json(pfad) and "equivalent" not in _json(pfad)

    OParlSource.objects.filter(pk=body.source_id).update(
        last_successful_sync=ZEIT.replace(hour=9), last_successful_full_sync=ZEIT
    )
    OParlBody.objects.filter(pk=body.pk).update(
        raw_json={
            "equivalent": [
                "",
                "  ",
                "https://www.wikidata.org/entity/Q1",
                7,
                "keine Adresse",
                "mailto:x@example.org",
                "https://[",
                "https://@",
                "https://keine adresse",
            ]
        }
    )
    cache.clear()
    ausgabe = _json(pfad)
    assert ausgabe["mandari:freshness"] == {
        "synced_at": "2026-09-01T09:00:00+00:00",
        "full_synced_at": "2026-09-01T08:00:00+00:00",
    }
    assert ausgabe["equivalent"] == ["https://www.wikidata.org/entity/Q1"]
    # Liste und Einzelobjekt geben dasselbe aus, ebenso die Abbildung ohne Vorladen
    assert _json("/oparl/v1/bodies")["data"] == [ausgabe]
    assert _abbildung().body(OParlBody.objects.get(pk=body.pk)) == ausgabe


def test_sitzung_bettet_ort_einladung_und_tagesordnung_ein(welt: dict[str, Any]) -> None:
    abbildung = _abbildung()
    sitzung = _json(f"/oparl/v1/meeting/{welt['meeting'].pk}")

    assert sitzung["location"] == abbildung.location(welt["location"])
    assert sitzung["invitation"] == abbildung.file(welt["einladung"])
    assert "auxiliaryFile" not in sitzung  # die Einladung steht nicht noch einmal unter den Anlagen
    assert [top["id"] for top in sitzung["agendaItem"]] == [f"{API}/agendaitem/{welt['agendaitem'].pk}"]
    assert sitzung["agendaItem"][0]["consultation"] == f"{API}/consultation/{welt['consultation'].pk}"
    assert sitzung["organization"] == [f"{API}/organization/{welt['organization'].pk}"]


def test_einladung_die_an_einer_anderen_sitzung_haengt_fehlt_nicht(welt: dict[str, Any]) -> None:
    """
    Issue #1441: Eine Datei hat nur eine Sitzung. Nennen zwei Sitzungen dieselbe Einladung (gemeinsame Sitzung),
    fehlte sie in der Ausgabe der zweiten; ebenso eine Einladung ohne zugeordnete Sitzung.
    """
    abbildung = _abbildung()
    einladung = welt["einladung"]
    zweite = OParlMeeting.objects.create(
        external_id=f"{RIS}/meeting/2",
        body=welt["body"],
        name="Gemeinsame Sitzung",
        start=ZEIT,
        raw_json={"invitation": {"id": einladung.external_id}, "resultsProtocol": f"{RIS}/file/9"},
    )
    ohne_sitzung = OParlFile.objects.create(external_id=f"{RIS}/file/9", body=welt["body"], name="Niederschrift")
    cache.clear()
    sitzung = _json(f"/oparl/v1/meeting/{zweite.pk}")
    assert sitzung["invitation"] == abbildung.file(einladung)
    assert sitzung["resultsProtocol"] == abbildung.file(ohne_sitzung)
    assert "auxiliaryFile" not in sitzung
    # Die erste Sitzung behält ihre Einladung, auch in der Liste
    liste = _json(f"/oparl/v1/body/{welt['body'].pk}/meetings")["data"]
    assert [bool(s.get("invitation")) for s in liste] == [True, True]

    # Gelöschte Dateien und Dateien anderer Kommunen gelten nicht
    andere_quelle = OParlSource.objects.create(name="Nachbarstadt", url="https://ris.example.net/system")
    fremd = OParlBody.objects.create(
        source=andere_quelle, external_id="https://ris.example.net/body/1", name="Nachbarstadt"
    )
    OParlFile.objects.filter(pk=ohne_sitzung.pk).update(deleted=True)
    OParlFile.objects.create(external_id=f"{RIS}/file/10", body=fremd, name="Fremde Einladung")
    OParlMeeting.objects.filter(pk=zweite.pk).update(
        raw_json={"invitation": f"{RIS}/file/10", "resultsProtocol": f"{RIS}/file/9"}
    )
    cache.clear()
    sitzung = _json(f"/oparl/v1/meeting/{zweite.pk}")
    assert "invitation" not in sitzung and "resultsProtocol" not in sitzung


def test_sitzungen_ohne_fehlende_dateien_kosten_keine_weitere_abfrage(welt: dict[str, Any]) -> None:
    """Die Dateien der Sitzung sind vorgeladen; nur wenn eine genannte Datei darunter fehlt, wird nachgeladen."""
    ohne = RefContext.for_meetings(bestand.prepare_meetings(OParlMeeting.objects.filter(pk=welt["meeting"].pk)))
    assert ohne.file_by_ext == {}


def _sitzung_mit(welt: dict[str, Any], **werte: Any) -> dict[str, Any]:
    OParlMeeting.objects.filter(pk=welt["meeting"].pk).update(**werte)
    cache.clear()
    return _json(f"/oparl/v1/meeting/{welt['meeting'].pk}")


def test_absage_nur_im_namen_der_sitzung_ist_abgesagt_und_als_abgeleitet_gekennzeichnet(welt: dict[str, Any]) -> None:
    """Issue #1441: Die Quelle setzt ``cancelled`` nicht und schreibt die Absage in den Namen."""
    roh = "Ratssitzung Sitzung wurde abgesagt | Mail Zettelkasten vom 10.11."
    rohdaten = {**welt["meeting"].raw_json, "name": roh, "cancelled": False}

    # Bestand, den der Ingestor seit der Prüfung nicht neu geschrieben hat: Name und Absage stehen roh in den Spalten
    alt = _sitzung_mit(welt, name=roh, cancelled=False, raw_json=rohdaten)
    assert (alt["name"], alt["cancelled"]) == ("Ratssitzung", True)
    assert alt["mandari:cancelledDerived"] is True
    assert alt["mandari:cancelledNote"] == "Sitzung wurde abgesagt"
    # Der Verwaltungsvermerk hinter dem Strich steht nirgends in der Ausgabe
    assert "Zettelkasten" not in str(alt)

    # Nach dem nächsten Abruf stehen die geprüften Werte in den Spalten: dieselbe Ausgabe
    neu = _sitzung_mit(welt, name="Ratssitzung", cancelled=True, raw_json=rohdaten)
    assert neu == alt


def test_absage_der_quelle_ist_nicht_abgeleitet_und_andere_sitzungen_bleiben(welt: dict[str, Any]) -> None:
    unveraendert = _sitzung_mit(welt)
    assert (unveraendert["name"], unveraendert["cancelled"]) == ("Ratssitzung", False)
    assert "mandari:cancelledDerived" not in unveraendert and "mandari:cancelledNote" not in unveraendert

    rohdaten = {**welt["meeting"].raw_json, "name": "Ratssitzung - ENTFÄLLT -", "cancelled": True}
    quelle = _sitzung_mit(welt, name="Ratssitzung - ENTFÄLLT -", cancelled=True, raw_json=rohdaten)
    assert (quelle["name"], quelle["cancelled"]) == ("Ratssitzung", True)
    assert "mandari:cancelledDerived" not in quelle
    assert quelle["mandari:cancelledNote"] == "ENTFÄLLT"

    # Hat die Sitzung laut Quelle stattgefunden, ist ein Wort im Namen keine Absage
    rohdaten = {**welt["meeting"].raw_json, "name": "Ratssitzung (Ersatz, da die Sitzung im Mai entfällt)"}
    gehalten = _sitzung_mit(
        welt, name=rohdaten["name"], cancelled=False, meeting_state="durchgeführt", raw_json=rohdaten
    )
    assert (gehalten["name"], gehalten["cancelled"]) == (rohdaten["name"], False)
    assert "mandari:cancelledDerived" not in gehalten


def test_gremium_das_die_quelle_nicht_ausgibt_bleibt_als_verweis_erhalten(welt: dict[str, Any]) -> None:
    """Issue #1441: Die Quelle nennt ein Gremium, das sie nicht öffentlich ausgibt; es fehlt im Bestand."""
    assert "mandari:organizationNotPublished" not in _sitzung_mit(welt)

    gesperrt = f"{RIS}/organization/901"
    rohdaten = {**welt["meeting"].raw_json, "organization": [welt["organization"].external_id, gesperrt, "", 7]}
    sitzung = _sitzung_mit(welt, raw_json=rohdaten)
    # In organization stehen nur Gremien aus dem Bestand, der Verweis der Quelle steht in der Erweiterung
    assert sitzung["organization"] == [f"{API}/organization/{welt['organization'].pk}"]
    assert sitzung["mandari:organizationNotPublished"] == [gesperrt]

    # Ein Gremium im Bestand ohne Zuordnung zur Sitzung gilt nicht als fehlend, ein eingebettetes zählt mit seiner
    # Kennung
    welt["meeting"].organizations.clear()
    eingebettet = {"id": f"{RIS}/organization/902", "name": "Aufsichtsrat"}
    rohdaten = {**welt["meeting"].raw_json, "organization": [welt["organization"].external_id, eingebettet]}
    ohne_zuordnung = _sitzung_mit(welt, raw_json=rohdaten)
    assert "organization" not in ohne_zuordnung
    assert ohne_zuordnung["mandari:organizationNotPublished"] == [f"{RIS}/organization/902"]


def test_ende_einer_sitzung_nur_nach_dem_beginn(welt: dict[str, Any]) -> None:
    """Issue #1441: Viele Quellen liefern als Ende das Datum ohne Uhrzeit, also Mitternacht vor dem Beginn."""
    mitternacht = ZEIT.replace(hour=0)
    assert "end" not in _sitzung_mit(welt, end=mitternacht)
    assert "end" not in _sitzung_mit(welt, end=ZEIT)
    assert _sitzung_mit(welt, end=ZEIT.replace(hour=10))["end"] == "2026-09-01T10:00:00+00:00"


def _ohne_erweiterungen(wert: Any) -> Any:
    if isinstance(wert, dict):
        return {name: _ohne_erweiterungen(inhalt) for name, inhalt in wert.items() if not name.startswith("mandari:")}
    if isinstance(wert, list):
        return [_ohne_erweiterungen(inhalt) for inhalt in wert]
    return wert


@pytest.mark.parametrize("art", [*sorted(ARTEN), "file", "body"])
def test_verweise_zeigen_nur_auf_die_eigene_schnittstelle(welt: dict[str, Any], art: str) -> None:
    objekt = _json(f"/oparl/v1/{art}/{welt[art].pk}")

    assert objekt["mandari:originalId"] == welt[art].external_id
    # Außerhalb der gekennzeichneten Erweiterungen steht keine Adresse der Quelle
    assert RIS not in str(_ohne_erweiterungen(objekt))


def test_geloeschtes_objekt_traegt_nur_kennung_und_zeiten(welt: dict[str, Any]) -> None:
    geloescht = datetime(2026, 9, 2, 9, 0, tzinfo=UTC)
    vorlage = welt["paper"]
    OParlPaper.objects.filter(pk=vorlage.pk).update(oparl_created=ZEIT)
    vorlage.refresh_from_db()
    vorlage.mark_deleted(when=geloescht)

    gekuerzt = _abbildung().tombstone("paper", vorlage)

    assert gekuerzt == {
        "id": f"{API}/paper/{vorlage.pk}",
        "type": "https://schema.oparl.org/1.1/Paper",
        "created": "2026-09-01T08:00:00+00:00",
        "modified": "2026-09-02T09:00:00+00:00",
        "deleted": True,
    }
    assert _json(f"/oparl/v1/paper/{vorlage.pk}") == gekuerzt
    # Eingebettet wird Gelöschtes nie: Die Beratung der gelöschten Vorlage bleibt, die Vorlage selbst nicht
    assert _json(f"/oparl/v1/body/{welt['body'].pk}/papers")["data"] == []
    assert _json(f"/oparl/v1/body/{welt['body'].pk}/papers?modified_since=2026-01-01T00:00:00Z")["data"] == [gekuerzt]


def test_ort_einer_sitzung_ohne_location_objekt_traegt_die_kennung_der_sitzung(welt: dict[str, Any]) -> None:
    sitzung = OParlMeeting.objects.create(
        external_id=f"{RIS}/meeting/2", body=welt["body"], name="Ausschuss", location_name="Bürgerhaus"
    )

    ort = _abbildung().meeting_location(sitzung)

    assert ort is not None and ort["id"] == f"{API}/location/{sitzung.pk}"
    assert ort["meetings"] == [f"{API}/meeting/{sitzung.pk}"]
    assert _json(f"/oparl/v1/location/{sitzung.pk}") == ort
    assert _abbildung().meeting_location(welt["meeting"]) is None  # ohne Textangabe kein Ort aus Text


# =============================================================================
# Verweise je Seite, nicht je Objekt
# =============================================================================


def test_listen_kosten_keine_abfrage_je_objekt(welt: dict[str, Any]) -> None:
    pfade = [f"/oparl/v1/body/{welt['body'].pk}/{segment}" for segment in ("meetings", "papers", "people")]

    def abfragen() -> dict[str, int]:
        anzahl = {}
        for pfad in pfade:
            cache.clear()
            with CaptureQueriesContext(connection) as erfasst:
                _json(pfad)
            anzahl[pfad] = len(erfasst)
        return anzahl

    vorher = abfragen()
    for nummer in range(2, 7):
        sitzung = OParlMeeting.objects.create(
            external_id=f"{RIS}/meeting/{nummer}",
            body=welt["body"],
            name=f"Sitzung {nummer}",
            raw_json={"location": welt["location"].external_id},
        )
        top = OParlAgendaItem.objects.create(external_id=f"{RIS}/agendaitem/{nummer}", meeting=sitzung, name="TOP")
        vorlage = OParlPaper.objects.create(external_id=f"{RIS}/paper/{nummer}", body=welt["body"], name="Vorlage")
        OParlConsultation.objects.create(
            external_id=f"{RIS}/consultation/{nummer}",
            body=welt["body"],
            paper=vorlage,
            meeting_external_id=sitzung.external_id,
            agenda_item_external_id=top.external_id,
        )
        OParlFile.objects.create(
            external_id=f"{RIS}/file/{nummer + 10}", body=welt["body"], paper=vorlage, name="Anlage"
        )
        person = OParlPerson.objects.create(external_id=f"{RIS}/person/{nummer}", body=welt["body"], family_name="X")
        OParlMembership.objects.create(
            external_id=f"{RIS}/membership/{nummer}", person=person, organization=welt["organization"]
        )

    assert len(_json(pfade[0])["data"]) == 6
    assert abfragen() == vorher


# =============================================================================
# Eine Stelle für die Übersetzung
# =============================================================================


def test_aggregator_uebersetzt_nicht_selbst() -> None:
    """Typ-URLs und Feldnamen des Modells stehen nur in der Abbildung, nicht in den Endpunkten."""
    quelltext = Path(aggregator.__file__).read_text(encoding="utf-8")
    assert "schema_type" not in quelltext
    assert "schema.oparl.org/1.1/" not in quelltext.replace('"oparlVersion": "https://schema.oparl.org/1.1/"', "")
    assert '"type":' not in quelltext
    assert "mandari:" not in quelltext


def test_abbildung_nennt_ihre_version() -> None:
    assert bestand.VERSION >= 3


def test_ki_zusammenfassung_ist_maschinenlesbar_gekennzeichnet(welt: dict[str, Any]) -> None:
    """EU AI Act Art. 50 (Issue #938): ``mandari:summary`` bleibt Text, ``mandari:summaryAiGenerated`` kommt hinzu."""
    pfad = f"/oparl/v1/paper/{welt['paper'].pk}"
    ohne = _json(pfad)
    assert "mandari:summary" not in ohne and "mandari:summaryAiGenerated" not in ohne

    OParlPaper.objects.filter(pk=welt["paper"].pk).update(summary="Der Radweg wird gebaut.")
    cache.clear()
    mit = _json(pfad)

    assert mit["mandari:summary"] == "Der Radweg wird gebaut."
    assert mit["mandari:summaryAiGenerated"] is True
    assert _json(f"/oparl/v1/body/{welt['body'].pk}/papers")["data"] == [mit]


def test_antragstellende_fraktionen(welt: dict[str, Any]) -> None:
    """Issue #1138: ``originatorOrganization`` nur mit Organisationsobjekt, sonst der Name in ``mandari:originatorName``."""
    from insight_core.models import VorgangUrheber

    pfad = f"/oparl/v1/paper/{welt['paper'].pk}"
    assert "originatorOrganization" not in _json(pfad)

    fraktion = OParlOrganization.objects.create(
        external_id=f"{RIS}/organization/9", body=welt["body"], name="SPD-Fraktion", organization_type="Fraktion"
    )
    for organisation, name, kurz, art in (
        (fraktion.pk, "SPD-Fraktion", "SPD", "fraktion"),
        (None, "Ratsgruppe Beispiel", "Beispiel", "gruppe"),
    ):
        VorgangUrheber.objects.create(
            paper_id=welt["paper"].pk,
            body_id=welt["body"].pk,
            organisation_id=organisation,
            bezeichnung=name,
            kurzform=kurz,
            art=art,
            herkunft="title",
        )
    cache.clear()
    vorlage = _json(pfad)

    assert vorlage["originatorOrganization"] == [f"{API}/organization/{fraktion.pk}"]
    assert vorlage["mandari:originatorName"] == ["Ratsgruppe Beispiel"]
    assert vorlage["mandari:originatorSource"] == "title"
    assert vorlage["mandari:originator"] == [
        {"name": "Ratsgruppe Beispiel", "shortName": "Beispiel", "type": "gruppe"},
        {
            "name": "SPD-Fraktion",
            "shortName": "SPD",
            "type": "fraktion",
            "organization": f"{API}/organization/{fraktion.pk}",
        },
    ]
    assert pruefe(vorlage, "Paper") == []


def test_person_nennt_ihre_laufende_fraktion(welt: dict[str, Any]) -> None:
    """
    ``mandari:faction`` wie die Personenliste: aus dem RIS, sonst aus der bestätigten Zuordnung in mandari mit dem
    öffentlichen Quellenhinweis. Ohne Fraktion entfällt die Angabe.
    """
    from insight_core.models import PersonFraktion

    pfad = f"/oparl/v1/person/{welt['person'].pk}"
    assert "mandari:faction" not in _json(pfad)

    # Zuordnung in mandari: Das RIS führt keine Fraktionen (wie Münster)
    PersonFraktion.objects.create(
        person=welt["person"], body=welt["body"], bezeichnung="GRÜNE", quelle=PersonFraktion.QUELLE_HAND
    )
    cache.clear()
    person = _json(pfad)
    assert person["mandari:faction"] == {"name": "GRÜNE", "source": "mandari", "note": "redaktionell gepflegt"}
    assert pruefe(person, "Person") == []

    # Fraktion als Gremium im RIS geht vor
    fraktion = OParlOrganization.objects.create(
        external_id=f"{RIS}/organization/8",
        body=welt["body"],
        name="Fraktion Bündnis 90/Die Grünen",
        short_name="GRÜNE",
        organization_type="Fraktion",
    )
    OParlMembership.objects.create(external_id=f"{RIS}/membership/8", person=welt["person"], organization=fraktion)
    cache.clear()
    person = _json(pfad)
    assert person["mandari:faction"] == {
        "name": "Fraktion Bündnis 90/Die Grünen",
        "shortName": "GRÜNE",
        "organization": f"{API}/organization/{fraktion.pk}",
        "source": "ris",
    }
    liste = _json(f"/oparl/v1/body/{welt['body'].pk}/people")["data"]
    assert [p["mandari:faction"]["source"] for p in liste] == ["ris"]
