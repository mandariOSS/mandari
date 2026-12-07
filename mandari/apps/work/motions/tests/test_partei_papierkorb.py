# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigabe an die ganze Partei und automatisch geleerter Papierkorb (Issue #1820).

Partei: Fraktion A teilt mit allen Organisationen ihrer Partei. Wirken darf das nur mit bestätigter Partei
(``Organization.partei_bestaetigt_am``, nur von der Plattform gesetzt), für Senderin und Empfängerin; ändert sich die
Partei, endet die Bestätigung. Teilen darf nur, wer die Freigaben verwaltet, höchstens zum Kommentieren, ohne Spiegel
und ohne Mitteilung bei den Empfängerinnen.

Papierkorb: Frist je Organisation (30, 90 Tage, nie); eine kürzere Frist gilt ab der Änderung; gesperrte
Organisationen bleiben unberührt; jede Löschung steht im Protokoll.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import Organization, PartyGroup
from apps.work.befehle.organisationsfreigaben import (
    PARTEI_NUR_VERWALTUNG,
    PARTEI_ODER_ANDERE,
    PARTEI_STUFE,
    PARTEI_UNBEKANNT,
)
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import freigaben, papierkorb
from apps.work.motions.models import Motion, OrganizationShare
from apps.work.notifications.models import Notification
from apps.work.organization import services

from .test_freigabe_stufen import TEILEN, Welt, _api, _client, _dokument, _mitglied, _ok, baue_welt

pytestmark = pytest.mark.django_db


@pytest.fixture
def welt() -> Welt:
    """Wie ``baue_welt``, das Dokument aber organisationsweit: Der Vorsitz (verwaltet Freigaben) teilt es."""
    w = baue_welt()
    w.dokument.visibility = "organization"
    w.dokument.save(update_fields=["visibility"])
    return w


def _bestaetigen(*organisationen: Any) -> None:
    for org in organisationen:
        org.partei_bestaetigen(timezone.now())
        org.save()


def _an_partei(w: Welt, stufe: str = "view", wer: Any = None, partei: Any = None, **inhalt: Any) -> Any:
    return _api(
        wer or w.vorsitz_a,
        "work.organization_share.create",
        {"document": str(w.dokument.pk), "party": str(partei or w.a.party_group_id), "level": stufe, **inhalt},
    )


def _meldung(antwort: Any) -> str:
    return str(antwort.json().get("detail", ""))


# =============================================================================
# Freigabe an die ganze Partei
# =============================================================================


def test_partei_nur_mit_bestaetigter_partei(welt: Welt) -> None:
    antwort = _an_partei(welt)
    assert antwort.status_code == 422 and PARTEI_UNBEKANNT in _meldung(antwort)
    assert not OrganizationShare.objects.exists()

    _bestaetigen(welt.a)
    assert _ok(_an_partei(welt, "comment"))
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert freigabe.partei_id == welt.a.party_group_id and freigabe.recipient_id is None
    # B ist (noch) nicht bestätigt: nichts
    assert welt.dokument.access_level(welt.leser_b) == "none"

    _bestaetigen(welt.b, welt.c)
    assert welt.dokument.access_level(welt.leser_b) == "view"
    assert welt.dokument.access_level(welt.kommentierer_b) == "comment"
    # Höchstens Kommentieren, auch wer bei B bearbeiten darf; Gäste nie
    assert welt.dokument.access_level(welt.bearbeiter_b) == "comment"
    assert welt.dokument.access_level(welt.gast_b) == "none"
    assert welt.dokument.pk in set(Motion.shared_with(welt.mitglied_c).values_list("id", flat=True))


def test_partei_nur_lesen_oder_kommentieren(welt: Welt) -> None:
    _bestaetigen(welt.a, welt.b)
    antwort = _an_partei(welt, "edit")
    assert antwort.status_code == 422 and PARTEI_STUFE in _meldung(antwort)
    assert _ok(_an_partei(welt, "view"))
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    antwort = _api(
        welt.vorsitz_a,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "edit"},
    )
    assert antwort.status_code == 422 and PARTEI_STUFE in _meldung(antwort)
    freigabe.refresh_from_db()
    assert freigabe.level == "view"


def test_partei_nur_wer_freigaben_verwaltet(welt: Welt) -> None:
    _bestaetigen(welt.a)
    antwort = _an_partei(welt, wer=welt.autor)
    assert antwort.status_code == 403 and PARTEI_NUR_VERWALTUNG in _meldung(antwort)
    assert not OrganizationShare.objects.exists()


def test_partei_nicht_neben_anderem_empfaenger(welt: Welt) -> None:
    _bestaetigen(welt.a)
    antwort = _an_partei(welt, short_name=welt.b.slug)
    assert antwort.status_code == 422 and PARTEI_ODER_ANDERE in _meldung(antwort)


def test_parteibaum_uebergeordnet_ja_fremder_zweig_nein(welt: Welt) -> None:
    """A und B in „Partei X“ unter „Bund“; C im Zweig „Partei Y“ darunter. An „Bund“ erreicht C, an X nicht."""
    bund = PartyGroup.objects.create(name="Bund", slug="bund")
    x = welt.a.party_group
    x.parent = bund
    x.save()
    y = PartyGroup.objects.create(name="Partei Y", slug="partei-y", parent=bund)
    welt.c.party_group = y
    welt.c.save()
    _bestaetigen(welt.a, welt.b, welt.c)

    antwort = _an_partei(welt, partei=y.pk)
    assert antwort.status_code == 422 and PARTEI_UNBEKANNT in _meldung(antwort)
    assert _ok(_an_partei(welt))
    assert welt.dokument.access_level(welt.leser_b) == "view"
    assert welt.dokument.access_level(welt.mitglied_c) == "none"

    OrganizationShare.objects.all().delete()
    assert _ok(_an_partei(welt, partei=bund.pk))
    assert welt.dokument.access_level(welt.mitglied_c) == "view"


def test_parteiwechsel_beendet_bestaetigung_und_zugriff(welt: Welt) -> None:
    _bestaetigen(welt.a, welt.b)
    assert _ok(_an_partei(welt))
    assert welt.dokument.access_level(welt.leser_b) == "view"

    andere = PartyGroup.objects.create(name="Andere Partei", slug="andere")
    welt.b.party_group = andere
    welt.b.save(update_fields=["party_group"])
    welt.b.refresh_from_db()
    assert welt.b.partei_bestaetigt_am is None
    welt.leser_b.refresh_from_db()
    assert welt.dokument.access_level(welt.leser_b) == "none"

    # Auch die Eigentümerin: Wechselt A die Partei, wirkt ihre Freigabe nirgends mehr
    welt.b.party_group = welt.a.party_group
    welt.b.save()
    _bestaetigen(welt.b)
    welt.leser_b.refresh_from_db()
    assert welt.dokument.access_level(welt.leser_b) == "view"
    welt.a.party_group = andere
    welt.a.save()
    welt.leser_b.refresh_from_db()
    assert welt.dokument.access_level(welt.leser_b) == "none"


def test_neue_partei_mit_neuer_bestaetigung_bleibt_bestaetigt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Im Admin: neue Partei und im selben Schritt ausdrücklich neu bestätigt bleibt bestätigt. Offene Bearbeitungen über
    Freigaben an die bisherige Partei prüfen trotzdem neu (sie wirken dort nicht mehr).
    """
    _bestaetigen(welt.a, welt.b)
    assert _ok(_an_partei(welt))
    geprueft: list[Any] = []
    monkeypatch.setattr(freigaben, "recheck_open_editors", lambda **bezug: geprueft.extend(bezug.get("user_ids", [])))

    welt.a.party_group = PartyGroup.objects.create(name="Neu", slug="neu")
    welt.a.partei_bestaetigen(timezone.now() + dt.timedelta(seconds=1))
    welt.a.save()
    welt.a.refresh_from_db()
    assert welt.a.partei_bestaetigt
    assert welt.leser_b.user_id in geprueft
    welt.leser_b.refresh_from_db()
    assert welt.dokument.access_level(welt.leser_b) == "none"

    # Ein bloß gesetztes Feld ohne ausdrücklichen Übergang bestätigt eine neue Partei nicht
    welt.b.party_group = welt.a.party_group
    welt.b.partei_bestaetigt_am = timezone.now() + dt.timedelta(seconds=2)
    welt.b.save()
    welt.b.refresh_from_db()
    assert not welt.b.partei_bestaetigt


def test_veraltete_instanz_stellt_widerrufene_bestaetigung_nicht_wieder_her(welt: Welt) -> None:
    _bestaetigen(welt.b)
    veraltet = Organization.objects.get(pk=welt.b.pk)
    welt.b.partei_bestaetigung_beenden()
    welt.b.save()

    veraltet.description = "Anderes Feld geändert"
    veraltet.save()
    veraltet.refresh_from_db()
    assert veraltet.partei_bestaetigt_am is None


def test_partei_ohne_spiegel_und_ohne_mitteilung(welt: Welt) -> None:
    _bestaetigen(welt.a, welt.b, welt.c)
    vorher_b = set(FactionAuditLog.objects.filter(organization=welt.b).values_list("pk", flat=True))
    assert _ok(_an_partei(welt))
    assert set(FactionAuditLog.objects.filter(organization=welt.b).values_list("pk", flat=True)) == vorher_b
    assert not Notification.objects.filter(recipient__organization__in=[welt.b, welt.c]).exists()
    eintraege = FactionAuditLog.objects.filter(organization=welt.a, action="create")
    assert any(e.changes.get("partei") == str(welt.a.party_group_id) for e in eintraege)

    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert _ok(_api(welt.vorsitz_a, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    assert welt.dokument.access_level(welt.leser_b) == "none"


def test_teilen_seite_bietet_die_partei(welt: Welt) -> None:
    welt.a.work_new_design = True
    welt.a.save()
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokument.pk})
    seite = _client(welt.vorsitz_a).get(adresse).content.decode()
    assert 'data-testid="partei-unbestaetigt"' in seite and 'data-testid="partei-waehlen"' not in seite

    _bestaetigen(welt.a, welt.b)
    seite = _client(welt.vorsitz_a).get(adresse).content.decode()
    assert 'data-testid="partei-waehlen"' in seite and "Partei X (alle Organisationen)" in seite
    # Wer nur teilen darf, sieht die Auswahl nicht
    assert 'data-testid="partei-waehlen"' not in _client(welt.autor).get(adresse).content.decode()

    antwort = _client(welt.vorsitz_a).post(
        adresse, {"aktion": "anlegen", "party": str(welt.a.party_group_id), "level": "comment", "allow_download": "1"}
    )
    assert antwort.status_code == 302
    assert OrganizationShare.objects.get(motion=welt.dokument).partei_id == welt.a.party_group_id

    welt.b.work_new_design = True
    welt.b.save()
    eingang = _client(welt.leser_b).get(reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug}))
    assert "an die ganze Partei „Partei X“" in eingang.content.decode()


def test_gezieltes_speichern_schreibt_die_bestaetigung_beim_parteiwechsel_mit(welt: Welt) -> None:
    """Auch mit ``update_fields=["party_group"]``: Widerruf bzw. neue Bestätigung landen in der Datenbank."""
    _bestaetigen(welt.b)
    welt.b.party_group = PartyGroup.objects.create(name="Neu", slug="neu")
    welt.b.partei_bestaetigung_beenden()
    welt.b.save(update_fields=["party_group"])
    welt.b.refresh_from_db()
    assert welt.b.partei_bestaetigt_am is None

    neu = timezone.now()
    welt.b.party_group = PartyGroup.objects.create(name="Neuer", slug="neuer")
    welt.b.partei_bestaetigen(neu)
    welt.b.save(update_fields=["party_group"])
    welt.b.refresh_from_db()
    assert welt.b.partei_bestaetigt_am == neu


def test_gezielter_widerruf_prueft_offene_bearbeitungen(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    _bestaetigen(welt.a, welt.b)
    assert _ok(_an_partei(welt))
    geprueft: list[Any] = []
    monkeypatch.setattr(freigaben, "recheck_open_editors", lambda **bezug: geprueft.extend(bezug.get("user_ids", [])))

    welt.a.partei_bestaetigt_am = None
    welt.a.save(update_fields=["partei_bestaetigt_am"])
    assert welt.leser_b.user_id in geprueft


def _admin_formular(org: Any, *, angezeigt: bool, haken: bool) -> Any:
    """Admin-Formular der Organisation, wie es abgeschickt wird: angezeigter Stand als verstecktes Feld, dazu der Haken."""
    from apps.tenants.admin import OrganizationAdminForm

    daten = {"initial-partei_bestaetigt": str(angezeigt)}
    if haken:
        daten["partei_bestaetigt"] = "on"
    formular = OrganizationAdminForm(data=daten, instance=org)
    formular.cleaned_data = {"partei_bestaetigt": haken}
    return formular


def _im_admin_speichern(org: Any, *, angezeigt: bool, haken: bool) -> Any:
    frisch = Organization.objects.get(pk=org.pk)  # der Admin lädt die Organisation beim Abschicken neu
    _admin_formular(frisch, angezeigt=angezeigt, haken=haken)._bestaetigung_uebernehmen(frisch)
    frisch.save()
    frisch.refresh_from_db()
    return frisch


def test_admin_altes_formular_stellt_widerruf_nicht_wieder_her(welt: Welt) -> None:
    """Formular mit gesetztem Haken geöffnet, inzwischen widerrufen, dann abgeschickt: Es bleibt widerrufen."""
    from apps.tenants.admin import OrganizationAdminForm

    _bestaetigen(welt.b)
    # Beim Öffnen (ungebundenes Formular) reist der angezeigte Stand als verstecktes Feld mit
    geoeffnet = OrganizationAdminForm(instance=Organization.objects.get(pk=welt.b.pk))
    assert 'name="initial-partei_bestaetigt" value="True"' in str(geoeffnet["partei_bestaetigt"])

    welt.b.partei_bestaetigung_beenden()
    welt.b.save()
    assert _im_admin_speichern(welt.b, angezeigt=True, haken=True).partei_bestaetigt_am is None

    # Ausdrücklich gesetzt bzw. entfernt gilt dagegen
    assert _im_admin_speichern(welt.b, angezeigt=False, haken=True).partei_bestaetigt
    assert _im_admin_speichern(welt.b, angezeigt=True, haken=False).partei_bestaetigt_am is None
    # Ein altes Formular ohne Haken widerruft eine inzwischen gesetzte Bestätigung nicht
    _bestaetigen(welt.b)
    assert _im_admin_speichern(welt.b, angezeigt=False, haken=False).partei_bestaetigt


# =============================================================================
# Papierkorb automatisch leeren
# =============================================================================


def _im_papierkorb(org: Any, autor: Any, vor_tagen: int, titel: str = "Alt") -> Motion:
    motion = _dokument(org, autor, titel)
    motion.status = "deleted"
    motion.deleted_at = timezone.now() - dt.timedelta(days=vor_tagen)
    motion.save(update_fields=["status", "deleted_at"])
    return motion


def test_neue_organisation_beginnt_mit_30_tagen() -> None:
    assert cast(Any, OrganizationFactory)().papierkorb_tage == 30


def test_faellige_werden_endgueltig_geloescht(welt: Welt) -> None:
    alt = _im_papierkorb(welt.a, welt.autor, 31)
    jung = _im_papierkorb(welt.a, welt.autor, 29, "Jung")
    ohne_frist = _im_papierkorb(welt.b, welt.alles_b, 400, "Ohne Frist")
    welt.b.papierkorb_tage = None
    welt.b.save(update_fields=["papierkorb_tage"])
    gesperrt = _im_papierkorb(welt.c, welt.mitglied_c, 400, "Gesperrt")
    welt.c.is_active = False
    welt.c.save(update_fields=["is_active"])

    assert papierkorb.automatisch_leeren() == {"geloescht": 1, "fehler": 0}
    assert not Motion.objects.filter(pk=alt.pk).exists()
    assert set(Motion.objects.filter(pk__in=[jung.pk, ohne_frist.pk, gesperrt.pk]).values_list("pk", flat=True)) == {
        jung.pk,
        ohne_frist.pk,
        gesperrt.pk,
    }
    eintrag = FactionAuditLog.objects.filter(organization=welt.a, action="delete").latest("seq")
    assert eintrag.changes.get("automatisch") is True and eintrag.membership_id is None


def test_kuerzere_frist_gilt_ab_der_aenderung(welt: Welt) -> None:
    admin = _mitglied(welt.a, "organization.view", "organization.edit")
    welt.a.papierkorb_tage = None
    welt.a.save(update_fields=["papierkorb_tage"])
    lange_drin = _im_papierkorb(welt.a, welt.autor, 100)

    assert _ok(_api(admin, "work.organization.update_trash_retention", {"days": 30}))
    welt.a.refresh_from_db()
    assert welt.a.papierkorb_tage == 30 and welt.a.papierkorb_frist_seit is not None
    assert papierkorb.automatisch_leeren()["geloescht"] == 0
    assert papierkorb.automatisch_leeren(timezone.now() + dt.timedelta(days=31))["geloescht"] == 1
    assert not Motion.objects.filter(pk=lange_drin.pk).exists()


def test_veraltete_instanz_schreibt_frist_nicht_zurueck(welt: Welt) -> None:
    """Eine vor der Änderung geladene Organisation (etwa ein offenes Admin-Formular) setzt die Frist nicht zurück."""
    veraltet = Organization.objects.get(pk=welt.a.pk)
    assert services.update_trash_retention(welt.a, days=90) == (True, 30)
    assert services.update_trash_retention(veraltet, days=None) == (True, 90)

    veraltet = Organization.objects.get(pk=welt.a.pk)
    services.update_trash_retention(welt.a, days=30)
    veraltet.description = "Anderes Feld geändert"
    veraltet.save()
    veraltet.refresh_from_db()
    assert veraltet.papierkorb_tage == 30 and veraltet.papierkorb_frist_seit is not None


def test_lauf_prueft_die_frist_unter_sperre_neu(welt: Welt) -> None:
    """Stellt jemand während des Laufs „nie“ ein, löscht der Lauf mit dem Stand von vorher nichts mehr."""
    alt = _im_papierkorb(welt.a, welt.autor, 31)
    stand_beim_start = Organization.objects.get(pk=welt.a.pk)
    services.update_trash_retention(welt.a, days=None)

    assert papierkorb._loeschen(alt.pk, stand_beim_start, timezone.now()) is False
    assert Motion.objects.filter(pk=alt.pk).exists()


def test_frist_nur_mit_einstellungsrecht(welt: Welt) -> None:
    ohne = _mitglied(welt.a, "organization.view")
    assert _api(ohne, "work.organization.update_trash_retention", {"days": None}).status_code == 403
    admin = _mitglied(welt.a, "organization.view", "organization.edit")
    assert _api(admin, "work.organization.update_trash_retention", {"days": 7}).status_code == 422
    assert _ok(_api(admin, "work.organization.update_trash_retention", {"days": None}))
    welt.a.refresh_from_db()
    assert welt.a.papierkorb_tage is None


def test_ungueltige_frist_im_formular_ohne_serverfehler(welt: Welt) -> None:
    admin = _mitglied(welt.a, "organization.view", "organization.edit")
    adresse = reverse("work:organization_documents", kwargs={"org_slug": welt.a.slug})
    for wert in ("²", "7", "abc"):
        antwort = _client(admin).post(adresse, {"action": "update_trash_retention", "days": wert})
        assert antwort.status_code < 500
        welt.a.refresh_from_db()
        assert welt.a.papierkorb_tage == 30


def test_einstellungen_und_papierkorb_zeigen_die_frist(welt: Welt) -> None:
    welt.a.work_new_design = True
    welt.a.save()
    admin = _mitglied(welt.a, "organization.view", "organization.edit", *TEILEN)
    adresse = reverse("work:organization_documents", kwargs={"org_slug": welt.a.slug})
    assert 'name="days"' in _client(admin).get(adresse).content.decode()
    antwort = _client(admin).post(adresse, {"action": "update_trash_retention", "days": "90"})
    assert antwort.status_code == 302
    welt.a.refresh_from_db()
    assert welt.a.papierkorb_tage == 90

    motion = _im_papierkorb(welt.a, admin, 10)
    seite = _client(admin).get(reverse("work:document_trash", kwargs={"org_slug": welt.a.slug})).content.decode()
    erwartet = timezone.localtime(papierkorb.loeschung_am(motion, welt.a)).strftime("%d.%m.%Y")
    assert f"wird am {erwartet} endgültig gelöscht" in seite
    assert "endgültig gelöscht nach 3 Monaten" in seite
