# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Redebeitrag als Dokument (Issue #1861, Befehl ``work.agenda_speech_note.create_document``).

Aus der Sitzungsvorbereitung legt „Redebeitrag schreiben“ ein Dokument „Redebeitrag zu TOP …“ in Dokumente ›
Redebeiträge › <Sitzung> an und verknüpft es als Redebeitrag des TOPs. Geprüft: Wirkung und Ablage, Übernahme eines
bisherigen Redetexts ohne Verlust, kein zweites Dokument beim zweiten Klick, Rechte (Vorbereiten und Dokumente
anlegen), Mandantengrenze, nichtöffentliche TOPs (neutraler Titel, immer privat), „Mit Organisation teilen“ schaltet
die Sichtbarkeit des Dokuments mit, der Weg über die Schnittstelle mit Access-Token und die Seite nennt das Recht.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work.befehle import vorbereitung as v
from apps.work.meetings import services
from apps.work.meetings.models import AgendaSpeechNote
from apps.work.meetings.serializers import decrypted, set_encrypted
from apps.work.motions.models import DocumentFolder, Motion, MotionType
from apps.work.tests.befehlshilfen import angemeldet, ist_freigegebene_fachfunktion, mit_token, protokoll
from insight_core.models import OParlAgendaItem, OParlBody, OParlMeeting, OParlSource

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE = ["meetings.view", "meetings.prepare", "motions.view", "motions.create", "motions.edit"]
TEILEN = [*RECHTE, "motions.share"]
REDE_RE = re.compile(r'<script[^>]*id="vorbereitung-rede"[^>]*>(.*?)</script>', re.S)


def _koerperschaft(org: Any, kennung: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {kennung}", url=f"{RIS}/{kennung}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/{kennung}/body", source=quelle, name=f"Stadt {kennung}")
    org.body = body
    org.work_new_design = True
    org.save(update_fields=["body", "work_new_design"])
    return body


@pytest.fixture
def sitzung(org: Any) -> OParlMeeting:
    body = _koerperschaft(org, "a")
    start = timezone.make_aware(datetime(2026, 12, 17, 17, 0))
    meeting = OParlMeeting.objects.create(external_id=f"{RIS}/a/meeting/1", body=body, name="Rat", start=start)
    OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/1", meeting=meeting, number="1", name="Haushalt 2027", order=1
    )
    OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/2", meeting=meeting, number="2", name="Grundstück Hafen", order=2, public=False
    )
    return meeting


@pytest.fixture
def top(sitzung: OParlMeeting) -> OParlAgendaItem:
    return sitzung.agenda_items.get(number="1")


@pytest.fixture
def top_noe(sitzung: OParlMeeting) -> OParlAgendaItem:
    return sitzung.agenda_items.get(number="2")


def _adresse(org: Any, top: OParlAgendaItem) -> str:
    return reverse(
        "work:meeting_speech_document_api",
        kwargs={"org_slug": org.slug, "meeting_id": top.meeting_id, "item_id": top.id},
    )


def _rede_speichern(client: Any, org: Any, top: OParlAgendaItem, **felder: Any) -> Any:
    url = reverse(
        "work:meeting_speech_api", kwargs={"org_slug": org.slug, "meeting_id": top.meeting_id, "item_id": top.id}
    )
    return client.post(url, data=json.dumps(felder), content_type="application/json")


def _ordnername(ordner: Any) -> str:
    return str(ordner.name or "")


def test_legt_dokument_in_redebeitraegen_an_und_verknuepft_es(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="rede@example.org")
    client = angemeldet(ich.user)
    assert _rede_speichern(client, org, top, content="<p>Sehr geehrte Damen und Herren</p>").status_code == 200

    antwort = client.post(_adresse(org, top))

    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    dokument = Motion.objects.get()
    assert daten["created"] is True
    assert daten["editor_url"] == f"/work/{org.slug}/documents/{dokument.pk}/"
    assert daten["speech"]["linked_document"]["id"] == str(dokument.pk)
    assert daten["speech"]["content_readonly"] is True
    assert daten["speech"]["content"] == "<p>Sehr geehrte Damen und Herren</p>"
    # Ablage: Entwurf der Person, privat, Typ „Redebeitrag“, Ordner „Redebeiträge“ / „Rat, 17.12.2026“
    assert dokument.title == "Redebeitrag zu TOP 1: Haushalt 2027"
    assert dokument.author == ich and dokument.responsible == ich
    assert dokument.status == "draft" and dokument.visibility == "private"
    assert dokument.related_meeting_id == top.meeting_id
    typ = cast(Any, dokument).document_type
    assert typ.slug == services.REDE_TYP_SLUG and typ.name == "Redebeitrag" and typ.is_submittable is False
    ordner = cast(Any, dokument).folder
    assert _ordnername(ordner) == "Rat, 17.12.2026"
    assert _ordnername(ordner.parent) == "Redebeiträge" and ordner.parent.parent is None
    assert decrypted(dokument, "content") == "<p>Sehr geehrte Damen und Herren</p>"
    # Der bisherige Text bleibt am Redebeitrag gespeichert
    rede = AgendaSpeechNote.objects.get(author=ich)
    assert rede.linked_document_id == dokument.pk
    assert decrypted(rede, "content") == "<p>Sehr geehrte Damen und Herren</p>"
    assert protokoll(org, dokument, "create").changes["weg"] == "oberflaeche"


def test_zweiter_aufruf_legt_nichts_an_und_ordner_werden_wiederverwendet(
    org: Any, top: OParlAgendaItem, top_noe: OParlAgendaItem, make_member: Any
) -> None:
    ich = make_member(org, RECHTE, email="rede@example.org")
    client = angemeldet(ich.user)

    erst = client.post(_adresse(org, top)).json()
    nochmal = client.post(_adresse(org, top)).json()
    anderer_top = client.post(_adresse(org, top_noe)).json()

    assert erst["created"] is True and nochmal["created"] is False
    assert nochmal["speech"]["linked_document"]["id"] == erst["speech"]["linked_document"]["id"]
    assert anderer_top["created"] is True
    assert Motion.objects.count() == 2
    assert DocumentFolder.objects.filter(organization=org).count() == 2
    assert MotionType.objects.filter(organization=org, slug=services.REDE_TYP_SLUG).count() == 1


def test_geloeschtes_dokument_wird_ersetzt(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="rede@example.org")
    client = angemeldet(ich.user)
    alt = client.post(_adresse(org, top)).json()["speech"]["linked_document"]["id"]
    Motion.objects.filter(pk=alt).update(status="deleted")

    neu = client.post(_adresse(org, top)).json()

    assert neu["created"] is True and neu["speech"]["linked_document"]["id"] != alt
    assert AgendaSpeechNote.objects.get(author=ich).linked_document_id == Motion.objects.exclude(pk=alt).get().pk


def test_ohne_recht_auf_dokumente_403(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, ["meetings.view", "meetings.prepare"], email="ohne@example.org")

    antwort = angemeldet(ich.user).post(_adresse(org, top))

    assert antwort.status_code == 403
    assert not Motion.objects.exists() and not AgendaSpeechNote.objects.exists()
    assert not DocumentFolder.objects.exists()


def test_fremder_top_404(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    andere = cast(Any, OrganizationFactory)(name="Andere Fraktion", slug="andere-fraktion")
    _koerperschaft(andere, "b")
    fremd = make_member(andere, RECHTE, email="fremd@example.org")

    antwort = angemeldet(fremd.user).post(_adresse(andere, top))

    assert antwort.status_code == 404
    assert not Motion.objects.exists() and not AgendaSpeechNote.objects.exists()


def test_nichtoeffentlicher_top_neutraler_titel_und_immer_privat(
    org: Any, top_noe: OParlAgendaItem, make_member: Any
) -> None:
    ich = make_member(org, TEILEN, email="noe@example.org")
    client = angemeldet(ich.user)
    _rede_speichern(client, org, top_noe, is_shared=True)

    client.post(_adresse(org, top_noe))
    _rede_speichern(client, org, top_noe, is_shared=True)

    dokument = Motion.objects.get()
    assert dokument.title == "Redebeitrag zu TOP 2 (nichtöffentlich)"
    assert "Grundstück" not in dokument.title
    assert dokument.visibility == "private"


def test_teilen_schaltet_sichtbarkeit_des_dokuments_mit(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, TEILEN, email="teilen@example.org")
    client = angemeldet(ich.user)
    client.post(_adresse(org, top))
    dokument = Motion.objects.get()

    _rede_speichern(client, org, top, is_shared=True)
    dokument.refresh_from_db()
    assert dokument.visibility == "organization"
    assert protokoll(org, dokument, "update").changes["weg"] == "oberflaeche"

    _rede_speichern(client, org, top, is_shared=False)
    dokument.refresh_from_db()
    assert dokument.visibility == "private"


def test_ohne_recht_zu_teilen_bleibt_das_dokument_privat(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="privat@example.org")
    client = angemeldet(ich.user)
    client.post(_adresse(org, top))

    _rede_speichern(client, org, top, is_shared=True)

    assert Motion.objects.get().visibility == "private"
    assert AgendaSpeechNote.objects.get(author=ich).is_shared is True


def test_fremd_verknuepftes_dokument_bleibt_unveraendert(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    """Teilen schaltet nur das Dokument um, das Work für den Redebeitrag angelegt hat."""
    ich = make_member(org, TEILEN, email="eigenes@example.org")
    eigenes = Motion.objects.create(organization=org, author=ich, title="Eigene Rede", visibility="private")
    rede = AgendaSpeechNote.objects.create(organization=org, author=ich, agenda_item=top, linked_document=eigenes)
    set_encrypted(rede, "content", "")
    rede.save()
    client = angemeldet(ich.user)

    antwort = client.post(_adresse(org, top)).json()
    _rede_speichern(client, org, top, is_shared=True)

    assert antwort["created"] is False and antwort["speech"]["linked_document"]["id"] == str(eigenes.pk)
    eigenes.refresh_from_db()
    assert eigenes.visibility == "private" and Motion.objects.count() == 1


def test_schnittstelle_mit_access_token(org: Any, top: OParlAgendaItem, make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="token@example.org")

    antwort, _client_id = mit_token(ich.user, org, v.REDEBEITRAG_ALS_DOKUMENT, {"agenda_item": str(top.id)})

    assert antwort.status_code == 201, antwort.content
    dokument = Motion.objects.get()
    assert antwort.json()["data"] == {"document": str(dokument.pk), "created": True}
    assert AgendaSpeechNote.objects.get(author=ich).linked_document_id == dokument.pk
    assert protokoll(org, dokument, "create").changes["weg"] == "schnittstelle"


def test_ein_weg_fuer_oberflaeche_und_schnittstelle() -> None:
    assert ist_freigegebene_fachfunktion(v.REDEBEITRAG_ALS_DOKUMENT, v.redebeitrag_als_dokument)


@pytest.mark.parametrize(("rechte", "erwartet"), [(RECHTE, True), (["meetings.view", "meetings.prepare"], False)])
def test_seite_nennt_das_recht_auf_dokumente(
    org: Any, sitzung: OParlMeeting, make_member: Any, rechte: list[str], erwartet: bool
) -> None:
    ich = make_member(org, rechte, email="seite@example.org")

    antwort = angemeldet(ich.user).get(f"/work/{org.slug}/meetings/{sitzung.id}/prepare/")

    assert antwort.status_code == 200
    treffer = REDE_RE.search(antwort.content.decode())
    assert treffer, "json_script #vorbereitung-rede fehlt"
    assert json.loads(treffer.group(1)) == {"darfDokument": erwartet}
