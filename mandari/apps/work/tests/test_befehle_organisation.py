# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Organisation in Work als Befehle (Issue #1590): Mitglieder, Einladungen, Registrierung, Rollen und Themen.

Jeder Befehl auf beiden Wegen: über die Seite (View liest das Formular und ruft ``ausfuehren``) und über
``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung. Dazu die Ablehnungen:
fehlendes Recht (403 mit dem Satz der Seite), Objekt einer anderen Organisation (404), ungültiger Inhalt (422) und
fachliche Regeln (422 ``unzulaessig`` bzw. 409 ``schon-vorhanden``), der Weg mit Access-Token im Namen einer Person und
das Änderungsprotokoll.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import filtern
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, PermissionFactory, UserFactory
from apps.tenants.models import Membership, Role, Topic, UserInvitation
from apps.work import befehle
from apps.work.befehle import einladungen, mitglieder, rollen, themen
from apps.work.faction.models import FactionAuditLog
from apps.work.organization import auslauf, services
from insight_core.models import OParlBody, OParlOrganization, OParlPerson, OParlSource

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org/oparl"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Any:
    """Administration der Organisation (alle Rechte außer dem Stimmrecht), zugleich Eigentümer."""
    admin = make_member(org, [], email="verwaltung@example.org", is_admin=True)
    org.owner = admin.user
    org.save(update_fields=["owner"])
    return admin


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    member = make_member(org, ["dashboard.view"], email="mitglied@example.org")
    member.user.first_name, member.user.last_name = "Mia", "Muster"
    member.user.save(update_fields=["first_name", "last_name"])
    return member


@pytest.fixture
def leser(org: Any, make_member: Any) -> Any:
    """Sieht Mitglieder und Einstellungen, darf aber nichts ändern."""
    return make_member(org, ["dashboard.view", "members.view", "organization.view"], email="leser@example.org")


@pytest.fixture
def fremd(make_member: Any) -> Any:
    """Administration einer anderen Organisation."""
    andere = OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]
    return make_member(andere, [], email="fremd@example.org", is_admin=True)


@pytest.fixture
def kommune(org: Any) -> dict[str, Any]:
    """Kommune der Organisation mit einem Gremium und einer Person im RIS-Bestand."""
    quelle = OParlSource.objects.create(name="RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=quelle, name="Stadt Beispiel")
    org.body = body
    org.save(update_fields=["body"])
    gremium = OParlOrganization.objects.create(external_id=f"{RIS}/organization/1", body=body, name="Rat")
    person = OParlPerson.objects.create(external_id=f"{RIS}/person/1", body=body, name="Mia Muster")
    return {"body": body, "gremium": gremium, "person": person}


def _api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client()
    if user is not None:
        client.force_login(user)
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _seite(user: Any, name: str, org: Any, daten: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs}), daten or {})


def _meldungen(antwort: Any) -> list[tuple[str, str]]:
    return [(meldung.level_tag, str(meldung)) for meldung in get_messages(antwort.wsgi_request)]


def _mitglied_seite(user: Any, org: Any, member: Any, aktion: str, **daten: Any) -> Any:
    return _seite(user, "member_detail", org, {"action": aktion, **daten}, member_id=member.pk)


def _ok(antwort: Any) -> dict[str, Any]:
    assert antwort.status_code == 201, antwort.content
    return dict(antwort.json())


def _problem(antwort: Any, status: int) -> dict[str, Any]:
    assert antwort.status_code == status, antwort.content
    return dict(antwort.json())


# =============================================================================
# Mitglieder
# =============================================================================


class TestGremienUndFachgebiete:
    def test_gremien_ueber_die_seite(self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any) -> None:
        antwort = _mitglied_seite(
            verwaltung.user, org, mitglied, "update_committees", committees=[str(kommune["gremium"].pk)]
        )

        assert list(mitglied.oparl_committees.all()) == [kommune["gremium"]]
        assert ("success", "Gremien für Mia Muster aktualisiert.") in _meldungen(antwort)
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=mitglied.pk, action="update")
        assert eintrag.membership_id == verwaltung.pk
        assert eintrag.changes == {"gremien": 1, "weg": "oberflaeche"}

    def test_gremien_ueber_die_schnittstelle(self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any) -> None:
        inhalt = {"membership": str(mitglied.pk), "committees": [str(kommune["gremium"].pk)]}
        assert _ok(_api(verwaltung.user, org, mitglieder.GREMIEN, inhalt))["reference"] == str(mitglied.pk)
        assert list(mitglied.oparl_committees.all()) == [kommune["gremium"]]

    def test_ohne_kommune_der_satz_der_seite(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(
            _api(verwaltung.user, org, mitglieder.GREMIEN, {"membership": str(mitglied.pk), "committees": []}), 422
        )
        assert problem["detail"] == "Keine Kommune verknüpft. Gremien können nicht zugewiesen werden."

    def test_fachgebiete_auf_beiden_wegen(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        verkehr = Topic.objects.create(organization=org, name="Verkehr")
        umwelt = Topic.objects.create(organization=org, name="Umwelt")

        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "update_expertise", expertise_topics=[verkehr.pk])
        assert ("success", "Fachgebiete für Mia Muster aktualisiert.") in _meldungen(antwort)
        assert set(mitglied.expertise_topics.all()) == {verkehr}

        _ok(
            _api(
                verwaltung.user,
                org,
                mitglieder.FACHGEBIETE,
                {"membership": str(mitglied.pk), "topics": [str(umwelt.pk)]},
            )
        )
        assert set(mitglied.expertise_topics.all()) == {umwelt}

    def test_ohne_recht_bearbeiten_der_satz_der_seite(self, org: Any, leser: Any, mitglied: Any) -> None:
        problem = _problem(_api(leser.user, org, mitglieder.FACHGEBIETE, {"membership": str(mitglied.pk)}), 403)
        assert problem["detail"] == mitglieder.KEIN_BEARBEITEN

    def test_ohne_recht_die_seite_zu_oeffnen_403(self, org: Any, make_member: Any, mitglied: Any) -> None:
        ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
        problem = _problem(_api(ohne.user, org, mitglieder.FACHGEBIETE, {"membership": str(mitglied.pk)}), 403)
        assert problem["detail"] == befehle.KEIN_RECHT

    def test_mitglied_einer_anderen_organisation_404(self, org: Any, fremd: Any, mitglied: Any) -> None:
        problem = _problem(
            _api(fremd.user, fremd.organization, mitglieder.FACHGEBIETE, {"membership": str(mitglied.pk)}), 404
        )
        assert problem["detail"] == mitglieder.UNBEKANNT


class TestRollenUndEinzelrechte:
    def test_rollen_auf_beiden_wegen(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        beisitz = Role.objects.create(organization=org, name="Beisitz")
        vorstand = Role.objects.create(organization=org, name="Vorstand")

        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "update_roles", roles=[str(beisitz.pk)])
        assert ("success", "Rollen für Mia Muster aktualisiert.") in _meldungen(antwort)
        assert set(mitglied.roles.all()) == {beisitz}

        _ok(
            _api(verwaltung.user, org, mitglieder.ROLLEN, {"membership": str(mitglied.pk), "roles": [str(vorstand.pk)]})
        )
        assert set(mitglied.roles.all()) == {vorstand}
        eintrag = FactionAuditLog.objects.filter(organization=org, model_name="Membership").order_by("-seq").first()
        assert eintrag is not None and eintrag.membership_id == verwaltung.pk

    def test_rollen_ohne_recht_zuweisen(self, org: Any, make_member: Any, mitglied: Any) -> None:
        bearbeiten = make_member(org, ["members.view", "members.edit"], email="bearbeiten@example.org")
        problem = _problem(
            _api(bearbeiten.user, org, mitglieder.ROLLEN, {"membership": str(mitglied.pk), "roles": []}), 403
        )
        assert problem["detail"] == mitglieder.KEINE_ROLLEN

        antwort = _mitglied_seite(bearbeiten.user, org, mitglied, "update_roles", roles=[])
        assert ("error", mitglieder.KEINE_ROLLEN) in _meldungen(antwort)

    def test_rollen_ungueltige_kennung_422(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(
            _api(verwaltung.user, org, mitglieder.ROLLEN, {"membership": str(mitglied.pk), "roles": ["keine-kennung"]}),
            422,
        )
        assert problem["errors"][0]["pointer"] == "/roles/0"

    def test_einzelrechte_auf_beiden_wegen(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        PermissionFactory(codename="motions.share")  # type: ignore[no-untyped-call]
        PermissionFactory(codename="motions.delete")  # type: ignore[no-untyped-call]

        antwort = _mitglied_seite(
            verwaltung.user, org, mitglied, "update_permissions", individual_permissions=["motions.share"]
        )
        assert ("success", "Individuelle Berechtigungen für Mia Muster aktualisiert.") in _meldungen(antwort)
        assert list(mitglied.individual_permissions.values_list("codename", flat=True)) == ["motions.share"]

        inhalt = {"membership": str(mitglied.pk), "denied_permissions": ["motions.delete"]}
        _ok(_api(verwaltung.user, org, mitglieder.EINZELRECHTE, inhalt))
        assert not mitglied.individual_permissions.exists()
        assert list(mitglied.denied_permissions.values_list("codename", flat=True)) == ["motions.delete"]

    def test_einzelrechte_nur_administratoren(self, org: Any, make_member: Any, mitglied: Any) -> None:
        bearbeiten = make_member(org, ["members.view", "members.edit"], email="bearbeiten@example.org")
        problem = _problem(_api(bearbeiten.user, org, mitglieder.EINZELRECHTE, {"membership": str(mitglied.pk)}), 422)
        assert problem["type"].endswith("/unzulaessig")
        assert problem["detail"] == "Individuelle Berechtigungen können nur Administratoren ändern."


class TestZugang:
    def test_deaktivieren_und_reaktivieren_ueber_die_seite(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "deactivate")
        assert antwort.url == reverse("work:members", kwargs={"org_slug": org.slug})
        assert ("success", "Mia Muster wurde deaktiviert.") in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.is_active is False

        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "reactivate")
        assert ("success", "Mia Muster wurde reaktiviert und per E-Mail informiert.") in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.is_active is True

    def test_deaktivieren_und_reaktivieren_ueber_die_schnittstelle(
        self, org: Any, verwaltung: Any, mitglied: Any
    ) -> None:
        _ok(_api(verwaltung.user, org, mitglieder.DEAKTIVIEREN, {"membership": str(mitglied.pk)}))
        mitglied.refresh_from_db()
        assert mitglied.is_active is False

        quittung = _ok(_api(verwaltung.user, org, mitglieder.REAKTIVIEREN, {"membership": str(mitglied.pk)}))
        assert quittung["data"] == {"mail": True}
        mitglied.refresh_from_db()
        assert mitglied.is_active is True

    def test_eigentuemer_deaktivieren_unzulaessig(self, org: Any, verwaltung: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, mitglieder.DEAKTIVIEREN, {"membership": str(verwaltung.pk)}), 422)
        assert problem["detail"] == "Der Eigentümer kann nicht deaktiviert werden."

    def test_deaktivieren_ohne_recht_entfernen(self, org: Any, make_member: Any, mitglied: Any) -> None:
        bearbeiten = make_member(org, ["members.view", "members.edit"], email="bearbeiten@example.org")
        problem = _problem(_api(bearbeiten.user, org, mitglieder.DEAKTIVIEREN, {"membership": str(mitglied.pk)}), 403)
        assert problem["detail"] == mitglieder.KEIN_DEAKTIVIEREN
        mitglied.refresh_from_db()
        assert mitglied.is_active is True

    def test_entfernen_auf_beiden_wegen(self, org: Any, verwaltung: Any, mitglied: Any, make_member: Any) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "remove")
        assert ("success", "Mia Muster wurde aus der Organisation entfernt.") in _meldungen(antwort)
        assert not Membership.objects.filter(pk=mitglied.pk).exists()

        zweites = make_member(org, ["dashboard.view"], email="zweites@example.org")
        quittung = _ok(_api(verwaltung.user, org, mitglieder.ENTFERNEN, {"membership": str(zweites.pk)}))
        assert quittung["reference"] == str(zweites.pk)
        assert not Membership.objects.filter(pk=zweites.pk).exists()

    def test_nur_lesen_und_zuruecknehmen_ueber_die_seite(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "schedule_deletion")
        mitglied.refresh_from_db()
        assert mitglied.deletion_scheduled_at is not None and mitglied.is_active is False
        datum = auslauf.deletion_date_text(mitglied)
        assert (
            "success",
            f"Mia Muster kann nur noch die eigenen Daten herunterladen. Löschung am {datum}.",
        ) in _meldungen(antwort)

        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "cancel_deletion")
        assert (
            "success",
            "Löschung für Mia Muster zurückgenommen. Das Mitglied ist deaktiviert.",
        ) in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.deletion_scheduled_at is None and mitglied.is_active is False

    def test_nur_lesen_und_zuruecknehmen_ueber_die_schnittstelle(
        self, org: Any, verwaltung: Any, mitglied: Any
    ) -> None:
        quittung = _ok(_api(verwaltung.user, org, mitglieder.LOESCHUNG_PLANEN, {"membership": str(mitglied.pk)}))
        mitglied.refresh_from_db()
        assert quittung["data"]["mail"] is True
        assert quittung["data"]["deletion_scheduled_at"] == mitglied.deletion_scheduled_at.isoformat()

        _ok(_api(verwaltung.user, org, mitglieder.LOESCHUNG_ZURUECK, {"membership": str(mitglied.pk)}))
        mitglied.refresh_from_db()
        assert mitglied.deletion_scheduled_at is None

    def test_zuruecknehmen_ohne_geplante_loeschung(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(
            _api(verwaltung.user, org, mitglieder.LOESCHUNG_ZURUECK, {"membership": str(mitglied.pk)}), 422
        )
        assert problem["detail"] == "Für dieses Mitglied ist keine Löschung geplant."

    def test_eigentuemerschaft_auf_beiden_wegen(
        self, org: Any, verwaltung: Any, mitglied: Any, make_member: Any
    ) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "transfer_ownership")
        assert ("success", "Eigentümerschaft wurde auf Mia Muster übertragen.") in _meldungen(antwort)
        org.refresh_from_db()
        assert org.owner == mitglied.user

        # Jetzt ist die Verwaltung nicht mehr Eigentümer: Die Schnittstelle meldet den Satz der Seite
        problem = _problem(_api(verwaltung.user, org, mitglieder.EIGENTUEMER, {"membership": str(verwaltung.pk)}), 422)
        assert problem["detail"] == "Nur der aktuelle Eigentümer kann die Eigentümerschaft übertragen."

        org.owner = verwaltung.user
        org.save(update_fields=["owner"])
        _ok(_api(verwaltung.user, org, mitglieder.EIGENTUEMER, {"membership": str(mitglied.pk)}))
        org.refresh_from_db()
        assert org.owner == mitglied.user

    def test_vereidigung_auf_beiden_wegen(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "update_sworn_in", is_sworn_in="1")
        assert ("success", "Mia Muster wurde als vereidigt markiert.") in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.is_sworn_in is True

        quittung = _ok(
            _api(verwaltung.user, org, mitglieder.VEREIDIGUNG, {"membership": str(mitglied.pk), "is_sworn_in": False})
        )
        assert quittung["data"] == {"is_sworn_in": False}
        mitglied.refresh_from_db()
        assert mitglied.is_sworn_in is False

    def test_vereidigung_ohne_angabe_422(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, mitglieder.VEREIDIGUNG, {"membership": str(mitglied.pk)}), 422)
        assert problem["type"].endswith("/validierung")


class TestRisPerson:
    def test_verknuepfen_und_loesen_ueber_die_seite(
        self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any
    ) -> None:
        person = kommune["person"]
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "link_oparl_person", oparl_person_id=str(person.pk))
        assert ("success", "RIS-Person 'Mia Muster' verknüpft.") in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.oparl_person_id == person.pk

        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "unlink_oparl_person")
        assert ("success", "RIS-Verknüpfung entfernt.") in _meldungen(antwort)
        mitglied.refresh_from_db()
        assert mitglied.oparl_person_id is None

    def test_verknuepfen_vorschlaege_und_loesen_ueber_die_schnittstelle(
        self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any
    ) -> None:
        person = kommune["person"]
        inhalt = {"membership": str(mitglied.pk), "person": str(person.pk)}
        assert _ok(_api(verwaltung.user, org, mitglieder.RIS_VERKNUEPFEN, inhalt))["data"] == {"person": str(person.pk)}

        quittung = _ok(_api(verwaltung.user, org, mitglieder.VORSCHLAEGE, {"membership": str(mitglied.pk)}))
        assert quittung["data"] == {"committees": 0}

        _ok(_api(verwaltung.user, org, mitglieder.RIS_LOESEN, {"membership": str(mitglied.pk)}))
        mitglied.refresh_from_db()
        assert mitglied.oparl_person_id is None

    def test_vorschlaege_ueber_die_seite(self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any) -> None:
        Membership.objects.filter(pk=mitglied.pk).update(oparl_person=kommune["person"])
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "apply_suggestions")
        assert ("success", "0 Gremien übernommen.") in _meldungen(antwort)

    def test_unbekannte_person_404(self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any) -> None:
        inhalt = {"membership": str(mitglied.pk), "person": str(uuid.uuid4())}
        problem = _problem(_api(verwaltung.user, org, mitglieder.RIS_VERKNUEPFEN, inhalt), 404)
        assert problem["detail"] == mitglieder.PERSON_UNBEKANNT

    def test_ohne_person_der_satz_der_seite(self, org: Any, verwaltung: Any, mitglied: Any, kommune: Any) -> None:
        antwort = _mitglied_seite(verwaltung.user, org, mitglied, "link_oparl_person", oparl_person_id="")
        assert ("error", "Keine Kommune verknüpft oder ungültige Person.") in _meldungen(antwort)


# =============================================================================
# Einladungen und Gäste
# =============================================================================


class TestEinladungen:
    def test_einladen_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, "member_invite", org, {"email": " Neu@Example.org ", "message": "Hallo"})

        assert antwort.url == reverse("work:members", kwargs={"org_slug": org.slug})
        assert ("success", "Einladung an neu@example.org wurde versendet.") in _meldungen(antwort)
        einladung = filtern(UserInvitation.objects, organization=org, email="neu@example.org").get()
        assert einladung.message == "Hallo"
        assert [nachricht.to for nachricht in mail.outbox] == [["neu@example.org"]]

    def test_einladen_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        beisitz = Role.objects.create(organization=org, name="Beisitz")
        quittung = _ok(
            _api(verwaltung.user, org, einladungen.EINLADEN, {"email": "neu@example.org", "roles": [str(beisitz.pk)]})
        )

        einladung = filtern(UserInvitation.objects, organization=org, email="neu@example.org").get()
        assert quittung["reference"] == str(einladung.pk)
        assert quittung["data"] == {"result": "eingeladen", "mail": True}
        assert list(einladung.roles.all()) == [beisitz]

    def test_schon_mitglied_ist_ein_hinweis(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, einladungen.EINLADEN, {"email": "mitglied@example.org"}), 409)
        assert problem["type"].endswith("/schon-vorhanden")

        antwort = _seite(verwaltung.user, "member_invite", org, {"email": "mitglied@example.org"})
        assert ("warning", "mitglied@example.org ist bereits Mitglied dieser Organisation.") in _meldungen(antwort)

    def test_ohne_adresse_zurueck_zum_formular(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, "member_invite", org, {"email": "  "})
        assert antwort.url == reverse("work:member_invite", kwargs={"org_slug": org.slug})
        assert ("error", einladungen.EMAIL_FEHLT) in _meldungen(antwort)
        assert not UserInvitation.objects.filter(organization=org).exists()

    def test_deaktiviertes_mitglied_wird_reaktiviert(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        Membership.objects.filter(pk=mitglied.pk).update(is_active=False)
        quittung = _ok(_api(verwaltung.user, org, einladungen.EINLADEN, {"email": "mitglied@example.org"}))
        assert quittung["reference"] == str(mitglied.pk)
        assert quittung["data"] == {"result": "reaktiviert", "mail": True}

    def test_ohne_recht_einladen_403(self, org: Any, leser: Any) -> None:
        problem = _problem(_api(leser.user, org, einladungen.EINLADEN, {"email": "neu@example.org"}), 403)
        assert problem["detail"] == befehle.KEIN_RECHT

    def test_erneut_senden_und_zurueckziehen_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        einladung = UserInvitation.create_for_organization(org, "neu@example.org", verwaltung.user)
        antwort = _seite(verwaltung.user, "invitation_resend", org, invitation_id=einladung.pk)
        assert ("success", "Einladung an neu@example.org wurde erneut versendet.") in _meldungen(antwort)
        assert len(mail.outbox) == 1

        antwort = _seite(verwaltung.user, "invitation_cancel", org, invitation_id=einladung.pk)
        assert ("success", "Einladung für neu@example.org wurde zurückgezogen.") in _meldungen(antwort)
        assert not UserInvitation.objects.filter(pk=einladung.pk).exists()

    def test_erneut_senden_und_zurueckziehen_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        einladung = UserInvitation.create_for_organization(org, "neu@example.org", verwaltung.user)
        alter_hash = einladung.token
        _ok(_api(verwaltung.user, org, einladungen.ERNEUT_SENDEN, {"invitation": str(einladung.pk)}))
        einladung.refresh_from_db()
        assert einladung.token != alter_hash

        _ok(_api(verwaltung.user, org, einladungen.ZURUECKZIEHEN, {"invitation": str(einladung.pk)}))
        assert not UserInvitation.objects.filter(pk=einladung.pk).exists()

    def test_einladung_einer_anderen_organisation_404(self, org: Any, verwaltung: Any, fremd: Any) -> None:
        einladung = UserInvitation.create_for_organization(org, "neu@example.org", verwaltung.user)
        problem = _problem(
            _api(fremd.user, fremd.organization, einladungen.ZURUECKZIEHEN, {"invitation": str(einladung.pk)}), 404
        )
        assert problem["detail"] == einladungen.EINLADUNG_UNBEKANNT
        assert UserInvitation.objects.filter(pk=einladung.pk).exists()


class TestEinladungAnnehmen:
    @pytest.fixture
    def einladung(self, org: Any, verwaltung: Any) -> tuple[Any, str]:
        beisitz = Role.objects.create(organization=org, name="Beisitz")
        einladung = UserInvitation.create_for_organization(org, "neu@example.org", verwaltung.user, roles=[beisitz])
        return einladung, einladung.token_for_link()

    def test_annehmen_ueber_die_seite(self, org: Any, einladung: tuple[Any, str]) -> None:
        person: Any = UserFactory(email="neu@example.org")  # type: ignore[no-untyped-call]
        client = Client()
        client.force_login(person)
        antwort: Any = client.post(reverse("work:accept_invitation", kwargs={"token": einladung[1]}))

        assert antwort.url == reverse("work:dashboard", kwargs={"org_slug": org.slug})
        assert ("success", f"Willkommen bei {org.name}!") in _meldungen(antwort)
        neu = Membership.objects.get(organization=org, user=person)
        assert [rolle.name for rolle in neu.roles.all()] == ["Beisitz"]

    def test_annehmen_ueber_die_schnittstelle_ohne_mitgliedschaft(self, org: Any, einladung: tuple[Any, str]) -> None:
        person: Any = UserFactory(email="neu@example.org")  # type: ignore[no-untyped-call]
        quittung = _ok(_api(person, org, einladungen.ANNEHMEN, {"token": einladung[1]}))

        assert quittung["reference"] == str(einladung[0].pk)
        assert quittung["data"] == {"result": einladungen.BEIGETRETEN}
        assert Membership.objects.filter(organization=org, user=person, is_active=True).exists()

        # Zweites Mal: schon angenommen, nicht mehr gültig
        problem = _problem(_api(person, org, einladungen.ANNEHMEN, {"token": einladung[1]}), 422)
        assert problem["detail"] == einladungen.NICHT_MEHR_GUELTIG

    def test_anderes_konto_der_satz_der_seite(self, org: Any, einladung: tuple[Any, str]) -> None:
        andere: Any = UserFactory(email="andere@example.org")  # type: ignore[no-untyped-call]
        problem = _problem(_api(andere, org, einladungen.ANNEHMEN, {"token": einladung[1]}), 422)
        assert problem["detail"].startswith("Diese Einladung gilt für eine andere E-Mail-Adresse.")
        assert not Membership.objects.filter(organization=org, user=andere).exists()

    def test_token_einer_anderen_organisation_404(self, einladung: tuple[Any, str], fremd: Any) -> None:
        person: Any = UserFactory(email="neu@example.org")  # type: ignore[no-untyped-call]
        problem = _problem(_api(person, fremd.organization, einladungen.ANNEHMEN, {"token": einladung[1]}), 404)
        assert problem["detail"] == einladungen.ANNAHME_UNBEKANNT

    def test_ungueltiges_token_422(self, org: Any) -> None:
        person: Any = UserFactory(email="neu@example.org")  # type: ignore[no-untyped-call]
        problem = _problem(_api(person, org, einladungen.ANNEHMEN, {"token": "kein token"}), 422)
        assert problem["errors"][0]["pointer"] == "/token"


class TestGaeste:
    def test_gast_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, "guest_invite", org, {"email": "gast@example.org", "share_level": "egal"})

        assert ("success", "Gastzugang für gast@example.org wurde eingerichtet.") in _meldungen(antwort)
        gast = Membership.objects.get(organization=org, user__email_index=User.objects.email_index("gast@example.org"))
        assert gast.is_guest is True
        assert [nachricht.to for nachricht in mail.outbox] == [["gast@example.org"]]

    def test_gast_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        quittung = _ok(_api(verwaltung.user, org, einladungen.GAST_EINLADEN, {"email": "gast@example.org"}))
        gast = Membership.objects.get(organization=org, user__email_index=User.objects.email_index("gast@example.org"))
        assert quittung["reference"] == str(gast.pk)
        assert quittung["data"] == {"documents": 0, "folders": 0}

    def test_ungueltige_adresse(self, org: Any, verwaltung: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, einladungen.GAST_EINLADEN, {"email": "ohne-at"}), 422)
        assert problem["detail"] == einladungen.EMAIL_UNGUELTIG
        assert problem["errors"] == [{"pointer": "/email", "detail": einladungen.EMAIL_UNGUELTIG}]

        antwort = _seite(verwaltung.user, "guest_invite", org, {"email": "ohne-at"})
        assert antwort.url == reverse("work:guest_invite", kwargs={"org_slug": org.slug})

    def test_zugang_erneut_senden_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        konto: Any = UserFactory(email="gast@example.org")  # type: ignore[no-untyped-call]
        gast: Any = MembershipFactory(organization=org, user=konto, is_guest=True)  # type: ignore[no-untyped-call]
        antwort = _seite(verwaltung.user, "guest_access_resend", org, {"message": "Bitte"}, member_id=gast.pk)
        assert ("success", "Zugangs-E-Mail an gast@example.org wurde erneut versendet.") in _meldungen(antwort)

        _ok(_api(verwaltung.user, org, einladungen.GAST_ZUGANG_SENDEN, {"membership": str(gast.pk)}))
        assert len(mail.outbox) == 2

    def test_zugang_eines_mitglieds_ist_kein_gastzugang(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(
            _api(verwaltung.user, org, einladungen.GAST_ZUGANG_SENDEN, {"membership": str(mitglied.pk)}), 404
        )
        assert problem["detail"] == einladungen.GAST_UNBEKANNT


# =============================================================================
# Selbstregistrierung
# =============================================================================


def _anfrage(org: Any, email: str) -> Any:
    return MembershipFactory(  # type: ignore[no-untyped-call]
        organization=org,
        user=UserFactory(email=email, first_name="Rita", last_name="Registriert"),  # type: ignore[no-untyped-call]
        is_active=False,
        registration_requested_at=timezone.now(),
    )


class TestRegistrierung:
    def test_freischalten_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        erste = _anfrage(org, "erste@example.org")
        antwort = _seite(verwaltung.user, "member_approve", org, membership_id=erste.pk)
        assert ("success", "Rita Registriert wurde freigeschaltet und per E-Mail informiert.") in _meldungen(antwort)
        erste.refresh_from_db()
        assert erste.is_active is True

        zweite = _anfrage(org, "zweite@example.org")
        quittung = _ok(_api(verwaltung.user, org, einladungen.FREISCHALTEN, {"membership": str(zweite.pk)}))
        assert quittung["data"] == {"mail": True}
        zweite.refresh_from_db()
        assert zweite.is_active is True

    def test_ablehnen_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        erste = _anfrage(org, "erste@example.org")
        antwort = _seite(verwaltung.user, "member_reject", org, {"reason": "Kein Platz"}, membership_id=erste.pk)
        assert (
            "success",
            "Die Anfrage von Rita Registriert wurde abgelehnt; die Person wurde per E-Mail informiert.",
        ) in _meldungen(antwort)
        assert not Membership.objects.filter(pk=erste.pk).exists()

        zweite = _anfrage(org, "zweite@example.org")
        quittung = _ok(_api(verwaltung.user, org, einladungen.ABLEHNEN, {"membership": str(zweite.pk)}))
        assert quittung == {**quittung, "reference": str(zweite.pk), "data": {"mail": True}}
        assert not Membership.objects.filter(pk=zweite.pk).exists()

    def test_aktive_mitgliedschaft_ist_keine_anfrage(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, einladungen.ABLEHNEN, {"membership": str(mitglied.pk)}), 404)
        assert problem["detail"] == einladungen.ANFRAGE_UNBEKANNT
        assert Membership.objects.filter(pk=mitglied.pk).exists()

    def test_einstellungen_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        beisitz = Role.objects.create(organization=org, name="Beisitz")
        antwort = _seite(
            verwaltung.user,
            "organization_registration",
            org,
            {
                "registration_enabled": "on",
                "registration_email_domains": "@Fraktion.example.org\n\n stadt.example.org ",
                "registration_default_role": str(beisitz.pk),
            },
        )
        assert ("success", "Registrierungseinstellungen gespeichert.") in _meldungen(antwort)
        org.refresh_from_db()
        assert org.registration_enabled is True and org.registration_auto_approve is False
        assert org.registration_email_domains == ["fraktion.example.org", "stadt.example.org"]
        assert org.registration_default_role == beisitz

        inhalt = {"registration_enabled": False, "auto_approve": True, "email_domains": []}
        _ok(_api(verwaltung.user, org, einladungen.REGISTRIERUNG, inhalt))
        org.refresh_from_db()
        assert org.registration_enabled is False and org.registration_auto_approve is True
        assert org.registration_default_role is None
        eintrag = FactionAuditLog.objects.filter(organization=org, model_name="Organization").order_by("-seq").first()
        # Die Schnittstelle mit der Browser-Sitzung ist der Weg der eigenen Oberfläche (JavaScript)
        assert eintrag is not None and eintrag.changes["weg"] == "oberflaeche"

    def test_administrator_rolle_als_standardrolle_unzulaessig(self, org: Any, verwaltung: Any) -> None:
        admin_rolle = verwaltung.roles.get()
        inhalt = {"registration_enabled": True, "auto_approve": True, "default_role": str(admin_rolle.pk)}
        problem = _problem(_api(verwaltung.user, org, einladungen.REGISTRIERUNG, inhalt), 422)
        assert problem["detail"] == "Die Administrator-Rolle kann nicht Standardrolle der Registrierung sein."

    def test_einstellungen_ohne_recht_403(self, org: Any, leser: Any) -> None:
        inhalt = {"registration_enabled": True, "auto_approve": True}
        assert _problem(_api(leser.user, org, einladungen.REGISTRIERUNG, inhalt), 403)["detail"] == befehle.KEIN_RECHT


# =============================================================================
# Rollen
# =============================================================================


class TestRollen:
    def test_anlegen_und_aendern_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        PermissionFactory(codename="motions.view")  # type: ignore[no-untyped-call]
        daten = {"name": " Presse ", "color": "#2563eb", "priority": "40", "permissions": ["motions.view"]}
        antwort = _seite(verwaltung.user, "role_create", org, daten)
        assert ("success", "Rolle 'Presse' wurde erstellt.") in _meldungen(antwort)
        rolle = filtern(Role.objects, organization=org, name="Presse").get()
        assert (rolle.color, rolle.priority) == ("#2563eb", 40)
        assert list(rolle.permissions.values_list("codename", flat=True)) == ["motions.view"]

        antwort = _seite(verwaltung.user, "role_edit", org, {"name": "Pressestelle", "priority": "x"}, role_id=rolle.pk)
        assert ("success", "Rolle 'Pressestelle' wurde aktualisiert.") in _meldungen(antwort)
        rolle.refresh_from_db()
        # Ohne Farbe und mit ungültiger Priorität bleibt beides wie bisher
        assert (rolle.name, rolle.color, rolle.priority) == ("Pressestelle", "#2563eb", 40)
        assert not rolle.permissions.exists()

    def test_anlegen_und_teilweise_aendern_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        PermissionFactory(codename="motions.view")  # type: ignore[no-untyped-call]
        inhalt = {"name": "Presse", "require_2fa": True, "permissions": ["motions.view"]}
        rolle = Role.objects.get(pk=_ok(_api(verwaltung.user, org, rollen.ANLEGEN, inhalt))["reference"])
        assert rolle.require_2fa is True and rolle.color == rollen.FARBE

        _ok(_api(verwaltung.user, org, rollen.AENDERN, {"role": str(rolle.pk), "name": "Pressestelle"}))
        rolle.refresh_from_db()
        # Nur der Name ändert sich; Rechte und Zwei-Faktor-Pflicht bleiben
        assert rolle.name == "Pressestelle" and rolle.require_2fa is True
        assert list(rolle.permissions.values_list("codename", flat=True)) == ["motions.view"]
        aktionen = list(
            FactionAuditLog.objects.filter(organization=org, model_name="Role")
            .order_by("seq")
            .values_list("action", "membership")
        )
        assert aktionen == [("create", verwaltung.pk), ("update", verwaltung.pk)]

    def test_doppelter_name_der_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        Role.objects.create(organization=org, name="Presse")
        problem = _problem(_api(verwaltung.user, org, rollen.ANLEGEN, {"name": "Presse"}), 422)
        assert problem["detail"] == "Eine Rolle mit dem Namen 'Presse' existiert bereits."

        antwort = _seite(verwaltung.user, "role_create", org, {"name": "Presse"})
        assert antwort.url == reverse("work:role_create", kwargs={"org_slug": org.slug})
        assert ("error", "Eine Rolle mit dem Namen 'Presse' existiert bereits.") in _meldungen(antwort)

    def test_keine_rechteausweitung(self, org: Any, make_member: Any) -> None:
        rollenpflege = make_member(org, ["organization.manage_roles"], email="rollen@example.org")
        problem = _problem(_api(rollenpflege.user, org, rollen.ANLEGEN, {"name": "Chef", "is_admin": True}), 422)
        assert problem["detail"] == "Administrator-Rollen können nur Administratoren anlegen oder bearbeiten."

    def test_unbekanntes_feld_und_ungueltiges_recht_422(self, org: Any, verwaltung: Any) -> None:
        assert _problem(_api(verwaltung.user, org, rollen.ANLEGEN, {"name": "A", "farbe": "rot"}), 422)
        problem = _problem(_api(verwaltung.user, org, rollen.ANLEGEN, {"name": "A", "permissions": ["kein code"]}), 422)
        assert problem["errors"][0]["pointer"] == "/permissions/0"

    def test_loeschen_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        erste = Role.objects.create(organization=org, name="Erste")
        antwort = _seite(verwaltung.user, "role_delete", org, role_id=erste.pk)
        assert ("success", "Rolle 'Erste' wurde gelöscht.") in _meldungen(antwort)
        assert not Role.objects.filter(pk=erste.pk).exists()

        zweite = Role.objects.create(organization=org, name="Zweite")
        assert _ok(_api(verwaltung.user, org, rollen.LOESCHEN, {"role": str(zweite.pk)}))["reference"] == str(zweite.pk)
        assert not Role.objects.filter(pk=zweite.pk).exists()

    def test_zugewiesene_rolle_bleibt(self, org: Any, verwaltung: Any, mitglied: Any) -> None:
        rolle = mitglied.roles.get()
        problem = _problem(_api(verwaltung.user, org, rollen.LOESCHEN, {"role": str(rolle.pk)}), 422)
        assert problem["detail"].startswith(f"Die Rolle '{rolle.name}' ist noch 1 Mitglied(ern) zugewiesen.")

    def test_rolle_einer_anderen_organisation_404(self, org: Any, fremd: Any) -> None:
        rolle = Role.objects.create(organization=org, name="Presse")
        problem = _problem(_api(fremd.user, fremd.organization, rollen.LOESCHEN, {"role": str(rolle.pk)}), 404)
        assert problem["detail"] == rollen.UNBEKANNT

    def test_zuruecksetzen_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        # Die Standardrollen legt die Organisation beim Anlegen selbst an
        vorsitz = filtern(Role.objects, organization=org, name="Fraktionsvorsitz").get()
        Role.objects.filter(pk=vorsitz.pk).update(color="#000000")

        antwort = _seite(verwaltung.user, "role_reset", org, role_id=vorsitz.pk)
        assert ("success", "Rolle 'Fraktionsvorsitz' wurde auf den Standard zurückgesetzt.") in _meldungen(antwort)
        vorsitz.refresh_from_db()
        assert vorsitz.color != "#000000"

        Role.objects.filter(pk=vorsitz.pk).update(priority=1)
        _ok(_api(verwaltung.user, org, rollen.ZURUECKSETZEN, {"role": str(vorsitz.pk)}))
        vorsitz.refresh_from_db()
        assert vorsitz.priority != 1

    def test_zuruecksetzen_ohne_standard(self, org: Any, verwaltung: Any) -> None:
        eigene = Role.objects.create(organization=org, name="Eigene")
        problem = _problem(_api(verwaltung.user, org, rollen.ZURUECKSETZEN, {"role": str(eigene.pk)}), 422)
        assert problem["detail"] == "Für 'Eigene' existiert keine Standard-Definition."

        antwort = _seite(verwaltung.user, "role_reset", org, role_id=eigene.pk)
        assert ("error", "Für 'Eigene' existiert keine Standard-Definition.") in _meldungen(antwort)

    def test_standardrollen_ergaenzen_auf_beiden_wegen(self, org: Any, verwaltung: Any) -> None:
        # Die Standardrollen legt die Organisation beim Anlegen selbst an; eine fehlt
        filtern(Role.objects, organization=org, name="Fraktionsvorsitz").delete()
        quittung = _ok(_api(verwaltung.user, org, rollen.STANDARD_ERGAENZEN, {"only_missing": True}))
        neu = filtern(Role.objects, organization=org, name="Fraktionsvorsitz").get()
        assert quittung["data"] == {"roles": [str(neu.pk)]}

        antwort = _seite(verwaltung.user, "roles_restore_defaults", org)
        assert ("info", "Alle Standard-Rollen sind bereits vorhanden.") in _meldungen(antwort)

        filtern(Role.objects, organization=org, name="Fraktionsvorsitz").delete()
        antwort = _seite(verwaltung.user, "roles_restore_defaults", org)
        assert ("success", "1 Standard-Rolle(n) angelegt: Fraktionsvorsitz.") in _meldungen(antwort)

    def test_ohne_recht_rollen_verwalten_403(self, org: Any, leser: Any) -> None:
        assert _problem(_api(leser.user, org, rollen.ANLEGEN, {"name": "Presse"}), 403)["detail"] == befehle.KEIN_RECHT


# =============================================================================
# Themen
# =============================================================================


class TestThemen:
    def test_anlegen_aendern_loeschen_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, "document_topic_list", org, {"name": " Verkehr ", "color": "lila"})
        assert ("success", "Thema 'Verkehr' erstellt.") in _meldungen(antwort)
        thema = filtern(Topic.objects, organization=org, name="Verkehr").get()
        # Unbekannte Farbe wie bisher: Blau
        assert (thema.color, thema.sort_order) == ("blue", 0)
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=thema.pk, action="create")
        assert eintrag.membership_id == verwaltung.pk
        assert eintrag.object_repr == "Thema Verkehr"
        assert eintrag.changes == {"farbe": "blue", "weg": "oberflaeche"}

        antwort = _seite(
            verwaltung.user,
            "document_topic_update",
            org,
            {"name": "Mobilität", "color": "lila", "sort_order": "3"},
            topic_id=thema.pk,
        )
        assert ("success", "Thema 'Mobilität' aktualisiert.") in _meldungen(antwort)
        thema.refresh_from_db()
        # Unbekannte Farbe beim Ändern: Die bisherige bleibt
        assert (thema.name, thema.color, thema.sort_order) == ("Mobilität", "blue", 3)

        antwort = _seite(verwaltung.user, "document_topic_delete", org, topic_id=thema.pk)
        assert ("success", "Thema 'Mobilität' gelöscht.") in _meldungen(antwort)
        assert not Topic.objects.filter(pk=thema.pk).exists()

    def test_anlegen_aendern_loeschen_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        Topic.objects.create(organization=org, name="Umwelt")
        quittung = _ok(_api(verwaltung.user, org, themen.ANLEGEN, {"name": "Verkehr", "color": "green"}))
        thema = Topic.objects.get(pk=quittung["reference"])
        assert (thema.name, thema.color, thema.sort_order) == ("Verkehr", "green", 1)

        _ok(_api(verwaltung.user, org, themen.AENDERN, {"topic": str(thema.pk), "sort_order": 0}))
        thema.refresh_from_db()
        assert (thema.name, thema.color, thema.sort_order) == ("Verkehr", "green", 0)

        _ok(_api(verwaltung.user, org, themen.LOESCHEN, {"topic": str(thema.pk)}))
        assert not Topic.objects.filter(pk=thema.pk).exists()

    def test_doppelter_oder_leerer_name(self, org: Any, verwaltung: Any) -> None:
        Topic.objects.create(organization=org, name="Verkehr")
        problem = _problem(_api(verwaltung.user, org, themen.ANLEGEN, {"name": "Verkehr"}), 422)
        assert problem["detail"] == "Das Thema 'Verkehr' existiert bereits."

        antwort = _seite(verwaltung.user, "document_topic_list", org, {"name": ""})
        assert ("error", themen.NAME_FEHLT) in _meldungen(antwort)

    def test_ungueltige_farbe_422(self, org: Any, verwaltung: Any) -> None:
        problem = _problem(_api(verwaltung.user, org, themen.ANLEGEN, {"name": "Verkehr", "color": "lila"}), 422)
        assert problem["errors"][0]["pointer"] == "/color"

    def test_thema_einer_anderen_organisation_404(self, org: Any, fremd: Any) -> None:
        thema = Topic.objects.create(organization=org, name="Verkehr")
        problem = _problem(_api(fremd.user, fremd.organization, themen.LOESCHEN, {"topic": str(thema.pk)}), 404)
        assert problem["detail"] == themen.UNBEKANNT
        assert Topic.objects.filter(pk=thema.pk).exists()

    def test_ohne_recht_403(self, org: Any, leser: Any) -> None:
        assert _problem(_api(leser.user, org, themen.ANLEGEN, {"name": "Verkehr"}), 403)["detail"] == befehle.KEIN_RECHT

    def test_access_token_im_namen_einer_person(self, org: Any, verwaltung: Any) -> None:
        app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
        with h.eingeschaltet():
            enable_2fa(verwaltung.user)
            token = h.access_token(app, verwaltung.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
            antwort = _api(None, org, themen.ANLEGEN, {"name": "Verkehr"}, Authorization=f"Bearer {token}")

        thema = Topic.objects.get(pk=_ok(antwort)["reference"])
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=thema.pk, action="create")
        assert eintrag.changes["weg"] == "schnittstelle"
        assert eintrag.changes["anwendung"] == app.client_id
        assert eintrag.membership_id == verwaltung.pk


def test_ohne_anmeldung_401(org: Any) -> None:
    assert _api(None, org, themen.ANLEGEN, {"name": "Verkehr"}).status_code == 401


def test_meldung_der_einladung_wie_bisher() -> None:
    assert services.invite_message("a@example.org", "eingeladen", True) == "Einladung an a@example.org wurde versendet."
    assert services.invite_message("a@example.org", "freigeschaltet", False) == (
        "a@example.org wurde freigeschaltet, die E-Mail konnte aber nicht versendet werden."
    )
