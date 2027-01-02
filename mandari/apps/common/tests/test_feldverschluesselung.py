# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Transparent verschlüsselte Inhaltsfelder (Issue #1695, Schritt 2).

Geprüft wird über die Wege der Anwendung (Modell, ``values_list``, ``update``) und über den gespeicherten Rohwert:
In der Spalte steht nur Geheimtext mit Kennzeichen, Altbestand im Klartext bleibt lesbar, der Bestand lässt sich
umstellen und wieder zurückstellen, und der Schlüsselwechsel erfasst die neuen Felder.
"""

from __future__ import annotations

import io
from typing import Any, cast

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DataError, IntegrityError, models, transaction
from django.db.models import Value
from django.db.models.functions import Cast
from django.forms import modelform_factory
from django.test import override_settings

from apps.common.encryption import DecryptionError
from apps.common.feldverschluesselung import (
    PRAEFIX,
    KlartextSchreibError,
    blind_index,
    cache_leeren,
    entschluesseln,
    fuer_massenschreiben,
    fuer_update,
    suchwoerter,
    treffer_im_speicher,
    verschluesseln,
)
from apps.common.key_rotation import KeyRotation, Status
from apps.common.tests import factories
from apps.tenants.models import CouncilParty, Role, Topic
from apps.work.organization.models import MemberChangeRequest
from apps.work.tasks.models import Task, TaskActivity

pytestmark = pytest.mark.django_db

fabrik: Any = factories
#: Erste Art eines Änderungsantrags
ANTRAGSART: Any = cast(Any, MemberChangeRequest._meta.get_field("request_type")).choices[0][0]


def _roh(model: type[models.Model], pk: Any, feld: str) -> Any:
    """Gespeicherter Wert ohne Entschlüsselung."""
    return (
        model._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


def _klartext_setzen(model: type[models.Model], pk: Any, feld: str, wert: Any) -> None:
    """Altbestand wie vor der Umstellung: Klartext direkt in die Spalte."""
    ausgabe: models.Field[Any, Any] = models.JSONField() if isinstance(wert, (dict, list)) else models.TextField()
    model._base_manager.filter(pk=pk).update(**{feld: Value(wert, output_field=ausgabe)})


@pytest.fixture
def org() -> Any:
    return fabrik.OrganizationFactory()


@pytest.fixture
def aufgabe(org: Any) -> Task:
    return Task.objects.create(organization=org, title="Haushalt", description="Geheime Beschreibung")


def test_gespeichert_wird_nur_geheimtext(aufgabe: Task) -> None:
    roh = _roh(Task, aufgabe.pk, "description")
    assert roh.startswith(PRAEFIX)
    assert "Geheime" not in roh
    assert aufgabe.description == "Geheime Beschreibung"  # das Attribut bleibt Klartext


def test_lesen_ueber_modell_values_und_only(aufgabe: Task) -> None:
    assert Task.objects.get(pk=aufgabe.pk).description == "Geheime Beschreibung"
    assert Task.objects.filter(pk=aufgabe.pk).values_list("description", flat=True).get() == "Geheime Beschreibung"
    assert Task.objects.only("description").get(pk=aufgabe.pk).description == "Geheime Beschreibung"


def test_altbestand_im_klartext_bleibt_lesbar(aufgabe: Task) -> None:
    _klartext_setzen(Task, aufgabe.pk, "description", "Alter Klartext")
    assert Task.objects.get(pk=aufgabe.pk).description == "Alter Klartext"


def test_leere_werte_bleiben_leer(org: Any) -> None:
    aufgabe = Task.objects.create(organization=org, title="Leer", description="")
    assert _roh(Task, aufgabe.pk, "description") == ""
    assert Task.objects.get(pk=aufgabe.pk).description == ""


def test_update_mit_klartext_wird_abgewiesen(aufgabe: Task) -> None:
    with pytest.raises(KlartextSchreibError), transaction.atomic():
        Task.objects.filter(pk=aufgabe.pk).update(description="Klartext am Modell vorbei")
    Task.objects.filter(pk=aufgabe.pk).update(description="")  # Leeren bleibt möglich
    assert Task.objects.get(pk=aufgabe.pk).description == ""


def test_einzeilige_felder_behalten_die_laenge_der_frueheren_spalte(aufgabe: Task) -> None:
    """Wie zuvor ``varchar(200)``: Der Rückweg kürzte sonst still, was beim Speichern länger war."""
    aufgabe.title = "x" * 201
    with pytest.raises(DataError, match="201 Zeichen"), transaction.atomic():
        aufgabe.save()
    with pytest.raises(DataError), transaction.atomic():
        Task.objects.filter(pk=aufgabe.pk).update(**fuer_update(aufgabe, {"title": "y" * 201}))
    with override_settings(FELDVERSCHLUESSELUNG=False), pytest.raises(DataError), transaction.atomic():
        aufgabe.save()  # auch ohne Verschlüsselung (Rückweg): die Spalte ist bis zum Zurückmigrieren ``text``
    aufgabe.title = "x" * 200
    aufgabe.description = "z" * 2001  # früher ``TextField``: ``max_length`` gilt nur im Formular
    aufgabe.save()
    assert Task.objects.get(pk=aufgabe.pk).title == "x" * 200


def test_eindeutig_je_organisation_nach_dem_entschluesseln(org: Any) -> None:
    """Ersatz für ``unique_together`` auf verschlüsselten Namen: in ``save()`` und in Formularen."""
    rolle = Role.objects.create(organization=org, name="Eigene Rolle")
    with pytest.raises(IntegrityError), transaction.atomic():
        Role.objects.create(organization=org, name="Eigene Rolle")
    rolle.description = "Neu"
    rolle.save()  # die eigene Zeile zählt nicht
    rolle.save(update_fields=["description"])
    Role.objects.create(organization=fabrik.OrganizationFactory(), name="Eigene Rolle")  # andere Organisation

    formular = modelform_factory(Role, fields=["organization", "name"])
    doppelt = formular(data={"organization": org.pk, "name": "Eigene Rolle"})
    assert not doppelt.is_valid()
    assert "name" in doppelt.errors
    assert formular(data={"organization": org.pk, "name": "Andere Rolle"}).is_valid()

    with pytest.raises(IntegrityError), transaction.atomic():
        CouncilParty.objects.create(organization=org, name="A", short_name="X")
        CouncilParty.objects.create(organization=org, name="B", short_name="X")
    Topic.objects.create(organization=org, name="Haushalt")
    with pytest.raises(IntegrityError), transaction.atomic():
        Topic.objects.create(organization=org, name="Haushalt")


def test_bulk_update_nach_fuer_massenschreiben(aufgabe: Task) -> None:
    aufgabe.description = "Neu im Stapel"
    with pytest.raises(KlartextSchreibError), transaction.atomic():
        Task.objects.bulk_update([aufgabe], ["description"])
    fuer_massenschreiben([aufgabe], ["description"])
    Task.objects.bulk_update([aufgabe], ["description"])
    assert Task.objects.get(pk=aufgabe.pk).description == "Neu im Stapel"


def test_geheimtext_ist_an_feld_und_mandant_gebunden(org: Any, aufgabe: Task) -> None:
    kommentar = TaskActivity.objects.create(task=aufgabe, activity_type="comment", content="Kommentar")
    roh = _roh(Task, aufgabe.pk, "description")
    # In ein anderes Feld kopiert: nicht lesbar
    TaskActivity.objects.filter(pk=kommentar.pk).update(content=roh)
    with pytest.raises(DecryptionError):
        TaskActivity.objects.get(pk=kommentar.pk)
    # Zu einem anderen Mandanten umgeschrieben: nicht lesbar
    andere = fabrik.OrganizationFactory()
    fremd = verschluesseln(andere, "work.Task.description", "x")
    gefaelscht = roh.replace(roh.split(":")[3], fremd.split(":")[3])
    with pytest.raises(DecryptionError):
        entschluesseln("work.Task.description", gefaelscht)


def test_benutzertext_mit_kennzeichen_wird_verschluesselt(org: Any) -> None:
    """Wer ``enc:v1:…`` eintippt, bekommt seinen Text zurück und kann niemandem eine Seite zerstören."""
    aufgabe = Task.objects.create(organization=org, title="t", description=f"{PRAEFIX}o:abc:xyz")
    assert Task.objects.get(pk=aufgabe.pk).description == f"{PRAEFIX}o:abc:xyz"


def test_schalter_aus_schreibt_klartext(org: Any) -> None:
    with override_settings(FELDVERSCHLUESSELUNG=False):
        aufgabe = Task.objects.create(organization=org, title="t", description="Rückweg")
        assert _roh(Task, aufgabe.pk, "description") == "Rückweg"
        Task.objects.filter(pk=aufgabe.pk).update(description="auch update")
    assert Task.objects.get(pk=aufgabe.pk).description == "auch update"


def test_json_feld(org: Any) -> None:
    person = fabrik.MembershipFactory(organization=org)
    antrag = MemberChangeRequest.objects.create(
        organization=org,
        requester=person,
        request_type=ANTRAGSART,
        request_data={"telefon": "0251 123", "liste": [1, 2]},
        reason="Umzug",
    )
    roh = _roh(MemberChangeRequest, antrag.pk, "request_data")
    assert PRAEFIX in roh and "0251" not in roh
    geladen = MemberChangeRequest.objects.get(pk=antrag.pk)
    assert geladen.request_data == {"telefon": "0251 123", "liste": [1, 2]}
    assert geladen.reason == "Umzug"


def test_treffer_im_speicher(org: Any, aufgabe: Task) -> None:
    Task.objects.create(organization=org, title="Andere", description="nichts")
    assert treffer_im_speicher(Task.objects.filter(organization=org), "GEHEIME", "description") == [aufgabe.pk]


def test_suchwoerter_wie_die_admin_suche() -> None:
    assert suchwoerter("  Frieda   Bürgerverein ") == ["frieda", "bürgerverein"]
    assert suchwoerter('"Frieda Bürger" Münster') == ["frieda bürger", "münster"]
    assert suchwoerter("   ") == []


def test_treffer_im_speicher_je_wort_ueber_alle_felder(org: Any, aufgabe: Task) -> None:
    andere = Task.objects.create(organization=org, title="Radweg", description="Anfrage Bürgerverein")
    alle = Task.objects.filter(organization=org)

    assert treffer_im_speicher(alle, "radweg bürgerverein", "title", "description", je_wort=True) == [andere.pk]
    assert treffer_im_speicher(alle, "radweg bürgerverein", "title", "description") == []
    assert treffer_im_speicher(alle, "radweg kegelclub", "title", "description", je_wort=True) == []


def test_blind_index(org: Any) -> None:
    andere = fabrik.OrganizationFactory()
    wert = blind_index(org, "anna@example.org", zweck="email")
    assert wert == blind_index(org, "anna@example.org", zweck="email")
    assert wert != blind_index(org, "anna@example.org", zweck="name")
    assert wert != blind_index(andere, "anna@example.org", zweck="email")
    assert "anna" not in wert


# --- Datenmigration -------------------------------------------------------------------------------------------


def _befehl(*args: str) -> str:
    ausgabe = io.StringIO()
    call_command("inhalte_verschluesseln", *args, stdout=ausgabe)
    return ausgabe.getvalue()


def test_migration_trockenlauf_zaehlt_und_aendert_nichts(aufgabe: Task) -> None:
    _klartext_setzen(Task, aufgabe.pk, "description", "Alter Klartext")
    ausgabe = _befehl("--dry-run", "--feld", "work.Task.description")
    assert "1 Klartext" in ausgabe and "0 geändert" in ausgabe
    assert _roh(Task, aufgabe.pk, "description") == "Alter Klartext"


def test_migration_hin_und_zurueck(org: Any, aufgabe: Task) -> None:
    _klartext_setzen(Task, aufgabe.pk, "description", "Alter Klartext")
    person = fabrik.MembershipFactory(organization=org)
    antrag = MemberChangeRequest.objects.create(
        organization=org,
        requester=person,
        request_type=ANTRAGSART,
        reason="r",
    )
    _klartext_setzen(MemberChangeRequest, antrag.pk, "request_data", {"alt": True})

    ausgabe = _befehl("--feld", "work.Task.description", "--feld", "work.MemberChangeRequest.request_data")
    assert "2 geändert" in ausgabe
    assert _roh(Task, aufgabe.pk, "description").startswith(PRAEFIX)
    assert PRAEFIX in _roh(MemberChangeRequest, antrag.pk, "request_data")
    assert Task.objects.get(pk=aufgabe.pk).description == "Alter Klartext"
    assert MemberChangeRequest.objects.get(pk=antrag.pk).request_data == {"alt": True}
    # Wiederholen ändert nichts
    assert "0 geändert" in _befehl("--feld", "work.Task.description")

    # Rückweg nur mit ausgeschaltetem Schreiben
    with pytest.raises(CommandError):
        _befehl("--rueckwaerts", "--feld", "work.Task.description")
    with override_settings(FELDVERSCHLUESSELUNG=False):
        _befehl("--rueckwaerts", "--feld", "work.Task.description", "--feld", "work.MemberChangeRequest.request_data")
    assert _roh(Task, aufgabe.pk, "description") == "Alter Klartext"
    assert MemberChangeRequest.objects.get(pk=antrag.pk).request_data == {"alt": True}
    assert PRAEFIX not in _roh(MemberChangeRequest, antrag.pk, "request_data")


def test_migration_meldet_unlesbares(aufgabe: Task) -> None:
    _klartext_setzen(Task, aufgabe.pk, "description", f"{PRAEFIX}kaputt")
    with pytest.raises(CommandError):
        _befehl("--dry-run", "--feld", "work.Task.description")


def test_unbekanntes_feld(aufgabe: Task) -> None:
    with pytest.raises(CommandError):
        _befehl("--feld", "work.Task.status")  # nicht verschlüsselt


# --- Schlüsselwechsel -------------------------------------------------------------------------------------------


def test_schluesselwechsel_erfasst_die_felder(org: Any, aufgabe: Task) -> None:
    vorher = _roh(Task, aufgabe.pk, "description")
    alt = Task.objects.create(organization=org, title="alt", description="")
    _klartext_setzen(Task, alt.pk, "description", "Klartext bleibt Klartext")

    scan = KeyRotation().scan()
    bericht = next(r for r in scan.fields if r.entry.label == "work.Task.description")
    assert bericht.counts[Status.CURRENT] == 1 and bericht.counts[Status.PLAINTEXT] == 1

    KeyRotation().run()
    cache_leeren()
    nachher = _roh(Task, aufgabe.pk, "description")
    assert nachher != vorher and nachher.startswith(PRAEFIX)
    assert Task.objects.get(pk=aufgabe.pk).description == "Geheime Beschreibung"
    assert _roh(Task, alt.pk, "description") == "Klartext bleibt Klartext"

    KeyRotation().run(finalize=True)
    cache_leeren()
    assert Task.objects.get(pk=aufgabe.pk).description == "Geheime Beschreibung"
    org.refresh_from_db()
    assert not org.encryption_key_previous


def test_pruefprotokoll_nennt_keinen_klartext(aufgabe: Task) -> None:
    """Der Änderungs-Diff des Prüfprotokolls hält bei verschlüsselten Feldern nur fest, dass sie sich änderten."""
    from apps.common.audit_core import MASKED, build_changes

    vorher = Task.objects.get(pk=aufgabe.pk)
    aufgabe.description = "Neue geheime Beschreibung"
    aufgabe.title = "Neuer Titel"
    aufgabe.status = "done"
    aenderungen = build_changes(vorher, aufgabe)
    assert aenderungen["description"] == {"alt": MASKED, "neu": MASKED}
    assert aenderungen["title"] == {"alt": MASKED, "neu": MASKED}
    assert aenderungen["status"]["neu"] == "done"  # Klartextfelder bleiben lesbar


def test_filtern_prueft_verschluesselte_bedingungen_nach_dem_laden(org: Any, aufgabe: Task) -> None:
    from apps.common.feldverschluesselung import filtern, pks_wo

    Task.objects.create(organization=org, title="Andere", description="nichts")
    assert list(filtern(Task.objects, description="Geheime Beschreibung")) == [aufgabe]
    assert list(filtern(Task.objects.filter(organization=org), description__icontains="geheime")) == [aufgabe]
    assert not filtern(Task.objects, description__startswith="nichts", title="Haushalt").exists()
    assert pks_wo(Task.objects.all(), "description", lambda w: w.endswith("Beschreibung")) == [aufgabe.pk]


def test_in_transaktionen_einmal_geladen(org: Any, django_assert_max_num_queries: Any) -> None:
    """Innerhalb einer Transaktion wird der Mandantenschlüssel einmal gelesen, nicht je Wert."""
    for nummer in range(10):
        Task.objects.create(organization=org, title=f"t{nummer}", description=f"Beschreibung {nummer}")
    cache_leeren()
    with transaction.atomic(), django_assert_max_num_queries(2):
        assert len([t.description for t in Task.objects.filter(organization=org)]) == 10


def test_zurueckgerollter_schluessel_wird_nicht_weiterverwendet() -> None:
    """Entsteht ein Mandantenschlüssel in einem Sicherungspunkt, der zurückrollt, liest der Rest neu."""
    # Organisation aus der Zeit vor dem Schlüssel beim Anlegen: eigene Felder noch Klartext, kein Schlüssel (#1695)
    with override_settings(FELDVERSCHLUESSELUNG=False):
        neue = fabrik.OrganizationFactory()
    type(neue).objects.filter(pk=neue.pk).update(encryption_key=None)
    neue.refresh_from_db()
    cache_leeren()
    with transaction.atomic():
        try:
            with transaction.atomic():
                Task.objects.create(organization=neue, title="x", description="im Sicherungspunkt")
                raise RuntimeError("zurück")
        except RuntimeError:
            pass
        neue.refresh_from_db()
        assert not neue.encryption_key
        aufgabe = Task.objects.create(organization=neue, title="y", description="danach")
    assert Task.objects.get(pk=aufgabe.pk).description == "danach"
