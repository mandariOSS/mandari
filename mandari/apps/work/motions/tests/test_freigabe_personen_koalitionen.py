# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigaben an einzelne Personen anderer Organisationen und an Koalitionen (Issue #582, Teil 3; ADR 2026-12-03,
Abschnitt 8).

Fraktion A teilt ein Dokument nur mit einer Person von Fraktion B oder mit einer Koalition, der A, B und später C
angehören. Geprüft werden Zugriff (eine Regel: ``Motion.access_level``), Befehle mit Prüfprotokoll in allen beteiligten
Organisationen, Benachrichtigungen, die Seiten in beiden Erscheinungsbildern, Ein- und Austritt samt Übergabe der
Pflege und die Live-Bearbeitung, die mit dem Austritt sofort endet.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from channels.db import database_sync_to_async
from django.core.cache import cache
from django.urls import reverse

from apps.work.befehle.koalitionen import KEIN_MITGLIED, KEINE_EINLADUNG, SCHON_EINGELADEN, SCHON_MITGLIED
from apps.work.befehle.organisationsfreigaben import KOALITION_UNBEKANNT, PERSON_UNBEKANNT, ZU_VIELE_SUCHEN
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import organisationsfreigaben as dienst
from apps.work.motions.models import Koalition, KoalitionMitglied, Motion, OrganizationShare
from apps.work.notifications.models import Notification

from .test_freigabe_stufen import (
    TEILEN,
    Welt,
    _api,
    _client,
    _dokument,
    _mitglied,
    _ok,
    _verbinden,
    _wird_getrennt,
    _yjs_save,
    baue_welt,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def welt() -> Welt:
    return baue_welt()


def _person_teilen(w: Welt, person: Any, stufe: str = "edit", **inhalt: Any) -> Any:
    return _api(
        w.autor,
        "work.organization_share.create",
        {
            "document": str(w.dokument.pk),
            "short_name": person.organization.slug,
            "person": person.user.email,
            "level": stufe,
            **inhalt,
        },
    )


def _protokolliert(org: Any, aktion: str, **erwartet: Any) -> bool:
    """Gibt es im Prüfprotokoll von ``org`` einen Eintrag ``aktion`` mit diesen Angaben (verschlüsselt, also in Python)?"""
    return any(
        all(str(eintrag.changes.get(k)) == str(v) for k, v in erwartet.items())
        for eintrag in FactionAuditLog.objects.filter(organization=org, action=aktion)
    )


def _gestaltung(neu: bool, *organisationen: Any) -> None:
    for org in organisationen:
        org.work_new_design = neu
        org.save()


def _mitteilungen(person: Any, titel: str) -> list[Any]:
    """Mitteilungen an ``person`` mit diesem Titel (verschlüsselt, also in Python verglichen)."""
    return [n for n in Notification.objects.filter(recipient=person) if n.title == titel]


def _sichtbar(person: Any, motion: Motion) -> bool:
    return motion.pk in set(Motion.shared_with(person).values_list("id", flat=True))


# =============================================================================
# Freigabe an eine Person
# =============================================================================


def test_person_freigabe_nur_fuer_diese_person(welt: Welt) -> None:
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert _ok(antwort), antwort.content
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert freigabe.person_id == welt.bearbeiter_b.pk
    assert freigabe.recipient_id == welt.b.pk
    motion = welt.dokument
    assert motion.access_level(welt.bearbeiter_b) == "edit"
    for andere in (welt.kommentierer_b, welt.leser_b, welt.alles_b, welt.gast_b, welt.mitglied_c):
        assert motion.access_level(andere) == "none"
        assert not _sichtbar(andere, motion)
    assert _sichtbar(welt.bearbeiter_b, motion)


def test_person_freigabe_bleibt_durch_die_rolle_gedeckelt(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.leser_b, "edit"))
    assert welt.dokument.access_level(welt.leser_b) == "view"


def test_person_und_organisation_nebeneinander(welt: Welt) -> None:
    """Lesen für die ganze Organisation, Bearbeiten für eine Person: zwei Freigaben, die höhere gilt für die Person."""
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "level": "view"},
    )
    assert _ok(antwort)
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    assert OrganizationShare.objects.filter(motion=welt.dokument).count() == 2
    assert welt.dokument.access_level(welt.bearbeiter_b) == "edit"
    assert welt.dokument.access_level(welt.kommentierer_b) == "view"
    # Dieselbe Person noch einmal: ändert die bestehende persönliche Freigabe
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "comment"))
    assert OrganizationShare.objects.get(motion=welt.dokument, person=welt.bearbeiter_b).level == "comment"
    assert OrganizationShare.objects.get(motion=welt.dokument, person__isnull=True).level == "view"


@pytest.mark.parametrize("wer", ["gast", "andere_organisation", "unbekannt"])
def test_person_nur_mitglied_der_organisation(welt: Welt, wer: str) -> None:
    email = {
        "gast": welt.gast_b.user.email,
        "andere_organisation": welt.mitglied_c.user.email,
        "unbekannt": "niemand@beispiel.example",
    }[wer]
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": email},
    )
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert not OrganizationShare.objects.exists()


def test_personensuche_gedrosselt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 2)
    for _ in range(2):
        antwort = _api(
            welt.autor,
            "work.organization_share.create",
            {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": "x@beispiel.example"},
        )
        assert PERSON_UNBEKANNT in antwort.content.decode()
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert antwort.status_code == 422
    assert ZU_VIELE_SUCHEN in antwort.content.decode()


def test_person_protokoll_und_benachrichtigung(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "comment"))
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    # Protokoll: bei A mit Kennung der Person, bei B der Spiegel ohne Titel, ebenfalls nur mit Kennung
    assert _protokolliert(welt.a, "create", person=welt.bearbeiter_b.pk, stufe="comment")
    assert _protokolliert(welt.b, "create", person=welt.bearbeiter_b.pk, von=welt.a.name)
    for eintrag in FactionAuditLog.objects.filter(organization__in=[welt.a, welt.b]):
        assert welt.bearbeiter_b.user.get_display_name() not in str(eintrag.changes)
    # Nur die Person wird benachrichtigt, nicht die Verwaltung von B
    empfaenger = set(
        Notification.objects.filter(metadata__organization_share_id=str(freigabe.pk)).values_list(
            "recipient_id", flat=True
        )
    )
    assert empfaenger == {welt.bearbeiter_b.pk}


@pytest.mark.parametrize("neu", [False, True])
def test_mit_uns_geteilt_zeigt_persoenliche_nur_der_person(welt: Welt, neu: bool) -> None:
    _gestaltung(neu, welt.b)
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    adresse = reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug})
    for person, sieht in ((welt.bearbeiter_b, True), (welt.alles_b, False), (welt.leser_b, False)):
        inhalt = _client(person).get(adresse).content.decode()
        assert ("Radweg" in inhalt) is sieht, person
        if sieht:
            assert "nur für Sie" in inhalt


def test_persoenliche_freigabe_entfernt_nur_die_person(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    # Die Verwaltung von B kennt die persönliche Freigabe nicht
    assert _api(welt.alles_b, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 404
    assert _ok(_api(welt.bearbeiter_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert not OrganizationShare.objects.exists()
    assert _protokolliert(welt.a, "delete", entfernt_von="Person")


def test_organisationsfreigabe_entfernt_weiter_nur_die_verwaltung(welt: Welt) -> None:
    antwort = _api(
        welt.autor, "work.organization_share.create", {"document": str(welt.dokument.pk), "short_name": welt.b.slug}
    )
    assert _ok(antwort)
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert _api(welt.leser_b, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 403
    assert _ok(_api(welt.alles_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))


def test_person_ausgetreten(welt: Welt) -> None:
    """Verlässt die Person ihre Organisation, endet die persönliche Freigabe (deaktiviert: kein Zugriff, gelöscht: weg)."""
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    welt.bearbeiter_b.is_active = False
    welt.bearbeiter_b.save()
    assert welt.dokument.access_level(welt.bearbeiter_b) == "none"
    welt.bearbeiter_b.delete()
    assert not OrganizationShare.objects.exists()


@pytest.mark.parametrize("neu", [False, True])
def test_teilen_seite_person_und_stufe_aendern(welt: Welt, neu: bool) -> None:
    _gestaltung(neu, welt.a)
    client = _client(welt.autor)
    adresse = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokument.pk})
    assert 'name="person"' in client.get(adresse).content.decode()
    antwort = client.post(
        adresse,
        {
            "aktion": "anlegen",
            "short_name": welt.b.slug,
            "person": welt.bearbeiter_b.user.email,
            "level": "edit",
            "allow_download": "1",
        },
    )
    assert antwort.status_code == 302
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert freigabe.person_id == welt.bearbeiter_b.pk
    inhalt = client.get(adresse).content.decode()
    assert welt.bearbeiter_b.user.get_display_name() in inhalt
    client.post(adresse, {"aktion": "stufe", "share": str(freigabe.pk), "level": "view"})
    freigabe.refresh_from_db()
    assert freigabe.level == "view"
    assert freigabe.person_id == welt.bearbeiter_b.pk
    assert OrganizationShare.objects.count() == 1


# =============================================================================
# Koalitionen
# =============================================================================


def _verwaltung_c(w: Welt) -> Any:
    return _mitglied(w.c, *TEILEN, "guests.manage")


def _gruenden(w: Welt, name: str = "Ampel im Rat") -> Koalition:
    antwort = _api(w.vorsitz_a, "work.coalition.create", {"name": name})
    assert _ok(antwort), antwort.content
    return Koalition.objects.get()


def _einladen(w: Welt, koalition: Koalition, org: Any, von: Any = None) -> Any:
    return _api(von or w.vorsitz_a, "work.coalition.invite", {"coalition": str(koalition.pk), "short_name": org.slug})


def _koalition_teilen(w: Welt, koalition: Koalition, stufe: str = "edit") -> Any:
    return _api(
        w.autor,
        "work.organization_share.create",
        {"document": str(w.dokument.pk), "coalition": str(koalition.pk), "level": stufe},
    )


def test_koalition_ein_und_austritt(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert koalition.organization_id == welt.a.pk
    assert koalition.name == "Ampel im Rat"
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_koalition_teilen(welt, koalition))
    freigabe = OrganizationShare.objects.get(motion=welt.dokument)
    assert freigabe.koalition_id == koalition.pk
    assert freigabe.recipient_id is None
    motion = welt.dokument
    # Nur eingeladen: noch kein Zugriff
    assert motion.access_level(welt.bearbeiter_b) == "none"

    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert motion.access_level(welt.bearbeiter_b) == "edit"
    assert motion.access_level(welt.leser_b) == "view"
    assert motion.access_level(welt.gast_b) == "none"
    assert motion.access_level(welt.mitglied_c) == "none"
    assert _sichtbar(welt.bearbeiter_b, motion)
    # Die eigene Organisation bekommt über die Koalition nichts dazu
    assert not motion.is_external_for(welt.autor)

    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c, von=welt.alles_b))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert motion.access_level(welt.mitglied_c) == "edit"

    assert _ok(_api(verwaltung_c, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert motion.access_level(welt.mitglied_c) == "none"
    assert motion.access_level(welt.bearbeiter_b) == "edit"

    # A tritt aus: Ihre Freigabe an die Koalition endet, die Pflege geht an B, der Name bleibt lesbar
    assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert not OrganizationShare.objects.exists()
    assert motion.access_level(welt.bearbeiter_b) == "none"
    koalition = Koalition.objects.get()
    assert koalition.organization_id == welt.b.pk
    assert koalition.name == "Ampel im Rat"

    # B als letztes Mitglied: Die Koalition endet
    assert _ok(_api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert not Koalition.objects.exists()
    assert not KoalitionMitglied.objects.exists()


def test_koalition_protokoll_und_benachrichtigung(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _protokolliert(welt.a, "create", organisation=welt.b.name, koalition=koalition.pk)
    assert _protokolliert(welt.b, "create", von=welt.a.name, koalition=koalition.pk)
    eingeladen = _mitteilungen(welt.alles_b, "Einladung in eine Koalition")
    assert len(eingeladen) == 1
    assert "Ampel im Rat" in eingeladen[0].message

    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _protokolliert(welt.a, "update", beigetreten=welt.b.name)
    assert _mitteilungen(welt.vorsitz_a, "Neue Organisation in Ihrer Koalition")

    assert _ok(_koalition_teilen(welt, koalition, "comment"))
    freigabe = OrganizationShare.objects.get()
    assert _protokolliert(welt.a, "create", koalition=koalition.pk, stufe="comment")
    assert _protokolliert(welt.b, "create", koalition=koalition.pk, von=welt.a.name)
    benachrichtigt = Notification.objects.filter(metadata__organization_share_id=str(freigabe.pk))
    assert set(benachrichtigt.values_list("recipient_id", flat=True)) == {welt.alles_b.pk}
    assert "Koalition „Ampel im Rat“" in benachrichtigt.get().message
    # Der Name der Koalition steht nie im Protokoll (Hash-Kette)
    for eintrag in FactionAuditLog.objects.filter(organization__in=[welt.a, welt.b]):
        assert "Ampel im Rat" not in str(eintrag.changes)


def test_mit_koalition_teilt_nur_ein_mitglied(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    anderes = _dokument(welt.b, welt.alles_b, "Haushalt")
    # B ist nur eingeladen, C gar nicht dabei
    for person, dokument in ((welt.alles_b, anderes), (welt.mitglied_c, _dokument(welt.c, welt.mitglied_c, "Bus"))):
        antwort = _api(
            person,
            "work.organization_share.create",
            {"document": str(dokument.pk), "coalition": str(koalition.pk)},
        )
        assert antwort.status_code == 422
        assert KOALITION_UNBEKANNT in antwort.content.decode()
    # Koalition und Organisation zugleich: nicht eindeutig
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "coalition": str(koalition.pk), "short_name": welt.b.slug},
    )
    assert antwort.status_code == 422
    assert not OrganizationShare.objects.exists()


def test_koalition_pflegen_braucht_verwalten(welt: Welt) -> None:
    """Teilen allein reicht nicht: Koalitionen pflegt, wer alle Freigaben der Organisation verwaltet."""
    assert _api(welt.autor, "work.coalition.create", {"name": "Ampel"}).status_code == 403
    koalition = _gruenden(welt)
    assert (
        _api(
            welt.autor, "work.coalition.invite", {"coalition": str(koalition.pk), "short_name": welt.b.slug}
        ).status_code
        == 403
    )
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _api(welt.bearbeiter_b, "work.coalition.accept", {"coalition": str(koalition.pk)}).status_code == 403
    assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.EINGELADEN


def test_koalition_einladung_regeln(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    antwort = _einladen(welt, koalition, welt.b)
    assert antwort.status_code == 422 and SCHON_EINGELADEN in antwort.content.decode()
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    antwort = _einladen(welt, koalition, welt.b)
    assert antwort.status_code == 422 and SCHON_MITGLIED in antwort.content.decode()
    # Nochmals beitreten oder ohne Einladung: keine Einladung
    antwort = _api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)})
    assert antwort.status_code == 422 and KEINE_EINLADUNG in antwort.content.decode()
    verwaltung_c = _verwaltung_c(welt)
    antwort = _api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)})
    assert antwort.status_code == 422 and KEINE_EINLADUNG in antwort.content.decode()
    antwort = _api(verwaltung_c, "work.coalition.leave", {"coalition": str(koalition.pk)})
    assert antwort.status_code == 422 and KEIN_MITGLIED in antwort.content.decode()
    # Wer nicht dabei ist, lädt nicht ein und benennt nicht um
    antwort = _einladen(welt, koalition, welt.b, von=verwaltung_c)
    assert antwort.status_code == 422 and KOALITION_UNBEKANNT in antwort.content.decode()
    antwort = _api(verwaltung_c, "work.coalition.rename", {"coalition": str(koalition.pk), "name": "Übernommen"})
    assert antwort.status_code == 422
    koalition.refresh_from_db()
    assert koalition.name == "Ampel im Rat"


def test_einladung_ablehnen(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert not KoalitionMitglied.objects.filter(organization=welt.b).exists()
    assert _protokolliert(welt.a, "delete", abgelehnt=welt.b.name)
    assert Koalition.objects.filter(pk=koalition.pk).exists()


def test_austritt_beendet_nur_die_eigenen_freigaben(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _ok(_koalition_teilen(welt, koalition))
    dokument_b = _dokument(welt.b, welt.alles_b, "Haushalt")
    antwort = _api(
        welt.alles_b,
        "work.organization_share.create",
        {"document": str(dokument_b.pk), "coalition": str(koalition.pk), "level": "comment"},
    )
    assert _ok(antwort), antwort.content
    assert dokument_b.access_level(welt.autor) == "comment"
    assert _ok(_api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    # Die Freigabe von B endet, die von A bleibt (erreicht B aber nicht mehr)
    assert list(OrganizationShare.objects.values_list("organization_id", flat=True)) == [welt.a.pk]
    assert dokument_b.access_level(welt.autor) == "none"
    assert welt.dokument.access_level(welt.bearbeiter_b) == "none"
    assert _protokolliert(welt.b, "delete", grund="austritt", koalition=koalition.pk)


def test_umbenennen_jedes_mitglied(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _ok(_api(welt.alles_b, "work.coalition.rename", {"coalition": str(koalition.pk), "name": "Kenia"}))
    koalition.refresh_from_db()
    assert koalition.name == "Kenia"
    assert _protokolliert(welt.a, "update", von=welt.b.name, feld="name")


@pytest.mark.parametrize("neu", [False, True])
def test_reiter_koalitionen(welt: Welt, neu: bool) -> None:
    """Gründen, einladen, beitreten und austreten über die Seite (beide Erscheinungsbilder)."""
    adresse_a = reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.a.slug})
    adresse_b = reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug})
    _gestaltung(neu, welt.a, welt.b)
    client_a, client_b = _client(welt.vorsitz_a), _client(welt.alles_b)
    seite = client_a.get(adresse_a + "?reiter=koalitionen").content.decode()
    assert 'data-testid="koalitionen-leer"' in seite
    assert "?reiter=koalitionen" in client_a.get(adresse_a).content.decode()

    antwort = client_a.post(adresse_a, {"aktion": "koalition_gruenden", "name": "Ampel im Rat"})
    assert antwort.status_code == 302 and antwort["Location"].endswith("?reiter=koalitionen")
    koalition = Koalition.objects.get()
    client_a.post(
        adresse_a, {"aktion": "koalition_einladen", "coalition": str(koalition.pk), "short_name": welt.b.slug}
    )
    seite_b = client_b.get(adresse_b + "?reiter=koalitionen").content.decode()
    assert 'data-testid="koalition-einladungen"' in seite_b and "Ampel im Rat" in seite_b
    client_b.post(adresse_b, {"aktion": "koalition_beitreten", "coalition": str(koalition.pk)})
    assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.AKTIV
    seite_a = client_a.get(adresse_a + "?reiter=koalitionen").content.decode()
    assert welt.b.name in seite_a

    # Teilen-Dialog: Koalition wählbar
    teilen = reverse("work:document_organisationen", kwargs={"org_slug": welt.a.slug, "motion_id": welt.dokument.pk})
    client_autor = _client(welt.autor)
    assert 'data-testid="koalition-waehlen"' in client_autor.get(teilen).content.decode()
    client_autor.post(teilen, {"aktion": "anlegen", "coalition": str(koalition.pk), "level": "comment"})
    assert OrganizationShare.objects.get().koalition_id == koalition.pk
    eingang = _client(welt.bearbeiter_b)
    inhalt = eingang.get(adresse_b).content.decode()
    assert "Radweg" in inhalt and "über die Koalition „Ampel im Rat“" in inhalt

    client_b.post(adresse_b, {"aktion": "koalition_austreten", "coalition": str(koalition.pk)})
    assert not KoalitionMitglied.objects.filter(organization=welt.b).exists()
    # Ohne Verwalten kein Reiter (es bleibt „Mit uns geteilt“)
    assert 'data-testid="koalition-gruenden"' not in eingang.get(adresse_b + "?reiter=koalitionen").content.decode()


def test_mehrere_wege_einzeln_entfernbar(welt: Welt) -> None:
    """Dasselbe Dokument über die Koalition und persönlich: beide Wege stehen da, jeder lässt sich einzeln entfernen."""
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _ok(_koalition_teilen(welt, koalition, "view"))
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    assert welt.dokument.access_level(welt.bearbeiter_b) == "edit"
    adresse = reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug})
    inhalt = _client(welt.bearbeiter_b).get(adresse).content.decode()
    lesen = reverse("work:geteiltes_dokument", kwargs={"org_slug": welt.b.slug, "motion_id": welt.dokument.pk})
    assert inhalt.count(f'href="{lesen}"') == 2
    assert "nur für Sie" in inhalt and "über die Koalition „Ampel im Rat“" in inhalt
    persoenlich = OrganizationShare.objects.get(person=welt.bearbeiter_b)
    _client(welt.bearbeiter_b).post(adresse, {"aktion": "entfernen", "share": str(persoenlich.pk)})
    assert not OrganizationShare.objects.filter(pk=persoenlich.pk).exists()
    assert welt.dokument.access_level(welt.bearbeiter_b) == "view"


# =============================================================================
# Befunde der Prüfung: Reihenfolge, Grenzen, Löschen, Wettlauf
# =============================================================================


@pytest.mark.parametrize("email", ["niemand@beispiel.example", "mitglied"])
def test_personensuche_erst_nach_allen_anderen_pruefungen(welt: Welt, email: str) -> None:
    """Ein vergangenes Ablaufdatum meldet sich gleich, ob die Adresse Mitglied ist oder nicht (keine Ausforschung)."""
    adresse = welt.bearbeiter_b.user.email if email == "mitglied" else email
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": adresse, "expires_on": "2000-01-01"},
    )
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT not in antwort.content.decode()
    welt.dokument.visibility = "private"
    welt.dokument.save()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": adresse},
    )
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT not in antwort.content.decode()


def test_stufe_aendern_ueber_die_kennung_ohne_personensuche(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    freigabe = OrganizationShare.objects.get()
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 0)
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "view"},
    )
    assert _ok(antwort), antwort.content
    freigabe.refresh_from_db()
    assert freigabe.level == "view" and freigabe.person_id == welt.bearbeiter_b.pk
    # Fremde oder unpassende Kennung: nichts geändert
    anderes = _dokument(welt.a, welt.autor, "Anderes")
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(anderes.pk), "share": str(freigabe.pk), "level": "edit"},
    )
    assert antwort.status_code == 422
    antwort = _api(
        welt.alles_b,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "edit"},
    )
    assert antwort.status_code in (403, 404)
    freigabe.refresh_from_db()
    assert freigabe.level == "view"


def test_einladungsgrenze_bleibt_nach_dem_austritt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "EINLADUNGEN_JE_TAG", 2)
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert not Koalition.objects.exists()
    antwort = _api(welt.vorsitz_a, "work.coalition.create", {"name": "Noch eine"})
    assert antwort.status_code == 422
    assert not Koalition.objects.exists()


def test_loeschen_der_pflegenden_organisation_uebergibt_die_koalition(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    dokument_b = _dokument(welt.b, welt.alles_b, "Haushalt")
    antwort = _api(
        welt.alles_b,
        "work.organization_share.create",
        {"document": str(dokument_b.pk), "coalition": str(koalition.pk), "level": "comment"},
    )
    assert _ok(antwort)
    welt.a.delete()
    koalition = Koalition.objects.get()
    assert koalition.organization_id == welt.b.pk
    assert koalition.name == "Ampel im Rat"
    assert dokument_b.access_level(welt.mitglied_c) == "comment"
    assert _protokolliert(welt.c, "update", grund="organisation_geloescht")


def test_loeschen_des_letzten_mitglieds_beendet_die_koalition(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_koalition_teilen(welt, koalition))
    welt.a.delete()
    assert not Koalition.objects.exists()
    assert not KoalitionMitglied.objects.exists()
    assert not OrganizationShare.objects.exists()


def test_koalitionsfreigabe_endet_ohne_die_eigentuemerin(welt: Welt) -> None:
    """Auch wenn eine Freigabe den Austritt überdauert (Wettlauf), gilt sie nur, solange die Eigentümerin dabei ist."""
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _ok(_koalition_teilen(welt, koalition))
    assert welt.dokument.access_level(welt.bearbeiter_b) == "edit"
    KoalitionMitglied.objects.filter(organization=welt.a).delete()
    assert OrganizationShare.objects.exists()
    assert welt.dokument.access_level(welt.bearbeiter_b) == "none"
    assert not _sichtbar(welt.bearbeiter_b, welt.dokument)


def test_gesperrte_organisation_erfaehrt_keine_titel(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    welt.b.is_active = False
    welt.b.save()
    assert _ok(_koalition_teilen(welt, koalition))
    freigabe = OrganizationShare.objects.get()
    assert not Notification.objects.filter(metadata__organization_share_id=str(freigabe.pk)).exists()


def test_datenauskunft_mit_persoenlicher_ordnerfreigabe(welt: Welt) -> None:
    from apps.work.motions.models import DocumentFolder
    from apps.work.organization.export_service import dsgvo_export_service

    ordner = DocumentFolder.objects.create(organization=welt.a, name="Koalitionsvertrag", created_by=welt.autor)
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"folder": str(ordner.pk), "short_name": welt.b.slug, "person": welt.bearbeiter_b.user.email},
    )
    assert _ok(antwort), antwort.content
    daten = dsgvo_export_service.collect_user_data(
        user=welt.bearbeiter_b.user, membership=welt.bearbeiter_b, organization=welt.b
    )
    assert "Koalitionsvertrag" in str(daten)


# =============================================================================
# Live-Bearbeitung: Der Austritt wirkt sofort
# =============================================================================


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_endet_mit_dem_austritt(welt: Welt) -> None:
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert _ok(_koalition_teilen(welt, koalition))
    motion = welt.dokument

    async def lauf() -> None:
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")
        await extern.send_json_to(_yjs_save("<p>Live über die Koalition</p>"))
        assert (await extern.receive_json_from(timeout=5))["type"] == "yjs_saved"
        await database_sync_to_async(
            lambda: _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk)})
        )()
        await _wird_getrennt(extern)
        await extern.disconnect()

    asyncio.run(lauf())
    motion.refresh_from_db()
    assert "Live über die Koalition" in str(cast(Any, motion).get_content_decrypted())


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_endet_wenn_die_eigentuemerin_gesperrt_wird(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    motion = welt.dokument

    async def lauf() -> None:
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")

        def sperren() -> None:
            welt.a.is_active = False
            welt.a.save(update_fields=["is_active"])

        await database_sync_to_async(sperren)()
        await _wird_getrennt(extern)
        await extern.disconnect()

    asyncio.run(lauf())


@pytest.mark.django_db(transaction=True)
def test_live_bearbeitung_persoenlich_und_entzug(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    freigabe = OrganizationShare.objects.get()
    motion = welt.dokument

    async def lauf() -> None:
        extern = await _verbinden(welt.bearbeiter_b.user, motion, "edit")
        await database_sync_to_async(
            lambda: _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)})
        )()
        await _wird_getrennt(extern)
        await extern.disconnect()

    asyncio.run(lauf())
