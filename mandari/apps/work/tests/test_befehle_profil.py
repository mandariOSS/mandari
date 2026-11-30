# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil der Person in der Organisation als Befehle (Issue #1590).

Jeder Befehl aus ``apps/work/befehle/profil.py`` auf beiden Wegen: über die Profilseiten (Profil, Sichtbarkeit,
Gremien, Benachrichtigungen, Abwesenheit) und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``.
Dazu: Gäste nur bei Profil, Bild und Kalender-Feed, Abwesenheiten anderer sind 404, ungültiger Inhalt, die Regeln der
Dienste mit ihrem Satz, der Kalender-Feed nicht über ein Access-Token und sein Token nie in Quittung oder Speicher.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.accounts.models import User
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from apps.common.tokens import new_token
from apps.events.models import IdempotencyKey
from apps.tenants.models import Topic
from apps.work import befehle
from apps.work.befehle import profil
from apps.work.faction.models import CalendarFeedToken
from apps.work.notifications.models import NotificationPreference
from apps.work.organization.models import MemberAbsence
from apps.work.organization.views.profile import SESSION_KEY_NEW_FEED_URL

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="m@example.org")


@pytest.fixture
def gast(org: Any) -> Any:
    return cast(Any, MembershipFactory)(
        user=cast(Any, UserFactory)(email="gast@example.org"), organization=org, is_guest=True
    )


def _seite(user: Any, ziel: str, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse(ziel, kwargs={"org_slug": org.slug}), daten)


def _person(mitglied: Any) -> User:
    return cast(User, User.objects.get(pk=mitglied.user.pk))


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (profil.PROFIL, profil.profil),
        (profil.BILD_ENTFERNEN, profil.bild_entfernen),
        (profil.KALENDER, profil.kalender),
        (profil.SICHTBARKEIT, profil.sichtbarkeit),
        (profil.GREMIEN, profil.gremien),
        (profil.FACHGEBIETE, profil.fachgebiete),
        (profil.BENACHRICHTIGUNGEN, profil.benachrichtigungen),
        (profil.ABWESENHEIT, profil.abwesenheit),
        (profil.ABWESENHEIT_STORNIEREN, profil.abwesenheit_stornieren),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


class TestProfil:
    def test_profil_mit_bild_ueber_die_seite_und_entfernen(self, org: Any, mitglied: Any) -> None:
        antwort = _seite(
            mitglied.user,
            "work:profile",
            org,
            action="update_profile",
            first_name=" Mia ",
            last_name="Muster",
            phone="0251 1",
            avatar=SimpleUploadedFile("bild.png", PNG, content_type="image/png"),
        )
        assert meldungen(antwort) == ["Profil aktualisiert."]
        person = _person(mitglied)
        assert (person.first_name, person.last_name, person.phone) == ("Mia", "Muster", "0251 1")
        assert person.avatar

        entfernt = _seite(mitglied.user, "work:profile", org, action="remove_avatar")
        assert meldungen(entfernt) == ["Profilbild entfernt."]
        assert not _person(mitglied).avatar
        nichts = _seite(mitglied.user, "work:profile", org, action="remove_avatar")
        assert meldungen(nichts) == []

    def test_ueber_die_schnittstelle_auch_mit_bild(self, org: Any, mitglied: Any) -> None:
        assert api(mitglied.user, org, profil.PROFIL, {"phone": "0251 2"}).status_code == 201
        assert _person(mitglied).phone == "0251 2"

        inhalt = {"avatar": {"name": "bild.png", "size": len(PNG), "sha256": hashlib.sha256(PNG).hexdigest()}}
        antwort = angemeldet(mitglied.user).post(
            f"/api/mandari/v1/work/{org.slug}/befehle/{profil.PROFIL}/v1",
            data={"body": json.dumps(inhalt), "attachment": SimpleUploadedFile("bild.png", PNG)},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert antwort.status_code == 201, antwort.content
        assert _person(mitglied).avatar
        weg = api(mitglied.user, org, profil.BILD_ENTFERNEN, {})
        assert weg.json()["data"] == {"removed": True}

    def test_kein_bild_mit_dem_satz_der_seite(self, org: Any, mitglied: Any) -> None:
        antwort = _seite(
            mitglied.user,
            "work:profile",
            org,
            action="update_profile",
            first_name="Nicht",
            avatar=SimpleUploadedFile("programm.exe", b"MZ", content_type="application/octet-stream"),
        )
        assert len(meldungen(antwort)) == 1 and meldungen(antwort) != ["Profil aktualisiert."]
        assert not _person(mitglied).avatar and _person(mitglied).first_name != "Nicht"

    def test_gast_darf_sein_profil_aendern(self, org: Any, gast: Any) -> None:
        assert api(gast.user, org, profil.PROFIL, {"first_name": "Gerd"}).status_code == 201
        assert _person(gast).first_name == "Gerd"

    def test_nur_eigenes_auch_mit_fremder_organisation(self, org: Any, mitglied: Any) -> None:
        andere = OrganizationFactory(name="Andere", slug="andere")  # type: ignore[no-untyped-call]
        problem = api(mitglied.user, andere, profil.PROFIL, {"first_name": "X"})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_ZUGANG)


class TestKalenderFeed:
    def test_ueber_die_seite(self, org: Any, mitglied: Any) -> None:
        client = angemeldet(mitglied.user)
        url = reverse("work:profile", kwargs={"org_slug": org.slug})

        erstes = client.post(url, {"action": "regenerate_calendar_feed"})
        assert meldungen(erstes) == ["Kalender-Feed-URL erzeugt."]
        adresse = client.session[SESSION_KEY_NEW_FEED_URL]
        token = adresse.rstrip("/").rsplit("/", 1)[-1].removesuffix(".ics")
        assert CalendarFeedToken.find_active(token) is not None

        zweites = client.post(url, {"action": "regenerate_calendar_feed"})
        assert meldungen(zweites)[-1].startswith("Neue Kalender-Feed-URL erzeugt.")
        assert CalendarFeedToken.find_active(token) is None
        for eintrag in IdempotencyKey.objects.all():
            assert token not in str(eintrag.response)

    def test_ueber_die_schnittstelle(self, org: Any, mitglied: Any) -> None:
        token = new_token()
        antwort = api(mitglied.user, org, profil.KALENDER, {"token": token})
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"renewed": False}
        assert token not in antwort.content.decode()
        assert CalendarFeedToken.find_active(token) is not None

    def test_fremdes_token_409_statt_serverfehler(self, org: Any, mitglied: Any, gast: Any) -> None:
        """Auf Staging gefunden (30.11.2026): dasselbe Token eines anderen Kontos endete in der Eindeutigkeit (500)."""
        token = new_token()
        assert api(gast.user, org, profil.KALENDER, {"token": token}).status_code == 201
        problem = api(mitglied.user, org, profil.KALENDER, {"token": token})
        assert (problem.status_code, problem.json()["detail"]) == (409, profil.TOKEN_VERGEBEN)
        assert not CalendarFeedToken.objects.filter(user=mitglied.user).exists()
        # Das eigene Token noch einmal zu senden, bleibt erlaubt
        assert api(gast.user, org, profil.KALENDER, {"token": token}).status_code == 201

    def test_zu_kurzes_token_422(self, org: Any, mitglied: Any) -> None:
        problem = api(mitglied.user, org, profil.KALENDER, {"token": "kurz-aber-8"})
        assert (problem.status_code, problem.json()["detail"]) == (422, profil.TOKEN_ZU_KURZ)

    def test_nicht_ueber_ein_access_token(self, org: Any, mitglied: Any) -> None:
        antwort, _client_id = mit_token(mitglied.user, org, profil.KALENDER, {"token": new_token()})
        assert (antwort.status_code, antwort.json()["detail"]) == (403, profil.NUR_PERSON)
        assert not CalendarFeedToken.objects.exists()


class TestSichtbarkeitGremienFachgebiete:
    def test_sichtbarkeit_beide_wege(self, org: Any, mitglied: Any) -> None:
        antwort = _seite(
            mitglied.user,
            "work:profile_visibility",
            org,
            bio="Verkehr und Umwelt",
            show_phone="on",
            preferred_contact="signal",
            contact_signal="@mia",
        )
        assert meldungen(antwort) == ["Sichtbarkeitseinstellungen gespeichert."]
        profile = _person(mitglied).settings["profile"]
        assert (profile["bio"], profile["show_email"], profile["show_phone"]) == ("Verkehr und Umwelt", False, True)

        assert api(mitglied.user, org, profil.SICHTBARKEIT, {"show_email": True}).status_code == 201
        profile = _person(mitglied).settings["profile"]
        assert (profile["bio"], profile["show_email"], profile["preferred_contact"]) == (
            "Verkehr und Umwelt",
            True,
            "signal",
        )

    def test_unbekannter_kontaktweg_422(self, org: Any, mitglied: Any) -> None:
        assert api(mitglied.user, org, profil.SICHTBARKEIT, {"preferred_contact": "brief"}).status_code == 422

    def test_gast_nicht_bei_sichtbarkeit(self, org: Any, gast: Any) -> None:
        problem = api(gast.user, org, profil.SICHTBARKEIT, {"show_email": True})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_RECHT)

    def test_fachgebiete_und_gremien_beide_wege(self, org: Any, mitglied: Any) -> None:
        verkehr = Topic.objects.create(organization=org, name="Verkehr")
        andere = cast(Any, OrganizationFactory)(name="Andere", slug="andere")
        fremd = Topic.objects.create(organization=andere, name="Fremd")

        antwort = _seite(
            mitglied.user, "work:profile_committees", org, action="save_expertise", expertise_topics=[str(verkehr.pk)]
        )
        assert meldungen(antwort) == ["Fachgebiete gespeichert."]
        assert set(mitglied.expertise_topics.all()) == {verkehr}

        quittung = api(mitglied.user, org, profil.FACHGEBIETE, {"topics": [str(verkehr.pk), str(fremd.pk)]})
        assert quittung.json()["data"] == {"count": 1}

        gremien = _seite(mitglied.user, "work:profile_committees", org, committees=[])
        assert meldungen(gremien) == ["Meine Gremien gespeichert."]
        assert api(mitglied.user, org, profil.GREMIEN, {"committees": [str(uuid.uuid4())]}).json()["data"] == {
            "count": 0
        }


class TestBenachrichtigungen:
    def test_ueber_die_seite_alle_angezeigten_arten(self, org: Any, mitglied: Any) -> None:
        antwort = _seite(
            mitglied.user,
            "work:profile_notifications",
            org,
            email_enabled="on",
            email_digest="daily",
            quiet_hours_enabled="on",
            quiet_hours_start="21:00",
            type_task_assigned_in_app="on",
        )
        assert meldungen(antwort) == ["Benachrichtigungseinstellungen gespeichert."]
        prefs = NotificationPreference.objects.get(membership=mitglied)
        assert (prefs.email_digest, prefs.quiet_hours_enabled, str(prefs.quiet_hours_start)) == (
            "daily",
            True,
            "21:00:00",
        )
        assert prefs.type_settings["task_assigned"] == {"in_app": True, "email": False}
        assert prefs.type_settings["meeting_reminder"] == {"in_app": False, "email": False}

    def test_ueber_die_schnittstelle_nur_genannte_arten(self, org: Any, mitglied: Any) -> None:
        _seite(mitglied.user, "work:profile_notifications", org, type_task_assigned_in_app="on")
        antwort = api(
            mitglied.user,
            org,
            profil.BENACHRICHTIGUNGEN,
            {"email_digest": "weekly", "types": {"meeting_reminder": {"email": True}}},
        )
        assert antwort.status_code == 201, antwort.content
        prefs = NotificationPreference.objects.get(membership=mitglied)
        assert prefs.email_digest == "weekly"
        assert prefs.type_settings["meeting_reminder"] == {"in_app": False, "email": True}
        assert prefs.type_settings["task_assigned"] == {"in_app": True, "email": False}

    def test_unbekannte_art_und_uhrzeit_422(self, org: Any, mitglied: Any) -> None:
        problem = api(mitglied.user, org, profil.BENACHRICHTIGUNGEN, {"types": {"gibt_es_nicht": {"email": True}}})
        assert (problem.status_code, problem.json()["detail"]) == (422, profil.ART_UNBEKANNT)
        assert api(mitglied.user, org, profil.BENACHRICHTIGUNGEN, {"quiet_hours_start": "spät"}).status_code == 422


class TestAbwesenheit:
    def test_eintragen_und_stornieren_ueber_die_seite(self, org: Any, mitglied: Any, make_member: Any) -> None:
        vertretung = make_member(org, ["dashboard.view"], email="vertretung@example.org")
        antwort = _seite(
            mitglied.user,
            "work:profile_absence",
            org,
            action="create_absence",
            start_date="2026-12-21",
            end_date="2027-01-06",
            reason="Urlaub",
            deputy_id=str(vertretung.pk),
        )
        assert meldungen(antwort) == ["Abwesenheit eingetragen."]
        eintrag = MemberAbsence.objects.get(membership=mitglied)
        assert (eintrag.start_date, eintrag.deputy_id) == (date(2026, 12, 21), vertretung.pk)
        assert protokoll(org, eintrag, "create").changes == {
            "von": "2026-12-21",
            "bis": "2027-01-06",
            "vertretung": True,
            "weg": "oberflaeche",
        }

        storniert = _seite(
            mitglied.user, "work:profile_absence", org, action="cancel_absence", absence_id=str(eintrag.pk)
        )
        assert meldungen(storniert) == ["Abwesenheit storniert."]
        eintrag.refresh_from_db()
        assert eintrag.is_active is False

    def test_ueber_die_schnittstelle(self, org: Any, mitglied: Any) -> None:
        antwort = api(mitglied.user, org, profil.ABWESENHEIT, {"start_date": "2026-12-01", "end_date": "2026-12-03"})
        assert antwort.status_code == 201, antwort.content
        eintrag = MemberAbsence.objects.get(pk=antwort.json()["aggregate_id"])
        assert eintrag.membership_id == mitglied.pk
        assert api(mitglied.user, org, profil.ABWESENHEIT_STORNIEREN, {"absence": str(eintrag.pk)}).status_code == 201

    def test_regeln_mit_dem_satz_der_seite(self, org: Any, mitglied: Any) -> None:
        ohne = _seite(mitglied.user, "work:profile_absence", org, action="create_absence")
        assert meldungen(ohne) == ["Von- und Bis-Datum sind erforderlich."]
        verkehrt = api(mitglied.user, org, profil.ABWESENHEIT, {"start_date": "2026-12-03", "end_date": "2026-12-01"})
        assert (verkehrt.status_code, verkehrt.json()["detail"]) == (
            422,
            "Das Enddatum muss nach dem Startdatum liegen.",
        )
        assert api(mitglied.user, org, profil.ABWESENHEIT, {"start_date": "morgen"}).status_code == 422
        assert not MemberAbsence.objects.exists()

    def test_abwesenheit_einer_anderen_person_404(self, org: Any, mitglied: Any, make_member: Any) -> None:
        andere = make_member(org, ["dashboard.view"], email="a@example.org")
        fremde = MemberAbsence.objects.create(
            organization=org, membership=andere, start_date=date(2026, 12, 1), end_date=date(2026, 12, 2)
        )
        problem = api(mitglied.user, org, profil.ABWESENHEIT_STORNIEREN, {"absence": str(fremde.pk)})
        assert (problem.status_code, problem.json()["detail"]) == (404, profil.ABWESENHEIT_UNBEKANNT)
        seite = _seite(mitglied.user, "work:profile_absence", org, action="cancel_absence", absence_id=str(fremde.pk))
        assert seite.status_code == 404
        fremde.refresh_from_db()
        assert fremde.is_active is True

    def test_mit_access_token(self, org: Any, mitglied: Any) -> None:
        inhalt = {"start_date": "2026-12-01", "end_date": "2026-12-03"}
        antwort, client_id = mit_token(mitglied.user, org, profil.ABWESENHEIT, inhalt)
        assert antwort.status_code == 201, antwort.content
        eintrag = MemberAbsence.objects.get(membership=mitglied)
        assert protokoll(org, eintrag, "create").changes["anwendung"] == client_id
