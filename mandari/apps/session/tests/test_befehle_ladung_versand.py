# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladung als Befehle (Issue #1589, ``apps/session/befehle/ladung.py``): Versand, Erinnerung, Einträge des
Sitzungsdienstes und „Briefe versandt“.

Jeder Befehl läuft hier über beide Wege: über die Oberfläche (Formular, Meldung, Weiterleitung wie bisher) und über die
gemeinsame Schnittstelle (``POST /api/mandari/v1/session/<mandant>/befehle/session.invitation.<befehl>/v1``). Dazu
kommen die Ablehnungen: fehlendes Recht, Objekte eines anderen Mandanten und ungültiger Inhalt. Die übrigen Abläufe
(Rückmeldelink, Vertretungsanfrage, Serienbrief, Ladungsnachweis) prüft ``test_ladung_rueckmeldung.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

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
from apps.common.api.idempotency import FORM_FIELD
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import ladung as la
from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionAuditLog,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import invitation_response_service, invitation_service
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

#: Rechte des Sitzungsdienstes: Sitzungen bearbeiten, Nichtöffentliches sehen, Anwesenheit verwalten
SITZUNGSDIENST = {
    "can_view_meetings": True,
    "can_edit_meetings": True,
    "can_view_non_public_meetings": True,
    "can_manage_attendance": True,
}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _tagesordnung_ohne_pdf_erzeugung(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hier zählt der Befehl; die Tagesordnung als PDF prüfen ``test_ladung_rueckmeldung.py`` und die PDF-Tests."""
    monkeypatch.setattr(invitation_service, "build_agenda_pdf", lambda *args, **kwargs: b"%PDF-1.7 Tagesordnung")


@dataclass
class Welt:
    tenant: SessionTenant
    meeting: SessionMeeting
    staff: User
    staff_user: SessionUser
    member: SessionPerson
    substitute: SessionPerson
    letter: SessionPerson


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


def _person(tenant: SessionTenant, given: str, family: str, email: str = "", **extra: Any) -> SessionPerson:
    return SessionPerson.objects.create(tenant=tenant, given_name=given, family_name=family, email=email, **extra)


def _sitzung(tenant: SessionTenant, **felder: Any) -> SessionMeeting:
    org = SessionOrganization.objects.create(tenant=tenant, name=f"Ausschuss {uuid.uuid4().hex[:6]}")
    start = (timezone.now() + timedelta(days=14)).replace(hour=17, minute=0, second=0, microsecond=0)
    werte = {"name": "Sitzung des Hauptausschusses", "start": start, "meeting_state": "scheduled", **felder}
    return SessionMeeting.objects.create(tenant=tenant, organization=org, **werte)


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(
        name="Stadt Musterstadt", slug="musterstadt", contact_email="rathaus@musterstadt.example"
    )
    meeting = _sitzung(tenant)
    org = meeting.organization
    member = _person(tenant, "Max", "Mitglied", "mitglied@example.org")
    substitute = _person(tenant, "Vera", "Vertretung", "vertretung@example.org")
    letter = _person(tenant, "Bruno", "Brief", delivery_channel="letter")
    cast(Any, letter).set_address_encrypted("Postweg 1\n12345 Musterstadt")
    letter.save()
    SessionOrganizationMembership.objects.create(organization=org, person=member, role="member")
    SessionOrganizationMembership.objects.create(organization=org, person=letter, role="member")
    SessionOrganizationMembership.objects.create(
        organization=org, person=substitute, role="member", substitute_for=member, has_voting_rights=False
    )
    SessionAgendaItem.objects.create(meeting=meeting, number="1", order=1, name="Eröffnung", is_public=True)
    staff = konto(tenant, **SITZUNGSDIENST)
    staff_user = SessionUser.objects.get(user=staff, tenant=tenant)
    return Welt(tenant, meeting, staff, staff_user, member, substitute, letter)


def _client(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _formular(user: User, url: str, **daten: str) -> tuple[Any, list[str]]:
    """Formular abschicken, je Aufruf mit eigener Sitzung: Die Meldungen sind die dieser Anfrage."""
    response = _client(user).post(url, daten)
    return response, [str(meldung) for meldung in get_messages(response.wsgi_request)]


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    client = Client() if "Authorization" in kopf else _client(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4()), **kopf},
    )


def _url(welt: Welt, name: str, **kwargs: Any) -> str:
    return reverse(f"session:{name}", kwargs={"tenant_slug": welt.tenant.slug, "meeting_id": welt.meeting.pk, **kwargs})


def _versenden(welt: Welt) -> SessionInvitationDispatch:
    mail.outbox = []
    return invitation_service.send_invitations(welt.meeting, sent_by=welt.staff_user)


ALLE = [
    (la.VERSENDEN, la.versenden),
    (la.ERINNERN, la.erinnern),
    (la.EMPFANG_VERMERKEN, la.empfang_vermerken),
    (la.RUECKMELDUNG_EINTRAGEN, la.rueckmeldung_eintragen),
    (la.BRIEFE_VERSANDT, la.briefe_versandt),
]


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Versand
# =============================================================================


class TestVersand:
    def test_oberflaeche_meldet_wie_bisher_und_wirkt_einmal(self, welt: Welt) -> None:
        mail.outbox = []
        daten = {"dispatch_type": "invitation", "subject": "Ladung", "message": "", FORM_FIELD: str(uuid.uuid4())}

        response, meldungen = _formular(welt.staff, _url(welt, "meeting_invitation"), **daten)
        _, nochmal = _formular(welt.staff, _url(welt, "meeting_invitation"), **daten)

        assert response.status_code == 302 and response["Location"] == _url(welt, "meeting_invitation")
        erwartet = [
            "Ladung wurde an 2 Empfänger versandt.",
            "1 Empfänger erhalten die Ladung per Brief – Serienbrief unter „Rückmeldungen“.",
        ]
        assert meldungen == nochmal == erwartet
        versand = SessionInvitationDispatch.objects.get(meeting=welt.meeting)
        assert (versand.subject, versand.dispatch_type) == ("Ladung", "invitation")
        assert len(mail.outbox) == 2, "Doppelt abgeschickt geht die Ladung nur einmal hinaus"
        welt.meeting.refresh_from_db()
        assert welt.meeting.invitation_sent_at is not None and welt.meeting.meeting_state == "invitation_sent"
        eintraege = SessionAuditLog.objects.filter(tenant=welt.tenant, action="invitation_sent")
        assert eintraege and {eintrag.user_id for eintrag in eintraege} == {welt.staff_user.pk}

    @pytest.mark.parametrize(
        ("vorher", "daten", "meldung"),
        [
            ({"cancelled": True}, {}, "Die Sitzung ist abgesagt. Ladungen lassen sich nicht mehr versenden."),
            ({}, {"dispatch_type": "supplementary"}, "Eine Nachladung ist erst nach Versand der Erstladung möglich."),
            ({}, {"dispatch_type": "substitution"}, "Ungültige Versandart."),
            ({"ohne_besetzung": True}, {}, la.KEIN_EMPFAENGER),
        ],
    )
    def test_oberflaeche_zeigt_die_sperre(
        self, welt: Welt, vorher: dict[str, Any], daten: dict[str, str], meldung: str
    ) -> None:
        if vorher.pop("ohne_besetzung", False):
            SessionOrganizationMembership.objects.filter(organization=welt.meeting.organization).delete()
        SessionMeeting.objects.filter(pk=welt.meeting.pk).update(**vorher)

        response, meldungen = _formular(welt.staff, _url(welt, "meeting_invitation"), **daten)

        assert response.status_code == 302
        assert meldungen == [meldung]
        assert not SessionInvitationDispatch.objects.exists()

    def test_schnittstelle(self, welt: Welt) -> None:
        mail.outbox = []
        antwort = api(welt.staff, welt.tenant, la.VERSENDEN, {"meeting": str(welt.meeting.pk), "subject": "Ladung"})

        assert antwort.status_code == 201, antwort.content
        quittung = antwort.json()
        versand = SessionInvitationDispatch.objects.get(meeting=welt.meeting)
        assert quittung["reference"] == quittung["aggregate_id"] == str(versand.pk)
        assert quittung["data"] == {"versandart": "invitation", "versandt": 2, "fehlgeschlagen": 0, "briefe": 1}
        assert len(mail.outbox) == 2

        nachladung = api(
            welt.staff, welt.tenant, la.VERSENDEN, {"meeting": str(welt.meeting.pk), "dispatch_type": "supplementary"}
        )
        assert nachladung.status_code == 409
        assert nachladung.json()["type"].endswith("/versand-nicht-moeglich")

    def test_ablehnungen(self, welt: Welt) -> None:
        leser = konto(welt.tenant, can_view_meetings=True)
        inhalt = {"meeting": str(welt.meeting.pk)}
        assert api(leser, welt.tenant, la.VERSENDEN, inhalt).json()["detail"] == befehle.KEIN_RECHT

        fremd = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        fremde = api(konto(fremd, **SITZUNGSDIENST), fremd, la.VERSENDEN, inhalt)
        assert fremde.status_code == 404 and fremde.json()["detail"] == la.SITZUNG_UNBEKANNT

        ohne_noe = konto(welt.tenant, can_view_meetings=True, can_edit_meetings=True)
        SessionMeeting.objects.filter(pk=welt.meeting.pk).update(is_public=False)
        assert api(ohne_noe, welt.tenant, la.VERSENDEN, inhalt).status_code == 404

        ungueltig = api(welt.staff, welt.tenant, la.VERSENDEN, {**inhalt, "dispatch_type": "substitution"})
        assert ungueltig.status_code == 422
        assert ungueltig.json()["errors"][0]["pointer"] == "/dispatch_type"
        zu_lang = api(welt.staff, welt.tenant, la.VERSENDEN, {**inhalt, "subject": "x" * 501})
        assert zu_lang.status_code == 422
        assert not SessionInvitationDispatch.objects.exists()

    def test_unzulaessiges_sitzungsformat(self, welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
        from apps.session.services import meeting_format_service

        unzulaessig = meeting_format_service.FormatCheck(errors=["Digital nur mit Satzung."])
        monkeypatch.setattr(meeting_format_service, "check_meeting", lambda meeting: unzulaessig)

        antwort = api(welt.staff, welt.tenant, la.VERSENDEN, {"meeting": str(welt.meeting.pk)})
        _, meldungen = _formular(welt.staff, _url(welt, "meeting_invitation"), dispatch_type="invitation")

        assert antwort.status_code == 422 and antwort.json()["type"].endswith("/unzulaessig")
        satz = f"{la.FORMAT_UNZULAESSIG} Digital nur mit Satzung."
        assert antwort.json()["detail"] == satz
        assert meldungen == [satz]


# =============================================================================
# Erinnerung
# =============================================================================


class TestErinnerung:
    def test_oberflaeche(self, welt: Welt) -> None:
        _versenden(welt)
        mail.outbox = []

        response, meldungen = _formular(welt.staff, _url(welt, "meeting_invitation_remind"))

        assert response.status_code == 302 and response["Location"] == _url(welt, "meeting_invitation_status")
        assert meldungen == ["Erinnerung an 2 Empfänger versandt."]
        assert sorted(m.to[0] for m in mail.outbox) == ["mitglied@example.org", "vertretung@example.org"]

        SessionTenant.objects.filter(pk=welt.tenant.pk).update(reminder_settings={"rsvp_enabled": False})
        _, meldungen = _formular(welt.staff, _url(welt, "meeting_invitation_remind"))
        assert meldungen == [la.ERINNERUNG_AUS]

    def test_schnittstelle(self, welt: Welt) -> None:
        _versenden(welt)
        antwort = api(welt.staff, welt.tenant, la.ERINNERN, {"meeting": str(welt.meeting.pk)})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"versandt": 2, "fehlgeschlagen": 0}
        assert SessionInvitationRecipient.objects.get(person=welt.member).reminder_count == 1

        SessionMeeting.objects.filter(pk=welt.meeting.pk).update(start=timezone.now() - timedelta(hours=1))
        begonnen = api(welt.staff, welt.tenant, la.ERINNERN, {"meeting": str(welt.meeting.pk)})
        assert begonnen.status_code == 409 and begonnen.json()["detail"] == la.ERINNERUNG_GESCHLOSSEN

    def test_ablehnungen(self, welt: Welt) -> None:
        inhalt = {"meeting": str(welt.meeting.pk)}
        leser = konto(welt.tenant, can_view_meetings=True, can_manage_attendance=True)
        assert api(leser, welt.tenant, la.ERINNERN, inhalt).status_code == 403
        fremd = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        assert api(konto(fremd, **SITZUNGSDIENST), fremd, la.ERINNERN, inhalt).status_code == 404
        assert api(welt.staff, welt.tenant, la.ERINNERN, {"meeting": "keine-kennung"}).status_code == 422


# =============================================================================
# Einträge des Sitzungsdienstes: Empfang und Rückmeldung
# =============================================================================


class TestEintraege:
    def test_oberflaeche(self, welt: Welt) -> None:
        versand = _versenden(welt)
        brief = _url(welt, "meeting_response_entry", person_id=welt.letter.pk)
        mitglied = _url(welt, "meeting_response_entry", person_id=welt.member.pk)

        response, meldungen = _formular(welt.staff, brief, action="acknowledge")
        assert response.status_code == 302 and response["Location"] == _url(welt, "meeting_invitation_status")
        assert meldungen == ["Kein zugestellter Versand offen – Briefe bitte zuerst als versandt vermerken."]

        invitation_response_service.mark_letters_sent(versand)
        _, meldungen = _formular(welt.staff, brief, action="acknowledge")
        assert meldungen == ["Empfang für Bruno Brief vermerkt (1 Versand/Versände)."]
        assert SessionInvitationRecipient.objects.get(person=welt.letter).acknowledged_via == "staff"

        mail.outbox = []
        _, meldungen = _formular(welt.staff, mitglied, action="decline", reason="telefonisch", substitute="1")
        assert meldungen == [
            "Rückmeldung für Max Mitglied gespeichert. Stellvertretung benachrichtigt: Vera Vertretung."
        ]
        zeile = SessionAttendance.objects.get(meeting=welt.meeting, person=welt.member)
        assert (zeile.status, zeile.response_source, zeile.substitute_requested) == ("declined", "staff", True)
        assert invitation_response_service.response_reason(zeile) == "telefonisch"
        assert [m.to for m in mail.outbox] == [["vertretung@example.org"]]

        # Zusage mit ausgefülltem Grund: wie bisher gespeichert, der Grund bleibt außen vor
        _, meldungen = _formular(welt.staff, mitglied, action="confirm", reason="steht noch drin", substitute="1")
        assert meldungen == ["Rückmeldung für Max Mitglied gespeichert."]
        zeile.refresh_from_db()
        assert zeile.status == "confirmed" and invitation_response_service.response_reason(zeile) == ""

        _, meldungen = _formular(welt.staff, mitglied, action="unbekannt")
        assert meldungen == ["Unbekannte Aktion."]

    def test_oberflaeche_nach_sitzungsbeginn(self, welt: Welt) -> None:
        _versenden(welt)
        SessionMeeting.objects.filter(pk=welt.meeting.pk).update(start=timezone.now() - timedelta(hours=1))
        url = _url(welt, "meeting_response_entry", person_id=welt.member.pk)

        _, bestaetigen = _formular(welt.staff, url, action="acknowledge")
        _, absagen = _formular(welt.staff, url, action="decline")

        assert bestaetigen == absagen == [la.EINTRAG_GESCHLOSSEN]
        assert not SessionAttendance.objects.filter(person=welt.member).exists()

    def test_schnittstelle(self, welt: Welt) -> None:
        _versenden(welt)
        inhalt = {"meeting": str(welt.meeting.pk), "person": str(welt.member.pk)}

        empfang = api(welt.staff, welt.tenant, la.EMPFANG_VERMERKEN, inhalt)
        assert empfang.status_code == 201, empfang.content
        assert empfang.json()["data"] == {"person": str(welt.member.pk), "bestaetigt": 1}

        absage = {**inhalt, "response": "declined", "reason": "Dienstreise", "substitute_requested": True}
        antwort = api(welt.staff, welt.tenant, la.RUECKMELDUNG_EINTRAGEN, absage)
        assert antwort.status_code == 201, antwort.content
        zeile = SessionAttendance.objects.get(meeting=welt.meeting, person=welt.member)
        assert antwort.json()["reference"] == str(zeile.pk)
        assert antwort.json()["data"] == {
            "status": "declined",
            "benachrichtigt": [str(welt.substitute.pk)],
            "per_brief": 0,
        }

        zusage = api(welt.staff, welt.tenant, la.RUECKMELDUNG_EINTRAGEN, {**inhalt, "response": "confirmed"})
        assert zusage.status_code == 201 and zusage.json()["data"]["status"] == "confirmed"

    def test_ablehnungen(self, welt: Welt) -> None:
        _versenden(welt)
        inhalt = {"meeting": str(welt.meeting.pk), "person": str(welt.member.pk), "response": "confirmed"}

        # „Anwesenheit verwalten“ fehlt: Rückmeldungen im Namen anderer nur mit beiden Rechten
        nur_sitzungen = konto(welt.tenant, can_view_meetings=True, can_edit_meetings=True)
        for befehl, daten in ((la.RUECKMELDUNG_EINTRAGEN, inhalt), (la.EMPFANG_VERMERKEN, _ohne(inhalt))):
            verwehrt = api(nur_sitzungen, welt.tenant, befehl, daten)
            assert verwehrt.status_code == 403 and verwehrt.json()["detail"] == befehle.KEIN_RECHT

        nicht_geladen = _person(welt.tenant, "Nicht", "Geladen")
        fremd = api(welt.staff, welt.tenant, la.RUECKMELDUNG_EINTRAGEN, {**inhalt, "person": str(nicht_geladen.pk)})
        assert fremd.status_code == 404 and fremd.json()["detail"] == la.NICHT_GELADEN
        andere_stadt = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        assert (
            api(konto(andere_stadt, **SITZUNGSDIENST), andere_stadt, la.EMPFANG_VERMERKEN, _ohne(inhalt)).status_code
            == 404
        )

        mit_vertretung = api(
            welt.staff, welt.tenant, la.RUECKMELDUNG_EINTRAGEN, {**inhalt, "substitute_requested": True}
        )
        assert mit_vertretung.status_code == 422 and mit_vertretung.json()["detail"] == la.ZUSAGE_MIT_ABSAGEANGABEN
        zu_lang = api(
            welt.staff, welt.tenant, la.RUECKMELDUNG_EINTRAGEN, {**inhalt, "response": "declined", "reason": "x" * 2001}
        )
        assert zu_lang.status_code == 422
        assert not SessionAttendance.objects.filter(person__in=[welt.member, nicht_geladen]).exists()


def _ohne(inhalt: dict[str, Any]) -> dict[str, Any]:
    return {feld: wert for feld, wert in inhalt.items() if feld in ("meeting", "person")}


# =============================================================================
# Briefe versandt
# =============================================================================


class TestBriefe:
    def test_oberflaeche(self, welt: Welt) -> None:
        versand = _versenden(welt)
        url = _url(welt, "meeting_letters_sent", dispatch_id=versand.pk)

        response, meldungen = _formular(welt.staff, url)
        _, nochmal = _formular(welt.staff, url)

        assert response.status_code == 302 and response["Location"] == _url(welt, "meeting_invitation_status")
        assert meldungen == ["1 Brief(e) als versandt vermerkt."]
        assert nochmal == ["Keine offenen Briefe in diesem Versand."]
        zeile = SessionInvitationRecipient.objects.get(person=welt.letter)
        assert zeile.status == "letter_sent" and zeile.sent_at is not None

    def test_schnittstelle_mit_access_token(self, welt: Welt) -> None:
        versand = _versenden(welt)
        mit = konto(welt.tenant, **SITZUNGSDIENST, can_access_api=True)
        app = h.anwendung(name="Ratsapp", scopes=["openid", catalog.SITZUNG_SCHREIBEN])[0]

        with h.eingeschaltet():
            for person in (mit, welt.staff):
                enable_2fa(person)
            verwehrt = api(
                welt.staff, welt.tenant, la.BRIEFE_VERSANDT, {"dispatch": str(versand.pk)}, **_bearer(app, welt.staff)
            )
            erlaubt = api(mit, welt.tenant, la.BRIEFE_VERSANDT, {"dispatch": str(versand.pk)}, **_bearer(app, mit))

        assert verwehrt.status_code == 403 and verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG
        assert erlaubt.status_code == 201, erlaubt.content
        assert erlaubt.json()["data"] == {"briefe": 1}

    def test_ablehnungen(self, welt: Welt) -> None:
        versand = _versenden(welt)
        inhalt = {"dispatch": str(versand.pk)}
        leser = konto(welt.tenant, can_view_meetings=True, can_manage_attendance=True)
        assert api(leser, welt.tenant, la.BRIEFE_VERSANDT, inhalt).status_code == 403
        fremd = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt")
        fremde = api(konto(fremd, **SITZUNGSDIENST), fremd, la.BRIEFE_VERSANDT, inhalt)
        assert fremde.status_code == 404 and fremde.json()["detail"] == la.VERSAND_UNBEKANNT
        assert (
            api(welt.staff, welt.tenant, la.BRIEFE_VERSANDT, {**inhalt, "meeting": str(welt.meeting.pk)}).status_code
            == 422
        )
        assert SessionInvitationRecipient.objects.get(person=welt.letter).status == "letter_pending"


def _bearer(app: Any, user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {h.access_token(app, user, scope=f'openid {catalog.SITZUNG_SCHREIBEN}')}"}


# =============================================================================
# Ablage (Issue #154)
# =============================================================================


def test_ablage_nur_nach_einer_ladung_die_jemanden_erreicht(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Erreicht die Ladung niemanden, ist sie nicht abgeschlossen: Nichts wird eingefroren oder an das DMS übergeben."""
    from apps.session.ablage import einstellungen
    from apps.session.models import SessionAblageUebergabe, SessionFile

    einstellungen.speichern(welt.tenant, {"ziel": "abholen", "zeitpunkt_sitzung": "ladung"})
    SessionOrganizationMembership.objects.filter(person=welt.letter).delete()
    zustellen = invitation_response_service.send_invitation_mail

    def kaputt(*args: Any, **kwargs: Any) -> None:
        raise OSError("Mailserver nicht erreichbar")

    monkeypatch.setattr(invitation_response_service, "send_invitation_mail", kaputt)
    antwort = api(welt.staff, welt.tenant, la.VERSENDEN, {"meeting": str(welt.meeting.pk)})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"versandart": "invitation", "versandt": 0, "fehlgeschlagen": 2, "briefe": 0}
    assert not SessionAblageUebergabe.objects.exists()
    assert not SessionFile.objects.filter(dokumentart="einladung").exists()

    monkeypatch.setattr(invitation_response_service, "send_invitation_mail", zustellen)
    antwort = api(welt.staff, welt.tenant, la.VERSENDEN, {"meeting": str(welt.meeting.pk)})
    assert antwort.status_code == 201, antwort.content
    assert SessionAblageUebergabe.objects.get().anlass == "ladung"
    assert SessionFile.objects.filter(dokumentart="einladung").exists()
