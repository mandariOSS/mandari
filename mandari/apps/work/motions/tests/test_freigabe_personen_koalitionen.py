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
import datetime as dt
from typing import Any, cast

import pytest
from channels.db import database_sync_to_async
from django.core.cache import cache
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone

from apps.work.befehle.koalitionen import (
    INZWISCHEN_BEIGETRETEN,
    KEIN_MITGLIED,
    KEINE_EINLADUNG,
    NOCH_NICHT_BEIGETRETEN,
    SCHON_EINGELADEN,
    SCHON_MITGLIED,
)
from apps.work.befehle.organisationsfreigaben import (
    ABLAUF_VERGANGEN,
    KOALITION_UNBEKANNT,
    PERSON_UNBEKANNT,
    PRIVAT_BESTAETIGEN,
    ZU_VIELE,
    ZU_VIELE_SUCHEN,
)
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


def _protokolliert(org: Any, aktion: str, *, ausser: Any = (), **erwartet: Any) -> bool:
    """
    Gibt es im Prüfprotokoll von ``org`` einen Eintrag ``aktion`` mit diesen Angaben (verschlüsselt, also in Python),
    der nicht schon unter den Kennungen ``ausser`` stand?
    """
    return any(
        all(str(eintrag.changes.get(k)) == str(v) for k, v in erwartet.items())
        for eintrag in FactionAuditLog.objects.filter(organization=org, action=aktion).exclude(pk__in=list(ausser))
    )


def _protokoll_ids(org: Any) -> set[Any]:
    return set(FactionAuditLog.objects.filter(organization=org).values_list("pk", flat=True))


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
    # Protokoll: bei A mit Kennung der Person; bei B nur, dass ein Mitglied eine persönliche Freigabe bekommen hat
    assert _protokolliert(welt.a, "create", person=welt.bearbeiter_b.pk, stufe="comment")
    eintrag = FactionAuditLog.objects.get(organization=welt.b, action="create")
    assert eintrag.object_repr == dienst.SPIEGEL_PERSOENLICH
    assert eintrag.changes == {"stufe": "comment"}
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

    vorher_a, vorher_b = _protokoll_ids(welt.a), _protokoll_ids(welt.b)
    assert _ok(_koalition_teilen(welt, koalition, "comment"))
    freigabe = OrganizationShare.objects.get()
    # Neue Einträge (die Einladung steht schon mit derselben Koalition und Absenderin im Protokoll von B)
    assert _protokolliert(welt.a, "create", ausser=vorher_a, koalition=koalition.pk, stufe="comment")
    assert _protokolliert(welt.b, "create", ausser=vorher_b, koalition=koalition.pk, von=welt.a.name)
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


def _suchen_aufzeichnen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Zeichnet jede Personensuche, jede gezählte Suche und jeden Blick in die eigenen Freigaben auf."""
    aufrufe: list[str] = []
    for name in ("person_in", "personensuche_gedrosselt", "persoenliche_freigabe"):
        original = getattr(dienst, name)

        def spion(*args: Any, _name: str = name, _original: Any = original, **kwargs: Any) -> Any:
            aufrufe.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(dienst, name, spion)
    return aufrufe


@pytest.mark.parametrize("email", ["niemand@beispiel.example", "mitglied"])
def test_personensuche_erst_nach_allen_anderen_pruefungen(
    welt: Welt, email: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Ein vergangenes Ablaufdatum und ein privates Dokument ohne Bestätigung melden sich mit demselben Satz, ob die Adresse
    Mitglied ist oder nicht, ohne Suche und ohne verbrauchtes Suchbudget (keine Ausforschung).
    """
    aufrufe = _suchen_aufzeichnen(monkeypatch)
    adresse = welt.bearbeiter_b.user.email if email == "mitglied" else email
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": adresse, "expires_on": "2000-01-01"},
    )
    assert antwort.status_code == 422
    assert antwort.json()["detail"] == ABLAUF_VERGANGEN
    welt.dokument.visibility = "private"
    welt.dokument.save()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": adresse},
    )
    assert antwort.status_code == 422
    assert antwort.json()["detail"] == PRIVAT_BESTAETIGEN
    assert aufrufe == []
    assert cache.get(f"work:freigabe-person:{welt.autor.user_id}") is None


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


def test_loeschen_bevorzugt_eine_aktive_organisation(welt: Welt) -> None:
    """B ist am längsten dabei, aber gesperrt: Die Pflege geht an C (wie beim Austritt, Entscheidung 06.12.2026)."""
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    welt.b.is_active = False
    welt.b.save()
    welt.a.delete()
    koalition = Koalition.objects.get()
    assert koalition.organization_id == welt.c.pk
    assert koalition.name == "Ampel im Rat"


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
    from apps.work.organization.export_service import NO_ACCESS_FOLDER, dsgvo_export_service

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

    # Abgelaufen: Art und Zeitpunkt bleiben, der Ordnername nicht; die Eigentümerin sieht ihren Vermerk unverändert
    OrganizationShare.objects.update(expires_at=timezone.now() - dt.timedelta(days=1))
    daten = dsgvo_export_service.collect_user_data(
        user=welt.bearbeiter_b.user, membership=welt.bearbeiter_b, organization=welt.b
    )
    vermerke = [v for v in daten["vermerke"] if v["action"] == "Von einer anderen Organisation für Sie freigegeben"]
    assert [v["object"] for v in vermerke] == [NO_ACCESS_FOLDER]
    assert vermerke[0]["at"]
    # Die damals zugestellte Mitteilung gehört zur Auskunft, die Vermerke nennen den Ordner nicht mehr
    assert "Koalitionsvertrag" not in str(daten["vermerke"])
    eigene = dsgvo_export_service.collect_user_data(user=welt.autor.user, membership=welt.autor, organization=welt.a)
    assert any(
        v["object"].startswith("Koalitionsvertrag an ")
        for v in eigene["vermerke"]
        if v["action"] == "Mit einer anderen Organisation geteilt"
    )


# =============================================================================
# Befunde der Prüfung von #1807: Datenschutz, Wettläufe, Sammellöschung
# =============================================================================


def test_persoenliche_freigabe_im_protokoll_der_empfaengerin_ohne_person(welt: Welt) -> None:
    """
    Anlegen, Ändern (über die Kennung und über die Adresse), Entfernen durch die Person und Entziehen: Das Protokoll von
    B nennt weder die Person noch den Titel, die Eigentümerin oder die handelnde Person; A behält die Kennung.
    """
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    freigabe = OrganizationShare.objects.get()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "view"},
    )
    assert _ok(antwort)
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "comment", allow_download=False))
    assert _ok(_api(welt.bearbeiter_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    erneut = OrganizationShare.objects.get()
    assert _ok(_api(welt.autor, "work.organization_share.revoke", {"share": str(erneut.pk)}))

    eintraege = list(FactionAuditLog.objects.filter(organization=welt.b).order_by("created_at", "seq"))
    assert [e.action for e in eintraege] == ["create", "update", "update", "delete", "create", "delete"]
    for eintrag in eintraege:
        text = f"{eintrag.changes} {eintrag.object_repr} {eintrag.actor_label}"
        assert eintrag.object_repr == dienst.SPIEGEL_PERSOENLICH
        assert set(eintrag.changes) <= {"stufe", "grund"}
        assert eintrag.membership_id is None and eintrag.membership_ref is None
        assert not eintrag.actor_label and not eintrag.ip_address
        for verraeterisch in (
            str(welt.bearbeiter_b.pk),
            welt.bearbeiter_b.user.get_display_name(),
            "Radweg",
            welt.a.name,
        ):
            assert verraeterisch not in text
    assert [e.changes.get("grund") for e in eintraege if e.action == "delete"] == [
        "von_der_person_entfernt",
        "entzogen",
    ]
    # Die Eigentümerin protokolliert die Person mit Kennung
    assert _protokolliert(welt.a, "update", person=welt.bearbeiter_b.pk, stufe="comment")
    assert _protokolliert(welt.a, "delete", person=welt.bearbeiter_b.pk, entfernt_von="Person")


@pytest.mark.parametrize("ziel", ["dokument", "ordner"])
@pytest.mark.parametrize("mit_zugang", [False, True])
def test_vertretung_erfaehrt_persoenliche_freigabe_nur_mit_zugang(welt: Welt, ziel: str, mit_zugang: bool) -> None:
    """Die Vertretung der Person erhält die Mitteilung samt Titel nur, wenn sie Dokument bzw. Ordner selbst öffnet."""
    from apps.work.motions.models import DocumentFolder
    from apps.work.organization.models import MemberAbsence

    heute = timezone.localdate()
    MemberAbsence.objects.create(
        organization=welt.b,
        membership=welt.bearbeiter_b,
        start_date=heute - dt.timedelta(days=1),
        end_date=heute + dt.timedelta(days=1),
        deputy=welt.leser_b,
        notify_deputy=True,
    )
    if ziel == "dokument":
        inhalt = {"document": str(welt.dokument.pk)}
    else:
        ordner = DocumentFolder.objects.create(organization=welt.a, name="Koalitionsvertrag", created_by=welt.autor)
        inhalt = {"folder": str(ordner.pk)}
    if mit_zugang:
        # Die ganze Organisation B liest mit, also auch die Vertretung
        antwort = _api(welt.autor, "work.organization_share.create", {**inhalt, "short_name": welt.b.slug})
        assert _ok(antwort), antwort.content
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {**inhalt, "short_name": welt.b.slug, "person": welt.bearbeiter_b.user.email},
    )
    assert _ok(antwort), antwort.content
    freigabe = OrganizationShare.objects.get(person=welt.bearbeiter_b)
    mitteilungen = Notification.objects.filter(metadata__organization_share_id=str(freigabe.pk))
    assert mitteilungen.filter(recipient=welt.bearbeiter_b).exists()
    assert mitteilungen.filter(recipient=welt.leser_b).exists() is mit_zugang


def test_ablehnen_beendet_keine_inzwischen_angenommene_mitgliedschaft(welt: Welt) -> None:
    """„Ablehnen“ in einem alten Fenster, nachdem die Einladung in einem anderen angenommen wurde: nichts ändert sich."""
    from django.contrib.messages import get_messages

    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    adresse_b = reverse("work:organisationsfreigaben", kwargs={"org_slug": welt.b.slug})
    altes_fenster = _client(welt.alles_b)
    assert "koalition_ablehnen" in altes_fenster.get(adresse_b + "?reiter=koalitionen").content.decode()
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    dokument_b = _dokument(welt.b, welt.alles_b, "Haushalt")
    antwort = _api(
        welt.alles_b,
        "work.organization_share.create",
        {"document": str(dokument_b.pk), "coalition": str(koalition.pk)},
    )
    assert _ok(antwort)

    antwort = altes_fenster.post(adresse_b, {"aktion": "koalition_ablehnen", "coalition": str(koalition.pk)})
    assert antwort.status_code == 302
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == [INZWISCHEN_BEIGETRETEN]
    assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.AKTIV
    assert OrganizationShare.objects.filter(organization=welt.b, koalition=koalition).exists()
    assert not _protokolliert(welt.a, "delete", abgelehnt=welt.b.name)

    # Umgekehrt: „Austreten“ lehnt keine offene Einladung ab; ohne ``action`` bleibt alles wie bisher
    assert _ok(_einladen(welt, koalition, welt.c))
    verwaltung_c = _verwaltung_c(welt)
    antwort = _api(verwaltung_c, "work.coalition.leave", {"coalition": str(koalition.pk), "action": "leave"})
    assert antwort.status_code == 422 and antwort.json()["detail"] == NOCH_NICHT_BEIGETRETEN
    assert KoalitionMitglied.objects.get(organization=welt.c).status == KoalitionMitglied.EINGELADEN
    antwort = _api(verwaltung_c, "work.coalition.leave", {"coalition": str(koalition.pk), "action": "decline"})
    assert _ok(antwort)
    assert not KoalitionMitglied.objects.filter(organization=welt.c).exists()
    antwort = _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk), "action": "leave"})
    assert _ok(antwort)
    assert not KoalitionMitglied.objects.filter(organization=welt.b).exists()


def test_koalitionsfreigabe_nach_gleichzeitigem_austritt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Wie in PostgreSQL nach dem Warten auf die Sperre: Die Koalition kommt zurück, obwohl der Austritt von A inzwischen
    abgeschlossen ist. Die Mitgliedschaft wird neu gelesen, die Freigabe nicht angelegt.
    """
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    original = QuerySet.first

    def first(self: Any) -> Any:
        ergebnis = original(self)
        if self.model is Koalition and self.query.select_for_update and ergebnis is not None:
            KoalitionMitglied.objects.filter(koalition=ergebnis, organization=welt.a).delete()
        return ergebnis

    monkeypatch.setattr(QuerySet, "first", first)
    antwort = _koalition_teilen(welt, koalition)
    assert antwort.status_code == 422
    assert antwort.json()["detail"] == KOALITION_UNBEKANNT
    assert not OrganizationShare.objects.exists()


def test_tageslimit_bremst_keine_aenderung_einer_persoenlichen_freigabe(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Am Tageslimit ändert Teilen mit derselben Adresse die bestehende Freigabe, ohne Suche unter den Mitgliedern; neue
    bleiben gesperrt. Jede Anfrage mit Adresse zählt zur Drossel.
    """
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    aufrufe = _suchen_aufzeichnen(monkeypatch)
    antwort = _person_teilen(welt, welt.bearbeiter_b, "view")
    assert _ok(antwort), antwort.content
    assert OrganizationShare.objects.get().level == "view"
    assert aufrufe == ["personensuche_gedrosselt", "persoenliche_freigabe"]
    # Eine andere Adresse wäre eine neue Freigabe: Tageslimit, ohne Suche (verrät nichts über die Mitgliedschaft)
    for adresse in (welt.kommentierer_b.user.email, "niemand@beispiel.example"):
        antwort = _api(
            welt.autor,
            "work.organization_share.create",
            {"document": str(welt.dokument.pk), "short_name": welt.b.slug, "person": adresse},
        )
        assert antwort.status_code == 422
        assert antwort.json()["detail"] == ZU_VIELE
    assert "person_in" not in aufrufe
    assert aufrufe.count("personensuche_gedrosselt") == 3
    assert OrganizationShare.objects.count() == 1


def test_bestehende_persoenliche_freigabe_ueber_die_adresse_nur_im_suchbudget(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Ist das Suchbudget verbraucht, ändert auch die Adresse einer bestehenden Freigabe nichts (sonst ließe sich ungedrosselt
    raten, ob eine Adresse zu einer Person gehört, mit der man teilt); über die Kennung bleibt Ändern möglich.
    """
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    freigabe = OrganizationShare.objects.get()
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 1)
    antwort = _person_teilen(welt, welt.bearbeiter_b, "view")
    assert antwort.status_code == 422
    assert antwort.json()["detail"] == ZU_VIELE_SUCHEN
    freigabe.refresh_from_db()
    assert freigabe.level == "edit"
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "view"},
    )
    assert _ok(antwort)
    freigabe.refresh_from_db()
    assert freigabe.level == "view"


def test_annehmen_und_ablehnen_sperren_in_derselben_reihenfolge(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Erst die Koalition, dann die Mitgliedschaft: keine Verklemmung, wenn zugleich angenommen und abgelehnt wird."""
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_einladen(welt, koalition, welt.c))
    gesperrt: list[Any] = []
    original = QuerySet.select_for_update

    def aufzeichnen(self: Any, *args: Any, **kwargs: Any) -> Any:
        if self.model in (Koalition, KoalitionMitglied):
            gesperrt.append(self.model)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", aufzeichnen)
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    assert gesperrt == [Koalition, KoalitionMitglied]
    gesperrt.clear()
    antwort = _api(_verwaltung_c(welt), "work.coalition.leave", {"coalition": str(koalition.pk), "action": "decline"})
    assert _ok(antwort)
    assert gesperrt == [Koalition, KoalitionMitglied]


@pytest.mark.parametrize("mit_c", [False, True])
def test_sammelloeschung_uebergibt_nie_an_eine_mitgeloeschte_organisation(welt: Welt, mit_c: bool) -> None:
    """A und B werden zusammen gelöscht: Die Pflege geht an C oder, ohne weiteres Mitglied, endet die Koalition."""
    from apps.tenants.models import Organization

    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    if mit_c:
        verwaltung_c = _verwaltung_c(welt)
        assert _ok(_einladen(welt, koalition, welt.c))
        assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    Organization.objects.filter(pk__in=[welt.a.pk, welt.b.pk]).delete()
    if not mit_c:
        assert not Koalition.objects.exists()
        return
    koalition = Koalition.objects.get()
    assert koalition.organization_id == welt.c.pk
    assert koalition.name == "Ampel im Rat"
    assert list(koalition.mitglieder.values_list("organization_id", flat=True)) == [welt.c.pk]


def test_loeschen_sperrt_die_koalition(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Auswahl und Übergabe beim Löschen unter der Sperre der Koalition, wie beim Austritt (SQLite ohne Wirkung)."""
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    gesperrt: list[Any] = []
    original = QuerySet.select_for_update

    def aufzeichnen(self: Any, *args: Any, **kwargs: Any) -> Any:
        if self.model is Koalition:
            gesperrt.append(self.model)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", aufzeichnen)
    welt.a.delete()
    assert gesperrt
    assert Koalition.objects.get().organization_id == welt.b.pk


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
