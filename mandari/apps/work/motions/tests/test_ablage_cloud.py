# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente wie in einem Cloud-Speicher (Issue #1820).

- Ordner: Ein geöffneter Ordner zeigt seine Unterordner und seine eigenen Dokumente; Suche, Filter und
  ``?unterordner=1`` erfassen den ganzen Teilbaum.
- Menü je Zeile: Teilen, Verschieben und Papierkorb nur, wo die Rolle es erlaubt.
- Mehrfachaktionen: Auswahl in den Papierkorb, im Papierkorb wiederherstellen oder endgültig löschen – je Dokument der
  bestehende Befehl, abgelehnte Dokumente werden gezählt und bleiben unverändert.
- Dialog „Teilen“ für Dokument und Ordner: Personen und Gäste hinzufügen (auch an organisationsweiten Dokumenten),
  Stufe ändern, entziehen, unbekannte Adressen als Gast einladen; nichtöffentliche Ordner bleiben außen vor.
- Ordner verschieben und löschen führen mit ``next`` auf die Seite zurück, von der die Aktion kam.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.tenants.models import Membership
from apps.work.motions.models import DocumentFolder, FolderGuestShare, Motion, MotionShare
from apps.work.motions.views import ablage as ablage_views

pytestmark = pytest.mark.django_db

AUTORIN = [
    "dashboard.view",
    "motions.view",
    "motions.create",
    "motions.edit",
    "motions.share",
    "guests.invite",
    "guests.manage",
]
#: Verwaltet fremde Dokumente (alle bearbeiten), teilt und lädt Gäste ein
VERWALTERIN = [
    "dashboard.view",
    "motions.view",
    "motions.edit",
    "motions.edit_all",
    "motions.share",
    "guests.invite",
]
XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


@pytest.fixture
def org(org: Any) -> Any:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    return org


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, AUTORIN, email="autorin@example.org")


@pytest.fixture
def kollege(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view", "motions.view", "motions.edit"], email="kollege@example.org")


@pytest.fixture
def leserin(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view", "motions.view"], email="leserin@example.org")


@pytest.fixture
def gast(org: Any) -> Any:
    konto = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
    return MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]


@pytest.fixture
def ordner(org: Any, autorin: Any) -> DocumentFolder:
    return DocumentFolder.objects.create(organization=org, name="Haushalt", created_by=autorin)


@pytest.fixture
def unterordner(org: Any, autorin: Any, ordner: DocumentFolder) -> DocumentFolder:
    return DocumentFolder.objects.create(organization=org, name="Anträge 2027", parent=ordner, created_by=autorin)


def _dokument(org: Any, autorin: Any, titel: str, **felder: Any) -> Motion:
    """Organisationsweit und in interner Prüfung (Entwürfe anderer sieht nur, wer „Entwürfe sehen“ darf)."""
    felder.setdefault("visibility", "organization")
    felder.setdefault("status", "internal_review")
    return Motion.objects.create(organization=org, author=autorin, title=titel, **felder)


def _url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


# ---------------------------------------------------------------------------
# Ordner wie in einem Cloud-Speicher
# ---------------------------------------------------------------------------


def test_ordner_zeigt_unterordner_und_eigene_dokumente(
    org: Any, autorin: Any, ordner: DocumentFolder, unterordner: DocumentFolder, client_for: Any
) -> None:
    _dokument(org, autorin, "Haushaltsrede", folder=ordner)
    _dokument(org, autorin, "Antrag Kita", folder=unterordner)
    client = client_for(autorin.user)

    seite = client.get(_url("documents", org), {"ordner": ordner.id}).content.decode()
    assert "Haushaltsrede" in seite
    assert "Antrag Kita" not in seite
    assert 'data-testid="unterordner"' in seite and "Anträge 2027" in seite
    assert 'data-testid="mit-unterordnern"' in seite

    mit = client.get(_url("documents", org), {"ordner": ordner.id, "unterordner": "1"}).content.decode()
    assert "Haushaltsrede" in mit and "Antrag Kita" in mit
    # Mit Unterordnern stehen die Unterordner nicht zusätzlich oben
    assert 'data-testid="unterordner"' not in mit

    suche = client.get(_url("documents", org), {"ordner": ordner.id, "q": "Kita"}).content.decode()
    assert "Antrag Kita" in suche

    # „Alle Dokumente“ bleibt die Gesamtliste
    alle = client.get(_url("documents", org)).content.decode()
    assert "Haushaltsrede" in alle and "Antrag Kita" in alle

    # Die bisherige Vorlage kennt weder Unterordner noch den Schalter: Sie zeigt weiter den ganzen Teilbaum
    bisher = client.get(_url("documents", org), {"ordner": ordner.id, "ansicht": "bisher"}).content.decode()
    assert "Haushaltsrede" in bisher and "Antrag Kita" in bisher


def test_aenderungsantraege_bleiben_in_ihrem_ordner(
    org: Any, autorin: Any, ordner: DocumentFolder, unterordner: DocumentFolder, client_for: Any
) -> None:
    hauptantrag = _dokument(org, autorin, "Haushaltsrede", folder=ordner)
    _dokument(org, autorin, "Änderung zur Rede", folder=unterordner, parent_motion=hauptantrag)
    client = client_for(autorin.user)
    direkt = client.get(_url("documents", org), {"ordner": ordner.id}).content.decode()
    assert "Haushaltsrede" in direkt and "Änderung zur Rede" not in direkt
    mit = client.get(_url("documents", org), {"ordner": ordner.id, "unterordner": "1"}).content.decode()
    assert "Änderung zur Rede" in mit
    # Auch mit Unterordnern nur der Teilbaum: Ein Änderungsantrag in einem anderen Ordner bleibt draußen, einer ohne
    # eigenen Ordner steht bei seinem Hauptantrag
    anderswo = DocumentFolder.objects.create(organization=org, name="Archiv", created_by=autorin)
    _dokument(org, autorin, "Änderung im Archiv", folder=anderswo, parent_motion=hauptantrag)
    _dokument(org, autorin, "Änderung ohne Ordner", parent_motion=hauptantrag)
    for parameter in ({}, {"unterordner": "1"}):
        seite = client.get(_url("documents", org), {"ordner": ordner.id, **parameter}).content.decode()
        assert "Änderung im Archiv" not in seite and "Änderung ohne Ordner" in seite
    # Die bisherige Ansicht zeigt wie vorher alle sichtbaren Änderungsanträge des Hauptantrags
    bisher = client.get(_url("documents", org), {"ordner": ordner.id, "ansicht": "bisher"}).content.decode()
    assert all(titel in bisher for titel in ("Änderung zur Rede", "Änderung im Archiv", "Änderung ohne Ordner"))


def test_leerer_ordner_mit_unterordnern_nennt_den_grund(
    org: Any, autorin: Any, ordner: DocumentFolder, unterordner: DocumentFolder, client_for: Any
) -> None:
    _dokument(org, autorin, "Antrag Kita", folder=unterordner)
    seite = client_for(autorin.user).get(_url("documents", org), {"ordner": ordner.id}).content.decode()
    assert "In diesem Ordner liegen keine Dokumente direkt." in seite


def test_menue_je_zeile_nach_rechten(
    org: Any, autorin: Any, leserin: Any, ordner: DocumentFolder, client_for: Any
) -> None:
    _dokument(org, autorin, "Haushaltsrede", folder=ordner)
    eigene = client_for(autorin.user).get(_url("documents", org)).content.decode()
    for punkt in ("menue-teilen", "menue-verschieben", "menue-papierkorb", "alle-auswaehlen", "auswahl-papierkorb"):
        assert f'data-testid="{punkt}"' in eigene, punkt
    assert 'data-dokument="' in eigene and 'draggable="true"' in eigene
    config = json.loads(eigene.split('id="document-manager-config" type="application/json">')[1].split("</script>")[0])
    assert [eintrag["name"] for eintrag in config["folders"]] == ["Haushalt"]
    assert len(config["documents"]) == 1

    lesen = client_for(leserin.user).get(_url("documents", org)).content.decode()
    assert 'data-testid="dokument-menue"' in lesen
    for punkt in ("menue-teilen", "menue-verschieben", "menue-papierkorb"):
        assert f'data-testid="{punkt}"' not in lesen, punkt
    assert 'data-dokument="' not in lesen
    # Ordner fremder Personen verwaltet die Leserin nicht: kein Ordnermenü
    assert 'data-testid="ordner-menue"' not in lesen


# ---------------------------------------------------------------------------
# Mehrfachaktionen
# ---------------------------------------------------------------------------


def test_auswahl_in_den_papierkorb_zaehlt_abgelehnte(org: Any, autorin: Any, kollege: Any, client_for: Any) -> None:
    eigenes = _dokument(org, kollege, "Eigener Entwurf")
    fremdes = _dokument(org, autorin, "Antrag der Autorin")
    antwort = client_for(kollege.user).post(
        _url("document_trash_selected", org), {"motion_ids": [str(eigenes.id), str(fremdes.id)]}, **XHR
    )
    assert antwort.status_code == 200
    daten = antwort.json()
    assert (daten["done"], daten["denied"]) == (1, 1)
    assert "1 Dokument in den Papierkorb gelegt" in daten["message"]
    eigenes.refresh_from_db()
    fremdes.refresh_from_db()
    assert eigenes.deleted_at is not None
    assert fremdes.deleted_at is None

    # Ohne Fetch: zurück zur Liste
    weiter = client_for(kollege.user).post(_url("document_trash_selected", org), {"motion_ids": [str(fremdes.id)]})
    assert weiter.status_code == 302 and weiter["Location"] == _url("documents", org)


def test_papierkorb_auswahl_wiederherstellen_und_loeschen(org: Any, autorin: Any, client_for: Any) -> None:
    client = client_for(autorin.user)
    erstes = _dokument(org, autorin, "Erster Entwurf")
    zweites = _dokument(org, autorin, "Zweiter Entwurf")
    for dokument in (erstes, zweites):
        dokument.status = "deleted"
        dokument.deleted_at = timezone.now()
        dokument.save(update_fields=["status", "deleted_at"])

    seite = client.get(_url("document_trash", org)).content.decode()
    assert 'data-testid="papierkorb-formular"' in seite and 'name="motion_ids"' in seite

    antwort = client.post(_url("document_trash_selection", org), {"aktion": "restore", "motion_ids": [str(erstes.id)]})
    assert antwort.status_code == 302 and antwort["Location"] == _url("document_trash", org)
    erstes.refresh_from_db()
    assert erstes.deleted_at is None

    client.post(_url("document_trash_selection", org), {"aktion": "purge", "motion_ids": [str(zweites.id)]})
    assert not Motion.objects.filter(pk=zweites.pk).exists()

    unbekannt = client.post(_url("document_trash_selection", org), {"aktion": "leeren"})
    assert unbekannt.status_code == 400


def test_auswahl_ueber_der_grenze_wird_gemeldet(org: Any, autorin: Any, client_for: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(ablage_views, "AUSWAHL_GRENZE", 2)
    dokumente = [_dokument(org, autorin, f"Entwurf {nummer}") for nummer in range(3)]
    antwort = client_for(autorin.user).post(
        _url("document_trash_selected", org), {"motion_ids": [str(d.id) for d in dokumente]}, **XHR
    )
    daten = antwort.json()
    assert (daten["done"], daten["skipped"]) == (2, 1)
    assert "1 Dokument nicht bearbeitet: höchstens 2 auf einmal." in daten["message"]
    assert Motion.objects.filter(pk__in=[d.pk for d in dokumente], deleted_at__isnull=True).count() == 1


# ---------------------------------------------------------------------------
# Dialog „Teilen“ eines Dokuments
# ---------------------------------------------------------------------------


def test_dialog_teilen_rechte(org: Any, autorin: Any, leserin: Any, make_member: Any, client_for: Any) -> None:
    dokument = _dokument(org, autorin, "Haushaltsrede")
    privat = _dokument(org, autorin, "Notizen", visibility="private")
    seite = client_for(autorin.user).get(_url("document_share_dialog", org, motion_id=dokument.id))
    assert seite.status_code == 200
    assert 'data-testid="teilen-dokument"' in seite.content.decode()
    # Ohne „Dokumente teilen“ 403; fremde private Dokumente gibt es nicht, fremde teilt nur, wer sie verwaltet
    assert client_for(leserin.user).get(_url("document_share_dialog", org, motion_id=dokument.id)).status_code == 403
    teilerin = make_member(org, ["dashboard.view", "motions.view", "motions.edit", "motions.share"])
    teilerin_client = client_for(teilerin.user)
    assert teilerin_client.get(_url("document_share_dialog", org, motion_id=privat.id)).status_code == 404
    assert teilerin_client.get(_url("document_share_dialog", org, motion_id=dokument.id)).status_code == 403


def test_gast_an_organisationsweitem_dokument(org: Any, autorin: Any, gast: Any, client_for: Any) -> None:
    dokument = _dokument(org, autorin, "Haushaltsrede")
    antwort = client_for(autorin.user).post(
        _url("document_share_dialog", org, motion_id=dokument.id),
        {"aktion": "person", "email": "gast@example.org", "level": "comment", "allow_download": "0"},
    )
    assert antwort.status_code == 200
    assert json.loads(antwort["HX-Trigger"]) == {"freigabe-geaendert": True}
    assert 'data-testid="teilen-meldung"' in antwort.content.decode()
    freigabe = MotionShare.objects.get(motion=dokument, user=gast.user)
    assert (freigabe.level, freigabe.allow_download) == ("comment", False)
    dokument.refresh_from_db()
    assert dokument.visibility == "organization"

    # Stufe ändern und entziehen
    dialog = _url("document_share_dialog", org, motion_id=dokument.id)
    client_for(autorin.user).post(dialog, {"aktion": "stufe", "share": str(freigabe.id), "level": "edit"})
    freigabe.refresh_from_db()
    assert freigabe.level == "edit"
    client_for(autorin.user).post(dialog, {"aktion": "entziehen", "share": str(freigabe.id)})
    assert not MotionShare.objects.filter(pk=freigabe.pk).exists()


def test_privates_dokument_wird_fuer_die_person_geteilt(org: Any, autorin: Any, kollege: Any, client_for: Any) -> None:
    dokument = _dokument(org, autorin, "Notizen", visibility="private")
    client_for(autorin.user).post(
        _url("document_share_dialog", org, motion_id=dokument.id),
        {"aktion": "person", "email": "kollege@example.org", "level": "view"},
    )
    dokument.refresh_from_db()
    assert dokument.visibility == "shared"
    assert MotionShare.objects.filter(motion=dokument, user=kollege.user).exists()


def test_unbekannte_adresse_als_gast_einladen(org: Any, autorin: Any, client_for: Any, mailoutbox: Any) -> None:
    dokument = _dokument(org, autorin, "Haushaltsrede")
    dialog = _url("document_share_dialog", org, motion_id=dokument.id)
    angebot = client_for(autorin.user).post(dialog, {"aktion": "person", "email": "neu@example.org", "level": "view"})
    inhalt = angebot.content.decode()
    assert 'data-testid="teilen-einladen"' in inhalt
    assert "HX-Trigger" not in angebot
    assert not User.objects.mit_email("neu@example.org").exists()

    eingeladen = client_for(autorin.user).post(
        dialog, {"aktion": "einladen", "email": "neu@example.org", "level": "comment", "allow_download": "1"}
    )
    assert 'data-testid="teilen-meldung"' in eingeladen.content.decode()
    neu = Membership.objects.get(organization=org, user=User.objects.mit_email("neu@example.org").get())
    assert neu.is_guest
    assert MotionShare.objects.filter(motion=dokument, user=neu.user, level="comment").exists()


def test_geteiltes_dokument_anderer_einladen_und_selbst_entziehen(
    org: Any, autorin: Any, make_member: Any, client_for: Any, mailoutbox: Any
) -> None:
    verwalterin = make_member(org, VERWALTERIN, email="verwalterin@example.org")
    dokument = _dokument(org, autorin, "Koalitionspapier", visibility="shared")
    eigene = MotionShare.objects.create(
        motion=dokument, scope="user", user=verwalterin.user, level="view", created_by=autorin.user
    )
    dialog = _url("document_share_dialog", org, motion_id=dokument.id)
    client = client_for(verwalterin.user)
    assert client.get(dialog).status_code == 200

    # Die Einladung gibt nur eigene und organisationsweite Dokumente frei; der Dialog gibt dieses danach frei
    eingeladen = client.post(
        dialog, {"aktion": "einladen", "email": "neu@example.org", "level": "view", "allow_download": "1"}
    )
    assert 'data-testid="teilen-meldung"' in eingeladen.content.decode()
    neu = User.objects.mit_email("neu@example.org").get()
    assert MotionShare.objects.filter(motion=dokument, user=neu).exists()

    # Die eigene Freigabe entziehen: Erfolg, ohne das Dokument noch einmal zu zeigen
    weg = client.post(dialog, {"aktion": "entziehen", "share": str(eigene.id)})
    assert weg.status_code == 200
    inhalt = weg.content.decode()
    assert 'data-testid="teilen-ohne-zugriff"' in inhalt and "Koalitionspapier" not in inhalt
    assert json.loads(weg["HX-Trigger"]) == {"freigabe-geaendert": True}
    assert not MotionShare.objects.filter(pk=eigene.pk).exists()


def test_inzwischen_privat_ist_ein_konflikt(
    org: Any, autorin: Any, kollege: Any, client_for: Any, monkeypatch: Any
) -> None:
    dokument = _dokument(org, autorin, "Notizen", visibility="private")
    # Der Dialog las das Dokument noch als „Bestimmte Personen“, bevor es privat wurde
    veraltet = Motion.objects.get(pk=dokument.pk)
    veraltet.visibility = "shared"
    monkeypatch.setattr(ablage_views.DocumentShareDialogView, "ziel", lambda self: veraltet)
    antwort = client_for(autorin.user).post(
        _url("document_share_dialog", org, motion_id=dokument.id),
        {"aktion": "person", "email": "kollege@example.org", "level": "view"},
    )
    inhalt = antwort.content.decode()
    assert 'data-testid="teilen-fehler"' in inhalt and "inzwischen privat" in inhalt
    assert not MotionShare.objects.filter(motion=dokument, user=kollege.user).exists()


def test_privates_dokument_teilen_nennt_ordnerfreigaben(
    org: Any, autorin: Any, kollege: Any, gast: Any, ordner: DocumentFolder, client_for: Any
) -> None:
    dokument = _dokument(org, autorin, "Notizen", folder=ordner, visibility="private")
    FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="view", created_by=autorin.user)
    dialog = _url("document_share_dialog", org, motion_id=dokument.id)
    client = client_for(autorin.user)
    gast_name = gast.user.get_display_name()
    # Der Hinweis zu „Bestimmte Personen“ nennt, wer das Dokument dann über den Ordner sieht
    assert f"und über Ordner-Freigaben: {gast_name} (Gast)" in client.get(dialog).content.decode()

    # Eine Person hinzufügen stellt das Dokument nicht still auf „geteilt“, sondern fragt nach
    gefragt = client.post(
        dialog, {"aktion": "person", "email": "kollege@example.org", "level": "comment", "allow_download": "0"}
    ).content.decode()
    assert 'data-testid="teilen-bestaetigen"' in gefragt and f"{gast_name} (Gast)" in gefragt
    assert '<input type="hidden" name="ordner_bestaetigt" value="1">' in gefragt
    assert '<input type="hidden" name="allow_download" value="0">' in gefragt
    dokument.refresh_from_db()
    assert dokument.visibility == "private"
    assert not MotionShare.objects.filter(motion=dokument).exists()

    bestaetigt = client.post(
        dialog,
        {"aktion": "person", "email": "kollege@example.org", "level": "comment", "ordner_bestaetigt": "1"},
    )
    assert 'data-testid="teilen-meldung"' in bestaetigt.content.decode()
    dokument.refresh_from_db()
    assert dokument.visibility == "shared"
    assert MotionShare.objects.get(motion=dokument, user=kollege.user).level == "comment"


def test_erneut_eintragen_behaelt_abgeschaltetes_herunterladen(
    org: Any, autorin: Any, gast: Any, client_for: Any
) -> None:
    dokument = _dokument(org, autorin, "Haushaltsrede")
    freigabe = MotionShare.objects.create(
        motion=dokument, scope="user", user=gast.user, level="view", allow_download=False, created_by=autorin.user
    )
    dialog = _url("document_share_dialog", org, motion_id=dokument.id)
    client = client_for(autorin.user)
    # Das Feld geht nur mit, wenn jemand den Schalter bedient hat
    seite = client.get(dialog).content.decode()
    assert '<input type="hidden" name="allow_download" value="1" disabled :disabled="!geaendert"' in seite
    client.post(dialog, {"aktion": "person", "email": "gast@example.org", "level": "edit"})
    freigabe.refresh_from_db()
    assert (freigabe.level, freigabe.allow_download) == ("edit", False)


def test_ordnerfreigabe_ohne_wirkung_erscheint_nicht(
    org: Any, autorin: Any, gast: Any, ordner: DocumentFolder, make_member: Any, client_for: Any
) -> None:
    dokument = _dokument(org, autorin, "Haushaltsrede", folder=ordner)
    # Wer Dokumente selbst nicht lesen darf, gibt über den Ordner nichts frei
    ohne_lesen = make_member(org, ["dashboard.view"])
    FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="edit", created_by=ohne_lesen.user)
    seite = client_for(autorin.user).get(_url("document_share_dialog", org, motion_id=dokument.id)).content.decode()
    assert "über Ordner" not in seite


def test_unbekannte_adresse_ohne_einladerecht(org: Any, make_member: Any, client_for: Any) -> None:
    teilerin = make_member(org, ["dashboard.view", "motions.view", "motions.edit", "motions.share"])
    dokument = _dokument(org, teilerin, "Haushaltsrede")
    antwort = client_for(teilerin.user).post(
        _url("document_share_dialog", org, motion_id=dokument.id),
        {"aktion": "person", "email": "neu@example.org", "level": "view"},
    )
    inhalt = antwort.content.decode()
    assert 'data-testid="teilen-einladen"' not in inhalt
    assert 'data-testid="teilen-fehler"' in inhalt


# ---------------------------------------------------------------------------
# Dialog „Teilen“ eines Ordners
# ---------------------------------------------------------------------------


def test_ordner_mit_gast_teilen(org: Any, autorin: Any, gast: Any, ordner: DocumentFolder, client_for: Any) -> None:
    dialog = _url("document_folder_share_dialog", org, folder_id=ordner.id)
    client = client_for(autorin.user)
    assert 'data-testid="teilen-ordner"' in client.get(dialog).content.decode()

    antwort = client.post(dialog, {"aktion": "person", "email": "gast@example.org", "level": "comment"})
    assert json.loads(antwort["HX-Trigger"]) == {"freigabe-geaendert": True}
    freigabe = FolderGuestShare.objects.get(folder=ordner, user=gast.user)
    assert freigabe.level == "comment"

    # Mitglieder sehen Dokumente über deren Sichtbarkeit: keine Ordner-Freigabe an Mitglieder
    abgelehnt = client.post(dialog, {"aktion": "person", "email": "autorin@example.org", "level": "view"})
    assert 'data-testid="teilen-fehler"' in abgelehnt.content.decode()

    client.post(dialog, {"aktion": "entziehen", "share": str(freigabe.id)})
    assert not FolderGuestShare.objects.filter(pk=freigabe.pk).exists()


def test_ordner_teilen_vererbt_und_nichtoeffentlich(
    org: Any, autorin: Any, gast: Any, ordner: DocumentFolder, unterordner: DocumentFolder, client_for: Any
) -> None:
    FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="view", created_by=autorin.user)
    seite = client_for(autorin.user).get(_url("document_folder_share_dialog", org, folder_id=unterordner.id))
    assert "über Ordner „Haushalt“" in seite.content.decode()

    geheim = DocumentFolder.objects.create(organization=org, name="Vertraulich", sworn_in_only=True)
    assert client_for(autorin.user).get(_url("document_folder_share_dialog", org, folder_id=geheim.id)).status_code in (
        403,
        404,
    )


# ---------------------------------------------------------------------------
# Rückweg nach Ordner-Aktionen und Meldung beim Verschieben
# ---------------------------------------------------------------------------


def test_ordner_verschieben_und_loeschen_mit_rueckweg(
    org: Any, autorin: Any, ordner: DocumentFolder, client_for: Any
) -> None:
    client = client_for(autorin.user)
    ziel = DocumentFolder.objects.create(organization=org, name="Archiv", created_by=autorin, color="teal")
    hier = f"{_url('documents', org)}?ordner={ordner.id}&q=Rede"
    # Verschieben sendet nur das Ziel: Name und Farbe bleiben
    verschoben = client.post(
        _url("document_folder_update", org, folder_id=ziel.id), {"parent": str(ordner.id), "next": hier}
    )
    assert verschoben["Location"] == hier
    ziel.refresh_from_db()
    assert (ziel.parent_id, ziel.name, ziel.color) == (ordner.id, "Archiv", "teal")
    # Eine ausdrücklich leere Farbe gilt weiterhin
    client.post(_url("document_folder_update", org, folder_id=ziel.id), {"name": "Archiv", "color": ""})
    ziel.refresh_from_db()
    assert ziel.color == ""

    geloescht = client.post(_url("document_folder_delete", org, folder_id=ziel.id), {"next": hier})
    assert geloescht["Location"] == hier
    assert not DocumentFolder.objects.filter(pk=ziel.pk).exists()

    # Fremde Ziele führen nicht hinaus
    fremd = client.post(_url("document_folder_delete", org, folder_id=ordner.id), {"next": "https://example.org/"})
    assert fremd["Location"] == _url("documents", org)


def test_verschieben_meldet_abgelehnte(
    org: Any, autorin: Any, kollege: Any, ordner: DocumentFolder, client_for: Any
) -> None:
    eigenes = _dokument(org, kollege, "Eigener Entwurf")
    fremdes = _dokument(org, autorin, "Antrag der Autorin", visibility="private")
    antwort = client_for(kollege.user).post(
        _url("document_move_to_folder", org),
        {"folder": str(ordner.id), "motion_ids": [str(eigenes.id), str(fremdes.id)]},
        **XHR,
    )
    daten = antwort.json()
    assert (daten["moved"], daten["denied"]) == (1, 1)
