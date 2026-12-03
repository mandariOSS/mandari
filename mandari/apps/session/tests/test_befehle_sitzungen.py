# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen als Befehle (Issue #1589, ``apps/session/befehle/sitzungen.py``).

Je Befehl beide Wege: die Oberfläche (Sitzungsformular, Jahresplanung, Einstellungen „Sitzungsformate“ und Ortsrecht)
und die gemeinsame Schnittstelle ``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``. Dazu Ablehnungen:
fehlendes Recht (403), Objekt eines anderen Mandanten oder ohne NÖ-Recht (404), ungültiger Inhalt (422) und
Regelverstöße (422 ``unzulaessig`` mit dem Satz am Feld). Die bisherigen Tests der Seiten (``test_sitzungsformat.py``,
``test_gemeinsame_sitzung.py``, ``test_oeffentlichkeit_gremien.py``, ``test_zeitumstellung.py``,
``test_sitzungen_korrekturen.py``, ``test_landesrecht.py``) prüfen die Regeln im Einzelnen.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.common.feldverschluesselung import filtern, pks_wo
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import sitzungen as s
from apps.session.models import (
    SessionAuditLog,
    SessionBody,
    SessionMeeting,
    SessionOrganization,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import meeting_format_service
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

ALLE = [
    (s.ANLEGEN, s.anlegen),
    (s.AENDERN, s.aendern),
    (s.SERIE, s.serie_anlegen),
    (s.SITZUNGSFORMATE, s.sitzungsformate_speichern),
    (s.ORTSRECHT, s.ortsrecht_speichern),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


@pytest.fixture
def rat(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> User:
    return konto(
        tenant,
        can_create_meetings=True,
        can_edit_meetings=True,
        can_view_non_public_meetings=True,
        can_manage_settings=True,
    )


def oberflaeche(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def formular(user: User, adresse: str, daten: dict[str, Any]) -> tuple[Any, list[str]]:
    """Formular abschicken; die Meldungen sind die dieser Anfrage."""
    antwort = oberflaeche(user).post(adresse, daten)
    return antwort, [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    return oberflaeche(user).post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def regelverstoss(antwort: Any, feld: str) -> str:
    assert antwort.status_code == 422, antwort.content
    problem = antwort.json()
    assert problem["type"].endswith("/unzulaessig")
    assert f"/{feld}" in [fehler["pointer"] for fehler in problem["errors"]]
    return str(problem["detail"])


def sitzung(tenant: SessionTenant, gremium: SessionOrganization, **felder: Any) -> SessionMeeting:
    werte = {"name": "Ratssitzung", "start": timezone.make_aware(datetime(2031, 3, 1, 18, 0)), **felder}
    return SessionMeeting.objects.create(tenant=tenant, organization=gremium, **werte)


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Sitzung anlegen
# =============================================================================


class TestAnlegen:
    def test_oberflaeche(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        antwort, meldungen = formular(
            verwaltung,
            f"/session/{tenant.slug}/meetings/create/",
            {"name": "  42. Sitzung ", "organization": str(rat.pk), "start": "2031-03-01T18:00", "is_public": "on"},
        )

        assert antwort.status_code == 302
        neu = SessionMeeting.objects.get(tenant=tenant)
        assert antwort["Location"].endswith(f"/meetings/{neu.pk}/")
        assert meldungen == ["Sitzung wurde erstellt."]
        assert (neu.name, neu.meeting_state, neu.is_public, neu.format) == ("42. Sitzung", "draft", True, "presence")
        eintrag = SessionAuditLog.objects.get(tenant=tenant, object_id=neu.pk, action="create")
        assert eintrag.user is not None and eintrag.user.user_id == verwaltung.pk

    def test_schnittstelle_gemeinsame_sitzung(
        self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User
    ) -> None:
        bau = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss", organization_type="committee")
        antwort = api(
            verwaltung,
            tenant,
            s.ANLEGEN,
            {
                "name": "Gemeinsame Sitzung",
                "organization": str(rat.pk),
                "joint_organizations": [str(bau.pk)],
                "start": "2031-03-01T18:00:00+01:00",
                "end": "2031-03-01T20:00:00+01:00",
                "is_public": False,
                "date_public": True,
                "location": "Rathaus",
            },
        )

        assert antwort.status_code == 201, antwort.content
        quittung = antwort.json()
        neu = SessionMeeting.objects.get(pk=quittung["reference"])
        assert quittung["aggregate_id"] == str(neu.pk) and quittung["command"] == s.ANLEGEN
        assert quittung["data"] == {"standard_tops": 0, "hinweise": []}
        assert [org.pk for org in neu.joint_organizations.all()] == [bau.pk]
        assert (neu.is_public, neu.date_public, neu.location, neu.created_by.user_id) == (  # type: ignore[union-attr]
            False,
            True,
            "Rathaus",
            verwaltung.pk,
        )

    def test_regeln_kommen_am_feld(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        basis = {"name": "Sitzung", "organization": str(rat.pk), "start": "2031-03-01T18:00:00+01:00"}

        doppelt = api(verwaltung, tenant, s.ANLEGEN, {**basis, "joint_organizations": [str(rat.pk)]})
        assert regelverstoss(doppelt, "joint_organizations") == s.FEDERFUEHREND_DOPPELT
        ende = api(verwaltung, tenant, s.ANLEGEN, {**basis, "end": "2031-03-01T17:00:00+01:00"})
        assert regelverstoss(ende, "end") == "Das Ende muss nach dem Beginn der Sitzung liegen."
        # Ohne Landesprofil gibt es nur Präsenzsitzungen (meeting_format_service.check)
        hybrid = api(verwaltung, tenant, s.ANLEGEN, {**basis, "format": "hybrid"})
        assert "Landesprofil" in regelverstoss(hybrid, "format")
        assert not SessionMeeting.objects.exists()

    def test_formular_zeigt_den_satz_am_feld(
        self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User
    ) -> None:
        antwort, _ = formular(
            verwaltung,
            f"/session/{tenant.slug}/meetings/create/",
            {"name": "Sitzung", "organization": str(rat.pk), "start": "2031-03-01T18:00", "format": "hybrid"},
        )
        assert antwort.status_code == 200
        assert "Landesprofil" in antwort.context["form"].errors["format"][0]
        assert not SessionMeeting.objects.exists()

    def test_ungueltiger_inhalt_und_gremium_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: User
    ) -> None:
        ohne_beginn = api(verwaltung, tenant, s.ANLEGEN, {"name": "Sitzung", "organization": str(uuid.uuid4())})
        assert ohne_beginn.status_code == 422 and ohne_beginn.json()["type"].endswith("/validierung")
        fremdes = SessionOrganization.objects.create(tenant=fremd, name="Fremder Rat", organization_type="council")
        antwort = api(
            verwaltung,
            tenant,
            s.ANLEGEN,
            {"name": "Sitzung", "organization": str(fremdes.pk), "start": "2031-03-01T18:00:00+01:00"},
        )
        assert regelverstoss(antwort, "organization") == s.GREMIUM_UNBEKANNT
        assert not SessionMeeting.objects.exists()

    def test_ohne_recht_403(self, tenant: SessionTenant, rat: SessionOrganization) -> None:
        nur_bearbeiten = konto(tenant, can_edit_meetings=True)
        antwort = api(
            nur_bearbeiten,
            tenant,
            s.ANLEGEN,
            {"name": "Sitzung", "organization": str(rat.pk), "start": "2031-03-01T18:00:00+01:00"},
        )
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT


# =============================================================================
# Sitzung ändern, verschieben, absagen
# =============================================================================


class TestAendern:
    def test_oberflaeche_sagt_ab(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        vorhanden = sitzung(tenant, rat, meeting_state="scheduled")
        antwort, meldungen = formular(
            verwaltung,
            f"/session/{tenant.slug}/meetings/{vorhanden.pk}/edit/",
            {
                "name": "Ratssitzung",
                "organization": str(rat.pk),
                "start": "2031-03-01T18:00",
                "is_public": "on",
                "format": "presence",
                "meeting_state": "scheduled",
                "cancelled": "on",
                "cancellation_reason": "Beschlussunfähig",
            },
        )

        assert antwort.status_code == 302 and meldungen == ["Sitzung wurde aktualisiert."]
        vorhanden.refresh_from_db()
        assert (vorhanden.cancelled, vorhanden.meeting_state) == (True, "cancelled")
        assert vorhanden.cancellation_reason == "Beschlussunfähig"

    def test_schnittstelle_verschiebt_nur_den_beginn(
        self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User
    ) -> None:
        vorhanden = sitzung(tenant, rat, location="Rathaus", invitation_text="Bitte erscheinen.")
        antwort = api(
            verwaltung, tenant, s.AENDERN, {"meeting": str(vorhanden.pk), "start": "2031-03-08T17:30:00+01:00"}
        )

        assert antwort.status_code == 201, antwort.content
        vorhanden.refresh_from_db()
        assert timezone.localtime(vorhanden.start).strftime("%d.%m.%Y %H:%M") == "08.03.2031 17:30"
        assert (vorhanden.location, vorhanden.invitation_text) == ("Rathaus", "Bitte erscheinen.")

    def test_status_abgesagt_setzt_das_haekchen(
        self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User
    ) -> None:
        vorhanden = sitzung(tenant, rat, meeting_state="scheduled")
        antwort = api(verwaltung, tenant, s.AENDERN, {"meeting": str(vorhanden.pk), "meeting_state": "cancelled"})
        assert antwort.status_code == 201 and antwort.json()["data"]["status"] == "cancelled"
        vorhanden.refresh_from_db()
        assert vorhanden.cancelled is True

        zurueck = api(verwaltung, tenant, s.AENDERN, {"meeting": str(vorhanden.pk), "cancelled": False})
        assert zurueck.json()["data"]["status"] == "scheduled"

    def test_nichtoeffentlich_ohne_noe_recht_und_fremder_mandant_404(
        self, tenant: SessionTenant, fremd: SessionTenant, rat: SessionOrganization
    ) -> None:
        bearbeitung = konto(tenant, can_edit_meetings=True)
        noe = sitzung(tenant, rat, is_public=False)
        fremder_rat = SessionOrganization.objects.create(tenant=fremd, name="Rat", organization_type="council")
        fremde = sitzung(fremd, fremder_rat)

        for kennung in (noe.pk, fremde.pk):
            antwort = api(bearbeitung, tenant, s.AENDERN, {"meeting": str(kennung), "name": "Gekapert"})
            assert antwort.status_code == 404 and antwort.json()["detail"] == s.SITZUNG_UNBEKANNT
        assert filtern(SessionMeeting.objects, name="Gekapert").count() == 0

    def test_regel_am_feld(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        vorhanden = sitzung(tenant, rat)
        antwort = api(verwaltung, tenant, s.AENDERN, {"meeting": str(vorhanden.pk), "format": "digital"})
        assert "Landesprofil" in regelverstoss(antwort, "format")
        vorhanden.refresh_from_db()
        assert vorhanden.format == "presence"


# =============================================================================
# Jahresplanung
# =============================================================================


SERIE = {"rhythm": "monthly_1", "weekday": 1, "time": "18:00", "date_from": "2031-01-01", "date_to": "2031-03-31"}


class TestSerie:
    def test_oberflaeche(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        antwort, meldungen = formular(
            verwaltung,
            f"/session/{tenant.slug}/meetings/plan/",
            {**SERIE, "organization": str(rat.pk), "weekday": "1", "action": "create", "is_public": "1"},
        )

        assert antwort.status_code == 302
        assert meldungen == ["3 Sitzungstermine für Rat als Entwurf angelegt."]
        neu = SessionMeeting.objects.filter(tenant=tenant)
        assert neu.count() == 3 and all(m.meeting_state == "draft" and m.is_public for m in neu)
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant, object_id=rat.pk),
                "changes",
                lambda w: isinstance(w, dict) and ("sitzungsserie") in w,
            )
        )
        assert eintrag.changes["anzahl"] == 3 and eintrag.changes["weg"] == "oberflaeche"

    def test_schnittstelle_und_regeln(self, tenant: SessionTenant, rat: SessionOrganization, verwaltung: User) -> None:
        antwort = api(verwaltung, tenant, s.SERIE, {**SERIE, "organization": str(rat.pk), "name": "Ratssitzung"})
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"angelegt": 3}
        assert set(SessionMeeting.objects.values_list("name", "is_public")) == {("Ratssitzung", False)}

        verkehrt = api(verwaltung, tenant, s.SERIE, {**SERIE, "organization": str(rat.pk), "date_to": "2030-12-01"})
        assert regelverstoss(verkehrt, "date_to") == s.ENDE_VOR_BEGINN
        ohne_recht = api(konto(tenant), tenant, s.SERIE, {**SERIE, "organization": str(rat.pk)})
        assert ohne_recht.status_code == 403
        assert SessionMeeting.objects.count() == 3


# =============================================================================
# Sitzungsformate und Ortsrecht
# =============================================================================


OHNE_FORMATE: dict[str, Any] = {
    "state_profile": None,
    "hybrid_basis_kind": "",
    "hybrid_basis_date": None,
    "hybrid_basis_reference": "",
    "digital_public_registration_days": None,
}


class TestSitzungsformate:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        meeting_format_service.sync_profiles()
        antwort, meldungen = formular(
            verwaltung,
            f"/session/{tenant.slug}/settings/meeting-formats/",
            {
                "state_profile": "NI",
                "hybrid_basis_kind": "hauptsatzung",
                "hybrid_basis_date": "2024-03-12",
                "hybrid_basis_reference": " § 7 Hauptsatzung ",
            },
        )

        assert antwort.status_code == 302 and meldungen == ["Einstellungen zu Sitzungsformaten gespeichert."]
        tenant.refresh_from_db()
        assert (tenant.state_profile_id, tenant.hybrid_basis_reference) == ("NI", "§ 7 Hauptsatzung")
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant, model_name="SessionTenant"),
                "changes",
                lambda w: isinstance(w, dict) and ("sitzungsformate") in w,
            )
        )
        assert eintrag.changes["sitzungsformate"]["state_profile"] == {"alt": "", "neu": str(tenant.state_profile)}
        assert eintrag.changes["weg"] == "oberflaeche"

    def test_schnittstelle_nachweis_nur_vollstaendig(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = api(verwaltung, tenant, s.SITZUNGSFORMATE, {**OHNE_FORMATE, "hybrid_basis_kind": "beschluss"})
        problem = antwort.json()
        assert antwort.status_code == 422 and problem["type"].endswith("/unzulaessig")
        assert [fehler["pointer"] for fehler in problem["errors"]] == ["/hybrid_basis_date", "/hybrid_basis_reference"]

        tage = api(verwaltung, tenant, s.SITZUNGSFORMATE, {**OHNE_FORMATE, "digital_public_registration_days": 7})
        assert tage.status_code == 201 and tage.json()["data"] == {"geaendert": ["digital_public_registration_days"]}
        tenant.refresh_from_db()
        assert (tenant.digital_public_registration_days, tenant.hybrid_basis_kind) == (7, "")

    def test_ohne_recht_403(self, tenant: SessionTenant) -> None:
        antwort = api(konto(tenant, can_edit_meetings=True), tenant, s.SITZUNGSFORMATE, OHNE_FORMATE)
        assert antwort.status_code == 403
        # Der Inhalt ersetzt die Einstellungen ganz: Jedes Feld ist Pflicht
        teil = api(konto(tenant, can_manage_settings=True), tenant, s.SITZUNGSFORMATE, {"state_profile": None})
        assert teil.status_code == 422 and teil.json()["type"].endswith("/validierung")


class TestOrtsrecht:
    @pytest.fixture
    def koerperschaft(self, tenant: SessionTenant) -> SessionBody:
        return SessionBody.objects.create(tenant=tenant, name="Gemeinde Musterdorf", slug="musterdorf")

    def test_oberflaeche(self, tenant: SessionTenant, koerperschaft: SessionBody, verwaltung: User) -> None:
        antwort, meldungen = formular(
            verwaltung,
            f"/session/{tenant.slug}/settings/meeting-formats/ortsrecht/{koerperschaft.pk}/",
            {"rules_date": "2022-03-24", "rules_reference": "Amtsblatt 2022 Nr. 3", "invitation_days": "7"},
        )

        assert antwort.status_code == 302 and meldungen == ["Ortsrecht für „Gemeinde Musterdorf“ gespeichert."]
        koerperschaft.refresh_from_db()
        assert koerperschaft.local_rules == {
            "rules_date": "2022-03-24",
            "rules_reference": "Amtsblatt 2022 Nr. 3",
            "invitation_days": 7,
        }
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant, object_id=koerperschaft.pk),
                "changes",
                lambda w: isinstance(w, dict) and ("ortsrecht") in w,
            )
        )
        assert eintrag.changes["ortsrecht"]["invitation_days"] == {"alt": "", "neu": 7}

    def test_formular_und_schnittstelle_mit_regelverstoss(
        self, tenant: SessionTenant, koerperschaft: SessionBody, verwaltung: User
    ) -> None:
        antwort, _ = formular(
            verwaltung,
            f"/session/{tenant.slug}/settings/meeting-formats/ortsrecht/{koerperschaft.pk}/",
            {"rules_reference": "Amtsblatt"},
        )
        assert antwort.status_code == 200
        assert antwort.context["form"].errors["rules_date"] == ["Bitte das Datum der Geschäftsordnung angeben."]

        verkehrt = api(
            verwaltung,
            tenant,
            s.ORTSRECHT,
            {"body": str(koerperschaft.pk), "emergency_date": "2027-03-01", "emergency_until": "2027-01-01"},
        )
        assert regelverstoss(verkehrt, "emergency_until") == "Der Ablauf liegt vor dem Beschluss."
        koerperschaft.refresh_from_db()
        assert not koerperschaft.local_rules

    def test_koerperschaft_eines_anderen_mandanten_404(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: User
    ) -> None:
        fremde = SessionBody.objects.create(tenant=fremd, name="Fremddorf", slug="fremddorf")
        antwort = api(verwaltung, tenant, s.ORTSRECHT, {"body": str(fremde.pk), "invitation_days": 3})
        assert antwort.status_code == 404 and antwort.json()["detail"] == s.KOERPERSCHAFT_UNBEKANNT

    def test_beide_wege_gleich(self, tenant: SessionTenant, koerperschaft: SessionBody, verwaltung: User) -> None:
        inhalt = {
            "body": str(koerperschaft.pk),
            "remote_per_invitation": True,
            "rules_date": date(2022, 3, 24).isoformat(),
        }
        assert api(verwaltung, tenant, s.ORTSRECHT, inhalt).status_code == 201
        koerperschaft.refresh_from_db()
        assert koerperschaft.local_rules == {"remote_per_invitation": True, "rules_date": "2022-03-24"}
