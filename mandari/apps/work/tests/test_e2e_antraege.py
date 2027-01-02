# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Kommentare an Dokumenten (Issue #1697, Teil 2) und die frühere Schlüsselsicherung.

Mitglieder der Gruppe schreiben nur verschlüsselt (Kommentar, Antwort, Notiz zum Vorschlag); der Vorschlag selbst und
die markierte Stelle bleiben Dokumenttext. Gäste gehören nicht zur Gruppe und kommentieren wie bisher. Der Editor
bekommt die Angaben zum Entschlüsseln, Benachrichtigung und Auskunft enthalten keinen Text.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.work.e2e import dienste
from apps.work.e2e.models import E2ESicherung, E2ETresor, matrix_kennung, raum_kennung
from apps.work.faction.models import FactionAuditLog
from apps.work.motions.models import Motion, MotionComment, MotionShare
from apps.work.notifications.models import Notification

from .befehlshilfen import angemeldet, api

pytestmark = pytest.mark.django_db

EDIT = ["motions.view", "motions.view_drafts", "motions.edit", "motions.comment"]
CHIFFRAT = {
    "algorithm": dienste.MEGOLM,
    "ciphertext": "AwgAEnACgAkLmt6qF84IK++J7UDH2Za1YVchHyprqTqsg",
    "session_id": "hOUL2nDjTsVBnoSw3ZHdi2Mzj1lzKiXOIlMNr6BTHeQ",
}
XHR: dict[str, Any] = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
CONFIG_RE = re.compile(r'<script[^>]*id="document-editor-config"[^>]*>(.*?)</script>', re.S)
PASSWORT = "Konto-Passwort-fuer-Tests-123"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def anna(org: Any, make_member: Any) -> Any:
    return make_member(org, EDIT, email="anna-dok@example.org")


@pytest.fixture
def ben(org: Any, make_member: Any) -> Any:
    return make_member(org, EDIT, email="ben-dok@example.org")


@pytest.fixture
def aktiv(org: Any) -> Any:
    dienste.setze_aktiv(org, True)
    return org


@pytest.fixture
def motion(org: Any, anna: Any) -> Motion:
    m = Motion.objects.create(organization=org, author=anna, title="Antrag Radweg", visibility="organization")
    cast(Any, m).set_content_encrypted("<p>Die Verwaltung prüft den Radweg.</p>")
    m.save()
    return m


def url(org: Any, motion: Motion) -> str:
    return reverse("work:document_comment", kwargs={"org_slug": org.slug, "motion_id": motion.id})


def verschluesselt(client: Any, org: Any, motion: Motion, **felder: str) -> Any:
    daten = {"e2e": "1", "comment": str(uuid.uuid4()), "ciphertext": json.dumps(CHIFFRAT), **felder}
    return client.post(url(org, motion), daten, **XHR)


def test_mitglied_schreibt_nur_verschluesselt(aktiv: Any, ben: Any, motion: Motion) -> None:
    antwort = api(ben.user, aktiv, "work.comment.create", {"document": str(motion.pk), "content": "Geheim"})
    assert antwort.status_code == 409
    assert not MotionComment.objects.exists()


def test_verschluesselter_kommentar_ueber_den_editor(
    aktiv: Any, anna: Any, ben: Any, motion: Motion, django_capture_on_commit_callbacks: Any
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        antwort = verschluesselt(angemeldet(ben.user), aktiv, motion, selected_text="Radweg", mark_id=str(uuid.uuid4()))
    assert antwort.status_code == 200, antwort.content
    kommentar = MotionComment.objects.get()
    assert kommentar.content == "" and kommentar.ist_verschluesselt
    assert kommentar.e2e_inhalt == {"absender": matrix_kennung(ben.pk), "inhalt": CHIFFRAT}
    assert kommentar.selected_text == "Radweg"
    assert antwort.json()["comment"]["content"] == ""
    eintrag = FactionAuditLog.objects.get(organization=aktiv, object_id=kommentar.pk, action="create")
    assert CHIFFRAT["ciphertext"] not in json.dumps(eintrag.changes)
    for nachricht in Notification.objects.filter(recipient=anna):
        assert CHIFFRAT["ciphertext"] not in nachricht.message
        assert "Verschlüsselter Kommentar" in nachricht.message


def _mit_vorschlag(text: str) -> list[MotionComment]:
    """Kommentare mit diesem Änderungsvorschlag; er ist mit dem Mandantenschlüssel verschlüsselt (#1695), deshalb nach
    dem Laden verglichen statt in der Datenbank."""
    return [kommentar for kommentar in MotionComment.objects.all() if kommentar.vorschlag == text]


def test_antwort_und_vorschlag(aktiv: Any, ben: Any, motion: Motion) -> None:
    client = angemeldet(ben.user)
    verschluesselt(client, aktiv, motion, selected_text="Radweg", mark_id=str(uuid.uuid4()))
    eltern = MotionComment.objects.get()
    antwort = verschluesselt(client, aktiv, motion, parent=str(eltern.pk))
    assert antwort.status_code == 200
    assert MotionComment.objects.get(parent=eltern).ist_verschluesselt
    # Vorschlag ohne Notiz: nichts zu verschlüsseln, die Beschreibung stammt aus dem Dokumenttext
    vorschlag = client.post(
        url(aktiv, motion),
        {
            "e2e": "1",
            "comment": str(uuid.uuid4()),
            "selected_text": "Radweg",
            "vorschlag": "Radweg mit Beleuchtung",
            "mark_id": str(uuid.uuid4()),
        },
        **XHR,
    )
    assert vorschlag.status_code == 200, vorschlag.content
    (eintrag,) = _mit_vorschlag("Radweg mit Beleuchtung")
    assert not eintrag.ist_verschluesselt and eintrag.content
    # Vorschlag mit Notiz: die Notiz ist verschlüsselt, der Vorschlag lesbar
    mit_notiz = verschluesselt(
        client, aktiv, motion, selected_text="Radweg", vorschlag="Radweg breiter", mark_id=str(uuid.uuid4())
    )
    assert mit_notiz.status_code == 200
    (eintrag,) = _mit_vorschlag("Radweg breiter")
    assert eintrag.ist_verschluesselt and eintrag.content == ""


def test_gaeste_kommentieren_wie_bisher(aktiv: Any, anna: Any, motion: Motion) -> None:
    from apps.common.tests.factories import MembershipFactory, UserFactory

    gast = cast(Any, MembershipFactory)(
        user=cast(Any, UserFactory)(email="gast-dok@example.org"), organization=aktiv, is_guest=True
    )
    motion.visibility = "shared"
    motion.save(update_fields=["visibility"])
    MotionShare.objects.create(motion=motion, scope="user", user=gast.user, level="comment", created_by=anna.user)
    assert not dienste.darf_teilnehmen(gast)
    antwort = angemeldet(gast.user).post(url(aktiv, motion), {"content": "Anmerkung des Gastes"}, **XHR)
    assert antwort.status_code == 200, antwort.content
    kommentar = MotionComment.objects.get(author=gast)
    assert kommentar.content == "Anmerkung des Gastes" and not kommentar.ist_verschluesselt
    # Verschlüsseln können Gäste nicht: Sie gehören nicht zur Gruppe
    abgelehnt = verschluesselt(angemeldet(gast.user), aktiv, motion)
    assert abgelehnt.status_code in (403, 409)


def test_editor_liefert_angaben_zum_entschluesseln(aktiv: Any, anna: Any, ben: Any, motion: Motion) -> None:
    verschluesselt(angemeldet(ben.user), aktiv, motion, selected_text="Radweg", mark_id=str(uuid.uuid4()))
    seite = angemeldet(anna.user).get(
        reverse("work:document_editor", kwargs={"org_slug": aktiv.slug, "motion_id": motion.id})
    )
    assert seite.status_code == 200
    treffer = CONFIG_RE.search(seite.content.decode())
    assert treffer is not None
    config = json.loads(treffer.group(1))
    assert config["e2e"] == {"aktiv": True, "org": aktiv.slug, "ort": str(motion.pk)}
    eintrag = config["inlineComments"][0]
    assert eintrag["content"] == ""
    assert eintrag["e2e"]["art"] == "dokument" and eintrag["e2e"]["ort"] == str(motion.pk)
    assert eintrag["e2e"]["autor"] == matrix_kennung(ben.pk)
    assert eintrag["e2e"]["ereignis"]["content"] == CHIFFRAT
    assert b'x-data="e2eKommentar"' in seite.content


def test_ohne_verschluesselung_bleibt_alles_wie_bisher(org: Any, anna: Any, motion: Motion) -> None:
    antwort = angemeldet(anna.user).post(url(org, motion), {"content": "Offen"}, **XHR)
    assert antwort.status_code == 200
    seite = angemeldet(anna.user).get(
        reverse("work:document_editor", kwargs={"org_slug": org.slug, "motion_id": motion.id})
    )
    treffer = CONFIG_RE.search(seite.content.decode())
    assert treffer is not None
    config = json.loads(treffer.group(1))
    assert config["e2e"]["aktiv"] is False


def test_datenexport_nennt_keinen_text(aktiv: Any, anna: Any, motion: Motion) -> None:
    from apps.work.organization import export_service

    verschluesselt(angemeldet(anna.user), aktiv, motion)
    daten = export_service.dsgvo_export_service.collect_user_data(user=anna.user, membership=anna, organization=aktiv)
    text = json.dumps(daten, default=str, ensure_ascii=False)
    assert CHIFFRAT["ciphertext"] not in text
    assert export_service.E2E_HINWEIS in text


# =============================================================================
# Frühere Schlüsselsicherung nach dem Neueinrichten
# =============================================================================


def _sitzung_sichern(mitglied: Any, org: Any, version: int) -> None:
    """Eine eingehüllte Sitzung in die Sicherung legen: Nur eine Sicherung mit Sitzungen bleibt als frühere (#1943)."""
    paket = {"huelle": "A256GCM", "v": 1, "iv": "aXZpdml2aXZpdml2", "ciphertext": "c2l0enVuZw=="}
    sitzung = {"first_message_index": 0, "forwarded_count": 0, "is_verified": True, "session_data": paket}
    raeume = {raum_kennung(org.pk): {"sessions": {"SITZUNG": sitzung}}}
    antwort = api(mitglied.user, org, "work.e2e_backup.store_keys", {"version": version, "rooms": json.dumps(raeume)})
    assert antwort.status_code == 201, antwort.content


def test_fruehere_sicherung_bleibt_bis_zum_verwerfen(aktiv: Any, anna: Any) -> None:
    anna.user.set_password(PASSWORT)
    anna.user.save(update_fields=["password"])
    auth = json.dumps({"public_key": "hSDwCYkwp1R0i33ctD73Wg2/Og0mOBr066SpjqqbTmo", "signatures": {}})
    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "YWx0"}
    api(anna.user, aktiv, "work.e2e_backup.create", {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": auth})
    api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor)})
    _sitzung_sichern(anna, aktiv, 1)
    # Neu einrichten: neue Sicherung und neuer Tresor, die bisherigen bleiben als frühere
    api(
        anna.user,
        aktiv,
        "work.e2e_backup.create",
        {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": auth, "password": PASSWORT},
    )
    neu = {**tresor, "ciphertext": "bmV1"}
    api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(neu), "password": PASSWORT})
    assert sorted(E2ESicherung.objects.filter(membership=anna).values_list("version", flat=True)) == [1, 2]
    client = angemeldet(anna.user)
    gelesen = client.get(f"/work/{aktiv.slug}/e2e/tresor/").json()
    assert gelesen["vault"] == neu
    assert gelesen["vorher"]["vault"] == tresor and gelesen["vorher"]["version"] == "1"
    assert client.get(f"/work/{aktiv.slug}/e2e/status/").json()["vorherige"]
    assert client.get(f"/work/{aktiv.slug}/e2e/sicherung/sitzungen/", {"version": "1"}).status_code == 200
    # Eine dritte Version verdrängt die erste, sobald die zweite Sitzungen enthält
    _sitzung_sichern(anna, aktiv, 2)
    api(
        anna.user,
        aktiv,
        "work.e2e_backup.create",
        {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": auth, "password": PASSWORT},
    )
    assert sorted(E2ESicherung.objects.filter(membership=anna).values_list("version", flat=True)) == [2, 3]
    # Verwerfen
    assert api(anna.user, aktiv, "work.e2e_backup.discard_previous", {}).status_code == 201
    assert list(E2ESicherung.objects.filter(membership=anna).values_list("version", flat=True)) == [3]
    assert E2ETresor.objects.get(membership=anna).vorher is None
    assert client.get(f"/work/{aktiv.slug}/e2e/tresor/").json()["vorher"] is None


def test_fruehere_sicherung_verfaellt(aktiv: Any, anna: Any) -> None:
    from datetime import timedelta

    from django.utils import timezone

    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "YWx0"}
    E2ETresor.objects.create(
        organization=aktiv,
        membership=anna,
        inhalt=tresor,
        vorher=tresor,
        vorher_bis=timezone.now() - timedelta(days=1),
    )
    assert dienste.vorherige_sicherung(anna) is None
    assert E2ETresor.objects.get(membership=anna).vorher is None


def test_zeitplan_loescht_abgelaufene_fruehere_sicherung(aktiv: Any, anna: Any, make_member: Any) -> None:
    """Auch wer die Seite nicht mehr öffnet: Nach der Frist sind früherer Tresor und frühere Sicherung weg."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.work.e2e.models import E2ESicherung
    from apps.work.schedules import e2e_fruehere_sicherungen_loeschen

    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "YWx0"}
    auth = {"public_key": "cHVibGlj"}
    for version in (1, 2):
        E2ESicherung.objects.create(
            organization=aktiv,
            membership=anna,
            version=version,
            algorithmus=dienste.SICHERUNG_VERFAHREN,
            auth_data=auth,
        )
    E2ETresor.objects.create(
        organization=aktiv, membership=anna, inhalt=tresor, vorher=tresor, vorher_bis=timezone.now() - timedelta(days=1)
    )
    E2ESicherung.objects.filter(membership=anna).update(angelegt_am=timezone.now() - timedelta(days=31))
    # Ohne früheren Tresor (Neueinrichten nach dem Anlegen der Sicherung abgebrochen), älter als die Frist
    ben = make_member(aktiv, ["tasks.view"], email="ben-zeitplan@example.org")
    for version in (1, 2):
        E2ESicherung.objects.create(
            organization=aktiv, membership=ben, version=version, algorithmus=dienste.SICHERUNG_VERFAHREN, auth_data=auth
        )
    E2ESicherung.objects.filter(membership=ben).update(angelegt_am=timezone.now() - timedelta(days=40))
    # Noch in der Frist: bleibt
    clara = make_member(aktiv, ["tasks.view"], email="clara-zeitplan@example.org")
    for version in (1, 2):
        E2ESicherung.objects.create(
            organization=aktiv,
            membership=clara,
            version=version,
            algorithmus=dienste.SICHERUNG_VERFAHREN,
            auth_data=auth,
        )

    # Frist um, aber die aktuelle Sicherung ist frisch: Vielleicht läuft gerade ein Neueinrichten, nichts löschen
    dora = make_member(aktiv, ["tasks.view"], email="dora-zeitplan@example.org")
    for version in (1, 2):
        E2ESicherung.objects.create(
            organization=aktiv,
            membership=dora,
            version=version,
            algorithmus=dienste.SICHERUNG_VERFAHREN,
            auth_data=auth,
        )
    E2ETresor.objects.create(
        organization=aktiv, membership=dora, inhalt=tresor, vorher=tresor, vorher_bis=timezone.now() - timedelta(days=1)
    )

    assert e2e_fruehere_sicherungen_loeschen.call() == {"personen": 2, "nachrichten": 0}
    assert E2ETresor.objects.get(membership=dora).vorher == tresor
    assert E2ESicherung.objects.filter(membership=dora).count() == 2
    assert E2ETresor.objects.get(membership=anna).vorher is None
    assert list(E2ESicherung.objects.filter(membership=anna).values_list("version", flat=True)) == [2]
    assert list(E2ESicherung.objects.filter(membership=ben).values_list("version", flat=True)) == [2]
    assert E2ESicherung.objects.filter(membership=clara).count() == 2


def test_gruppe_umfasst_alle_inhaltsarten(aktiv: Any, make_member: Any) -> None:
    nur_antraege = make_member(aktiv, ["motions.view"], email="nur-antraege@example.org")
    nur_vorbereitung = make_member(aktiv, ["meetings.prepare"], email="nur-vorbereitung@example.org")
    ohne = make_member(aktiv, ["dashboard.view"], email="ohne-dok@example.org")
    kennungen = {m["kennung"] for m in dienste.mitglieder(aktiv, nur_antraege)["mitglieder"]}
    assert matrix_kennung(nur_antraege.pk) in kennungen
    assert matrix_kennung(nur_vorbereitung.pk) in kennungen
    assert matrix_kennung(ohne.pk) not in kennungen
