# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schlüssel je Person und Crypto-Shredding (Issue #1696).

Kern ist der Test aus dem Issue: Eine Sicherung von **vor** der Löschung wird zurückgespielt – die Daten der Person
bleiben unlesbar, weil ihr Schlüssel nur im Tresor lag und dort vernichtet ist. Simuliert wird die Sicherung mit den
gespeicherten Rohwerten der Hauptdatenbank; genau die enthält ein Dump.
"""

from __future__ import annotations

import base64
import io
import secrets
import uuid
from datetime import date
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import models, transaction
from django.db.models.functions import Cast
from django.test import override_settings

from apps.accounts.models import SecurityAuditLog, User
from apps.common.feldverschluesselung import (
    ART_PERSON,
    PRAEFIX,
    Geheimtext,
    Unlesbar,
    entschluesseln,
    verschluesseln,
)
from apps.common.feldverschluesselung import personenschluessel_fuer as feld_personenschluessel_fuer
from apps.common.key_rotation import KeyRotation
from apps.common.tests import factories
from apps.tresor import dienst
from apps.tresor.models import Personenschluessel, Vernichtung
from apps.work.organization.models import MemberAbsence

pytestmark = pytest.mark.django_db

fabrik: Any = factories


@pytest.fixture(autouse=True)
def _frischer_cache() -> Any:
    dienst.cache_leeren()
    yield
    dienst.cache_leeren()


def _roh(model: type[models.Model], pk: Any, feld: str) -> str:
    return str(
        model._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


def _konto(telefon: str = "0251 4711") -> User:
    nutzer: User = fabrik.UserFactory()
    nutzer.phone = telefon
    nutzer.save()
    return nutzer


def test_vorrat_bevorzugt_gesicherte_schluessel() -> None:
    dienst.vorrat_auffuellen(ziel=3)
    gesichert = Personenschluessel.objects.filter(vergeben_am__isnull=True).order_by("-erzeugt_am").first()
    assert gesichert is not None
    Personenschluessel.objects.filter(pk=gesichert.pk).update(gesichert=True)
    assert dienst.schluessel_vergeben() == gesichert.pk
    # Untergrenze unterschritten: der Vorrat wird aufgefüllt
    assert Personenschluessel.objects.filter(vergeben_am__isnull=True).count() >= dienst.VORRAT_MINDESTENS


def test_sicherung_bestaetigen_markiert_bis_zum_zeitpunkt() -> None:
    dienst.vorrat_auffuellen(ziel=2)
    ausgabe = io.StringIO()
    vorher = set(Personenschluessel.objects.values_list("pk", flat=True))
    call_command("tresor_sicherung_bestaetigen", "--bis", "2999-01-01T00:00:00+00:00", stdout=ausgabe)
    assert set(Personenschluessel.objects.filter(gesichert=True).values_list("pk", flat=True)) == vorher
    # Andere Tests im selben Prozess können Schlüssel im Tresor hinterlassen haben: markiert werden alle vorhandenen
    assert f"Gesichert markiert: {len(vorher)}" in ausgabe.getvalue()
    # Danach ist der Vorrat wieder aufgefüllt; die neuen sind noch nicht gesichert
    assert Personenschluessel.objects.filter(vergeben_am__isnull=True).count() == dienst.VORRAT_ZIEL


def test_telefon_liegt_unter_dem_personenschluessel() -> None:
    nutzer = _konto()
    roh = _roh(User, nutzer.pk, "phone")
    geheim = Geheimtext.lesen(roh)
    assert geheim is not None and geheim.art == ART_PERSON
    assert nutzer.personenschluessel is not None and geheim.ref == nutzer.personenschluessel.hex
    # Die ganze Nummer: ihr Leerzeichen kommt in Schlüsselkennung (hex) und Chiffrat (base64url) nie vor, „4711“
    # allein steht dort zufällig etwa einmal in 2.500 Läufen
    assert "0251 4711" not in roh
    assert User.objects.get(pk=nutzer.pk).phone == "0251 4711"


def test_sicherung_von_vor_der_loeschung_bleibt_unlesbar(django_capture_on_commit_callbacks: Any) -> None:
    """Issue #1696: Sicherung von vor der Löschung zurückgespielt → Daten der Person unlesbar."""
    org = fabrik.OrganizationFactory()
    nutzer = _konto()
    mitglied = fabrik.MembershipFactory(organization=org, user=nutzer)
    abwesenheit = MemberAbsence.objects.create(
        organization=org,
        membership=mitglied,
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 5),
        reason="Krankenhaus",
    )
    # Die Sicherung: Rohwerte, wie sie im Dump stehen
    sicherung = {
        "accounts.User.phone": _roh(User, nutzer.pk, "phone"),
        "work.MemberAbsence.reason": _roh(MemberAbsence, abwesenheit.pk, "reason"),
    }
    kennung = nutzer.personenschluessel
    assert kennung is not None
    # Vorher lesbar
    assert entschluesseln("accounts.User.phone", sicherung["accounts.User.phone"]) == "0251 4711"
    assert entschluesseln("work.MemberAbsence.reason", sicherung["work.MemberAbsence.reason"]) == "Krankenhaus"

    with django_capture_on_commit_callbacks(execute=True):
        nutzer.delete()

    assert not Personenschluessel.objects.filter(pk=kennung).exists()
    assert Vernichtung.objects.get(pk=kennung).anlass == Vernichtung.Anlass.KONTO_GELOESCHT
    assert dienst.vernichtungen_laut_hauptdatenbank() == {kennung: Vernichtung.Anlass.KONTO_GELOESCHT}
    # Die zurückgespielte Sicherung gibt nichts mehr preis – auch nicht mit dem Hauptschlüssel
    dienst.cache_leeren()
    for feld, roh in sicherung.items():
        assert entschluesseln(feld, roh) == ""


def test_fehlender_schluessel_ohne_vernichtung_ueberschreibt_nichts() -> None:
    """Fehlt ein Schlüssel ohne Vernichtung, lädt das Konto trotzdem; das nächste Speichern behält den Geheimtext."""
    nutzer = _konto()
    roh = _roh(User, nutzer.pk, "phone")
    Personenschluessel.objects.filter(pk=nutzer.personenschluessel).delete()
    dienst.cache_leeren()
    wert = entschluesseln("accounts.User.phone", roh)
    assert isinstance(wert, Unlesbar) and wert == ""
    name_roh = _roh(User, nutzer.pk, "first_name")
    geladen = User.objects.get(pk=nutzer.pk)  # kein Fehler beim Laden
    geladen.email_verified = not geladen.email_verified
    geladen.save()
    assert _roh(User, nutzer.pk, "phone") == roh
    assert _roh(User, nutzer.pk, "first_name") == name_roh
    # Einen neuen Wert kann es ohne Schlüssel nicht verschlüsseln: lieber ein Fehler als ein stiller Verlust
    geladen.first_name = "Neu"
    with pytest.raises(ValueError, match="fehlt im Tresor"), transaction.atomic():
        geladen.save()
    assert _roh(User, nutzer.pk, "first_name") == name_roh


def test_veraltetes_objekt_ueberschreibt_die_kennung_nicht() -> None:
    nutzer = fabrik.UserFactory()
    veraltet = User.objects.get(pk=nutzer.pk)
    kennung = feld_personenschluessel_fuer(User.objects.get(pk=nutzer.pk))
    veraltet.first_name = "Alt"
    veraltet.save()  # trägt noch personenschluessel=None
    assert User.objects.get(pk=nutzer.pk).personenschluessel == kennung


def test_vergabe_ueberspringt_getragene_schluessel() -> None:
    """Nach dem Zurückspielen einer älteren Tresor-Sicherung steht ein vergebener Schlüssel wieder im Vorrat."""
    nutzer = _konto()
    kennung = nutzer.personenschluessel
    Personenschluessel.objects.filter(pk=kennung).update(vergeben_am=None, gesichert=True)
    Personenschluessel.objects.exclude(pk=kennung).update(gesichert=False)
    assert dienst.schluessel_vergeben() != kennung
    assert Personenschluessel.objects.get(pk=kennung).vergeben_am is not None


def test_abgleich_nach_wiederherstellung(django_capture_on_commit_callbacks: Any) -> None:
    nutzer = _konto()
    kennung = nutzer.personenschluessel
    assert kennung is not None
    eingepackt = bytes(Personenschluessel.objects.get(pk=kennung).eingepackt)
    with django_capture_on_commit_callbacks(execute=True):
        nutzer.delete()

    # Hauptdatenbank aus einer älteren Sicherung: das Konto ist wieder da
    zurueck = fabrik.UserFactory()
    User.objects.filter(pk=zurueck.pk).update(personenschluessel=kennung)
    # Tresor aus einer älteren Sicherung: der Schlüssel ist wieder da, sein Vernichtungseintrag nicht
    Vernichtung.objects.filter(pk=kennung).delete()
    Personenschluessel.objects.create(id=kennung, eingepackt=eingepackt, vergeben_am=nutzer.date_joined)

    ausgabe = io.StringIO()
    call_command("tresor_abgleich", stdout=ausgabe)
    assert "1 offene Vernichtungen" in ausgabe.getvalue() and "1 Inhaber erneut gelöscht" in ausgabe.getvalue()
    assert Personenschluessel.objects.filter(pk=kennung).exists()  # Trockenlauf ändert nichts
    assert User.objects.filter(pk=zurueck.pk).exists()

    with django_capture_on_commit_callbacks(execute=True):
        call_command("tresor_abgleich", "--apply", stdout=io.StringIO())
    assert not Personenschluessel.objects.filter(pk=kennung).exists()
    # mit dem ursprünglichen Anlass: Kommt die Hauptdatenbank noch einmal älter zurück, wird wieder gelöscht
    assert Vernichtung.objects.get(pk=kennung).anlass == Vernichtung.Anlass.KONTO_GELOESCHT
    assert not User.objects.filter(pk=zurueck.pk).exists()


def test_nur_vernichten_holt_gescheiterte_vernichtung_nach() -> None:
    nutzer = _konto()
    kennung = nutzer.personenschluessel
    nutzer.delete()  # ohne Ausführen der Rückrufe: wie eine nach dem Commit gescheiterte Vernichtung
    assert Personenschluessel.objects.filter(pk=kennung).exists()
    call_command("tresor_abgleich", "--nur-vernichten", "--apply", stdout=io.StringIO())
    assert not Personenschluessel.objects.filter(pk=kennung).exists()


def test_session_person_loeschfrist_vernichtet_schluessel(django_capture_on_commit_callbacks: Any) -> None:
    from apps.session.models import SessionPerson, SessionTenant
    from apps.session.services.privacy_service import _anonymize_person

    mandant = SessionTenant.objects.create(name="Stadt", slug=f"stadt-{uuid.uuid4().hex[:6]}")
    person = SessionPerson.objects.create(
        tenant=mandant, given_name="Erika", family_name="Muster", contact_consent_evidence="Erklärung 2026"
    )
    kennung = person.personenschluessel
    assert kennung is not None
    roh = _roh(SessionPerson, person.pk, "contact_consent_evidence")
    with django_capture_on_commit_callbacks(execute=True):
        _anonymize_person(person)
    assert Vernichtung.objects.get(pk=kennung).anlass == Vernichtung.Anlass.LOESCHFRIST
    assert SessionPerson.objects.get(pk=person.pk).personenschluessel is None
    assert SessionPerson.objects.get(pk=person.pk).family_name == "Muster"  # der Name bleibt
    dienst.cache_leeren()
    assert entschluesseln("session.SessionPerson.contact_consent_evidence", roh) == ""


def test_migration_schluesselt_vom_mandanten_auf_die_person_um() -> None:
    org = fabrik.OrganizationFactory()
    nutzer = _konto(telefon="")
    mitglied = fabrik.MembershipFactory(organization=org, user=nutzer)
    abwesenheit = MemberAbsence.objects.create(
        organization=org, membership=mitglied, start_date=date(2026, 12, 1), end_date=date(2026, 12, 2), reason=""
    )
    # Stand nach Schritt 2 (#1695): mit dem Mandantenschlüssel verschlüsselt
    alt = verschluesseln(org, "work.MemberAbsence.reason", "Urlaub")
    MemberAbsence.objects.filter(pk=abwesenheit.pk).update(reason=alt)

    ausgabe = io.StringIO()
    call_command("inhalte_verschluesseln", "--feld", "work.MemberAbsence.reason", stdout=ausgabe)
    assert "1 mit anderer Schlüsselart" in ausgabe.getvalue()
    roh = _roh(MemberAbsence, abwesenheit.pk, "reason")
    assert roh.startswith(f"{PRAEFIX}{ART_PERSON}:")
    assert MemberAbsence.objects.get(pk=abwesenheit.pk).reason == "Urlaub"


def test_wechsel_des_hauptschluessels_packt_personenschluessel_neu_ein() -> None:
    nutzer = _konto()
    alt = str(settings.ENCRYPTION_MASTER_KEY)
    neu = base64.b64encode(secrets.token_bytes(32)).decode()
    with override_settings(ENCRYPTION_MASTER_KEY=neu, ENCRYPTION_MASTER_KEY_PREVIOUS=alt):
        KeyRotation().run(master_only=True)
    dienst.cache_leeren()
    with override_settings(ENCRYPTION_MASTER_KEY=neu, ENCRYPTION_MASTER_KEY_PREVIOUS=""):
        assert User.objects.get(pk=nutzer.pk).phone == "0251 4711"


def test_sicherheitsprotokoll_nennt_keine_personendaten(django_capture_on_commit_callbacks: Any) -> None:
    nutzer = _konto()
    with django_capture_on_commit_callbacks(execute=True):
        nutzer.delete()
    eintrag = SecurityAuditLog.objects.get(details__aktion=dienst.AKTION_VERNICHTET)
    assert set(eintrag.details) == {"aktion", "schluessel", "anlass"}
    assert "0251 4711" not in str(eintrag.details)


def test_rueckweg_der_tresormigration_nur_ohne_vergebene_schluessel() -> None:
    """Zurück löschte die Tabelle mit allen Personenschlüsseln (Verlust wie beim Löschen jeder Person)."""
    from django.apps import apps as django_apps
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    sperre: Any = MigrationLoader(connection).disk_migrations[("tresor", "0001_tresor")].operations[-1]
    editor: Any = type("Editor", (), {"connection": connection})()
    dienst.vorrat_auffuellen()
    sperre.reverse_code(django_apps, editor)  # nur Vorrat

    dienst.schluessel_vergeben()
    with pytest.raises(RuntimeError, match="1 vergebene Personenschlüssel"):
        sperre.reverse_code(django_apps, editor)
