# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende-Verschlüsselung (Issue #1697): Schlüsseldienst, verschlüsselte Kommentare und Schalter je Organisation.

Geprüft wird, was der Server zusagt: Er speichert und verteilt nur öffentliche Schlüssel und Chiffrat, nimmt bei
eingeschalteter Verschlüsselung keinen Klartext an, hält Mandanten und Gruppen getrennt, löscht Geräte beim Austritt
und schreibt weder Chiffrat noch Schlüssel ins Prüfprotokoll. Ver- und Entschlüsselung prüfen die Browsertests
(``tests_e2e/test_e2e_kommentare.py``).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache

from apps.common.tests.factories import OrganizationFactory
from apps.work.e2e import dienste
from apps.work.e2e.models import (
    E2EEinmalschluessel,
    E2EGeraet,
    E2EGeraeteNachricht,
    E2ESicherung,
    E2ESicherungsSitzung,
    E2ESignierschluessel,
    E2ETresor,
    matrix_kennung,
    raum_kennung,
)
from apps.work.faction.models import FactionAuditLog
from apps.work.notifications.models import Notification
from apps.work.tasks.models import Task, TaskActivity

from .befehlshilfen import angemeldet, api, mit_token

pytestmark = pytest.mark.django_db

RECHTE = ["tasks.view", "tasks.create", "tasks.edit"]
PASSWORT = "Konto-Passwort-fuer-Tests-123"
CHIFFRAT = {
    "algorithm": dienste.MEGOLM,
    "ciphertext": "AwgAEnACgAkLmt6qF84IK++J7UDH2Za1YVchHyprqTqsg",
    "session_id": "hOUL2nDjTsVBnoSw3ZHdi2Mzj1lzKiXOIlMNr6BTHeQ",
    "sender_key": "xm/4RsHwdLqqdh4L9yu7W/E4Pe+xLAqoZ+XUjL4pAhk",
    "device_id": "ABCDEFGHIJ",
}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def anna(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="anna@example.org")


@pytest.fixture
def ben(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="ben@example.org")


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Any:
    return make_member(org, [*RECHTE, "organization.view", "organization.edit"], email="verwaltung@example.org")


@pytest.fixture
def aktiv(org: Any) -> Any:
    dienste.setze_aktiv(org, True)
    return org


@pytest.fixture
def aufgabe(org: Any, anna: Any) -> Task:
    return Task.objects.create(organization=org, title="Haushaltsrede", created_by=anna, assigned_to=anna)


def geraeteschluessel(mitglied: Any, device_id: str) -> dict[str, Any]:
    kennung = matrix_kennung(mitglied.pk)
    return {
        "user_id": kennung,
        "device_id": device_id,
        "algorithms": ["m.olm.v1.curve25519-aes-sha2", "m.megolm.v1.aes-sha2"],
        "keys": {f"curve25519:{device_id}": "Y2xhcHBl", f"ed25519:{device_id}": "aGVsbG8"},
        "signatures": {kennung: {f"ed25519:{device_id}": "c2lnbmF0dXI"}},
    }


def einrichten(mitglied: Any, org: Any, device_id: str = "GERAETAAAA", einmal: int = 2) -> Any:
    nutzlast = {
        "device_keys": geraeteschluessel(mitglied, device_id),
        "one_time_keys": {
            f"signed_curve25519:AAAAA{i}": {"key": f"einmal{i}", "signatures": {}} for i in range(einmal)
        },
        "fallback_keys": {"signed_curve25519:AAAAAZ": {"key": "ersatz", "fallback": True, "signatures": {}}},
    }
    return api(
        mitglied.user,
        org,
        "work.e2e_device.upload_keys",
        {"device_id": device_id, "display_name": "Firefox unter Windows", "keys": json.dumps(nutzlast)},
    )


# =============================================================================
# Schalter je Organisation
# =============================================================================


def test_verwaltung_schaltet_ein_und_aus(org: Any, verwaltung: Any) -> None:
    antwort = api(verwaltung.user, org, "work.organization.configure_encryption", {"e2e_comments": True})
    assert antwort.status_code == 201, antwort.content
    assert dienste.ist_aktiv(org)
    eintrag = FactionAuditLog.objects.filter(organization=org).latest("created_at")
    assert eintrag.changes["ende_zu_ende"] is True
    api(verwaltung.user, org, "work.organization.configure_encryption", {"e2e_comments": False})
    assert not dienste.ist_aktiv(org)


def test_schalter_nur_mit_bearbeitungsrecht(org: Any, make_member: Any) -> None:
    nur_ansehen = make_member(org, ["organization.view", "tasks.view"], email="ansehen@example.org")
    antwort = api(nur_ansehen.user, org, "work.organization.configure_encryption", {"e2e_comments": True})
    assert antwort.status_code == 403
    assert not dienste.ist_aktiv(org)


def test_schalter_ueber_die_seite(org: Any, verwaltung: Any) -> None:
    client = angemeldet(verwaltung.user)
    antwort = client.post(f"/work/{org.slug}/e2e/", {"e2e_comments": "1"})
    assert antwort.status_code == 302
    assert dienste.ist_aktiv(org)
    seite = client.get(f"/work/{org.slug}/e2e/")
    assert seite.status_code == 200
    assert b'x-data="e2eEinrichtung"' in seite.content


# =============================================================================
# Kommentare: kein Klartext, nur Chiffrat
# =============================================================================


def test_klartext_kommentar_abgelehnt_wenn_eingeschaltet(aktiv: Any, anna: Any, aufgabe: Task) -> None:
    antwort = api(anna.user, aktiv, "work.task.comment", {"task": str(aufgabe.pk), "content": "Geheim"})
    assert antwort.status_code == 409
    assert antwort.json()["detail"].startswith("Diese Organisation verschlüsselt Kommentare Ende-zu-Ende")
    assert not TaskActivity.objects.filter(task=aufgabe, activity_type="comment").exists()


def test_klartext_kommentar_ohne_verschluesselung_wie_bisher(org: Any, anna: Any, aufgabe: Task) -> None:
    antwort = api(anna.user, org, "work.task.comment", {"task": str(aufgabe.pk), "content": "Offen"})
    assert antwort.status_code == 201


def test_verschluesselter_kommentar_speichert_nur_chiffrat(
    aktiv: Any, anna: Any, ben: Any, aufgabe: Task, django_capture_on_commit_callbacks: Any
) -> None:
    aufgabe.assigned_to = ben
    aufgabe.save()
    kennung = uuid.uuid4()
    with django_capture_on_commit_callbacks(execute=True):
        antwort = api(
            anna.user,
            aktiv,
            "work.task.add_encrypted_comment",
            {"task": str(aufgabe.pk), "comment": str(kennung), "ciphertext": json.dumps(CHIFFRAT)},
        )
    assert antwort.status_code == 201, antwort.content
    kommentar = TaskActivity.objects.get(pk=kennung)
    assert kommentar.content == ""
    assert kommentar.e2e_inhalt == {"absender": matrix_kennung(anna.pk), "inhalt": CHIFFRAT}
    assert kommentar.ist_verschluesselt
    # Prüfprotokoll und Quittung ohne Chiffrat
    eintrag = FactionAuditLog.objects.get(organization=aktiv, object_id=kennung, action="create")
    assert CHIFFRAT["ciphertext"] not in json.dumps(eintrag.changes)
    assert CHIFFRAT["ciphertext"] not in antwort.content.decode()
    # Benachrichtigung ohne Text
    for nachricht in Notification.objects.filter(recipient=ben):
        assert "verschlüsselt" in nachricht.message
        assert CHIFFRAT["ciphertext"] not in nachricht.message


def test_ereignis_fuer_den_browser(aktiv: Any, anna: Any, aufgabe: Task) -> None:
    kennung = uuid.uuid4()
    api(
        anna.user,
        aktiv,
        "work.task.add_encrypted_comment",
        {"task": str(aufgabe.pk), "comment": str(kennung), "ciphertext": json.dumps(CHIFFRAT)},
    )
    ereignis = dienste.ereignis_fuer(TaskActivity.objects.get(pk=kennung), aktiv.pk)
    assert ereignis is not None
    assert ereignis["event_id"] == f"${kennung}"
    assert ereignis["room_id"] == raum_kennung(aktiv.pk)
    assert ereignis["sender"] == matrix_kennung(anna.pk)
    assert ereignis["content"] == CHIFFRAT


@pytest.mark.parametrize(
    "chiffrat",
    [
        {**CHIFFRAT, "algorithm": "m.olm.v1.curve25519-aes-sha2"},
        {**CHIFFRAT, "body": "Klartext daneben"},
        {"algorithm": dienste.MEGOLM, "ciphertext": ""},
    ],
)
def test_verschluesselter_kommentar_nur_in_megolm_form(aktiv: Any, anna: Any, aufgabe: Task, chiffrat: Any) -> None:
    antwort = api(
        anna.user,
        aktiv,
        "work.task.add_encrypted_comment",
        {"task": str(aufgabe.pk), "comment": str(uuid.uuid4()), "ciphertext": json.dumps(chiffrat)},
    )
    assert antwort.status_code == 422
    assert not TaskActivity.objects.filter(task=aufgabe, activity_type="comment").exists()


def test_verschluesselter_kommentar_nur_bei_eingeschalteter_verschluesselung(
    org: Any, anna: Any, aufgabe: Task
) -> None:
    antwort = api(
        anna.user,
        org,
        "work.task.add_encrypted_comment",
        {"task": str(aufgabe.pk), "comment": str(uuid.uuid4()), "ciphertext": json.dumps(CHIFFRAT)},
    )
    assert antwort.status_code == 409


def test_kennung_des_kommentars_nur_einmal(aktiv: Any, anna: Any, aufgabe: Task) -> None:
    kennung = str(uuid.uuid4())
    inhalt = {"task": str(aufgabe.pk), "comment": kennung, "ciphertext": json.dumps(CHIFFRAT)}
    assert api(anna.user, aktiv, "work.task.add_encrypted_comment", inhalt).status_code == 201
    assert api(anna.user, aktiv, "work.task.add_encrypted_comment", inhalt).status_code == 409


def test_private_aufgabe_anderer_bleibt_verborgen(aktiv: Any, anna: Any, ben: Any) -> None:
    privat = Task.objects.create(organization=aktiv, title="Privat", created_by=ben, visibility="private")
    antwort = api(
        anna.user,
        aktiv,
        "work.task.add_encrypted_comment",
        {"task": str(privat.pk), "comment": str(uuid.uuid4()), "ciphertext": json.dumps(CHIFFRAT)},
    )
    assert antwort.status_code == 404


def test_panel_aktion_sendet_den_befehl(aktiv: Any, anna: Any, aufgabe: Task) -> None:
    client = angemeldet(anna.user)
    kennung = uuid.uuid4()
    antwort = client.post(
        f"/work/{aktiv.slug}/tasks/{aufgabe.pk}/panel/action/",
        {"action": "add_encrypted_comment", "comment": str(kennung), "ciphertext": json.dumps(CHIFFRAT)},
        HTTP_HX_REQUEST="true",
    )
    assert antwort.status_code == 200
    assert TaskActivity.objects.filter(pk=kennung, content="").exists()
    html = antwort.content.decode()
    assert 'x-data="e2eKommentar"' in html
    assert f'data-kommentar="{kennung}"' in html
    panel = client.get(f"/work/{aktiv.slug}/tasks/{aufgabe.pk}/panel/", HTTP_HX_REQUEST="true").content.decode()
    assert 'x-data="e2eKommentarFormular"' in panel


# =============================================================================
# Schlüsseldienst
# =============================================================================


def test_geraet_anlegen_und_einmalschluessel_zaehlen(aktiv: Any, anna: Any) -> None:
    antwort = einrichten(anna, aktiv)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"]["one_time_key_counts"] == {"signed_curve25519": 2}
    geraet = E2EGeraet.objects.get(membership=anna, device_id="GERAETAAAA")
    assert geraet.bezeichnung == "Firefox unter Windows"
    assert geraet.einmalschluessel.filter(ersatz=True).count() == 1


def test_geraeteschluessel_einer_anderen_identitaet_abgelehnt(aktiv: Any, anna: Any, ben: Any) -> None:
    nutzlast = {"device_keys": geraeteschluessel(ben, "GERAETAAAA")}
    antwort = api(
        anna.user, aktiv, "work.e2e_device.upload_keys", {"device_id": "GERAETAAAA", "keys": json.dumps(nutzlast)}
    )
    assert antwort.status_code == 422
    assert not E2EGeraet.objects.exists()


def test_ohne_eingeschaltete_verschluesselung_keine_schluessel(org: Any, anna: Any) -> None:
    assert einrichten(anna, org).status_code == 409


def test_ohne_recht_keine_teilnahme(aktiv: Any, make_member: Any) -> None:
    ohne = make_member(aktiv, ["dashboard.view"], email="ohne@example.org")
    assert einrichten(ohne, aktiv).status_code == 403


def test_anwendung_darf_keine_schluessel_verwalten(aktiv: Any, anna: Any) -> None:
    antwort, _client_id = mit_token(
        anna.user, aktiv, "work.e2e_device.upload_keys", {"device_id": "GERAETAAAA", "keys": "{}"}
    )
    assert antwort.status_code == 403
    assert not E2EGeraet.objects.exists()


def test_einmalschluessel_abholen_verbraucht_dann_ersatz(aktiv: Any, anna: Any, ben: Any) -> None:
    einrichten(anna, aktiv, einmal=1)
    anfrage = {"one_time_keys": {matrix_kennung(anna.pk): {"GERAETAAAA": "signed_curve25519"}}}
    erste = api(ben.user, aktiv, "work.e2e_key.claim", {"request": json.dumps(anfrage)}).json()["data"]
    assert list(erste["one_time_keys"][matrix_kennung(anna.pk)]["GERAETAAAA"]) == ["signed_curve25519:AAAAA0"]
    zweite = api(ben.user, aktiv, "work.e2e_key.claim", {"request": json.dumps(anfrage)}).json()["data"]
    assert list(zweite["one_time_keys"][matrix_kennung(anna.pk)]["GERAETAAAA"]) == ["signed_curve25519:AAAAAZ"]
    assert not E2EEinmalschluessel.objects.filter(ersatz=False).exists()


def test_keine_schluessel_fremder_organisationen(aktiv: Any, anna: Any, make_member: Any) -> None:
    andere: Any = cast(Any, OrganizationFactory)()
    dienste.setze_aktiv(andere, True)
    fremd = make_member(andere, RECHTE, email="fremd@example.org")
    einrichten(fremd, andere)
    einrichten(anna, aktiv)
    anfrage = {"one_time_keys": {matrix_kennung(fremd.pk): {"GERAETAAAA": "signed_curve25519"}}}
    daten = api(anna.user, aktiv, "work.e2e_key.claim", {"request": json.dumps(anfrage)}).json()["data"]
    assert daten["one_time_keys"] == {}
    abfrage = angemeldet(anna.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(fremd.pk)})
    # Wer nicht zur Gruppe gehört, hat für diese Abfrage keine Geräte (ohne Auskunft über die andere Organisation)
    assert abfrage.json()["device_keys"] == {matrix_kennung(fremd.pk): {}}
    assert abfrage.json()["master_keys"] == {}
    nachricht = {matrix_kennung(fremd.pk): {"*": {"algorithm": "m.olm.v1.curve25519-aes-sha2", "ciphertext": {}}}}
    antwort = api(
        anna.user,
        aktiv,
        "work.e2e_to_device.send",
        {"event_type": "m.room.encrypted", "messages": json.dumps(nachricht)},
    )
    assert antwort.status_code == 409
    assert not E2EGeraeteNachricht.objects.exists()


def test_abfrage_der_schluessel(aktiv: Any, anna: Any, ben: Any) -> None:
    einrichten(anna, aktiv)
    signier = {
        "master_key": {"user_id": matrix_kennung(anna.pk), "usage": ["master"], "keys": {"ed25519:HAUPT": "HAUPT"}},
        "self_signing_key": {
            "user_id": matrix_kennung(anna.pk),
            "usage": ["self_signing"],
            "keys": {"ed25519:SELBST": "SELBST"},
        },
        "user_signing_key": {
            "user_id": matrix_kennung(anna.pk),
            "usage": ["user_signing"],
            "keys": {"ed25519:NUTZER": "NUTZER"},
        },
    }
    assert api(anna.user, aktiv, "work.e2e_identity.upload", {"signing_keys": json.dumps(signier)}).status_code == 201
    fuer_ben = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)})
    daten = fuer_ben.json()
    assert "GERAETAAAA" in daten["device_keys"][matrix_kennung(anna.pk)]
    assert daten["master_keys"][matrix_kennung(anna.pk)]["keys"] == {"ed25519:HAUPT": "HAUPT"}
    assert daten["user_signing_keys"] == {}
    fuer_anna = angemeldet(anna.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)})
    assert matrix_kennung(anna.pk) in fuer_anna.json()["user_signing_keys"]


def test_bestaetigung_einer_fremden_identitaet(aktiv: Any, anna: Any, ben: Any) -> None:
    haupt = {"user_id": matrix_kennung(anna.pk), "usage": ["master"], "keys": {"ed25519:HAUPT": "HAUPT"}}
    api(anna.user, aktiv, "work.e2e_identity.upload", {"signing_keys": json.dumps({"master_key": haupt})})
    signiert = {**haupt, "signatures": {matrix_kennung(ben.pk): {"ed25519:BENNUTZER": "c2ln"}}}
    antwort = api(
        ben.user,
        aktiv,
        "work.e2e_identity.upload",
        {"signatures": json.dumps({matrix_kennung(anna.pk): {"HAUPT": signiert}})},
    )
    assert antwort.status_code == 201, antwort.content
    daten = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)}).json()
    assert daten["master_keys"][matrix_kennung(anna.pk)]["signatures"][matrix_kennung(ben.pk)] == {
        "ed25519:BENNUTZER": "c2ln"
    }


def test_nachrichten_an_geraete_zustellen_abholen_bestaetigen(aktiv: Any, anna: Any, ben: Any) -> None:
    einrichten(anna, aktiv)
    einrichten(ben, aktiv, device_id="GERAETBBBB")
    stand = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/sync/", {"device": "GERAETBBBB"}).json()["stand"]
    inhalt = {"algorithm": "m.olm.v1.curve25519-aes-sha2", "ciphertext": {"x": {"type": 0, "body": "Olm"}}}
    antwort = api(
        anna.user,
        aktiv,
        "work.e2e_to_device.send",
        {"event_type": "m.room.encrypted", "messages": json.dumps({matrix_kennung(ben.pk): {"*": inhalt}})},
    )
    assert antwort.json()["data"]["count"] == 1
    sync = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/sync/", {"device": "GERAETBBBB", "seit": stand}).json()
    assert sync["to_device"] == [{"type": "m.room.encrypted", "sender": matrix_kennung(anna.pk), "content": inhalt}]
    assert sync["one_time_key_counts"] == {"signed_curve25519": 2}
    bestaetigt = api(
        ben.user, aktiv, "work.e2e_to_device.acknowledge", {"device_id": "GERAETBBBB", "up_to": sync["bis"]}
    )
    assert bestaetigt.json()["data"]["count"] == 1
    assert not E2EGeraeteNachricht.objects.exists()
    # Fremde Geräte lassen sich nicht abfragen
    assert angemeldet(anna.user).get(f"/work/{aktiv.slug}/e2e/sync/", {"device": "GERAETBBBB"}).status_code == 404


def test_zeitplan_loescht_nachrichten_die_niemand_abholt(aktiv: Any, anna: Any, ben: Any) -> None:
    """Auch an ein Gerät, das nie wieder abruft: Nach 30 Tagen sind wartende Nachrichten weg."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.work.schedules import e2e_fruehere_sicherungen_loeschen

    einrichten(anna, aktiv)
    einrichten(ben, aktiv, device_id="GERAETBBBB")
    inhalt = {"algorithm": "m.olm.v1.curve25519-aes-sha2", "ciphertext": {"x": {"type": 0, "body": "Olm"}}}
    for _ in range(2):
        api(
            anna.user,
            aktiv,
            "work.e2e_to_device.send",
            {"event_type": "m.room.encrypted", "messages": json.dumps({matrix_kennung(ben.pk): {"*": inhalt}})},
        )
    alt, frisch = E2EGeraeteNachricht.objects.order_by("id")
    E2EGeraeteNachricht.objects.filter(pk=alt.pk).update(angelegt_am=timezone.now() - timedelta(days=31))
    assert e2e_fruehere_sicherungen_loeschen.call() == {"personen": 0, "nachrichten": 1}
    assert list(E2EGeraeteNachricht.objects.all()) == [frisch]


def test_nur_erlaubte_nachrichtenarten(aktiv: Any, anna: Any) -> None:
    einrichten(anna, aktiv)
    antwort = api(
        anna.user,
        aktiv,
        "work.e2e_to_device.send",
        {"event_type": "m.room.message", "messages": "{}"},
    )
    assert antwort.status_code == 422


def test_geraet_entfernen_meldet_aenderung(aktiv: Any, anna: Any, ben: Any) -> None:
    einrichten(anna, aktiv)
    stand = dienste.aenderungen_seit(aktiv, None)[1]
    assert api(anna.user, aktiv, "work.e2e_device.delete", {"device_id": "GERAETAAAA"}).status_code == 201
    assert not E2EGeraet.objects.exists()
    assert dienste.aenderungen_seit(aktiv, stand)[0] == [matrix_kennung(anna.pk)]


def test_sicherung_und_tresor(aktiv: Any, anna: Any) -> None:
    # Passwort vorher setzen: Ein Passwortwechsel beendet die Sitzungen des Kontos
    anna.user.set_password(PASSWORT)
    anna.user.save(update_fields=["password"])
    auth: dict[str, Any] = {"public_key": "hSDwCYkwp1R0i33ctD73Wg2/Og0mOBr066SpjqqbTmo", "signatures": {}}
    erste = api(
        anna.user,
        aktiv,
        "work.e2e_backup.create",
        {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": json.dumps(auth)},
    ).json()["data"]["version"]
    sitzung = {
        "first_message_index": 0,
        "forwarded_count": 0,
        "is_verified": True,
        "session_data": HUELLE,
    }
    raeume = {raum_kennung(aktiv.pk): {"sessions": {"SITZUNG": sitzung}}}
    gespeichert = api(
        anna.user, aktiv, "work.e2e_backup.store_keys", {"version": int(erste), "rooms": json.dumps(raeume)}
    )
    assert gespeichert.json()["data"]["count"] == 1
    client = angemeldet(anna.user)
    assert client.get(f"/work/{aktiv.slug}/e2e/sicherung/").json()["auth_data"] == auth
    assert client.get(f"/work/{aktiv.slug}/e2e/sicherung/sitzungen/", {"version": erste}).json() == {"rooms": raeume}
    # Ersetzen nur mit Passwort; danach gilt die alte Version nicht mehr
    ohne = api(
        anna.user,
        aktiv,
        "work.e2e_backup.create",
        {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": json.dumps(auth)},
    )
    assert ohne.status_code == 403
    api(
        anna.user,
        aktiv,
        "work.e2e_backup.create",
        {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": json.dumps(auth), "password": PASSWORT},
    )
    veraltet = api(anna.user, aktiv, "work.e2e_backup.store_keys", {"version": int(erste), "rooms": json.dumps(raeume)})
    assert veraltet.status_code == 409
    # Die bisherige bleibt als frühere Sicherung (Teil 2 von #1697)
    assert E2ESicherung.objects.filter(membership=anna).count() == 2

    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "Y2hpZmZyYXQ="}
    assert api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor)}).status_code == 201
    assert client.get(f"/work/{aktiv.slug}/e2e/tresor/").json()["vault"] == tresor
    # Ersetzen nur mit Passwort
    assert api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor)}).status_code == 403
    falsch = api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor), "password": "falsch"})
    assert falsch.status_code == 403
    mit = api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor), "password": PASSWORT})
    assert mit.status_code == 201
    kaputt = api(
        anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps({"klartext": "x"}), "password": PASSWORT}
    )
    assert kaputt.status_code == 422
    eintraege = json.dumps(list(FactionAuditLog.objects.filter(organization=aktiv).values_list("changes", flat=True)))
    assert "Y2hpZmZyYXQ=" not in eintraege and auth["public_key"] not in eintraege


#: Paket der Bibliothek (Curve25519) und dasselbe mit der zusätzlichen Hülle (AES-256-GCM); der Server prüft nur die Form
PAKET: dict[str, Any] = {"ephemeral": "e", "ciphertext": "c", "mac": "m"}
HUELLE: dict[str, Any] = {"huelle": "A256GCM", "v": 1, "iv": "aXZpdml2aXZpdml2", "ciphertext": "c2l0enVuZw=="}


def gesichert(paket: dict[str, Any], index: int = 0) -> dict[str, Any]:
    return {"first_message_index": index, "forwarded_count": 0, "is_verified": True, "session_data": paket}


def sichern(mitglied: Any, org: Any, version: int, sitzungen: dict[str, Any], **weitere: Any) -> Any:
    raeume = {raum_kennung(org.pk): {"sessions": sitzungen}}
    return api(
        mitglied.user, org, "work.e2e_backup.store_keys", {"version": version, "rooms": json.dumps(raeume), **weitere}
    )


def fruehere_sicherung(mitglied: Any, org: Any) -> E2ESicherung:
    """Sicherung aus der Zeit vor der Hülle."""
    return E2ESicherung.objects.create(
        organization=org,
        membership=mitglied,
        version=1,
        algorithmus=dienste.SICHERUNG_VERFAHREN,
        auth_data={"public_key": "hSDwCYkwp1R0i33ctD73Wg2/Og0mOBr066SpjqqbTmo", "signatures": {}},
    )


def pakete(sicherung: E2ESicherung) -> dict[str, Any]:
    return {eintrag.sitzung: eintrag.daten for eintrag in sicherung.sitzungen.all()}


AUTH = json.dumps({"public_key": "hSDwCYkwp1R0i33ctD73Wg2/Og0mOBr066SpjqqbTmo", "signatures": {}})


def test_sicherung_mit_huelle_nimmt_nur_eingehuellte_sitzungen(aktiv: Any, anna: Any) -> None:
    mit = api(anna.user, aktiv, "work.e2e_backup.create", {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": AUTH})
    assert mit.status_code == 201
    # Ohne Hülle nimmt sie nichts an, auch nicht neben einer eingehüllten Sitzung im selben Aufruf
    abgelehnt = sichern(anna, aktiv, 1, {"A": gesichert(HUELLE), "B": gesichert(PAKET)})
    assert abgelehnt.status_code == 409 and abgelehnt.json()["type"].endswith("huelle-noetig")
    assert not E2ESicherungsSitzung.objects.exists()
    assert sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)}).json()["data"]["algorithm"] == dienste.SICHERUNG_HUELLE
    status = angemeldet(anna.user).get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["sicherung_huelle"] is True and status["sicherung_ungehuellt"] is False


def test_seite_mit_aelterem_stand_legt_noch_ohne_huelle_an(aktiv: Any, anna: Any) -> None:
    """
    Eine Seite, die über das Update hinweg offen war, hat die Identität schon hochgeladen, wenn sie die Sicherung
    anlegt: Eine Ablehnung ließe die Einrichtung halb fertig zurück. Die Sicherung gilt als eine aus der Zeit davor.
    """
    antwort = api(
        anna.user, aktiv, "work.e2e_backup.create", {"algorithm": dienste.SICHERUNG_VERFAHREN, "auth_data": AUTH}
    )
    assert antwort.status_code == 201
    assert sichern(anna, aktiv, 1, {"A": gesichert(PAKET)}).status_code == 201
    status = angemeldet(anna.user).get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["sicherung_huelle"] is False and status["sicherung_ungehuellt"] is True
    unbekannt = api(anna.user, aktiv, "work.e2e_backup.create", {"algorithm": "m.anderes", "auth_data": AUTH})
    assert unbekannt.status_code == 422


def test_rueckschritt_laesst_sitzungen_ohne_huelle_zurueck(aktiv: Any, anna: Any) -> None:
    """
    Ein älterer Stand der Anwendung kennt die Regel nicht und schreibt ohne Hülle in eine umgestellte Sicherung. Die
    Statusabfrage nennt das, und das nächste Gerät mit dem Schlüssel der Hülle hüllt die Sitzung ein.
    """
    api(anna.user, aktiv, "work.e2e_backup.create", {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": AUTH})
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    sicherung = E2ESicherung.objects.get(membership=anna)
    E2ESicherungsSitzung.objects.create(
        sicherung=sicherung, raum=raum_kennung(aktiv.pk), sitzung="B", daten=gesichert(PAKET, 3)
    )
    client = angemeldet(anna.user)
    status = client.get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["sicherung_huelle"] is True and status["sicherung_ungehuellt"] is True
    assert sichern(anna, aktiv, 1, {"B": gesichert(HUELLE, 3)}).status_code == 201
    assert pakete(sicherung)["B"] == gesichert(HUELLE, 3)
    assert client.get(f"/work/{aktiv.slug}/e2e/status/").json()["sicherung_ungehuellt"] is False


@pytest.mark.parametrize("index", ["4", -1, True, 1.5, None], ids=["text", "negativ", "wahr", "bruch", "leer"])
def test_erster_index_nur_als_zahl(aktiv: Any, anna: Any, index: Any) -> None:
    fruehere_sicherung(anna, aktiv)
    assert sichern(anna, aktiv, 1, {"A": {**gesichert(PAKET), "first_message_index": index}}).status_code == 422
    assert not E2ESicherungsSitzung.objects.exists()


@pytest.mark.parametrize(
    "kaputt",
    [
        {**HUELLE, "huelle": "A128GCM"},
        {**HUELLE, "v": 2},
        {**HUELLE, "v": True},
        {**HUELLE, "iv": 7},
        {**HUELLE, "ephemeral": "e"},
        {"huelle": "A256GCM", "v": 1, "iv": "aXY="},
    ],
    ids=["verfahren", "format", "format-wahr", "iv", "zusatzfeld", "ohne-chiffrat"],
)
def test_huelle_nur_in_der_erwarteten_form(aktiv: Any, anna: Any, kaputt: dict[str, Any]) -> None:
    fruehere_sicherung(anna, aktiv)
    assert sichern(anna, aktiv, 1, {"A": gesichert(kaputt)}).status_code == 422
    assert not E2ESicherungsSitzung.objects.exists()


def test_fruehere_sicherung_auf_die_huelle_umstellen(aktiv: Any, anna: Any) -> None:
    sicherung = fruehere_sicherung(anna, aktiv)
    # Bis zur Umstellung nimmt sie Sitzungen ohne Hülle an (Geräte, die den Schlüssel der Hülle noch nicht haben)
    assert sichern(anna, aktiv, 1, {"A": gesichert(PAKET), "B": gesichert(PAKET, 4)}).status_code == 201
    client = angemeldet(anna.user)
    status = client.get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["sicherung_huelle"] is False and status["sicherung_ungehuellt"] is True
    # Umstellen geht erst, wenn keine Sitzung ohne Hülle mehr vorliegt; aus dem abgelehnten Aufruf bleibt nichts
    zu_frueh = sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)}, require_envelope=True)
    assert zu_frueh.status_code == 409 and zu_frueh.json()["type"].endswith("huelle-offen")
    sicherung.refresh_from_db()
    assert sicherung.algorithmus == dienste.SICHERUNG_VERFAHREN
    assert pakete(sicherung)["A"]["session_data"] == PAKET
    # Die eingehüllte Sitzung ersetzt die gleiche ohne Hülle (gleicher erster Index)
    umgestellt = sichern(anna, aktiv, 1, {"A": gesichert(HUELLE), "B": gesichert(HUELLE, 4)}, require_envelope=True)
    assert umgestellt.status_code == 201
    assert umgestellt.json()["data"] == {"etag": "2", "count": 2, "algorithm": dienste.SICHERUNG_HUELLE}
    sicherung.refresh_from_db()
    assert sicherung.algorithmus == dienste.SICHERUNG_HUELLE
    assert {eintrag["session_data"]["huelle"] for eintrag in pakete(sicherung).values()} == {"A256GCM"}
    status = client.get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["sicherung_huelle"] is True and status["sicherung_ungehuellt"] is False
    assert client.get(f"/work/{aktiv.slug}/e2e/sicherung/").json()["algorithm"] == dienste.SICHERUNG_HUELLE
    # Danach nimmt sie nichts mehr ohne Hülle an
    assert sichern(anna, aktiv, 1, {"C": gesichert(PAKET)}).status_code == 409
    # Das Prüfprotokoll nennt die Umstellung, aber kein Chiffrat
    eintraege = json.dumps(list(FactionAuditLog.objects.filter(organization=aktiv).values_list("changes", flat=True)))
    assert '"huelle": true' in eintraege and HUELLE["ciphertext"] not in eintraege


def test_leere_fruehere_sicherung_umstellen(aktiv: Any, anna: Any) -> None:
    sicherung = fruehere_sicherung(anna, aktiv)
    assert sichern(anna, aktiv, 1, {}, require_envelope=True).status_code == 201
    sicherung.refresh_from_db()
    assert sicherung.algorithmus == dienste.SICHERUNG_HUELLE


def test_eingehuellte_sitzung_darf_groesser_sein(aktiv: Any, anna: Any) -> None:
    """Was ohne Hülle gerade noch angenommen wird, passt auch eingehüllt (Base64: ein Drittel größer) hinein."""
    sicherung = fruehere_sicherung(anna, aktiv)
    assert sichern(anna, aktiv, 1, {"A": gesichert({**PAKET, "ciphertext": "c" * 16_000})}).status_code == 201
    assert sichern(anna, aktiv, 1, {"B": gesichert({**PAKET, "ciphertext": "c" * 17_000})}).status_code == 422
    eingehuellt = gesichert({**HUELLE, "ciphertext": "c" * 22_000})
    assert sichern(anna, aktiv, 1, {"A": eingehuellt}, require_envelope=True).status_code == 201
    assert sichern(anna, aktiv, 1, {"C": gesichert({**HUELLE, "ciphertext": "c" * 25_000})}).status_code == 422
    assert pakete(sicherung) == {"A": eingehuellt}


def test_welche_sitzung_in_einer_gemischten_sicherung_bleibt(aktiv: Any, anna: Any) -> None:
    sicherung = fruehere_sicherung(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE, 4), "B": gesichert(PAKET, 4)})
    # Gleicher Index: Ein Gerät ohne Schlüssel der Hülle lädt dieselbe Sitzung erneut hoch, die Hülle bleibt
    sichern(anna, aktiv, 1, {"A": gesichert(PAKET, 4)})
    assert pakete(sicherung)["A"] == gesichert(HUELLE, 4)
    # Eine eingehüllte Sitzung mit späterem Index ersetzt die ohne Hülle nicht (sie könnte weniger lesen) …
    sichern(anna, aktiv, 1, {"B": gesichert(HUELLE, 6)})
    assert pakete(sicherung)["B"] == gesichert(PAKET, 4)
    # … mit gleichem Index schon, und danach gewinnt wie in der Matrix-Schnittstelle der frühere erste Index
    sichern(anna, aktiv, 1, {"B": gesichert(HUELLE, 4)})
    assert pakete(sicherung)["B"] == gesichert(HUELLE, 4)
    sichern(anna, aktiv, 1, {"B": gesichert({**HUELLE, "iv": "endlaXRlcml2"}, 2)})
    sichern(anna, aktiv, 1, {"B": gesichert(HUELLE, 3)})
    assert pakete(sicherung)["B"] == gesichert({**HUELLE, "iv": "endlaXRlcml2"}, 2)
    # Der frühere Index gewinnt auch ohne Hülle: Sonst fehlte der Sicherung der Anfang der Sitzung. Umstellen lässt
    # sie sich dann erst, wenn ein Gerät mit dem Schlüssel auch diese Sitzung eingehüllt hat.
    sichern(anna, aktiv, 1, {"A": gesichert(PAKET, 0)})
    assert pakete(sicherung)["A"] == gesichert(PAKET, 0)
    assert sichern(anna, aktiv, 1, {}, require_envelope=True).status_code == 409
    assert sichern(anna, aktiv, 1, {"A": gesichert(HUELLE, 0)}, require_envelope=True).status_code == 201
    assert {eintrag["session_data"]["huelle"] for eintrag in pakete(sicherung).values()} == {"A256GCM"}


def test_status_und_mitglieder(aktiv: Any, anna: Any, ben: Any, make_member: Any) -> None:
    make_member(aktiv, ["dashboard.view"], email="ohne@example.org")
    einrichten(anna, aktiv)
    client = angemeldet(anna.user)
    status = client.get(f"/work/{aktiv.slug}/e2e/status/").json()
    assert status["aktiv"] is True
    assert status["kennung"] == matrix_kennung(anna.pk)
    assert status["organisation"] == str(aktiv.pk)
    assert [g["device_id"] for g in status["geraete"]] == ["GERAETAAAA"]
    mitglieder = client.get(f"/work/{aktiv.slug}/e2e/mitglieder/").json()
    assert {m["kennung"] for m in mitglieder["mitglieder"]} == {matrix_kennung(anna.pk), matrix_kennung(ben.pk)}


def _identitaet(mitglied: Any, org: Any, haupt: str = "HAUPT", **kopf: Any) -> Any:
    signier = {
        "master_key": {"user_id": matrix_kennung(mitglied.pk), "usage": ["master"], "keys": {f"ed25519:{haupt}": haupt}}
    }
    return api(mitglied.user, org, "work.e2e_identity.upload", {"signing_keys": json.dumps(signier), **kopf})


def test_identitaet_ersetzen_nur_mit_passwort_und_hinweis(aktiv: Any, anna: Any) -> None:
    from apps.accounts.models import SecurityNotification

    assert _identitaet(anna, aktiv).status_code == 201
    assert _identitaet(anna, aktiv, "NEU").status_code == 403
    anna.user.set_password(PASSWORT)
    anna.user.save(update_fields=["password"])
    assert _identitaet_ganz(anna, aktiv, "NEU", password=PASSWORT).status_code == 201
    assert SecurityNotification.objects.filter(user=anna.user, title__contains="Neue Identität").exists()


def test_neues_geraet_meldet_sich_beim_konto(aktiv: Any, anna: Any) -> None:
    from apps.accounts.models import SecurityNotification

    einrichten(anna, aktiv)
    assert SecurityNotification.objects.filter(user=anna.user, title__contains="Neues Gerät").count() == 1
    einrichten(anna, aktiv)  # dasselbe Gerät erneut: kein weiterer Hinweis
    assert SecurityNotification.objects.filter(user=anna.user, title__contains="Neues Gerät").count() == 1


def test_ausgeschaltet_bleiben_bestehende_identitaeten_handlungsfaehig(aktiv: Any, anna: Any, ben: Any) -> None:
    _identitaet(anna, aktiv)
    dienste.setze_aktiv(aktiv, False)
    # Wer schon eine Identität hat, richtet weitere Geräte ein und tauscht Schlüssel aus
    assert einrichten(anna, aktiv).status_code == 201
    # Neu einrichten und neu kommentieren nur eingeschaltet
    assert _identitaet(ben, aktiv).status_code == 409
    assert einrichten(ben, aktiv, device_id="GERAETBBBB").status_code == 409


def test_postfach_eines_geraets_ist_begrenzt(aktiv: Any, anna: Any, ben: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(dienste, "MAX_WARTEND", 2)
    einrichten(ben, aktiv, device_id="GERAETBBBB")
    einrichten(anna, aktiv)
    nachricht = json.dumps({matrix_kennung(ben.pk): {"*": {"algorithm": "m.olm.v1.curve25519-aes-sha2"}}})
    for _ in range(2):
        antwort = api(
            anna.user, aktiv, "work.e2e_to_device.send", {"event_type": "m.room.encrypted", "messages": nachricht}
        )
        assert antwort.status_code == 201
    voll = api(anna.user, aktiv, "work.e2e_to_device.send", {"event_type": "m.room.encrypted", "messages": nachricht})
    assert voll.status_code == 409
    assert E2EGeraeteNachricht.objects.count() == 2


def test_bestaetigungen_sieht_nur_wer_bestaetigt_hat(aktiv: Any, anna: Any, ben: Any, make_member: Any) -> None:
    cara = make_member(aktiv, RECHTE, email="cara@example.org")
    _identitaet(anna, aktiv)
    haupt = {"user_id": matrix_kennung(anna.pk), "usage": ["master"], "keys": {"ed25519:HAUPT": "HAUPT"}}
    signiert = {**haupt, "signatures": {matrix_kennung(ben.pk): {"ed25519:BENNUTZER": "c2ln"}}}
    api(
        ben.user,
        aktiv,
        "work.e2e_identity.upload",
        {"signatures": json.dumps({matrix_kennung(anna.pk): {"HAUPT": signiert}})},
    )
    fuer_cara = (
        angemeldet(cara.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)}).json()
    )
    assert matrix_kennung(ben.pk) not in fuer_cara["master_keys"][matrix_kennung(anna.pk)]["signatures"]
    fuer_ben = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)}).json()
    assert matrix_kennung(ben.pk) in fuer_ben["master_keys"][matrix_kennung(anna.pk)]["signatures"]


# =============================================================================
# Austritt
# =============================================================================


def test_deaktivierung_entfernt_geraete_und_schliesst_aus(aktiv: Any, anna: Any, ben: Any) -> None:
    einrichten(anna, aktiv)
    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "Y2hpZmZyYXQ="}
    api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor)})
    _identitaet(anna, aktiv)
    stand = dienste.aenderungen_seit(aktiv, None)[1]
    anna.is_active = False
    anna.save()
    assert not E2EGeraet.objects.filter(membership=anna).exists()
    # Die übrigen Geräte erfahren, dass Anna ausgeschieden ist, und bekommen keine Geräte mehr für sie
    assert dienste.aenderungen_seit(aktiv, stand)[2] == [matrix_kennung(anna.pk)]
    abfrage = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/schluessel/", {"user": matrix_kennung(anna.pk)})
    assert abfrage.json()["device_keys"] == {matrix_kennung(anna.pk): {}}
    # Der Tresor bleibt für eine Reaktivierung
    assert E2ETresor.objects.filter(membership=anna).exists()
    mitglieder = angemeldet(ben.user).get(f"/work/{aktiv.slug}/e2e/mitglieder/").json()["mitglieder"]
    assert matrix_kennung(anna.pk) not in {m["kennung"] for m in mitglieder}
    nachricht = {matrix_kennung(anna.pk): {"*": {"algorithm": "m.olm.v1.curve25519-aes-sha2", "ciphertext": {}}}}
    antwort = api(
        ben.user,
        aktiv,
        "work.e2e_to_device.send",
        {"event_type": "m.room.encrypted", "messages": json.dumps(nachricht)},
    )
    assert antwort.status_code == 409


def test_entfernen_loescht_alles(aktiv: Any, anna: Any) -> None:
    einrichten(anna, aktiv)
    tresor = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "Y2hpZmZyYXQ="}
    api(anna.user, aktiv, "work.e2e_vault.store", {"vault": json.dumps(tresor)})
    anna.delete()
    assert not E2EGeraet.objects.exists()
    assert not E2ETresor.objects.exists()


def test_cross_signing_behaelt_die_selbstsignatur_des_geraets(aktiv: Any, anna: Any) -> None:
    einrichten(anna, aktiv)
    kennung = matrix_kennung(anna.pk)
    signiert = {**geraeteschluessel(anna, "GERAETAAAA"), "signatures": {kennung: {"ed25519:SELBST": "c2ln"}}}
    antwort = api(
        anna.user, aktiv, "work.e2e_identity.upload", {"signatures": json.dumps({kennung: {"GERAETAAAA": signiert}})}
    )
    assert antwort.status_code == 201, antwort.content
    signaturen = E2EGeraet.objects.get(membership=anna).schluessel["signatures"][kennung]
    assert set(signaturen) == {"ed25519:GERAETAAAA", "ed25519:SELBST"}


# =============================================================================
# Abgebrochene Einrichtung fortsetzen, frühere Sicherung behalten (Issue #1943)
# =============================================================================

TRESOR: dict[str, Any] = {"v": 1, "kdf": "HKDF-SHA-256", "salt": "c2FsdA==", "iv": "aXY=", "ciphertext": "YWx0"}


@pytest.fixture
def anna_mit_passwort(anna: Any) -> Any:
    anna.user.set_password(PASSWORT)
    anna.user.save(update_fields=["password"])
    return anna


def _sicherung_anlegen(mitglied: Any, org: Any, **kopf: Any) -> Any:
    inhalt = {"algorithm": dienste.SICHERUNG_HUELLE, "auth_data": AUTH, **kopf}
    return api(mitglied.user, org, "work.e2e_backup.create", inhalt)


def _tresor_speichern(mitglied: Any, org: Any, chiffrat: str, **kopf: Any) -> Any:
    tresor = json.dumps({**TRESOR, "ciphertext": chiffrat})
    return api(mitglied.user, org, "work.e2e_vault.store", {"vault": tresor, **kopf})


def _status(mitglied: Any, org: Any) -> dict[str, Any]:
    return cast(dict[str, Any], angemeldet(mitglied.user).get(f"/work/{org.slug}/e2e/status/").json())


def _frueher(mitglied: Any, org: Any) -> dict[str, Any] | None:
    """Früherer Tresor samt Version der früheren Sicherung, wie der Browser sie zum Einlesen abfragt."""
    antwort = angemeldet(mitglied.user).get(f"/work/{org.slug}/e2e/tresor/").json()
    return cast("dict[str, Any] | None", antwort["vorher"])


def _versionen(mitglied: Any) -> list[int]:
    return sorted(E2ESicherung.objects.filter(membership=mitglied).values_list("version", flat=True))


@pytest.mark.parametrize("abbruch", ["geraet", "identitaet", "sicherung"])
def test_abgebrochene_ersteinrichtung_laesst_sich_zu_ende_fuehren(
    aktiv: Any, anna_mit_passwort: Any, abbruch: str
) -> None:
    """
    Die erste Einrichtung bricht nach dem Gerät, nach der Identität oder nach der Sicherung ab. Der Status nennt den
    halben Stand (Identität ohne Tresor), und ein neuer Versuch läuft mit dem Passwort bis zum Tresor durch.
    """
    anna = anna_mit_passwort
    einrichten(anna, aktiv, "HALBAAAAAA")
    if abbruch != "geraet":
        assert _identitaet(anna, aktiv).status_code == 201
    if abbruch == "sicherung":
        assert _sicherung_anlegen(anna, aktiv).status_code == 201
    status = _status(anna, aktiv)
    assert status["tresor"] is False and status["identitaet"] is (abbruch != "geraet")
    # Der neue Versuch räumt das halbe Gerät weg und beginnt von vorn
    assert api(anna.user, aktiv, "work.e2e_device.delete", {"device_id": "HALBAAAAAA"}).status_code == 201
    einrichten(anna, aktiv, "NEUAAAAAAA")
    if abbruch != "geraet":
        assert _identitaet(anna, aktiv, "NEU").status_code == 403
    assert _identitaet_ganz(anna, aktiv, "NEU", password=PASSWORT).status_code == 201
    if abbruch == "sicherung":
        assert _sicherung_anlegen(anna, aktiv).status_code == 403
    assert _sicherung_anlegen(anna, aktiv, password=PASSWORT).status_code == 201
    assert _tresor_speichern(anna, aktiv, "bmV1", password=PASSWORT).status_code == 201
    status = _status(anna, aktiv)
    assert status["tresor"] is True and status["identitaet"] is True
    assert [g["device_id"] for g in status["geraete"]] == ["NEUAAAAAAA"]
    # Vom abgebrochenen Versuch bleibt nichts: keine leere Sicherung, kein früherer Tresor
    assert len(_versionen(anna)) == 1
    assert status["vorherige"] is None and _frueher(anna, aktiv) is None


def test_zweiter_versuch_behaelt_die_sicherung_mit_den_sitzungen(aktiv: Any, anna_mit_passwort: Any) -> None:
    """
    Neueinrichten bricht nach dem Anlegen der Sicherung ab. Der zweite Versuch behält die Sicherung mit den Sitzungen
    (nicht die leere aus dem ersten) und macht den Tresor, der sie öffnet, zum früheren.
    """
    anna = anna_mit_passwort
    _sicherung_anlegen(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    _tresor_speichern(anna, aktiv, "YWx0")
    # Erster Versuch: Die neue Sicherung liegt an, der Tresor wurde nicht mehr gespeichert
    assert _sicherung_anlegen(anna, aktiv, password=PASSWORT).json()["data"]["version"] == "2"
    assert _versionen(anna) == [1, 2] and _frueher(anna, aktiv) is None
    # Zweiter Versuch
    assert _sicherung_anlegen(anna, aktiv, password=PASSWORT).json()["data"]["version"] == "3"
    assert _versionen(anna) == [1, 3]
    assert _tresor_speichern(anna, aktiv, "bmV1", password=PASSWORT).status_code == 201
    frueher = _frueher(anna, aktiv)
    assert frueher is not None and frueher["version"] == "1" and frueher["vault"]["ciphertext"] == "YWx0"
    assert pakete(E2ESicherung.objects.get(membership=anna, version=1)) == {"A": gesichert(HUELLE)}
    assert _status(anna, aktiv)["vorherige"]


def test_frueherer_tresor_gehoert_zur_frueheren_sicherung(aktiv: Any, anna_mit_passwort: Any) -> None:
    """
    Über mehrere Neueinrichtungen: Der frühere Tresor ist immer der, dessen Passphrase die behaltene frühere Sicherung
    öffnet. Eine Einrichtung, die nichts gesichert hat, verdrängt weder die Sicherung davor noch deren Tresor.
    """
    anna = anna_mit_passwort
    _sicherung_anlegen(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    _tresor_speichern(anna, aktiv, "ZWlucw==")
    # Zweite Einrichtung sichert nichts
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    _tresor_speichern(anna, aktiv, "endlaQ==", password=PASSWORT)
    frist = E2ETresor.objects.get(membership=anna).vorher_bis
    assert frist is not None
    # Dritte Einrichtung: Die leere zweite Sicherung entfällt, die erste und ihr Tresor bleiben, die Frist läuft weiter
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    _tresor_speichern(anna, aktiv, "ZHJlaQ==", password=PASSWORT)
    assert _versionen(anna) == [1, 3]
    frueher = _frueher(anna, aktiv)
    assert frueher is not None and frueher["version"] == "1" and frueher["vault"]["ciphertext"] == "ZWlucw=="
    assert E2ETresor.objects.get(membership=anna).vorher_bis == frist
    # Die dritte sichert; die vierte Einrichtung macht sie zur früheren, mit ihrem Tresor und neuer Frist
    sichern(anna, aktiv, 3, {"B": gesichert(HUELLE)})
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    assert _versionen(anna) == [3, 4] and _frueher(anna, aktiv) is None
    _tresor_speichern(anna, aktiv, "dmllcg==", password=PASSWORT)
    frueher = _frueher(anna, aktiv)
    assert frueher is not None and frueher["version"] == "3" and frueher["vault"]["ciphertext"] == "ZHJlaQ=="
    neue_frist = E2ETresor.objects.get(membership=anna).vorher_bis
    assert neue_frist is not None and neue_frist > frist


def test_ohne_gesicherte_sitzungen_bleibt_nichts_als_fruehere(aktiv: Any, anna_mit_passwort: Any) -> None:
    anna = anna_mit_passwort
    _sicherung_anlegen(anna, aktiv)
    _tresor_speichern(anna, aktiv, "YWx0")
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    _tresor_speichern(anna, aktiv, "bmV1", password=PASSWORT)
    assert _versionen(anna) == [2]
    assert _frueher(anna, aktiv) is None and _status(anna, aktiv)["vorherige"] is None


def test_zeitplan_laesst_die_sicherung_nach_einem_abbruch_stehen(aktiv: Any, anna_mit_passwort: Any) -> None:
    """
    Nach einem abgebrochenen Neueinrichten liegt die Sicherung mit den Sitzungen ohne früheren Tresor da. Der Zeitplan
    löscht sie erst, wenn seit dem Abbruch die Frist um ist, nicht schon, weil sie selbst älter als die Frist ist.
    """
    from datetime import timedelta

    from django.utils import timezone

    anna = anna_mit_passwort
    _sicherung_anlegen(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    _tresor_speichern(anna, aktiv, "YWx0")
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    jetzt = timezone.now()
    E2ESicherung.objects.filter(membership=anna, version=1).update(angelegt_am=jetzt - timedelta(days=90))
    E2ESicherung.objects.filter(membership=anna, version=2).update(angelegt_am=jetzt - timedelta(days=2))
    assert dienste.abgelaufene_vorherige_loeschen() == 0
    assert _versionen(anna) == [1, 2]
    E2ESicherung.objects.filter(membership=anna, version=2).update(
        angelegt_am=jetzt - timedelta(days=dienste.AUFBEWAHRUNG_VORHER_TAGE + 1)
    )
    assert dienste.abgelaufene_vorherige_loeschen() == 1
    assert _versionen(anna) == [2]


def test_zeitplan_haelt_die_frist_des_frueheren_tresors(aktiv: Any, anna_mit_passwort: Any) -> None:
    """
    Ist ein früherer Tresor gemerkt, gilt seine Frist auch über ein abgebrochenes Neueinrichten hinweg: Der Zeitplan
    löscht die frühere Sicherung weder vorher (weil die aktuelle alt ist) noch später als zugesagt.
    """
    from datetime import timedelta

    from django.utils import timezone

    anna = anna_mit_passwort
    _sicherung_anlegen(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    _tresor_speichern(anna, aktiv, "ZWlucw==")
    # Zweite Einrichtung sichert nichts; die dritte bricht nach dem Anlegen der Sicherung ab
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    _tresor_speichern(anna, aktiv, "endlaQ==", password=PASSWORT)
    _sicherung_anlegen(anna, aktiv, password=PASSWORT)
    assert _versionen(anna) == [1, 3]
    jetzt = timezone.now()
    alt = jetzt - timedelta(days=dienste.AUFBEWAHRUNG_VORHER_TAGE + 10)
    E2ESicherung.objects.filter(membership=anna, version=3).update(angelegt_am=alt)
    E2ETresor.objects.filter(membership=anna).update(vorher_bis=jetzt + timedelta(days=5))
    assert dienste.abgelaufene_vorherige_loeschen() == 0
    assert _versionen(anna) == [1, 3]
    E2ETresor.objects.filter(membership=anna).update(vorher_bis=jetzt - timedelta(days=1))
    assert dienste.abgelaufene_vorherige_loeschen() == 1
    assert _versionen(anna) == [3] and E2ETresor.objects.get(membership=anna).vorher is None


def _identitaet_ganz(mitglied: Any, org: Any, kuerzel: str = "EINS", **kopf: Any) -> Any:
    """Alle drei Signierschlüssel, wie der Browser sie beim Einrichten hochlädt."""
    kennung = matrix_kennung(mitglied.pk)
    signier = {
        f"{art}_key": {"user_id": kennung, "usage": [art], "keys": {f"ed25519:{kuerzel}{k}": f"{kuerzel}{k}"}}
        for art, k in (("master", "H"), ("self_signing", "S"), ("user_signing", "N"))
    }
    return api(mitglied.user, org, "work.e2e_identity.upload", {"signing_keys": json.dumps(signier), **kopf})


def test_neuer_hauptschluessel_nur_mit_den_abgeleiteten_schluesseln(aktiv: Any, anna_mit_passwort: Any) -> None:
    """
    Ein anderer Hauptschlüssel allein wird abgelehnt: Sonst blieben die Zeilen der beiden abgeleiteten Schlüssel
    älter als der Tresor, und der Status nennte das abgebrochene Neueinrichten nicht. Derselbe Hauptschlüssel darf
    allein noch einmal kommen.
    """
    anna = anna_mit_passwort
    assert _identitaet_ganz(anna, aktiv).status_code == 201
    _sicherung_anlegen(anna, aktiv)
    _tresor_speichern(anna, aktiv, "YWx0")

    abgelehnt = _identitaet(anna, aktiv, "ANDERER", password=PASSWORT)
    assert abgelehnt.status_code == 422
    haupt = E2ESignierschluessel.objects.get(membership=anna, art="master")
    assert haupt.schluessel["keys"] == {"ed25519:EINSH": "EINSH"}
    assert _status(anna, aktiv)["tresor_veraltet"] is False

    assert _identitaet(anna, aktiv, "EINSH", password=PASSWORT).status_code == 201
    assert _status(anna, aktiv)["tresor_veraltet"] is False


@pytest.mark.parametrize("abbruch", ["identitaet", "sicherung"])
def test_abgebrochenes_neueinrichten_nennt_der_status(aktiv: Any, anna_mit_passwort: Any, abbruch: str) -> None:
    """
    Neueinrichten bricht nach der Identität oder nach der Sicherung ab; der bisherige Tresor liegt weiter da. Der
    Status nennt das (``tresor_veraltet``), bis ein neuer Versuch den Tresor gespeichert hat. Eine Signatur am eigenen
    Hauptschlüssel zählt nicht als neue Identität.
    """
    anna = anna_mit_passwort
    kennung = matrix_kennung(anna.pk)
    assert _identitaet_ganz(anna, aktiv).status_code == 201
    _sicherung_anlegen(anna, aktiv)
    sichern(anna, aktiv, 1, {"A": gesichert(HUELLE)})
    _tresor_speichern(anna, aktiv, "YWx0")
    haupt = {"user_id": kennung, "usage": ["master"], "keys": {"ed25519:EINSH": "EINSH"}}
    signiert = {**haupt, "signatures": {kennung: {"ed25519:GERAETAAAA": "c2ln"}}}
    signaturen = {"signatures": json.dumps({kennung: {"EINSH": signiert}})}
    assert api(anna.user, aktiv, "work.e2e_identity.upload", signaturen).status_code == 201
    assert _status(anna, aktiv)["tresor_veraltet"] is False

    assert _identitaet_ganz(anna, aktiv, "ZWEI", password=PASSWORT).status_code == 201
    if abbruch == "sicherung":
        assert _sicherung_anlegen(anna, aktiv, password=PASSWORT).status_code == 201
    status = _status(anna, aktiv)
    assert status["tresor"] is True and status["tresor_veraltet"] is True

    # Der nächste Versuch läuft durch; die bisherige Sicherung und ihr Tresor bleiben als frühere
    assert _identitaet_ganz(anna, aktiv, "DREI", password=PASSWORT).status_code == 201
    assert _sicherung_anlegen(anna, aktiv, password=PASSWORT).status_code == 201
    assert _tresor_speichern(anna, aktiv, "bmV1", password=PASSWORT).status_code == 201
    status = _status(anna, aktiv)
    assert status["tresor_veraltet"] is False and status["vorherige"]
    frueher = _frueher(anna, aktiv)
    assert frueher is not None and frueher["version"] == "1" and frueher["vault"]["ciphertext"] == "YWx0"
