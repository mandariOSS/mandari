# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen speichern Einzelrechte des Katalogs (Issue #775, ADR „Rechte mit Geltungsbereich“).

- Bestand: Eine Rolle ohne gespeicherte Rechte verhält sich wie bisher; das Speichern derselben Rechte ändert nichts.
- Älteres Image oder Skript: Ändert jemand nur die Häkchen, gilt das Häkchen (``katalog.abgeglichen``).
- Suche in der Datenbank und geladene Rolle beantworten für jedes Recht dieselbe Frage gleich.
- Ein Einzelrecht wirkt einzeln, in der Oberfläche wie über die Befehle.
- Früher zugewiesene Rollen werden deaktiviert statt gelöscht und lassen sich reaktivieren.
"""

from __future__ import annotations

import json
import random
import uuid
from datetime import timedelta
from typing import Any, cast

import pytest
from django.test import Client
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session.befehle import rollen as r
from apps.session.models import (
    SessionAuditLog,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.permissions import role_permissions
from apps.session.rechte import katalog
from apps.session.rechte.pruefung import Zugriff
from apps.session.rechte.rollen import rolle_mit_recht_q, rollen_mit_recht_q
from apps.session.services import role_service

HAEKCHEN = [feld.name for feld in SessionRole._meta.concrete_fields if feld.name.startswith("can_")]

#: Rechte je Häkchen. Kommt ein Recht aus einer vorhandenen Funktion dazu (etwa ein abgetrenntes Einzelrecht), haben es
#: Rollen mit gespeicherten Rechten noch nicht: Dann braucht es eine Datenmigration, die es ihnen gibt. Dieser Stand
#: ändert sich erst zusammen mit ihr.
RECHTE_JE_HAEKCHEN = {
    "access_api": 1,
    "access_oparl_api": 1,
    "approve_papers": 2,
    "approve_protocols": 3,
    "conduct_meetings": 1,
    "create_meetings": 1,
    "create_papers": 1,
    "create_protocols": 1,
    "delete_meetings": 1,
    "delete_papers": 1,
    "edit_meetings": 11,
    "edit_papers": 3,
    "edit_protocols": 1,
    "export_audit_log": 1,
    "manage_allowances": 6,
    "manage_attendance": 1,
    "manage_devices": 1,
    "manage_organizations": 2,
    "manage_settings": 5,
    "manage_users": 3,
    "process_applications": 3,
    "view_applications": 1,
    "view_audit_log": 1,
    "view_dashboard": 1,
    "view_meetings": 6,
    "view_non_public_meetings": 2,
    "view_non_public_papers": 1,
    "view_papers": 2,
    "view_protocols": 1,
}


# =============================================================================
# Katalog und Abgleich (ohne Datenbank)
# =============================================================================


def test_neues_einzelrecht_braucht_eine_datenmigration() -> None:
    assert {name: len(katalog.rechte_aus_haekchen([name])) for name in katalog.LEITRECHTE} == RECHTE_JE_HAEKCHEN


def test_matrix_zeigt_nur_rechte_mit_funktion() -> None:
    gezeigt = {recht.kennung for zeile in role_service.matrix() for recht in zeile.rechte}
    assert gezeigt == {recht.kennung for recht in katalog.RECHTE if recht.herkunft} - katalog.OHNE_WIRKUNG
    assert "tagesordnung.freigeben" not in gezeigt and "einstellung.oparl_lesen" not in gezeigt


@pytest.mark.parametrize(
    ("gespeichert", "haekchen", "erwartet"),
    [
        # Nichts gespeichert: alle Rechte der Häkchen
        (None, {"approve_papers"}, {"vorlage.freigeben", "vorlage.zurueckweisen"}),
        # Einzelrechte ohne Leitrecht: das Häkchen fehlt zu Recht
        (["vorlage.zurueckweisen"], set(), {"vorlage.zurueckweisen"}),
        (["vorlage.freigeben"], {"approve_papers"}, {"vorlage.freigeben"}),
        # Häkchen auf einem anderen Weg gesetzt: alle seine Rechte
        (["vorlage.sehen"], {"approve_papers"}, {"vorlage.freigeben", "vorlage.zurueckweisen"}),
        # Häkchen auf einem anderen Weg entfernt: keines davon
        (["vorlage.freigeben", "vorlage.zurueckweisen"], set(), set()),
        # Unbekanntes in der Datenbank gewährt nichts
        (["vorlage.fliegen"], set(), set()),
    ],
)
def test_abgleich_bei_widerspruch_gilt_das_haekchen(
    gespeichert: list[str] | None, haekchen: set[str], erwartet: set[str]
) -> None:
    ergebnis = katalog.abgeglichen(gespeichert, haekchen)
    assert ergebnis - {"vorlage.sehen", "vorlage.mitzeichnen"} == erwartet


def test_bisheriger_name_nur_mit_seinem_leitrecht() -> None:
    """„Vorlagen freigeben“ (``approve_papers``) steht für das Freigeben, nicht für das Zurückweisen."""
    nur_zurueckweisen = Zugriff({"vorlage.zurueckweisen"})
    assert "vorlage.zurueckweisen" in nur_zurueckweisen and "approve_papers" not in nur_zurueckweisen
    nur_freigeben = Zugriff({"vorlage.freigeben"})
    assert "approve_papers" in nur_freigeben and "vorlage.zurueckweisen" not in nur_freigeben
    # Ein bisheriger Name allein (Skript, Test) meint alle seine Rechte
    assert {"vorlage.freigeben", "vorlage.zurueckweisen"} <= Zugriff({"approve_papers"})


# =============================================================================
# Bestand und Suche
# =============================================================================


@pytest.fixture
def tenant(db: Any) -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Matrix", slug="stadt-matrix", hub_events="aktiv")


def _rolle(tenant: SessionTenant, *rechte: str, admin: bool = False, **felder: Any) -> SessionRole:
    """Rolle mit genau diesen Einzelrechten."""
    rolle = SessionRole(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", is_admin=admin, **felder)
    for feld in HAEKCHEN:
        setattr(rolle, feld, False)
    katalog.rechte_setzen(rolle, rechte)
    rolle.save()
    return rolle


def _konto(tenant: SessionTenant, *rollen: SessionRole) -> SessionUser:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.set(rollen)
    return SessionUser.objects.prefetch_related("roles").get(pk=konto.pk)


def _client(konto: SessionUser) -> Client:
    client = Client()
    client.force_login(konto.user)
    return client


def _befehl(konto: SessionUser, name: str, inhalt: dict[str, Any]) -> Any:
    return _client(konto).post(
        f"/api/mandari/v1/session/{konto.tenant.slug}/befehle/{name}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def test_speichern_derselben_rechte_aendert_nichts(tenant: SessionTenant) -> None:
    """Jede Standardrolle behält beim ersten Speichern in der Matrix Rechte und Häkchen."""
    for schluessel, rolle in SessionRole.create_default_roles(tenant).items():
        vorher = role_permissions(_konto(tenant, rolle))
        haekchen = katalog.haekchen_der_rolle(rolle)
        assert rolle.rechte is None
        katalog.rechte_setzen(rolle, katalog.vergebene_rechte(rolle))
        rolle.save()
        rolle = SessionRole.objects.get(pk=rolle.pk)
        assert rolle.rechte is not None and katalog.haekchen_der_rolle(rolle) == haekchen, schluessel
        assert role_permissions(_konto(tenant, rolle)) == vorher, schluessel


def test_aelteres_image_aendert_nur_haekchen(tenant: SessionTenant) -> None:
    rolle = _rolle(tenant, "vorlage.sehen", "vorlage.freigeben")
    SessionRole.objects.filter(pk=rolle.pk).update(can_approve_papers=False, can_edit_meetings=True)
    rolle.refresh_from_db()
    rechte = katalog.rechte_der_rolle(rolle)
    assert "vorlage.freigeben" not in rechte
    assert katalog.rechte_aus_haekchen(["edit_meetings"]) <= rechte
    assert "vorlage.sehen" in rechte and "vorlage.mitzeichnen" not in rechte


def test_suche_und_geladene_rolle_stimmen_ueberein(tenant: SessionTenant) -> None:
    """``rollen_mit_recht_q`` findet genau die Rollen, denen ``rechte_der_rolle`` das Recht gibt."""
    zufall = random.Random(775)
    alle = [recht.kennung for recht in katalog.RECHTE]
    rollen = [_rolle(tenant, *[k for k in alle if zufall.random() < 0.3]) for _ in range(12)]
    rollen += [
        _rolle(tenant, admin=True),
        _rolle(tenant, "pruefprotokoll.sehen", admin=True),
        _rolle(tenant, *alle, is_active=False),
        _rolle(tenant, admin=True, is_active=False),
    ]
    # Bestand ohne gespeicherte Rechte und Widersprüche durch ein älteres Image
    rollen += list(SessionRole.create_default_roles(tenant).values())
    for rolle in rollen[:6]:
        SessionRole.objects.filter(pk=rolle.pk).update(
            **{feld: zufall.random() < 0.5 for feld in zufall.sample(HAEKCHEN, 8)}
        )
    geladen = {rolle.pk: katalog.rechte_der_rolle(rolle) for rolle in SessionRole.objects.filter(tenant=tenant)}
    assert len(geladen) == len(rollen)
    for recht in alle:
        gefunden = set(
            SessionRole.objects.filter(rollen_mit_recht_q(recht), tenant=tenant).values_list("pk", flat=True)
        )
        assert gefunden == {pk for pk, rechte in geladen.items() if recht in rechte}, recht


def test_suche_nach_personen(tenant: SessionTenant) -> None:
    zurueckweisend = _konto(tenant, _rolle(tenant, "vorlage.zurueckweisen"))
    freigebend = _konto(tenant, _rolle(tenant, "vorlage.freigeben"))
    ruhend = _konto(tenant, _rolle(tenant, "vorlage.freigeben", is_active=False))
    treffer = set(SessionUser.objects.filter(rolle_mit_recht_q("vorlage.freigeben")).values_list("pk", flat=True))
    assert freigebend.pk in treffer and not treffer & {zurueckweisend.pk, ruhend.pk}
    assert role_permissions(ruhend) == set()


# =============================================================================
# Einzelrechte wirken einzeln
# =============================================================================


@pytest.fixture
def gremium(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Rat")


@pytest.fixture
def sitzung(tenant: SessionTenant, gremium: SessionOrganization) -> SessionMeeting:
    return SessionMeeting.objects.create(
        tenant=tenant,
        organization=gremium,
        name="Sitzung des Rates",
        start=timezone.now() + timedelta(days=30),
        is_public=True,
        meeting_state="scheduled",
    )


def test_tagesordnung_ohne_ladung_und_absage(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    """Wer nur die Tagesordnung bearbeitet, lädt nicht, ändert die Sitzung nicht und sagt sie nicht ab."""
    konto = _konto(tenant, _rolle(tenant, "uebersicht.sehen", "sitzung.sehen", "tagesordnung.bearbeiten"))
    client = _client(konto)
    basis = f"/session/{tenant.slug}/meetings/{sitzung.pk}"
    seite = client.get(f"{basis}/")
    assert seite.status_code == 200 and seite.context["agenda_can_edit"] is True
    html = seite.content.decode()
    assert f'href="{basis}/invitation/"' not in html and f'href="{basis}/edit/"' not in html
    assert client.get(f"{basis}/invitation/").status_code == 403
    assert client.get(f"{basis}/edit/").status_code == 403
    antwort = _befehl(konto, "session.agendaitem.create", {"meeting": str(sitzung.pk), "name": "Haushalt"})
    assert antwort.status_code == 201, antwort.content


def test_absage_braucht_das_recht_dazu(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    ohne = _konto(tenant, _rolle(tenant, "sitzung.sehen", "sitzung.bearbeiten"))
    mit = _konto(tenant, _rolle(tenant, "sitzung.sehen", "sitzung.bearbeiten", "sitzung.absagen"))
    absage = {"meeting": str(sitzung.pk), "cancelled": True, "cancellation_reason": "Keine Punkte"}
    assert _befehl(ohne, "session.meeting.update", {"meeting": str(sitzung.pk), "room": "Saal 2"}).status_code == 201
    antwort = _befehl(ohne, "session.meeting.update", absage)
    assert antwort.status_code == 403 and "absagen" in antwort.json()["detail"]
    sitzung.refresh_from_db()
    assert not sitzung.is_cancelled and sitzung.room == "Saal 2"
    assert _befehl(mit, "session.meeting.update", absage).status_code == 201
    # Auch die Rücknahme der Absage; andere Angaben einer abgesagten Sitzung bleiben änderbar
    zurueck = _befehl(ohne, "session.meeting.update", {"meeting": str(sitzung.pk), "cancelled": False})
    assert zurueck.status_code == 403
    assert _befehl(ohne, "session.meeting.update", {"meeting": str(sitzung.pk), "room": "Saal 3"}).status_code == 201


def test_ruecknahme_einer_vorlage_braucht_das_recht_dazu(tenant: SessionTenant, gremium: SessionOrganization) -> None:
    vorlage = SessionPaper.objects.create(
        tenant=tenant, name="Radweg", paper_type="proposal", main_organization=gremium, status="approved"
    )
    ohne = _konto(tenant, _rolle(tenant, "vorlage.sehen", "vorlage.bearbeiten"))
    mit = _konto(tenant, _rolle(tenant, "vorlage.sehen", "vorlage.bearbeiten", "vorlage.zurueckziehen"))
    ruecknahme = {"paper": str(vorlage.pk), "status": "withdrawn"}
    assert _befehl(ohne, "session.paper.update", {"paper": str(vorlage.pk), "status": "approved"}).status_code == 201
    assert _befehl(ohne, "session.paper.update", ruecknahme).status_code == 403
    assert _befehl(mit, "session.paper.update", ruecknahme).status_code == 201
    assert _befehl(ohne, "session.paper.update", {"paper": str(vorlage.pk), "status": "draft"}).status_code == 403


def test_zurueckweisen_ohne_freigeben(tenant: SessionTenant, gremium: SessionOrganization) -> None:
    vorlage = SessionPaper.objects.create(
        tenant=tenant, name="Radweg", paper_type="proposal", main_organization=gremium, status="review"
    )
    konto = _konto(tenant, _rolle(tenant, "vorlage.sehen", "vorlage.zurueckweisen"))
    client = _client(konto)
    html = client.get(f"/session/{tenant.slug}/papers/{vorlage.pk}/").content.decode()
    assert "Zurückweisen" in html and "/workflow/approve/" not in html
    assert client.post(f"/session/{tenant.slug}/papers/{vorlage.pk}/workflow/approve/").status_code == 403
    vorlage.refresh_from_db()
    assert vorlage.status == "review"
    client.post(f"/session/{tenant.slug}/papers/{vorlage.pk}/workflow/reject/", {"comment": "Bitte ergänzen"})
    vorlage.refresh_from_db()
    assert vorlage.status == "draft"


def test_kontaktdaten_und_bankdaten_nur_mit_recht(tenant: SessionTenant) -> None:
    person = SessionPerson(tenant=tenant, given_name="Anna", family_name="Amberg", email="anna@example.org")
    person.set_bank_iban_encrypted("DE02120300000000202051")  # type: ignore[attr-defined]
    person.save()
    ohne = _client(_konto(tenant, _rolle(tenant, "person.sehen")))
    kontakt = _client(_konto(tenant, _rolle(tenant, "person.sehen", "person.kontaktdaten_sehen")))
    bank = _client(_konto(tenant, _rolle(tenant, "person.sehen", "person.bankdaten_sehen")))
    adressen = (f"/session/{tenant.slug}/persons/", f"/session/{tenant.slug}/persons/{person.pk}/")
    for adresse in adressen:
        ohne_recht = ohne.get(adresse).content.decode()
        assert "Amberg" in ohne_recht and "anna@example.org" not in ohne_recht
        assert "anna@example.org" in kontakt.get(adresse).content.decode()
    assert "DE02" not in kontakt.get(adressen[1]).content.decode()
    mit_bank = bank.get(adressen[1])
    assert mit_bank.context["bank_iban"] == "DE02120300000000202051" and "entschaedigung_profil" not in mit_bank.context
    # Ohne das Recht ist die E-Mail-Adresse auch kein Suchkriterium
    assert not list(ohne.get(adressen[0], {"q": "anna@example.org"}).context["persons"])
    assert list(kontakt.get(adressen[0], {"q": "anna@example.org"}).context["persons"]) == [person]


def test_einstellungen_nur_mit_den_eigenen_seiten(tenant: SessionTenant) -> None:
    client = _client(_konto(tenant, _rolle(tenant, "einstellung.schnittstellen_verwalten")))
    seite = client.get(f"/session/{tenant.slug}/settings/")
    assert seite.status_code == 200
    html = seite.content.decode()
    assert 'data-testid="oparl-lizenz"' in html
    assert 'data-testid="veroeffentlichung"' in html and f"/session/{tenant.slug}/settings/insight-publish/" not in html
    assert client.get(f"/session/{tenant.slug}/settings/roles/").status_code == 403
    assert client.get(f"/session/{tenant.slug}/settings/api-tokens/").status_code == 200


def test_konten_pflegen_ohne_rollen_zu_vergeben(tenant: SessionTenant) -> None:
    """Einladen darf, wer Konten verwaltet; Rollen vergibt nur, wer sie verwalten darf – auch nicht mit der Einladung."""
    lesen = _rolle(tenant, "konto.verwalten")
    konten = _konto(tenant, lesen)
    basis = f"/session/{tenant.slug}/settings/users/"
    seite = _client(konten).get(basis).content.decode()
    assert "Benutzer einladen" in seite and "Rollen und Ämter" not in seite and "Deaktivieren" in seite
    mit_rolle = _befehl(konten, "session.invitation.create", {"email": "neu@example.org", "roles": [str(lesen.pk)]})
    assert mit_rolle.status_code == 403, mit_rolle.content
    ohne_rolle = _befehl(konten, "session.invitation.create", {"email": "neu@example.org"})
    assert ohne_rolle.status_code == 201, ohne_rolle.content
    # Umgekehrt: Wer nur Rollen vergibt, sieht die Liste, lädt aber nicht ein und deaktiviert niemanden
    seite = _client(_konto(tenant, _rolle(tenant, "konto.rollen_verwalten"))).get(basis).content.decode()
    assert "Benutzer einladen" not in seite and "Rollen und Ämter" in seite and "Deaktivieren" not in seite


# =============================================================================
# Pflege: Matrix, Deaktivieren, Reaktivieren, Ereignis
# =============================================================================


def _ereignisse(rolle_id: Any) -> list[dict[str, Any]]:
    return [
        e.payload
        for e in Event.objects.filter(type="session.role.changed", aggregate_id=rolle_id).order_by("seq", "recorded_at")
    ]


def test_matrix_speichert_einzelrechte(tenant: SessionTenant) -> None:
    client = _client(_konto(tenant, _rolle(tenant, admin=True)))
    adresse = f"/session/{tenant.slug}/settings/roles/save/"
    daten = {"matrix": "1", "name": "Protokoll", "rechte": ["sitzung.sehen", "tagesordnung.bearbeiten"]}
    client.post(adresse, daten)
    (rolle,) = [x for x in SessionRole.objects.filter(tenant=tenant) if x.name == "Protokoll"]
    assert katalog.vergebene_rechte(rolle) - katalog.OHNE_WIRKUNG == {"sitzung.sehen", "tagesordnung.bearbeiten"}
    gespeichert = rolle.rechte
    # Die Häkchen folgen den Leitrechten: „Sitzungen bearbeiten“ ist nicht dabei
    assert rolle.can_view_meetings and not rolle.can_edit_meetings
    # Eine Seite von vor der Umstellung ändert nichts
    client.post(adresse, {"role_id": str(rolle.pk), "name": "Protokoll", "can_view_meetings": "1"})
    rolle.refresh_from_db()
    assert rolle.rechte == gespeichert
    # Rechte ohne Funktion und unbekannte Rechte vergibt niemand
    for recht in ("tagesordnung.freigeben", "vorlage.fliegen"):
        client.post(adresse, {"matrix": "1", "role_id": str(rolle.pk), "name": "Protokoll", "rechte": [recht]})
        rolle.refresh_from_db()
        assert recht not in (rolle.rechte or ())


def test_nur_eigene_einzelrechte_vergebbar(tenant: SessionTenant) -> None:
    """Wer „Vorlagen zurückweisen“ hat, vergibt nicht „Vorlagen freigeben“."""
    verwaltung = _konto(
        tenant, _rolle(tenant, "konto.rollen_verwalten", "vorlage.zurueckweisen", "einstellung.api_nutzen")
    )
    antwort = _befehl(verwaltung, r.ANLEGEN, {"name": "A", "rights": ["vorlage.zurueckweisen"]})
    assert antwort.status_code == 201, antwort.content
    antwort = _befehl(verwaltung, r.ANLEGEN, {"name": "B", "rights": ["vorlage.freigeben"]})
    assert antwort.status_code == 403 and "Vorlagen freigeben" in antwort.json()["detail"]
    antwort = _befehl(verwaltung, r.ANLEGEN, {"name": "C", "permissions": ["approve_papers"]})
    assert antwort.status_code == 403
    beide = _befehl(verwaltung, r.ANLEGEN, {"name": "D", "rights": [], "permissions": []})
    assert beide.status_code == 422 and beide.json()["detail"] == r.BEIDE_ANGABEN


def test_nie_zugewiesene_rolle_wird_geloescht(tenant: SessionTenant) -> None:
    admin = _konto(tenant, _rolle(tenant, admin=True))
    rolle = _rolle(tenant, "vorlage.sehen")
    antwort = _befehl(admin, r.LOESCHEN, {"role": str(rolle.pk)})
    assert antwort.status_code == 201 and antwort.json()["data"]["status"] == "geloescht"
    assert not SessionRole.objects.filter(pk=rolle.pk).exists()


def test_frueher_zugewiesene_rolle_wird_deaktiviert_und_reaktiviert(tenant: SessionTenant) -> None:
    admin = _konto(tenant, _rolle(tenant, admin=True))
    rolle = _rolle(tenant, "vorlage.sehen", "vorlage.freigeben")
    konto = _konto(tenant, rolle)
    konto.roles.remove(rolle)
    assert rolle.assignments.exists()

    client = _client(admin)
    client.post(f"/session/{tenant.slug}/settings/roles/delete/", {"role_id": str(rolle.pk)})
    rolle.refresh_from_db()
    assert not rolle.is_active and rolle.assignments.exists()
    assert katalog.rechte_der_rolle(rolle) == frozenset()
    assert katalog.vergebene_rechte(rolle) == {"vorlage.sehen", "vorlage.freigeben"}
    seite = client.get(f"/session/{tenant.slug}/settings/roles/")
    assert seite.context["inactive_roles"] == [rolle] and rolle not in seite.context["roles"]
    # Zuweisen lässt sie sich nicht
    antwort = _befehl(admin, "session.user.assign_roles", {"user": str(konto.pk), "roles": [str(rolle.pk)]})
    assert antwort.status_code in (404, 422), antwort.content
    assert not konto.roles.exists()

    client.post(f"/session/{tenant.slug}/settings/roles/save/", {"role_id": str(rolle.pk), "active": "1"})
    rolle.refresh_from_db()
    assert rolle.is_active and katalog.rechte_der_rolle(rolle) == {"vorlage.sehen", "vorlage.freigeben"}
    assert [e["change"] for e in _ereignisse(rolle.pk)] == ["deactivated", "reactivated"]
    assert _ereignisse(rolle.pk)[1]["granted"] == ["vorlage.freigeben", "vorlage.sehen"]


def test_ereignis_und_pruefprotokoll_nennen_einzelrechte(tenant: SessionTenant) -> None:
    admin = _konto(tenant, _rolle(tenant, admin=True))
    antwort = _befehl(admin, r.ANLEGEN, {"name": "Ladung", "rights": ["sitzung.sehen", "sitzung.laden"]})
    assert antwort.status_code == 201, antwort.content
    kennung = antwort.json()["reference"]
    assert _befehl(admin, r.AENDERN, {"role": kennung, "rights": ["sitzung.sehen"]}).status_code == 201
    # Nur der Name: keine Rechteänderung, kein Ereignis
    assert _befehl(admin, r.AENDERN, {"role": kennung, "name": "Ladungen"}).status_code == 201
    angelegt, geaendert = _ereignisse(kennung)
    assert angelegt["change"] == "created" and angelegt["granted"] == ["sitzung.laden", "sitzung.sehen"]
    assert geaendert == {
        "role": kennung,
        "change": "changed",
        "admin": False,
        "granted": [],
        "revoked": ["sitzung.laden"],
    }
    eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="permissions_changed").latest("created_at")
    assert eintrag.changes["entzogen"] == ["sitzung.laden"] and eintrag.changes["rechte"] == ["sitzung.sehen"]


def test_sammelrecht_laesst_abweichende_einzelrechte_stehen(tenant: SessionTenant) -> None:
    """Wer weiter Sammelrechte sendet, stellt entzogene Einzelrechte nicht unbemerkt wieder her."""
    admin = _konto(tenant, _rolle(tenant, admin=True))
    rolle = _rolle(tenant, "vorlage.freigeben")
    antwort = _befehl(admin, r.AENDERN, {"role": str(rolle.pk), "permissions": ["approve_papers", "view_papers"]})
    assert antwort.status_code == 201, antwort.content
    rolle.refresh_from_db()
    assert set(rolle.rechte or ()) == {"vorlage.freigeben", "vorlage.sehen", "vorlage.mitzeichnen"}
