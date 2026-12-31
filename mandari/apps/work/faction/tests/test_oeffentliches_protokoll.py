# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Seite eines genehmigten Fraktionsprotokolls: nur der öffentliche Teil.

Ein Unterpunkt gehört zum nichtöffentlichen Teil, wenn er selbst oder ein übergeordneter Tagesordnungspunkt es
ist (``apps.work.faction.visibility``). Das gilt auch für die Seite ohne Anmeldung: Sie zeigt von ihm weder Titel
noch Beschreibung noch Protokolleinträge, auch wenn an seiner eigenen Zeile „öffentlich“ steht.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.work.faction.models import FactionAgendaItem, FactionMeeting, FactionProtocolEntry
from insight_core import portaldomains, publication
from insight_core.models import OParlAgendaItem, OParlBody, OParlMeeting, OParlSource
from insight_core.services import vorgangsauswahl

pytestmark = pytest.mark.django_db

OEFFENTLICH = "Haushalt 2027"
UNTERPUNKT = "Zuschuss Sportverein"
NICHTOEFFENTLICH = "Vertragssache Grundstück"
ERBT = "Angebot der Bietergemeinschaft"
ERBT_TIEF = "Preisspiegel der Angebote"
BESCHREIBUNG = "Kaufpreis und Vertragspartner"
EINTRAG = "Die Fraktion lehnt das Angebot ab"
EINTRAG_OEFFENTLICH = "Der Zuschuss wird befürwortet"


def _eintrag(meeting: FactionMeeting, item: FactionAgendaItem, text: str, order: int) -> None:
    eintrag: Any = FactionProtocolEntry(meeting=meeting, agenda_item=item, entry_type="note", order=order)
    eintrag.set_content_encrypted(text)
    eintrag.save()


@pytest.fixture
def seite(org: Any) -> str:
    """Genehmigtes Protokoll einer veröffentlichenden Fraktion; liefert die Adresse der öffentlichen Seite."""
    quelle = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/1", source=quelle, name="Stadt Test", slug="stadt-test"
    )
    org.body = body
    org.publish_protocols = True
    org.save(update_fields=["body", "publish_protocols"])
    meeting = FactionMeeting.objects.create(
        organization=org, title="Fraktionssitzung", start=timezone.now() - timedelta(days=1), status="planned"
    )
    FactionMeeting.objects.filter(pk=meeting.pk).update(status="completed", protocol_status="approved")

    oeffentlich = FactionAgendaItem.objects.create(
        meeting=meeting, number="1", title=OEFFENTLICH, visibility="public", order=1
    )
    unterpunkt = FactionAgendaItem.objects.create(
        meeting=meeting, number="1.1", title=UNTERPUNKT, visibility="public", parent=oeffentlich, order=2
    )
    intern = FactionAgendaItem.objects.create(
        meeting=meeting, number="N1", title=NICHTOEFFENTLICH, visibility="internal", order=3
    )
    # Die Zeile sagt „öffentlich“, der übergeordnete TOP ist nichtöffentlich: etwa nach dem Verschieben des TOPs
    erbt: Any = FactionAgendaItem(
        meeting=meeting, number="N1.1", title=ERBT, visibility="public", parent=intern, order=4
    )
    erbt.set_description_encrypted(BESCHREIBUNG)
    erbt.save()
    erbt_tief = FactionAgendaItem.objects.create(
        meeting=meeting, number="N1.1.1", title=ERBT_TIEF, visibility="public", parent=erbt, order=5
    )
    _eintrag(meeting, cast(FactionAgendaItem, erbt), EINTRAG, 1)
    _eintrag(meeting, erbt_tief, EINTRAG, 2)
    _eintrag(meeting, unterpunkt, EINTRAG_OEFFENTLICH, 3)
    return reverse("public_protocol_detail", kwargs={"body_slug": body.slug, "meeting_id": meeting.pk})


def test_unterpunkte_eines_nichtoeffentlichen_tops_fehlen(client: Client, seite: str) -> None:
    antwort = client.get(seite)

    assert antwort.status_code == 200
    html = antwort.content.decode()
    for text in (NICHTOEFFENTLICH, ERBT, ERBT_TIEF, BESCHREIBUNG, EINTRAG):
        assert text not in html, text


def test_oeffentliche_tops_und_ihre_unterpunkte_bleiben(client: Client, seite: str) -> None:
    html = client.get(seite).content.decode()

    for text in (OEFFENTLICH, UNTERPUNKT, EINTRAG_OEFFENTLICH):
        assert text in html, text


RIS_NOE = "Erwerb Grundstück Hafenstraße"
RIS_NOE_UNTERPUNKT = "Wertgutachten"
RIS_NOE_EINTRAG = "Die Fraktion stimmt dem Kaufpreis zu"
RIS_OE = "Radweg Ringstraße"


def test_tops_mit_bezug_zu_nichtoeffentlichem_ris_top_fehlen(client: Client, seite: str) -> None:
    """Hat die Fraktion einen TOP öffentlich gestellt, der im Rat nichtöffentlich beraten wird, bleibt er draußen."""
    meeting = FactionMeeting.objects.get()
    body = OParlBody.objects.get()
    rat = OParlMeeting.objects.create(external_id="https://ris.example.org/meeting/1", body=body, name="Rat")
    noe = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/1", meeting=rat, number="N3", order=30, public=False
    )
    oe = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/2", meeting=rat, number="7", order=7, public=True
    )
    mit_noe = FactionAgendaItem.objects.create(
        meeting=meeting, number="2", title=RIS_NOE, visibility="public", order=6, related_agenda_item=noe
    )
    unterpunkt = FactionAgendaItem.objects.create(
        meeting=meeting, number="2.1", title=RIS_NOE_UNTERPUNKT, visibility="public", parent=mit_noe, order=7
    )
    FactionAgendaItem.objects.create(
        meeting=meeting, number="3", title=RIS_OE, visibility="public", order=8, related_agenda_item=oe
    )
    _eintrag(meeting, mit_noe, RIS_NOE_EINTRAG, 4)
    _eintrag(meeting, unterpunkt, RIS_NOE_EINTRAG, 5)

    html = client.get(seite).content.decode()

    for text in (RIS_NOE, RIS_NOE_UNTERPUNKT, RIS_NOE_EINTRAG):
        assert text not in html, text
    assert RIS_OE in html


@pytest.mark.parametrize(("eigene", "erwartet"), [(True, 200), (False, 404)])
def test_domain_einer_kommune_zeigt_nur_ihre_protokolle(
    client: Client, seite: str, eigene: bool, erwartet: int
) -> None:
    """Auf der eigenen Domain einer Kommune (Epic #2040) fehlen Liste und Protokolle der anderen."""
    body = OParlBody.objects.get(slug="stadt-test")
    domain = portaldomains.Domain(
        kennung="1",
        host="ris.example.org",
        body_id=str(body.pk) if eigene else "andere",
        slug="stadt",
        kommune="Stadt",
        aktiv=True,
        haupt="",
    )
    with portaldomains.anfrage_an(domain):
        assert client.get(seite).status_code == erwartet
        assert client.get(reverse("public_protocols", args=[body.slug])).status_code == erwartet


def test_navigation_und_archivhinweis_wie_auf_den_seiten_des_portals(
    client: Client, seite: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die Seiten gehören zu Work, stehen aber in der Hülle des Bürgerportals (Issue #1732)."""
    body = OParlBody.objects.get(slug="stadt-test")
    monkeypatch.setattr(vorgangsauswahl, "bereiche", lambda body: {"themen", "stadtteile"})
    monkeypatch.setattr(publication, "body_state", lambda pk: publication.BodyState(publication.ARCHIVED))
    client.get(reverse("insight_core:insight:set_body", args=[body.pk]))
    for adresse in (seite, reverse("public_protocols", args=[body.slug])):
        html = client.get(adresse).content.decode()
        for bereich in ("portal_topic_list", "portal_district_list"):
            assert reverse(f"insight_core:insight:{bereich}", args=[body.slug]) in html, (adresse, bereich)
        assert "Archiv – nicht mehr aktuell." in html, adresse


def _liste(client: Client, **angaben: str) -> Any:
    return client.get(reverse("public_protocols", args=["stadt-test"]), angaben)


def test_liste_nach_jahr_und_suche(client: Client, seite: str) -> None:
    jahr = str(FactionMeeting.objects.get().start.year)

    for angaben in ({}, {"year": jahr}, {"q": "fraktionssitzung"}):
        assert seite in _liste(client, **angaben).content.decode(), angaben
    # Eine Jahreszahl, die es nicht gibt, filtert nicht; die Seite antwortet
    for unsinn in ("abc", "1900", "²"):
        antwort = _liste(client, year=unsinn)
        assert antwort.status_code == 200
        assert seite in antwort.content.decode()


def test_suche_ohne_treffer_behaelt_das_suchfeld(client: Client, seite: str) -> None:
    html = _liste(client, q="Tarif & Gebühr").content.decode()

    assert seite not in html
    assert "Keine Protokolle entsprechen Ihrer Suche." in html
    assert 'value="Tarif &amp; Gebühr"' in html


def test_weiter_und_zurueck_nur_zu_veroeffentlichten_protokollen(client: Client, seite: str) -> None:
    """Eine genehmigte, aber nicht abgeschlossene Sitzung hat keine öffentliche Seite, also auch keinen Link."""
    sitzung = FactionMeeting.objects.get()
    weitere = {
        status: FactionMeeting.objects.create(
            organization=sitzung.organization, title=f"Sitzung {status}", start=sitzung.start - timedelta(days=tage)
        )
        for tage, status in ((7, "cancelled"), (14, "completed"))
    }
    for status, andere in weitere.items():
        FactionMeeting.objects.filter(pk=andere.pk).update(status=status, protocol_status="approved")

    antwort = client.get(seite)

    assert antwort.context["previous_meeting"].pk == weitere["completed"].pk
    assert antwort.context["next_meeting"] is None
    assert str(weitere["cancelled"].pk) not in antwort.content.decode()


def test_ohne_freigabe_der_organisation_keine_seite(client: Client, seite: str) -> None:
    organisation = FactionMeeting.objects.get().organization
    organisation.publish_protocols = False
    organisation.save(update_fields=["publish_protocols"])

    assert client.get(seite).status_code == 404
    assert seite not in _liste(client).content.decode()
