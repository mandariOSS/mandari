# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsvorbereitung als Befehle (Issue #1590, ``apps/work/befehle/vorbereitung.py``).

Jeder Befehl läuft auf beiden Wegen: aus den Endpunkten der Vorbereitungsseite (JSON, Multipart und Formular) mit
``ausfuehren(request, …)`` und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit Browser-Sitzung
oder Access-Token im Namen einer Person. Geprüft werden Wirkung und Antworten wie bisher, das Prüfprotokoll mit dem Weg,
dass die Seite beim Ansehen nichts anlegt, Rechte, Mandantentrennung und ungültige Inhalte.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import vorbereitung as v
from apps.work.faction.models import FactionAuditLog
from apps.work.meetings.models import (
    AgendaItemNote,
    AgendaItemPosition,
    AgendaPrivateNote,
    AgendaSpeechNote,
    AgendaSupplementaryDocument,
    FileAnnotation,
    MeetingPreparation,
    PaperComment,
)
from apps.work.meetings.serializers import decrypted
from apps.work.tasks.models import Task
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlPaper,
    OParlSource,
)

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE = ["meetings.view", "meetings.prepare", "tasks.view", "tasks.create"]
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _koerperschaft(org: Any, kennung: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {kennung}", url=f"{RIS}/{kennung}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/{kennung}/body", source=quelle, name=f"Stadt {kennung}")
    org.body = body
    org.save(update_fields=["body"])
    return body


@pytest.fixture
def body(org: Any) -> OParlBody:
    return _koerperschaft(org, "a")


@pytest.fixture
def sitzung(body: OParlBody) -> OParlMeeting:
    return OParlMeeting.objects.create(
        external_id=f"{RIS}/meeting/1", body=body, name="Rat", start=timezone.now() + timedelta(days=3)
    )


@pytest.fixture
def top(sitzung: OParlMeeting) -> OParlAgendaItem:
    return OParlAgendaItem.objects.create(
        external_id=f"{RIS}/agenda/1", meeting=sitzung, number="1", name="Haushalt", order=1
    )


@pytest.fixture
def top_mit_vorlage(body: OParlBody, sitzung: OParlMeeting) -> tuple[OParlAgendaItem, OParlPaper]:
    """TOP, der eine Vorlage berät (Verknüpfung über die Beratung)."""
    agenda_item = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/agenda/2", meeting=sitzung, number="2", name="Spielplatz", order=2
    )
    vorlage = OParlPaper.objects.create(
        external_id=f"{RIS}/paper/1", body=body, name="Antrag Spielplatz", reference="V/2026/1"
    )
    OParlConsultation.objects.create(
        external_id=f"{RIS}/consultation/1",
        body=body,
        paper=vorlage,
        agenda_item_external_id=agenda_item.external_id,
        meeting_external_id=sitzung.external_id,
        role="Entscheidung",
        authoritative=True,
    )
    return agenda_item, vorlage


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="vorbereitung@example.org")


@pytest.fixture
def kollegin(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="kollegin@example.org")


def _adresse(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def _json(client: Any, url: str, daten: dict[str, Any]) -> Any:
    return client.post(url, data=json.dumps(daten), content_type="application/json")


def _api_mit_datei(user: Any, org: Any, inhalt: dict[str, Any], datei: bytes, name: str = "gutachten.pdf") -> Any:
    """``work.supplementary_document.upload`` über die Schnittstelle als multipart/form-data (Teil body, attachment)."""
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{v.DATEI_HOCHLADEN}/v1"
    return angemeldet(user).post(
        url,
        data={"body": json.dumps(inhalt), "attachment": SimpleUploadedFile(name, datei)},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _datei_angabe(datei: bytes, name: str = "gutachten.pdf") -> dict[str, Any]:
    return {"name": name, "size": len(datei), "sha256": hashlib.sha256(datei).hexdigest()}


def _ris_datei(body: OParlBody) -> OParlFile:
    return OParlFile.objects.create(external_id=f"{RIS}/file/1", body=body, name="Anlage.pdf")


# =============================================================================
# Oberfläche
# =============================================================================


class TestOberflaeche:
    def test_ansehen_legt_keine_vorbereitung_an_erst_das_speichern(
        self, org: Any, sitzung: OParlMeeting, top: OParlAgendaItem, mitglied: Any
    ) -> None:
        client = angemeldet(mitglied.user)
        seite = client.get(_adresse("meeting_prepare", org, meeting_id=sitzung.id))

        assert seite.status_code == 200
        assert not MeetingPreparation.objects.exists()

        antwort = _json(
            client, _adresse("meeting_prepare", org, meeting_id=sitzung.id), {"notes": "Haushalt vorher besprechen"}
        )

        assert antwort.status_code == 200 and antwort.json() == {"success": True}
        vorbereitung = MeetingPreparation.objects.get(organization=org, meeting=sitzung)
        assert decrypted(vorbereitung, "notes") == "Haushalt vorher besprechen"
        assert vorbereitung.is_prepared is True and vorbereitung.prepared_by == mitglied
        # Die Seite zeigt die gespeicherten Notizen
        assert (
            "Haushalt vorher besprechen"
            in client.get(_adresse("meeting_prepare", org, meeting_id=sitzung.id)).content.decode()
        )

    def test_formular_aktionen_der_seite(self, org: Any, sitzung: OParlMeeting, mitglied: Any) -> None:
        client = angemeldet(mitglied.user)
        url = _adresse("meeting_prepare", org, meeting_id=sitzung.id)

        abgeschlossen = client.post(url, {"action": "mark_prepared"})

        assert abgeschlossen.status_code == 302 and abgeschlossen["Location"] == url
        vorbereitung = MeetingPreparation.objects.get(organization=org, meeting=sitzung)
        assert vorbereitung.is_prepared is True and vorbereitung.prepared_by == mitglied
        eintrag = protokoll(org, vorbereitung, "status")
        assert eintrag.membership_id == mitglied.pk
        assert eintrag.changes == {"vorbereitet": True, "weg": "oberflaeche"}

        client.post(url, {"action": "unmark_prepared"})
        vorbereitung.refresh_from_db()
        assert vorbereitung.is_prepared is False and vorbereitung.prepared_by is None

        client.post(url, {"action": "save_notes", "notes": "Aus dem Formular"})
        vorbereitung.refresh_from_db()
        assert decrypted(vorbereitung, "notes") == "Aus dem Formular"
        # Unbekannte Aktion: nichts passiert, zurück zur Seite
        assert client.post(url, {"action": "unbekannt"}).status_code == 302
        assert MeetingPreparation.objects.count() == 1

    def test_position_notiz_und_redebeitrag(
        self, org: Any, sitzung: OParlMeeting, top: OParlAgendaItem, mitglied: Any
    ) -> None:
        client = angemeldet(mitglied.user)
        kennungen = {"meeting_id": sitzung.id, "item_id": top.id}

        position = _json(
            client, _adresse("meeting_position_api", org, **kennungen), {"position": "for", "reasoning": "Passt."}
        )
        notiz = _json(client, _adresse("meeting_private_note_api", org, **kennungen), {"content": "Nur für mich"})
        rede = _json(
            client,
            _adresse("meeting_speech_api", org, **kennungen),
            {"title": "Haushaltsrede", "content": "<p>Rede</p><script>x</script>", "is_shared": True},
        )

        assert position.status_code == 200
        assert position.json() | {"set_by": ""} == {
            "success": True,
            "position": "for",
            "position_display": "Zustimmung",
            "position_text": "",
            "is_final": False,
            "reasoning": "Passt.",
            "outcome": "",
            "outcome_display": "",
            "speaker": "",
            "carried": None,
            "outcome_source": "",
            "deviation": False,
            "set_by": "",
        }
        assert position.json()["set_by"] == mitglied.user.get_display_name()
        assert notiz.json() == {"success": True}
        assert rede.status_code == 200 and rede.json()["is_shared"] is True
        assert rede.json()["speech"]["content"] == "<p>Rede</p>"
        assert decrypted(AgendaPrivateNote.objects.get(author=mitglied), "content") == "Nur für mich"
        gespeichert = AgendaSpeechNote.objects.get(author=mitglied)
        assert gespeichert.title == "Haushaltsrede" and gespeichert.is_shared is True
        assert AgendaItemPosition.objects.get(organization=org, agenda_item=top).set_by == mitglied

        # Teil-Saves ändern nur ihr Feld; eine unlesbare Redezeit bleibt wie bisher unbeachtet
        _json(client, _adresse("meeting_position_api", org, **kennungen), {"is_final": "on"})
        _json(client, _adresse("meeting_speech_api", org, **kennungen), {"estimated_duration": "abc"})
        assert AgendaItemPosition.objects.get(agenda_item=top).position == "for"
        assert AgendaItemPosition.objects.get(agenda_item=top).is_final is True
        assert AgendaSpeechNote.objects.get(author=mitglied).estimated_duration == 0

        geloescht = client.delete(_adresse("meeting_speech_api", org, **kennungen))
        assert geloescht.json() == {"success": True}
        assert not AgendaSpeechNote.objects.exists()
        # Auch ohne Redebeitrag bleibt Löschen ein Erfolg (wie bisher)
        assert client.delete(_adresse("meeting_speech_api", org, **kennungen)).status_code == 200

    def test_ungueltige_position_wie_bisher_400(
        self, org: Any, sitzung: OParlMeeting, top: OParlAgendaItem, mitglied: Any
    ) -> None:
        url = _adresse("meeting_position_api", org, meeting_id=sitzung.id, item_id=top.id)
        antwort = _json(angemeldet(mitglied.user), url, {"position": "maybe"})
        assert antwort.status_code == 400 and antwort.json()["error"]
        assert not AgendaItemPosition.objects.exists()

    def test_diskussion_mit_und_ohne_vorlage(
        self,
        org: Any,
        sitzung: OParlMeeting,
        top: OParlAgendaItem,
        top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper],
        mitglied: Any,
        kollegin: Any,
    ) -> None:
        client = angemeldet(mitglied.user)
        mit_vorlage, vorlage = top_mit_vorlage

        ohne = _json(
            client,
            _adresse("meeting_notes_api", org, meeting_id=sitzung.id, item_id=top.id),
            {"content": "Diskussion", "is_decision": True},
        )
        mit = _json(
            client,
            _adresse("meeting_notes_api", org, meeting_id=sitzung.id, item_id=mit_vorlage.id),
            {"content": "Zur Vorlage", "visibility": "consulting"},
        )
        leer = _json(
            client, _adresse("meeting_notes_api", org, meeting_id=sitzung.id, item_id=top.id), {"content": "  "}
        )

        assert ohne.status_code == 200 and ohne.json()["note"]["source"] == "agenda_note"
        assert ohne.json()["note"]["content"] == "Diskussion" and ohne.json()["note"]["is_decision"] is True
        assert mit.json()["note"]["source"] == "paper_comment" and mit.json()["note"]["visibility"] == "consulting"
        assert leer.status_code == 400 and leer.json() == {"error": "Content required"}
        notiz = AgendaItemNote.objects.get()
        kommentar = PaperComment.objects.get(paper=vorlage)
        assert protokoll(org, notiz, "create").changes == {"sichtbarkeit": "organization", "weg": "oberflaeche"}
        assert protokoll(org, kommentar, "create").object_repr == v.BEITRAG

        # Fremde Beiträge löschen: 404 wie bisher, eigene: gelöscht
        fremd = angemeldet(kollegin.user).delete(_adresse("meeting_note_delete", org, note_id=notiz.id))
        assert fremd.status_code == 404 and AgendaItemNote.objects.exists()
        for eintrag in (notiz, kommentar):
            assert client.delete(_adresse("meeting_note_delete", org, note_id=eintrag.id)).json() == {"success": True}
        assert not AgendaItemNote.objects.exists() and not PaperComment.objects.exists()
        assert protokoll(org, notiz, "delete").membership_id == mitglied.pk

    def test_kommentar_zur_vorlage(
        self, org: Any, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper], mitglied: Any, kollegin: Any
    ) -> None:
        _, vorlage = top_mit_vorlage
        client = angemeldet(mitglied.user)

        antwort = _json(
            client,
            _adresse("paper_comments_api", org, paper_id=vorlage.id),
            {"content": "Bitte nachfragen", "visibility": "private", "is_recommendation": "true"},
        )

        assert antwort.status_code == 200
        assert antwort.json()["comment"] | {"id": ""} == {
            "id": "",
            "content": "Bitte nachfragen",
            "visibility_display": "Nur ich",
            "is_recommendation": True,
            "author": mitglied.user.get_display_name(),
            "organization": org.name,
        }
        kommentar = PaperComment.objects.get()
        assert str(kommentar.pk) == antwort.json()["comment"]["id"]
        assert protokoll(org, kommentar, "create").changes == {"sichtbarkeit": "private", "weg": "oberflaeche"}
        fremd = angemeldet(kollegin.user).delete(_adresse("paper_comment_delete", org, comment_id=kommentar.id))
        assert fremd.status_code == 404
        weg = client.delete(_adresse("paper_comment_delete", org, comment_id=kommentar.id))
        assert weg.json() == {"success": True} and not PaperComment.objects.exists()

    def test_verweis_datei_und_entfernen(
        self,
        org: Any,
        sitzung: OParlMeeting,
        top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper],
        mitglied: Any,
        kollegin: Any,
    ) -> None:
        mit_vorlage, vorlage = top_mit_vorlage
        client = angemeldet(mitglied.user)
        url = _adresse("meeting_supplementary_api", org, meeting_id=sitzung.id, item_id=mit_vorlage.id)

        verweis = _json(
            client,
            url,
            {
                "document_type": "link",
                "title": " Gutachten ",
                "url": "https://example.org/g.pdf",
                "paper_id": str(vorlage.id),
                "share_across_committees": True,
            },
        )
        hochgeladen = client.post(
            url, {"file": SimpleUploadedFile("Plan.pdf", PDF, content_type="application/pdf"), "title": "Plan"}
        )
        unsicher = _json(client, url, {"title": "Böse", "url": "javascript:alert(1)"})

        assert verweis.status_code == 200, verweis.content
        assert verweis.json()["document"]["title"] == "Gutachten"
        assert verweis.json()["document"]["paper_id"] == str(vorlage.id)
        assert verweis.json()["document"]["share_across_committees"] is True
        assert hochgeladen.status_code == 200, hochgeladen.content
        assert hochgeladen.json()["document"]["document_type"] == "file"
        assert hochgeladen.json()["document"]["is_pdf"] is True
        assert unsicher.status_code == 400
        assert unsicher.json()["error"] == "Bitte eine Adresse mit http:// oder https:// angeben."
        datei = AgendaSupplementaryDocument.objects.get(document_type="file")
        assert (datei.title, datei.filename, datei.file_size) == ("Plan", "Plan.pdf", len(PDF))
        assert protokoll(org, datei, "create").changes == {"art": "file", "weg": "oberflaeche"}

        fremd = angemeldet(kollegin.user).delete(_adresse("meeting_supplementary_delete", org, doc_id=datei.id))
        assert fremd.status_code == 404
        for anlage in AgendaSupplementaryDocument.objects.all():
            weg = client.delete(_adresse("meeting_supplementary_delete", org, doc_id=anlage.id))
            assert weg.json() == {"success": True}
        assert not AgendaSupplementaryDocument.objects.exists()

    def test_anmerkungen_an_dateien(self, org: Any, body: OParlBody, mitglied: Any, kollegin: Any) -> None:
        ris_datei = _ris_datei(body)
        client = angemeldet(mitglied.user)
        url = _adresse("meeting_file_annotations", org, anchor_type="oparl", file_id=ris_datei.id)

        antwort = _json(client, url, {"page": "3", "content": "Zahlen prüfen"})
        leer = _json(client, url, {"content": ""})

        assert antwort.status_code == 200
        assert antwort.json()["count"] == 1
        assert antwort.json()["annotation"]["page"] == 3
        assert antwort.json()["annotation"]["content"] == "Zahlen prüfen"
        assert leer.status_code == 400 and leer.json() == {"error": "Inhalt erforderlich"}
        anmerkung = FileAnnotation.objects.get()
        assert protokoll(org, anmerkung, "create").changes == {"seite": 3, "weg": "oberflaeche"}

        loeschen = _adresse("meeting_file_annotation_delete", org, annotation_id=anmerkung.id)
        fremd = angemeldet(kollegin.user).delete(loeschen)
        assert fremd.status_code == 403 and fremd.json() == {"error": "Nur der Autor darf löschen"}
        assert client.delete(loeschen).json() == {"success": True}
        assert not FileAnnotation.objects.exists()
        unbekannt = _adresse("meeting_file_annotations", org, anchor_type="unbekannt", file_id=ris_datei.id)
        assert _json(client, unbekannt, {"content": "x"}).status_code == 404

    def test_aufgabe_aus_dem_top(self, org: Any, sitzung: OParlMeeting, top: OParlAgendaItem, mitglied: Any) -> None:
        url = _adresse("meeting_tasks_api", org, meeting_id=sitzung.id, item_id=top.id)

        antwort = _json(angemeldet(mitglied.user), url, {"title": " Rückfrage ", "assigned_to": "", "due_date": ""})

        assert antwort.status_code == 200, antwort.content
        task = Task.objects.get()
        assert antwort.json()["task"]["id"] == str(task.id) and antwort.json()["task"]["canToggle"] is True
        assert (task.title, task.related_agenda_item, task.assigned_to) == ("Rückfrage", top, mitglied)
        assert protokoll(org, task, "create").changes == {
            "status": task.status,
            "sichtbarkeit": "organization",
            "weg": "oberflaeche",
        }


# =============================================================================
# Schnittstelle
# =============================================================================


class TestSchnittstelle:
    def test_vorbereitung_der_sitzung(self, org: Any, sitzung: OParlMeeting, mitglied: Any) -> None:
        notizen = api(mitglied.user, org, v.NOTIZEN_SPEICHERN, {"meeting": str(sitzung.id), "notes": "Über die API"})
        assert notizen.status_code == 201, notizen.content
        vorbereitung = MeetingPreparation.objects.get()
        assert notizen.json()["reference"] == str(vorbereitung.pk)
        assert decrypted(vorbereitung, "notes") == "Über die API"

        wieder = api(mitglied.user, org, v.WIEDER_OEFFNEN, {"meeting": str(sitzung.id)})
        assert wieder.status_code == 201 and wieder.json()["data"] == {"is_prepared": False}
        fertig = api(mitglied.user, org, v.ABSCHLIESSEN, {"meeting": str(sitzung.id)})
        assert fertig.status_code == 201 and fertig.json()["data"] == {"is_prepared": True}
        vorbereitung.refresh_from_db()
        assert vorbereitung.is_prepared is True and MeetingPreparation.objects.count() == 1

    def test_je_top(
        self, org: Any, top: OParlAgendaItem, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper], mitglied: Any
    ) -> None:
        mit_vorlage, vorlage = top_mit_vorlage
        kennung = str(top.id)
        position = api(mitglied.user, org, v.POSITION_SPEICHERN, {"agenda_item": kennung, "outcome": "accepted"})
        notiz = api(mitglied.user, org, v.NOTIZ_SPEICHERN, {"agenda_item": kennung, "content": "Privat"})
        rede = api(
            mitglied.user,
            org,
            v.REDEBEITRAG_SPEICHERN,
            {"agenda_item": kennung, "title": "Rede", "estimated_duration": 90, "is_shared": True},
        )
        beitrag = api(mitglied.user, org, v.BEITRAG_SCHREIBEN, {"agenda_item": str(mit_vorlage.id), "content": "Ja"})

        for antwort in (position, notiz, rede, beitrag):
            assert antwort.status_code == 201, antwort.content
        assert position.json()["reference"] == str(AgendaItemPosition.objects.get().pk)
        assert AgendaItemPosition.objects.get().outcome == "accepted"
        assert notiz.json()["reference"] == str(AgendaPrivateNote.objects.get().pk)
        assert rede.json()["data"] == {"is_shared": True}
        assert AgendaSpeechNote.objects.get().estimated_duration == 90
        kommentar = PaperComment.objects.get(paper=vorlage)
        assert beitrag.json()["reference"] == str(kommentar.pk)
        assert beitrag.json()["data"] == {"source": "paper_comment"}
        # Die Browser-Sitzung gilt auch über die Adresse der Schnittstelle als Oberfläche
        assert protokoll(org, kommentar, "create").changes["weg"] == "oberflaeche"

        weg = api(mitglied.user, org, v.REDEBEITRAG_LOESCHEN, {"agenda_item": kennung})
        assert weg.status_code == 201 and weg.json()["data"] == {"deleted": True}
        nochmal = api(mitglied.user, org, v.REDEBEITRAG_LOESCHEN, {"agenda_item": kennung})
        assert nochmal.status_code == 201 and nochmal.json()["data"] == {"deleted": False}
        beitrag_weg = api(mitglied.user, org, v.BEITRAG_LOESCHEN, {"note": str(kommentar.pk)})
        assert beitrag_weg.status_code == 201 and not PaperComment.objects.exists()

    def test_kommentar_zur_vorlage(
        self, org: Any, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper], mitglied: Any
    ) -> None:
        _, vorlage = top_mit_vorlage
        antwort = api(mitglied.user, org, v.KOMMENTAR_SCHREIBEN, {"paper": str(vorlage.id), "content": "Gut"})
        assert antwort.status_code == 201, antwort.content
        kommentar = PaperComment.objects.get()
        assert kommentar.visibility == "organization" and antwort.json()["reference"] == str(kommentar.pk)
        weg = api(mitglied.user, org, v.KOMMENTAR_LOESCHEN, {"comment": str(kommentar.pk)})
        assert weg.status_code == 201 and not PaperComment.objects.exists()

    def test_anlagen_mit_datei_als_multipart(self, org: Any, top: OParlAgendaItem, mitglied: Any) -> None:
        verweis = api(
            mitglied.user,
            org,
            v.VERWEIS_ANLEGEN,
            {"agenda_item": str(top.id), "title": "Satzung", "url": "https://example.org/satzung"},
        )
        hochgeladen = _api_mit_datei(
            mitglied.user, org, {"agenda_item": str(top.id), "file": _datei_angabe(PDF), "title": "Gutachten"}, PDF
        )
        ohne_datei = api(
            mitglied.user, org, v.DATEI_HOCHLADEN, {"agenda_item": str(top.id), "file": _datei_angabe(PDF)}
        )

        assert verweis.status_code == 201, verweis.content
        assert hochgeladen.status_code == 201, hochgeladen.content
        datei = AgendaSupplementaryDocument.objects.get(document_type="file")
        assert hochgeladen.json()["reference"] == str(datei.pk)
        assert (datei.title, datei.filename, datei.mime_type) == ("Gutachten", "gutachten.pdf", "application/pdf")
        assert ohne_datei.status_code == 422
        assert ohne_datei.json()["errors"] == [{"pointer": "/file", "detail": "Datei fehlt"}]

        for anlage in AgendaSupplementaryDocument.objects.all():
            weg = api(mitglied.user, org, v.ANLAGE_ENTFERNEN, {"document": str(anlage.pk)})
            assert weg.status_code == 201
        assert not AgendaSupplementaryDocument.objects.exists()

    def test_anmerkung_an_einer_anlage(self, org: Any, top: OParlAgendaItem, mitglied: Any) -> None:
        anlage = AgendaSupplementaryDocument.objects.create(
            organization=org, added_by=mitglied, agenda_item=top, document_type="link", title="Plan", url=RIS
        )
        antwort = api(
            mitglied.user,
            org,
            v.ANMERKUNG_SCHREIBEN,
            {"anchor_type": "doc", "file": str(anlage.pk), "page": 2, "content": "Seite 2"},
        )
        assert antwort.status_code == 201, antwort.content
        anmerkung = FileAnnotation.objects.get()
        assert anmerkung.supplementary_document == anlage and anmerkung.page == 2
        assert antwort.json()["data"] == {"count": 1}
        weg = api(mitglied.user, org, v.ANMERKUNG_LOESCHEN, {"annotation": str(anmerkung.pk)})
        assert weg.status_code == 201 and not FileAnnotation.objects.exists()

    def test_aufgabe_mit_access_token(self, org: Any, top: OParlAgendaItem, mitglied: Any, kollegin: Any) -> None:
        inhalt = {
            "agenda_item": str(top.id),
            "title": "Antrag vorbereiten",
            "assigned_to": str(kollegin.pk),
            "due_date": "2026-12-15",
        }
        antwort, anwendung = mit_token(mitglied.user, org, v.AUFGABE_AUS_TOP, inhalt)

        assert antwort.status_code == 201, antwort.content
        task = Task.objects.get()
        assert (task.assigned_to, str(task.due_date), task.related_agenda_item) == (kollegin, "2026-12-15", top)
        eintrag = protokoll(org, task, "create")
        assert eintrag.changes["weg"] == "schnittstelle" and eintrag.changes["anwendung"] == anwendung


# =============================================================================
# Ablehnungen
# =============================================================================


class TestAblehnungen:
    def test_ohne_recht_403(self, org: Any, sitzung: OParlMeeting, top: OParlAgendaItem, make_member: Any) -> None:
        lesend = make_member(org, ["meetings.view", "tasks.view", "tasks.create"], email="lesend@example.org")
        for befehl, inhalt in (
            (v.NOTIZEN_SPEICHERN, {"meeting": str(sitzung.id), "notes": "x"}),
            (v.POSITION_SPEICHERN, {"agenda_item": str(top.id), "position": "for"}),
            (v.AUFGABE_AUS_TOP, {"agenda_item": str(top.id), "title": "x"}),
        ):
            antwort = api(lesend.user, org, befehl, inhalt)
            assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        ohne_aufgaben = make_member(org, ["meetings.prepare"], email="ohne-aufgaben@example.org")
        aufgabe = api(ohne_aufgaben.user, org, v.AUFGABE_AUS_TOP, {"agenda_item": str(top.id), "title": "x"})
        assert aufgabe.status_code == 403
        assert not MeetingPreparation.objects.exists() and not AgendaItemPosition.objects.exists()
        assert not Task.objects.exists()

    def test_fremder_mandant(
        self,
        org: Any,
        sitzung: OParlMeeting,
        top: OParlAgendaItem,
        top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper],
        mitglied: Any,
        make_member: Any,
    ) -> None:
        _, vorlage = top_mit_vorlage
        fremd = OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
        _koerperschaft(fremd, "b")
        fremdes_mitglied = make_member(fremd, RECHTE, email="fremd@example.org")
        notiz = AgendaItemNote(organization=org, agenda_item=top, author=mitglied)
        notiz.set_content_encrypted("Intern")  # type: ignore[attr-defined]
        notiz.save()

        for befehl, inhalt, meldung in (
            (v.NOTIZEN_SPEICHERN, {"meeting": str(sitzung.id), "notes": "x"}, v.SITZUNG_UNBEKANNT),
            (v.POSITION_SPEICHERN, {"agenda_item": str(top.id), "position": "for"}, v.TOP_UNBEKANNT),
            (v.KOMMENTAR_SCHREIBEN, {"paper": str(vorlage.id), "content": "x"}, v.VORLAGE_UNBEKANNT),
            (v.BEITRAG_LOESCHEN, {"note": str(notiz.pk)}, v.BEITRAG_UNBEKANNT),
            (v.AUFGABE_AUS_TOP, {"agenda_item": str(top.id), "title": "x"}, v.TOP_UNBEKANNT),
        ):
            antwort = api(fremdes_mitglied.user, fremd, befehl, inhalt)
            assert antwort.status_code == 404, befehl
            assert antwort.json()["detail"] == meldung
        ohne_zugang = api(fremdes_mitglied.user, org, v.POSITION_SPEICHERN, {"agenda_item": str(top.id)})
        assert ohne_zugang.status_code == 403 and ohne_zugang.json()["detail"] == befehle.KEIN_ZUGANG
        assert not MeetingPreparation.objects.exists() and not AgendaItemPosition.objects.exists()
        assert not PaperComment.objects.exists() and AgendaItemNote.objects.filter(pk=notiz.pk).exists()
        assert not Task.objects.exists()

    def test_ungueltiger_inhalt_422(
        self, org: Any, top: OParlAgendaItem, body: OParlBody, mitglied: Any, kollegin: Any
    ) -> None:
        kennung = str(top.id)
        falsche_position = api(mitglied.user, org, v.POSITION_SPEICHERN, {"agenda_item": kennung, "position": "x"})
        leer = api(mitglied.user, org, v.BEITRAG_SCHREIBEN, {"agenda_item": kennung, "content": " "})
        adresse = api(
            mitglied.user, org, v.VERWEIS_ANLEGEN, {"agenda_item": kennung, "title": "x", "url": "ftp://x.example"}
        )
        datum = api(mitglied.user, org, v.AUFGABE_AUS_TOP, {"agenda_item": kennung, "title": "x", "due_date": "1.1."})
        zu_lang = api(mitglied.user, org, v.AUFGABE_AUS_TOP, {"agenda_item": kennung, "title": "x" * 201})

        assert falsche_position.status_code == 422 and falsche_position.json()["errors"][0]["pointer"] == "/position"
        assert leer.status_code == 422 and leer.json()["type"].endswith("/unzulaessig")
        assert leer.json()["detail"] == "Content required"
        assert adresse.status_code == 422
        assert adresse.json()["detail"] == "Bitte eine Adresse mit http:// oder https:// angeben."
        assert datum.status_code == 422 and datum.json()["errors"][0]["pointer"] == "/due_date"
        assert zu_lang.status_code == 422 and zu_lang.json()["errors"][0]["pointer"] == "/title"
        assert not AgendaItemPosition.objects.exists() and not AgendaItemNote.objects.exists()
        assert not AgendaSupplementaryDocument.objects.exists() and not Task.objects.exists()

    def test_fremdes_loeschen_und_fremdes_dokument(
        self, org: Any, top: OParlAgendaItem, body: OParlBody, mitglied: Any, kollegin: Any
    ) -> None:
        from apps.work.motions.models import Motion

        privat = Motion.objects.create(organization=org, author=kollegin, title="Privat", visibility="private")
        verknuepft = api(
            mitglied.user, org, v.REDEBEITRAG_SPEICHERN, {"agenda_item": str(top.id), "linked_document": str(privat.pk)}
        )
        assert verknuepft.status_code == 403 and verknuepft.json()["detail"] == "Kein Zugriff auf dieses Dokument"
        assert not AgendaSpeechNote.objects.exists()

        anmerkung = FileAnnotation(organization=org, author=kollegin, page=1, oparl_file=_ris_datei(body))
        anmerkung.set_content_encrypted("Von der Kollegin")  # type: ignore[attr-defined]
        anmerkung.save()
        fremde_anmerkung = api(mitglied.user, org, v.ANMERKUNG_LOESCHEN, {"annotation": str(anmerkung.pk)})
        assert fremde_anmerkung.status_code == 403
        anlage = AgendaSupplementaryDocument.objects.create(
            organization=org, added_by=kollegin, agenda_item=top, document_type="link", title="Plan", url=RIS
        )
        fremde_anlage = api(mitglied.user, org, v.ANLAGE_ENTFERNEN, {"document": str(anlage.pk)})
        assert fremde_anlage.status_code == 404 and fremde_anlage.json()["detail"] == v.ANLAGE_UNBEKANNT
        assert FileAnnotation.objects.exists() and AgendaSupplementaryDocument.objects.exists()
        assert not FactionAuditLog.objects.filter(action="delete").exists()

    def test_oberflaeche_meldet_fehler_der_formular_aktion(
        self, org: Any, sitzung: OParlMeeting, mitglied: Any
    ) -> None:
        antwort = angemeldet(mitglied.user).post(
            _adresse("meeting_prepare", org, meeting_id=sitzung.id),
            {"action": "save_notes", "notes": "x" * 200001},
            follow=True,
        )
        assert antwort.status_code == 200
        assert any("zu lang" in meldung for meldung in meldungen(antwort))
        assert not MeetingPreparation.objects.exists()


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (v.NOTIZEN_SPEICHERN, v.notizen_speichern),
        (v.ABSCHLIESSEN, v.abschliessen),
        (v.WIEDER_OEFFNEN, v.wieder_oeffnen),
        (v.POSITION_SPEICHERN, v.position_speichern),
        (v.NOTIZ_SPEICHERN, v.notiz_speichern),
        (v.REDEBEITRAG_SPEICHERN, v.redebeitrag_speichern),
        (v.REDEBEITRAG_LOESCHEN, v.redebeitrag_loeschen),
        (v.REDEBEITRAG_ALS_DOKUMENT, v.redebeitrag_als_dokument),
        (v.BEITRAG_SCHREIBEN, v.beitrag_schreiben),
        (v.BEITRAG_LOESCHEN, v.beitrag_loeschen),
        (v.KOMMENTAR_SCHREIBEN, v.kommentar_schreiben),
        (v.KOMMENTAR_LOESCHEN, v.kommentar_loeschen),
        (v.VERWEIS_ANLEGEN, v.verweis_anlegen),
        (v.DATEI_HOCHLADEN, v.datei_hochladen),
        (v.ANLAGE_ENTFERNEN, v.anlage_entfernen),
        (v.ANMERKUNG_SCHREIBEN, v.anmerkung_schreiben),
        (v.ANMERKUNG_LOESCHEN, v.anmerkung_loeschen),
        (v.AUFGABE_AUS_TOP, v.aufgabe_aus_top),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
