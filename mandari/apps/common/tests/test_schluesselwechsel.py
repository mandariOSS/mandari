# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schlüsselwechsel mit Werten jeder Schlüsselart.

Der Bestand enthält je Art mindestens einen Wert: Mandanteninhalte (auch über mehrere
Fremdschlüssel entfernt), Zugangsdaten der Organisation, plattformweite Geheimnisse mit
dem Hauptschlüssel und den zweiten Faktor (verschlüsselt und als Klartext-Altbestand).
Geprüft wird über die Zugriffswege der Anwendung, nicht über den Wechsel selbst.
"""

from __future__ import annotations

import base64
import io
import re
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, cast
from unittest import mock

import pytest
from cryptography.exceptions import InvalidTag
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import models
from django.db.models.functions import Cast
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import TwoFactorDevice, User
from apps.accounts.services import TwoFactorService
from apps.common import feldverschluesselung, key_rotation
from apps.common.crypto_registry import ENCRYPTED_FIELDS, EncryptedField, KeyKind, Speicherform
from apps.common.encryption import (
    FERNET_PREFIX,
    TWO_FACTOR_PREFIX,
    TenantEncryption,
    aes_open,
    decode_master_key,
    two_factor_key,
    two_factor_open,
)
from apps.common.key_rotation import FieldReport, KeyRotation, RotationError, ScanResult, Status
from apps.common.models import (
    AISettings,
    Indexschluessel,
    SiteSettings,
    _decrypt_platform_secret,
    _encrypt_platform_secret,
)
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from apps.session.models import SessionMeeting, SessionOrganization, SessionPerson, SessionProtocol, SessionTenant
from apps.tenants.models import Organization
from apps.tresor.models import Personenschluessel
from apps.tresor.router import tresor_datenbank
from apps.work.faction.models import FactionMeeting, FactionProtocolEntry
from apps.work.motions.models import Motion
from apps.work.support.models import SupportTicket, SupportTicketMessage

pytestmark = pytest.mark.django_db

ALT_TOTP = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
#: Editor-Zustand: beliebige Bytes, nicht als Text lesbar
YJS_ZUSTAND = bytes(range(256)) + b"yjs-geheim" + secrets.token_bytes(64)


def _neuer_schluessel() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


ALT = _neuer_schluessel()
NEU = _neuer_schluessel()


def _nur(schluessel: str) -> Any:
    return override_settings(ENCRYPTION_MASTER_KEY=schluessel, ENCRYPTION_MASTER_KEY_PREVIOUS="")


def _uebergang() -> Any:
    """Neuer Hauptschlüssel aktiv, alter nur zum Lesen – so läuft die Anwendung während des Wechsels."""
    return override_settings(ENCRYPTION_MASTER_KEY=NEU, ENCRYPTION_MASTER_KEY_PREVIOUS=ALT)


@dataclass
class Bestand:
    org: Organization
    ticket: SupportTicket
    nachricht: SupportTicketMessage
    mandant: SessionTenant
    person: SessionPerson
    sitzung: SessionMeeting
    niederschrift: SessionProtocol
    protokolleintrag: FactionProtocolEntry
    nutzer: User
    altnutzer: User
    dokument: Motion


def _anlegen() -> Bestand:
    org = cast(Organization, cast(Any, OrganizationFactory)(name="Fraktion Wechsel", slug="fraktion-wechsel"))
    org.set_smtp_password("smtp-geheim-org")
    org.set_ai_api_key("ki-geheim-org")
    org.save()
    mitglied = cast(Any, MembershipFactory)(organization=org)
    ticket = SupportTicket(organization=org, subject="Frage", created_by=mitglied)
    cast(Any, ticket).set_description_encrypted("ticket-geheim")
    ticket.save()
    nachricht = SupportTicketMessage(ticket=ticket, author_membership=mitglied)
    cast(Any, nachricht).set_content_encrypted("nachricht-geheim")
    nachricht.save()
    dokument = Motion(organization=org, author=mitglied, title="Antrag")
    cast(Any, dokument).set_content_encrypted("antrag-geheim")
    dokument.set_yjs_state(YJS_ZUSTAND)
    dokument.save()

    mandant = SessionTenant.objects.create(name="Stadt Wechsel", slug="stadt-wechsel")
    person = SessionPerson(tenant=mandant, given_name="P", family_name="Iban")
    cast(Any, person).set_bank_iban_encrypted("iban-geheim")
    person.save()
    gremium = SessionOrganization.objects.create(tenant=mandant, name="Rat")
    sitzung = SessionMeeting(tenant=mandant, name="Rat", organization=gremium, start=timezone.now(), is_public=True)
    cast(Any, sitzung).set_internal_notes_encrypted("notiz-geheim")
    cast(Any, sitzung).set_remote_access_encrypted("zugang-geheim")
    sitzung.save()
    # Mandanteninhalte über zwei Fremdschlüssel: Sitzung → Mandant bzw. Sitzung → Organisation
    niederschrift = SessionProtocol(meeting=sitzung)
    cast(Any, niederschrift).set_content_encrypted("niederschrift-geheim")
    niederschrift.save()
    fraktionssitzung = FactionMeeting.objects.create(organization=org, title="Sitzung", start=timezone.now())
    protokolleintrag = FactionProtocolEntry(meeting=fraktionssitzung)
    cast(Any, protokolleintrag).set_content_encrypted("protokolleintrag-geheim")
    cast(Any, protokolleintrag).save()

    ki = AISettings.objects.get_or_create(pk=1)[0]
    ki.set_api_key("ki-geheim-global")
    cast(Any, ki).save()
    system = SiteSettings.get_settings()
    system.set_email_host_password("smtp-geheim-system")
    # Früherer Nebius-Schlüssel (ungenutzt seit Issue #950): Solange die Spalte besteht, gehört sie zum Wechsel
    system.nebius_api_key_encrypted = _encrypt_platform_secret("nebius-geheim-system")
    cast(Any, system).save()
    nutzer = cast(User, cast(Any, UserFactory)(email="zwei-faktor@example.org"))
    TwoFactorService().setup_2fa(nutzer)
    altnutzer = cast(User, cast(Any, UserFactory)(email="altbestand@example.org"))
    TwoFactorDevice.objects.create(user=altnutzer, secret_encrypted=ALT_TOTP.encode(), is_confirmed=True)

    return Bestand(
        org=org,
        ticket=ticket,
        nachricht=nachricht,
        mandant=mandant,
        person=person,
        sitzung=sitzung,
        niederschrift=niederschrift,
        protokolleintrag=protokolleintrag,
        nutzer=nutzer,
        altnutzer=altnutzer,
        dokument=dokument,
    )


def _lesen(b: Bestand) -> dict[str, str]:
    """Alle Werte über die Zugriffswege der Anwendung, frisch aus der Datenbank."""
    org = Organization.objects.get(pk=b.org.pk)
    service = TwoFactorService()
    geraet = TwoFactorDevice.objects.get(user=b.nutzer)

    def entschluesselt(model: Any, pk: Any, getter: str) -> str:
        return str(getattr(model.objects.get(pk=pk), getter)())

    system = SiteSettings.objects.get(pk=1)  # an der Zwischenspeicherung vorbei
    zustand = Motion.objects.get(pk=b.dokument.pk).get_yjs_state()

    return {
        "smtp": org.get_smtp_password(),
        "ki_org": org.get_ai_api_key(),
        "ticket": entschluesselt(SupportTicket, b.ticket.pk, "get_description_decrypted"),
        "nachricht": entschluesselt(SupportTicketMessage, b.nachricht.pk, "get_content_decrypted"),
        "iban": entschluesselt(SessionPerson, b.person.pk, "get_bank_iban_decrypted"),
        "notiz": entschluesselt(SessionMeeting, b.sitzung.pk, "get_internal_notes_decrypted"),
        "zugang": entschluesselt(SessionMeeting, b.sitzung.pk, "get_remote_access_decrypted"),
        "niederschrift": entschluesselt(SessionProtocol, b.niederschrift.pk, "get_content_decrypted"),
        "protokolleintrag": entschluesselt(FactionProtocolEntry, b.protokolleintrag.pk, "get_content_decrypted"),
        "ki_global": AISettings.objects.get(pk=1).get_api_key(),
        "smtp_system": system.get_email_host_password(),
        "nebius_system": _decrypt_platform_secret(system.nebius_api_key_encrypted, "Nebius"),
        "antrag": entschluesselt(Motion, b.dokument.pk, "get_content_decrypted"),
        "yjs": zustand.hex() if zustand == YJS_ZUSTAND else "abweichend",
        "totp": service._decrypt(geraet.secret_encrypted),
        "backup": service._decrypt(geraet.backup_codes_encrypted),
        "totp_alt": service._decrypt(TwoFactorDevice.objects.get(user=b.altnutzer).secret_encrypted),
    }


def _roh() -> dict[str, list[tuple[str, bytes | None]]]:
    """Gespeicherte Bytes aller eingetragenen Felder (zum Vergleich vorher/nachher)."""
    ergebnis = {}
    for entry in ENCRYPTED_FIELDS:
        manager = apps.get_model(entry.model)._base_manager
        if entry.form is Speicherform.BINAER:
            zeilen = list(manager.values_list("pk", entry.field))
        else:
            # Transparent verschlüsselte Felder: den gespeicherten Text, nicht den beim Laden entschlüsselten Wert
            roh = manager.annotate(_roh=Cast(entry.field, output_field=models.TextField()))
            zeilen = [(pk, wert.encode() if wert is not None else None) for pk, wert in roh.values_list("pk", "_roh")]
        ergebnis[entry.label] = sorted((str(pk), bytes(wert) if wert is not None else None) for pk, wert in zeilen)
    return ergebnis


def _mandantenschluessel(model: Any, pk: Any, master: str) -> bytes:
    return aes_open(decode_master_key(master), bytes(model.objects.get(pk=pk).encryption_key))


def _befehl(*args: str) -> str:
    ausgabe = io.StringIO()
    call_command("rotate_encryption", *args, stdout=ausgabe)
    return ausgabe.getvalue()


@pytest.fixture
def bestand() -> Iterator[tuple[Bestand, dict[str, str]]]:
    # Indexschlüssel der Konto-Adressen (#1696) unter dem Hauptschlüssel des Tests neu anlegen: Die Migration packt ihn
    # mit dem Schlüssel der Testumgebung ein, und ein im Prozess gemerkter stammte aus einem anderen Test
    Indexschluessel.objects.all().delete()
    feldverschluesselung._indexschluessel.clear()
    # Tresor-Schlüssel, die ein anderer Test im selben Prozess außerhalb seiner Testtransaktion hinterlassen hat, sind
    # mit dem Hauptschlüssel der Testumgebung eingepackt und unter ALT unlesbar; der Wechsel bräche zu Recht ab. Die
    # Löschung gilt nur in der Transaktion dieses Tests (#1696).
    Personenschluessel.objects.using(tresor_datenbank()).all().delete()
    with _nur(ALT):
        b = _anlegen()
        erwartet = _lesen(b)
    assert all(erwartet.values())
    yield b, erwartet


def test_uebergang_liest_mit_altem_und_neuem_hauptschluessel(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, erwartet = bestand
    with _uebergang():
        assert _lesen(b) == erwartet


def test_wechsel_erfasst_jede_schluesselart(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, erwartet = bestand
    with _nur(ALT):
        alt_org = _mandantenschluessel(Organization, b.org.pk, ALT)
        alt_session = _mandantenschluessel(SessionTenant, b.mandant.pk, ALT)

    with _uebergang():
        ausgabe = _befehl()
        assert _lesen(b) == erwartet  # auch vor dem Abschluss vollständig lesbar
        ausgabe += _befehl("--finalize")
    assert "ENCRYPTION_MASTER_KEY_PREVIOUS kann jetzt geleert werden" in ausgabe

    with _nur(NEU):
        assert _lesen(b) == erwartet
        # Die zwischengespeicherte Instanz mit dem alten Geheimtext ist verworfen
        assert SiteSettings.get_settings().get_email_host_password() == erwartet["smtp_system"]
        neu_org = _mandantenschluessel(Organization, b.org.pk, NEU)
        neu_session = _mandantenschluessel(SessionTenant, b.mandant.pk, NEU)
        scan = KeyRotation().scan()
    assert neu_org != alt_org and neu_session != alt_session
    assert not Organization.objects.get(pk=b.org.pk).encryption_key_previous
    assert not SessionTenant.objects.get(pk=b.mandant.pk).encryption_key_previous
    assert scan.count(Status.PREVIOUS, Status.PLAINTEXT, Status.UNREADABLE) == 0
    # Jeder gespeicherte Geheimtext ist erfasst: der Bestand, die beiden Mandantenschlüssel und alles, was beim Anlegen
    # sonst verschlüsselt entsteht (Titel, Namen, Rollen …, #1695). Personenschlüssel wechseln hier nicht mit.
    roh = _roh()
    gespeichert = sum(
        1
        for entry in ENCRYPTED_FIELDS
        if entry.kind is not KeyKind.PERSON and entry.form is not Speicherform.DATEI
        for _pk, wert in roh[entry.label]
        if wert and (entry.form is Speicherform.BINAER or b"enc:v1:" in wert)
    )
    assert scan.count(Status.CURRENT) == gespeichert >= len(erwartet) + 2

    # Weder alter Hauptschlüssel noch alte Mandantenschlüssel öffnen noch irgendetwas
    alt_master = decode_master_key(ALT)
    org = Organization.objects.get(pk=b.org.pk)
    system = SiteSettings.objects.get(pk=1)
    for wert, schluessel in (
        (AISettings.objects.get(pk=1).api_key_encrypted, alt_master),
        (system.email_host_password_encrypted, alt_master),
        (system.nebius_api_key_encrypted, alt_master),
        (Motion.objects.get(pk=b.dokument.pk).yjs_document_encrypted, alt_org),
        (org.encryption_key, alt_master),
        (org.smtp_password_encrypted, alt_org),
        (SupportTicketMessage.objects.get(pk=b.nachricht.pk).content_encrypted, alt_org),
        (SessionProtocol.objects.get(pk=b.niederschrift.pk).content_encrypted, alt_session),
        (FactionProtocolEntry.objects.get(pk=b.protokolleintrag.pk).content_encrypted, alt_org),
    ):
        with pytest.raises(InvalidTag):
            aes_open(schluessel, bytes(cast(Any, wert)))
    # Der Klartext-Altbestand des zweiten Faktors ist jetzt verschlüsselt
    assert bytes(TwoFactorDevice.objects.get(user=b.altnutzer).secret_encrypted) != ALT_TOTP.encode()
    # Keine Werte in der Ausgabe
    assert not any(wert in ausgabe for wert in erwartet.values())


def _zweiter_faktor(nutzer: User) -> bytes:
    return bytes(cast(Any, TwoFactorDevice.objects.get(user=nutzer).secret_encrypted))


def test_zweiter_faktor_wird_mit_schalter_auf_aes256_umgeschrieben(bestand: tuple[Bestand, dict[str, str]]) -> None:
    """``TWO_FACTOR_AES256``: Fernet zählt als alter Stand, der Lauf schreibt Fernet und Klartext um (#1924)."""
    b, erwartet = bestand
    zweiter = (KeyKind.TWO_FACTOR,)
    with _nur(ALT):
        assert _zweiter_faktor(b.nutzer).startswith(FERNET_PREFIX)
        ohne = KeyRotation().scan()
        assert ohne.count(Status.PREVIOUS, kinds=zweiter) == 0, "ohne Schalter ist Fernet der aktuelle Stand"
        with override_settings(TWO_FACTOR_AES256=True):
            vorher = KeyRotation().scan()
            assert vorher.count(Status.PREVIOUS, kinds=zweiter) == ohne.count(Status.CURRENT, kinds=zweiter) > 0
            assert _lesen(b) == erwartet
            _befehl("--master-only")
            assert _zweiter_faktor(b.nutzer).startswith(TWO_FACTOR_PREFIX)
            assert _zweiter_faktor(b.altnutzer).startswith(TWO_FACTOR_PREFIX)
            nachher = KeyRotation().scan()
            assert nachher.count(Status.PREVIOUS, Status.PLAINTEXT, Status.UNREADABLE, kinds=zweiter) == 0
            assert _lesen(b) == erwartet
        # Schalter wieder aus: Das neue Format bleibt lesbar und gilt als aktuell
        assert _lesen(b) == erwartet
        assert KeyRotation().scan().count(Status.PREVIOUS, Status.UNREADABLE, kinds=zweiter) == 0
    # Ein späterer Wechsel des Hauptschlüssels ohne Schalter stuft nicht auf Fernet zurück
    with _uebergang():
        ausgabe = _befehl("--master-only")
        assert _zweiter_faktor(b.nutzer).startswith(TWO_FACTOR_PREFIX)
        assert _lesen(b) == erwartet
    assert "Zweiter Faktor: geschrieben wird Fernet (TWO_FACTOR_AES256 aus)" in ausgabe


def test_hauptschluesselwechsel_mit_zweitem_faktor_in_aes256(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, erwartet = bestand
    with override_settings(TWO_FACTOR_AES256=True):
        with _nur(ALT):
            _befehl("--master-only")
        with _uebergang():
            assert _lesen(b) == erwartet, "mit dem vorherigen Hauptschlüssel lesbar"
            _befehl()
            _befehl("--finalize")
        with _nur(NEU):
            assert _lesen(b) == erwartet
            wert = _zweiter_faktor(b.nutzer)
    assert two_factor_open([two_factor_key(decode_master_key(ALT))], wert) is None
    assert two_factor_open([two_factor_key(decode_master_key(NEU))], wert) is not None


def test_nur_hauptschluessel_behaelt_mandantenschluessel(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, erwartet = bestand
    with _nur(ALT):
        alt_org = _mandantenschluessel(Organization, b.org.pk, ALT)
    with _uebergang():
        _befehl("--master-only")
    with _nur(NEU):
        assert _lesen(b) == erwartet
        assert _mandantenschluessel(Organization, b.org.pk, NEU) == alt_org
    assert not Organization.objects.get(pk=b.org.pk).encryption_key_previous


def test_dry_run_aendert_nichts_und_zeigt_keine_werte(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, erwartet = bestand
    vorher = _roh()
    with _uebergang():
        ausgabe = _befehl("--dry-run")
    assert _roh() == vorher
    assert "DRY-RUN" in ausgabe
    assert "tenants.Organization.smtp_password_encrypted" in ausgabe
    assert "accounts.TwoFactorDevice.secret_encrypted" in ausgabe
    assert "Neue Mandantenschlüssel: 2" in ausgabe
    assert not any(wert in ausgabe for wert in erwartet.values())
    assert ALT not in ausgabe and NEU not in ausgabe


def test_fehler_auf_hauptschluessel_ebene_laesst_alten_stand_vollstaendig(
    bestand: tuple[Bestand, dict[str, str]],
) -> None:
    b, erwartet = bestand
    vorher = _roh()
    echt = key_rotation._store
    aufrufe = {"n": 0}

    def abbruch_beim_vierten(*args: Any) -> int:
        aufrufe["n"] += 1
        if aufrufe["n"] == 4:
            raise RuntimeError("Simulierter Abbruch")
        return echt(*args)

    with (
        _uebergang(),
        mock.patch.object(key_rotation, "_store", side_effect=abbruch_beim_vierten),
        pytest.raises(RuntimeError),
    ):
        _befehl()
    assert aufrufe["n"] == 4
    assert _roh() == vorher
    with _nur(ALT):
        assert _lesen(b) == erwartet  # Umgebung zurückdrehen genügt


def test_fehler_bei_mandanteninhalten_bleibt_lesbar_und_wird_fortgesetzt(
    bestand: tuple[Bestand, dict[str, str]],
) -> None:
    b, erwartet = bestand
    with _nur(ALT):
        alt_session = _mandantenschluessel(SessionTenant, b.mandant.pk, ALT)
    echt = key_rotation._store

    def abbruch_mitten_im_session_mandanten(model: Any, *args: Any) -> int:
        if model is SessionMeeting:  # SessionPerson des Mandanten ist zu diesem Zeitpunkt schon umgeschrieben
            raise RuntimeError("Simulierter Abbruch")
        return echt(model, *args)

    with _uebergang():
        with (
            mock.patch.object(key_rotation, "_store", side_effect=abbruch_mitten_im_session_mandanten),
            pytest.raises(RuntimeError),
        ):
            _befehl()
        assert _lesen(b) == erwartet
        # Organisation fertig umgestellt, Session-Mandant vollständig beim alten Schlüssel
        assert Organization.objects.get(pk=b.org.pk).encryption_key_previous
        assert not SessionTenant.objects.get(pk=b.mandant.pk).encryption_key_previous
        assert _mandantenschluessel(SessionTenant, b.mandant.pk, NEU) == alt_session
        org_schluessel = _mandantenschluessel(Organization, b.org.pk, NEU)

        ausgabe = _befehl()  # zweiter Lauf setzt fort
        assert re.search(r"Fortgesetzte Wechsel:\s+1\n", ausgabe)
        assert re.search(r"Neue Mandantenschlüssel:\s+1\n", ausgabe)
        assert _mandantenschluessel(Organization, b.org.pk, NEU) == org_schluessel  # kein weiterer neuer Schlüssel
        assert _lesen(b) == erwartet
        _befehl("--finalize")
    with _nur(NEU):
        assert _lesen(b) == erwartet


def test_unlesbare_werte_brechen_vor_jeder_aenderung_ab(bestand: tuple[Bestand, dict[str, str]]) -> None:
    b, _erwartet = bestand
    SupportTicket.objects.filter(pk=b.ticket.pk).update(description_encrypted=secrets.token_bytes(48))
    vorher = _roh()
    with _uebergang():
        with pytest.raises(CommandError, match="work.SupportTicket.description_encrypted"):
            _befehl()
        assert _roh() == vorher
        _befehl("--ignore-unreadable")
        _befehl("--finalize", "--ignore-unreadable")
    fremd = [wert for pk, wert in _roh()["work.SupportTicket.description_encrypted"] if pk == str(b.ticket.pk)]
    assert fremd == [vorher["work.SupportTicket.description_encrypted"][0][1]]


def test_werte_ohne_schluesselart_brechen_ab() -> None:
    # Ein Feld, das angelegt ist, aber noch keinen Schreibpfad und damit keine Schlüsselart hat
    reserviert = EncryptedField("beispiel.Modell", "vorgesehen_encrypted", KeyKind.RESERVED)
    bericht = FieldReport(reserviert)
    bericht.add(Status.UNASSIGNED, "123")
    with _nur(ALT), pytest.raises(RotationError, match="beispiel.Modell.vorgesehen_encrypted"):
        KeyRotation().check_preconditions(ScanResult([bericht], {}, {}))


def test_veraltete_instanz_schreibt_keinen_alten_schluessel_zurueck(
    bestand: tuple[Bestand, dict[str, str]],
) -> None:
    b, erwartet = bestand
    veraltet = Organization.objects.get(pk=b.org.pk)
    with _uebergang():
        _befehl()
        veraltet.name = "Fraktion Wechsel umbenannt"
        veraltet.save()  # z. B. ein vor dem Wechsel geöffnetes Admin-Formular
        _befehl("--finalize")
        # Liest trotz veralteter Schlüsselspalten: die Instanz lädt die Schlüssel nach
        wert = TenantEncryption(veraltet).decrypt(SupportTicket.objects.get(pk=b.ticket.pk).description_encrypted)
    assert wert == erwartet["ticket"]
    assert Organization.objects.get(pk=b.org.pk).name == "Fraktion Wechsel umbenannt"
    with _nur(NEU):
        assert _lesen(b) == erwartet
