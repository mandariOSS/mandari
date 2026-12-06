# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Diskussion der Sitzungsvorbereitung (Issue #1697, Teil 3).

Beiträge am TOP (``AgendaItemNote``) und Kommentare an der Vorlage (``PaperComment``) kommen als Chiffrat aus dem
Browser; Mitglieder der Gruppe schreiben keinen Klartext mehr, Sichtbarkeit ist immer die Organisation. Thread,
Konfiguration der Seite, Prüfprotokoll und Auskunft enthalten keinen Text.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.work.befehle import vorbereitung as v
from apps.work.e2e import dienste
from apps.work.e2e.models import matrix_kennung
from apps.work.faction.models import FactionAuditLog
from apps.work.meetings.models import AgendaItemNote, PaperComment
from insight_core.models import OParlAgendaItem, OParlBody, OParlConsultation, OParlMeeting, OParlPaper, OParlSource

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE = ["meetings.view", "meetings.prepare"]
CHIFFRAT = {
    "algorithm": dienste.MEGOLM,
    "ciphertext": "AwgAEnACgAkLmt6qF84IK++J7UDH2Za1YVchHyprqTqsg",
    "session_id": "hOUL2nDjTsVBnoSw3ZHdi2Mzj1lzKiXOIlMNr6BTHeQ",
}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def body(org: Any) -> OParlBody:
    quelle = OParlSource.objects.create(name="RIS e2e", url=f"{RIS}/e2e/system")
    koerperschaft = OParlBody.objects.create(external_id=f"{RIS}/e2e/body", source=quelle, name="Stadt")
    org.body = koerperschaft
    org.save(update_fields=["body"])
    return koerperschaft


@pytest.fixture
def sitzung(body: OParlBody) -> OParlMeeting:
    return OParlMeeting.objects.create(
        external_id=f"{RIS}/e2e/meeting", body=body, name="Rat", start=timezone.now() + timedelta(days=3)
    )


@pytest.fixture
def top(sitzung: OParlMeeting) -> OParlAgendaItem:
    return OParlAgendaItem.objects.create(
        external_id=f"{RIS}/e2e/agenda/1", meeting=sitzung, number="1", name="Bericht", order=1
    )


@pytest.fixture
def top_mit_vorlage(body: OParlBody, sitzung: OParlMeeting) -> tuple[OParlAgendaItem, OParlPaper]:
    agenda_item = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/e2e/agenda/2", meeting=sitzung, number="2", name="Spielplatz", order=2
    )
    vorlage = OParlPaper.objects.create(external_id=f"{RIS}/e2e/paper", body=body, name="Antrag", reference="V/1")
    OParlConsultation.objects.create(
        external_id=f"{RIS}/e2e/consultation",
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
    return make_member(org, RECHTE, email="vorbereitung-e2e@example.org")


@pytest.fixture
def aktiv(org: Any) -> Any:
    dienste.setze_aktiv(org, True)
    return org


def _verschluesselt(user: Any, org: Any, top: OParlAgendaItem, **weiter: Any) -> Any:
    inhalt = {"agenda_item": str(top.id), "comment": str(uuid.uuid4()), "ciphertext": json.dumps(CHIFFRAT), **weiter}
    return api(user, org, v.VERSCHLUESSELT_SCHREIBEN, inhalt)


def test_klartext_gesperrt_wenn_eingeschaltet(aktiv: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    beitrag = api(mitglied.user, aktiv, v.BEITRAG_SCHREIBEN, {"agenda_item": str(top.id), "content": "Geheim"})
    assert beitrag.status_code == 409
    assert beitrag.json()["detail"] == v.NUR_VERSCHLUESSELT
    assert not AgendaItemNote.objects.exists()


def test_beitrag_am_top_ohne_vorlage(aktiv: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    antwort = _verschluesselt(mitglied.user, aktiv, top, is_decision=True)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["source"] == "agenda_note"
    notiz = AgendaItemNote.objects.get()
    assert notiz.ist_verschluesselt and notiz.visibility == "organization" and notiz.is_decision
    assert notiz.e2e_inhalt == {"absender": matrix_kennung(mitglied.pk), "inhalt": CHIFFRAT}
    assert cast(Any, notiz).get_content_decrypted() == ""
    eintrag = FactionAuditLog.objects.filter(organization=aktiv, action="create").latest("created_at")
    assert CHIFFRAT["ciphertext"] not in json.dumps(eintrag.changes)


def test_kommentar_an_der_vorlage(
    aktiv: Any, mitglied: Any, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper]
) -> None:
    agenda_item, vorlage = top_mit_vorlage
    antwort = _verschluesselt(mitglied.user, aktiv, agenda_item)
    assert antwort.status_code == 201, antwort.content
    kommentar = PaperComment.objects.get()
    assert kommentar.paper_id == vorlage.pk and kommentar.ist_verschluesselt
    assert kommentar.visibility == "organization"


def test_seite_und_server_nehmen_dieselbe_vorlage(body: OParlBody, sitzung: OParlMeeting) -> None:
    """Zwei Vorlagen an einem TOP: Die erste der Seite ist die, an die der Server die Diskussion hängt."""
    from apps.work.meetings import selectors

    agenda_item = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/e2e/agenda/3", meeting=sitzung, number="3", name="Haushalt", order=3
    )
    # In umgekehrter Reihenfolge der Kennungen angelegt: Die Reihenfolge der Abfrage allein entschiede anders
    for kennung, name in (("ffffffff-0000-4000-8000-000000000001", "B"), ("00000000-0000-4000-8000-000000000002", "A")):
        vorlage = OParlPaper.objects.create(external_id=f"{RIS}/e2e/paper/{name}", body=body, name=name)
        OParlConsultation.objects.create(
            id=uuid.UUID(kennung),
            external_id=f"{RIS}/e2e/consultation/{name}",
            body=body,
            paper=vorlage,
            agenda_item_external_id=agenda_item.external_id,
            meeting_external_id=sitzung.external_id,
        )
    erste = selectors.prefetch_papers_for_agenda_items([agenda_item])[agenda_item.id][0]
    assert erste == selectors.get_primary_paper_for_item(agenda_item)
    assert erste.name == "A"


def test_vorlage_des_browsers_muss_stimmen(
    aktiv: Any, mitglied: Any, top: OParlAgendaItem, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper]
) -> None:
    """Der Browser bindet an die Vorlage, die er zeigt; weicht die des Servers ab, lieber 409 als unlesbar."""
    agenda_item, vorlage = top_mit_vorlage
    assert _verschluesselt(mitglied.user, aktiv, agenda_item, paper="").status_code == 409
    assert _verschluesselt(mitglied.user, aktiv, top, paper=str(vorlage.pk)).status_code == 409
    assert not PaperComment.objects.exists() and not AgendaItemNote.objects.exists()
    assert _verschluesselt(mitglied.user, aktiv, agenda_item, paper=str(vorlage.pk)).status_code == 201
    assert _verschluesselt(mitglied.user, aktiv, top, paper="").status_code == 201


def test_thread_liefert_angaben_zum_entschluesseln(
    aktiv: Any, mitglied: Any, sitzung: OParlMeeting, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper]
) -> None:
    agenda_item, vorlage = top_mit_vorlage
    _verschluesselt(mitglied.user, aktiv, agenda_item)
    url = reverse(
        "work:meeting_notes_api",
        kwargs={"org_slug": aktiv.slug, "meeting_id": sitzung.id, "item_id": agenda_item.id},
    )
    notes = angemeldet(mitglied.user).get(url).json()["notes"]
    assert len(notes) == 1
    assert notes[0]["content"] == "" and notes[0]["source"] == "paper_comment"
    assert notes[0]["e2e"]["art"] == "vorgang" and notes[0]["e2e"]["ort"] == str(vorlage.pk)
    assert notes[0]["e2e"]["ereignis"]["content"] == CHIFFRAT


def test_oberflaeche_sendet_verschluesselt(aktiv: Any, mitglied: Any, sitzung: OParlMeeting, top: Any) -> None:
    url = reverse(
        "work:meeting_notes_api", kwargs={"org_slug": aktiv.slug, "meeting_id": sitzung.id, "item_id": top.id}
    )
    kennung = str(uuid.uuid4())
    daten = {"e2e": True, "comment": kennung, "ciphertext": json.dumps(CHIFFRAT), "is_decision": False}
    antwort = angemeldet(mitglied.user).post(url, data=json.dumps(daten), content_type="application/json")
    assert antwort.status_code == 200, antwort.content
    assert antwort.json()["note"]["id"] == kennung and antwort.json()["note"]["content"] == ""
    assert AgendaItemNote.objects.get(pk=kennung).ist_verschluesselt


def test_stelle_beim_verschluesseln(
    aktiv: Any, mitglied: Any, top: OParlAgendaItem, top_mit_vorlage: tuple[OParlAgendaItem, OParlPaper]
) -> None:
    """Der Server merkt sich, woran der Browser gebunden hat: TOP ohne Vorlage bzw. die Vorlage."""
    agenda_item, vorlage = top_mit_vorlage
    assert _verschluesselt(mitglied.user, aktiv, top).status_code == 201
    assert _verschluesselt(mitglied.user, aktiv, agenda_item, paper=str(vorlage.pk)).status_code == 201
    assert AgendaItemNote.objects.get().e2e_ort == top.pk
    assert PaperComment.objects.get().e2e_ort == vorlage.pk


def test_klartext_ohne_stelle(org: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    antwort = api(mitglied.user, org, v.BEITRAG_SCHREIBEN, {"agenda_item": str(top.id), "content": "Offen"})
    assert antwort.status_code == 201, antwort.content
    notiz = AgendaItemNote.objects.get()
    assert not notiz.ist_verschluesselt and notiz.e2e_ort is None


def test_thread_meldet_umgehaengte_beitraege(
    aktiv: Any, mitglied: Any, sitzung: OParlMeeting, top: OParlAgendaItem
) -> None:
    """
    Nach einer Neuveröffentlichung im RIS hängt der Beitrag am Nachfolger, verschlüsselt war er am bisherigen TOP. Der
    Thread nennt beides; ob der Beitrag dorthin gehört, prüft der Browser gegen den Klartext (ADR-Nachtrag 05.12.).
    """
    _verschluesselt(mitglied.user, aktiv, top)
    nachfolger = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/e2e/agenda/1-neu", meeting=sitzung, number="1", name="Bericht", order=1
    )
    # wie ``apps.work.ris.verknuepfungen``: nur der Fremdschlüssel
    AgendaItemNote.objects.update(agenda_item=nachfolger)

    def thread(item: OParlAgendaItem) -> list[dict[str, Any]]:
        url = reverse(
            "work:meeting_notes_api", kwargs={"org_slug": aktiv.slug, "meeting_id": sitzung.id, "item_id": item.id}
        )
        return cast(list[dict[str, Any]], angemeldet(mitglied.user).get(url).json()["notes"])

    angaben = thread(nachfolger)[0]["e2e"]
    assert angaben["ort"] == str(nachfolger.id)
    assert angaben["umgehaengt"] == {"von": str(top.id)}
    assert angaben["ereignis"]["content"] == CHIFFRAT

    AgendaItemNote.objects.update(agenda_item=top)  # Rückweg
    assert "umgehaengt" not in thread(top)[0]["e2e"]


def test_seite_kennt_den_schalter(aktiv: Any, mitglied: Any, sitzung: OParlMeeting, top: Any) -> None:
    import re

    url = reverse("work:meeting_prepare", kwargs={"org_slug": aktiv.slug, "meeting_id": sitzung.id})
    seite = angemeldet(mitglied.user).get(url)
    assert seite.status_code == 200
    treffer = re.search(r'<script[^>]*id="prepare-config"[^>]*>(.*?)</script>', seite.content.decode(), re.S)
    assert treffer is not None
    assert json.loads(treffer.group(1))["e2e"] == {"aktiv": True, "org": aktiv.slug}


def test_ohne_verschluesselung_kein_verschluesselter_beitrag(org: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    assert _verschluesselt(mitglied.user, org, top).status_code == 409
    assert not AgendaItemNote.objects.exists()


def test_doppelte_kennung(aktiv: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    kennung = str(uuid.uuid4())
    assert _verschluesselt(mitglied.user, aktiv, top, comment=kennung).status_code == 201
    assert _verschluesselt(mitglied.user, aktiv, top, comment=kennung).status_code == 409


def test_auskunft_nennt_keinen_text(aktiv: Any, mitglied: Any, top: OParlAgendaItem) -> None:
    from apps.work.organization import export_service

    _verschluesselt(mitglied.user, aktiv, top)
    daten = export_service.dsgvo_export_service.collect_user_data(
        user=mitglied.user, membership=mitglied, organization=aktiv
    )
    text = json.dumps(daten, default=str, ensure_ascii=False)
    assert CHIFFRAT["ciphertext"] not in text
    assert export_service.E2E_HINWEIS in text


def test_ein_weg() -> None:
    assert ist_freigegebene_fachfunktion(v.VERSCHLUESSELT_SCHREIBEN, v.verschluesselt_schreiben)
