# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Fraktionssitzungen als Befehle (Issue #1590): Einstellungen, Sitzungsreihen, Ausnahmen, Ausfallregeln
und Standard-Tagesordnung.

Jeder Befehl auf beiden Wegen: über die Seite (View liest das Formular und ruft ``ausfuehren``, Meldung wie bisher) und
über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung. Dazu die Ablehnungen:
fehlendes Recht (403), Objekt einer anderen Organisation (404), ungültiger Inhalt (422) und fachliche Regeln (422
``unzulaessig`` mit dem Satz des Dienstes), der Weg mit Access-Token im Namen einer Person, das Änderungsprotokoll und
der Idempotenzschlüssel der Formulare.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, time, timedelta
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import fraktion_einstellungen as fe
from apps.work.faction import deletion
from apps.work.faction.models import (
    FactionAuditLog,
    FactionMeetingException,
    FactionMeetingSchedule,
    FactionStandardAgendaItem,
    FactionSuspensionRule,
)
from apps.work.faction.reihe import satz_aus
from apps.work.organization import services
from insight_core.models import OParlBody, OParlOrganization, OParlSource

pytestmark = pytest.mark.django_db

HTMX = {"HTTP_HX_REQUEST": "true"}
RIS = "https://ris.example.org/oparl"


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def vorsitz(org: Any, make_member: Any) -> Any:
    """Verwaltet die Fraktionssitzungen, darf löschen, veröffentlichen und ist vereidigt."""
    member = make_member(
        org,
        ["faction.manage", "faction.view_public", "faction.delete", "protocols.publish", "faction.view_non_public"],
        email="vorsitz@example.org",
    )
    member.is_sworn_in = True
    member.save(update_fields=["is_sworn_in"])
    return member


@pytest.fixture
def leser(org: Any, make_member: Any) -> Any:
    """Sieht die Fraktionssitzungen, verwaltet sie aber nicht."""
    return make_member(org, ["dashboard.view", "faction.view_public"], email="leser@example.org")


@pytest.fixture
def andere() -> Any:
    return OrganizationFactory(name="Andere Fraktion", slug="andere-fraktion")  # type: ignore[no-untyped-call]


@pytest.fixture
def reihe(org: Any) -> FactionMeetingSchedule:
    return FactionMeetingSchedule.objects.create(
        organization=org, name="Wöchentliche Fraktionssitzung", weekday=0, time=time(18, 0)
    )


@pytest.fixture
def fremde_reihe(andere: Any) -> FactionMeetingSchedule:
    return FactionMeetingSchedule.objects.create(organization=andere, name="Fremde Reihe", weekday=1, time=time(19))


@pytest.fixture
def gremium(org: Any) -> OParlOrganization:
    quelle = OParlSource.objects.create(name="RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=quelle, name="Stadt Beispiel")
    org.body = body
    org.save(update_fields=["body"])
    return OParlOrganization.objects.create(external_id=f"{RIS}/organization/1", body=body, name="Rat")


def _api(user: Any, org: Any, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client()
    if user is not None:
        client.force_login(user)
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _seite(user: Any, org: Any, daten: dict[str, Any], **extra: Any) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(reverse("work:organization_faction_settings", kwargs={"org_slug": org.slug}), daten, **extra)


def _meldungen(antwort: Any) -> list[tuple[str, str]]:
    return [(meldung.level_tag, str(meldung)) for meldung in get_messages(antwort.wsgi_request)]


def _ok(antwort: Any) -> dict[str, Any]:
    assert antwort.status_code == 201, antwort.content
    return dict(antwort.json())


def _problem(antwort: Any, status: int) -> dict[str, Any]:
    assert antwort.status_code == status, antwort.content
    return dict(antwort.json())


def _fraktion(org: Any) -> dict[str, Any]:
    org.refresh_from_db()
    return dict((org.settings or {}).get("faction", {}))


# =============================================================================
# Einstellungen
# =============================================================================


class TestEinstellungen:
    def test_ganzes_formular_ueber_die_seite(self, org: Any, vorsitz: Any) -> None:
        antwort = _seite(vorsitz.user, org, {"invitation_lead_hours": "5000", "agenda_reminder_enabled": "on"})

        assert antwort.status_code == 302
        gespeichert = _fraktion(org)
        # Wie bisher: begrenzt statt abgelehnt, fehlende Schalter sind aus
        assert gespeichert["invitation_lead_hours"] == 24 * 60
        assert gespeichert["agenda_reminder_enabled"] is True
        assert gespeichert["auto_create_approval_item"] is False
        assert ("success", "Einstellungen gespeichert.") in _meldungen(antwort)
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=org.pk, action="update")
        assert eintrag.membership_id == vorsitz.pk
        assert eintrag.changes["weg"] == "oberflaeche"
        assert "invitation_lead_hours" in eintrag.changes["felder"]

    def test_abschnitt_sofort_ueber_die_seite(self, org: Any, vorsitz: Any) -> None:
        daten = {
            "section": "save_settings",
            "felder": "agenda_reminder_enabled,agenda_reminder_hours",
            "agenda_reminder_enabled": "on",
            "agenda_reminder_hours": "6",
        }
        assert _seite(vorsitz.user, org, daten, **HTMX).status_code == 204
        assert _fraktion(org)["agenda_reminder_hours"] == 6

    def test_ueber_die_schnittstelle(self, org: Any, vorsitz: Any) -> None:
        inhalt = {
            "fields": ["agenda_reminder_enabled", "agenda_reminder_hours", "invitation_mode"],
            "agenda_reminder_enabled": True,
            "agenda_reminder_hours": 12,
            "invitation_mode": "opt_out",
        }
        quittung = _ok(_api(vorsitz.user, org, fe.EINSTELLEN, inhalt))

        assert quittung["reference"] == str(org.pk)
        gespeichert = _fraktion(org)
        assert (gespeichert["agenda_reminder_enabled"], gespeichert["agenda_reminder_hours"]) == (True, 12)
        assert gespeichert["invitation_mode"] == "opt_out"
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=org.pk, action="update")
        # Mit der Browser-Sitzung ist es der Weg der Oberfläche; mit Access-Token die Schnittstelle (unten)
        assert eintrag.changes == {
            "felder": ["agenda_reminder_enabled", "agenda_reminder_hours", "invitation_mode"],
            "weg": "oberflaeche",
        }

    def test_ungueltiger_wert_mit_dem_satz_des_dienstes(self, org: Any, vorsitz: Any) -> None:
        vorher = _fraktion(org)
        inhalt = {"fields": ["invitation_lead_hours"], "invitation_lead_hours": 0}

        problem = _problem(_api(vorsitz.user, org, fe.EINSTELLEN, inhalt), 422)
        seite = _seite(vorsitz.user, org, {"section": "save_settings", "felder": "invitation_lead_hours"}, **HTMX)

        assert problem["type"].endswith("unzulaessig") and "Einladungsvorlauf" in problem["detail"]
        assert seite.status_code == 400 and "Einladungsvorlauf" in seite.content.decode()
        assert _fraktion(org) == vorher

    def test_oeffentliche_protokolle_nur_mit_recht(self, org: Any, make_member: Any) -> None:
        leitung = make_member(org, ["faction.manage"], email="leitung@example.org")
        inhalt = {"fields": ["publish_protocols"], "publish_protocols": True}

        problem = _problem(_api(leitung.user, org, fe.EINSTELLEN, inhalt), 422)

        assert "Protokolle veröffentlichen" in problem["detail"]
        org.refresh_from_db()
        assert org.publish_protocols is False

    def test_unbekanntes_feld_422(self, org: Any, vorsitz: Any) -> None:
        _problem(_api(vorsitz.user, org, fe.EINSTELLEN, {"fields": ["is_active"]}), 422)

    def test_ohne_recht(self, org: Any, leser: Any) -> None:
        inhalt = {"agenda_reminder_enabled": True}
        assert _problem(_api(leser.user, org, fe.EINSTELLEN, inhalt), 403)["detail"] == befehle.KEIN_RECHT
        assert _seite(leser.user, org, {"agenda_reminder_enabled": "on"}).status_code == 403
        assert "agenda_reminder_enabled" not in _fraktion(org)

    def test_access_token_im_namen_einer_person(self, org: Any, vorsitz: Any) -> None:
        app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
        with h.eingeschaltet():
            enable_2fa(vorsitz.user)
            token = h.access_token(app, vorsitz.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
            inhalt = {"fields": ["quorum_rule"], "quorum_rule": "majority"}
            antwort = _api(None, org, fe.EINSTELLEN, inhalt, Authorization=f"Bearer {token}")

        _ok(antwort)
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=org.pk, action="update")
        assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", app.client_id)
        assert eintrag.membership_id == vorsitz.pk


# =============================================================================
# Sitzungsreihen
# =============================================================================


class TestReiheAnlegen:
    def test_ueber_die_seite(self, org: Any, vorsitz: Any) -> None:
        daten = {
            "section": "add_schedule",
            "name": " Arbeitskreis ",
            "time": "19:30",
            "weekday": "2",
            "duration_minutes": "90",
            "recurrence": "biweekly",
            "rsvp_enabled": "on",
        }
        antwort = _seite(vorsitz.user, org, daten)

        reihe = FactionMeetingSchedule.objects.get(organization=org)
        assert (reihe.name, reihe.weekday, reihe.time, reihe.duration_minutes) == ("Arbeitskreis", 2, time(19, 30), 90)
        assert (reihe.recurrence, reihe.rsvp_enabled) == ("biweekly", True)
        assert ("success", "Sitzungsreihe 'Arbeitskreis' angelegt. Termine werden automatisch erzeugt.") in (
            _meldungen(antwort)
        )
        eintrag = FactionAuditLog.objects.get(model_name="FactionMeetingSchedule", object_id=reihe.pk, action="create")
        assert eintrag.membership_id == vorsitz.pk

    def test_ueber_die_schnittstelle(self, org: Any, vorsitz: Any) -> None:
        inhalt = {"name": "Vorstand", "time": "08:00", "weekday": 4, "recurrence": "monthly", "auto_invite": False}
        quittung = _ok(_api(vorsitz.user, org, fe.REIHE_ANLEGEN, inhalt))

        reihe = FactionMeetingSchedule.objects.get(pk=quittung["reference"])
        assert (reihe.organization_id, reihe.name, reihe.recurrence, reihe.weekday) == (
            org.pk,
            "Vorstand",
            "monthly",
            4,
        )

    def test_regeln_des_dienstes(self, org: Any, vorsitz: Any) -> None:
        ohne_name = _problem(_api(vorsitz.user, org, fe.REIHE_ANLEGEN, {"time": "18:00"}), 422)
        einladung = _problem(
            _api(vorsitz.user, org, fe.REIHE_ANLEGEN, {"name": "R", "time": "18:00", "auto_invite": True}), 422
        )
        video = _problem(
            _api(vorsitz.user, org, fe.REIHE_ANLEGEN, {"name": "R", "time": "18:00", "default_video_link": "ftp://x"}),
            422,
        )

        assert ohne_name["detail"] == "Name und Uhrzeit sind erforderlich."
        assert "Wochentag und Uhrzeit" in einladung["detail"]
        assert "https://" in video["detail"]
        assert not FactionMeetingSchedule.objects.filter(organization=org).exists()

    def test_ungueltige_uhrzeit_422(self, org: Any, vorsitz: Any) -> None:
        problem = _problem(_api(vorsitz.user, org, fe.REIHE_ANLEGEN, {"name": "R", "time": "abends"}), 422)
        assert problem["errors"][0]["pointer"] == "/time"

    def test_ohne_recht(self, org: Any, leser: Any) -> None:
        _problem(_api(leser.user, org, fe.REIHE_ANLEGEN, {"name": "R", "time": "18:00"}), 403)
        assert not FactionMeetingSchedule.objects.filter(organization=org).exists()


class TestReiheAendern:
    def _inhalt(self, reihe: Any, **felder: Any) -> dict[str, Any]:
        return {
            "schedule": str(reihe.pk),
            "name": reihe.name,
            "recurrence": reihe.recurrence,
            "weekday": reihe.weekday,
            "time": reihe.time.strftime("%H:%M"),
            "duration_minutes": reihe.duration_minutes,
            **felder,
        }

    def test_ueber_die_seite(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        daten = {"section": "update_schedule", "schedule_id": str(reihe.pk)}
        daten |= {k: str(v) for k, v in self._inhalt(reihe, time="07:00").items() if k != "schedule"}
        antwort = _seite(vorsitz.user, org, daten)

        reihe.refresh_from_db()
        assert reihe.time == time(7, 0)
        meldung = next(text for stufe, text in _meldungen(antwort) if stufe == "success")
        assert meldung.startswith("Sitzungsreihe „Wöchentliche Fraktionssitzung“ gespeichert.")

    def test_ohne_aenderung_als_hinweis(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        daten = {"section": "update_schedule", "schedule_id": str(reihe.pk)}
        daten |= {k: str(v) for k, v in self._inhalt(reihe).items() if k != "schedule"}
        antwort = _seite(vorsitz.user, org, daten)

        assert ("info", "Sitzungsreihe „Wöchentliche Fraktionssitzung“: nichts geändert.") in _meldungen(antwort)

    def test_ueber_die_schnittstelle_mit_zahlen(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        quittung = _ok(_api(vorsitz.user, org, fe.REIHE_AENDERN, self._inhalt(reihe, name="Montagsrunde")))

        reihe.refresh_from_db()
        assert reihe.name == "Montagsrunde"
        assert quittung["data"]["fields"] == ["name"]
        assert satz_aus(quittung["data"]).startswith("Die kommenden Termine bleiben")

    def test_regel_und_fremde_reihe(self, org: Any, vorsitz: Any, reihe: Any, fremde_reihe: Any) -> None:
        regel = _problem(_api(vorsitz.user, org, fe.REIHE_AENDERN, {"schedule": str(reihe.pk)}), 422)
        fremd = _problem(_api(vorsitz.user, org, fe.REIHE_AENDERN, self._inhalt(fremde_reihe, name="X")), 404)

        assert regel["detail"] == "Bitte einen Namen für die Sitzungsreihe angeben."
        assert fremd["detail"] == fe.REIHE_UNBEKANNT
        fremde_reihe.refresh_from_db()
        assert fremde_reihe.name == "Fremde Reihe"


class TestAutomatik:
    def test_ueber_die_seite(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        daten = {"section": "update_schedule_automation", "schedule_id": str(reihe.pk), "rsvp_enabled": "on"}
        antwort = _seite(vorsitz.user, org, daten)

        reihe.refresh_from_db()
        assert reihe.rsvp_enabled is True
        assert ("success", "Automatik der Sitzungsreihe 'Wöchentliche Fraktionssitzung' gespeichert.") in (
            _meldungen(antwort)
        )

    def test_sofort_mit_fehler_als_text(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        daten = {"section": "update_schedule_automation", "schedule_id": str(reihe.pk), "auto_invite": "on"}
        antwort = _seite(vorsitz.user, org, daten, **HTMX)

        assert antwort.status_code == 400 and "Wochentag und Uhrzeit" in antwort.content.decode()

    def test_ueber_die_schnittstelle(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        inhalt = {
            "schedule": str(reihe.pk),
            "auto_invite": True,
            "auto_invite_weekday": 4,
            "auto_invite_time": "10:00",
        }
        quittung = _ok(_api(vorsitz.user, org, fe.AUTOMATIK, inhalt))

        reihe.refresh_from_db()
        assert (reihe.auto_invite, reihe.auto_invite_weekday, reihe.auto_invite_time) == (True, 4, time(10, 0))
        assert quittung["data"] == {"updated": 0}

    def test_fremde_reihe_404(self, org: Any, vorsitz: Any, fremde_reihe: Any) -> None:
        inhalt = {"schedule": str(fremde_reihe.pk), "rsvp_enabled": True}
        _problem(_api(vorsitz.user, org, fe.AUTOMATIK, inhalt), 404)
        fremde_reihe.refresh_from_db()
        assert fremde_reihe.rsvp_enabled is False


class TestPausierenUndLoeschen:
    def test_pausieren_auf_beiden_wegen(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        antwort = _seite(vorsitz.user, org, {"section": "toggle_schedule", "schedule_id": str(reihe.pk)})
        reihe.refresh_from_db()
        assert reihe.is_active is False
        assert ("success", "Sitzungsreihe 'Wöchentliche Fraktionssitzung' pausiert.") in _meldungen(antwort)

        quittung = _ok(_api(vorsitz.user, org, fe.REIHE_UMSCHALTEN, {"schedule": str(reihe.pk)}))
        reihe.refresh_from_db()
        assert reihe.is_active is True and quittung["data"] == {"active": True}

    def test_loeschen_ueber_die_seite(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        daten = {"section": "delete_schedule", "schedule_id": str(reihe.pk), "confirmation": reihe.name}
        antwort = _seite(vorsitz.user, org, daten)

        assert not FactionMeetingSchedule.objects.filter(pk=reihe.pk).exists()
        assert (
            "success",
            "Sitzungsreihe „Wöchentliche Fraktionssitzung“ gelöscht. Bereits erzeugte Sitzungen bleiben bestehen.",
        ) in _meldungen(antwort)

    def test_loeschen_ueber_die_schnittstelle(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        falsch = _problem(
            _api(vorsitz.user, org, fe.REIHE_LOESCHEN, {"schedule": str(reihe.pk), "confirmation": "x"}), 422
        )
        assert falsch["detail"] == deletion.NOT_CONFIRMED_SCHEDULE
        assert FactionMeetingSchedule.objects.filter(pk=reihe.pk).exists()

        inhalt = {"schedule": str(reihe.pk), "confirmation": reihe.name}
        assert _ok(_api(vorsitz.user, org, fe.REIHE_LOESCHEN, inhalt))["reference"] == str(reihe.pk)
        assert not FactionMeetingSchedule.objects.filter(pk=reihe.pk).exists()

    def test_loeschen_ohne_loeschrecht_403(self, org: Any, make_member: Any, reihe: Any) -> None:
        leitung = make_member(org, ["faction.manage"], email="leitung@example.org")
        inhalt = {"schedule": str(reihe.pk), "confirmation": reihe.name}

        problem = _problem(_api(leitung.user, org, fe.REIHE_LOESCHEN, inhalt), 403)
        seite = _seite(leitung.user, org, {"section": "delete_schedule", "schedule_id": str(reihe.pk), **inhalt})

        assert problem["detail"] == deletion.NOT_ALLOWED
        assert seite.status_code == 403
        assert FactionMeetingSchedule.objects.filter(pk=reihe.pk).exists()

    def test_fremde_reihe_404(self, org: Any, vorsitz: Any, fremde_reihe: Any) -> None:
        _problem(_api(vorsitz.user, org, fe.REIHE_UMSCHALTEN, {"schedule": str(fremde_reihe.pk)}), 404)
        inhalt = {"schedule": str(fremde_reihe.pk), "confirmation": fremde_reihe.name}
        _problem(_api(vorsitz.user, org, fe.REIHE_LOESCHEN, inhalt), 404)
        fremde_reihe.refresh_from_db()
        assert fremde_reihe.is_active is True


class TestTerminWiederherstellen:
    @pytest.fixture
    def geloescht(self, reihe: Any) -> FactionMeetingException:
        return FactionMeetingException.objects.create(
            schedule=reihe, original_date=date.today() + timedelta(days=14), exception_type="deleted"
        )

    def test_ueber_die_seite(self, org: Any, vorsitz: Any, geloescht: Any) -> None:
        antwort = _seite(vorsitz.user, org, {"section": "restore_deleted_date", "exception_id": str(geloescht.pk)})

        assert not FactionMeetingException.objects.filter(pk=geloescht.pk).exists()
        tag = geloescht.original_date.strftime("%d.%m.%Y")
        assert any(text.startswith(f"Termin am {tag} wiederhergestellt.") for _s, text in _meldungen(antwort))

    def test_ueber_die_schnittstelle(self, org: Any, vorsitz: Any, reihe: Any, geloescht: Any) -> None:
        quittung = _ok(_api(vorsitz.user, org, fe.TERMIN_WIEDERHERSTELLEN, {"exception": str(geloescht.pk)}))

        assert quittung["reference"] == str(reihe.pk)
        assert quittung["data"]["date"] == geloescht.original_date.isoformat()
        assert not FactionMeetingException.objects.filter(pk=geloescht.pk).exists()

    def test_nur_geloeschte_termine_der_organisation(
        self, org: Any, vorsitz: Any, reihe: Any, fremde_reihe: Any
    ) -> None:
        pause = FactionMeetingException.objects.create(
            schedule=reihe, original_date=date.today() + timedelta(days=7), exception_type="cancelled"
        )
        fremd = FactionMeetingException.objects.create(
            schedule=fremde_reihe, original_date=date.today() + timedelta(days=7), exception_type="deleted"
        )
        for ausnahme in (pause, fremd):
            problem = _problem(
                _api(vorsitz.user, org, fe.TERMIN_WIEDERHERSTELLEN, {"exception": str(ausnahme.pk)}), 404
            )
            assert problem["detail"] == fe.TERMIN_UNBEKANNT
        assert FactionMeetingException.objects.filter(pk__in=[pause.pk, fremd.pk]).count() == 2


# =============================================================================
# Ausnahmen und Ausfallregeln
# =============================================================================


class TestAusnahmen:
    def test_anlegen_und_entfernen_ueber_die_seite(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        von = date.today() + timedelta(days=30)
        daten = {
            "section": "add_exception",
            "schedule_id": str(reihe.pk),
            "original_date": von.isoformat(),
            "end_date": (von + timedelta(days=7)).isoformat(),
            "reason": "Ferien",
        }
        antwort = _seite(vorsitz.user, org, daten)

        ausnahme = FactionMeetingException.objects.get(schedule=reihe)
        assert (ausnahme.reason, ausnahme.exception_type) == ("Ferien", "cancelled")
        assert ("success", "Ausnahmezeitraum gespeichert — Termine im Zeitraum entfallen ersatzlos.") in (
            _meldungen(antwort)
        )

        antwort = _seite(vorsitz.user, org, {"section": "delete_exception", "exception_id": str(ausnahme.pk)})
        assert not FactionMeetingException.objects.filter(pk=ausnahme.pk).exists()
        assert ("success", "Ausnahme entfernt.") in _meldungen(antwort)

    def test_anlegen_und_entfernen_ueber_die_schnittstelle(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        inhalt = {"schedule": str(reihe.pk), "original_date": (date.today() + timedelta(days=30)).isoformat()}
        quittung = _ok(_api(vorsitz.user, org, fe.AUSNAHME_ANLEGEN, inhalt))

        ausnahme = FactionMeetingException.objects.get(pk=quittung["reference"])
        assert ausnahme.schedule_id == reihe.pk and quittung["data"] == {"cancelled": 0}

        _ok(_api(vorsitz.user, org, fe.AUSNAHME_LOESCHEN, {"exception": str(ausnahme.pk)}))
        assert not FactionMeetingException.objects.filter(pk=ausnahme.pk).exists()

    def test_ohne_datum_und_ungueltiges_datum(self, org: Any, vorsitz: Any, reihe: Any) -> None:
        ohne = _problem(_api(vorsitz.user, org, fe.AUSNAHME_ANLEGEN, {"schedule": str(reihe.pk)}), 422)
        falsch = _problem(
            _api(vorsitz.user, org, fe.AUSNAHME_ANLEGEN, {"schedule": str(reihe.pk), "original_date": "morgen"}), 422
        )
        assert ohne["detail"] == "Bitte ein Datum angeben."
        assert falsch["errors"][0]["pointer"] == "/original_date"

    def test_fremde_ausnahme_404(self, org: Any, vorsitz: Any, fremde_reihe: Any) -> None:
        fremd = FactionMeetingException.objects.create(
            schedule=fremde_reihe, original_date=date.today() + timedelta(days=7), exception_type="cancelled"
        )
        _problem(_api(vorsitz.user, org, fe.AUSNAHME_LOESCHEN, {"exception": str(fremd.pk)}), 404)
        inhalt = {"schedule": str(fremde_reihe.pk), "original_date": date.today().isoformat()}
        _problem(_api(vorsitz.user, org, fe.AUSNAHME_ANLEGEN, inhalt), 404)
        assert FactionMeetingException.objects.filter(schedule=fremde_reihe).count() == 1


class TestAusfallregeln:
    def test_anlegen_und_entfernen_ueber_die_seite(self, org: Any, vorsitz: Any, reihe: Any, gremium: Any) -> None:
        daten = {"section": "add_rule", "schedule_id": str(reihe.pk), "ris_organization_id": str(gremium.pk)}
        antwort = _seite(vorsitz.user, org, daten)

        regel = FactionSuspensionRule.objects.get(schedule=reihe)
        assert regel.ris_organization_id == gremium.pk
        assert (
            "success",
            "Ausfallregel gespeichert: Nach einer Sitzung von 'Rat' entfällt die nächste Fraktionssitzung.",
        ) in _meldungen(antwort)

        antwort = _seite(vorsitz.user, org, {"section": "delete_rule", "rule_id": str(regel.pk)})
        assert not FactionSuspensionRule.objects.filter(pk=regel.pk).exists()
        assert ("success", "Ausfallregel entfernt.") in _meldungen(antwort)

    def test_anlegen_und_entfernen_ueber_die_schnittstelle(
        self, org: Any, vorsitz: Any, reihe: Any, gremium: Any
    ) -> None:
        inhalt = {"schedule": str(reihe.pk), "ris_organization": str(gremium.pk)}
        quittung = _ok(_api(vorsitz.user, org, fe.REGEL_ANLEGEN, inhalt))

        regel = FactionSuspensionRule.objects.get(pk=quittung["reference"])
        _ok(_api(vorsitz.user, org, fe.REGEL_LOESCHEN, {"rule": str(regel.pk)}))
        assert not FactionSuspensionRule.objects.filter(pk=regel.pk).exists()

    def test_gremium_einer_anderen_kommune_404(self, org: Any, vorsitz: Any, reihe: Any, gremium: Any) -> None:
        quelle = OParlSource.objects.create(name="Fremd", url="https://fremd.example.org/oparl/system")
        body = OParlBody.objects.create(external_id="https://fremd.example.org/body/1", source=quelle, name="Fremd")
        fremdes = OParlOrganization.objects.create(external_id="https://fremd.example.org/org/1", body=body, name="X")

        inhalt = {"schedule": str(reihe.pk), "ris_organization": str(fremdes.pk)}
        assert _problem(_api(vorsitz.user, org, fe.REGEL_ANLEGEN, inhalt), 404)["detail"] == fe.GREMIUM_UNBEKANNT
        assert not FactionSuspensionRule.objects.exists()

    def test_fremde_regel_404(self, org: Any, vorsitz: Any, fremde_reihe: Any, gremium: Any) -> None:
        fremd = FactionSuspensionRule.objects.create(schedule=fremde_reihe, ris_organization=gremium)
        _problem(_api(vorsitz.user, org, fe.REGEL_LOESCHEN, {"rule": str(fremd.pk)}), 404)
        assert FactionSuspensionRule.objects.filter(pk=fremd.pk).exists()

    def test_ohne_recht(self, org: Any, leser: Any, reihe: Any, gremium: Any) -> None:
        inhalt = {"schedule": str(reihe.pk), "ris_organization": str(gremium.pk)}
        _problem(_api(leser.user, org, fe.REGEL_ANLEGEN, inhalt), 403)
        assert not FactionSuspensionRule.objects.exists()


# =============================================================================
# Standard-Tagesordnung
# =============================================================================


def _titel(org: Any) -> list[str]:
    return list(
        FactionStandardAgendaItem.objects.filter(organization=org).order_by("order").values_list("title", flat=True)
    )


class TestStandardTagesordnung:
    def test_anlegen_auf_beiden_wegen(self, org: Any, vorsitz: Any) -> None:
        antwort = _seite(vorsitz.user, org, {"section": "add_standard_item", "title": " Presse "})
        quittung = _ok(_api(vorsitz.user, org, fe.STANDARD_ANLEGEN, {"title": "Personal", "visibility": "internal"}))

        assert _titel(org) == ["Presse", "Personal"]
        assert FactionStandardAgendaItem.objects.get(pk=quittung["reference"]).visibility == "internal"
        assert any(text.startswith("„Presse“ steht ab sofort") for _s, text in _meldungen(antwort))

    def test_nichtoeffentlich_nur_fuer_vereidigte(self, org: Any, make_member: Any) -> None:
        leitung = make_member(org, ["faction.manage"], email="leitung@example.org")
        inhalt = {"title": "Personal", "visibility": "internal"}

        problem = _problem(_api(leitung.user, org, fe.STANDARD_ANLEGEN, inhalt), 422)

        assert "vereidigte" in problem["detail"]
        assert _titel(org) == []

    def test_ohne_titel_422(self, org: Any, vorsitz: Any) -> None:
        assert _problem(_api(vorsitz.user, org, fe.STANDARD_ANLEGEN, {"title": "  "}), 422)["detail"] == (
            "Bitte einen Titel angeben."
        )

    def test_vorschlag_verschieben_und_entfernen_ueber_die_seite(self, org: Any, vorsitz: Any) -> None:
        antwort = _seite(vorsitz.user, org, {"section": "add_standard_suggestion"})
        assert _titel(org) == list(services.STANDARD_AGENDA_SUGGESTION)
        assert any(text.startswith("5 Standardpunkte übernommen.") for _s, text in _meldungen(antwort))

        termine = FactionStandardAgendaItem.objects.get(
            pk__in=pks_wo(
                FactionStandardAgendaItem.objects.filter(organization=org), "title", lambda w: w == ("Termine")
            )
        )
        _seite(vorsitz.user, org, {"section": "move_standard_item", "item_id": str(termine.pk), "direction": "up"})
        assert _titel(org)[1] == "Termine"

        antwort = _seite(vorsitz.user, org, {"section": "delete_standard_item", "item_id": str(termine.pk)})
        assert "Termine" not in _titel(org)
        assert ("success", "„Termine“ entfernt. Bereits angelegte Sitzungen behalten ihre TOPs.") in _meldungen(antwort)

    def test_vorschlag_verschieben_und_entfernen_ueber_die_schnittstelle(self, org: Any, vorsitz: Any) -> None:
        assert _ok(_api(vorsitz.user, org, fe.STANDARD_VORSCHLAG, {}))["data"] == {"count": 5}
        zweimal = _problem(_api(vorsitz.user, org, fe.STANDARD_VORSCHLAG, {}), 422)
        assert zweimal["detail"] == "Die Standard-Tagesordnung enthält bereits Punkte."

        sonstiges = FactionStandardAgendaItem.objects.get(
            pk__in=pks_wo(
                FactionStandardAgendaItem.objects.filter(organization=org), "title", lambda w: w == ("Sonstiges")
            )
        )
        _ok(_api(vorsitz.user, org, fe.STANDARD_VERSCHIEBEN, {"item": str(sonstiges.pk), "direction": "up"}))
        assert _titel(org)[-2] == "Sonstiges"
        _problem(
            _api(vorsitz.user, org, fe.STANDARD_VERSCHIEBEN, {"item": str(sonstiges.pk), "direction": "seitlich"}), 422
        )

        _ok(_api(vorsitz.user, org, fe.STANDARD_LOESCHEN, {"item": str(sonstiges.pk)}))
        assert "Sonstiges" not in _titel(org)

    def test_nichtoeffentliche_und_fremde_punkte_404(self, org: Any, make_member: Any, andere: Any) -> None:
        leitung = make_member(org, ["faction.manage"], email="leitung@example.org")
        geheim = FactionStandardAgendaItem.objects.create(organization=org, title="Personal", visibility="internal")
        fremd = FactionStandardAgendaItem.objects.create(organization=andere, title="Fremd", visibility="public")

        for item in (geheim, fremd):
            problem = _problem(_api(leitung.user, org, fe.STANDARD_LOESCHEN, {"item": str(item.pk)}), 404)
            assert problem["detail"] == fe.STANDARD_UNBEKANNT
            _problem(_api(leitung.user, org, fe.STANDARD_VERSCHIEBEN, {"item": str(item.pk), "direction": "up"}), 404)
        assert FactionStandardAgendaItem.objects.filter(pk__in=[geheim.pk, fremd.pk]).count() == 2

    def test_ohne_recht(self, org: Any, leser: Any) -> None:
        _problem(_api(leser.user, org, fe.STANDARD_VORSCHLAG, {}), 403)
        assert _seite(leser.user, org, {"section": "add_standard_suggestion"}).status_code == 403
        assert _titel(org) == []


# =============================================================================
# Formulare
# =============================================================================


def test_doppelt_gesendetes_formular_wirkt_einmal(org: Any, vorsitz: Any, reihe: Any) -> None:
    """Mit dem Idempotenzschlüssel des Formulars legt ein doppelt gesendeter Ausnahmezeitraum nur einen an."""
    daten = {
        "section": "add_exception",
        "schedule_id": str(reihe.pk),
        "original_date": (date.today() + timedelta(days=30)).isoformat(),
        "reason": "Ferien",
        "idempotency_key": str(uuid.uuid4()),
    }
    _seite(vorsitz.user, org, daten)
    zweite = _seite(vorsitz.user, org, daten)

    assert FactionMeetingException.objects.filter(schedule=reihe).count() == 1
    assert ("success", "Ausnahmezeitraum gespeichert — Termine im Zeitraum entfallen ersatzlos.") in _meldungen(zweite)
    assert FactionAuditLog.objects.filter(model_name="FactionMeetingException", action="create").count() == 1


@pytest.mark.parametrize("vorlage", ["neu", "bisher"])
def test_formulare_tragen_den_idempotenzschluessel(org: Any, vorsitz: Any, reihe: Any, vorlage: str) -> None:
    org.work_new_design = vorlage == "neu"
    org.save(update_fields=["work_new_design"])
    client = Client()
    client.force_login(vorsitz.user)

    html = client.get(reverse("work:organization_faction_settings", kwargs={"org_slug": org.slug})).content.decode()

    assert html.count('name="idempotency_key"') >= 5
