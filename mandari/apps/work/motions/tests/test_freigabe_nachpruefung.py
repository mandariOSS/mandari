# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigaben an Organisationen, Personen und Koalitionen (Issue #582): Befunde der dritten Prüfrunde von #1807.

- Ordnerfreigaben geben an einem Dokument nie mehr, als die freigebende Person selbst sieht (auch bei Gästen, #1357).
- Drosseln zählen dauerhaft (Datenbank statt Cache), auch abgelehnte Befehle und entzogene Freigaben.
- Kein Befehl wird ohne den Eintrag im Protokoll der handelnden Organisation abgeschlossen; der Ersatzvermerk für eine
  persönliche Freigabe nennt weder die Person noch die Eigentümerin.
- Sperren in fester Reihenfolge (Koalition vor Freigabe, Organisationen vor Kettenköpfen), eindeutige Personensuche bei
  Altkonten, das Teilen-Formular behält Eingaben.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from apps.work.befehle.koalitionen import ZU_VIELE_EINLADUNGEN
from apps.work.befehle.organisationsfreigaben import (
    KOALITION_ODER_ORGANISATION,
    PERSON_LEER,
    PERSON_UNBEKANNT,
    ZU_VIELE,
    ZU_VIELE_SUCHEN,
)
from apps.work.faction import audit
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import organisationsfreigaben as dienst
from apps.work.motions.models import (
    DocumentFolder,
    FolderGuestShare,
    Freigabezaehler,
    Koalition,
    KoalitionMitglied,
    Motion,
    OrganizationShare,
)

from .test_freigabe_personen_koalitionen import (
    _einladen,
    _gruenden,
    _koalition_teilen,
    _mitteilungen,
    _person_teilen,
    _protokoll_ids,
    _sperren_aufzeichnen,
    _spiegel_scheitert,
    _verwaltung_c,
)
from .test_freigabe_stufen import Welt, _api, _client, _dokument, _mitglied, _ok, baue_welt

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def welt() -> Welt:
    return baue_welt()


def _teilen_mit_b(w: Welt, **inhalt: Any) -> Any:
    return _api(
        w.autor,
        "work.organization_share.create",
        {"document": str(w.dokument.pk), "short_name": w.b.slug, **inhalt},
    )


def _beitreten(w: Welt, koalition: Koalition) -> None:
    assert _ok(_einladen(w, koalition, w.b))
    assert _ok(_api(w.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))


def _rechte_entziehen(membership: Any) -> None:
    for rolle in membership.roles.all():
        rolle.permissions.clear()
    cache.clear()


# =============================================================================
# Ordnerdeckel: nie mehr, als die freigebende Person selbst sieht (Prüfbefund B1)
# =============================================================================


def _ordner_mit_fremdem_dokument(w: Welt) -> tuple[DocumentFolder, Motion]:
    """Ordner von A mit einem organisationsweiten Dokument des Vorsitzes (kein Entwurf)."""
    ordner = DocumentFolder.objects.create(organization=w.a, name="Alles", created_by=w.autor)
    dokument = _dokument(w.a, w.vorsitz_a, "Strategie", folder=ordner, status="internal_review")
    dokument.visibility = "organization"
    dokument.save()
    return ordner, dokument


def test_ordnerfreigabe_braucht_anzeigerecht(welt: Welt) -> None:
    """Wer Ordner verwalten, aber keine Dokumente sehen darf, teilt den Ordner nicht (Befehl und Seite)."""
    ordner, _ = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    antwort = _api(verwalter, "work.organization_share.create", {"folder": str(ordner.pk), "short_name": welt.b.slug})
    assert antwort.status_code == 403
    assert not OrganizationShare.objects.exists()
    # Die Seite zeigt kein Formular zum Teilen, Entziehen bleibt (auch fremde, ältere Freigaben des Ordners)
    adresse = reverse("work:folder_organisationen", kwargs={"org_slug": welt.a.slug, "folder_id": ordner.pk})
    client = _client(verwalter)
    seite = client.get(adresse)
    assert seite.status_code == 200
    assert 'data-testid="organisation-teilen-formular"' not in seite.content.decode()
    assert 'data-testid="ohne-anzeigerecht"' in seite.content.decode()
    antwort = _api(welt.autor, "work.organization_share.create", {"folder": str(ordner.pk), "short_name": welt.b.slug})
    assert _ok(antwort), antwort.content
    freigabe = OrganizationShare.objects.get()
    assert client.post(adresse, {"aktion": "entziehen", "share": str(freigabe.pk)}).status_code == 302
    assert not OrganizationShare.objects.exists()


def test_ordnerfreigabe_oeffnet_nichts_was_die_freigebende_person_nicht_sieht(welt: Welt) -> None:
    """
    Auch eine schon bestehende Ordnerfreigabe (vor der Regel angelegt oder das Recht später verloren) gibt an einem
    Dokument nichts, das die freigebende Person als aktives Mitglied nicht sieht, in Stufe und Listen. Ist sie kein
    aktives Mitglied mehr, gilt wie bisher Lesen.
    """
    ordner, dokument = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    assert dokument.access_level(verwalter) == "none"
    OrganizationShare.objects.create(
        organization=welt.a, folder=ordner, recipient=welt.b, level="edit", created_by=verwalter
    )
    assert dokument.access_level(welt.bearbeiter_b) == "none"
    assert dokument.pk not in set(Motion.shared_with(welt.bearbeiter_b).values_list("id", flat=True))

    # Gegenprobe: Die freigebende Person ist kein aktives Mitglied mehr
    verwalter.is_active = False
    verwalter.save()
    assert dokument.access_level(welt.bearbeiter_b) == "view"
    assert dokument.pk in set(Motion.shared_with(welt.bearbeiter_b).values_list("id", flat=True))


def test_gast_ordnerfreigabe_oeffnet_nichts_was_die_freigebende_person_nicht_sieht(welt: Welt) -> None:
    """Dieselbe Regel für Ordnerfreigaben an Gäste (#1357), in Stufe und Listen; Gegenprobe mit einer Person, die es sieht."""
    ordner, dokument = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    gast_ohne, gast_mit = _mitglied(welt.a, gast=True), _mitglied(welt.a, gast=True)
    FolderGuestShare.objects.create(folder=ordner, user=gast_ohne.user, level="view", created_by=verwalter.user)
    FolderGuestShare.objects.create(folder=ordner, user=gast_mit.user, level="edit", created_by=welt.autor.user)
    assert dokument.access_level(gast_ohne) == "none"
    assert dokument.pk not in set(cast(Any, Motion).visible_to(gast_ohne).values_list("id", flat=True))
    eigene = dokument.access_level(welt.autor, status_lock=False)
    assert eigene in ("view", "comment")
    assert dokument.access_level(gast_mit) == eigene
    assert dokument.pk in set(cast(Any, Motion).visible_to(gast_mit).values_list("id", flat=True))


# =============================================================================
# Drosseln zählen dauerhaft (4815271495, Prüfbefund B2)
# =============================================================================


def test_tagesgrenze_zaehlt_entzogene_freigaben(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Teilen, entziehen, wieder teilen: Die zweite neue Freigabe zählt, die Empfängerin bekommt keine zweite Mitteilung."""
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    assert _ok(_api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    cache.clear()
    antwort = _teilen_mit_b(welt)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()
    assert not OrganizationShare.objects.exists()
    assert len(_mitteilungen(welt.alles_b, "Dokument mit Ihrer Organisation geteilt")) <= 1


def test_tagesgrenze_zaehlt_freigaben_an_koalitionen(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    assert _ok(_koalition_teilen(welt, koalition))
    freigabe = OrganizationShare.objects.get()
    assert _ok(_api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    antwort = _koalition_teilen(welt, koalition)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()


def test_abgelehnte_personensuchen_zaehlen_dauerhaft(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Abgelehnte Suchen (422, zurückgerollt) zählen trotzdem, und ein geleerter Cache setzt nichts zurück."""
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 2)
    for nummer in range(2):
        antwort = _teilen_mit_b(welt, person=f"niemand-{nummer}@beispiel.example")
        assert PERSON_UNBEKANNT in antwort.content.decode()
        cache.clear()
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.PERSONENSUCHE).count() == 2
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert antwort.status_code == 422
    assert ZU_VIELE_SUCHEN in antwort.content.decode()
    assert not OrganizationShare.objects.exists()


def test_einladungsgrenze_zaehlt_dauerhaft(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "EINLADUNGEN_JE_TAG", 1)
    koalition = _gruenden(welt)
    cache.clear()
    antwort = _einladen(welt, koalition, welt.b)
    assert antwort.status_code == 422
    assert ZU_VIELE_EINLADUNGEN in antwort.content.decode()
    assert not KoalitionMitglied.objects.filter(organization=welt.b).exists()


def test_scheiternde_neue_freigabe_zaehlt_und_meldet_422(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Ist die gefundene Person beim Speichern kein Mitglied mehr (Wettlauf, hier nachgestellt), meldet der Befehl 422 wie
    ohne Treffer statt 500, und die Freigabe zählt trotzdem zur Tagesgrenze.
    """
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    monkeypatch.setattr(dienst, "person_in", lambda organisation, email: welt.gast_b)
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.NEUE_FREIGABE, schluessel=welt.a.pk).count() == 1
    antwort = _teilen_mit_b(welt)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()


def test_zaehler_vergessen_alte_eintraege(welt: Welt) -> None:
    """Zeilen älter als das längste Fenster fallen beim nächsten Zählen weg (keine wachsende Tabelle)."""
    import datetime as dt

    from django.utils import timezone

    alt = Freigabezaehler.objects.create(
        art=Freigabezaehler.EINLADUNG, schluessel=welt.a.pk, gezaehlt_am=timezone.now() - dt.timedelta(days=2)
    )
    assert not dienst.zu_viele_einladungen(welt.a)
    assert not Freigabezaehler.objects.filter(pk=alt.pk).exists()


# =============================================================================
# Pflichteintrag der handelnden Organisation (4815271469, 4815271460, 4815271464, 4815271486, 4815271489, B3)
# =============================================================================


def test_koalitionsbefehle_scheitern_ohne_eigenen_eintrag(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gründen, Beitreten, Ablehnen und Austreten schreiben nichts fest, wenn der eigene Eintrag scheitert (409)."""
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.a)
        assert _api(welt.vorsitz_a, "work.coalition.create", {"name": "Ampel"}).status_code == 409
        assert not Koalition.objects.exists()
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.b)
        for inhalt in ({"action": "decline"}, {}):
            antwort = _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk), **inhalt})
            assert antwort.status_code == 409
        assert _api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}).status_code == 409
        assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.EINGELADEN
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.b)
        antwort = _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk), "action": "leave"})
        assert antwort.status_code == 409
        assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.AKTIV


def test_entziehen_scheitert_ohne_eigenen_eintrag(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    vorher_b = _protokoll_ids(welt.b)
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code == 409
    assert OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    assert _protokoll_ids(welt.b) == vorher_b


@pytest.mark.parametrize("persoenlich", [True, False])
def test_entfernen_scheitert_ohne_eintrag_der_empfaengerin(
    welt: Welt, persoenlich: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die empfangende Organisation handelt: Ohne ihren eigenen Eintrag wird nichts entfernt, auch bei der Person."""
    assert _ok(_person_teilen(welt, welt.bearbeiter_b) if persoenlich else _teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    vorher_a = _protokoll_ids(welt.a)
    _spiegel_scheitert(monkeypatch, welt.b)
    wer = welt.bearbeiter_b if persoenlich else welt.alles_b
    assert _api(wer, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 409
    assert OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    assert _protokoll_ids(welt.a) == vorher_a


def test_vermerk_beim_entfernen_nennt_weder_person_noch_eigentuemerin(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Die Person entfernt eine persönliche Freigabe, der Eintrag bei A scheitert: Bei B stehen der eigene Eintrag und ein
    Vermerk, beide ohne Person (auch nicht als handelnde), ohne Kennung oder Namen von A und ohne IP-Adresse.
    """
    person = welt.bearbeiter_b
    assert _ok(_person_teilen(welt, person, "comment"))
    freigabe = OrganizationShare.objects.get()
    vorher_b = _protokoll_ids(welt.b)
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _ok(_api(person, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert not OrganizationShare.objects.exists()
    neu = list(FactionAuditLog.objects.filter(organization=welt.b).exclude(pk__in=vorher_b))
    assert sorted(e.object_repr for e in neu) == sorted([dienst.SPIEGEL_PERSOENLICH, audit.SPIEGEL_FEHLT])
    vermerk = next(e for e in neu if e.object_repr == audit.SPIEGEL_FEHLT)
    assert vermerk.changes == {"spiegel_fehlt_bei": "eigentuemerin", "grund": "von_der_person_entfernt"}
    for eintrag in neu:
        text = str(eintrag.changes)
        assert eintrag.membership_id is None
        assert not eintrag.actor_label
        assert eintrag.ip_address is None
        for verraeterisch in (str(welt.a.pk), welt.a.name, str(person.pk), str(person.user.pk), person.user.email):
            assert verraeterisch not in text


def test_vermerk_beim_entfernen_einer_organisationsfreigabe_nennt_die_eigentuemerin(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gegenprobe: Bei einer Freigabe an die ganze Organisation kennt B die Eigentümerin; der Vermerk nennt sie."""
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _ok(_api(welt.alles_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert any(
        e.object_repr == audit.SPIEGEL_FEHLT and e.changes.get("spiegel_fehlt_bei") == str(welt.a.pk)
        for e in FactionAuditLog.objects.filter(organization=welt.b)
    )


# =============================================================================
# Persönliche Freigabe ohne Rechte entfernen (4815271483)
# =============================================================================


def test_person_ohne_rechte_entfernt_ihre_persoenliche_freigabe(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    freigabe = OrganizationShare.objects.get()
    _rechte_entziehen(welt.bearbeiter_b)
    assert _ok(_api(welt.bearbeiter_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert not OrganizationShare.objects.exists()


def test_ohne_rechte_gibt_es_nur_die_eigene_persoenliche_freigabe(welt: Welt) -> None:
    """Ohne jedes Recht in B: fremde persönliche und Organisationsfreigaben sind unbekannt (404), nicht verboten (403)."""
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    assert _ok(_teilen_mit_b(welt))
    ohne = _mitglied(welt.b)
    for freigabe in OrganizationShare.objects.all():
        antwort = _api(ohne, "work.organization_share.decline", {"share": str(freigabe.pk)})
        assert antwort.status_code == 404
    assert OrganizationShare.objects.count() == 2


# =============================================================================
# Persönliche Freigabe ändern, wenn die Person inzwischen Gast ist (Prüfbefund B4)
# =============================================================================


def test_stufe_aendern_wenn_die_person_inzwischen_gast_ist(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "comment"))
    freigabe = OrganizationShare.objects.get()
    welt.bearbeiter_b.is_guest = True
    welt.bearbeiter_b.save()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "view"},
    )
    assert _ok(antwort), antwort.content
    freigabe.refresh_from_db()
    assert freigabe.level == "view"
    # Wirkung hat sie als Gast nicht
    assert welt.dokument.access_level(welt.bearbeiter_b) == "none"
    # Über die Adresse: dieselbe Freigabe, ebenfalls ohne Fehler
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    assert OrganizationShare.objects.get().level == "edit"


# =============================================================================
# Personensuche bei Altkonten (4815271496)
# =============================================================================


def _altkonten(w: Welt) -> tuple[Any, Any]:
    """Zwei Mitglieder von B mit Altkonten (ohne Blind-Index), deren Adressen sich nur in der Schreibweise unterscheiden."""
    erste, zweite = _mitglied(w.b, "motions.view"), _mitglied(w.b, "motions.view")
    with override_settings(FELDVERSCHLUESSELUNG=False):
        type(erste.user).objects.filter(pk=erste.user.pk).update(email="Paar.Rat@example.org", email_index=None)
        type(zweite.user).objects.filter(pk=zweite.user.pk).update(email="PAAR.rat@example.org", email_index=None)
    return erste, zweite


def test_personensuche_altkonten_nur_genau_oder_gar_nicht(welt: Welt) -> None:
    erste, zweite = _altkonten(welt)
    antwort = _teilen_mit_b(welt, person="paar.rat@example.org")
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert not OrganizationShare.objects.exists()
    assert _ok(_teilen_mit_b(welt, person="PAAR.rat@example.org", level="view"))
    assert OrganizationShare.objects.get().person_id == zweite.pk
    # Die genaue Schreibweise des ersten Kontos ändert nicht die Freigabe des zweiten, sie legt eine eigene an
    assert _ok(_teilen_mit_b(welt, person="Paar.Rat@example.org", level="edit"))
    assert OrganizationShare.objects.get(person=zweite).level == "view"
    assert OrganizationShare.objects.get(person=erste).level == "edit"


# =============================================================================
# Sperren in fester Reihenfolge (4815271473, 4815271477)
# =============================================================================


def test_entziehen_aendern_und_privat_sperren_die_koalition_vor_der_freigabe(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wie Beitritt und Austritt: erst die Koalition, dann die Freigabe (die Empfängerinnen ändern sich nicht mehr)."""
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)

    def reihenfolge(befehl: str, inhalt: dict[str, Any]) -> list[Any]:
        assert _ok(_koalition_teilen(welt, koalition, "comment"))
        freigabe = OrganizationShare.objects.get()
        with monkeypatch.context() as m:
            gesperrt = _sperren_aufzeichnen(m, Koalition, OrganizationShare)
            antwort = _api(welt.autor, befehl, {k: str(freigabe.pk) if v is None else v for k, v in inhalt.items()})
        assert _ok(antwort), antwort.content
        return gesperrt

    for befehl, inhalt in (
        ("work.organization_share.create", {"document": str(welt.dokument.pk), "share": None, "level": "view"}),
        ("work.organization_share.revoke", {"share": None}),
        ("work.document.share", {"document": str(welt.dokument.pk), "visibility": "private"}),
    ):
        gesperrt = reihenfolge(befehl, inhalt)
        assert Koalition in gesperrt and OrganizationShare in gesperrt, befehl
        assert gesperrt.index(Koalition) < gesperrt.index(OrganizationShare), befehl
        if befehl == "work.document.share":
            assert not OrganizationShare.objects.exists()
            welt.dokument.refresh_from_db()
            welt.dokument.visibility = "shared"
            welt.dokument.save()


def test_austritt_liest_die_nachfolge_unter_sperre(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Organisationen der Nachfolge sind gesperrt, bevor ihr Status zählt, und vor den Kettenköpfen."""
    from apps.common import audit_chain
    from apps.tenants.models import Organization

    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    # B ist länger dabei, aber gesperrt: Die Pflege geht an C
    Organization.objects.filter(pk=welt.b.pk).update(is_active=False)

    gesperrt = _sperren_aufzeichnen(monkeypatch, Koalition, Organization)
    original = audit_chain.lock_head

    def kopf(spec: Any, scope_id: Any) -> Any:
        if spec is audit_chain.FACTION:
            gesperrt.append("kopf")
        return original(spec, scope_id)

    monkeypatch.setattr(audit_chain, "lock_head", kopf)
    assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert gesperrt.index(Koalition) < gesperrt.index(Organization) < gesperrt.index("kopf")
    koalition.refresh_from_db()
    assert koalition.organization_id == welt.c.pk


# =============================================================================
# Personenbezogener Vertrag: Hash mit Schlüssel (4815271517)
# =============================================================================


def test_anlegen_hasht_den_inhalt_mit_schluessel(welt: Welt) -> None:
    from hub.commands.canonical import content_hash, keyed_content_hash

    inhalt = {
        "document": str(welt.dokument.pk),
        "short_name": welt.b.slug,
        "person": welt.bearbeiter_b.user.email,
        "level": "view",
    }
    antwort = _api(welt.autor, "work.organization_share.create", inhalt)
    assert _ok(antwort), antwort.content
    assert antwort.json()["content_hash"] == keyed_content_hash(inhalt)
    assert antwort.json()["content_hash"] != content_hash(inhalt)


# =============================================================================
# Teilen-Formular (4815271510, 4815271541)
# =============================================================================


def _adresse(w: Welt) -> str:
    return reverse("work:document_organisationen", kwargs={"org_slug": w.a.slug, "motion_id": w.dokument.pk})


def test_formular_lehnt_ein_personenfeld_aus_leerzeichen_ab(welt: Welt) -> None:
    client = _client(welt.autor)
    antwort = client.post(
        _adresse(welt), {"aktion": "anlegen", "short_name": welt.b.slug, "person": "   ", "level": "edit"}
    )
    assert antwort.status_code == 200
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == [PERSON_LEER]
    assert not OrganizationShare.objects.exists()
    # Ganz leer heißt: die ganze Organisation
    antwort = client.post(_adresse(welt), {"aktion": "anlegen", "short_name": welt.b.slug, "person": ""})
    assert antwort.status_code == 302
    freigabe = OrganizationShare.objects.get()
    assert freigabe.recipient_id == welt.b.pk
    assert freigabe.person_id is None


def test_formular_behaelt_eingaben_und_laesst_die_wahl_aufheben(welt: Welt) -> None:
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    client = _client(welt.autor)
    seite = client.get(_adresse(welt), {"q": "Beta Kreistag"}).content.decode()
    assert 'data-testid="treffer-keine"' in seite
    antwort = client.post(
        _adresse(welt),
        {
            "aktion": "anlegen",
            "q": "Beta Kreistag",
            "organization": str(welt.b.pk),
            "coalition": str(koalition.pk),
            "level": "comment",
            "expires_on": "2099-12-31",
        },
    )
    assert antwort.status_code == 200
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == [KOALITION_ODER_ORGANISATION]
    text = antwort.content.decode()
    assert f'name="organization" value="{welt.b.pk}" checked' in text
    assert f'value="{koalition.pk}" selected' in text
    assert 'name="level" value="comment" checked' in text
    assert 'value="2099-12-31"' in text
    assert not OrganizationShare.objects.exists()
    # „Keine“ hebt die Wahl des Treffers auf: dann geht die Freigabe an die Koalition
    antwort = client.post(
        _adresse(welt),
        {"aktion": "anlegen", "q": "Beta Kreistag", "organization": "", "coalition": str(koalition.pk)},
    )
    assert antwort.status_code == 302
    assert OrganizationShare.objects.get().koalition_id == koalition.pk


def test_nachfolge_wartet_nicht_auf_gerade_gesperrte_organisationen(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Ist die Zeile einer Organisation gerade gesperrt (hier nachgestellt: ``SKIP LOCKED`` liefert sie nicht), kommt sie
    nach den bestätigt aktiven; ist sie die einzige, übernimmt sie trotzdem (die Koalition endet nie deshalb).
    """
    from apps.tenants.models import Organization

    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    original = Organization.objects.select_for_update

    def ohne_b(**optionen: Any) -> Any:
        assert optionen.get("skip_locked") is True
        return original(**optionen).exclude(pk=welt.b.pk)

    monkeypatch.setattr(Organization.objects, "select_for_update", ohne_b)
    # B ist länger dabei, aber gerade gesperrt: C (bestätigt aktiv) übernimmt
    assert dienst.nachfolge(koalition, welt.a, sperren=True) == welt.c
    # Nur B bleibt: B übernimmt
    assert dienst.nachfolge(koalition, welt.a, entfallend=[welt.c.pk], sperren=True) == welt.b
